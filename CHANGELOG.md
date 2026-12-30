# Changelog

All notable changes to LiveWall are documented in this file.

## [1.1.0] - 2026-12-30

### Added
- Built-in **Display Brightness Control** (`livewall/brightness.py`): supports external monitors via DDC/CI (`ddcutil`), laptop panels via `/sys/class/backlight`, and optional `screen_brightness_control` fallback — with coalesced background I2C writes so rapid slider drags never stall the UI.
- Quick brightness slider and Display shortcut button directly in the bottom dock (responsive at narrow window widths).
- Dedicated **Settings → Display** tab featuring monitor metadata, `−5` / `+5` step controls, numeric `0–100%` input with `↑`/`↓` arrow-key stepping, quick presets (`Night`, `Reading`, `Balanced`, `Day`, `Max`), and per-monitor sliders for multi-display setups.
- System tray **Brightness** submenu (`+10%`, `−10%`, presets, and `Display Settings…` deep link) plus brightness readout in the tray tooltip.
- CLI flags: `--brightness`, `--brightness-up [STEP]`, `--brightness-down [STEP]`, `--get-brightness`, and `--section` (works both through the running daemon and standalone when the daemon is stopped).
- Unit tests in `tests/test_brightness.py`.

## [1.0.0] - 2026-12-30

### Added
- Native `libmpv2` (`ctypes`) playback engine embedded in a click-through X11 desktop window with `_NET_RESTACK_WINDOW` layering behind desktop icons.
- Zero-copy hardware decoding with automatic backend priority: `NVDEC` (NVIDIA) → `VA-API` (Intel/AMD) → `NVDEC-Copy` / `VA-API-Copy` → `auto-safe`.
- Separate on-demand **Minimal Studio Dark** Manager UI built with `GTK 3 + WebKit2GTK 4.1` (completely frees WebKit memory when closed).
- Single-click instant wallpaper switching, search (`/`), sort, Favorites, multi-folder watching, Drag & Drop video import, and recoverable deletion (`gio trash`).
- Crossfade snapshot transitions (no double 4K decoder VRAM spike) and gentle 250 ms audio fading.
- Smart automation: Smart Pause on maximized/fullscreen windows (with manual override when clicking Play), Smart Mute on maximized windows or external audio playback via PipeWire/PulseAudio (`pactl`).
- Audible audio detection (`gst-launch-1.0` peak dB check) so silent dummy AAC tracks are not falsely flagged as *With Audio*.
- Multi-DE static blurred wallpaper sync (Cinnamon, GNOME incl. dark URI, MATE, XFCE) and multi-DE file-manager reveal (`nemo`, `nautilus`, `caja`, `thunar`, `dolphin`, `xdg-open`).
- System tray quick-switch menu with fallback chain: `XApp.StatusIcon` → `AyatanaAppIndicator3` → `Gtk.StatusIcon`.
- Performance profiles (`Eco` 30 FPS cap, `Balanced` native FPS, `Ultra` high-quality scalers), custom FPS cap, and live telemetry readout.
- Rotating log file (`~/.cache/livewall/livewall.log`, 2 MB × 2 backups).
- CLI flags: `--daemon`, `--status`, `--next`, `--prev`, `--random`, `--toggle-pause`, `--toggle-mute`, `--restore-static`, `--version`, `--quit`.
- Dependency-checking `install.sh` (Ubuntu/Debian/Mint, Fedora, Arch) and safe `uninstall.sh`.
