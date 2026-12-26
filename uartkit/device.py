"""Talk to the ESP32 UART kit firmware over USB serial."""
from __future__ import annotations

import threading
import time

import serial
import serial.tools.list_ports

from .port import ESC, PC_BAUD, PacedWriter, open_port, settle
from .signal import Capture


# The firmware's answers to Ctrl+] c, in bridge mode and in control mode.
SYNC_REPLIES = (b"#UARTKIT READY", b"#ERR unknown command C")


class KitError(Exception):
    pass


def list_ports() -> list[tuple[str, str]]:
    """(device, description) for each serial port, likely ESP32 adapters first."""
    likely = ("CP210", "CH340", "CH910", "FTDI", "USB Serial", "UART", "JTAG", "ESP")
    ports = [(p.device, p.description or "") for p in serial.tools.list_ports.comports()]
    return sorted(ports, key=lambda p: (not any(k.lower() in p[1].lower() for k in likely), p[0]))


class Kit:
    """Connection to the firmware.

    Opening the port leaves DTR/RTS as they are, so the ESP32 is not reset (a
    reset would also put junk on the device's RX line).
    """

    def __init__(self, port: str):
        self.port = port
        self.ser = open_port(port)
        self._buf = b""
        self.mode = "unknown"                 # or "control", "bridge"
        self.info: dict[str, str] = {}
        self._tx = PacedWriter(self.ser)
        self._cancel = threading.Event()

    def release(self):
        """Close the port, leaving the firmware usable by terminal tools."""
        if self.mode == "control":            # otherwise there's nothing to undo
            try:
                self.bridge()
            except Exception:
                pass
        self.close()

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass

    # ---- low-level ----
    def _read_some(self, timeout: float) -> bytes:
        self.ser.timeout = timeout
        return self.ser.read(max(1, self.ser.in_waiting))

    def _read_line(self, timeout: float) -> bytes | None:
        deadline = time.time() + timeout
        while b"\n" not in self._buf:
            left = deadline - time.time()
            if left <= 0:
                return None
            self._buf += self._read_some(min(left, 0.1))
        line, self._buf = self._buf.split(b"\n", 1)
        return line.rstrip(b"\r")

    def _read_exact(self, n: int, timeout: float) -> bytes:
        deadline = time.time() + timeout
        while len(self._buf) < n:
            left = deadline - time.time()
            if left <= 0:
                raise KitError(f"timed out receiving data ({len(self._buf)} of {n} bytes)")
            self.ser.timeout = min(left, 0.2)
            self._buf += self.ser.read(min(65536, n - len(self._buf)) or 1)
        data, self._buf = self._buf[:n], self._buf[n:]
        return data

    def _next_reply(self, timeout: float) -> str | None:
        """Next '#' line from the firmware (other lines are skipped), or None."""
        deadline = time.time() + timeout
        while True:
            line = self._read_line(max(0.0, deadline - time.time()))
            if line is None:
                return None
            if line.startswith(b"#") and not line.startswith(SYNC_REPLIES):
                return line[1:].decode("ascii", "replace")

    def _reply(self, timeout: float = 2.0) -> str:
        text = self._next_reply(timeout)
        if text is None:
            self.mode = "unknown"
            raise KitError("no reply from the ESP32 (is the UART kit firmware flashed?)")
        if text.startswith("ERR"):
            raise KitError(text[4:])
        return text

    def _sync(self, timeout: float = 2.0):
        """Get the firmware into control mode, whatever mode it is in.

        Bridge mode: Ctrl+] c switches. Control mode: "c" is an unknown command,
        which is harmless. Nothing reaches the device either way.
        """
        self.ser.write(ESC + b"c\n")
        deadline = time.time() + timeout
        while True:
            line = self._read_line(max(0.0, deadline - time.time()))
            if line is None:
                self.mode = "unknown"
                raise KitError("the ESP32 didn't answer. Is the UART kit v2 firmware flashed? "
                               "(tools/flash.sh)")
            if line.startswith(SYNC_REPLIES):
                self.mode = "control"
                return

    def command(self, line: str, timeout: float = 2.0) -> str:
        # If the ESP32 was reset since the last command it is back in bridge
        # mode, and the command would be typed into the device.
        self._sync(timeout)
        self.ser.write(line.encode() + b"\n")
        return self._reply(timeout)

    # ---- modes ----
    def enter_control(self, timeout: float = 3.0) -> dict[str, str]:
        """Switch to control mode from whatever mode the firmware is in."""
        self._buf = b""
        self.ser.reset_input_buffer()
        self._sync(timeout)                   # fresh data: ends the replay glitch (see port.py)
        settle(self.ser)                      # drop anything stale or replayed
        self._buf = b""
        for _ in range(3):
            hello = self.command("HELLO")
            if "uartkit=" in hello:
                break
        else:
            raise KitError(f"unexpected reply to HELLO: {hello}")
        self.info = dict(kv.split("=", 1) for kv in hello.split()[1:] if "=" in kv)
        return self.info

    def status(self) -> str:
        return self.command("STATUS").removeprefix("OK uart ").strip()

    def set_uart(self, baud: int, data: int = 8, parity: str = "N", stop: int = 1,
                 invert: bool = False) -> str:
        r = self.command(f"UART baud={int(baud)} data={data} parity={parity} stop={stop} "
                         f"invert={int(bool(invert))}")
        return r.removeprefix("OK uart ").strip()

    def capture(self, pins=(16,), ms: int = 3000, wait_ms: int = 15000,
                edges: int = 20000) -> Capture:
        """Record raw edges. Waits up to wait_ms for the device to start
        sending, then records for ms milliseconds (or until the buffer is full)."""
        try:
            return self._capture(pins, ms, wait_ms, edges)
        finally:
            self._cancel.clear()

    def cancel(self):
        """Stop the capture that is running (or about to start) in another
        thread: its capture() call raises KitError within about half a second."""
        self._cancel.set()

    def _capture(self, pins, ms: int, wait_ms: int, edges: int) -> Capture:
        pin_list = ",".join(str(p) for p in pins)
        armed = self.command(f"CAPTURE pins={pin_list} ms={ms} wait_ms={wait_ms} edges={edges}")
        if not armed.startswith("ARMED"):
            raise KitError(f"unexpected reply: {armed}")
        deadline = time.time() + (ms + wait_ms) / 1000 + 10
        head = None
        while head is None and time.time() < deadline:
            if self._cancel.is_set():
                self.ser.write(ESC)           # the firmware looks for this every 150 ms
                if self._next_reply(1.0) is None:
                    self.mode = "unknown"     # older firmware: it carries on to the end
                settle(self.ser)              # the capture may just have finished: drop it
                self._buf = b""
                raise KitError("capture cancelled")
            head = self._next_reply(0.1)
        if head is None or head.startswith("ERR"):
            self.mode = "unknown"
            raise KitError(head[4:] if head else "the ESP32 stopped answering during the capture")
        if not head.startswith("CAP"):
            raise KitError(f"unexpected reply: {head}")
        f = dict(kv.split("=", 1) for kv in head.split()[1:])
        n = int(f["n"])
        raw = self._read_exact(5 * n, timeout=10 + n * 5 * 10 / PC_BAUD * 2)
        ts = [int.from_bytes(raw[i * 4:i * 4 + 4], "little") for i in range(n)]
        lv = list(raw[4 * n:5 * n])
        return Capture.from_records(int(f["tick_hz"]), [int(p) for p in f["pins"].split(",")],
                                    int(f["init"]), ts, lv,
                                    full=f.get("full") == "1" or n >= int(armed.split("max=")[1]))

    def bridge(self):
        """Switch to bridge mode. Sends nothing if the firmware is already in
        it, because the device would receive whatever we send."""
        if self.mode == "bridge":
            return
        settings = self.command("BRIDGE").removeprefix("OK bridge ")
        self.mode = "bridge"
        self._tx.set_rate(settings)

    # ---- bridge-mode data ----
    def read_available(self) -> bytes:
        data, self._buf = self._buf, b""
        n = self.ser.in_waiting
        if n:
            data += self.ser.read(n)
        return data

    def write(self, data: bytes):
        """Send to the device. Long data is sent bit by bit: keep calling pump()."""
        # Ctrl+] is the firmware's escape key: double it to send it literally.
        self._tx.write(data.replace(ESC, ESC + ESC))

    def pump(self) -> int:
        """Send more of what write() was given, as fast as the device takes it.
        Returns the number of bytes still to be sent."""
        return self._tx.pump()
