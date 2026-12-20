"""Talk to the ESP32 UART kit firmware over USB serial."""
from __future__ import annotations

import time

import serial
import serial.tools.list_ports

from .port import ESC, PC_BAUD, open_port, settle
from .signal import Capture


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
        self.mode = "unknown"
        self.info: dict[str, str] = {}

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

    def _reply(self, timeout: float = 2.0) -> str:
        """Next '#' line from the firmware (other lines are skipped)."""
        deadline = time.time() + timeout
        while True:
            line = self._read_line(max(0.0, deadline - time.time()))
            if line is None:
                raise KitError("no reply from the ESP32 (is the UART kit firmware flashed?)")
            if line.startswith(b"#"):
                text = line[1:].decode("ascii", "replace")
                if text.startswith("ERR"):
                    raise KitError(text[4:])
                return text

    def command(self, line: str, timeout: float = 2.0) -> str:
        self.ser.write(line.encode() + b"\n")
        return self._reply(timeout)

    # ---- modes ----
    def enter_control(self, timeout: float = 3.0) -> dict[str, str]:
        """Switch to control mode from whatever mode the firmware is in."""
        self._buf = b""
        self.ser.reset_input_buffer()
        # Bridge mode: Ctrl+] c switches. Control mode: "c" is an unknown
        # command, which is harmless. Either reply is fresh data, which also
        # ends the adapter's replay glitch (see port.py).
        self.ser.write(ESC + b"c\n")
        deadline = time.time() + timeout
        while True:
            line = self._read_line(max(0.0, deadline - time.time()))
            if line is None:
                raise KitError("the ESP32 didn't answer. Is the UART kit v2 firmware flashed? "
                               "(tools/flash.sh)")
            if line.startswith(b"#UARTKIT READY") or line.startswith(b"#ERR unknown command C"):
                break
        settle(self.ser)                      # drop anything stale or replayed
        self._buf = b""
        self.mode = "control"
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
        """Record raw edges. Waits up to wait_ms for the first edge, then
        records for ms milliseconds (or until the buffer is full)."""
        pin_list = ",".join(str(p) for p in pins)
        armed = self.command(f"CAPTURE pins={pin_list} ms={ms} wait_ms={wait_ms} edges={edges}")
        if not armed.startswith("ARMED"):
            raise KitError(f"unexpected reply: {armed}")
        head = self._reply(timeout=(ms + wait_ms) / 1000 + 10)
        if not head.startswith("CAP"):
            raise KitError(f"unexpected reply: {head}")
        f = dict(kv.split("=", 1) for kv in head.split()[1:])
        n = int(f["n"])
        raw = self._read_exact(5 * n, timeout=10 + n * 5 * 10 / PC_BAUD * 2)
        ts = [int.from_bytes(raw[i * 4:i * 4 + 4], "little") for i in range(n)]
        lv = list(raw[4 * n:5 * n])
        return Capture.from_records(int(f["tick_hz"]), [int(p) for p in f["pins"].split(",")],
                                    int(f["init"]), ts, lv)

    def bridge(self) -> str:
        r = self.command("BRIDGE")
        self.mode = "bridge"
        return r

    # ---- bridge-mode data ----
    def read_available(self) -> bytes:
        data, self._buf = self._buf, b""
        n = self.ser.in_waiting
        if n:
            data += self.ser.read(n)
        return data

    def write(self, data: bytes):
        # Ctrl+] is the firmware's escape key: double it to send it literally.
        self.ser.write(data.replace(ESC, ESC + ESC))
