"""Opening the ESP32's serial port safely, and not sending faster than the
device can take it.

Three hazards when opening, all seen on real hardware:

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

3. The wrong speed after plugging in. If the ESP32 was sending while a CP2102
   that had just been plugged in was opened, the adapter missed the change from
   9600 baud, the system's default, to ours (5 of 6 times). Whatever we send
   then reaches the device as garbage. Setting the speed again helped (21 of
   21), so we do that before anything is sent.
"""
from __future__ import annotations

import errno
import sys
import time

import serial

PC_BAUD = 921600
ESC = b"\x1d"


if sys.platform == "win32":
    PORT_ERRORS = (OSError,)
else:
    import termios
    PORT_ERRORS = (OSError, termios.error)      # what using an unplugged port raises


class PortInUse(RuntimeError):
    pass


def open_port(port: str, timeout: float = 0.05) -> serial.Serial:
    """Open the port for this program only: two readers would each get part of
    the data. Raises PortInUse if another program has it."""
    try:
        ser = serial.Serial(port, PC_BAUD, timeout=timeout, exclusive=True)
    except serial.SerialException as e:
        # Windows always opens ports exclusively and reports "access denied".
        if (e.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EBUSY)
                or sys.platform == "win32" and "PermissionError" in str(e)):
            raise PortInUse(f"{port} is in use by another program: close it (or click Disconnect "
                            "in the UART Kit app) and try again.") from None
        raise
    try:
        time.sleep(0.02)
        ser.baudrate = 115200               # setting the same speed again would do nothing
        ser.baudrate = PC_BAUD
    except Exception:                       # unplugged just now
        ser.close()
        raise
    return ser


class PacedWriter:
    """Sends to the device in bridge mode no faster than its UART passes data on.

    USB is usually much faster than the device, and the ESP32 can only buffer a
    few KB: anything beyond that would be lost. So keep only about a quarter of a
    second's worth waiting inside the ESP32, and the rest here. Call pump()
    regularly.

    gentle: one byte at a time, with a gap after it, for shells. A real router
    lost characters in 30 of 1520 pasted lines without the gap ("input overrun"),
    so commands ran with letters missing. With it, 400 lines arrived whole.
    """
    MAX_INSIDE = 2000           # fits the 2 KB buffer of firmware v2.0 too
    GENTLE_RATE = 1000          # bytes/s

    def __init__(self, ser: serial.Serial, settings: str = "115200 8N1", gentle: bool = False):
        self.ser = ser
        self.gentle = gentle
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
        if self.gentle:
            self.rate, self.window = min(self.rate, self.GENTLE_RATE), 1

    def write(self, data: bytes) -> int:
        self._queue += data
        return self.pump()

    @property
    def unsent(self) -> int:
        """Number of bytes still to be sent."""
        return len(self._queue)

    def leading(self, byte: bytes) -> int:
        """How many times in a row `byte` comes next among the unsent bytes."""
        return len(self._queue) - len(self._queue.lstrip(byte))

    def clear(self, keep: int = 0) -> int:
        """Drop what isn't sent yet, except the next `keep` bytes. Returns how many were dropped."""
        dropped = len(self._queue[keep:])
        del self._queue[keep:]
        return dropped

    def pump(self) -> int:
        """Send what fits now. Returns the number of bytes still to be sent."""
        now = time.monotonic()
        self._inside = max(0.0, self._inside - (now - self._at) * self.rate)
        self._at = now
        self.send_now(min(len(self._queue), int(self.window - self._inside)))
        return len(self._queue)

    def send_now(self, n: int):
        """Send the next n unsent bytes, whether they fit or not."""
        if n > 0:
            self.ser.write(bytes(self._queue[:n]))
            del self._queue[:n]
            self._inside += n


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
