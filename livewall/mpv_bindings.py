"""Lightweight crash-safe ctypes wrapper around host libmpv.so.2."""

from __future__ import annotations

import ctypes
import locale
import logging
import threading
from typing import Any, Callable

logger = logging.getLogger("livewall.mpv")

# mpv_event_id values from libmpv client API v2.x
MPV_EVENT_NONE = 0
MPV_EVENT_SHUTDOWN = 1
MPV_EVENT_END_FILE = 7
MPV_EVENT_FILE_LOADED = 8
MPV_EVENT_PLAYBACK_RESTART = 21


class _MpvEvent(ctypes.Structure):
    _fields_ = [
        ("event_id", ctypes.c_int),
        ("error", ctypes.c_int),
        ("reply_userdata", ctypes.c_uint64),
        ("data", ctypes.c_void_p),
    ]


def _load_libmpv() -> ctypes.CDLL:
    for name in ("libmpv.so.2", "libmpv.so"):
        try:
            lib = ctypes.CDLL(name)
            break
        except OSError:
            continue
    else:
        raise RuntimeError("libmpv2 shared library (libmpv.so.2) not found")

    lib.mpv_client_api_version.restype = ctypes.c_ulong
    lib.mpv_client_api_version.argtypes = []

    lib.mpv_error_string.restype = ctypes.c_char_p
    lib.mpv_error_string.argtypes = [ctypes.c_int]

    lib.mpv_create.restype = ctypes.c_void_p
    lib.mpv_create.argtypes = []

    lib.mpv_initialize.restype = ctypes.c_int
    lib.mpv_initialize.argtypes = [ctypes.c_void_p]

    lib.mpv_terminate_destroy.restype = None
    lib.mpv_terminate_destroy.argtypes = [ctypes.c_void_p]

    lib.mpv_set_option_string.restype = ctypes.c_int
    lib.mpv_set_option_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]

    lib.mpv_set_property_string.restype = ctypes.c_int
    lib.mpv_set_property_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]

    lib.mpv_get_property_string.restype = ctypes.c_void_p
    lib.mpv_get_property_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p]

    lib.mpv_free.restype = None
    lib.mpv_free.argtypes = [ctypes.c_void_p]

    lib.mpv_command.restype = ctypes.c_int
    lib.mpv_command.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p)]

    lib.mpv_wait_event.restype = ctypes.POINTER(_MpvEvent)
    lib.mpv_wait_event.argtypes = [ctypes.c_void_p, ctypes.c_double]

    lib.mpv_wakeup.restype = None
    lib.mpv_wakeup.argtypes = [ctypes.c_void_p]

    return lib


def resolve_hwdec_string(hwdec_mode: str) -> str:
    if hwdec_mode == "auto":
        return "nvdec,vaapi,nvdec-copy,vaapi-copy,auto-safe"
    if hwdec_mode in ("nvdec", "nvdec-copy", "vaapi", "vaapi-copy", "vdpau", "no"):
        return hwdec_mode
    return "nvdec,vaapi,nvdec-copy,vaapi-copy,auto-safe"


def compute_performance_settings(profile: str, fps_cap: int) -> dict[str, Any]:
    """Resolve distinct libmpv scaling, dither, deband, and effective FPS cap for a profile."""
    cap = max(0, int(fps_cap or 0))
    if profile == "eco":
        return {
            "profile": "eco",
            "scale": "bilinear",
            "cscale": "bilinear",
            "dscale": "bilinear",
            "dither": "no",
            "deband": "no",
            "effective_fps": min(cap, 30) if cap > 0 else 30,
        }
    if profile == "ultra":
        return {
            "profile": "ultra",
            "scale": "spline36",
            "cscale": "spline36",
            "dscale": "ewa_lanczos",
            "dither": "fruit",
            "deband": "yes",
            "effective_fps": cap,
        }
    return {
        "profile": "balanced",
        "scale": "bicubic",
        "cscale": "bilinear",
        "dscale": "mitchell",
        "dither": "no",
        "deband": "no",
        "effective_fps": cap,
    }


class MpvEngine:
    """Controls a libmpv2 playback instance embedded inside an X11 window ID."""

    def __init__(
        self,
        wid: int,
        on_playback_restart: Callable[[], None] | None = None,
        on_end_file: Callable[[int], None] | None = None,
    ) -> None:
        # libmpv requires LC_NUMERIC=C when embedded inside Python/GTK
        try:
            locale.setlocale(locale.LC_NUMERIC, "C")
        except locale.Error:
            pass

        self._lib = _load_libmpv()
        self._lock = threading.RLock()
        self._ctx: ctypes.c_void_p | None = None
        self._running = False
        self._event_thread: threading.Thread | None = None
        self._on_playback_restart = on_playback_restart
        self._on_end_file = on_end_file
        self._wid = int(wid)
        self._last_profile = "balanced"
        self._last_fps_cap = 0
        self._last_effective_fps = 0
        self._last_scale = "bicubic"
        self._last_dither = "no"
        self._last_deband = "no"

        ctx = self._lib.mpv_create()
        if not ctx:
            raise RuntimeError("mpv_create() returned NULL")
        self._ctx = ctx

        # Hardware-accelerated X11 wallpaper playback options (NVIDIA NVDEC / Intel & AMD VA-API)
        init_options = {
            "wid": str(self._wid),
            "vo": "gpu",
            "gpu-context": "x11egl",
            "hwdec": "nvdec,vaapi,nvdec-copy,vaapi-copy,auto-safe",
            "loop-file": "inf",
            "keep-open": "yes",
            "idle": "yes",
            "osd-level": "0",
            "input-default-bindings": "no",
            "input-vo-keyboard": "no",
            "input-cursor": "no",
            "cursor-autohide": "no",
            "osc": "no",
            "terminal": "no",
            "audio-client-name": "LiveWall",
            "title": "LiveWall",
            "video-sync": "audio",
            "framedrop": "vo",
            "hr-seek": "no",
            "force-window": "yes",
            "background": "#000000",
            "demuxer-max-bytes": "12MiB",
            "demuxer-max-back-bytes": "2MiB",
            "swapchain-depth": "2",
            "scale": "bilinear",
            "cscale": "bilinear",
            "dscale": "bilinear",
            "dither": "no",
            "screenshot-format": "jpg",
            "screenshot-jpeg-quality": "88",
        }
        for k, v in init_options.items():
            rc = self._lib.mpv_set_option_string(ctx, k.encode(), v.encode())
            if rc < 0:
                logger.debug("mpv option %s=%s failed: %s", k, v, self._err(rc))

        rc = self._lib.mpv_initialize(ctx)
        if rc < 0:
            self._lib.mpv_terminate_destroy(ctx)
            self._ctx = None
            raise RuntimeError(f"mpv_initialize() failed: {self._err(rc)}")

        self._running = True
        self._event_thread = threading.Thread(
            target=self._event_loop, name="livewall-mpv-events", daemon=True
        )
        self._event_thread.start()
        logger.info(
            "libmpv initialized (API 0x%x) on wid=%d",
            self._lib.mpv_client_api_version(),
            self._wid,
        )

    def _err(self, code: int) -> str:
        raw = self._lib.mpv_error_string(code)
        return raw.decode("utf-8", errors="replace") if raw else f"error {code}"

    def _event_loop(self) -> None:
        while self._running:
            ctx = self._ctx
            if not ctx:
                break
            ev_ptr = self._lib.mpv_wait_event(ctx, 0.25)
            if not ev_ptr:
                continue
            ev_id = ev_ptr.contents.event_id
            if ev_id == MPV_EVENT_NONE:
                continue
            if ev_id == MPV_EVENT_SHUTDOWN:
                break
            if ev_id == MPV_EVENT_PLAYBACK_RESTART and self._on_playback_restart:
                try:
                    self._on_playback_restart()
                except Exception as exc:
                    logger.debug("playback_restart callback error: %s", exc)
            elif ev_id == MPV_EVENT_END_FILE and self._on_end_file:
                try:
                    self._on_end_file(ev_ptr.contents.error)
                except Exception as exc:
                    logger.debug("end_file callback error: %s", exc)

    def set_property(self, name: str, value: str) -> bool:
        with self._lock:
            if not self._ctx:
                return False
            rc = self._lib.mpv_set_property_string(
                self._ctx, name.encode("utf-8"), str(value).encode("utf-8")
            )
            if rc < 0:
                logger.debug("mpv set %s=%s failed: %s", name, value, self._err(rc))
                return False
            return True

    def get_property(self, name: str) -> str | None:
        with self._lock:
            if not self._ctx:
                return None
            ptr = self._lib.mpv_get_property_string(self._ctx, name.encode("utf-8"))
            if not ptr:
                return None
            try:
                val = ctypes.cast(ptr, ctypes.c_char_p).value
                return val.decode("utf-8", errors="replace") if val is not None else None
            finally:
                self._lib.mpv_free(ptr)

    def command(self, *args: str) -> bool:
        with self._lock:
            if not self._ctx:
                return False
            encoded = [a.encode("utf-8", errors="surrogateescape") for a in args]
            arr = (ctypes.c_char_p * (len(encoded) + 1))(*encoded, None)
            rc = self._lib.mpv_command(self._ctx, arr)
            if rc < 0:
                logger.debug("mpv command %s failed: %s", args, self._err(rc))
                return False
            return True

    def load_file(self, path: str, start_paused: bool = False) -> bool:
        if start_paused:
            self.set_property("pause", "yes")
        else:
            self.set_property("pause", "no")
        return self.command("loadfile", path, "replace")

    def set_paused(self, paused: bool) -> None:
        self.set_property("pause", "yes" if paused else "no")

    def set_mute(self, muted: bool) -> None:
        self.set_property("mute", "yes" if muted else "no")

    def set_volume(self, volume: float) -> None:
        clamped = max(0.0, min(100.0, float(volume)))
        self.set_property("volume", f"{clamped:.1f}")

    def set_speed(self, speed: float) -> None:
        clamped = max(0.5, min(2.0, float(speed)))
        self.set_property("speed", f"{clamped:.2f}")

    def set_loop(self, enabled: bool) -> None:
        self.set_property("loop-file", "inf" if enabled else "no")

    def set_fit_mode(self, mode: str) -> None:
        if mode == "cover":
            self.set_property("keepaspect", "yes")
            self.set_property("panscan", "1.0")
        elif mode == "contain":
            self.set_property("keepaspect", "yes")
            self.set_property("panscan", "0.0")
        elif mode == "stretch":
            self.set_property("keepaspect", "no")
            self.set_property("panscan", "0.0")

    def apply_performance(self, profile: str, hwdec: str, fps_cap: int) -> None:
        resolved = compute_performance_settings(profile, fps_cap)
        self._last_profile = resolved["profile"]
        self._last_fps_cap = int(fps_cap or 0)
        self._last_effective_fps = resolved["effective_fps"]
        self._last_scale = resolved["scale"]
        self._last_dither = resolved["dither"]
        self._last_deband = resolved["deband"]

        self.set_property("hwdec", resolve_hwdec_string(hwdec))
        self.set_property("scale", resolved["scale"])
        self.set_property("cscale", resolved["cscale"])
        self.set_property("dscale", resolved["dscale"])
        self.set_property("dither", resolved["dither"])
        self.set_property("deband", resolved["deband"])

        if resolved["effective_fps"] > 0:
            self.set_property("vf", f"fps={resolved['effective_fps']}")
        else:
            self.set_property("vf", "")

    def screenshot_to_file(self, path: str) -> bool:
        return self.command("screenshot-to-file", path, "video")

    def get_telemetry(self) -> dict[str, Any]:
        def _num(prop: str, default: float = 0.0) -> float:
            raw = self.get_property(prop)
            try:
                return float(raw) if raw is not None else default
            except ValueError:
                return default

        hw = self.get_property("hwdec-current") or "none"
        codec = self.get_property("video-codec") or ""
        w = int(_num("width", 0))
        h = int(_num("height", 0))
        fps = round(_num("estimated-vf-fps", _num("container-fps", 0.0)), 1)
        dropped = int(_num("frame-drop-count", 0))
        paused = self.get_property("pause") == "yes"
        muted = self.get_property("mute") == "yes"
        vo = self.get_property("current-vo") or ""
        return {
            "hwdec": hw,
            "codec": codec,
            "width": w,
            "height": h,
            "fps": fps,
            "dropped_frames": dropped,
            "paused": paused,
            "muted": muted,
            "vo": vo,
            "profile": self._last_profile,
            "fps_cap": self._last_fps_cap,
            "effective_fps_cap": self._last_effective_fps,
            "scale": self._last_scale,
            "dither": self._last_dither,
            "deband": self._last_deband,
        }

    def close(self) -> None:
        self._running = False
        with self._lock:
            ctx = self._ctx
            if not ctx:
                return
            try:
                self._lib.mpv_wakeup(ctx)
            except Exception:
                pass
        if self._event_thread and self._event_thread.is_alive():
            self._event_thread.join(timeout=1.0)
        with self._lock:
            if self._ctx:
                try:
                    self._lib.mpv_terminate_destroy(self._ctx)
                except Exception as exc:
                    logger.debug("mpv_terminate_destroy error: %s", exc)
                self._ctx = None
