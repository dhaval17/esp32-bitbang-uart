"""Software UART decoder that works on captured edges."""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass

from .signal import Channel

BLIND_S = 0.0015        # a blind gap lasts about 1 ms, and less than this
# Finding the frames again after a blind gap, in traffic without pauses:
TRIAL_FRAMES = 40       # how many frames to try from each possible start edge
TRIAL_MIN = 3           # error-free frames needed when the next gap cuts a trial short
TRIAL_NOISY = 8         # ...or when an error does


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
    return _Decoder(ch, baud, fmt, invert, max_edges).run()


class _Decoder:
    def __init__(self, ch, baud, fmt, invert, max_edges):
        self.ch, self.fmt = ch, fmt
        self.T = 1.0 / baud
        self.span = fmt.bits * self.T           # length of one frame
        self.inv = 1 if invert else 0
        self.n = len(ch.times) if max_edges is None else min(len(ch.times), max_edges)
        # A gap shorter than half a bit can't change any bit's center: the
        # level is known again before the next one is sampled.
        self.resyncs = [] if BLIND_S < self.T / 2 else ch.resyncs
        # A resync marks the end of a blind gap. Everything was seen up to here
        # before it: at least the last edge, or as long as a gap can last.
        self.seen_until = []
        for r in self.resyncs:
            k = bisect_left(ch.times, r)
            self.seen_until.append(max(ch.times[k - 1] if k else 0.0, r - BLIND_S))

    def logical(self, t: float) -> int:
        return self.ch.level_at(t) ^ self.inv

    def next_start(self, i: int) -> int | None:
        """Index of the first possible start-bit edge at or after edge i."""
        ch, inv = self.ch, self.inv
        while i < self.n:
            before = (ch.levels[i - 1] if i > 0 else ch.init) ^ inv
            if before == 1 and ch.levels[i] ^ inv == 0:     # a falling (logical) edge...
                if self.logical(ch.times[i] + 0.5 * self.T) == 0:   # ...not a glitch
                    return i
            i += 1
        return None

    def read(self, i: int) -> tuple[Frame, int]:
        """The frame that starts at edge i, and the first edge after it."""
        t0, T, fmt = self.ch.times[i], self.T, self.fmt
        value = 0
        for k in range(fmt.data):
            if self.logical(t0 + (1.5 + k) * T):
                value |= 1 << k
        pos = 1 + fmt.data
        parity_ok = True
        if fmt.parity != "N":
            ones = bin(value).count("1") + self.logical(t0 + (pos + 0.5) * T)
            parity_ok = (ones % 2 == 0) if fmt.parity == "E" else (ones % 2 == 1)
            pos += 1
        framing_ok = all(self.logical(t0 + (pos + s + 0.5) * T) == 1 for s in range(fmt.stop))
        ready = t0 + (pos + fmt.stop - 0.5) * T             # middle of the last stop bit
        after = max(i + 1, bisect_left(self.ch.times, ready, 0, self.n))
        return Frame(t0, value, framing_ok, parity_ok), after

    def run(self) -> list[Frame]:
        times, resyncs = self.ch.times, self.resyncs
        frames: list[Frame] = []
        rp = 0                  # next resync not yet passed
        lost = False            # after a blind gap we may be mid-frame
        i = self.next_start(0)
        while i is not None:
            t0 = times[i]
            while rp < len(resyncs) and resyncs[rp] <= t0:
                rp += 1
                lost = True
            if lost:
                idle_since = max(times[i - 1] if i > 0 else 0.0, resyncs[rp - 1])
                if t0 - idle_since < self.span:             # no pause: could be a data bit
                    limit = self.seen_until[rp] if rp < len(resyncs) else self.ch.end
                    found, i = self.realign(i, limit, frames[-1].t if frames else None)
                    if not found:
                        continue
                    t0 = times[i]
                lost = False
            frame, after = self.read(i)
            frame_end = t0 + self.span
            if frame_end <= self.ch.end and self.seen(t0, frame_end):
                frames.append(frame)
            i = self.next_start(after)
        return frames

    def seen(self, start: float, end: float) -> bool:
        """True if no blind gap can have touched the frame from start to end.
        An edge exactly at a resync really happened at some point in the gap."""
        j = bisect_left(self.resyncs, start)
        return j == len(self.resyncs) or end <= self.seen_until[j]

    def realign(self, i: int, limit: float, last_t: float | None) -> tuple[bool, int | None]:
        """Work out which edge starts a frame, in traffic without pauses.

        Within one frame length of edge i, one falling edge is a real start bit
        and the others are data bits. Decoding from a data bit soon hits a wrong
        stop bit, so try them all and keep those that stay error-free. Returns
        (True, edge to decode from), or (False, edge to try again from).
        """
        times = self.ch.times
        clean, noisy = [], []
        end = times[i] + self.span
        j = i
        while j is not None and times[j] < end:
            starts, error = self.trial(j, limit)
            if not error:
                clean.append(starts)
            elif len(starts) >= TRIAL_NOISY:
                noisy.append(starts)
            j = self.next_start(j + 1)
        if any(len(starts) >= TRIAL_MIN for starts in clean):
            # Several can survive. If they run into the same start bit later,
            # that one is certain.
            common = set(clean[0]).intersection(*clean[1:])
            if common:
                return True, min(common)
            # Otherwise, if frames follow each other directly, one alignment
            # continues the frames from before the gap.
            if last_t is not None:
                for starts in clean:
                    if self.back_to_back([last_t] + [times[s] for s in starts]):
                        return True, starts[0]
        elif noisy and not clean:
            return True, max(noisy, key=len)[0]
        return False, j

    def back_to_back(self, starts: list[float]) -> bool:
        """True if these frames are all a whole number of frame lengths apart."""
        steps = [(b - a) / self.span for a, b in zip(starts, starts[1:])]
        return all(abs(x - round(x)) * self.fmt.bits < 0.3 for x in steps)

    def trial(self, i: int | None, limit: float) -> tuple[list[int], bool]:
        """Decode from edge i until an error, `limit` or TRIAL_FRAMES frames.
        Returns the start edges of the good frames, and whether it hit an error."""
        starts: list[int] = []
        while i is not None and len(starts) < TRIAL_FRAMES and self.ch.times[i] + self.span <= limit:
            frame, after = self.read(i)
            if not (frame.framing_ok and frame.parity_ok):
                return starts, True
            starts.append(i)
            i = self.next_start(after)
        return starts, False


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
