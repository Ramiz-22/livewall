"""System tray controller with XApp.StatusIcon -> AyatanaAppIndicator3 -> Gtk.StatusIcon fallback."""

from __future__ import annotations

import logging
from typing import Any, Callable

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

XApp = None
try:
    gi.require_version("XApp", "1.0")
    from gi.repository import XApp as _XApp
    XApp = _XApp
except (ValueError, ImportError):
    pass

Ayatana = None
if XApp is None:
    try:
        gi.require_version("AyatanaAppIndicator3", "0.1")
        from gi.repository import AyatanaAppIndicator3 as _Ayatana
        Ayatana = _Ayatana
    except (ValueError, ImportError):
        pass

from .brightness import BRIGHTNESS_PRESETS
from .constants import ICON_PATH, INSTALLED_ICON_FILE

logger = logging.getLogger("livewall.tray")


def _icon_name_or_path() -> str:
    if INSTALLED_ICON_FILE.is_file():
        return str(INSTALLED_ICON_FILE)
    if ICON_PATH.is_file():
        return str(ICON_PATH)
    return "preferences-desktop-wallpaper-symbolic"


class TrayController:
    """Provides a fast system tray icon with quick-switch wallpaper controls across X11 DEs."""

    def __init__(self, on_action: Callable[[str, dict[str, Any]], None]) -> None:
        self._on_action = on_action
        self._backend = "none"
        self._xapp_icon = None
        self._indicator = None
        self._gtk_icon = None
        self._menu: Gtk.Menu | None = None
        self._state: dict[str, Any] = {}
        self._favorites: list[dict[str, Any]] = []
        self._visible = False

        icon_ref = _icon_name_or_path()

        if XApp is not None:
            icon = XApp.StatusIcon()
            icon.set_name("livewall")
            icon.set_icon_name(icon_ref)
            icon.set_tooltip_text("LiveWall")
            icon.connect("activate", self._on_xapp_activate)
            self._xapp_icon = icon
            self._backend = "xapp"
        elif Ayatana is not None:
            ind = Ayatana.Indicator.new(
                "livewall",
                icon_ref,
                Ayatana.IndicatorCategory.APPLICATION_STATUS,
            )
            ind.set_status(Ayatana.IndicatorStatus.PASSIVE)
            ind.set_title("LiveWall")
            self._indicator = ind
            self._backend = "ayatana"
        else:
            try:
                status_icon = Gtk.StatusIcon.new_from_file(icon_ref) if icon_ref.endswith(".svg") else Gtk.StatusIcon.new_from_icon_name(icon_ref)
                status_icon.set_tooltip_text("LiveWall")
                status_icon.connect("activate", lambda *_: self._on_action("open_ui", {}))
                status_icon.connect("popup-menu", self._on_gtk_popup)
                self._gtk_icon = status_icon
                self._backend = "gtk"
            except Exception as exc:
                logger.warning("No system tray backend available: %s", exc)

        self._rebuild_menu()

    @property
    def backend(self) -> str:
        return self._backend

    def _on_xapp_activate(self, _icon, button: int, _time: int) -> None:
        if button == 1:
            self._on_action("open_ui", {})

    def _on_gtk_popup(self, icon: Gtk.StatusIcon, button: int, activate_time: int) -> None:
        if self._menu:
            self._menu.popup(None, None, Gtk.StatusIcon.position_menu, icon, button, activate_time)

    def set_visible(self, visible: bool) -> None:
        self._visible = bool(visible)
        if self._xapp_icon:
            self._xapp_icon.set_visible(self._visible)
        elif self._indicator and Ayatana is not None:
            self._indicator.set_status(
                Ayatana.IndicatorStatus.ACTIVE if self._visible else Ayatana.IndicatorStatus.PASSIVE
            )
        elif self._gtk_icon:
            self._gtk_icon.set_visible(self._visible)

    def update(self, state: dict[str, Any], favorites: list[dict[str, Any]]) -> None:
        self._state = state
        self._favorites = favorites
        title = state.get("current_title") or "No wallpaper"
        status = "Paused"
        if state.get("smart_paused"):
            status = "Smart Paused"
        elif not state.get("effective_paused"):
            status = "Playing"
        hw = state.get("hwdec_active") or ""
        hw_suffix = f" · {hw.upper()}" if hw and hw != "none" else ""
        br = state.get("brightness") or {}
        br_suffix = (
            f" · Brightness {br['primary']}%"
            if br.get("available") and br.get("primary") is not None
            else ""
        )
        tooltip = f"LiveWall — {title}\n{status}{hw_suffix}{br_suffix}"

        if self._xapp_icon:
            self._xapp_icon.set_tooltip_text(tooltip)
        elif self._gtk_icon:
            self._gtk_icon.set_tooltip_text(tooltip)
        self._rebuild_menu()

    def _item(
        self,
        label: str,
        action: str,
        args: dict[str, Any] | None = None,
        sensitive: bool = True,
    ) -> Gtk.MenuItem:
        mi = Gtk.MenuItem(label=label)
        mi.set_sensitive(sensitive)
        if sensitive:
            mi.connect("activate", lambda *_: self._on_action(action, args or {}))
        return mi

    def _rebuild_menu(self) -> None:
        if self._backend == "none":
            return
        menu = Gtk.Menu()
        st = self._state

        title = st.get("current_title") or "No Wallpaper Selected"
        if len(title) > 36:
            title = title[:35] + "…"
        header = Gtk.MenuItem(label=f"●  {title}" if not st.get("effective_paused") else f"❚❚  {title}")
        header.set_sensitive(False)
        menu.append(header)
        menu.append(Gtk.SeparatorMenuItem())

        pause_label = "Resume Playback" if st.get("effective_paused") else "Pause Playback"
        mute_label = "Unmute Audio" if st.get("is_mute") else "Mute Audio"
        menu.append(self._item(pause_label, "toggle_pause"))
        menu.append(self._item(mute_label, "toggle_mute"))

        br = st.get("brightness") or {}
        br_avail = bool(br.get("available"))
        br_val = br.get("primary")
        br_label = f"Brightness ({br_val}%)" if br_avail and br_val is not None else "Brightness"
        br_root = Gtk.MenuItem(label=br_label)
        br_menu = Gtk.Menu()
        if br_avail:
            br_menu.append(self._item("Increase (+10%)", "step_brightness", {"delta": 10}))
            br_menu.append(self._item("Decrease (−10%)", "step_brightness", {"delta": -10}))
            br_menu.append(Gtk.SeparatorMenuItem())
            for preset_label, preset_val in BRIGHTNESS_PRESETS:
                lbl = f"{preset_label} ({preset_val}%)"
                if br_val == preset_val:
                    lbl = f"✓  {lbl}"
                br_menu.append(self._item(lbl, "set_brightness", {"value": preset_val}))
        else:
            unavail = Gtk.MenuItem(label="No controllable display found")
            unavail.set_sensitive(False)
            br_menu.append(unavail)
        br_menu.append(Gtk.SeparatorMenuItem())
        br_menu.append(self._item("Display Settings…", "open_ui", {"section": "display"}))
        br_menu.show_all()
        br_root.set_submenu(br_menu)
        menu.append(br_root)

        menu.append(Gtk.SeparatorMenuItem())
        menu.append(self._item("Next Wallpaper", "next"))
        menu.append(self._item("Previous Wallpaper", "prev"))
        menu.append(self._item("Random Wallpaper", "random"))

        fav_root = Gtk.MenuItem(label=f"Favorites ({len(self._favorites)})")
        if self._favorites:
            fav_menu = Gtk.Menu()
            current_path = st.get("current_wallpaper")
            for fav in self._favorites[:25]:
                label = fav.get("title") or fav.get("filename") or "Untitled"
                if fav.get("path") == current_path:
                    label = f"✓  {label}"
                fav_menu.append(self._item(label, "set_wallpaper", {"path": fav["path"]}))
            fav_menu.show_all()
            fav_root.set_submenu(fav_menu)
        else:
            fav_root.set_sensitive(False)
        menu.append(fav_root)

        menu.append(Gtk.SeparatorMenuItem())
        menu.append(self._item("Open LiveWall", "open_ui"))
        menu.append(self._item("Quit LiveWall", "quit"))
        menu.show_all()

        self._menu = menu
        if self._xapp_icon:
            self._xapp_icon.set_secondary_menu(menu)
        elif self._indicator:
            self._indicator.set_menu(menu)

    def destroy(self) -> None:
        if self._xapp_icon:
            try:
                self._xapp_icon.set_visible(False)
            except Exception:
                pass
            self._xapp_icon = None
        if self._indicator and Ayatana is not None:
            try:
                self._indicator.set_status(Ayatana.IndicatorStatus.PASSIVE)
            except Exception:
                pass
            self._indicator = None
        if self._gtk_icon:
            try:
                self._gtk_icon.set_visible(False)
            except Exception:
                pass
            self._gtk_icon = None
