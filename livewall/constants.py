"""Application paths, constants, and default configuration schema."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

HOME_DIR = Path.home()
XDG_CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", HOME_DIR / ".config"))
XDG_CACHE_HOME = Path(os.environ.get("XDG_CACHE_HOME", HOME_DIR / ".cache"))
XDG_DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", HOME_DIR / ".local" / "share"))
XDG_RUNTIME_DIR = Path(
    os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/livewall-runtime-{os.getuid()}"
)

APP_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = Path(__file__).resolve().parent / "ui"
ASSETS_DIR = APP_ROOT / "assets"
ICON_PATH = ASSETS_DIR / "livewall.svg"

CONFIG_DIR = XDG_CONFIG_HOME / "livewall"
CONFIG_FILE = CONFIG_DIR / "config.json"

CACHE_DIR = XDG_CACHE_HOME / "livewall"
THUMBS_DIR = CACHE_DIR / "thumbs"
META_CACHE_FILE = CACHE_DIR / "meta.json"
STATIC_WP_FILE = CACHE_DIR / "static_wallpaper.jpg"
CROSSFADE_SNAP_FILE = CACHE_DIR / "crossfade_snap.jpg"
LOG_FILE = CACHE_DIR / "livewall.log"

AUTOSTART_FILE = XDG_CONFIG_HOME / "autostart" / "livewall.desktop"
LOCAL_BIN_DIR = HOME_DIR / ".local" / "bin"
APPLICATIONS_DIR = XDG_DATA_HOME / "applications"
DESKTOP_DIR = HOME_DIR / "Desktop"
INSTALLED_ICON_FILE = XDG_DATA_HOME / "icons" / "hicolor" / "scalable" / "apps" / "livewall.svg"

DEFAULT_WALLPAPER_DIR = HOME_DIR / "Videos" / "LiveWallpapers"
SOCKET_PATH = XDG_RUNTIME_DIR / "livewall.sock"
UI_PID_FILE = XDG_RUNTIME_DIR / "livewall-ui.pid"

VIDEO_EXTENSIONS = frozenset({".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi"})

FIT_MODES = ("cover", "contain", "stretch")
PERF_PROFILES = ("eco", "balanced", "ultra")
HWDEC_MODES = ("auto", "nvdec", "nvdec-copy", "vaapi", "vaapi-copy", "vdpau", "no")
SMART_PAUSE_MODES = ("freeze", "static")
FPS_CAPS = (0, 24, 30, 60)

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "folders": [str(DEFAULT_WALLPAPER_DIR)],
    "current_wallpaper": None,
    "favorites": [],
    "is_paused": False,
    "is_mute": False,
    "volume": 50,
    "speed": 1.0,
    "loop": True,
    "fit_mode": "cover",
    "fade_duration_sec": 0.5,
    "audio_fade_ms": 250,
    "smart_pause_maximized": True,
    "smart_pause_mode": "freeze",
    "smart_mute_maximized": False,
    "smart_mute_other_audio": True,
    "sync_static_wallpaper": True,
    "static_blur_radius": 8,
    "original_static_wallpaper": None,
    "perf_profile": "balanced",
    "hwdec": "auto",
    "fps_cap": 0,
    "show_tray": True,
    "autostart": True,
    "sort_by": "name",
}


def ensure_runtime_dirs() -> None:
    """Create config, cache, thumbnail, and runtime directories safely."""
    for d in (CONFIG_DIR, CACHE_DIR, THUMBS_DIR):
        d.mkdir(parents=True, exist_ok=True)
    XDG_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    try:
        if str(XDG_RUNTIME_DIR).startswith("/tmp/"):
            os.chmod(XDG_RUNTIME_DIR, 0o700)
    except OSError:
        pass
