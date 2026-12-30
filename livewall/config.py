"""Thread-safe configuration store with validation, clamping, and atomic writes."""

from __future__ import annotations

import copy
import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from .constants import (
    AUTOSTART_FILE,
    CONFIG_FILE,
    DEFAULT_CONFIG,
    DEFAULT_WALLPAPER_DIR,
    FIT_MODES,
    FPS_CAPS,
    HWDEC_MODES,
    LOCAL_BIN_DIR,
    PERF_PROFILES,
    SMART_PAUSE_MODES,
)

logger = logging.getLogger("livewall.config")


def _clamp_float(val: Any, lo: float, hi: float, fallback: float) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return fallback
    if f != f:  # NaN
        return fallback
    return max(lo, min(hi, f))


def _clamp_int(val: Any, lo: int, hi: int, fallback: int) -> int:
    try:
        i = int(round(float(val)))
    except (TypeError, ValueError):
        return fallback
    return max(lo, min(hi, i))


def validate_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Merge arbitrary dict with DEFAULT_CONFIG and enforce valid bounds."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return cfg

    for key, val in raw.items():
        if key in cfg:
            cfg[key] = val

    # Folders list: deduplicate normalized strings
    raw_folders = cfg.get("folders")
    folders: list[str] = []
    if isinstance(raw_folders, list):
        for item in raw_folders:
            if isinstance(item, str) and item.strip():
                norm = os.path.abspath(os.path.expanduser(item.strip()))
                if norm not in folders:
                    folders.append(norm)
    if not folders:
        folders = [str(DEFAULT_WALLPAPER_DIR)]
    cfg["folders"] = folders

    # Favorites list
    raw_favs = cfg.get("favorites")
    favs: list[str] = []
    if isinstance(raw_favs, list):
        for item in raw_favs:
            if isinstance(item, str) and item.strip():
                norm = os.path.abspath(os.path.expanduser(item.strip()))
                if norm not in favs:
                    favs.append(norm)
    cfg["favorites"] = favs

    cw = cfg.get("current_wallpaper")
    if isinstance(cw, str) and cw.strip():
        cfg["current_wallpaper"] = os.path.abspath(os.path.expanduser(cw.strip()))
    else:
        cfg["current_wallpaper"] = None

    orig_sw = cfg.get("original_static_wallpaper")
    if not (isinstance(orig_sw, str) and orig_sw.strip()):
        cfg["original_static_wallpaper"] = None

    for bkey in (
        "is_paused",
        "is_mute",
        "loop",
        "smart_pause_maximized",
        "smart_mute_maximized",
        "smart_mute_other_audio",
        "sync_static_wallpaper",
        "show_tray",
        "autostart",
    ):
        cfg[bkey] = bool(cfg.get(bkey, DEFAULT_CONFIG[bkey]))

    cfg["volume"] = _clamp_int(cfg.get("volume"), 0, 100, DEFAULT_CONFIG["volume"])
    cfg["speed"] = round(_clamp_float(cfg.get("speed"), 0.5, 2.0, 1.0), 2)
    cfg["fade_duration_sec"] = round(
        _clamp_float(cfg.get("fade_duration_sec"), 0.0, 2.0, 0.5), 2
    )
    cfg["audio_fade_ms"] = _clamp_int(cfg.get("audio_fade_ms"), 0, 1000, 250)
    cfg["static_blur_radius"] = _clamp_int(cfg.get("static_blur_radius"), 0, 24, 8)

    if cfg.get("fit_mode") not in FIT_MODES:
        cfg["fit_mode"] = DEFAULT_CONFIG["fit_mode"]
    if cfg.get("perf_profile") not in PERF_PROFILES:
        cfg["perf_profile"] = DEFAULT_CONFIG["perf_profile"]
    if cfg.get("hwdec") not in HWDEC_MODES:
        cfg["hwdec"] = DEFAULT_CONFIG["hwdec"]
    if cfg.get("smart_pause_mode") not in SMART_PAUSE_MODES:
        cfg["smart_pause_mode"] = DEFAULT_CONFIG["smart_pause_mode"]
    fps_cap = _clamp_int(cfg.get("fps_cap"), 0, 120, 0)
    cfg["fps_cap"] = fps_cap if fps_cap in FPS_CAPS else 0

    if cfg.get("sort_by") not in ("name", "recent", "resolution", "size"):
        cfg["sort_by"] = "name"

    cfg["version"] = 1
    return cfg


def sync_autostart_entry(enabled: bool, exec_path: Path | None = None) -> None:
    """Create or remove ~/.config/autostart/livewall.desktop."""
    try:
        if enabled:
            AUTOSTART_FILE.parent.mkdir(parents=True, exist_ok=True)
            bin_path = exec_path or (LOCAL_BIN_DIR / "livewall")
            content = (
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=LiveWall\n"
                "Comment=Native live video wallpaper engine\n"
                f"Exec={bin_path} --daemon\n"
                "Icon=livewall\n"
                "Terminal=false\n"
                "Categories=Utility;\n"
                "X-GNOME-Autostart-enabled=true\n"
                "X-GNOME-Autostart-Delay=2\n"
            )
            fd, tmp = tempfile.mkstemp(
                prefix=".livewall-autostart-", dir=str(AUTOSTART_FILE.parent)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(content)
                os.chmod(tmp, 0o644)
                os.replace(tmp, AUTOSTART_FILE)
            except Exception:
                if os.path.exists(tmp):
                    os.unlink(tmp)
                raise
        else:
            if AUTOSTART_FILE.exists():
                AUTOSTART_FILE.unlink()
    except OSError as exc:
        logger.warning("Failed to update autostart entry: %s", exc)


class ConfigStore:
    """Thread-safe JSON config persistence with atomic replacement."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or CONFIG_FILE
        self._lock = threading.RLock()
        self._data = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return validate_config(None)
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                parsed = json.load(fh)
            return validate_config(parsed)
        except Exception as exc:
            logger.warning("Malformed config %s (%s); using defaults", self.path, exc)
            return validate_config(None)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return copy.deepcopy(self._data.get(key, default))

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            merged = copy.deepcopy(self._data)
            merged.update(patch)
            self._data = validate_config(merged)
            self._save_locked()
            return copy.deepcopy(self._data)

    def save(self) -> None:
        with self._lock:
            self._save_locked()

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".json", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._data, fh, indent=2, ensure_ascii=False)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
