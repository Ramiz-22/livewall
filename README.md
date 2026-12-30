<div align="center">
  <img src="assets/livewall.svg" width="84" height="84" alt="LiveWall icon" />
  <h1>LiveWall</h1>
  <p><strong>Lightweight, hardware-accelerated live video wallpaper &amp; display brightness manager for Linux X11 desktops.</strong></p>

  <p>
    <a href="https://github.com/Ramiz-22/livewall/actions/workflows/ci.yml"><img src="https://github.com/Ramiz-22/livewall/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-3b82f6.svg" alt="MIT License" /></a>
    <img src="https://img.shields.io/badge/platform-Linux%20X11-111317.svg" alt="Linux X11" />
    <img src="https://img.shields.io/badge/python-3.10%2B-3b82f6.svg" alt="Python 3.10+" />
  </p>
</div>

LiveWall replaces heavy sandboxed/VLC-based wallpaper tools with a native **`libmpv2`** playback daemon and a fast, on-demand **Minimal Studio Dark** gallery UI (`GTK 3` + `WebKit2GTK 4.1`). It requires **zero pip packages, zero npm installs, and zero Electron overhead**—closing the Manager UI reclaims all WebKit memory while the daemon keeps playing smoothly behind your desktop icons.

---

## Screenshots

| Gallery (Minimal Studio Dark) | Display Brightness Control | Settings &amp; Live Telemetry |
| :---: | :---: | :---: |
| ![LiveWall Gallery](docs/screenshots/gallery.png) | ![LiveWall Display](docs/screenshots/display.png) | ![LiveWall Settings](docs/screenshots/settings.png) |

---

## Features

- **Hardware-Accelerated `libmpv2` Engine** — Direct `ctypes` bindings with zero-copy decoding priority: **NVDEC** (NVIDIA) → **VA-API** (Intel / AMD) → copy-back fallbacks. Plays 4K60 H.264, 4K30 HEVC, and 4096×2304 videos with **0 dropped frames** and ~1–2% total CPU on modern systems.
- **Ultra-Light Process Split** — WebKit2GTK runs *only* while the Manager window is open and terminates completely when closed (`terminate_web_process()`).
- **Minimal Studio Dark UI** — Instant single-click wallpaper switching, search (`/`), sort, Favorites, multi-folder watching, Drag & Drop video import, and recoverable deletion (`gio trash`).
- **Zero-Spike Crossfade** — Dissolves between wallpapers using a cached snapshot on a click-through RGBA overlay (avoids running two simultaneous 4K decoders).
- **Smart Automation**
  - **Smart Pause** when a window is maximized or fullscreen (`Freeze Frame` or `Static Wallpaper`), with manual click-to-override.
  - **Smart Mute** when a window is maximized or when another app plays audio via PipeWire/PulseAudio (`pactl`).
  - **Real Audio Detection** — Scans audio tracks with GStreamer (`peak > -60 dB`) so dummy silent AAC tracks aren't falsely marked as *With Audio*.
  - **Blurred Static Wallpaper Sync** — Keeps Cinnamon, GNOME (light & dark URI), MATE, or XFCE backgrounds matched to the active video for lock screens and startup.
- **Unified Display Brightness Control** — Adjust external monitors over DDC/CI (`ddcutil`), built-in laptop panels (`/sys/class/backlight`), or optional `screen_brightness_control` directly from the bottom dock slider, the **Settings → Display** tab (presets, numeric 0–100 input with `↑`/`↓` ±5 steps, per-monitor sliders), the **System Tray**, or CLI flags. Rapid slider drags are coalesced on a background worker so I2C calls never lag the UI.
- **Quick-Switch System Tray** — Native tray menu (`Pause/Resume`, `Mute/Unmute`, `Brightness` submenu with ±10% steps & presets, `Next`, `Previous`, `Random`, `Favorites` submenu) with automatic fallback: `XApp.StatusIcon` → `AyatanaAppIndicator3` → `Gtk.StatusIcon`.
- **Performance Profiles** — Switch live between `Eco` (30 FPS cap), `Balanced` (native FPS), and `Ultra` (high-quality `spline36` / `ewa_lanczos`), plus custom FPS cap and decoder override.
- **NVIDIA X11 Friendly** — Disables WebKit2GTK DMA-BUF GPU thrashing (`WEBKIT_DISABLE_DMABUF_RENDERER=1`) so the UI stays crisp, scrollable, and low-CPU on NVIDIA proprietary drivers.

---

## Requirements

LiveWall runs on **X11** sessions (tested on **Linux Mint 22.3 / Cinnamon 6.6.9**, with multi-DE support for **GNOME, MATE, and XFCE**). Wayland sessions are not currently supported.

### Ubuntu / Debian / Linux Mint
```bash
sudo apt install libmpv2 python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1 \
  gir1.2-xapp-1.0 python3-pil python3-xlib python3-psutil \
  ffmpegthumbnailer gstreamer1.0-plugins-base-apps gstreamer1.0-libav pulseaudio-utils ddcutil
```

### Fedora
```bash
sudo dnf install mpv-libs python3-gobject python3-cairo gtk3 webkit2gtk4.1 \
  xapp python3-pillow python3-xlib python3-psutil \
  ffmpegthumbnailer gstreamer1-plugins-base-tools pulseaudio-utils ddcutil
```

### Arch Linux
```bash
sudo pacman -S mpv python-gobject python-cairo gtk3 webkit2gtk-4.1 \
  xapp python-pillow python-xlib python-psutil \
  ffmpegthumbnailer gst-plugins-base libpulse ddcutil
```

*(Note: `gir1.2-xapp-1.0` / `xapp` is optional outside Cinnamon; LiveWall falls back to `AyatanaAppIndicator3` or `Gtk.StatusIcon`. `ddcutil` is optional and only needed for external monitor DDC/CI brightness control.)*

---

## Installation

```bash
git clone https://github.com/Ramiz-22/livewall.git
cd livewall
./install.sh
```

`install.sh` verifies dependencies, installs the icon, links `livewall` into `~/.local/bin`, adds an application menu entry, creates a trusted Desktop shortcut, and sets up autostart.

Installer flags:
- `./install.sh --check` — Verify dependencies only
- `./install.sh --no-desktop` — Skip creating a Desktop shortcut
- `./install.sh --no-autostart` — Skip enabling launch on login

> Make sure `~/.local/bin` is on your `PATH`. Default wallpaper folder: `~/Videos/LiveWallpapers`.

---

## CLI Usage

```bash
livewall                 # Start engine (if stopped) and open Manager UI
livewall --daemon        # Start background engine only
livewall --status        # Print live state and telemetry as JSON
livewall --next          # Switch to next wallpaper
livewall --prev          # Switch to previous wallpaper
livewall --random        # Switch to random wallpaper
livewall --toggle-pause     # Pause or resume playback
livewall --toggle-mute      # Mute or unmute audio
livewall --brightness 65    # Set screen brightness (0-100)
livewall --brightness-up    # Increase brightness (optional STEP, default 5)
livewall --brightness-down  # Decrease brightness (optional STEP, default 5)
livewall --get-brightness   # Print detected displays & brightness as JSON
livewall --section display  # Open UI directly to Display Settings
livewall --restore-static   # Restore original static desktop wallpaper
livewall --version          # Show version
livewall --quit             # Stop background daemon cleanly
```

---

## Architecture

```text
livewall-ui (on-demand GTK 3 + WebKit2GTK 4.1)
  ├── livewall-media://  (strict SHA-1 thumbnail cache allowlist)
  └── Unix Socket JSON-RPC ($XDG_RUNTIME_DIR/livewall.sock, mode 0600)
          │
livewall-daemon (always-on lightweight engine)
  ├── MpvEngine            (ctypes -> libmpv.so.2, NVDEC / VA-API)
  ├── BrightnessController (DDC/CI via ddcutil, sysfs backlight, coalesced async writes)
  ├── WallpaperWindows     (click-through X11 window below desktop icons + RGBA crossfade)
  ├── SmartMonitor         (X11 active workspace coverage + pactl audio watcher)
  ├── TrayController       (XApp / AyatanaAppIndicator3 / Gtk.StatusIcon)
  └── LibraryManager       (multi-folder scanner, ffmpegthumbnailer, audio loudness check)
```

### Configuration & Logs
- Config: `~/.config/livewall/config.json` (atomic JSON writes with bounds validation)
- Cache & Thumbnails: `~/.cache/livewall/`
- Rotating log: `~/.cache/livewall/livewall.log` (2 MB × 2 backups)

---

## Troubleshooting

- **No sound on some wallpapers?** Many live wallpaper downloads (e.g., from wallpaper aggregator sites) include an empty silent AAC track (`-350 dB`). LiveWall detects this automatically and only flags clips with real audible sound (`peak > -60 dB`) under **With Audio**.
- **Video looks choppy after switching hardware decoder?** Stick with **`Auto (NVDEC / VA-API)`** and **`Balanced`** profile. On NVIDIA cards, zero-copy `nvdec` dramatically outperforms `nvdec-copy` on 4K60 files.
- **Desktop icons hidden behind video?** LiveWall uses `_NET_RESTACK_WINDOW` to place itself beneath `nemo-desktop`, `nautilus-desktop`, `caja`, `pcmanfm`, or `xfdesktop`. Restart the daemon with `livewall --quit && livewall --daemon` if your file manager restarted.
- **Debugging / logs:** Run `livewall --status` or inspect `tail -n 50 ~/.cache/livewall/livewall.log`.

---

## Uninstall

```bash
cd livewall
./uninstall.sh          # Keeps config/cache and restores previous static wallpaper
./uninstall.sh --purge  # Also removes ~/.config/livewall and ~/.cache/livewall
```

Your wallpaper video files are **never** deleted.

---

## Contributing & License

Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).
Released under the [MIT License](LICENSE).
