#!/usr/bin/env bash
set -euo pipefail

APP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCAL_BIN="${HOME}/.local/bin"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"

DESKTOP_DIR="$HOME/Desktop"
VIDEOS_DIR="$HOME/Videos"
if command -v xdg-user-dir >/dev/null 2>&1; then
  DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
  VIDEOS_DIR="$(xdg-user-dir VIDEOS 2>/dev/null || echo "$HOME/Videos")"
fi

INSTALL_DESKTOP=1
INSTALL_AUTOSTART=1
CHECK_ONLY=0

for arg in "$@"; do
  case "$arg" in
    --no-desktop) INSTALL_DESKTOP=0 ;;
    --no-autostart) INSTALL_AUTOSTART=0 ;;
    --check) CHECK_ONLY=1 ;;
    -h|--help)
      cat <<USAGE
Usage: ./install.sh [OPTIONS]

Options:
  --no-desktop    Do not create a Desktop shortcut
  --no-autostart  Do not enable launch on login
  --check         Only verify runtime dependencies and exit
  -h, --help      Show this help message
USAGE
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

echo "Checking LiveWall dependencies..."
if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required." >&2
  exit 1
fi

MISSING_REQUIRED=()
python3 - <<'PY' || MISSING_REQUIRED+=("python-runtime-deps")
import ctypes, importlib, sys

errors = []
try:
    ctypes.CDLL("libmpv.so.2")
except OSError:
    try:
        ctypes.CDLL("libmpv.so")
    except OSError:
        errors.append("libmpv2 (libmpv.so.2)")

for mod, label in [
    ("gi", "PyGObject (python3-gi)"),
    ("cairo", "PyCairo (python3-gi-cairo)"),
    ("PIL", "Pillow (python3-pil)"),
    ("Xlib", "python-xlib (python3-xlib)"),
    ("psutil", "psutil (python3-psutil)"),
]:
    try:
        importlib.import_module(mod)
    except Exception:
        errors.append(label)

if "gi" not in " ".join(errors):
    import gi
    for ns, ver, label in [
        ("Gtk", "3.0", "GTK 3 GIR (gir1.2-gtk-3.0)"),
        ("WebKit2", "4.1", "WebKit2GTK 4.1 GIR (gir1.2-webkit2-4.1)"),
    ]:
        try:
            gi.require_version(ns, ver)
            importlib.import_module(f"gi.repository.{ns}")
        except Exception:
            errors.append(label)

if errors:
    print("Missing required dependencies:", file=sys.stderr)
    for e in errors:
        print(f"  - {e}", file=sys.stderr)
    sys.exit(1)
PY

if [ ${#MISSING_REQUIRED[@]} -gt 0 ]; then
  cat >&2 <<'HINTS'

Install dependencies for your distribution:
  Ubuntu / Debian / Linux Mint:
    sudo apt install libmpv2 python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1 gir1.2-xapp-1.0 python3-pil python3-xlib python3-psutil ffmpegthumbnailer gstreamer1.0-plugins-base-apps gstreamer1.0-libav pulseaudio-utils ddcutil

  Fedora:
    sudo dnf install mpv-libs python3-gobject python3-cairo gtk3 webkit2gtk4.1 xapp python3-pillow python3-xlib python3-psutil ffmpegthumbnailer gstreamer1-plugins-base-tools pulseaudio-utils ddcutil

  Arch Linux:
    sudo pacman -S mpv python-gobject python-cairo gtk3 webkit2gtk-4.1 xapp python-pillow python-xlib python-psutil ffmpegthumbnailer gst-plugins-base libpulse ddcutil
HINTS
  exit 1
fi

OPTIONAL_MISSING=()
for tool in ffmpegthumbnailer gst-discoverer-1.0 gst-launch-1.0 pactl gio ddcutil; do
  command -v "$tool" >/dev/null 2>&1 || OPTIONAL_MISSING+=("$tool")
done
if [ ${#OPTIONAL_MISSING[@]} -gt 0 ]; then
  echo "Note: optional tools not found (${OPTIONAL_MISSING[*]})."
  echo "  Install them for thumbnails, video specs/audio checks, smart audio mute, Trash, and external monitor brightness."
fi

if [ "$CHECK_ONLY" -eq 1 ]; then
  echo "All required dependencies are satisfied."
  exit 0
fi

if [ "${XDG_SESSION_TYPE:-x11}" = "wayland" ]; then
  echo "Warning: Wayland session detected. LiveWall targets X11 sessions (XWayland desktop embedding is not supported)."
fi

chmod +x "$APP_ROOT/bin/livewall" "$APP_ROOT/bin/livewall-daemon" "$APP_ROOT/install.sh"
if [ -f "$APP_ROOT/uninstall.sh" ]; then
  chmod +x "$APP_ROOT/uninstall.sh"
fi

mkdir -p "$LOCAL_BIN" "$APPS_DIR" "$ICON_DIR" "$VIDEOS_DIR/LiveWallpapers"

cp -f "$APP_ROOT/assets/livewall.svg" "$ICON_DIR/livewall.svg"
ln -sf "$APP_ROOT/bin/livewall" "$LOCAL_BIN/livewall"
ln -sf "$APP_ROOT/bin/livewall-daemon" "$LOCAL_BIN/livewall-daemon"

cat > "$APPS_DIR/livewall.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=LiveWall
GenericName=Live Video Wallpaper
Comment=Hardware-accelerated live video wallpaper manager for X11
Exec=$LOCAL_BIN/livewall
Icon=$ICON_DIR/livewall.svg
Terminal=false
Categories=Utility;Graphics;AudioVideo;
StartupNotify=true
StartupWMClass=LiveWall
Actions=Next;Pause;Mute;

[Desktop Action Next]
Name=Next Wallpaper
Exec=$LOCAL_BIN/livewall --next

[Desktop Action Pause]
Name=Play / Pause
Exec=$LOCAL_BIN/livewall --toggle-pause

[Desktop Action Mute]
Name=Mute / Unmute
Exec=$LOCAL_BIN/livewall --toggle-mute
EOF
chmod 755 "$APPS_DIR/livewall.desktop"

if [ "$INSTALL_DESKTOP" -eq 1 ] && [ -d "$DESKTOP_DIR" ]; then
  cp -f "$APPS_DIR/livewall.desktop" "$DESKTOP_DIR/livewall.desktop"
  chmod 755 "$DESKTOP_DIR/livewall.desktop"
  if command -v gio >/dev/null 2>&1; then
    gio set "$DESKTOP_DIR/livewall.desktop" metadata::trusted true 2>/dev/null || true
  fi
fi

if [ "$INSTALL_AUTOSTART" -eq 1 ]; then
  mkdir -p "$AUTOSTART_DIR"
  cat > "$AUTOSTART_DIR/livewall.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=LiveWall
Comment=Native live video wallpaper engine
Exec=$LOCAL_BIN/livewall --daemon
Icon=livewall
Terminal=false
Categories=Utility;
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=2
EOF
  chmod 644 "$AUTOSTART_DIR/livewall.desktop"
fi

update-desktop-database "$APPS_DIR" 2>/dev/null || true
gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" 2>/dev/null || true

echo ""
echo "LiveWall installed successfully:"
echo "  CLI:       $LOCAL_BIN/livewall"
echo "  App menu:  $APPS_DIR/livewall.desktop"
[ "$INSTALL_DESKTOP" -eq 1 ] && [ -d "$DESKTOP_DIR" ] && echo "  Desktop:   $DESKTOP_DIR/livewall.desktop"
[ "$INSTALL_AUTOSTART" -eq 1 ] && echo "  Autostart: $AUTOSTART_DIR/livewall.desktop"
echo "  Icon:      $ICON_DIR/livewall.svg"
echo "  Videos:    $VIDEOS_DIR/LiveWallpapers"
echo ""
echo "Tip: Make sure ~/.local/bin is in your PATH, then run 'livewall' or click the Desktop shortcut."
