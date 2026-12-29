"""The terminal's text handling: device bytes to lines, colours, times and cursor."""
import random
import time

import pytest

from uartkit.term import Screen, Style, is_error

PROMPT = b"# "
# What the MT7620 router sent back on 2026-12-26: (key, reply, last line, cursor column)
ROUTER = [
    ("i d",        b"id",                                             "# id",      4),
    ("Backspace",  b"\x08 \x08",                                      "# i ",      3),
    ("d",          b"d",                                              "# id",      4),
    ("Enter",      b"\r\nuid=0(Admin) gid=0(Admin)\r\n# ",            "# ",        2),
    ("Up",         b"\r# id\x1b[J",                                   "# id",      4),
    ("Left",       b"\x08",                                           "# id",      3),
    ("x",          b"xd\x08",                                         "# ixd",     4),
    ("Ctrl+A",     b"\x08\x08",                                       "# ixd",     2),
    ("Ctrl+C",     b"ixd\r\n# ",                                      "# ",        2),
    ("upti Tab",   b"upti\x08\x08\x08\x08\r# uptime \x1b[J",          "# uptime ", 9),
    ("Ctrl+C",     b"\r\n# ",                                         "# ",        2),
    ("mk Tab",     b"mk\x07\x08\x08\r# mk\x1b[J",                     "# mk",      4),
    ("Tab",        b"\r\nmkdir  mknod\r\n\r# mk\x1b[J",               "# mk",      4),
]


def texts(screen):
    return [line.text for line in screen.lines]


def fed(data, size=None):
    """A screen given data whole, or in pieces of `size` bytes."""
    s = Screen()
    size = size or max(len(data), 1)
    for i in range(0, len(data), size):
        s.feed(data[i:i + size], 0)
    return s


@pytest.mark.parametrize("size", [1000, 1])          # whole replies, and byte by byte
def test_line_editing_as_the_router_does_it(size):
    s = Screen()
    s.feed(PROMPT, 0)
    for key, reply, last, col in ROUTER:
        for i in range(0, len(reply), size):
            s.feed(reply[i:i + size], 0)
        assert (s.lines[-1].text, s.col) == (last, col), key
    assert "# ixd" in texts(s)


def test_long_line_is_broken_by_the_device_at_80_columns():
    s = fed(b"# id " + b"a" * 75 + b"\r\r\n" + b"a" * 15)
    assert [len(line.text) for line in s.lines] == [80, 15]


@pytest.mark.parametrize("data,lines", [
    (b"\n\r\n\rU-Boot 1.1.3\n\r", ["", "", "U-Boot 1.1.3", ""]),
    (b"one\ntwo\r\nthree", ["one", "two", "three"]),         # a bare LF also returns to column 0
    (b"a\tb", ["a       b"]),
    (b"a\x1b[?25lb\x1b]0;title\x07c\x1b(Bd\x1b[6ne", ["abcde"]),
    (b"\xff\xfeok", ["\ufffd\ufffdok"]),
    ("h\u00e9".encode(), ["h\u00e9"]),
    (b"a\x1b]0;t\x1b\\b\x1b=c\x00d\x7fe", ["abcde"]),
    ("a\u2028b\u2029c\x85d".encode(), ["abcd"]),             # Qt would break the line at these
])
def test_text(data, lines):
    assert texts(fed(data)) == lines
    assert texts(fed(data, 1)) == lines


@pytest.mark.parametrize("data,lines", [
    (b"abcdef\r\x1b[2C\x1b[K", ["ab"]),
    (b"abcdef\r\x1b[2C\x1b[1K", ["   def"]),
    (b"abcdef\x1b[2K", [""]),
    (b"abcdef\r\x1b[2C\x1b[2P", ["abef"]),
    (b"abcdef\r\x1b[2C\x1b[2@", ["ab  cdef"]),
    (b"abcdef\r\x1b[2C\x1b[2@XY", ["abXYcdef"]),
    (b"abcdef\x1b[3DX", ["abcXef"]),
    (b"abcdef\x1b[2GX", ["aXcdef"]),
    (b"ab\x1b[3Cx", ["ab   x"]),
    (b"one\r\ntwo\x1b[AX", ["oneX", "two"]),
    (b"one\r\ntwo\x1b[A\x1b[BX", ["one", "twoX"]),
    (b"one\r\ntwo\x1b[9BX", ["one", "twoX"]),                # down stops at the last line
    (b"one\r\ntwo\r\nsix\x1b[1;2HX", ["oXe", "two", "six"]),
    (b"one\r\ntwo\r\nsix\x1b[2A\r\x1b[J", [""]),             # erase to the end takes the lines below
    (b"one\r\ntwo\x1b[A\nX", ["one", "Xwo"]),                # LF moves down without adding a line
])
def test_cursor_and_erase(data, lines):
    assert texts(fed(data)) == lines
    assert texts(fed(data, 1)) == lines


def test_colours():
    s = fed(b"\x1b[1;31mERR\x1b[0m ok \x1b[38;5;196mx\x1b[38;2;1;2;3my")
    assert s.lines[0].runs() == [("ERR", Style(fg=1, bold=True)), (" ok ", Style()),
                                 ("x", Style(fg="#ff0000")), ("y", Style(fg="#010203"))]


def test_more_colours():
    s = fed(b"\x1b[92;44ma\x1b[39;49;7mb\x1b[27;103;1mc\x1b[22;48;5;9md\x1b[me\x1b[38;5;244mf")
    assert s.lines[0].runs() == [("a", Style(fg=10, bg=4)), ("b", Style(inverse=True)),
                                 ("c", Style(bg=11, bold=True)), ("d", Style(bg=9)), ("e", Style()),
                                 ("f", Style(fg="#808080"))]


def test_colours_follow_the_characters_when_the_line_is_edited():
    s = fed(b"ab\x1b[31mcd\x1b[0mef\r\x1b[P\x1b[C\x1b[@")
    assert s.lines[0].runs() == [("b ", Style()), ("cd", Style(fg=1)), ("ef", Style())]
    assert fed(b"").lines[0].runs() == []


@pytest.mark.parametrize("seq", [b"\x1b[H\x1b[J", b"\x1b[H\x1b[2J", b"\x1b[2J\x1b[H"])
@pytest.mark.parametrize("size", [1000, 1])
def test_clear_starts_an_empty_page_and_keeps_the_old_text(seq, size):
    s = fed(b"old\r\n" + seq + b"new", size)
    assert s.lines[0].text == "old" and s.lines[s.page_top].text == "new" and s.page_top > 0
    s = fed(b"old" + seq + b"new", size)                     # also when the cursor was mid-line
    assert texts(s) == ["old", "new"] and s.page_top == 1


def test_home_and_cursor_up_stay_on_the_page():
    s = fed(b"old\r\n\x1b[2Jone\r\ntwo\x1b[HX")
    assert texts(s) == ["old", "Xne", "two"]
    s.feed(b"\x1b[99AY", 0)
    assert texts(s) == ["old", "XYe", "two"]


def test_erase_below_after_home_and_text_is_no_new_page():
    s = fed(b"one\r\ntwo\x1b[HX\x1b[J")
    assert texts(s) == ["X"] and s.page_top == 0


def test_limits():
    s = fed(b"x" * 2500)
    assert [len(line.text) for line in s.lines] == [1000, 1000, 500]
    s = fed(b"l\n" * 60_000)
    assert len(s.lines) == 50_000 and s.dropped == 10_001


def test_indexes_after_lines_are_dropped():
    s = fed(b"l\n" * 49_998 + b"\x1b[2Jpage")
    assert (s.dropped, s.page_top, s.row) == (0, 49_998, 49_998)
    changed = s.feed(b"\r\na\r\nb\r\nc", 0)
    assert s.dropped == 2 and len(s.lines) == 50_000
    assert (s.page_top, s.row, changed) == (49_996, 49_999, 49_997)
    assert s.lines[s.page_top].text == "page" and s.lines[changed].text == "a"
    s.feed(b"d", 0)
    assert s.dropped == 0


def test_changed_from_and_times():
    s = Screen()
    assert s.feed(b"one\r\ntw", 10.0) == 0
    assert s.feed(b"o\r\nthree", 11.0) == 1
    assert [line.time for line in s.lines] == [10.0, 10.0, 11.0]


def test_time_is_when_the_first_character_arrived():
    s = Screen()
    s.feed(b"\r\none\r\n", 10.0)
    assert [line.time for line in s.lines] == [10.0, 10.0, 10.0]     # empty: when it was made
    s.feed(b"two", 11.0)
    s.feed(b"!", 12.0)
    assert [line.time for line in s.lines] == [10.0, 10.0, 11.0]


def test_hex_and_note():
    s = Screen()
    assert s.feed_hex(b"A\n", 1.0) == 0
    assert texts(s) == ["41 0a", ""]
    s.feed_hex(b"BC", 2.0)
    s.feed_hex(b"D", 3.0)
    assert texts(s) == ["41 0a", "42 43 44"]

    s = Screen()
    s.feed(b"abc", 1.0)
    assert s.note("x", 2.0) == 1
    assert texts(s) == ["abc", "[uart kit] x", ""]
    assert s.lines[1].time == 2.0
    s.note("y", 3.0)                                       # no empty line between notes
    assert texts(s) == ["abc", "[uart kit] x", "[uart kit] y", ""]


def test_long_hex_is_broken_between_bytes():
    s = Screen()
    s.feed_hex(b"U" * 700, 0)
    assert [line.text for line in s.lines] == [" ".join(["55"] * 333)] * 2 + [" ".join(["55"] * 34)]


def test_note_is_plain_and_does_not_disturb_the_device_stream():
    s = fed(b"\x1b[31mred\x1b[")
    s.note("x", 0)
    s.feed(b"32mgreen", 0)
    assert s.lines[1].runs() == [("[uart kit] x", Style())]
    assert s.lines[2].runs() == [("green", Style(fg=2))]


def test_clear_empties_the_screen():
    s = fed(b"l\n" * 60_000)
    s.clear()
    assert texts(s) == [""] and (s.row, s.col, s.page_top, s.dropped) == (0, 0, 0, 0)
    s.feed(b"\r\n", 5.0)
    assert [line.time for line in s.lines] == [5.0, 5.0]


def test_saved_text_with_and_without_times():
    t = time.mktime((2026, 12, 26, 10, 52, 21, 0, 0, -1)) + 0.34
    s = Screen()
    s.feed(b"one\r\ntwo", t)
    assert s.text() == "one\ntwo"
    assert s.text(times=True) == "10:52:21.340  one\n10:52:21.340  two"


def test_a_line_that_nothing_arrived_in_has_no_time():
    t = time.mktime((2026, 12, 26, 10, 52, 21, 0, 0, -1)) + 0.34
    s = Screen()
    assert s.text(times=True) == " " * 14       # as wide as a time and the space after it
    s.feed(b"one\r\n\r\ntwo\r\n", t)
    assert s.text(times=True) == "10:52:21.340  one\n" + " " * 14 + "\n10:52:21.340  two\n" + " " * 14
    s.clear()
    assert s.text(times=True) == " " * 14 and s.text() == ""
    s.feed(b"new", t + 1)
    assert s.text(times=True) == "10:52:22.340  new"


def test_broken_escape_sequences_do_not_eat_the_text():
    assert texts(fed(b"a\x1b\r\nb")) == ["a", "b"]
    assert texts(fed(b"a\x1b]0;no end\r\nb")) == ["a]0;no end", "b"]
    s = fed(b"\x1b[" + b"1" * 10_000 + b"\r\nok", 100)     # never finished: given up, not kept for ever
    assert s.lines[-1].text == "ok" and len(s.lines) > 2


@pytest.mark.parametrize("data", [b"\n\x1b[B", b"\n"])
def test_the_first_time_stamp_is_reported_as_a_change(data):
    s = Screen()
    assert s.feed(data, 1.0) == 0 and s.lines[0].time == 1.0
    s.clear()
    assert s.feed(data, 2.0) == 0 and s.lines[0].time == 2.0


def history():
    """A screen with 3,000 lines of text and the cursor after a prompt."""
    s = Screen()
    s.feed(b"".join(b"line %d\r\n" % i for i in range(3000)) + b"# ", 0)
    return s


OLD = [f"line {i}" for i in range(2900)]
PROBE = b"\x1b7\x1b[r\x1b[999;999H\x1b[6n\x1b8"       # how a device asks for the terminal's size


@pytest.mark.parametrize("data", [
    b"\x1b[Hstatus",
    b"\x1b[H\x1b[m\x1b[J",
    b"\x1b[5;1H\x1b[J",
    b"\x1b[999A\x1b[J",
    b"\x1b[999A\x1b[J" * 500,                              # erasing must not bring older lines into reach
    b"\x1b[H\x1b[5;1H\x1b[J\x1b[HX\x1b[K" * 500,
    PROBE + b"# ",
], ids=["home", "home colour erase", "row 5 erase", "up erase", "up erase again and again",
        "home erase again and again", "size probe"])
@pytest.mark.parametrize("size", [100_000, 1])
def test_cursor_sequences_leave_the_history_alone(data, size):
    s = history()
    for i in range(0, len(data), size):
        s.feed(data[i:i + size], 0)
    assert texts(s)[:2900] == OLD


def test_the_screen_is_the_last_24_lines():
    s = history()
    s.feed(b"\x1b[Hstatus", 0)
    assert s.row == len(s.lines) - 24 and s.lines[s.row].text == "status977"
    s = history()
    s.feed(b"\x1b[999AX", 0)
    assert s.row == len(s.lines) - 24


def test_a_colour_between_home_and_erase_is_still_a_clear():
    s = history()
    s.feed(b"\x1b[H\x1b[m\x1b[", 0)
    s.feed(b"1;32m\x1b[Jnew", 0)
    assert texts(s)[-2:] == ["# ", "new"] and len(s.lines) == 3002 and s.page_top == 3001


def test_the_size_probe_leaves_the_cursor_at_the_prompt():
    s = history()
    s.feed(PROBE + b"# ", 0)
    assert texts(s)[-1] == "# # " and (s.row, s.col) == (3000, 4) and len(s.lines) == 3001


@pytest.mark.parametrize("save,restore", [(b"\x1b7", b"\x1b8"), (b"\x1b[s", b"\x1b[u")])
def test_save_and_restore_the_cursor(save, restore):
    s = fed(b"one\r\ntwo\r\nsix\x1b[A\r" + save + b"\r\n\r\nend" + restore + b"X")
    assert texts(s) == ["one", "Xwo", "six", "end"]
    assert texts(fed(b"ab" + restore + b"c")) == ["abc"]        # nothing saved: stay


def test_the_saved_row_follows_dropped_lines_and_new_pages():
    s = fed(b"l\n" * 49_998 + b"here\x1b7\r\n\r\n\r\n")
    assert s.dropped == 2
    s.feed(b"\x1b8!", 0)
    assert s.lines[s.row].text == "here!" and s.row == 49_996
    s.feed(b"\x1b[2Jnew\x1b8?", 0)                           # saved on the old page: stays on the new one
    assert s.row == s.page_top and s.lines[s.row].text == "new ?"


def snapshot(lines):
    return [(line.text, line.runs(), line.time) for line in lines]


def test_a_view_that_follows_the_returned_index_stays_the_same():
    rnd = random.Random(1)
    plain = [b"a", b"hello ", b"x" * 25, b"\r", b"\n", b"\r\n", b"\n" * 30,
             b"\b", b"\t", b"\xc3\xa9", b"\x1b7", b"\x1b8"]

    def token():
        if rnd.random() < 0.6:
            return rnd.choice(plain)
        params = ";".join(str(rnd.choice([0, 1, 2, 5, 31, 99])) for _ in range(rnd.choice([0, 0, 1, 2])))
        return f"\x1b[{params}{rnd.choice('ABCDGHJKP@msu')}".encode()

    s = Screen()
    s.MAX_LINES, s.MAX_LINE = 60, 30                        # small, so that dropping and wrapping happen
    view = snapshot(s.lines)
    dropped = 0
    for now in range(1, 4001):
        data = b"".join(token() for _ in range(rnd.randrange(6)))
        data = data[rnd.randrange(3):]                      # pieces that start and end inside a sequence
        call = rnd.random()
        if call < 0.002:
            s.clear()
            view = snapshot(s.lines)
            continue
        if call < 0.03:
            index = s.feed_hex(data[:20], now)
        elif call < 0.06:
            index = s.note("note", now)
        else:
            index = s.feed(data, now)
        del view[:s.dropped]
        view[index:] = snapshot(s.lines[index:])
        dropped += s.dropped
        assert view == snapshot(s.lines), (now, data)
        assert 0 <= s.row < len(s.lines) and 0 <= s.page_top < len(s.lines)
        assert all("".join(text for text, _ in runs) == line for line, runs, _ in view)
    assert dropped > 1000


@pytest.mark.parametrize("text,bad", [
    ("mount: mounting none on /proc/bus/usb failed: No such file or directory", True),
    ("chpasswd: warning: cannot lock '/etc/passwd': Permission denied", True),
    ("insmod: can't read '-q': No such file or directory", True),
    ("sh: wscd: not found", True), ("*** Warning - bad CRC, using default environment", True),
    ("NET: Registered protocol family 1", False), ("0 errors", False), ("no error", False),
    ("errno.h", False), ("console [ttyS1] enabled", False),
    ("10 errors", True), ("0 errors, 2 tests FAILED", True),
])
def test_error_words(text, bad):
    assert is_error(text) is bad
