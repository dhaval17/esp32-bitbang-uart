"""The terminal's text: device bytes to lines, colours, times and a cursor. No Qt."""
from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import groupby


@dataclass(frozen=True)
class Style:
    fg: int | str | None = None     # 0-15, or "#rrggbb"
    bg: int | str | None = None
    bold: bool = False
    inverse: bool = False


PLAIN = Style()

# Plain text in one piece, so that a fast device costs little; then whole escape sequences and controls.
TOKEN = re.compile(
    r"(?P<text>[^\x00-\x1f\x7f-\x9f\u2028\u2029]+)"
    r"|\x1b\[(?P<params>[0-?]*)(?P<inter>[ -/]*)(?P<final>[@-~])"
    r"|\x1b\][^\x00-\x1f]*(?:\x07|\x1b\\)"       # OSC (window title)
    r"|\x1b[ -/]+[0-~]"                          # character sets
    r"|\x1b(?P<short>[0-Z\\^-~])"                 # other two-character sequences
    r"|(?P<control>[\x00-\x1f\x7f-\x9f\u2028\u2029])")     # Qt would break the line at the last two
# The start of a sequence whose rest has not arrived yet.
UNFINISHED = re.compile(r"\x1b(?:\[[0-?]*[ -/]*|\][^\x00-\x1f]*\x1b?|[ -/]*)\Z")
MAX_SEQUENCE = 4096                 # longer than this is noise, not a sequence

ERROR = re.compile(
    r"(?<!\b0 )(?<!\bno )"          # "0 errors" and "no error" are good news
    r"\b(error|errors|fail(ed|ure|s)?|fatal|panic|oops|denied|cannot|can't|unable|no such|not found|invalid"
    r"|corrupt(ed)?|bad crc)\b", re.IGNORECASE)


def is_error(text: str) -> bool:
    """Does the line look like it reports a problem?"""
    return ERROR.search(text) is not None


class Line:
    """One line of the terminal."""
    __slots__ = ("text", "time", "_styles")

    def __init__(self, time: float):
        self.text = ""
        self.time = time            # when its first character arrived
        self._styles: list[Style] | None = None     # one per character; None: all plain, to save memory

    def shown_time(self) -> str:
        """The time as the user sees it; "" for an empty line, where nothing arrived or it was erased."""
        return f"{datetime.fromtimestamp(self.time):%H:%M:%S.%f}"[:-3] if self.text else ""

    def runs(self) -> list[tuple[str, Style]]:
        """The text in pieces of one style each."""
        if self._styles is None:
            return [(self.text, PLAIN)] if self.text else []
        runs, start = [], 0
        for style, same in groupby(self._styles):
            end = start + sum(1 for _ in same)
            runs.append((self.text[start:end], style))
            start = end
        return runs

    def _splice(self, start: int, end: int, new: str, style: Style = PLAIN):
        """Replace text[start:end] with new, padding with spaces up to start."""
        if self._styles is None and style != PLAIN:
            self._styles = [PLAIN] * len(self.text)
        if self._styles is not None:
            self._styles += [PLAIN] * (start - len(self._styles))
            self._styles[start:end] = [style] * len(new)
        self.text = self.text[:start].ljust(start) + new + self.text[end:]


class Screen:
    MAX_LINES = 50_000
    MAX_LINE = 1_000
    SCREEN_LINES = 24               # the last lines, which cursor moves and erasing may reach

    def __init__(self):
        self._utf8 = codecs.getincrementaldecoder("utf-8")("replace")
        self._pending = ""          # an unfinished escape sequence
        self._style = PLAIN
        self._homed = False         # the last thing was ESC[H, so ESC[J now means "clear"
        self.clear()

    def clear(self) -> None:
        """Forget all the text."""
        self.lines = [Line(0.0)]
        self.row = self.col = 0
        self.page_top = 0
        self.dropped = 0
        self._top = 0               # the first line of the screen
        self._saved: tuple[int, int] | None = None      # a saved cursor: row, column
        self._unstamped = True      # the first line has no time yet
        self._changed: int | None = None

    def feed(self, data: bytes, now: float) -> int:
        """Show what the device sent. Returns the index of the first changed line."""
        self._begin(now)
        s = self._pending + self._utf8.decode(data)
        self._pending = ""
        pos = 0
        while pos < len(s):
            m = TOKEN.match(s, pos)
            if m["control"] == "\x1b":          # an ESC that starts no whole sequence
                if len(s) - pos <= MAX_SEQUENCE and UNFINISHED.match(s, pos):
                    self._pending = s[pos:]
                    break
            pos = m.end()
            homed, self._homed = self._homed, False
            if m["text"]:
                self._write(m["text"], self._style, now)
            elif m["control"]:
                self._control(m["control"], now)
            elif m["final"] and not m["inter"]:
                self._csi(m["params"], m["final"], homed, now)
            elif m["short"] == "7":
                self._save()
            elif m["short"] == "8":
                self._restore()
        return self._end()

    def feed_hex(self, data: bytes, now: float) -> int:
        """Show the bytes as hex numbers, with a new line after each LF."""
        self._begin(now)
        self._utf8.reset()          # half a character or sequence means nothing after this
        self._pending, self._homed = "", False
        self._to_end()
        for part in re.split(rb"(?<=\n)", data):
            words = part.hex(" ")
            while words:
                space = " " if self.col else ""
                fit = (self.MAX_LINE - self.col - len(space) + 1) // 3      # whole bytes only
                if fit <= 0:
                    self._newline(now)
                    continue
                self._write(space + words[:3 * fit - 1], PLAIN, now)
                words = words[3 * fit:]
            if part.endswith(b"\n"):
                self._newline(now)
        return self._end()

    def note(self, text: str, now: float) -> int:
        """Add a line of our own, apart from what the device sends."""
        self._begin(now)
        self._homed = False
        self._to_end()
        if self.col:
            self._newline(now)
        self._write("[uart kit] " + text, PLAIN, now)
        self._newline(now)
        return self._end()

    def text(self, times: bool = False) -> str:
        """Everything, for saving or copying."""
        if not times:
            return "\n".join(line.text for line in self.lines)
        return "\n".join(f"{line.shown_time():12}  {line.text}" for line in self.lines)

    def _begin(self, now: float):
        self._changed = None
        if self._unstamped:
            self.lines[0].time = now
            self._unstamped = False
            self._touch(0)

    def _end(self) -> int:
        """Drop the oldest lines, once per call because it moves the whole list."""
        self.dropped = max(0, len(self.lines) - self.MAX_LINES)
        if self.dropped:
            del self.lines[:self.dropped]
            self.row = max(0, self.row - self.dropped)
            self.page_top = max(0, self.page_top - self.dropped)
            self._top = max(0, self._top - self.dropped)
            if self._saved:
                self._saved = self._saved[0] - self.dropped, self._saved[1]
        if self._changed is None:           # only the cursor moved, if anything
            return self.row
        return max(0, self._changed - self.dropped)

    def _touch(self, row: int):
        if self._changed is None or row < self._changed:
            self._changed = row

    def _screen_top(self) -> int:
        """The highest line the device can reach. It never moves back up, or erasing again and again
        would get to ever older lines."""
        self._top = max(self._top, self.page_top, len(self.lines) - self.SCREEN_LINES)
        return self._top

    def _save(self):
        self._saved = self.row, self.col

    def _restore(self):
        if self._saved:
            row, self.col = self._saved
            self.row = max(self._screen_top(), min(row, len(self.lines) - 1))

    def _to_end(self):
        self.row = len(self.lines) - 1
        self.col = len(self.lines[-1].text)

    def _newline(self, now: float):
        self.row += 1
        self.col = 0
        if self.row == len(self.lines):
            self.lines.append(Line(now))
            self._touch(self.row)

    def _write(self, text: str, style: Style, now: float):
        start = 0
        while start < len(text):
            if self.col >= self.MAX_LINE:
                self._newline(now)
            piece = text[start:start + self.MAX_LINE - self.col]
            line = self.lines[self.row]
            if not line.text:
                line.time = now
            line._splice(self.col, self.col + len(piece), piece, style)
            self._touch(self.row)
            self.col += len(piece)
            start += len(piece)

    def _control(self, char: str, now: float):
        if char == "\n":
            self._newline(now)
        elif char == "\r":
            self.col = 0
        elif char == "\b":
            self.col = max(0, self.col - 1)
        elif char == "\t":
            self.col = max(self.col, min((self.col // 8 + 1) * 8, self.MAX_LINE - 1))
        # the bell and everything else: nothing to show

    def _csi(self, params: str, final: str, homed: bool, now: float):
        try:
            numbers = [int(p or 0) for p in params.split(";")]
        except ValueError:          # private sequences such as ESC[?25l
            return
        first = numbers[0]
        n = max(1, first)
        line = self.lines[self.row]
        last_col = self.MAX_LINE - 1
        if final == "m":
            self._sgr(numbers)
            self._homed = homed         # a colour change between ESC[H and ESC[J: still a clear
        elif final == "s" and not params:
            self._save()
        elif final == "u" and not params:
            self._restore()
        elif final == "A":
            self.row = max(self._screen_top(), self.row - n)
        elif final == "B":
            self.row = min(len(self.lines) - 1, self.row + n)
        elif final == "C":
            self.col = min(last_col, self.col + n)
        elif final == "D":
            self.col = max(0, self.col - n)
        elif final == "G":
            self.col = min(last_col, n - 1)
        elif final == "H":
            column = max(1, numbers[1]) if len(numbers) > 1 else 1
            self.row = min(len(self.lines) - 1, self._screen_top() + n - 1)
            self.col = min(last_col, column - 1)
            self._homed = n == 1 and column == 1
        elif final == "J" and (first == 2 or first == 0 and homed):
            self._new_page(now)
        elif final == "J" and first == 0:
            self._screen_top()          # note where the screen starts before it gets shorter
            del self.lines[self.row + 1:]
            if self.col < len(line.text):
                line._splice(self.col, len(line.text), "")
            self._touch(self.row)
        elif final == "K" and first in (0, 1, 2):
            start = self.col if first == 0 else 0
            end = min(self.col + 1, len(line.text)) if first == 1 else len(line.text)
            if start < end:
                line._splice(start, end, " " * (end - start) if first == 1 else "")
                self._touch(self.row)
        elif final == "P" and self.col < len(line.text):
            line._splice(self.col, self.col + n, "")
            self._touch(self.row)
        elif final == "@" and self.col < len(line.text):
            line._splice(self.col, self.col, " " * min(n, self.MAX_LINE - self.col))
            if len(line.text) > self.MAX_LINE:
                line._splice(self.MAX_LINE, len(line.text), "")
            self._touch(self.row)

    def _new_page(self, now: float):
        """What `clear` does: go on below, on an empty line, and keep the old text."""
        if self.lines[-1].text:
            self.lines.append(Line(now))
            self._touch(len(self.lines) - 1)
        self.page_top = self.row = len(self.lines) - 1
        self.col = 0

    def _sgr(self, numbers: list[int]):
        """Colours and the like."""
        style = self._style
        codes = iter(numbers)
        for code in codes:
            if code == 0:
                style = PLAIN
            elif code in (1, 22):
                style = replace(style, bold=code == 1)
            elif code in (7, 27):
                style = replace(style, inverse=code == 7)
            elif 30 <= code <= 37 or 90 <= code <= 97:
                style = replace(style, fg=code % 10 + (8 if code >= 90 else 0))
            elif 40 <= code <= 47 or 100 <= code <= 107:
                style = replace(style, bg=code % 10 + (8 if code >= 100 else 0))
            elif code in (39, 49):
                style = replace(style, **{"fg" if code == 39 else "bg": None})
            elif code in (38, 48):
                colour = _long_colour(codes)
                if colour is not None:
                    style = replace(style, **{"fg" if code == 38 else "bg": colour})
        self._style = style


def _long_colour(codes) -> int | str | None:
    """The colour after SGR 38 or 48: "5;n" from the 256, or "2;r;g;b"."""
    kind = next(codes, None)
    if kind == 2:
        rgb = [next(codes, 0) for _ in range(3)]
    elif kind == 5:
        n = next(codes, 0)
        if n < 16:
            return n
        if n < 232:             # a 6x6x6 colour cube
            rgb = [(0, 95, 135, 175, 215, 255)[(n - 16) // step % 6] for step in (36, 6, 1)]
        else:                   # greys
            rgb = [8 + 10 * (n - 232)] * 3
    else:
        return None
    return "#" + "".join(f"{min(v, 255):02x}" for v in rgb)
