#!/usr/bin/env bash
# Add UART Kit to your Linux desktop's app list, with its icon.
#
#   tools/install_desktop_entry.sh              # install (for your user only)
#   tools/install_desktop_entry.sh --uninstall  # remove
#
# Writes ~/.local/share/applications/uartkit.desktop and the icon into
# ~/.local/share/icons/hicolor/. The launcher runs the app from this folder (Path=),
# so if you move the repository, run this again. Nothing needs sudo.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
APPS="$DATA/applications"
ICONS="$DATA/icons/hicolor"
DESKTOP="$APPS/uartkit.desktop"
SIZES="16 24 32 48 64 128 256 512"

refresh() {
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS" 2>/dev/null || true
  command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t "$ICONS" 2>/dev/null || true
}

if [ "${1:-}" = "--uninstall" ]; then
  rm -f "$DESKTOP" "$ICONS/scalable/apps/uartkit.svg"
  for s in $SIZES; do rm -f "$ICONS/${s}x${s}/apps/uartkit.png"; done
  refresh
  echo "Removed UART Kit from the app list."
  exit 0
fi

[ -f "$ROOT/uartkit/assets/icon-256.png" ] || { echo "Icons missing: run python3 tools/make_icon.py"; exit 1; }

for s in $SIZES; do
  install -Dm644 "$ROOT/uartkit/assets/icon-$s.png" "$ICONS/${s}x${s}/apps/uartkit.png"
done
install -Dm644 "$ROOT/uartkit/assets/icon.svg" "$ICONS/scalable/apps/uartkit.svg"

mkdir -p "$APPS"
cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=UART Kit
GenericName=UART detector and terminal
Comment=Detect an unknown serial port's settings with an ESP32, then talk to it
Exec=python3 -m uartkit gui
Path=$ROOT
Icon=uartkit
Terminal=false
Categories=Development;Electronics;
Keywords=serial;uart;esp32;console;baud;
StartupWMClass=uartkit
EOF
chmod 644 "$DESKTOP"
refresh

echo "Installed: $DESKTOP"
echo "UART Kit is now in your app list (search \"UART Kit\"). Right-click its dock icon to pin it."
