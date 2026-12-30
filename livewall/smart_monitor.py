"""Smart Pause (X11 maximized/fullscreen) and Smart Mute (PipeWire/PulseAudio) monitors."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Callable

from Xlib import X, display as xdisplay

logger = logging.getLogger("livewall.smart")

_IGNORED_TYPES = frozenset({
    "_NET_WM_WINDOW_TYPE_DESKTOP",
    "_NET_WM_WINDOW_TYPE_DOCK",
    "_NET_WM_WINDOW_TYPE_SPLASH",
    "_NET_WM_WINDOW_TYPE_NOTIFICATION",
    "_NET_WM_WINDOW_TYPE_TOOLTIP",
    "_NET_WM_WINDOW_TYPE_DROPDOWN_MENU",
    "_NET_WM_WINDOW_TYPE_POPUP_MENU",
})


def classify_window_coverage(
    *,
    win_xid: int,
    ignored_xids: set[int],
    win_types: set[str],
    win_states: set[str],
    win_desktop: int | None,
    current_desktop: int,
    geom: tuple[int, int, int, int] | None,
    workarea: tuple[int, int, int, int],
    is_mapped: bool = True,
) -> tuple[bool, bool]:
    """Return (is_maximized_or_covering, is_fullscreen) for a single X11 client window."""
    if not is_mapped or win_xid in ignored_xids:
        return False, False
    if win_types & _IGNORED_TYPES:
        return False, False
    if "_NET_WM_STATE_HIDDEN" in win_states:
        return False, False
    # 0xFFFFFFFF means sticky on all desktops
    if win_desktop is not None and win_desktop != 0xFFFFFFFF and win_desktop != current_desktop:
        return False, False

    if "_NET_WM_STATE_FULLSCREEN" in win_states:
        return True, True
    if (
        "_NET_WM_STATE_MAXIMIZED_HORZ" in win_states
        and "_NET_WM_STATE_MAXIMIZED_VERT" in win_states
    ):
        return True, False

    if geom:
        wx, wy, ww, wh = geom
        ax, ay, aw, ah = workarea
        if aw > 0 and ah > 0:
            ix1 = max(wx, ax)
            iy1 = max(wy, ay)
            ix2 = min(wx + ww, ax + aw)
            iy2 = min(wy + wh, ay + ah)
            if ix2 > ix1 and iy2 > iy1:
                overlap = (ix2 - ix1) * (iy2 - iy1)
                if overlap / float(aw * ah) >= 0.92:
                    return True, False

    return False, False


def parse_pactl_sink_inputs(
    raw_output: str,
    own_pid: int,
    own_app_name: str = "livewall",
) -> bool:
    """Return True if any non-LiveWall audio stream is actively playing (not corked)."""
    if not raw_output:
        return False
    blocks = re.split(r"(?m)^Sink Input #\d+", raw_output)
    own_pid_str = str(own_pid)
    own_low = own_app_name.lower()

    for block in blocks[1:]:
        # Check Corked state (yes = paused, no = actively playing)
        m_corked = re.search(r"^\s*Corked:\s*(\w+)", block, re.MULTILINE)
        if m_corked and m_corked.group(1).lower() == "yes":
            continue
        # Ignore muted external sink inputs
        m_mute = re.search(r"^\s*Mute:\s*(\w+)", block, re.MULTILINE)
        if m_mute and m_mute.group(1).lower() == "yes":
            continue

        # Identify LiveWall's own audio stream by PID or client/app name
        m_pid = re.search(r'application\.process\.id\s*=\s*"([^"]+)"', block)
        if m_pid and m_pid.group(1).strip() == own_pid_str:
            continue
        m_app = re.search(r'application\.name\s*=\s*"([^"]+)"', block)
        if m_app and own_low in m_app.group(1).lower():
            continue
        m_media = re.search(r'media\.name\s*=\s*"([^"]+)"', block)
        if m_media and own_low in m_media.group(1).lower():
            continue

        return True

    return False


class SmartMonitor:
    """Watches X11 active workspace coverage and external audio playback."""

    def __init__(
        self,
        get_ignored_xids: Callable[[], set[int]],
        should_poll_audio: Callable[[], bool],
        on_window_state: Callable[[bool, bool], None],
        on_audio_state: Callable[[bool], None],
        own_pid: int | None = None,
    ) -> None:
        self._get_ignored_xids = get_ignored_xids
        self._should_poll_audio = should_poll_audio
        self._on_window_state = on_window_state
        self._on_audio_state = on_audio_state
        self._own_pid = own_pid or os.getpid()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._has_pactl = bool(shutil.which("pactl"))

        self._last_max = False
        self._last_full = False
        self._last_audio = False
        self._audio_quiet_since = 0.0

    def start(self) -> None:
        self._stop.clear()
        wt = threading.Thread(target=self._window_loop, name="livewall-winmon", daemon=True)
        wt.start()
        self._threads = [wt]
        if self._has_pactl:
            at = threading.Thread(target=self._audio_loop, name="livewall-audmon", daemon=True)
            at.start()
            self._threads.append(at)

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=1.5)
        self._threads.clear()

    def _window_loop(self) -> None:
        dpy = None
        atoms: dict[str, int] = {}
        atom_names: dict[int, str] = {}

        def _connect() -> bool:
            nonlocal dpy, atoms, atom_names
            try:
                dpy = xdisplay.Display()
                names = (
                    "_NET_CURRENT_DESKTOP",
                    "_NET_CLIENT_LIST",
                    "_NET_WORKAREA",
                    "_NET_WM_DESKTOP",
                    "_NET_WM_WINDOW_TYPE",
                    "_NET_WM_STATE",
                    "_NET_WM_STATE_HIDDEN",
                    "_NET_WM_STATE_FULLSCREEN",
                    "_NET_WM_STATE_MAXIMIZED_HORZ",
                    "_NET_WM_STATE_MAXIMIZED_VERT",
                    *_IGNORED_TYPES,
                )
                atoms = {n: dpy.intern_atom(n) for n in names}
                atom_names = {v: k for k, v in atoms.items()}
                return True
            except Exception as exc:
                logger.debug("SmartMonitor X11 connect failed: %s", exc)
                dpy = None
                return False

        while not self._stop.is_set():
            if dpy is None and not _connect():
                self._stop.wait(1.5)
                continue
            try:
                is_max, is_full = self._check_windows_once(dpy, atoms, atom_names)
                if is_max != self._last_max or is_full != self._last_full:
                    self._last_max = is_max
                    self._last_full = is_full
                    self._on_window_state(is_max, is_full)
            except Exception as exc:
                logger.debug("Window poll error: %s", exc)
                try:
                    if dpy:
                        dpy.close()
                except Exception:
                    pass
                dpy = None
            self._stop.wait(0.5)

        if dpy:
            try:
                dpy.close()
            except Exception:
                pass

    def _check_windows_once(
        self,
        dpy: xdisplay.Display,
        atoms: dict[str, int],
        atom_names: dict[int, str],
    ) -> tuple[bool, bool]:
        root = dpy.screen().root
        scr = dpy.screen()
        cur_prop = root.get_full_property(atoms["_NET_CURRENT_DESKTOP"], X.AnyPropertyType)
        current_desktop = int(cur_prop.value[0]) if (cur_prop and cur_prop.value) else 0

        wa_prop = root.get_full_property(atoms["_NET_WORKAREA"], X.AnyPropertyType)
        workarea = (0, 0, int(scr.width_in_pixels), int(scr.height_in_pixels))
        if wa_prop and wa_prop.value and len(wa_prop.value) >= 4:
            idx = current_desktop * 4
            if idx + 4 <= len(wa_prop.value):
                workarea = tuple(int(v) for v in wa_prop.value[idx : idx + 4])  # type: ignore[assignment]
            else:
                workarea = tuple(int(v) for v in wa_prop.value[:4])  # type: ignore[assignment]

        cl_prop = root.get_full_property(atoms["_NET_CLIENT_LIST"], X.AnyPropertyType)
        if not cl_prop or not cl_prop.value:
            return False, False

        ignored = self._get_ignored_xids()
        any_max = False
        any_full = False

        for raw_xid in cl_prop.value:
            xid = int(raw_xid)
            if xid in ignored:
                continue
            try:
                win = dpy.create_resource_object("window", xid)
                attrs = win.get_attributes()
                if attrs.map_state != X.IsViewable:
                    continue

                dt_prop = win.get_full_property(atoms["_NET_WM_DESKTOP"], X.AnyPropertyType)
                win_dt = int(dt_prop.value[0]) if (dt_prop and dt_prop.value) else None

                t_prop = win.get_full_property(atoms["_NET_WM_WINDOW_TYPE"], X.AnyPropertyType)
                win_types = {atom_names[a] for a in (t_prop.value if t_prop else []) if a in atom_names}

                s_prop = win.get_full_property(atoms["_NET_WM_STATE"], X.AnyPropertyType)
                win_states = {atom_names[a] for a in (s_prop.value if s_prop else []) if a in atom_names}

                geom = None
                if not ("_NET_WM_STATE_MAXIMIZED_HORZ" in win_states and "_NET_WM_STATE_MAXIMIZED_VERT" in win_states):
                    g = win.get_geometry()
                    tr = win.translate_coords(root, 0, 0)
                    # translate_coords gives offset from win to root; negate for root coords
                    geom = (-int(tr.x), -int(tr.y), int(g.width), int(g.height))

                is_max, is_full = classify_window_coverage(
                    win_xid=xid,
                    ignored_xids=ignored,
                    win_types=win_types,
                    win_states=win_states,
                    win_desktop=win_dt,
                    current_desktop=current_desktop,
                    geom=geom,
                    workarea=workarea,
                    is_mapped=True,
                )
                if is_full:
                    return True, True
                if is_max:
                    any_max = True
            except Exception:
                continue

        return any_max, any_full

    def _audio_loop(self) -> None:
        while not self._stop.is_set():
            if not self._should_poll_audio():
                if self._last_audio:
                    self._last_audio = False
                    self._on_audio_state(False)
                self._stop.wait(1.0)
                continue
            try:
                res = subprocess.run(
                    ["pactl", "list", "sink-inputs"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                active = parse_pactl_sink_inputs(res.stdout or "", self._own_pid, "livewall")
                now = time.monotonic()
                if active:
                    self._audio_quiet_since = 0.0
                    if not self._last_audio:
                        self._last_audio = True
                        self._on_audio_state(True)
                else:
                    if self._last_audio:
                        if self._audio_quiet_since == 0.0:
                            self._audio_quiet_since = now
                        elif now - self._audio_quiet_since >= 1.2:
                            self._last_audio = False
                            self._on_audio_state(False)
            except Exception as exc:
                logger.debug("Audio poll error: %s", exc)
            self._stop.wait(1.2)
