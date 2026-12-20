"""Opening the ESP32's serial port safely.

Two hazards, both seen on real hardware:

1. Reset on open. Dev boards wire DTR/RTS to the ESP32's reset and boot pins.
   Linux turns both on when a port opens, which the board ignores, and
   pyserial's default keeps them on; switching them off one at a time would
   pulse reset. So we open with pyserial's defaults.

2. Replayed data after an ESP32 reset. With a CP210x adapter on Linux 7.0 we
   saw the adapter keep re-delivering the last ~50 bytes it had received, at
   the full USB rate (~1.1 MB/s, ten times what the serial line can carry),
   surviving close/reopen, until the ESP32 sent something new. So before use,
   we make the firmware send a short reply (which ends any replay) and throw
   away everything received until the line goes quiet.
"""
from __future__ import annotations

import time

import serial

PC_BAUD = 921600
ESC = b"\x1d"


def open_port(port: str, timeout: float = 0.05) -> serial.Serial:
    return serial.Serial(port, PC_BAUD, timeout=timeout)


def settle(ser: serial.Serial, quiet: float = 0.15, max_time: float = 3.0) -> int:
    """Discard input until nothing arrives for `quiet` seconds. Returns bytes discarded."""
    total = 0
    deadline = time.time() + max_time
    last = time.time()
    ser.timeout = 0.03
    while time.time() < deadline:
        d = ser.read(65536)
        if d:
            total += len(d)
            last = time.time()
        elif time.time() - last >= quiet:
            break
    return total


def ensure_bridge(ser: serial.Serial, timeout: float = 3.0) -> str:
    """Put the firmware in bridge mode, clear any replayed data, and return
    the bridge settings (e.g. '57600 8N1'). Nothing is sent to the device."""
    ser.reset_input_buffer()
    ser.write(ESC + b"c\n")      # bridge mode -> control; control mode: harmless unknown command
    time.sleep(0.1)
    ser.write(b"BRIDGE\n")
    buf = b""
    deadline = time.time() + timeout
    status = ""
    ser.timeout = 0.05
    while time.time() < deadline:
        buf += ser.read(65536)
        i = buf.find(b"#OK bridge")
        if i >= 0 and b"\n" in buf[i:]:
            status = buf[i + len(b"#OK bridge"):buf.index(b"\n", i)].decode("ascii", "replace").strip()
            break
        buf = buf[-200:]
    settle(ser)
    if not status:
        raise RuntimeError("the ESP32 didn't answer; is the UART kit v2 firmware flashed? (tools/flash.sh)")
    return status
