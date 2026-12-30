"""Multi-monitor screen brightness controller (DDC/CI via ddcutil, sysfs backlight, optional sbc)."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("livewall.brightness")

BRIGHTNESS_STEP = 5
BRIGHTNESS_PRESETS: tuple[tuple[str, int], ...] = (
    ("Night", 15),
    ("Reading", 40),
    ("Balanced", 65),
    ("Day", 85),
    ("Max", 100),
)

_DDC_DISPLAY_RE = re.compile(r"^Display\s+(\d+)\b")
_DDC_VCP_RE = re.compile(r"current value\s*=\s*(\d+)\s*,\s*max value\s*=\s*(\d+)", re.IGNORECASE)
_DDC_TERSE_RE = re.compile(r"^VCP\s+10\s+C\s+(\d+)\s+(\d+)", re.IGNORECASE | re.MULTILINE)
_MFG_NAME_RE = re.compile(r"^[A-Z0-9]{2,4}\s*-\s*(.+)$")
_CONNECTOR_PREFIX_RE = re.compile(r"^card\d+-")


def clamp_percent(value: Any, fallback: int = 50) -> int:
    """Clamp arbitrary input to an integer percentage in [0, 100]."""
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return fallback
    return max(0, min(100, num))


def raw_to_percent(raw_val: int, max_val: int) -> int:
    """Convert raw hardware brightness value into 0..100 integer percentage."""
    if max_val <= 0:
        return 0
    return clamp_percent((raw_val * 100.0) / float(max_val), fallback=0)


def percent_to_raw(pct: int, max_val: int) -> int:
    """Convert 0..100 percentage into hardware raw value clamped to [0, max_val]."""
    if max_val <= 0:
        return 0
    clamped = clamp_percent(pct, fallback=0)
    return max(0, min(max_val, int(round((clamped / 100.0) * max_val))))


def parse_ddcutil_vcp(output: str) -> tuple[int, int] | None:
    """Parse ddcutil getvcp 10 output (standard or --terse) -> (current, max)."""
    if not output:
        return None
    m = _DDC_VCP_RE.search(output)
    if m:
        cur, mx = int(m.group(1)), int(m.group(2))
        return (cur, mx) if mx > 0 else None
    m = _DDC_TERSE_RE.search(output)
    if m:
        cur, mx = int(m.group(1)), int(m.group(2))
        return (cur, mx) if mx > 0 else None
    return None


def parse_ddcutil_detect(output: str) -> list[dict[str, Any]]:
    """Parse `ddcutil detect` stdout into display descriptor dictionaries."""
    displays: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None

    def _flush() -> None:
        if cur is None:
            return
        vendor = cur.pop("_vendor", "")
        model = cur.pop("_model", "")
        if vendor and model:
            vendor_short = vendor.split()[0]
            name = model if model.lower().startswith(vendor_short.lower()) else f"{vendor_short} {model}"
        else:
            name = model or vendor or f"Display {cur['display_num']}"
        cur["name"] = name.strip()
        displays.append(cur)

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("Invalid display"):
            _flush()
            cur = None
            continue
        m_disp = _DDC_DISPLAY_RE.match(line)
        if m_disp:
            _flush()
            num = int(m_disp.group(1))
            cur = {
                "id": f"ddc:{num}",
                "display_num": num,
                "backend": "ddcutil",
                "connector": "",
                "i2c_bus": "",
                "brightness": 50,
                "max_value": 100,
                "_vendor": "",
                "_model": "",
            }
            continue
        if cur is None:
            continue
        if line.startswith("I2C bus:"):
            cur["i2c_bus"] = line.split(":", 1)[1].strip()
        elif line.startswith("DRM connector:"):
            conn = line.split(":", 1)[1].strip()
            cur["connector"] = _CONNECTOR_PREFIX_RE.sub("", conn)
        elif line.startswith("Mfg id:"):
            mfg = line.split(":", 1)[1].strip()
            m_mfg = _MFG_NAME_RE.match(mfg)
            cur["_vendor"] = m_mfg.group(1).strip() if m_mfg else mfg
        elif line.startswith("Model:"):
            cur["_model"] = line.split(":", 1)[1].strip()

    _flush()
    return displays


def discover_sysfs_backlights(base_dir: Path | None = None) -> list[dict[str, Any]]:
    """Discover laptop/eDP backlight devices under /sys/class/backlight."""
    root = base_dir or Path("/sys/class/backlight")
    if not root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for entry in sorted(root.iterdir()):
        br_file = entry / "brightness"
        max_file = entry / "max_brightness"
        if not (br_file.is_file() and max_file.is_file()):
            continue
        if not os.access(br_file, os.W_OK):
            continue
        try:
            max_val = int(max_file.read_text(encoding="utf-8").strip())
            cur_val = int(br_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        if max_val <= 0:
            continue
        found.append(
            {
                "id": f"sysfs:{entry.name}",
                "backend": "sysfs",
                "name": f"Built-in Display ({entry.name})",
                "connector": entry.name,
                "path": str(entry),
                "max_value": max_val,
                "brightness": raw_to_percent(cur_val, max_val),
            }
        )
    return found


def _read_sysfs_brightness(entry_path: str, max_val: int) -> int | None:
    try:
        raw_val = int((Path(entry_path) / "brightness").read_text(encoding="utf-8").strip())
        return raw_to_percent(raw_val, max_val)
    except (OSError, ValueError):
        return None


def _write_sysfs_brightness(entry_path: str, pct: int, max_val: int) -> bool:
    try:
        raw_val = percent_to_raw(pct, max_val)
        (Path(entry_path) / "brightness").write_text(f"{raw_val}\n", encoding="utf-8")
        return True
    except OSError as exc:
        logger.warning("sysfs brightness write failed (%s): %s", entry_path, exc)
        return False


def _run_ddcutil(args: list[str], timeout: float = 6.0) -> subprocess.CompletedProcess[str] | None:
    exe = shutil.which("ddcutil")
    if not exe:
        return None
    try:
        return subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("ddcutil %s failed: %s", " ".join(args), exc)
        return None


def _detect_sbc_displays() -> list[dict[str, Any]]:
    try:
        import screen_brightness_control as sbc  # type: ignore

        names = sbc.list_monitors()
        values = sbc.get_brightness()
    except Exception:
        return []
    if not isinstance(values, list):
        values = [values] if values is not None else []
    displays: list[dict[str, Any]] = []
    for idx, name in enumerate(names or []):
        if idx >= len(values) or values[idx] is None:
            continue
        displays.append(
            {
                "id": f"sbc:{idx}",
                "sbc_index": idx,
                "backend": "sbc",
                "name": str(name),
                "connector": "",
                "max_value": 100,
                "brightness": clamp_percent(values[idx], fallback=50),
            }
        )
    return displays


class BrightnessController:
    """Thread-safe async brightness controller with coalesced hardware writes."""

    def __init__(
        self,
        on_change: Callable[[dict[str, Any]], None] | None = None,
        auto_detect: bool = True,
    ) -> None:
        self._on_change = on_change
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._displays: list[dict[str, Any]] = []
        self._pending_writes: dict[str, int] = {}
        self._pending_refresh = False
        self._busy = False
        self._error: str | None = None
        self._initialized = False
        self._stopping = False
        self._worker: threading.Thread | None = None

        if auto_detect:
            self._ensure_worker()
            self.request_refresh()

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._worker_loop, name="livewall-brightness", daemon=True
                )
                self._worker.start()

    def _primary_backend_locked(self) -> str:
        if not self._displays:
            return "none"
        backends = {d.get("backend", "none") for d in self._displays}
        if len(backends) == 1:
            return next(iter(backends))
        return "mixed"

    def _public_display(self, d: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": d["id"],
            "name": d["name"],
            "backend": d["backend"],
            "connector": d.get("connector", ""),
            "brightness": int(d["brightness"]),
            "max_value": int(d.get("max_value", 100)),
        }

    def get_payload(self) -> dict[str, Any]:
        with self._lock:
            displays = [self._public_display(d) for d in self._displays]
            primary = displays[0]["brightness"] if displays else None
            return {
                "available": bool(displays),
                "initialized": self._initialized,
                "backend": self._primary_backend_locked(),
                "primary": primary,
                "busy": self._busy,
                "error": self._error,
                "step": BRIGHTNESS_STEP,
                "presets": [{"label": lbl, "value": val} for lbl, val in BRIGHTNESS_PRESETS],
                "displays": displays,
            }

    def _notify(self) -> None:
        if self._on_change is not None:
            try:
                self._on_change(self.get_payload())
            except Exception as exc:
                logger.debug("Brightness on_change callback failed: %s", exc)

    def request_refresh(self) -> dict[str, Any]:
        """Schedule a non-blocking hardware display scan and brightness read."""
        self._ensure_worker()
        with self._cond:
            self._pending_refresh = True
            self._cond.notify_all()
        return self.get_payload()

    def refresh_sync(self) -> dict[str, Any]:
        """Synchronously detect displays and read current brightness levels."""
        discovered: list[dict[str, Any]] = []
        error: str | None = None

        # 1. Laptop / built-in panels via sysfs
        discovered.extend(discover_sysfs_backlights())

        # 2. External monitors via DDC/CI (ddcutil)
        if shutil.which("ddcutil"):
            det = _run_ddcutil(["detect"], timeout=6.0)
            if det is not None and det.returncode == 0:
                ddc_list = parse_ddcutil_detect(det.stdout)
                for d in ddc_list:
                    res = _run_ddcutil(["--display", str(d["display_num"]), "getvcp", "10"], timeout=5.0)
                    parsed = parse_ddcutil_vcp(res.stdout) if res and res.returncode == 0 else None
                    if parsed:
                        cur, mx = parsed
                        d["max_value"] = mx
                        d["brightness"] = raw_to_percent(cur, mx)
                        discovered.append(d)
                    else:
                        logger.info("Skipping non-brightness DDC display %s", d["name"])
            elif det is not None and det.stderr.strip():
                error = det.stderr.strip().splitlines()[-1][:160]

        # 3. Optional fallback to python screen_brightness_control if nothing else worked
        if not discovered:
            sbc_list = _detect_sbc_displays()
            if sbc_list:
                discovered.extend(sbc_list)
                error = None

        if not discovered and not shutil.which("ddcutil") and error is None:
            error = "Install ddcutil (and ensure i2c permissions) to control external monitor brightness."

        with self._lock:
            # Preserve any optimistic in-flight write value so refresh never snaps slider backward
            for d in discovered:
                if d["id"] in self._pending_writes:
                    d["brightness"] = self._pending_writes[d["id"]]
            self._displays = discovered
            self._initialized = True
            self._error = None if discovered else error

        self._notify()
        return self.get_payload()

    def set_brightness(self, value: Any, display_id: str | None = None) -> dict[str, Any]:
        """Optimistically update target display(s) and coalesce the hardware write."""
        pct = clamp_percent(value, fallback=50)
        self._ensure_worker()
        changed = False
        with self._cond:
            targets = self._select_targets_locked(display_id)
            if not targets and not self._initialized:
                self._pending_refresh = True
                self._cond.notify_all()
                return self.get_payload()
            for d in targets:
                d["brightness"] = pct
                self._pending_writes[d["id"]] = pct
                changed = True
            if changed:
                self._error = None
                self._cond.notify_all()
        if changed:
            self._notify()
        return self.get_payload()

    def step_brightness(self, delta: int, display_id: str | None = None) -> dict[str, Any]:
        """Step target display(s) up or down by `delta` percent."""
        self._ensure_worker()
        changed = False
        with self._cond:
            targets = self._select_targets_locked(display_id)
            for d in targets:
                nxt = clamp_percent(int(d["brightness"]) + int(delta), fallback=int(d["brightness"]))
                d["brightness"] = nxt
                self._pending_writes[d["id"]] = nxt
                changed = True
            if changed:
                self._error = None
                self._cond.notify_all()
        if changed:
            self._notify()
        return self.get_payload()

    def _select_targets_locked(self, display_id: str | None) -> list[dict[str, Any]]:
        if not self._displays:
            return []
        if not display_id or display_id == "all":
            return list(self._displays)
        return [d for d in self._displays if d["id"] == display_id]

    def _apply_one(self, d: dict[str, Any], pct: int) -> tuple[bool, str | None]:
        backend = d.get("backend")
        max_val = int(d.get("max_value", 100))
        if backend == "ddcutil":
            raw_val = percent_to_raw(pct, max_val)
            res = _run_ddcutil(
                ["--display", str(d["display_num"]), "setvcp", "10", str(raw_val)],
                timeout=6.0,
            )
            if res is not None and res.returncode == 0:
                return True, None
            msg = res.stderr.strip().splitlines()[-1][:160] if res and res.stderr.strip() else "ddcutil setvcp failed"
            return False, msg
        if backend == "sysfs":
            ok = _write_sysfs_brightness(d["path"], pct, max_val)
            return ok, None if ok else "Failed to write /sys/class/backlight"
        if backend == "sbc":
            try:
                import screen_brightness_control as sbc  # type: ignore

                sbc.set_brightness(pct, display=d.get("sbc_index", 0))
                return True, None
            except Exception as exc:
                return False, str(exc)[:160]
        return False, "Unsupported brightness backend"

    def _worker_loop(self) -> None:
        while True:
            do_refresh = False
            next_write: tuple[str, int] | None = None
            with self._cond:
                while not self._stopping and not self._pending_refresh and not self._pending_writes:
                    self._busy = False
                    self._cond.wait(timeout=1.0)
                if self._stopping:
                    self._busy = False
                    return
                self._busy = True
                if self._pending_refresh:
                    self._pending_refresh = False
                    do_refresh = True
                elif self._pending_writes:
                    did, val = next(iter(self._pending_writes.items()))
                    self._pending_writes.pop(did, None)
                    next_write = (did, val)

            if do_refresh:
                self.refresh_sync()
                continue

            if next_write is not None:
                did, pct = next_write
                with self._lock:
                    target = next((dict(d) for d in self._displays if d["id"] == did), None)
                if target is None:
                    continue
                ok, err = self._apply_one(target, pct)
                with self._lock:
                    # Only update error/actual value if a newer write isn't already queued
                    if did not in self._pending_writes:
                        if not ok:
                            self._error = err
                            if target["backend"] == "sysfs":
                                actual = _read_sysfs_brightness(target["path"], int(target["max_value"]))
                                if actual is not None:
                                    for d in self._displays:
                                        if d["id"] == did:
                                            d["brightness"] = actual
                        else:
                            self._error = None
                    if not self._pending_writes and not self._pending_refresh:
                        self._busy = False
                self._notify()

    def wait_idle(self, timeout: float = 8.0) -> bool:
        """Block until queued refresh/write operations complete or timeout expires."""
        import time

        deadline = time.monotonic() + timeout
        with self._cond:
            while (self._pending_refresh or self._pending_writes or self._busy) and not self._stopping:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=min(remaining, 0.2))
            return not (self._pending_refresh or self._pending_writes or self._busy)

    def shutdown(self) -> None:
        with self._cond:
            self._stopping = True
            self._pending_writes.clear()
            self._pending_refresh = False
            self._cond.notify_all()
        if self._worker is not None and self._worker.is_alive():
            self._worker.join(timeout=1.5)
