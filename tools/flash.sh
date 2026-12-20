#!/usr/bin/env bash
# Build a sketch and flash it to an ESP32 (default: the UART bridge).
#
#   tools/flash.sh                      # bridge, port auto-detected
#   tools/flash.sh /dev/ttyUSB0         # bridge, explicit port
#   tools/flash.sh /dev/ttyUSB0 baud_sweep
#
# Environment: FQBN (default esp32:esp32:esp32, the classic "ESP32 Dev Module").
set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${1:-}"
SKETCH="${2:-uart_bridge}"
FQBN="${FQBN:-esp32:esp32:esp32}"
CLI="$(command -v arduino-cli || echo "$HOME/.local/bin/arduino-cli")"

[ -x "$CLI" ] || { echo "arduino-cli not found. Run tools/install_toolchain.sh first."; exit 1; }
"$CLI" core list | grep -q '^esp32:esp32 ' || {
  echo "ESP32 board package missing. Run tools/install_toolchain.sh first."; exit 1; }
[ -d "$SKETCH" ] || { echo "No sketch folder '$SKETCH'."; exit 1; }

if [ -z "$PORT" ]; then
  for p in /dev/ttyUSB* /dev/ttyACM* /dev/cu.usbserial* /dev/cu.SLAB_USBtoUART* /dev/cu.wchusbserial* /dev/cu.usbmodem*; do
    [ -e "$p" ] && { PORT="$p"; break; }
  done
  [ -n "$PORT" ] || { echo "No serial port found. Plug in the ESP32, or pass the port."; exit 1; }
  echo "Using port $PORT"
fi

if command -v fuser >/dev/null 2>&1 && fuser "$PORT" >/dev/null 2>&1; then
  echo "$PORT is in use by another program (a serial terminal?). Close it first."
  exit 1
fi

"$CLI" compile --fqbn "$FQBN" "$SKETCH"
"$CLI" upload --fqbn "$FQBN" -p "$PORT" "$SKETCH"
echo
echo "Flashed $SKETCH to $PORT."
[ "$SKETCH" = uart_bridge ] && echo "Open the console with: tools/console.sh $PORT"
exit 0
