#!/usr/bin/env bash
# Open an interactive terminal to the device through the ESP32 bridge.
#
#   tools/console.sh [PORT]
#
# The PC side of the bridge always runs at 921600 baud; the device's own baud
# rate is set inside the bridge (Ctrl+] then + / - / a / ?).
set -euo pipefail

PORT="${1:-}"
PC_BAUD=921600

if [ -z "$PORT" ]; then
  for p in /dev/ttyUSB* /dev/ttyACM* /dev/cu.usbserial* /dev/cu.SLAB_USBtoUART* /dev/cu.wchusbserial* /dev/cu.usbmodem*; do
    [ -e "$p" ] && { PORT="$p"; break; }
  done
  [ -n "$PORT" ] || { echo "No serial port found. Pass it: tools/console.sh /dev/ttyUSB0"; exit 1; }
fi

# Put the firmware in bridge mode and clear stale data (needs pyserial; optional).
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if python3 -c "import serial" 2>/dev/null; then
  rc=0
  (cd "$ROOT" && python3 -m uartkit bridge "$PORT") || rc=$?
  [ "$rc" -ne 3 ] || exit 1             # another program has the port
fi

echo "Connecting to $PORT at $PC_BAUD baud."
echo "Bridge commands: Ctrl+] then ?  (help), + / - (change baud), a (auto-detect)."

if command -v picocom >/dev/null 2>&1; then
  echo "Exit: Ctrl+A then Ctrl+X"
  exec picocom -q -b "$PC_BAUD" "$PORT"
elif command -v screen >/dev/null 2>&1; then
  echo "Exit: Ctrl+A, then K, then Y"
  sleep 1
  exec screen "$PORT" "$PC_BAUD"
elif python3 -c "import serial" 2>/dev/null; then
  # miniterm's default exit key is Ctrl+], which the bridge uses, so use Ctrl+X.
  echo "Exit: Ctrl+X"
  exec python3 -m serial.tools.miniterm --raw --exit-char 24 "$PORT" "$PC_BAUD"
else
  echo "No terminal program found. Install one of: picocom, screen, or pyserial (pip install pyserial)."
  exit 1
fi
