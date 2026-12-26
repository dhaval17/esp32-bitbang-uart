"""Raw edge captures.

The firmware records, for up to 7 pins at once, every moment any pin changes:
a CPU-cycle timestamp and the levels of all pins after the change. Every
~150 ms it pauses for ~1 ms (so the ESP32's watchdogs stay happy); the first
record after each pause is flagged as a resync point because changes during the
pause were not seen.

This module turns those records into per-pin Channels (times of level changes,
in seconds), and can synthesize UART signals for testing.
"""
from __future__ import annotations

import json
import random
from bisect import bisect_right
from dataclasses import dataclass, field

RESYNC_FLAG = 0x80


@dataclass
class Channel:
    """One pin's signal: its level before the first change, then each change."""
    pin: int
    init: int                                   # physical level before times[0]
    times: list[float] = field(default_factory=list)    # seconds
    levels: list[int] = field(default_factory=list)     # level after each time
    resyncs: list[float] = field(default_factory=list)  # end of each blind gap
    end: float = 0.0                            # end of the capture

    def level_at(self, t: float) -> int:
        i = bisect_right(self.times, t) - 1
        return self.init if i < 0 else self.levels[i]

    @property
    def edge_count(self) -> int:
        return len(self.times)

    def runs(self) -> list[tuple[float, int]]:
        """(duration, level) of each complete run between two changes,
        skipping runs that contain a blind gap."""
        out = []
        r = 0
        for i in range(1, len(self.times)):
            a, b = self.times[i - 1], self.times[i]
            while r < len(self.resyncs) and self.resyncs[r] < a:
                r += 1
            if r < len(self.resyncs) and self.resyncs[r] <= b:
                continue                        # a gap ended inside this run
            out.append((b - a, self.levels[i - 1]))
        return out


@dataclass
class Capture:
    """A capture: raw records plus one Channel per pin."""
    tick_hz: float
    pins: list[int]
    init: int                                   # bit i = pin i level before start
    ts: list[int]                               # raw CPU-cycle timestamps (32-bit)
    lv: list[int]                               # raw level bytes
    channels: list[Channel] = field(default_factory=list)
    full: bool = False                          # the buffer filled up, so recording ended early

    @classmethod
    def from_records(cls, tick_hz, pins, init, ts, lv, full=False) -> "Capture":
        cap = cls(float(tick_hz), list(pins), int(init), list(ts), list(lv), full=bool(full))
        cap._build_channels()
        return cap

    def _build_channels(self):
        # Unwrap the 32-bit cycle counter into seconds since the first record.
        times = []
        acc = 0
        prev = self.ts[0] if self.ts else 0
        for t in self.ts:
            acc += (t - prev) & 0xFFFFFFFF
            prev = t
            times.append(acc / self.tick_hz)
        end = times[-1] if times else 0.0

        self.channels = []
        for i, pin in enumerate(self.pins):
            level = (self.init >> i) & 1
            ch = Channel(pin=pin, init=level, end=end)
            for t, v in zip(times, self.lv):
                new = (v >> i) & 1
                if v & RESYNC_FLAG:
                    ch.resyncs.append(t)
                if new != level:
                    ch.times.append(t)
                    ch.levels.append(new)
                    level = new
            self.channels.append(ch)

    @property
    def duration(self) -> float:
        return self.channels[0].end if self.channels else 0.0

    @property
    def gaps(self) -> int:
        return sum(1 for v in self.lv if v & RESYNC_FLAG)

    # ---- files ----
    def save(self, path: str):
        with open(path, "w") as f:
            json.dump({"format": "uartkit-capture-1", "tick_hz": self.tick_hz, "pins": self.pins,
                       "init": self.init, "full": self.full, "ts": self.ts, "lv": self.lv}, f)

    @classmethod
    def load(cls, path: str) -> "Capture":
        with open(path) as f:
            d = json.load(f)
        return cls.from_records(d["tick_hz"], d["pins"], d["init"], d["ts"], d["lv"], d.get("full", False))


# ---------------------------------------------------------------------------
# Synthetic UART signals, for tests and demos
# ---------------------------------------------------------------------------

def frame_bits(value: int, data: int = 8, parity: str = "N", stop: int = 1) -> list[int]:
    """Logical bits of one UART frame: start, data (LSB first), parity, stop."""
    bits = [0] + [(value >> k) & 1 for k in range(data)]
    if parity in ("E", "O"):
        ones = sum(bits[1:])
        bits.append(ones % 2 if parity == "E" else 1 - ones % 2)
    bits += [1] * stop
    return bits


def synthesize(payload: bytes, baud: float, data: int = 8, parity: str = "N", stop: int = 1,
               invert: bool = False, idle_bits=(0, 3), burst_gap: float = 0.0,
               jitter_s: float = 0.0, resolution_s: float = 0.0, pin: int = 16,
               seed: int = 1, lead_in: float = 0.001) -> Channel:
    """Build the Channel a capture of this UART traffic would produce.

    idle_bits: random number of idle bit-times between frames (range).
    burst_gap: extra idle time after each '\\n' (seconds), like log lines.
    jitter_s / resolution_s: timing noise and timestamp quantization, to mimic
    the firmware's polling (about 0.1-0.2 us on a 240 MHz ESP32).
    """
    rnd = random.Random(seed)
    T = 1.0 / baud
    idle = 0 if invert else 1
    t = lead_in
    level = idle
    ch = Channel(pin=pin, init=idle)

    def emit(tt, phys):
        nonlocal level
        if phys != level:
            if jitter_s:
                tt += rnd.gauss(0, jitter_s)
            if resolution_s:
                tt = round(tt / resolution_s) * resolution_s
            if ch.times and tt <= ch.times[-1]:
                tt = ch.times[-1] + 1e-9
            ch.times.append(tt)
            ch.levels.append(phys)
            level = phys

    for byte in payload:
        for b in frame_bits(byte, data, parity, stop):
            emit(t, b ^ invert)
            t += T
        t += rnd.randint(*idle_bits) * T
        if burst_gap and byte == 0x0A:
            t += burst_gap
    ch.end = t + 10 * T
    return ch
