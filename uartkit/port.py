"""Opening the ESP32's serial port safely, and not sending faster than the
device can take it.

Two hazards when opening, both seen on real hardware:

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

import errno
import sys
import time

import serial

PC_BAUD = 921600
ESC = b"\x1d"


class PortInUse(RuntimeError):
    pass


def open_port(port: str, timeout: float = 0.05) -> serial.Serial:
    """Open the port for this program only: two readers would each get part of
    the data. Raises PortInUse if another program has it."""
    try:
        return serial.Serial(port, PC_BAUD, timeout=timeout, exclusive=True)
    except serial.SerialException as e:
        # Windows always opens ports exclusively and reports "access denied".
        if (e.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EBUSY)
                or sys.platform == "win32" and "PermissionError" in str(e)):
            raise PortInUse(f"{port} is in use by another program: close it (or click Disconnect "
                            "in the UART Kit app) and try again.") from None
        raise


class PacedWriter:
    """Sends to the device in bridge mode no faster than its UART passes data on.

    USB is usually much faster than the device, and the ESP32 can only buffer a
    few KB: anything beyond that would be lost. So keep only about a quarter of a
    second's worth waiting inside the ESP32, and the rest here. Call pump()
    regularly.
    """
    MAX_INSIDE = 2000           # fits the 2 KB buffer of firmware v2.0 too

    def __init__(self, ser: serial.Serial, settings: str = "115200 8N1"):
        self.ser = ser
        self._queue = bytearray()
        self._inside = 0.0      # estimated bytes waiting inside the ESP32
        self._at = time.monotonic()
        self.set_rate(settings)

    def set_rate(self, settings: str):
        """settings: as the firmware reports them, e.g. '57600 8N1'."""
        baud, fmt = settings.split()[:2]
        bits = 1 + int(fmt[0]) + (fmt[1] != "N") + int(fmt[2])
        self.rate = 0.95 * int(baud) / bits         # bytes/s, a little under the real one
        self.window = min(self.MAX_INSIDE, max(16, self.rate / 4))

    def write(self, data: bytes) -> int:
        self._queue += data
        return self.pump()

    def pump(self) -> int:
        """Send what fits now. Returns the number of bytes still to be sent."""
        now = time.monotonic()
        self._inside = max(0.0, self._inside - (now - self._at) * self.rate)
        self._at = now
        n = min(len(self._queue), int(self.window - self._inside))
        if n > 0:
            self.ser.write(bytes(self._queue[:n]))
            del self._queue[:n]
            self._inside += n
        return len(self._queue)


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
