"""Work out an unknown UART's settings from a raw edge capture.

For each pin:
1. Activity: does it change at all?
2. Polarity: a UART line rests at its idle level between frames, so the level
   of the longest runs is the idle level. Idle LOW means inverted logic.
3. Bit time: every run between two edges lasts a whole number of bit times.
   Start from a low percentile of run lengths, then refine T so the runs fit
   whole multiples of T as closely as possible.
4. Frame format: decode with every common format (7/8 data bits, N/E/O
   parity, 1/2 stop bits, both polarities) and score each by framing errors,
   parity errors and how much of the result is readable text.
5. Sanity: a clock or PWM signal also decodes without errors, as the same byte
   over and over. Say so instead of calling it a UART.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .decode import FrameFormat, decode, frames_to_text
from .signal import Capture, Channel

STANDARD_BAUDS = [300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 38400, 57600,
                  74880, 76800, 115200, 128000, 230400, 250000, 256000, 460800, 500000,
                  576000, 921600, 1000000, 1500000, 2000000]

FORMATS = [FrameFormat(d, p, s) for d in (8, 7) for p in "NEO" for s in (1, 2)]
# Small preference for common formats when the data can't tell them apart
# (e.g. 8N2 traffic decodes perfectly as 8N1).
PRIOR = {"8N1": 0.0, "7E1": 0.01, "8E1": 0.015, "7O1": 0.02, "8O1": 0.02, "7N1": 0.025,
         "8N2": 0.03, "7E2": 0.035, "7N2": 0.04, "8E2": 0.04, "7O2": 0.045, "8O2": 0.045}

SCORE_EDGES = 8000          # edges used to compare formats (all are used for the preview)


@dataclass
class Candidate:
    fmt: FrameFormat
    invert: bool
    frames: int
    framing_err: float
    parity_err: float
    printable: float
    score: float            # lower is better

    @property
    def label(self) -> str:
        return f"{self.fmt}{' inverted' if self.invert else ''}"


@dataclass
class PinReport:
    pin: int
    edges: int
    active: bool
    idle_level: int | None = None
    invert: bool | None = None
    bit_time: float | None = None
    baud_measured: float | None = None
    baud: int | None = None             # what to configure (standard if close)
    baud_error: float | None = None     # measured vs. standard, fraction
    candidates: list[Candidate] = field(default_factory=list)
    confidence: str = "none"            # high / medium / low / none
    preview: str = ""
    note: str = ""

    @property
    def best(self) -> Candidate | None:
        return self.candidates[0] if self.candidates else None

    def summary(self) -> str:
        if not self.active:
            return f"GPIO{self.pin}: {self.note or 'no activity'}"
        b = self.best
        if not b:
            return f"GPIO{self.pin}: {self.edges} edges, {self.note}"
        return (f"GPIO{self.pin}: {self.baud} baud {b.label}  "
                f"(measured {self.baud_measured:.0f}, {self.baud_error:+.1%}; "
                f"{b.frames} frames, framing err {b.framing_err:.1%}, parity err {b.parity_err:.1%}, "
                f"{b.printable:.0%} text) confidence {self.confidence}"
                f"{': ' + self.note if self.note else ''}")


def detect(capture: Capture) -> list[PinReport]:
    reports = [detect_channel(ch) for ch in capture.channels]
    if capture.full:
        # All pins share one buffer: a fast pin ends the recording for the others.
        busiest = max(reports, key=lambda r: r.edges)
        for rep in reports:
            if not rep.active and rep is not busiest:
                seen = f"only {rep.edges} edges" if rep.edges else "nothing"
                rep.note = (f"{seen} in the first {capture.duration:.2f} s, then GPIO{busiest.pin} had filled "
                            f"the recording; record GPIO{rep.pin} without GPIO{busiest.pin}")
    return reports


def detect_channel(ch: Channel) -> PinReport:
    rep = PinReport(pin=ch.pin, edges=ch.edge_count, active=ch.edge_count >= 20)
    if not rep.active:
        rep.idle_level = ch.init
        rep.note = f"no activity ({ch.edge_count} edges), line stays {'HIGH' if ch.init else 'LOW'}"
        return rep

    runs = ch.runs()
    if len(runs) < 20:
        rep.note = "too few complete pulses to measure"
        return rep

    T = bit_time([d for d, _ in runs])
    if T is None:
        rep.note = "pulse widths don't fit a UART bit time (not UART, or a noisy line)"
        return rep
    rep.bit_time = T

    rep.idle_level, strong = idle_level(runs, T, ch.init)
    rep.invert = rep.idle_level == 0
    # How much to distrust decodes with the other polarity: a lot when long
    # idle stretches were seen, only a tie-breaker otherwise.
    polarity_penalty = 0.2 if strong else 0.03
    rep.baud_measured = 1.0 / T
    std = min(STANDARD_BAUDS, key=lambda b: abs(b - rep.baud_measured))
    rep.baud_error = (rep.baud_measured - std) / std
    rep.baud = std if abs(rep.baud_error) <= 0.04 else int(round(rep.baud_measured))

    cands = []
    for inv in (rep.invert, not rep.invert):
        for fmt in FORMATS:
            c = score_format(ch, rep.baud, fmt, inv, max_edges=SCORE_EDGES)
            if c:
                if inv != rep.invert:
                    c.score += polarity_penalty    # disagrees with the idle level
                cands.append(c)
    cands.sort(key=lambda c: c.score)
    rep.candidates = cands
    if not cands:
        rep.note = "no format produced frames"
        return rep

    best = cands[0]
    margin = cands[1].score - best.score if len(cands) > 1 else 1.0
    if best.frames >= 30 and best.framing_err < 0.01 and best.parity_err < 0.01:
        rep.confidence = "high" if margin > 0.02 or best.fmt == FrameFormat() else "medium"
    elif best.framing_err < 0.05 and best.parity_err < 0.05:
        rep.confidence = "medium"
    else:
        rep.confidence = "low"
    rep.invert = best.invert
    frames = decode(ch, rep.baud, best.fmt, best.invert)
    rep.preview = frames_to_text(frames, limit=4000)
    if is_periodic(runs, T):
        rep.confidence = "low"
        rep.note = "a steady repeating signal, so probably a clock or PWM, not a UART"
    elif len({f.value for f in frames}) == 1:
        rep.confidence = "low"
        rep.note = "every character is the same: a clock or PWM, or a device repeating one character"
    return rep


def is_periodic(runs: list[tuple[float, int]], T: float) -> bool:
    """True if nearly all HIGH pulses have one length and nearly all LOW ones too."""
    for level in (0, 1):
        d = sorted(x for x, lv in runs if lv == level)
        if not d:
            return False
        middle = d[len(d) // 2]
        if sum(abs(x - middle) < 0.25 * T for x in d) < 0.98 * len(d):
            return False
    return True


def idle_level(runs: list[tuple[float, int]], T: float, fallback: int) -> tuple[int, bool]:
    """The line's idle level, and whether the evidence is strong.

    Inside a frame the active level lasts at most 9 bit times (start bit plus
    8 zero data bits), so any run longer than 11 bit times is idle time. In
    dense traffic with no such pauses, fall back to the level before the
    capture's first edge (the capture waits for a quiet line to change).
    """
    long_runs = [(d, lv) for d, lv in runs if d > 11.5 * T]
    high = sum(d for d, lv in long_runs if lv == 1)
    low = sum(d for d, lv in long_runs if lv == 0)
    if len(long_runs) >= 3 and high != low:
        return (1 if high > low else 0), True
    return fallback, False


def bit_time(durations: list[float]) -> float | None:
    """Estimate the bit time from run lengths (each a whole number of bits)."""
    d = sorted(durations)
    base = d[max(0, int(len(d) * 0.05))]
    if base <= 0:
        return None
    best = None
    for k in (1, 2, 3):                         # base might be 2 or 3 bits long
        T, fit = _refine(d, base / k)
        if T is None:
            continue
        if fit < 0.12:
            return T                            # largest T that fits well
        if best is None or fit < best[1]:
            best = (T, fit)
    if best and best[1] < 0.2:
        return best[0]
    return None


def _refine(d: list[float], T: float) -> tuple[float | None, float]:
    for _ in range(8):
        sel = [x for x in d if x <= 11.5 * T]   # longer runs are idle time
        if len(sel) < 10:
            return None, 1.0
        ks = [max(1, round(x / T)) for x in sel]
        T = sum(sel) / sum(ks)
    sel = [x for x in d if x <= 11.5 * T]
    fit = sum(abs(x / T - max(1, round(x / T))) for x in sel) / len(sel)
    return T, fit


def score_format(ch: Channel, baud: float, fmt: FrameFormat, invert: bool,
                 max_edges: int | None = None) -> Candidate | None:
    frames = decode(ch, baud, fmt, invert, max_edges=max_edges)
    n = len(frames)
    if n < 5:
        return None
    fe = sum(not f.framing_ok for f in frames) / n
    pe = sum(not f.parity_ok for f in frames) / n
    good = [f.value for f in frames if f.framing_ok]
    printable = (sum(1 for v in good if 32 <= v < 127 or v in (9, 10, 13)) / len(good)) if good else 0.0
    score = 3 * fe + 2 * pe + 0.3 * (1 - printable) + PRIOR.get(str(fmt), 0.05)
    return Candidate(fmt, invert, n, fe, pe, printable, score)
