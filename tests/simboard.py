"""A simulated ESP32: the real uart_bridge.ino, compiled for the PC.

See sim/sim_main.cpp for what is modelled and for the SIM_* settings.
"""
import os
import shutil
import signal
import subprocess
import threading
import time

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
