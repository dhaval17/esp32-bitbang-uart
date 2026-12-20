"""Software UART decoder that works on captured edges."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass

from .signal import Channel

GAP_GUARD_S = 0.003     # frames this close before a blind gap are distrusted


@dataclass(frozen=True)
class FrameFormat:
    data: int = 8
    parity: str = "N"   # N, E, O
    stop: int = 1

    @property
    def bits(self) -> int:
        return 1 + self.data + (self.parity != "N") + self.stop

    def __str__(self):
        return f"{self.data}{self.parity}{self.stop}"

    @classmethod
    def parse(cls, s: str) -> "FrameFormat":
        s = s.strip().upper()
        return cls(int(s[0]), s[1], int(s[2]))


@dataclass
class Frame:
    t: float            # time of the start-bit edge (seconds)
    value: int
    framing_ok: bool    # stop bit(s) were idle-level
    parity_ok: bool     # True when there is no parity bit


def decode(ch: Channel, baud: float, fmt: FrameFormat = FrameFormat(), invert: bool = False,
           max_edges: int | None = None) -> list[Frame]:
    """Decode the channel like a UART receiver: find each start-bit edge, then
    sample every bit at its center. Frames overlapping a blind gap are dropped."""
    T = 1.0 / baud
    times, levels = ch.times, ch.levels
    n = len(times) if max_edges is None else min(len(times), max_edges)
    inv = 1 if invert else 0

    def logical(t):
        return ch.level_at(t) ^ inv

    frames: list[Frame] = []
    resyncs = ch.resyncs
    rp = 0                  # next resync not yet passed
    last_resync = None      # after a blind gap we may be mid-frame...
    need_idle = False       # ...so wait for a frame's worth of idle line
    i = 0
    while i < n:
        t0 = times[i]
        while rp < len(resyncs) and resyncs[rp] <= t0:
            last_resync = resyncs[rp]
            need_idle = True
            rp += 1
        before = (levels[i - 1] if i > 0 else ch.init) ^ inv
        after = levels[i] ^ inv
        if not (before == 1 and after == 0):        # not a falling (logical) edge
            i += 1
            continue
        if need_idle:
            idle_since = max(times[i - 1] if i > 0 else 0.0, last_resync)
            if t0 - idle_since < fmt.bits * T:      # can't tell a start bit from a data bit yet
                i += 1
                continue
            need_idle = False
        if logical(t0 + 0.5 * T) != 0:              # too short: glitch, not a start bit
            i += 1
            continue

        value = 0
        for k in range(fmt.data):
            if logical(t0 + (1.5 + k) * T):
                value |= 1 << k
        pos = 1 + fmt.data
        parity_ok = True
        if fmt.parity != "N":
            ones = bin(value).count("1") + logical(t0 + (pos + 0.5) * T)
            parity_ok = (ones % 2 == 0) if fmt.parity == "E" else (ones % 2 == 1)
            pos += 1
        framing_ok = all(logical(t0 + (pos + s + 0.5) * T) == 1 for s in range(fmt.stop))
        frame_end = t0 + (pos + fmt.stop) * T

        if frame_end <= ch.end and not _gap_between(ch.resyncs, t0, frame_end + GAP_GUARD_S):
            frames.append(Frame(t0, value, framing_ok, parity_ok))

        ready = t0 + (pos + fmt.stop - 0.5) * T     # middle of the last stop bit
        i = max(i + 1, bisect_left(times, ready, 0, n))
    return frames


def _gap_between(resyncs: list[float], a: float, b: float) -> bool:
    j = bisect_left(resyncs, a)
    return j < len(resyncs) and resyncs[j] <= b


def frames_to_text(frames: list[Frame], limit: int | None = None) -> str:
    """Printable text, with other bytes shown as \\xNN (newlines kept)."""
    out = []
    for f in frames[:limit]:
        v = f.value
        if v in (10, 9) or 32 <= v < 127:
            out.append(chr(v))
        elif v == 13:
            continue
        else:
            out.append(f"\\x{v:02x}")
    return "".join(out)


def frames_to_bytes(frames: list[Frame]) -> bytes:
    return bytes(f.value for f in frames)
