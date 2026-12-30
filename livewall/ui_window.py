"""GTK 3 + WebKit2GTK 4.1 Manager UI window (exits cleanly to free RAM when closed)."""

from __future__ import annotations

import json
import logging
import os

# Prevent WebKit2GTK 4.1 DMA-BUF / GPU compositing freezes & high CPU on NVIDIA X11
os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
os.environ.setdefault("WEBKIT_DISABLE_COMPOSITING_MODE", "1")

import signal
import sys
import threading
import urllib.parse
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, Gio, GLib, Gtk, WebKit2

from . import APP_NAME
from .constants import (
    ICON_PATH,
    INSTALLED_ICON_FILE,
    UI_DIR,
    UI_PID_FILE,
    VIDEO_EXTENSIONS,
    ensure_runtime_dirs,
)
from .ipc import send_command, subscribe_events
from .library import resolve_safe_thumb_path

logger = logging.getLogger("livewall.ui")


def _try_focus_existing_ui() -> bool:
    """If another UI instance is already running, signal it to present() and exit."""
    if not UI_PID_FILE.exists():
        return False
    try:
        pid = int(UI_PID_FILE.read_text(encoding="utf-8").strip())
        if pid == os.getpid():
            return False
        os.kill(pid, signal.SIGUSR1)
        return True
    except (ValueError, ProcessLookupError, PermissionError):
        try:
            UI_PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _write_pid_file() -> None:
    try:
        UI_PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        UI_PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def _remove_pid_file() -> None:
    try:
        if UI_PID_FILE.exists() and UI_PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
            UI_PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass


class LiveWallUIWindow:
    """On-demand desktop gallery & settings UI communicating with livewall-daemon over IPC."""

    def __init__(self, initial_section: str | None = None) -> None:
        ensure_runtime_dirs()
        self._stop_events = threading.Event()
        self._sub_thread: threading.Thread | None = None
        self._initial_section = initial_section
        self._closing = False

        self.window = Gtk.Window(title=APP_NAME)
        self.window.set_wmclass("livewall", "LiveWall")
        self.window.set_default_size(1180, 760)
        self.window.set_size_request(860, 560)
        self.window.set_position(Gtk.WindowPosition.CENTER)

        # Solid Studio Dark background prevents white flash while WebKit paints frame 0
        bg_rgba = Gdk.RGBA()
        bg_rgba.parse("#0B0C0E")
        self.window.override_background_color(Gtk.StateFlags.NORMAL, bg_rgba)

        icon_file = INSTALLED_ICON_FILE if INSTALLED_ICON_FILE.is_file() else ICON_PATH
        if icon_file.is_file():
            try:
                self.window.set_icon_from_file(str(icon_file))
            except Exception:
                pass

        # WebKit2 Context with custom secure media URI scheme for thumbnails
        ctx = WebKit2.WebContext.get_default()
        try:
            ctx.register_uri_scheme("livewall-media", self._handle_media_scheme)
        except Exception as exc:
            logger.warning("register_uri_scheme failed: %s", exc)

        ucm = WebKit2.UserContentManager()
        ucm.register_script_message_handler("livewall")
        ucm.connect("script-message-received::livewall", self._on_js_message)

        self.webview = WebKit2.WebView.new_with_user_content_manager(ucm)
        self.webview.set_background_color(bg_rgba)

        settings = self.webview.get_settings()
        settings.set_enable_developer_extras(False)
        settings.set_enable_write_console_messages_to_stdout(False)
        settings.set_enable_smooth_scrolling(False)
        settings.set_allow_file_access_from_file_urls(True)
        settings.set_enable_back_forward_navigation_gestures(False)
        if hasattr(WebKit2, "HardwareAccelerationPolicy"):
            try:
                settings.set_hardware_acceleration_policy(
                    WebKit2.HardwareAccelerationPolicy.NEVER
                )
            except Exception:
                pass

        # Suppress browser context menu on production studio app
        self.webview.connect("context-menu", lambda *_a: True)

        # Native GTK Drag & Drop for video files from Nemo (single target avoids double fire)
        uri_target = Gtk.TargetEntry.new("text/uri-list", 0, 0)
        self.webview.drag_dest_set(Gtk.DestDefaults.ALL, [uri_target], Gdk.DragAction.COPY)
        self.webview.connect("drag-motion", self._on_drag_motion)
        self.webview.connect("drag-leave", self._on_drag_leave)
        self.webview.connect("drag-data-received", self._on_drag_data_received)

        self.window.connect("delete-event", self._on_delete_event)
        self.window.connect("destroy", self._on_destroy)
        self.window.add(self.webview)
        self.webview.connect("load-changed", self._on_load_changed)

        index_uri = (UI_DIR / "index.html").resolve().as_uri()
        self.webview.load_uri(index_uri)

        # Start daemon event subscription thread
        self._sub_thread = threading.Thread(
            target=self._event_loop, name="livewall-ui-events", daemon=True
        )
        self._sub_thread.start()

    def show(self) -> None:
        self.window.show_all()
        self.window.present()

    def focus(self) -> None:
        self.window.deiconify()
        self.window.present()

    def _handle_media_scheme(self, request: WebKit2.URISchemeRequest) -> None:
        """Serve cached JPEG thumbnails strictly from ~/.cache/livewall/thumbs/."""
        raw_uri = request.get_uri()
        parsed = urllib.parse.urlparse(raw_uri)
        # Support both livewall-media://thumb/<hash>.jpg and livewall-media://<hash>.jpg
        name = parsed.path.lstrip("/") if parsed.path.strip("/") else parsed.netloc
        safe_path = resolve_safe_thumb_path(name)
        if not safe_path:
            err = GLib.Error("Thumbnail not found")
            request.finish_error(err)
            return
        try:
            data = safe_path.read_bytes()
            stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
            request.finish(stream, len(data), "image/jpeg")
        except Exception as exc:
            request.finish_error(GLib.Error(str(exc)))

    def _emit_js(self, kind: str, payload: dict[str, Any]) -> None:
        if self._closing:
            return
        encoded = json.dumps({"kind": kind, "payload": payload}, ensure_ascii=False)
        script = f"window.__livewallDispatch && window.__livewallDispatch({encoded});"
        GLib.idle_add(self._run_js_idle, script)

    def _run_js_idle(self, script: str) -> bool:
        if not self._closing:
            try:
                self.webview.evaluate_javascript(script, -1, None, None, None, None, None)
            except AttributeError:
                self.webview.run_javascript(script, None, None, None)
        return False

    def _event_loop(self) -> None:
        subscribe_events(
            on_event=lambda ev, data: self._emit_js("event", {"event": ev, "data": data}),
            stop_event=self._stop_events,
        )

    def _on_js_message(self, _ucm: WebKit2.UserContentManager, js_result: WebKit2.JavascriptResult) -> None:
        try:
            raw = js_result.get_js_value().to_string()
            msg = json.loads(raw)
        except Exception as exc:
            logger.debug("Invalid JS message: %s", exc)
            return

        req_id = msg.get("id")
        cmd = str(msg.get("cmd", ""))
        args = msg.get("args") or {}

        # UI-local native GTK dialogs
        if cmd == "pick_import_files":
            self._pick_import_files(req_id)
            return
        if cmd == "pick_folder":
            self._pick_folder(req_id)
            return

        # Forward to daemon IPC in a worker thread so UI stays 60fps responsive
        def _worker() -> None:
            try:
                res = send_command(cmd, args, timeout=10.0)
                self._emit_js("reply", {"id": req_id, "ok": True, "result": res})
            except Exception as exc:
                self._emit_js("reply", {"id": req_id, "ok": False, "error": str(exc)})

        threading.Thread(target=_worker, daemon=True).start()

    def _pick_import_files(self, req_id: Any) -> None:
        dlg = Gtk.FileChooserDialog(
            title="Import Wallpaper Videos",
            parent=self.window,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            "Import", Gtk.ResponseType.OK,
        )
        dlg.set_select_multiple(True)
        flt = Gtk.FileFilter()
        flt.set_name("Video files (*.mp4, *.mkv, *.webm, *.mov, *.m4v, *.avi)")
        for ext in sorted(VIDEO_EXTENSIONS):
            flt.add_pattern(f"*{ext}")
            flt.add_pattern(f"*{ext.upper()}")
        dlg.add_filter(flt)

        response = dlg.run()
        paths = dlg.get_filenames() if response == Gtk.ResponseType.OK else []
        dlg.destroy()

        if not paths:
            self._emit_js("reply", {"id": req_id, "ok": True, "result": {"imported": []}})
            return

        def _worker() -> None:
            try:
                res = send_command("import_files", {"paths": paths}, timeout=30.0)
                self._emit_js("reply", {"id": req_id, "ok": True, "result": res})
            except Exception as exc:
                self._emit_js("reply", {"id": req_id, "ok": False, "error": str(exc)})

        threading.Thread(target=_worker, daemon=True).start()

    def _pick_folder(self, req_id: Any) -> None:
        dlg = Gtk.FileChooserDialog(
            title="Add Wallpaper Folder",
            parent=self.window,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            "Add Folder", Gtk.ResponseType.OK,
        )
        response = dlg.run()
        folder = dlg.get_filename() if response == Gtk.ResponseType.OK else None
        dlg.destroy()

        if not folder:
            self._emit_js("reply", {"id": req_id, "ok": True, "result": {"cancelled": True}})
            return

        def _worker() -> None:
            try:
                res = send_command("add_folder", {"folder": folder}, timeout=15.0)
                self._emit_js("reply", {"id": req_id, "ok": True, "result": res})
            except Exception as exc:
                self._emit_js("reply", {"id": req_id, "ok": False, "error": str(exc)})

        threading.Thread(target=_worker, daemon=True).start()

    def _on_drag_motion(self, _widget, _context, _x, _y, _time) -> bool:
        self._emit_js("drag", {"active": True})
        return True

    def _on_drag_leave(self, _widget, _context, _time) -> None:
        self._emit_js("drag", {"active": False})

    def _on_drag_data_received(self, _widget, context, _x, _y, selection, _info, time_val) -> None:
        self._emit_js("drag", {"active": False})
        uris = selection.get_uris() or []
        paths: list[str] = []
        for uri in uris:
            try:
                filename, _host = GLib.filename_from_uri(uri)
                if filename and Path(filename).suffix.lower() in VIDEO_EXTENSIONS:
                    paths.append(filename)
            except Exception:
                continue
        Gtk.drag_finish(context, bool(paths), False, time_val)
        if not paths:
            self._emit_js("toast", {"message": "No supported video files dropped", "type": "warn"})
            return

        def _worker() -> None:
            try:
                res = send_command("import_files", {"paths": paths}, timeout=30.0)
                count = len(res.get("imported") or [])
                self._emit_js("event", {"event": "library", "data": {"items": res.get("items") or []}})
                self._emit_js("toast", {"message": f"Imported {count} video(s)", "type": "ok"})
            except Exception as exc:
                self._emit_js("toast", {"message": f"Import failed: {exc}", "type": "error"})

        threading.Thread(target=_worker, daemon=True).start()

    def _on_load_changed(self, _webview: WebKit2.WebView, load_event: WebKit2.LoadEvent) -> None:
        if load_event == WebKit2.LoadEvent.FINISHED and self._initial_section:
            section = self._initial_section
            self._initial_section = None
            if section in ("display", "playback", "smart", "performance", "system"):
                self._emit_js(
                    "event",
                    {"event": "navigate", "data": {"view": "settings", "tab": section}},
                )

    def _on_delete_event(self, *_args) -> bool:
        self._closing = True
        self._stop_events.set()
        try:
            self.webview.stop_loading()
            self.webview.terminate_web_process()
        except Exception:
            pass
        return False

    def _on_destroy(self, *_args) -> None:
        self._closing = True
        self._stop_events.set()
        try:
            self.webview.terminate_web_process()
        except Exception:
            pass
        _remove_pid_file()
        Gtk.main_quit()


def main(initial_section: str | None = None) -> int:
    ensure_runtime_dirs()
    if _try_focus_existing_ui():
        return 0
    _write_pid_file()

    app = LiveWallUIWindow(initial_section=initial_section)

    def _on_sigusr1(_signum, _frame):
        GLib.idle_add(app.focus)

    def _on_sigterm(_signum, _frame):
        GLib.idle_add(app.window.destroy)

    signal.signal(signal.SIGUSR1, _on_sigusr1)
    signal.signal(signal.SIGTERM, _on_sigterm)

    app.show()
    try:
        Gtk.main()
    except KeyboardInterrupt:
        pass
    finally:
        _remove_pid_file()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
