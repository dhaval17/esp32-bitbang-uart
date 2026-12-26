"""A simulated ESP32: the real uart_bridge.ino, compiled for the PC.

See sim/sim_main.cpp for what is modelled and for the SIM_* settings.
"""
import math
import os
import pty
import select
import shutil
import signal
import subprocess
import threading
import time
import tty

HERE = os.path.dirname(os.path.abspath(__file__))
CPU_HZ = 240_000_000


def compile_firmware(out, *defines):
    subprocess.run([shutil.which("g++"), "-std=c++17", "-O2", "-I", os.path.join(HERE, "sim"),
                    "-I", os.path.join(HERE, "..", "uart_bridge"), *defines, "-o", str(out),
                    os.path.join(HERE, "sim", "sim_main.cpp"), "-lutil", "-lpthread"], check=True)
    return str(out)


def write_wave(path, channels):
    """Save {pin: Channel} as the signals the firmware will see on its pins."""
    levels = sum(ch.init << pin for pin, ch in channels.items())
    edges = sorted((int(t * CPU_HZ), pin, lv) for pin, ch in channels.items()
                   for t, lv in zip(ch.times, ch.levels))
    with open(path, "w") as f:
        f.write(f"{levels}\n" + "".join(f"{t} {pin} {lv}\n" for t, pin, lv in edges))
    return str(path)


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return bool(cond())


class SimBoard:
    def __init__(self, exe, wave=None, **settings):
        env = dict(os.environ, **{f"SIM_{k.upper()}": str(v) for k, v in settings.items()})
        if wave:
            env["SIM_WAVE"] = wave
        self.proc = subprocess.Popen([exe], env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.port = self.proc.stderr.readline().split()[1].decode()
        self.received = bytearray()         # what the device got from the ESP32
        self.log = []                       # RESET, TX_NOT_IDLE
        self._threads = [threading.Thread(target=f, daemon=True) for f in (self._read_device, self._read_log)]
        for t in self._threads:
            t.start()
        time.sleep(0.15)                    # let setup() finish

    def _read_device(self):
        while data := self.proc.stdout.read1(65536):
            self.received += data

    def _read_log(self):
        for line in self.proc.stderr:
            self.log.append(line.decode().strip())

    def device_sends(self, data):
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def reset(self):
        self.proc.send_signal(signal.SIGUSR1)
        assert wait_for(lambda: "RESET" in self.log)
        time.sleep(0.15)

    def close(self):
        self.proc.terminate()
        self.proc.wait(5)
        for t in self._threads:
            t.join(5)
        for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            pipe.close()


class Cable:
    """The USB side between the PC and a simulated ESP32, where things get lost or come late.
    Without an ESP32, nobody answers. Open `port` instead of the ESP32's own."""

    def __init__(self, sim=None):
        self._pc, self._other = pty.openpty()       # the other end stays open, so the port never hangs up
        tty.setraw(self._other)
        os.set_blocking(self._pc, False)
        self.port = os.ttyname(self._other)
        self._esp = os.open(sim.port, os.O_RDWR | os.O_NOCTTY) if sim else None
        self.requests = []                  # when the PC sent a request for control mode
        self.cut = sim is None              # what the PC sends gets lost, as while the ESP32 starts
        self.delay = 0.0                    # s, for all that the ESP32 sends. math.inf: until this changes
        self._held = []                     # (when, what) the ESP32 sent that isn't passed on yet
        self._lock = threading.Lock()
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    @property
    def held(self) -> bytes:
        """What the ESP32 sent that isn't passed on yet."""
        with self._lock:
            return b"".join(data for _, data in self._held)

    def say(self, data):
        """The PC gets this, as if the ESP32 had sent it. What doesn't fit is lost."""
        try:
            os.write(self._pc, data)
        except BlockingIOError:
            pass

    def let_a_line_through(self):
        """Pass on the first line of what is held up."""
        with self._lock:
            line, end, rest = b"".join(data for _, data in self._held).partition(b"\n")
            assert end
            os.write(self._pc, line + end)
            self._held = [(time.monotonic(), rest)]

    def _run(self):
        ends = [self._pc] if self._esp is None else [self._pc, self._esp]
        while not self._over.is_set():
            for fd in select.select(ends, [], [], 0.002)[0]:
                data = os.read(fd, 65536)
                if fd == self._esp:
                    with self._lock:
                        self._held.append((time.monotonic(), data))
                    continue
                self.requests += [time.monotonic()] * data.count(b"\x1dc")
                if not self.cut:
                    os.write(self._esp, data)
            with self._lock:
                while self._held and self._held[0][0] + self.delay <= time.monotonic():
                    at, data = self._held.pop(0)
                    try:
                        sent = os.write(self._pc, data)
                    except BlockingIOError:         # nobody reads just now
                        sent = 0
                    if sent < len(data):
                        self._held.insert(0, (at, data[sent:]))
                        break

    def close(self):
        self._over.set()
        self._thread.join(5)
        for fd in (self._pc, self._other, self._esp):
            if fd is not None:
                os.close(fd)
