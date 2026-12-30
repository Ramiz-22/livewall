#!/usr/bin/env bash
set -euo pipefail

LOCAL_BIN="${HOME}/.local/bin"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_FILE="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps/livewall.svg"
AUTOSTART_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/livewall.desktop"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/livewall"
CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/livewall"

DESKTOP_DIR="$HOME/Desktop"
if command -v xdg-user-dir >/dev/null 2>&1; then
  DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
fi

PURGE=0
RESTORE_BG=1

for arg in "$@"; do
  case "$arg" in
    --purge) PURGE=1 ;;
    --no-restore-wallpaper) RESTORE_BG=0 ;;
    -h|--help)
      cat <<USAGE
Usage: ./uninstall.sh [OPTIONS]

Removes LiveWall launchers, icon, Desktop shortcut, and autostart entry.
Your wallpaper video files are NEVER deleted.

Options:
  --purge                 Also remove config (~/.config/livewall) and cache (~/.cache/livewall)
  --no-restore-wallpaper  Do not restore the previous static desktop wallpaper
  -h, --help              Show this help message
USAGE
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

if [ -x "$LOCAL_BIN/livewall" ]; then
  if [ "$RESTORE_BG" -eq 1 ]; then
    "$LOCAL_BIN/livewall" --restore-static 2>/dev/null || true
  fi
  "$LOCAL_BIN/livewall" --quit 2>/dev/null || true
fi

rm -f "$LOCAL_BIN/livewall" \
      "$LOCAL_BIN/livewall-daemon" \
      "$APPS_DIR/livewall.desktop" \
      "$DESKTOP_DIR/livewall.desktop" \
      "$AUTOSTART_FILE" \
      "$ICON_FILE"

if [ "$PURGE" -eq 1 ]; then
  rm -rf "$CONFIG_DIR" "$CACHE_DIR"
  echo "Removed config and cache directories."
fi

update-desktop-database "$APPS_DIR" 2>/dev/null || true
gtk-update-icon-cache -f -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" 2>/dev/null || true

echo "LiveWall uninstalled cleanly. Your wallpaper videos were kept untouched."
