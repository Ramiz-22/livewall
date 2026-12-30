"""Background LiveWall engine daemon coordinating libmpv2, X11 layers, smart rules, tray & IPC."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
import random
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import gi
import psutil

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

from . import __version__
from .brightness import BrightnessController
from .config import ConfigStore, sync_autostart_entry
from .constants import (
    APP_ROOT,
    DEFAULT_WALLPAPER_DIR,
    LOG_FILE,
    STATIC_WP_FILE,
    ensure_runtime_dirs,
)
from .ipc import IpcServer, is_daemon_running
from .library import LibraryManager, format_display_title
from .mpv_bindings import MpvEngine
from .smart_monitor import SmartMonitor
from .tray import TrayController
from .wallpaper_window import (
    WallpaperWindows,
    get_static_bg_uri,
    render_blurred_wallpaper,
    set_static_bg_uri,
)

logger = logging.getLogger("livewall.daemon")


def _setup_logging() -> None:
    ensure_runtime_dirs()
    handlers: list[logging.Handler] = [
        RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    ]
    if sys.stderr.isatty():
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )


def reveal_in_file_manager(target: str) -> bool:
    """Open folder or highlight file using whichever desktop file manager is installed."""
    if not target:
        return False
    if os.path.isdir(target):
        for fm in ("nemo", "nautilus", "caja", "thunar", "dolphin", "xdg-open"):
            if shutil.which(fm):
                subprocess.Popen([fm, target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
        return False
    if os.path.isfile(target):
        for fm in ("nemo", "nautilus", "caja", "dolphin"):
            if shutil.which(fm):
                subprocess.Popen([fm, "--select", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
        parent = os.path.dirname(target)
        for fm in ("thunar", "xdg-open"):
            if shutil.which(fm):
                subprocess.Popen([fm, parent], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
    return False


class LiveWallDaemon:
    """Single-instance background engine managing playback and wallpaper switching."""

    def __init__(self) -> None:
        ensure_runtime_dirs()
        self.config = ConfigStore()
        self._proc = psutil.Process(os.getpid())
        self._proc.cpu_percent(interval=None)

        self._lock = threading.RLock()
        self._smart_max = False
        self._smart_full = False
        self._smart_pause_override = False
        self._smart_other_audio = False
        self._effective_paused = False
        self._effective_muted = False
        self._pending_fade = False
        self._fade_fallback_timer: int | None = None
        self._static_debounce_timer: int | None = None
        self._static_sync_gen = 0
        self._audio_fade_gen = 0
        self._static_slot = 0
        self._tray_refresh_timer: int | None = None
        self._current_hwdec = ""
        self._quitting = False

        self.library = LibraryManager(on_item_updated=self._on_library_item_updated)
        self.brightness = BrightnessController(
            on_change=self._on_brightness_changed,
            auto_detect=True,
        )
        self.windows = WallpaperWindows()
        self.mpv = MpvEngine(
            wid=self.windows.mpv_wid,
            on_playback_restart=lambda: GLib.idle_add(self._on_mpv_playback_restart),
            on_end_file=lambda err: GLib.idle_add(self._on_mpv_end_file, err),
        )
        self.tray = TrayController(on_action=self._handle_tray_action)
        self.ipc = IpcServer(handler=self._handle_ipc)
        self.smart = SmartMonitor(
            get_ignored_xids=lambda: self.windows.own_xids,
            should_poll_audio=self._should_poll_audio,
            on_window_state=lambda m, f: GLib.idle_add(self._on_window_state, m, f),
            on_audio_state=lambda a: GLib.idle_add(self._on_audio_state, a),
        )

    def start(self) -> None:
        self.ipc.start()
        cfg = self.config.snapshot()
        sync_autostart_entry(cfg["autostart"])
        self.tray.set_visible(cfg["show_tray"])

        # Apply initial playback properties
        self.mpv.apply_performance(cfg["perf_profile"], cfg["hwdec"], cfg["fps_cap"])
        self.mpv.set_fit_mode(cfg["fit_mode"])
        self.mpv.set_speed(cfg["speed"])
        self.mpv.set_loop(cfg["loop"])
        self.mpv.set_volume(0 if cfg["is_mute"] else cfg["volume"])
        self.mpv.set_mute(cfg["is_mute"])

        # Initial library scan (metadata/thumbnails generated asynchronously)
        items = self.library.scan(cfg["folders"], cfg["favorites"], background_enrich=True)
        initial_path = self._pick_initial_wallpaper(cfg, items)

        if initial_path:
            self.set_wallpaper(initial_path, crossfade=False, sync_static=True)
        else:
            self._apply_effective_state(fade_audio=False)
            self._refresh_tray()

        self.smart.start()
        # Periodically verify X11 stacking in case nemo-desktop restarts
        GLib.timeout_add_seconds(5, self._periodic_stack_check)
        # Periodically refresh telemetry hwdec label for tray tooltip
        GLib.timeout_add_seconds(3, self._periodic_hwdec_check)

        logger.info("LiveWall daemon started (wallpaper=%s)", initial_path)

    def _pick_initial_wallpaper(self, cfg: dict[str, Any], items: list[dict[str, Any]]) -> str | None:
        cur = cfg.get("current_wallpaper")
        if cur and os.path.isfile(cur):
            return os.path.realpath(cur)
        return items[0]["path"] if items else None

    def _periodic_stack_check(self) -> bool:
        if self._quitting:
            return False
        if self.windows.canvas_win.get_visible():
            self.windows.ensure_stacking()
        return True

    def _periodic_hwdec_check(self) -> bool:
        if self._quitting:
            return False
        hw = self.mpv.get_property("hwdec-current") or ""
        if hw != self._current_hwdec:
            self._current_hwdec = hw
            self._refresh_tray()
        return True

    def _should_poll_audio(self) -> bool:
        cfg = self.config.snapshot()
        return (
            bool(cfg.get("smart_mute_other_audio"))
            and not bool(cfg.get("is_mute"))
            and not self._effective_paused
        )

    def _on_library_item_updated(self, item: dict[str, Any]) -> None:
        self.ipc.broadcast_event("library_item", item)

    def _on_brightness_changed(self, payload: dict[str, Any]) -> None:
        if self._quitting:
            return
        self.ipc.broadcast_event("brightness", payload)
        GLib.idle_add(self._schedule_tray_refresh)

    def _schedule_tray_refresh(self) -> bool:
        if self._quitting:
            return False
        if self._tray_refresh_timer is not None:
            GLib.source_remove(self._tray_refresh_timer)
        self._tray_refresh_timer = GLib.timeout_add(250, self._run_debounced_tray_refresh)
        return False

    def _run_debounced_tray_refresh(self) -> bool:
        self._tray_refresh_timer = None
        if not self._quitting:
            self._refresh_tray()
        return False

    def _on_window_state(self, is_max: bool, is_full: bool) -> bool:
        self._smart_max = is_max
        self._smart_full = is_full
        if not (is_max or is_full):
            self._smart_pause_override = False
        self._apply_effective_state(fade_audio=True)
        self._emit_state()
        return False

    def _on_audio_state(self, other_playing: bool) -> bool:
        self._smart_other_audio = other_playing
        self._apply_effective_state(fade_audio=True)
        self._emit_state()
        return False

    def _on_mpv_playback_restart(self) -> bool:
        if self._pending_fade:
            self._begin_crossfade_reveal()
        return False

    def _on_mpv_end_file(self, err: int) -> bool:
        if err < 0:
            logger.warning("mpv end_file with error code %d", err)
            if self._pending_fade:
                self._begin_crossfade_reveal()
        return False

    def _begin_crossfade_reveal(self) -> None:
        if not self._pending_fade:
            return
        self._pending_fade = False
        if self._fade_fallback_timer is not None:
            GLib.source_remove(self._fade_fallback_timer)
            self._fade_fallback_timer = None
        dur = float(self.config.get("fade_duration_sec", 0.5))
        # Give mpv 1 frame (~40ms) to paint into X11 buffer before fading overlay away
        GLib.timeout_add(45, lambda: (self.windows.start_fade_out(dur), False)[1])

    def _apply_effective_state(self, fade_audio: bool = True) -> None:
        cfg = self.config.snapshot()
        smart_paused = (
            bool(cfg["smart_pause_maximized"])
            and (self._smart_max or self._smart_full)
            and not self._smart_pause_override
        )
        eff_paused = bool(cfg["is_paused"]) or smart_paused

        smart_muted = (
            (bool(cfg["smart_mute_maximized"]) and (self._smart_max or self._smart_full))
            or (bool(cfg["smart_mute_other_audio"]) and self._smart_other_audio)
        )
        eff_muted = bool(cfg["is_mute"]) or smart_muted

        prev_paused = self._effective_paused
        prev_muted = self._effective_muted
        self._effective_paused = eff_paused
        self._effective_muted = eff_muted

        # Handle canvas visibility when smart_pause_mode == "static"
        hide_for_static = smart_paused and cfg["smart_pause_mode"] == "static" and not cfg["is_paused"]
        if hide_for_static:
            self.windows.set_visible(False)
        else:
            self.windows.set_visible(True)

        target_vol = 0.0 if eff_muted else float(cfg["volume"])
        audio_fade_ms = int(cfg.get("audio_fade_ms", 250))

        # Pause/Resume + gentle audio ramp
        if eff_paused and not prev_paused:
            if fade_audio and not prev_muted and audio_fade_ms > 0:
                self._ramp_volume(0.0, audio_fade_ms, on_done=lambda: self._finalize_pause(True))
            else:
                self._finalize_pause(True)
        elif not eff_paused and prev_paused:
            self.mpv.set_paused(False)
            self.mpv.set_mute(eff_muted)
            if fade_audio and not eff_muted and audio_fade_ms > 0:
                self.mpv.set_volume(0.0)
                self._ramp_volume(target_vol, audio_fade_ms)
            else:
                self.mpv.set_volume(target_vol)
        else:
            # No pause transition; update mute/volume
            if eff_muted and not prev_muted:
                if fade_audio and audio_fade_ms > 0 and not eff_paused:
                    self._ramp_volume(0.0, audio_fade_ms, on_done=lambda: self.mpv.set_mute(True))
                else:
                    self.mpv.set_volume(0.0)
                    self.mpv.set_mute(True)
            elif not eff_muted and prev_muted:
                self.mpv.set_mute(False)
                if fade_audio and audio_fade_ms > 0 and not eff_paused:
                    self.mpv.set_volume(0.0)
                    self._ramp_volume(target_vol, audio_fade_ms)
                else:
                    self.mpv.set_volume(target_vol)
            elif not eff_muted:
                self._audio_fade_gen += 1
                self.mpv.set_mute(False)
                self.mpv.set_volume(target_vol)

        self._refresh_tray()

    def _finalize_pause(self, paused: bool) -> None:
        if self._effective_paused == paused:
            self.mpv.set_paused(paused)
            if paused:
                self.mpv.set_mute(True)

    def _ramp_volume(
        self,
        target: float,
        duration_ms: int,
        on_done: Any = None,
    ) -> None:
        self._audio_fade_gen += 1
        gen = self._audio_fade_gen
        raw_cur = self.mpv.get_property("volume")
        try:
            start = float(raw_cur) if raw_cur is not None else target
        except ValueError:
            start = target

        steps = max(4, duration_ms // 25)
        interval = max(15, duration_ms // steps)
        state = {"i": 0}

        def _tick() -> bool:
            if gen != self._audio_fade_gen or self._quitting:
                return False
            state["i"] += 1
            t = min(1.0, state["i"] / float(steps))
            val = start + (target - start) * t
            self.mpv.set_volume(val)
            if t >= 1.0:
                if on_done:
                    on_done()
                return False
            return True

        GLib.timeout_add(interval, _tick)

    def set_wallpaper(self, path: str, crossfade: bool = True, sync_static: bool = True) -> bool:
        real = os.path.realpath(os.path.expanduser(path))
        if not os.path.isfile(real):
            logger.warning("Wallpaper file not found: %s", real)
            return False

        cfg = self.config.snapshot()
        fade_sec = float(cfg.get("fade_duration_sec", 0.5)) if crossfade else 0.0
        fit_mode = cfg.get("fit_mode", "cover")
        prev_wp = cfg.get("current_wallpaper")

        snap_shown = False
        if crossfade and fade_sec > 0.02 and prev_wp:
            # Use pre-cached thumbnail for instant zero-stall crossfade (avoids blocking 4K screenshot reads)
            thumb = self.library.ensure_thumbnail_sync(prev_wp)
            if thumb:
                snap_shown = self.windows.show_fade_snapshot(thumb, fit_mode=fit_mode)

        self.config.update({"current_wallpaper": real})
        self.mpv.set_fit_mode(fit_mode)
        self.mpv.load_file(real, start_paused=self._effective_paused)

        if snap_shown:
            self._pending_fade = True
            if self._fade_fallback_timer is not None:
                GLib.source_remove(self._fade_fallback_timer)
            # Safety fallback so overlay never gets stuck if playback is paused or slow
            self._fade_fallback_timer = GLib.timeout_add(450, lambda: (self._begin_crossfade_reveal(), False)[1])

        self._apply_effective_state(fade_audio=False)
        self._emit_state()

        if sync_static and cfg.get("sync_static_wallpaper"):
            self._schedule_static_sync(real, int(cfg.get("static_blur_radius", 8)))

        return True

    def _schedule_static_sync(self, video_path: str, blur_radius: int) -> None:
        """Debounce static wallpaper sync so rapid switching never spawns racing ffmpeg/Pillow jobs."""
        self._static_sync_gen += 1
        gen = self._static_sync_gen
        if self._static_debounce_timer is not None:
            GLib.source_remove(self._static_debounce_timer)
            self._static_debounce_timer = None

        def _fire() -> bool:
            self._static_debounce_timer = None
            if gen != self._static_sync_gen or self._quitting:
                return False
            threading.Thread(
                target=self._sync_static_worker,
                args=(video_path, blur_radius, gen),
                daemon=True,
            ).start()
            return False

        self._static_debounce_timer = GLib.timeout_add(1200, _fire)

    def _sync_static_worker(self, video_path: str, blur_radius: int, gen: int | None = None) -> None:
        if gen is not None and gen != self._static_sync_gen:
            return
        # Remember user's original Cinnamon wallpaper URI once
        orig = self.config.get("original_static_wallpaper")
        cur_uri = get_static_bg_uri()
        if orig is None and cur_uri and "livewall/static_wallpaper" not in cur_uri:
            self.config.update({"original_static_wallpaper": cur_uri})

        # Alternate filenames (a/b) so Cinnamon immediately reloads even on same blur radius
        self._static_slot = 1 - self._static_slot
        out_file = STATIC_WP_FILE.parent / f"static_wallpaper_{'a' if self._static_slot == 0 else 'b'}.jpg"
        snap_src = STATIC_WP_FILE.parent / "static_src.jpg"

        # Prefer high-res frame via ffmpegthumbnailer (doesn't stall mpv)
        from .library import generate_thumbnail

        ok = generate_thumbnail(video_path, snap_src, size=1920)
        if not ok:
            thumb = self.library.ensure_thumbnail_sync(video_path)
            if not thumb:
                return
            snap_src = thumb

        if gen is not None and gen != self._static_sync_gen:
            return

        rendered = render_blurred_wallpaper(
            snap_src,
            blur_radius=blur_radius,
            target_w=self.windows.width,
            target_h=self.windows.height,
            out_path=out_file,
        )
        if rendered and (gen is None or gen == self._static_sync_gen):
            set_static_bg_uri(rendered.as_uri())
            logger.info("Synced blurred static wallpaper -> %s", rendered.name)

    def _ordered_paths(self) -> list[str]:
        cfg = self.config.snapshot()
        items = self.library.get_items(favorites=cfg["favorites"])
        return [it["path"] for it in items]

    def step_wallpaper(self, delta: int) -> str | None:
        paths = self._ordered_paths()
        if not paths:
            return None
        cur = self.config.get("current_wallpaper")
        if cur in paths:
            idx = (paths.index(cur) + delta) % len(paths)
        else:
            idx = 0
        chosen = paths[idx]
        self.set_wallpaper(chosen, crossfade=True, sync_static=True)
        return chosen

    def random_wallpaper(self) -> str | None:
        paths = self._ordered_paths()
        if not paths:
            return None
        cur = self.config.get("current_wallpaper")
        candidates = [p for p in paths if p != cur] or paths
        chosen = random.choice(candidates)
        self.set_wallpaper(chosen, crossfade=True, sync_static=True)
        return chosen

    def get_state_payload(self) -> dict[str, Any]:
        cfg = self.config.snapshot()
        cur = cfg.get("current_wallpaper")
        item = self.library.get_item(cur) if cur else None
        smart_paused = (
            bool(cfg["smart_pause_maximized"])
            and (self._smart_max or self._smart_full)
            and not self._smart_pause_override
        )
        smart_muted = (
            (bool(cfg["smart_mute_maximized"]) and (self._smart_max or self._smart_full))
            or (bool(cfg["smart_mute_other_audio"]) and self._smart_other_audio)
        )
        return {
            **cfg,
            "version": __version__,
            "current_title": item["title"] if item else (format_display_title(os.path.basename(cur)) if cur else ""),
            "current_item": item,
            "smart_paused": smart_paused,
            "smart_pause_override": self._smart_pause_override,
            "smart_muted": smart_muted,
            "smart_max": self._smart_max,
            "smart_full": self._smart_full,
            "smart_other_audio": self._smart_other_audio,
            "effective_paused": self._effective_paused,
            "effective_muted": self._effective_muted,
            "hwdec_active": self._current_hwdec or (self.mpv.get_property("hwdec-current") or ""),
            "tray_backend": self.tray.backend,
            "brightness": self.brightness.get_payload(),
            "monitor": {
                "width": self.windows.width,
                "height": self.windows.height,
            },
        }

    def get_telemetry_payload(self) -> dict[str, Any]:
        mpv_t = self.mpv.get_telemetry()
        try:
            rss_mb = round(self._proc.memory_info().rss / (1024 * 1024), 1)
            ncpu = max(1, os.cpu_count() or 1)
            cpu_pct = round(self._proc.cpu_percent(interval=None) / ncpu, 1)
        except Exception:
            rss_mb, cpu_pct = 0.0, 0.0
        return {
            **mpv_t,
            "daemon_rss_mb": rss_mb,
            "daemon_cpu_pct": cpu_pct,
            "smart_paused": self._effective_paused and not bool(self.config.get("is_paused")),
            "smart_other_audio": self._smart_other_audio,
        }

    def _emit_state(self) -> None:
        self.ipc.broadcast_event("state", self.get_state_payload())

    def _refresh_tray(self) -> None:
        cfg = self.config.snapshot()
        items = self.library.get_items(favorites=cfg["favorites"])
        favs = [it for it in items if it["favorite"]]
        self.tray.update(self.get_state_payload(), favs)

    def _spawn_ui(self, section: str | None = None) -> None:
        launcher = APP_ROOT / "bin" / "livewall"
        cmd = [str(launcher), "--ui-only"]
        if section in ("display", "playback", "smart", "performance", "system"):
            cmd.extend(["--section", section])
        try:
            subprocess.Popen(
                cmd,
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if section:
                self.ipc.broadcast_event("navigate", {"view": "settings", "tab": section})
        except OSError as exc:
            logger.warning("Failed to spawn UI: %s", exc)

    def _handle_tray_action(self, action: str, args: dict[str, Any]) -> None:
        if action == "open_ui":
            self._spawn_ui(section=args.get("section"))
        elif action == "quit":
            self.shutdown()
        else:
            self._dispatch_main(action, args)

    def _dispatch_main(self, cmd: str, args: dict[str, Any]) -> dict[str, Any]:
        cfg = self.config.snapshot()

        if cmd == "ping":
            return {"pong": True, "pid": os.getpid()}
        if cmd == "get_state":
            return self.get_state_payload()
        if cmd == "get_library":
            return {"items": self.library.get_items(favorites=cfg["favorites"])}
        if cmd == "get_telemetry":
            return self.get_telemetry_payload()
        if cmd == "get_brightness":
            return self.brightness.get_payload()
        if cmd == "refresh_brightness":
            return self.brightness.request_refresh()
        if cmd == "set_brightness":
            return self.brightness.set_brightness(
                args.get("value"),
                display_id=args.get("display_id"),
            )
        if cmd == "step_brightness":
            try:
                delta = int(round(float(args.get("delta", 5))))
            except (TypeError, ValueError):
                delta = 5
            return self.brightness.step_brightness(
                delta,
                display_id=args.get("display_id"),
            )
        if cmd == "open_ui":
            self._spawn_ui(section=args.get("section"))
            return {"opened": True}
        if cmd == "set_wallpaper":
            path = str(args.get("path", ""))
            ok = self.set_wallpaper(path, crossfade=True, sync_static=True)
            return {"ok": ok, "state": self.get_state_payload()}
        if cmd == "next":
            self.step_wallpaper(1)
            return self.get_state_payload()
        if cmd == "prev":
            self.step_wallpaper(-1)
            return self.get_state_payload()
        if cmd == "random":
            self.random_wallpaper()
            return self.get_state_payload()
        if cmd == "toggle_pause":
            if self._effective_paused:
                # Resume — even if Smart Pause was holding playback
                if self._smart_max or self._smart_full:
                    self._smart_pause_override = True
                self.config.update({"is_paused": False})
            else:
                self._smart_pause_override = False
                self.config.update({"is_paused": True})
            self._apply_effective_state(fade_audio=True)
            self._emit_state()
            return self.get_state_payload()
        if cmd == "set_paused":
            want_pause = bool(args.get("paused", False))
            if want_pause:
                self._smart_pause_override = False
            elif self._smart_max or self._smart_full:
                self._smart_pause_override = True
            self.config.update({"is_paused": want_pause})
            self._apply_effective_state(fade_audio=True)
            self._emit_state()
            return self.get_state_payload()
        if cmd == "toggle_mute":
            self.config.update({"is_mute": not bool(cfg["is_mute"])})
            self._apply_effective_state(fade_audio=True)
            self._emit_state()
            return self.get_state_payload()
        if cmd == "set_volume":
            vol = int(max(0, min(100, round(float(args.get("volume", cfg["volume"]))))))
            patch: dict[str, Any] = {"volume": vol}
            if vol > 0 and cfg["is_mute"]:
                patch["is_mute"] = False
            self.config.update(patch)
            self._apply_effective_state(fade_audio=False)
            self._emit_state()
            return self.get_state_payload()
        if cmd == "set_speed":
            new_cfg = self.config.update({"speed": args.get("speed", 1.0)})
            self.mpv.set_speed(new_cfg["speed"])
            self._emit_state()
            return self.get_state_payload()
        if cmd == "set_fit_mode":
            new_cfg = self.config.update({"fit_mode": args.get("fit_mode", "cover")})
            self.mpv.set_fit_mode(new_cfg["fit_mode"])
            self._emit_state()
            return self.get_state_payload()
        if cmd == "toggle_favorite":
            raw_path = str(args.get("path", ""))
            real = os.path.realpath(raw_path)
            favs = list(cfg["favorites"])
            if real in favs:
                favs.remove(real)
            elif os.path.isfile(real):
                favs.append(real)
            self.config.update({"favorites": favs})
            items = self.library.get_items(favorites=favs)
            self._refresh_tray()
            self.ipc.broadcast_event("library", {"items": items})
            self._emit_state()
            return {"favorites": favs, "items": items}
        if cmd == "update_settings":
            patch = args.get("patch") if isinstance(args.get("patch"), dict) else args
            allowed = {
                "loop",
                "fit_mode",
                "speed",
                "volume",
                "is_mute",
                "fade_duration_sec",
                "audio_fade_ms",
                "smart_pause_maximized",
                "smart_pause_mode",
                "smart_mute_maximized",
                "smart_mute_other_audio",
                "sync_static_wallpaper",
                "static_blur_radius",
                "perf_profile",
                "hwdec",
                "fps_cap",
                "show_tray",
                "autostart",
                "sort_by",
            }
            clean_patch = {k: v for k, v in patch.items() if k in allowed}
            new_cfg = self.config.update(clean_patch)

            if "loop" in clean_patch:
                self.mpv.set_loop(new_cfg["loop"])
            if "fit_mode" in clean_patch:
                self.mpv.set_fit_mode(new_cfg["fit_mode"])
            if "speed" in clean_patch:
                self.mpv.set_speed(new_cfg["speed"])
            if any(k in clean_patch for k in ("perf_profile", "hwdec", "fps_cap")):
                self.mpv.apply_performance(
                    new_cfg["perf_profile"], new_cfg["hwdec"], new_cfg["fps_cap"]
                )
            if "show_tray" in clean_patch:
                self.tray.set_visible(new_cfg["show_tray"])
            if "autostart" in clean_patch:
                sync_autostart_entry(new_cfg["autostart"])
            if any(k in clean_patch for k in ("static_blur_radius", "sync_static_wallpaper")):
                if new_cfg["sync_static_wallpaper"] and new_cfg.get("current_wallpaper"):
                    self._schedule_static_sync(
                        new_cfg["current_wallpaper"], new_cfg["static_blur_radius"]
                    )

            self._apply_effective_state(fade_audio=False)
            self._emit_state()
            return self.get_state_payload()
        if cmd == "add_folder":
            folder = os.path.abspath(os.path.expanduser(str(args.get("folder", ""))))
            if not os.path.isdir(folder):
                raise ValueError(f"Folder does not exist: {folder}")
            folders = list(cfg["folders"])
            if folder not in folders:
                folders.append(folder)
            new_cfg = self.config.update({"folders": folders})
            items = self.library.scan(new_cfg["folders"], new_cfg["favorites"], background_enrich=True)
            self._refresh_tray()
            self.ipc.broadcast_event("library", {"items": items})
            self._emit_state()
            return {"folders": folders, "items": items}
        if cmd == "remove_folder":
            folder = os.path.abspath(os.path.expanduser(str(args.get("folder", ""))))
            folders = [f for f in cfg["folders"] if f != folder]
            if not folders:
                raise ValueError("At least one wallpaper folder must remain")
            new_cfg = self.config.update({"folders": folders})
            items = self.library.scan(new_cfg["folders"], new_cfg["favorites"], background_enrich=True)
            self._refresh_tray()
            self.ipc.broadcast_event("library", {"items": items})
            self._emit_state()
            return {"folders": folders, "items": items}
        if cmd == "import_files":
            paths = args.get("paths") or []
            dest = str(args.get("dest_folder") or (cfg["folders"][0] if cfg["folders"] else DEFAULT_WALLPAPER_DIR))
            imported = self.library.import_files([str(p) for p in paths], dest_folder=dest)
            items = self.library.scan(cfg["folders"], cfg["favorites"], background_enrich=True)
            self._refresh_tray()
            self.ipc.broadcast_event("library", {"items": items})
            return {"imported": imported, "items": items}
        if cmd == "trash_wallpaper":
            target = str(args.get("path", ""))
            real = os.path.realpath(target)
            ok = self.library.trash_wallpaper(real, cfg["folders"])
            if not ok:
                raise RuntimeError("Failed to move file to Trash")
            favs = [f for f in cfg["favorites"] if f != real]
            self.config.update({"favorites": favs})
            items = self.library.scan(cfg["folders"], favs, background_enrich=True)
            if cfg.get("current_wallpaper") == real:
                nxt = items[0]["path"] if items else None
                if nxt:
                    self.set_wallpaper(nxt, crossfade=True, sync_static=True)
                else:
                    self.config.update({"current_wallpaper": None})
            self._refresh_tray()
            self.ipc.broadcast_event("library", {"items": items})
            self._emit_state()
            return {"trashed": real, "items": items}
        if cmd == "sync_static_now":
            cur = cfg.get("current_wallpaper")
            if cur and os.path.isfile(cur):
                threading.Thread(
                    target=self._sync_static_worker,
                    args=(cur, int(cfg.get("static_blur_radius", 8)), None),
                    daemon=True,
                ).start()
                return {"started": True}
            return {"started": False}
        if cmd == "rescan":
            items = self.library.scan(cfg["folders"], cfg["favorites"], background_enrich=True)
            self._refresh_tray()
            self.ipc.broadcast_event("library", {"items": items})
            return {"items": items}
        if cmd == "reveal_file":
            target = str(args.get("path", ""))
            return {"ok": reveal_in_file_manager(target)}
        if cmd == "restore_static_wallpaper":
            orig = self.config.get("original_static_wallpaper")
            if orig and "livewall/static_wallpaper" not in orig:
                return {"ok": set_static_bg_uri(orig), "uri": orig}
            return {"ok": False, "uri": None}
        if cmd == "quit":
            GLib.idle_add(self.shutdown)
            return {"quitting": True}

        raise ValueError(f"Unknown command: {cmd}")

    def _handle_ipc(self, cmd: str, args: dict[str, Any]) -> dict[str, Any]:
        # Fast read-only calls can execute directly off main thread
        if cmd in ("ping", "get_state", "get_library", "get_telemetry", "get_brightness"):
            return self._dispatch_main(cmd, args)

        done = threading.Event()
        box: dict[str, Any] = {}

        def _run() -> bool:
            try:
                box["res"] = self._dispatch_main(cmd, args)
            except Exception as exc:
                box["err"] = exc
            finally:
                done.set()
            return False

        GLib.idle_add(_run)
        if not done.wait(timeout=15.0):
            raise TimeoutError(f"Daemon timed out executing '{cmd}'")
        if "err" in box:
            raise box["err"]
        return box.get("res") or {}

    def shutdown(self) -> bool:
        if self._quitting:
            return False
        self._quitting = True
        logger.info("Shutting down LiveWall daemon")
        if self._fade_fallback_timer is not None:
            GLib.source_remove(self._fade_fallback_timer)
            self._fade_fallback_timer = None
        if self._static_debounce_timer is not None:
            GLib.source_remove(self._static_debounce_timer)
            self._static_debounce_timer = None
        if self._tray_refresh_timer is not None:
            GLib.source_remove(self._tray_refresh_timer)
            self._tray_refresh_timer = None
        self._static_sync_gen += 1
        try:
            self.brightness.shutdown()
        except Exception:
            pass
        try:
            self.smart.stop()
        except Exception:
            pass
        try:
            self.ipc.stop()
        except Exception:
            pass
        try:
            self.tray.destroy()
        except Exception:
            pass
        try:
            self.mpv.close()
        except Exception:
            pass
        try:
            self.windows.destroy()
        except Exception:
            pass
        try:
            self.library.shutdown()
        except Exception:
            pass
        Gtk.main_quit()
        return False


def main() -> int:
    _setup_logging()
    if is_daemon_running():
        logger.info("LiveWall daemon is already running.")
        return 0

    daemon = LiveWallDaemon()
    daemon.start()

    def _sig_handler(_signum, _frame):
        GLib.idle_add(daemon.shutdown)

    signal.signal(signal.SIGTERM, _sig_handler)
    signal.signal(signal.SIGINT, _sig_handler)

    try:
        Gtk.main()
    except KeyboardInterrupt:
        daemon.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
