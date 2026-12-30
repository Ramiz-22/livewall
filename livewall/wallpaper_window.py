"""X11 desktop wallpaper window, multi-DE stacking, crossfade overlay, and static wallpaper sync."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable

import cairo
import gi
from PIL import Image, ImageFilter
from Xlib import X, display as xdisplay
from Xlib.protocol import event as xevent

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkX11", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GdkX11, GLib, Gtk

from .constants import STATIC_WP_FILE

logger = logging.getLogger("livewall.window")

# Desktop-icon window WM_CLASS substrings across popular X11 desktop environments
DESKTOP_WINDOW_CLASSES = (
    "nemo-desktop",
    "nautilus-desktop",
    "caja",
    "pcmanfm",
    "xfdesktop",
)


def detect_desktop_env(xdg_current_desktop: str | None = None) -> str:
    """Return normalized desktop environment key: cinnamon, gnome, mate, xfce, or other."""
    raw = (xdg_current_desktop if xdg_current_desktop is not None else os.environ.get("XDG_CURRENT_DESKTOP", "")).lower()
    if "cinnamon" in raw:
        return "cinnamon"
    if "mate" in raw:
        return "mate"
    if "xfce" in raw:
        return "xfce"
    if "gnome" in raw or "ubuntu" in raw or "budgie" in raw:
        return "gnome"
    return "other"


def _find_monitor_geometry() -> tuple[int, int, int, int]:
    """Return (x, y, width, height) of the primary monitor (fallback to screen)."""
    display = Gdk.Display.get_default()
    if display:
        mon = display.get_primary_monitor() or display.get_monitor(0)
        if mon:
            geo = mon.get_geometry()
            return geo.x, geo.y, geo.width, geo.height
    screen = Gdk.Screen.get_default()
    if screen:
        return 0, 0, screen.get_width(), screen.get_height()
    return 0, 0, 1920, 1080


def _apply_click_through_hints(win: Gtk.Window) -> None:
    win.set_decorated(False)
    win.set_resizable(False)
    win.set_skip_taskbar_hint(True)
    win.set_skip_pager_hint(True)
    win.set_accept_focus(False)
    win.set_focus_on_map(False)
    win.set_keep_below(True)
    win.set_type_hint(Gdk.WindowTypeHint.DESKTOP)
    win.stick()


def _clear_input_shape(win: Gtk.Window) -> None:
    gdk_win = win.get_window()
    if gdk_win:
        try:
            gdk_win.input_shape_combine_region(cairo.Region(), 0, 0)
        except Exception as exc:
            logger.debug("input_shape_combine_region failed: %s", exc)


def _find_desktop_icon_xid(dpy: xdisplay.Display) -> int | None:
    """Locate the desktop-icon top-level window XID across Cinnamon/GNOME/MATE/XFCE/LXDE."""
    root = dpy.screen().root
    wm_class_atom = dpy.intern_atom("WM_CLASS")

    def _is_desktop_win(win) -> bool:
        try:
            prop = win.get_full_property(wm_class_atom, X.AnyPropertyType)
            if prop and prop.value:
                raw = prop.value.decode("utf-8", errors="ignore").lower()
                if any(cls in raw for cls in DESKTOP_WINDOW_CLASSES):
                    g = win.get_geometry()
                    return g.width >= 200 and g.height >= 200
        except Exception:
            pass
        return False

    try:
        cl_atom = dpy.intern_atom("_NET_CLIENT_LIST")
        cl = root.get_full_property(cl_atom, X.AnyPropertyType)
        if cl and cl.value:
            for xid in cl.value:
                w = dpy.create_resource_object("window", int(xid))
                if _is_desktop_win(w):
                    return int(xid)
        for w in root.query_tree().children:
            if _is_desktop_win(w):
                return int(w.id)
    except Exception as exc:
        logger.debug("desktop icon window lookup failed: %s", exc)
    return None


def _run_quiet(cmd: list[str], timeout: float = 3.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout)
    except Exception as exc:
        logger.debug("command %s failed: %s", cmd[0], exc)
        return None


def get_static_bg_uri() -> str | None:
    """Read current static desktop wallpaper URI for the active desktop environment."""
    de = detect_desktop_env()
    if de == "cinnamon" and shutil.which("gsettings"):
        res = _run_quiet(["gsettings", "get", "org.cinnamon.desktop.background", "picture-uri"])
        return res.stdout.strip().strip("'\"") if (res and res.returncode == 0) else None
    if de == "gnome" and shutil.which("gsettings"):
        res = _run_quiet(["gsettings", "get", "org.gnome.desktop.background", "picture-uri"])
        return res.stdout.strip().strip("'\"") if (res and res.returncode == 0) else None
    if de == "mate" and shutil.which("gsettings"):
        res = _run_quiet(["gsettings", "get", "org.mate.background", "picture-filename"])
        if res and res.returncode == 0:
            val = res.stdout.strip().strip("'\"")
            return Path(val).as_uri() if val.startswith("/") else val
    return None


def set_static_bg_uri(uri: str) -> bool:
    """Apply static wallpaper URI/path across Cinnamon, GNOME, MATE, and XFCE."""
    de = detect_desktop_env()
    local_path = uri[7:] if uri.startswith("file://") else uri

    if de == "cinnamon" and shutil.which("gsettings"):
        res = _run_quiet(["gsettings", "set", "org.cinnamon.desktop.background", "picture-uri", uri])
        return bool(res and res.returncode == 0)
    if de == "gnome" and shutil.which("gsettings"):
        r1 = _run_quiet(["gsettings", "set", "org.gnome.desktop.background", "picture-uri", uri])
        _run_quiet(["gsettings", "set", "org.gnome.desktop.background", "picture-uri-dark", uri])
        return bool(r1 and r1.returncode == 0)
    if de == "mate" and shutil.which("gsettings"):
        res = _run_quiet(["gsettings", "set", "org.mate.background", "picture-filename", local_path])
        return bool(res and res.returncode == 0)
    if de == "xfce" and shutil.which("xfconf-query"):
        listing = _run_quiet(["xfconf-query", "-c", "xfce4-desktop", "-l"])
        if listing and listing.returncode == 0:
            ok = False
            for line in listing.stdout.splitlines():
                if line.endswith("/last-image"):
                    r = _run_quiet(["xfconf-query", "-c", "xfce4-desktop", "-p", line.strip(), "-s", local_path])
                    ok = ok or bool(r and r.returncode == 0)
            return ok
    return False


# Backwards-compatible aliases
_gsettings_get_bg_uri = get_static_bg_uri
_gsettings_set_bg_uri = set_static_bg_uri
_find_nemo_desktop_xid = _find_desktop_icon_xid


def render_blurred_wallpaper(
    src_image: Path,
    blur_radius: int = 8,
    target_w: int = 1920,
    target_h: int = 1080,
    out_path: Path | None = None,
) -> Path | None:
    """Create a cover-cropped, Gaussian-blurred JPEG for the static desktop background."""
    dst = out_path or STATIC_WP_FILE
    if not src_image.is_file():
        return None
    try:
        with Image.open(src_image) as img:
            rgb = img.convert("RGB")
            iw, ih = rgb.size
            if iw <= 0 or ih <= 0:
                return None
            scale = max(target_w / iw, target_h / ih)
            nw, nh = max(target_w, int(round(iw * scale))), max(target_h, int(round(ih * scale)))
            resized = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
            left = (nw - target_w) // 2
            top = (nh - target_h) // 2
            cropped = resized.crop((left, top, left + target_w, top + target_h))
            if blur_radius > 0:
                cropped = cropped.filter(ImageFilter.GaussianBlur(radius=float(blur_radius)))
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_suffix(".tmp.jpg")
            cropped.save(tmp, format="JPEG", quality=88, optimize=True)
            os.replace(tmp, dst)
            return dst
    except Exception as exc:
        logger.warning("Failed to render blurred static wallpaper: %s", exc)
        return None


class WallpaperWindows:
    """Manages the X11 libmpv canvas window and RGBA crossfade overlay window."""

    def __init__(self) -> None:
        self.x, self.y, self.width, self.height = _find_monitor_geometry()
        self._fade_pixbuf: GdkPixbuf.Pixbuf | None = None
        self._fade_alpha: float = 0.0
        self._fade_fit_mode: str = "cover"
        self._fade_timer_id: int | None = None
        self._fade_start_time: float = 0.0
        self._fade_duration: float = 0.5
        self._fade_on_done: Callable[[], None] | None = None

        # 1. Canvas window (non-alpha RGB visual for fast X11 EGL hardware decoding)
        self.canvas_win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.canvas_win.set_title("LiveWall Canvas")
        self.canvas_win.set_wmclass("livewall-canvas", "LiveWall")
        _apply_click_through_hints(self.canvas_win)
        self.canvas_win.set_default_size(self.width, self.height)
        self.canvas_win.move(self.x, self.y)

        self.drawing_area = Gtk.DrawingArea()
        self.drawing_area.set_size_request(self.width, self.height)
        self.drawing_area.set_app_paintable(True)
        self.drawing_area.connect("draw", self._on_canvas_draw)
        self.canvas_win.add(self.drawing_area)

        # 2. Crossfade overlay window (RGBA visual for smooth 60fps Cairo alpha fade)
        self.fade_win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.fade_win.set_title("LiveWall Transition")
        self.fade_win.set_wmclass("livewall-fade", "LiveWall")
        _apply_click_through_hints(self.fade_win)
        self.fade_win.set_app_paintable(True)
        screen = self.fade_win.get_screen()
        rgba_visual = screen.get_rgba_visual() if screen else None
        if rgba_visual:
            self.fade_win.set_visual(rgba_visual)
        self.fade_win.set_default_size(self.width, self.height)
        self.fade_win.move(self.x, self.y)
        self.fade_area = Gtk.DrawingArea()
        self.fade_area.set_app_paintable(True)
        self.fade_area.connect("draw", self._on_fade_draw)
        self.fade_win.add(self.fade_area)

        self.canvas_win.show_all()
        self.canvas_win.move(self.x, self.y)
        self.canvas_win.resize(self.width, self.height)
        _clear_input_shape(self.canvas_win)
        self.drawing_area.realize()
        da_win = self.drawing_area.get_window()
        if da_win:
            try:
                da_win.input_shape_combine_region(cairo.Region(), 0, 0)
            except Exception:
                pass
        Gdk.Display.get_default().sync()

        if screen:
            screen.connect("size-changed", self._on_screen_changed)
            screen.connect("monitors-changed", self._on_screen_changed)

        self.ensure_stacking()
        GLib.timeout_add(150, lambda: (self.ensure_stacking(), False)[1])
        GLib.timeout_add(600, lambda: (self.ensure_stacking(), False)[1])

    @property
    def mpv_wid(self) -> int:
        gdk_win = self.drawing_area.get_window()
        if gdk_win is None:
            self.drawing_area.realize()
            gdk_win = self.drawing_area.get_window()
        return int(gdk_win.get_xid())

    @property
    def own_xids(self) -> set[int]:
        ids: set[int] = set()
        for w in (self.canvas_win, self.fade_win):
            gw = w.get_window()
            if gw:
                try:
                    ids.add(int(gw.get_xid()))
                except Exception:
                    pass
        return ids

    def _on_canvas_draw(self, _widget: Gtk.Widget, cr: cairo.Context) -> bool:
        cr.set_source_rgb(0.0, 0.0, 0.0)
        cr.paint()
        return False

    def _on_fade_draw(self, _widget: Gtk.Widget, cr: cairo.Context) -> bool:
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.0)
        cr.paint()
        pb = self._fade_pixbuf
        if pb is not None and self._fade_alpha > 0.005:
            cr.set_operator(cairo.OPERATOR_OVER)
            iw, ih = pb.get_width(), pb.get_height()
            ww, wh = self.width, self.height
            if iw > 0 and ih > 0 and ww > 0 and wh > 0:
                if self._fade_fit_mode == "stretch":
                    sx, sy = ww / iw, wh / ih
                    ox, oy = 0.0, 0.0
                elif self._fade_fit_mode == "contain":
                    s = min(ww / iw, wh / ih)
                    sx = sy = s
                    ox = (ww - iw * s) / 2.0
                    oy = (wh - ih * s) / 2.0
                else:
                    s = max(ww / iw, wh / ih)
                    sx = sy = s
                    ox = (ww - iw * s) / 2.0
                    oy = (wh - ih * s) / 2.0
                cr.save()
                cr.translate(ox, oy)
                cr.scale(sx, sy)
                Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
                cr.paint_with_alpha(self._fade_alpha)
                cr.restore()
        return True

    def _on_screen_changed(self, *_args) -> None:
        self.x, self.y, self.width, self.height = _find_monitor_geometry()
        for win in (self.canvas_win, self.fade_win):
            win.move(self.x, self.y)
            win.resize(self.width, self.height)
            _clear_input_shape(win)
        self.ensure_stacking()

    def ensure_stacking(self) -> None:
        """Keep canvas below fade overlay and both strictly below desktop icons via _NET_RESTACK_WINDOW."""
        try:
            dpy = xdisplay.Display()
            try:
                root = dpy.screen().root
                restack_atom = dpy.intern_atom("_NET_RESTACK_WINDOW")
                desktop_xid = _find_desktop_icon_xid(dpy)
                c_gw = self.canvas_win.get_window()
                f_gw = self.fade_win.get_window()
                c_xid = int(c_gw.get_xid()) if c_gw else None
                f_xid = int(f_gw.get_xid()) if (f_gw and self.fade_win.get_visible()) else None

                def _restack(win_xid: int, sibling_xid: int, mode: int) -> None:
                    ev = xevent.ClientMessage(
                        window=win_xid,
                        client_type=restack_atom,
                        data=(32, [2, int(sibling_xid), mode, 0, 0]),
                    )
                    root.send_event(
                        ev,
                        event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask,
                    )

                if c_xid:
                    _restack(c_xid, desktop_xid or 0, X.Below)
                if f_xid:
                    if desktop_xid:
                        _restack(f_xid, desktop_xid, X.Below)
                    elif c_xid:
                        _restack(f_xid, c_xid, X.Above)
                dpy.sync()
            finally:
                dpy.close()
        except Exception as exc:
            logger.debug("ensure_stacking error: %s", exc)

    def set_visible(self, visible: bool) -> None:
        if visible:
            self.canvas_win.show_all()
            self.canvas_win.move(self.x, self.y)
            self.canvas_win.resize(self.width, self.height)
            _clear_input_shape(self.canvas_win)
            self.ensure_stacking()
        else:
            self.cancel_fade()
            self.canvas_win.hide()

    def show_fade_snapshot(self, image_path: Path, fit_mode: str = "cover") -> bool:
        self.cancel_fade()
        if not image_path.is_file():
            return False
        try:
            self._fade_pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(image_path))
        except Exception as exc:
            logger.debug("Failed to load snapshot %s: %s", image_path, exc)
            return False
        self._fade_fit_mode = fit_mode
        self._fade_alpha = 1.0
        self.fade_win.show_all()
        self.fade_win.move(self.x, self.y)
        self.fade_win.resize(self.width, self.height)
        _clear_input_shape(self.fade_win)
        self.ensure_stacking()
        self.fade_area.queue_draw()
        return True

    def start_fade_out(self, duration_sec: float, on_done: Callable[[], None] | None = None) -> None:
        if not self.fade_win.get_visible() or self._fade_pixbuf is None:
            if on_done:
                on_done()
            return
        if duration_sec <= 0.02:
            self.cancel_fade()
            if on_done:
                on_done()
            return
        if self._fade_timer_id is not None:
            GLib.source_remove(self._fade_timer_id)
            self._fade_timer_id = None
        self._fade_duration = float(duration_sec)
        self._fade_start_time = time.monotonic()
        self._fade_on_done = on_done
        self._fade_timer_id = GLib.timeout_add(16, self._fade_tick)

    def _fade_tick(self) -> bool:
        elapsed = time.monotonic() - self._fade_start_time
        t = min(1.0, elapsed / max(0.01, self._fade_duration))
        eased = 1.0 - (1.0 - t) ** 3
        self._fade_alpha = max(0.0, 1.0 - eased)
        self.fade_area.queue_draw()
        if t >= 1.0:
            self._fade_timer_id = None
            cb = self._fade_on_done
            self._fade_on_done = None
            self.fade_win.hide()
            self._fade_pixbuf = None
            if cb:
                cb()
            return False
        return True

    def cancel_fade(self) -> None:
        if self._fade_timer_id is not None:
            GLib.source_remove(self._fade_timer_id)
            self._fade_timer_id = None
        self._fade_on_done = None
        self._fade_alpha = 0.0
        self._fade_pixbuf = None
        if self.fade_win.get_visible():
            self.fade_win.hide()

    def sync_static_wallpaper(self, image_path: Path, blur_radius: int) -> tuple[bool, str | None]:
        rendered = render_blurred_wallpaper(
            image_path,
            blur_radius=blur_radius,
            target_w=self.width,
            target_h=self.height,
        )
        if not rendered:
            return False, None
        prev = get_static_bg_uri()
        ok = set_static_bg_uri(rendered.as_uri())
        return ok, prev

    def get_current_static_uri(self) -> str | None:
        return get_static_bg_uri()

    def destroy(self) -> None:
        self.cancel_fade()
        for win in (self.fade_win, self.canvas_win):
            try:
                win.destroy()
            except Exception:
                pass
