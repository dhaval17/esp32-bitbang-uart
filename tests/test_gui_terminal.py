"""The terminal view: keys to bytes, the device's text on the screen, scrolling. Offscreen."""
import random
import time
from dataclasses import replace

import pytest

pytest.importorskip("pyqtgraph")

from pyqtgraph.Qt import QtCore, QtGui, QtTest, QtWidgets  # noqa: E402

from terminal_window import CTRL, NO_MOD, SHIFT, find, key, lines, menu, press, shown, terminal, top  # noqa: E402
from terminal_window import view  # noqa: E402, F401
from uartkit import gui_terminal  # noqa: E402
from uartkit.term import Screen, Style, is_error  # noqa: E402

Qt, QTest, QEvent = QtCore.Qt, QtTest.QTest, QtCore.QEvent
ALT, META = Qt.KeyboardModifier.AltModifier, Qt.KeyboardModifier.MetaModifier
MODS = {None: NO_MOD, "ctrl": CTRL, "shift": SHIFT}


def key_event(v, name, mod, text):
    """A key press exactly as a system reports it. True: the view took it."""
    event = QtGui.QKeyEvent(QEvent.Type.KeyPress, int(key(name)), mod, text)
    QtWidgets.QApplication.sendEvent(v.text, event)
    return event.isAccepted()


def colours(v, row):
    """The line in pieces: (text, text colour or None, background or None)."""
    block, pieces = v.text.document().findBlockByNumber(row), []
    text = block.text().encode("utf-16-le")
    for r in block.layout().formats():
        fg, bg = r.format.foreground(), r.format.background()
        plain = Qt.BrushStyle.NoBrush
        pieces.append((text[2 * r.start:2 * (r.start + r.length)].decode("utf-16-le"),
                       None if fg.style() == plain else fg.color().name(),
                       None if bg.style() == plain else bg.color().name()))
    return pieces


def pixel(v, x, y):
    return v.text.viewport().grab().toImage().pixelColor(int(x), int(y)).name()


def cursor_rect(v):
    return v.text.cursor_place()[0]


def clipboard():
    return QtWidgets.QApplication.clipboard()


# ---- keys ----

@pytest.mark.parametrize("name,mod,sent", [
    ("a", None, b"a"), ("Return", None, b"\n"), ("Backspace", None, b"\x7f"), ("Tab", None, b"\t"),
    ("Backtab", None, b"\x1b[Z"), ("Escape", None, b"\x1b"), ("Up", None, b"\x1b[A"), ("Down", None, b"\x1b[B"),
    ("Right", None, b"\x1b[C"), ("Left", None, b"\x1b[D"), ("Home", None, b"\x1b[H"), ("End", None, b"\x1b[F"),
    ("Delete", None, b"\x1b[3~"), ("D", "ctrl", b"\x04"), ("BracketRight", "ctrl", b"\x1d"),
    ("Enter", None, b"\n"), ("Tab", "shift", b"\x1b[Z"), ("Backspace", "shift", b"\x7f"), ("Return", "shift", b"\n"),
    ("Space", None, b" "), ("Space", "ctrl", b"\x00"), ("A", "ctrl", b"\x01"), ("Z", "ctrl", b"\x1a"),
    ("BracketLeft", "ctrl", b"\x1b"), ("Backslash", "ctrl", b"\x1c"), ("AsciiCircum", "ctrl", b"\x1e"),
    ("Underscore", "ctrl", b"\x1f"),
])
def test_keys(view, name, mod, sent):
    press(view, name, MODS[mod])
    assert bytes(view.sent) == sent and view.interrupts == 0
    assert view.text.hasFocus() and shown(view) == ""       # the device does the echo


def test_ctrl_c_interrupts(view):
    view.append(b"some text")
    press(view, "C", CTRL)
    view.text.selectAll()
    clipboard().setText("before")
    press(view, "C", CTRL)                      # also when text is selected
    assert view.interrupts == 2 and view.sent == b"" and clipboard().text() == "before"


@pytest.mark.parametrize("name,mod,text,sent", [
    ("Q", CTRL | ALT, "@", b"@"),               # AltGr on Windows
    ("At", NO_MOD, "@", b"@"),                  # AltGr on Linux
    ("Q", CTRL | ALT, "\x11", b""),             # a real Ctrl+Alt+Q on Linux
    ("Q", ALT, "q", b""),                       # Alt+letter is for the window
    ("Q", META, "q", b""),                      # so is the Windows key
    ("1", CTRL, "1", b""),
    ("Return", CTRL, "\r", b""),
    ("5", Qt.KeyboardModifier.KeypadModifier, "5", b"5"),
    ("Enter", Qt.KeyboardModifier.KeypadModifier, "\r", b"\n"),
    ("Ntilde", NO_MOD, "\u00f1", "\u00f1".encode()),
    ("Dead_Acute", NO_MOD, "", b""),
    ("F1", NO_MOD, "", b""),
    ("unknown", CTRL, "\x03", None),            # Ctrl and the C key of a Greek keyboard, where Qt gives no Latin key
])
def test_altgr_and_other_layouts(view, name, mod, text, sent):
    taken = key_event(view, name, mod, text)
    if sent is None:
        assert view.interrupts == 1
        sent = b""
    else:
        assert view.interrupts == 0 and taken == bool(sent)
    assert bytes(view.sent) == sent


@pytest.mark.parametrize("name,mod,text,sent", [
    ("D", META, "\x04", b"\x04"),               # the Ctrl key
    ("L", ALT, "@", b"@"),                      # Option+L on a German keyboard
    ("D", CTRL, "d", b""),                      # Cmd+D is for the window
    ("Up", NO_MOD, "", b"\x1b[A"),
])
def test_mac_keys(view, monkeypatch, name, mod, text, sent):
    monkeypatch.setattr(gui_terminal, "MAC", True)
    assert key_event(view, name, mod, text) == bool(sent) and bytes(view.sent) == sent


def test_mac_ctrl_c_interrupts(view, monkeypatch):
    monkeypatch.setattr(gui_terminal, "MAC", True)
    key_event(view, "C", META, "\x03")
    assert view.interrupts == 1 and view.sent == b""


def test_input_methods(view):
    assert view.text.testAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled)
    composing = QtGui.QInputMethodEvent("\u00b4", [])
    QtWidgets.QApplication.sendEvent(view.text, composing)
    assert view.sent == b""                     # only composed text is sent
    done = QtGui.QInputMethodEvent("", [])
    done.setCommitString("\u00f1")
    QtWidgets.QApplication.sendEvent(view.text, done)
    assert bytes(view.sent) == "\u00f1".encode()


def test_input_methods_are_told_where_the_cursor_is(view):
    query = view.text.inputMethodQuery
    assert query(Qt.InputMethodQuery.ImEnabled) is True
    assert not query(getattr(Qt.InputMethodQuery, "ImReadOnly", Qt.InputMethodQuery.ImSurroundingText))
    view.append(b"one\r\ntwo")
    before = query(Qt.InputMethodQuery.ImCursorRectangle)
    view.append(b"\r\nthree and more")
    after = query(Qt.InputMethodQuery.ImCursorRectangle)
    assert after.x() > before.x() and after.y() > before.y() and after.height() > 5
    assert view.text.rect().contains(after)
    method, told = QtGui.QGuiApplication.inputMethod(), []

    def tell():
        told.append(query(Qt.InputMethodQuery.ImCursorRectangle))
    method.cursorRectangleChanged.connect(tell)
    view.append(b"\b")
    method.cursorRectangleChanged.disconnect(tell)
    assert told[-1].x() < after.x()


def test_page_keys_scroll_and_send_nothing(view):
    view.append(b"\r\n".join(b"line %d" % i for i in range(500)))
    bar = view.text.verticalScrollBar()
    end = bar.value()
    press(view, "PageUp")
    up = bar.value()
    press(view, "PageUp")
    assert bar.value() < up < end - 10
    press(view, "PageDown")
    assert bar.value() == up
    press(view, "PageDown")
    assert bar.value() == end and view.sent == b""


def test_window_shortcuts_dont_swallow_the_devices_keys(app):
    window, view = QtWidgets.QMainWindow(), terminal()
    window.setCentralWidget(view)
    used = []
    for keys in ("Ctrl+D", "Ctrl+C", "Ctrl+Shift+F", "Esc", "Tab", "F6", "Alt+X"):
        shortcut = QtGui.QShortcut(QtGui.QKeySequence(keys), window)
        shortcut.activated.connect(lambda keys=keys: used.append(keys))
    window.show()
    window.activateWindow()
    app.processEvents()
    view.text.setFocus()
    for name, mod in (("D", CTRL), ("C", CTRL), ("Escape", NO_MOD), ("Tab", NO_MOD), ("F6", NO_MOD), ("X", ALT)):
        press(view, name, mod)
    assert used == ["F6", "Alt+X"] and bytes(view.sent) == b"\x04\x1b\t" and view.interrupts == 1
    press(view, "F", CTRL | SHIFT)
    assert used == ["F6", "Alt+X"] and view.find_box.isVisible()
    window.close()


# ---- what Enter sends, copy and paste ----

@pytest.mark.parametrize("enter,sent", [("LF", b"\n"), ("CR", b"\r"), ("CRLF", b"\r\n"), ("none", b"")])
def test_enter_choices(view, enter, sent):
    view.set_options(enter=enter)
    press(view, "Return")
    clipboard().setText("a\nb")
    press(view, "V", CTRL | SHIFT)
    assert bytes(view.sent) == sent + b"a" + sent + b"b" and view.options()["enter"] == enter


def test_paste(view):
    view.set_options(enter="CR")
    clipboard().setText("a\r\nb\n")
    press(view, "V", CTRL | SHIFT)
    assert bytes(view.sent) == b"a\rb\r"


def test_paste_sends_no_control_characters(view):
    clipboard().setText("a\x1b[31mb\tc\x00\x03\x07\x7f\u00f1\rd\n\ne")
    press(view, "V", CTRL | SHIFT)
    assert bytes(view.sent) == "a[31mb\tc\u00f1\nd\n\ne".encode() and view.interrupts == 0
    view.sent.clear()
    clipboard().setText("".join(map(chr, range(0x7f, 0xa1))) + "\x9b31m\x85!")       # U+009B is ESC[ in one character
    press(view, "V", CTRL | SHIFT)
    assert bytes(view.sent) == "\xa031m!".encode()


def test_pasting_nothing_sends_nothing(view):
    calls = []
    view.typed.connect(calls.append)
    clipboard().setText("\x1b")
    press(view, "V", CTRL | SHIFT)
    assert calls == []


def test_copy_paste_and_find_keys(view):
    view.append(b"some text")
    view.text.selectAll()
    press(view, "C", CTRL | SHIFT)
    assert clipboard().text() == "some text"
    clipboard().setText("ls")
    press(view, "V", CTRL | SHIFT)
    assert bytes(view.sent) == b"ls"
    press(view, "F", CTRL | SHIFT)
    assert view.find_box.isVisible() and view.find_box.hasFocus()
    assert bytes(view.sent) == b"ls" and view.interrupts == 0


def test_mac_copy_paste_and_find_keys(view, monkeypatch):
    monkeypatch.setattr(gui_terminal, "MAC", True)
    view.append(b"some text")
    view.text.selectAll()
    key_event(view, "C", CTRL, "c")             # Qt says Ctrl for Cmd
    assert clipboard().text() == "some text"
    clipboard().setText("ls")
    key_event(view, "V", CTRL, "v")
    key_event(view, "F", CTRL, "f")
    assert view.find_box.isVisible() and bytes(view.sent) == b"ls" and view.interrupts == 0


def test_the_menu_of_the_right_mouse_button(view):
    view.append(b"some text")
    actions = {a.text().split("\t")[0]: a for a in view.text.context_menu().actions()}
    assert list(actions) == ["Copy", "Paste", "Select all"] and not actions["Copy"].isEnabled()
    assert "Shift" in actions["Copy"].text()    # Ctrl+C would interrupt the device
    actions["Select all"].trigger()
    view.text.context_menu().actions()[0].trigger()
    assert clipboard().text() == "some text"
    clipboard().setText("ls")
    actions["Paste"].trigger()
    assert bytes(view.sent) == b"ls"


# ---- options ----

def test_echo(view):
    view.append(b"> ")
    for name in ("l", "s", "Return"):
        press(view, name)
    assert shown(view) == "> "
    view.set_options(echo=True, enter="CR")     # a bare CR would make the next line overwrite this one
    for name in ("l", "x", "Backspace", "s", "Up", "Return", "p"):
        press(view, name)
    assert shown(view) == "> ls\np"
    clipboard().setText("wd\nid")
    press(view, "V", CTRL | SHIFT)
    assert shown(view) == "> ls\npwd\nid"
    assert bytes(view.sent) == b"ls\nlx\x7fs\x1b[A\rpwd\rid"


def test_echo_in_the_hex_view(view):
    view.set_options(echo=True, hex=True, enter="CR")
    for name in ("l", "s", "Return", "a"):
        press(view, name)
    assert shown(view) == "6c 73 0d\n61"


def test_options(view):
    assert view.options() == {"times": True, "errors": True, "hex": False, "echo": False, "enter": "LF"}
    changed = {"times": False, "errors": False, "hex": True, "echo": True, "enter": "none"}
    view.set_options(**changed)
    assert view.options() == changed
    view.set_options(enter="CRLF")
    assert view.options() == {**changed, "enter": "CRLF"}


# ---- the text ----

PIECES = [b"some text", b"\r\n", b"a\r\nb\r\nc\r\n", b"\r", b"\b\b", b"\x1b[J", b"\x1b[3A", b"\x1b[2B",
          b"\x1b[H", b"\x1b[H\x1b[J", b"\x1b[31mred", b"\x1b[0m", b"\x1b[1mbold failed\x1b[0m", b"\x1b[2P",
          b"\x1b[4@", b"\x1b[K", b"error: no\r\n", b"x" * 1500, "\u00f1\U0001f600\u4e2d\ufdd0\ufdd1".encode(),
          b"\xff\xc3", b"\xc2\xa0", "\U0001f600 failed \U0001f600\r\n".encode(), b"line\r\n" * 40, b"line\r\n" * 150,
          b"error\r\n\x1b[32mgreen\x1b[0m\r\n" * 20, b"\x1b[H" + b"wide " * 400]


def something_happens(v, r):
    """The device sends something, or the user does something."""
    what, bar, rows = r.random(), v.text.verticalScrollBar(), len(v.screen.lines)
    if what < 0.68:
        v.append(r.choice(PIECES) if r.random() < 0.93 else r.randbytes(200))
    elif what < 0.70:
        v.note("something failed")
    elif what < 0.705:
        menu(v, "Clear")
    elif what < 0.80:
        name = r.choice(["times", "errors", "hex"])
        v.set_options(**{name: not v.options()[name]})
    elif what < 0.85:
        v.resize(r.randrange(400, 1300), r.randrange(200, 1000))
    elif what < 0.90:
        bar.setValue(r.randrange(bar.maximum() + 1))
    elif what < 0.92:
        press(v, r.choice(["PageUp", "PageDown"]))
    elif what < 0.97:
        select(v, (r.randrange(rows), 0), (r.randrange(rows), 0))
    else:
        press(v, "a")                           # goes to the end


def test_the_text_and_its_colours_are_always_the_screens(app, view, monkeypatch):
    monkeypatch.setattr(Screen, "MAX_LINES", 60)
    r = random.Random(6)
    for i in range(1000):
        something_happens(view, r)
        if r.random() < 0.3:
            app.processEvents()
        block, errors = view.text.document().firstBlock(), view.options()["errors"]
        for line in view.screen.lines:
            text, start, pieces, runs = "", 0, [], line.runs()
            coloured = any(style.fg is not None or style.bg is not None for _, style in runs)
            for part, style in runs:
                if errors and not coloured and is_error(line.text):
                    style = replace(style, fg=gui_terminal.ERROR)
                length = len(part.encode("utf-16-le")) // 2
                if style != Style():
                    pieces.append((start, length, gui_terminal.text_format(style)))
                text, start = text + part, start + length
            for odd in "\ufdd0\ufdd1":          # Qt would start a new line there
                text = text.replace(odd, "\ufffd")
            assert block.text() == text, i
            assert [(f.start, f.length, f.format) for f in block.layout().formats()] == pieces, (i, text)
            block = block.next()
        assert not block.isValid(), i


def test_the_devices_colours(view):
    view.set_options(errors=False)
    view.append(b"plain \x1b[32mgreen\x1b[44m on blue\x1b[0m \x1b[38;2;1;2;3mown\x1b[0m\r\n"
                b"\x1b[7minverse\x1b[0m\r\n\x1b[1mbold\x1b[0m\r\n"
                + "\U0001f600\x1b[31mred\x1b[0m\r\nplain".encode())
    green, blue, red = (gui_terminal.COLOURS[i] for i in (2, 4, 1))
    blue = QtGui.QColor(blue).darker(200).name()        # behind text, so that light text can be read on it
    assert colours(view, 0) == [("green", green, None), (" on blue", green, blue), ("own", "#010203", None)]
    assert colours(view, 1) == [("inverse", gui_terminal.BACKGROUND, gui_terminal.TEXT)]
    assert colours(view, 2) == [("bold", None, None)]
    bold = view.text.document().findBlockByNumber(2).layout().formats()[0].format
    assert bold.fontWeight() == int(QtGui.QFont.Weight.Bold)
    assert colours(view, 3) == [("red", red, None)] and colours(view, 4) == []


def test_errors_are_red_unless_the_device_coloured_them(view):
    red = "#f09595"
    view.append(b"mount: failed\r\nall is well\r\n\x1b[33mwarn\x1b[0m: failed\r\n"
                b"\x1b[1mfatal\x1b[0m: x\r\n0 errors\r\nfail")
    assert colours(view, 0) == [("mount: failed", red, None)] and colours(view, 5) == [("fail", red, None)]
    assert colours(view, 1) == [] and colours(view, 4) == []
    assert colours(view, 2) == [("warn", gui_terminal.COLOURS[3], None)]
    assert colours(view, 3) == [("fatal", red, None), (": x", red, None)]
    view.append(b"safe")                        # now it's another word
    assert colours(view, 5) == []
    view.set_options(errors=False)
    assert colours(view, 0) == [] and colours(view, 3) == [("fatal", None, None)]
    view.append(b"\r\nfailed")
    assert colours(view, 6) == []
    view.set_options(errors=True)               # also for the lines that are there
    assert colours(view, 0) == [("mount: failed", red, None)] and colours(view, 6) == [("failed", red, None)]


def test_the_readable_colours_are_readable():
    def light(colour):
        parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    def contrast(a, b):
        return (max(light(a), light(b)) + 0.05) / (min(light(a), light(b)) + 0.05)
    for colour in (*gui_terminal.COLOURS[1:], gui_terminal.TEXT, gui_terminal.ERROR, gui_terminal.TIME):
        assert contrast(colour, gui_terminal.BACKGROUND) >= 4.5, colour
    for i in range(7):                          # the device's backgrounds under plain text
        ground = gui_terminal.text_format(Style(bg=i)).background().color().name()
        assert contrast(gui_terminal.TEXT, ground) >= 4.5, ground
    for i in range(1, 8):                       # and under black text
        black = gui_terminal.text_format(Style(fg=0, bg=i))
        assert contrast(black.foreground().color().name(), black.background().color().name()) >= 4.5, i


def test_the_cursor(app, view):
    view.append("ab\u00f1\U0001f600c".encode())
    app.processEvents()
    after = cursor_rect(view)
    assert pixel(view, after.center().x(), after.center().y()) == gui_terminal.TEXT
    view.append(b"\r")
    first = cursor_rect(view)
    corner = first.topLeft() + QtCore.QPointF(1, 1)
    assert first.y() == after.y() and pixel(view, after.center().x(), after.center().y()) == gui_terminal.BACKGROUND
    assert pixel(view, corner.x(), corner.y()) == gui_terminal.TEXT
    view.append(b"\x1b[4C")                     # onto the c: the wide character before it counts once
    assert cursor_rect(view).right() == pytest.approx(after.left(), abs=1)
    view.append(b"\x1b[20C")                    # past the end of the line
    assert cursor_rect(view).left() > after.right() + 50
    press(view, "F", CTRL | SHIFT)              # an outline, when keys don't go to the device
    away = cursor_rect(view)
    assert pixel(view, away.center().x(), away.center().y()) == gui_terminal.BACKGROUND
    assert pixel(view, away.left(), away.center().y()) == gui_terminal.TEXT
    view.append("\r\n\u05d0\u05d1\u05d2\r".encode())      # written from right to left
    assert 0 < cursor_rect(view).width() < 20


class Paints(QtCore.QObject):
    """Notes which part of a widget is drawn."""
    def __init__(self, widget):
        super().__init__()
        self.region = QtGui.QRegion()
        widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Paint:
            self.region = self.region.united(event.region())
        return False


def test_the_cursor_is_drawn_again_when_only_that_changed(app, view):
    view.append(b"some text")
    app.processEvents()
    paints = Paints(view.text.viewport())
    for change in (lambda: view.append(b"\r"), lambda: view.find_box.setFocus(), lambda: view.text.setFocus()):
        view._find.show()                       # so that its box can have the focus
        app.processEvents()
        places, paints.region = [cursor_rect(view).toRect()], QtGui.QRegion()
        change()
        app.processEvents()
        places.append(cursor_rect(view).toRect())
        assert all(paints.region.contains(place.center()) for place in places)


def test_times(app, view, tmp_path):
    view.set_options(times=False)
    view.append(b"first\r\n")
    view.now += 1.5
    view.append(b"second\r\n\r\n")
    app.processEvents()
    assert view.text.visible_times() == [] and view.text.toPlainText() == "first\nsecond\n\n"
    left = view.text.viewport().x()
    view.set_options(times=True)                # also for the lines that are there
    assert [time for y, time in view.text.visible_times()] == ["10:52:21.123", "10:52:22.623"]
    assert view.text.viewport().x() > left + 60
    ys = [y for y, time in view.text.visible_times()]
    assert ys[1] - ys[0] == pytest.approx(cursor_rect(view).height(), abs=1)
    view.text.selectAll()
    press(view, "C", CTRL | SHIFT)
    assert clipboard().text() == "first\nsecond\n\n"
    view.save(str(tmp_path / "with.log"))
    view.set_options(times=False)
    view.save(str(tmp_path / "without.log"))
    assert (tmp_path / "with.log").read_text("utf-8").split("\n")[:2] == ["10:52:21.123  first", "10:52:22.623  second"]
    assert (tmp_path / "without.log").read_text("utf-8") == "first\nsecond\n\n"


def test_a_wrapped_line_has_one_time_and_is_copied_whole(app, view):
    text = "x" * 400
    view.append(text.encode() + b"\r\nnext")
    app.processEvents()
    assert view.text.document().firstBlock().lineCount() > 2
    ys = [y for y, time in view.text.visible_times()]
    assert len(ys) == 2 and ys[1] - ys[0] > 2 * cursor_rect(view).height()
    view.text.selectAll()
    press(view, "C", CTRL | SHIFT)
    assert clipboard().text() == text + "\nnext"


def test_log_with_unreadable_bytes_is_saved_whatever_the_system_encoding(view, tmp_path, monkeypatch):
    def windows_open(path, mode="r", encoding="cp1252", **kw):
        return open(path, mode, encoding=encoding, **kw)
    monkeypatch.setattr(gui_terminal, "open", windows_open, raising=False)
    view.set_options(times=False)
    view.append(b"boot \xff ok")
    view.save(str(tmp_path / "t.log"))
    assert (tmp_path / "t.log").read_text("utf-8") == "boot \ufffd ok"


def test_a_log_that_cant_be_built_leaves_the_file_as_it_was(view, tmp_path, monkeypatch):
    def fail(times):
        raise MemoryError
    (tmp_path / "t.log").write_text("the last log")
    monkeypatch.setattr(view.screen, "text", fail)
    with pytest.raises(MemoryError):
        view.save(str(tmp_path / "t.log"))
    assert (tmp_path / "t.log").read_text() == "the last log"


def test_saved_times_are_those_beside_the_text(app, view, tmp_path):
    def saved():
        view.save(str(tmp_path / "t.log"))
        return (tmp_path / "t.log").read_text("utf-8").split("\n")
    view.append(b"before")
    menu(view, "Clear")
    app.processEvents()
    assert saved() == [" " * 14] and view.text.visible_times() == []
    view.append(b"one\r\n\r\ntwo")
    view.now += 1
    view.append(b"\x1b[2A\r\x1b[K")              # the first line is empty again
    app.processEvents()
    assert saved() == [" " * 14, " " * 14, "10:52:21.123  two"]
    assert [time for y, time in view.text.visible_times()] == ["10:52:21.123"]


def test_a_log_that_cant_be_saved_is_the_windows_business(view, tmp_path):
    with pytest.raises(OSError):
        view.save(str(tmp_path / "missing" / "t.log"))


def test_notes(view):
    view.append(b"# ")
    view.note("device UART set to\n57600 8N1")
    view.append(b"ok")
    assert shown(view) == "# \n[uart kit] device UART set to 57600 8N1\nok"


# ---- toolbar and menu ----

def test_menu_clear_and_hex(view):
    view.append(b"some text\r\n" * 100 + b"# ")
    menu(view, "Hex view")
    view.append(b"A")
    view.append(b"BC\nD")
    assert shown(view).split("\n")[-3:] == ["# ", "41 42 43 0a", "44"]
    menu(view, "Hex view")
    view.append(b"A")
    assert shown(view).split("\n")[-2:] == ["44", "A"]
    menu(view, "Clear")
    assert shown(view) == "" and view.sent == b"" and view.text.verticalScrollBar().maximum() == 0
    view.append(b"new")
    assert shown(view) == "new"


def test_hex_view_turned_on_and_off_again_changes_nothing(view):
    view.append(b"# l")
    menu(view, "Hex view")
    menu(view, "Hex view")
    view.append(b"s")
    assert shown(view) == "# ls"


def test_menu_switches(view):
    menu(view, "Enter sends", "Nothing")
    menu(view, "Show what I type")
    menu(view, "Highlight errors")
    assert view.options() == {"times": True, "errors": False, "hex": False, "echo": True, "enter": "none"}


def test_the_toolbar_works_with_the_keyboard_and_has_names(view):
    buttons = [b for b in view.findChildren(QtWidgets.QAbstractButton) if b.isVisible()]
    assert [b.text() for b in buttons] == ["Find", "Times on", "Save log", "\u22ef"]
    assert [b.accessibleName() or b.text() for b in buttons] == ["Find", "Times on", "Save log", "More"]
    assert all(b.focusPolicy() == Qt.FocusPolicy.TabFocus for b in buttons)
    QTest.keyClick(buttons[1], Qt.Key.Key_Space)
    assert buttons[1].text() == "Times off" and view.options()["times"] is False
    buttons[0].setFocus()                       # Tab goes through them, and then to the terminal
    order = []
    for _ in range(4):
        QTest.keyClick(QtWidgets.QApplication.focusWidget(), Qt.Key.Key_Tab)
        order.append(QtWidgets.QApplication.focusWidget())
    assert order == [*buttons[1:], view.text]
    wanted = []
    view.save_wanted.connect(lambda: wanted.append(True))
    QTest.mouseClick(buttons[2], Qt.MouseButton.LeftButton)
    assert wanted == [True] and view.text.hasFocus()        # keys still go to the device


def test_unsent(view):
    assert not view.sending.isVisible()
    view.set_unsent(1234)
    assert view.sending.isVisible() and view.sending.text() == "Sending, 1,234 characters left"
    view.set_unsent(0)
    assert not view.sending.isVisible()


# ---- scrolling ----

WINDOW_CHANGES = (lambda v: v.resize(760, 520), lambda v: v.set_options(times=False), lambda v: v.resize(1200, 800))


def at_end(v):
    """Can the last line be seen, right at the bottom?"""
    text = v.text
    last = text.blockBoundingGeometry(text.document().lastBlock()).translated(text.contentOffset())
    height = text.viewport().height()
    return height - 2 * cursor_rect(v).height() < last.bottom() <= height


def mouse(v, kind, x, y, buttons):
    where = QtCore.QPointF(x, y)
    button = Qt.MouseButton.LeftButton if kind != QEvent.Type.MouseMove else Qt.MouseButton.NoButton
    place = QtCore.QPointF(v.text.viewport().mapToGlobal(where.toPoint()))
    event = QtGui.QMouseEvent(kind, where, place, button, buttons, NO_MOD)
    QtWidgets.QApplication.sendEvent(v.text.viewport(), event)


def test_new_text_is_followed_at_the_end(app, view):
    rewritten = b"\x1b[4A" + b"".join(b"rewritten %d %s\r\n" % (i, b"-" * 120 * i) for i in range(4))
    for i in range(0, 300, 7):
        for text in (lines(i, i + 7), rewritten):
            view.append(text)
            for _ in range(2):                  # at once, and when Qt has drawn it
                assert not view.latest.isVisible() and (i < 50 or at_end(view)), (i, text)
                app.processEvents()


def test_the_end_is_in_view_or_latest_shows(app, view, monkeypatch):
    monkeypatch.setattr(Screen, "MAX_LINES", 60)
    r = random.Random(8)
    bar, text = view.text.verticalScrollBar(), view.text
    for i in range(1000):
        something_happens(view, r)
        for _ in range(2):                      # at once, and when Qt has drawn it
            last = text.blockBoundingGeometry(text.document().lastBlock()).translated(text.contentOffset())
            end = bar.value() == bar.maximum() and last.bottom() <= text.viewport().height() + 1
            assert view.latest.isVisible() == (not end), i
            assert end or not text._following, i
            if r.random() < 0.5:
                break
            app.processEvents()


REWRITTEN = {                                   # lines above the last one, which don't fit in one row any more
    "a longer line and a new prompt": b"\x1b[1A" + b"#" * 170 + b"\r\n# ",
    "a screen that is a little too wide": b"\x1b[H" + b"\r\n".join(b"row %d " % i + b"." * 90 for i in range(24)),
}


@pytest.fixture(params=REWRITTEN.values(), ids=REWRITTEN.keys())
def rewritten(request, app, view):
    """What the device sends, for a small window that is full of short lines."""
    view.resize(760, 520)
    view.append(b"\r\n".join(b"line %d" % i for i in range(100)) + b"\r\n# ")
    app.processEvents()
    return request.param


def test_the_end_stays_in_view_when_lines_above_it_are_rewritten(app, view, rewritten):
    view.append(rewritten)
    for _ in range(2):                          # at once, and when Qt has drawn it
        assert view.text.viewport().rect().contains(cursor_rect(view).toAlignedRect())
        assert at_end(view) and not view.latest.isVisible()
        app.processEvents()


def test_a_reader_stays_when_lines_below_are_rewritten(app, view, rewritten):
    bar = view.text.verticalScrollBar()
    bar.setValue(bar.maximum() - 30)
    before = top(view)
    view.append(rewritten)
    for _ in range(2):
        assert top(view) == before and view.latest.isVisible()
        app.processEvents()


def test_latest_shows_when_the_end_goes_out_of_view_during_a_selection(app, view, rewritten):
    select(view, (90, 0), (90, 4))
    row = view.text.firstVisibleBlock().blockNumber()       # by number: its text may be rewritten, too
    assert at_end(view) and not view.latest.isVisible()
    view.append(rewritten)
    for _ in range(2):
        assert view.text.firstVisibleBlock().blockNumber() == row and top(view)[1] == 0
        assert not at_end(view) and view.latest.isVisible()
        app.processEvents()


def test_new_text_does_not_move_a_reader(app, view):
    view.append(lines(0, 300))
    press(view, "PageUp")
    app.processEvents()
    before = top(view)
    assert view.latest.isVisible() and not at_end(view)
    for i in range(300, 400):
        view.append(lines(i, i + 1))
        app.processEvents()
        assert top(view) == before
    assert view.latest.isVisible()
    QTest.mouseClick(view.latest, Qt.MouseButton.LeftButton)
    assert at_end(view) and not view.latest.isVisible() and view.text.hasFocus()
    view.append(lines(400, 420))
    assert at_end(view)


def test_a_reader_stays_when_old_lines_are_dropped(app, view, monkeypatch):
    monkeypatch.setattr(Screen, "MAX_LINES", 200)
    view.append(lines(0, 199))
    bar, line = view.text.verticalScrollBar(), view.text.document().findBlockByNumber(150)
    bar.setValue(line.firstLineNumber())
    app.processEvents()                         # Qt counts the rows of a line when it's in view
    bar.setValue(line.firstLineNumber() + 1)
    before = top(view)
    assert before[0].startswith("line 150 -") and before[1] == 1
    for i in range(199, 340):
        view.append(lines(i, i + 1))
        app.processEvents()
        assert top(view) == before, i
    view.append(lines(340, 400))                # now the lines in view are dropped themselves
    assert top(view) == ("line 201 ", 0) and view.latest.isVisible()
    view.append(lines(400, 900))                # all lines at once
    assert top(view) == ("line 701 ", 0) and len(shown(view).split("\n")) == 200


def test_a_reader_whose_lines_are_erased_sees_the_end(app, view):
    view.resize(900, 250)                       # so low that the device can still erase the first line in view
    view.append(b"line\r\n" * 100)
    view.text.verticalScrollBar().setValue(view.text.verticalScrollBar().maximum() - 2)
    app.processEvents()
    view.append(b"\x1b[20A\x1b[J")
    assert at_end(view) and not view.latest.isVisible()


def test_a_reader_stays_when_the_window_changes(app, view):
    view.append(lines(0, 300))
    view.text.verticalScrollBar().setValue(view.text.document().findBlockByNumber(151).firstLineNumber())
    for change in WINDOW_CHANGES:
        change(view)
        app.processEvents()
        assert top(view) == ("line 151 ", 0) and view.latest.isVisible()


def test_the_end_stays_in_view_when_the_window_changes(app, view):
    view.append(lines(0, 300))
    for change in (*WINDOW_CHANGES, lambda v: press(v, "F", CTRL | SHIFT)):
        change(view)
        app.processEvents()
        assert at_end(view) and not view.latest.isVisible()


WIDE = b"\r\n".join(b"row %d " % i + b"." * 90 for i in range(100))      # some windows are too narrow for these


def test_the_end_stays_in_view_when_its_lines_wrap_anew(app, view):
    view.append(WIDE)
    for width in (*range(1200, 400, -50), *range(400, 1200, 50)):
        for change in (lambda: view.resize(width, 570), lambda: view.set_options(times=not view.options()["times"])):
            change()
            assert at_end(view) and not view.latest.isVisible(), width
            app.processEvents()
            assert at_end(view) and not view.latest.isVisible(), width


@pytest.mark.parametrize("width", [450, 600])
def test_latest_goes_to_the_end_past_lines_that_wrap(app, view, width):
    view.append(WIDE)
    view.text.verticalScrollBar().setValue(view.text.verticalScrollBar().maximum() - 10)
    app.processEvents()
    view.resize(width, 570)
    app.processEvents()
    QTest.mouseClick(view.latest, Qt.MouseButton.LeftButton)
    assert at_end(view) and not view.latest.isVisible()


def test_text_that_arrives_while_the_view_is_hidden(app, view):
    view.append(lines(0, 100))
    view.hide()
    view.append(lines(100, 300))
    view.show()
    app.processEvents()
    assert at_end(view) and not view.latest.isVisible()
    press(view, "PageUp")
    before = top(view)
    view.hide()
    view.append(lines(300, 400))
    view.show()
    app.processEvents()
    assert top(view) == before and view.latest.isVisible()


@pytest.mark.parametrize("change", [lambda v: menu(v, "Clear"), lambda v: v.resize(900, 2500)], ids=["clear", "resize"])
def test_a_reader_who_is_at_the_end_again_follows(app, view, change):
    view.append(lines(1, 5) + b"text\r\n" * 100)
    press(view, "PageUp")
    change(view)
    app.processEvents()
    assert not view.latest.isVisible()
    for i in range(20):
        view.append(b"text\r\n" * 10)
        app.processEvents()
        assert not view.latest.isVisible()
    assert at_end(view)


def wheel(widget, clicks, mod=NO_MOD):
    middle = QtCore.QPointF(widget.rect().center())
    place = QtCore.QPointF(widget.mapToGlobal(widget.rect().center()))
    event = QtGui.QWheelEvent(middle, place, QtCore.QPoint(), QtCore.QPoint(0, 120 * clicks), Qt.MouseButton.NoButton,
                              mod, Qt.ScrollPhase.NoScrollPhase, False)
    QtWidgets.QApplication.sendEvent(widget, event)


def test_latest_shows_however_the_view_was_scrolled(app, view):
    action = QtWidgets.QAbstractSlider.SliderAction
    bar = view.text.verticalScrollBar()
    view.append(lines(0, 300))
    for scroll in (lambda: bar.setValue(20), lambda: bar.triggerAction(action.SliderPageStepSub),
                   lambda: wheel(view.text.viewport(), 1), lambda: select(view, (100, 0), (100, 4))):
        assert at_end(view) and not view.latest.isVisible()
        scroll()
        assert not at_end(view) and view.latest.isVisible()
        view.append(lines(300, 310))
        assert not at_end(view) and view.latest.isVisible()
        QTest.mouseClick(view.latest, Qt.MouseButton.LeftButton)


def test_the_mouse_wheel_works_over_text_and_times(app, view):
    view.append(lines(0, 300))
    bar, end = view.text.verticalScrollBar(), view.text.verticalScrollBar().value()
    wheel(view.text.viewport(), 2)
    middle = bar.value()
    wheel(view.text.findChild(gui_terminal.TimesMargin), 2)
    assert bar.value() < middle < end and view.latest.isVisible()


def test_zooming_keeps_the_place(app, view):
    view.append(lines(0, 300))
    margin = view.text.viewport().x()
    wheel(view.text.viewport(), 4, CTRL)        # Qt's own way to zoom
    app.processEvents()
    assert view.text.viewport().x() > margin + 5 and at_end(view) and not view.latest.isVisible()
    view.text.verticalScrollBar().setValue(view.text.document().findBlockByNumber(151).firstLineNumber())
    wheel(view.text.viewport(), -4, CTRL)
    app.processEvents()
    assert view.text.viewport().x() == margin and top(view) == ("line 151 ", 0) and view.latest.isVisible()


@pytest.mark.parametrize("name,mod", [("a", NO_MOD), ("C", CTRL), ("V", CTRL | SHIFT)])
def test_typing_goes_to_the_end(view, name, mod):
    clipboard().setText("ls")
    view.append(lines(0, 300))
    press(view, "PageUp")
    press(view, name, mod)
    assert at_end(view) and not view.latest.isVisible()


def select(v, start, end):
    """Select from (line, column) to (line, column), as the user would."""
    cursor = QtGui.QTextCursor(v.text.document())
    for (row, col), mode in ((start, "MoveAnchor"), (end, "KeepAnchor")):
        block = v.text.document().findBlockByNumber(row)
        cursor.setPosition(block.position() + col, getattr(QtGui.QTextCursor.MoveMode, mode))
    v.text.setTextCursor(cursor)


def selected(v):
    return v.text.textCursor().selectedText().replace("\u2029", "\n")


def test_new_text_keeps_the_selection(app, view, monkeypatch):
    monkeypatch.setattr(Screen, "MAX_LINES", 100)
    view.append(lines(0, 90) + b"# ls")
    select(view, (88, 5), (90, 4))              # up to the very end of the text
    before = selected(view)
    assert before == "88 \nline 89 \n# ls"
    view.append(b" -l")
    assert selected(view) == before
    view.append(b"\r\nREADME\r\n" + lines(90, 95))
    assert selected(view) == before
    view.append(lines(95, 180))                 # and when lines are dropped
    assert selected(view) == before
    view.append(lines(180, 200))                # until it's dropped itself
    assert selected(view) == ""


def test_a_selection_survives_changes_in_its_line(view):
    view.append(b"root@router:~# ls")
    select(view, (0, 5), (0, 11))
    view.append(b"\b\b\x1b[Jcat")               # the line is shorter for a moment
    assert selected(view) == "router" and shown(view) == "root@router:~# cat"


def test_selecting_with_the_mouse_holds_the_view(app, view):
    down, move, up = QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease
    left = Qt.MouseButton.LeftButton
    view.append(lines(1, 5) + lines(6, 10) + b"\r\n".join(b"text %d" % i for i in range(100)))
    app.processEvents()
    line = cursor_rect(view).height()
    before, value = top(view), view.text.verticalScrollBar().value()
    mouse(view, down, 0, 5 * line + 4, left)
    mouse(view, move, 300, 7 * line + 4, left)
    held = selected(view)
    assert held.count("\n") == 2
    for i in range(30):                         # the button is still down
        view.append(b"\r\nmore %d" % i)
        app.processEvents()
        assert top(view) == before and selected(view) == held
    mouse(view, move, 300, 8 * line + 4, left)
    assert selected(view).startswith(held) and selected(view).count("\n") == 3
    mouse(view, up, 300, 8 * line + 4, Qt.MouseButton.NoButton)
    view.append(b"\r\nmore")
    assert top(view) == before and view.text.verticalScrollBar().value() == value and view.latest.isVisible()
    press(view, "a")                            # typing goes to the end, and keeps the selection for copying
    view.append(b"\r\nmore")
    assert at_end(view) and selected(view).startswith(held)


CLEAR = b"\x1b[H\x1b[J"


def test_clear_shows_an_empty_page(app, view, tmp_path):
    view.append(lines(1, 100) + b"# clear\r\n" + CLEAR + b"# ")
    app.processEvents()
    assert top(view) == ("# ", 0) and view.text.firstVisibleBlock().blockNumber() == view.screen.page_top
    assert cursor_rect(view).top() < 10 and not view.latest.isVisible()
    view.append(b"ls\r\nREADME\r\n# ")
    app.processEvents()
    assert top(view) == ("# ls", 0)
    press(view, "PageUp")                       # what was there is above
    app.processEvents()
    assert top(view)[0].startswith("line ") and "# clear" in shown(view) and view.latest.isVisible()
    press(view, "PageDown")
    assert top(view) == ("# ls", 0) and not view.latest.isVisible()
    view.text.selectAll()
    press(view, "C", CTRL | SHIFT)
    view.set_options(times=False)
    view.save(str(tmp_path / "t.log"))
    text = (tmp_path / "t.log").read_text("utf-8")
    assert clipboard().text() == text and text.endswith("\n# clear\n# ls\nREADME\n# ")


def test_the_page_can_be_reached_again_from_far_above(app, view):
    view.append(lines(1, 300) + CLEAR + b"# ")
    bar = view.text.verticalScrollBar()
    for _ in range(4):                          # Qt counts the rows of the lines that come into view
        press(view, "PageUp")
        app.processEvents()
    bar.setValue(bar.maximum())
    assert top(view) == ("# ", 0) and not view.latest.isVisible()


@pytest.mark.parametrize("size", [(450, 450), (480, 420), (600, 540), (750, 420)])      # Qt 6 needs the first two,
def test_latest_shows_when_the_page_is_further_down_than_it_seemed(app, size):          # Qt 5 the others
    v = terminal()
    v.resize(*size)
    v.show()
    app.processEvents()
    v.append(b"\r\n".join(b"row %d " % i + b"." * (900 * (i % 2)) for i in range(40)) + b"\r\n" + CLEAR + b"# ")
    bar = v.text.verticalScrollBar()
    bar.setValue(bar.maximum() // 4)
    app.processEvents()
    bar.setValue(bar.maximum())                 # Qt counts the rows of the long lines on the way
    app.processEvents()
    assert top(v) == ("# ", 0) or v.latest.isVisible()
    bar.setValue(bar.maximum())
    app.processEvents()
    assert top(v) == ("# ", 0) and not v.latest.isVisible()
    v.close()


def test_a_page_that_gets_full_scrolls(app, view):
    view.append(lines(1, 100) + CLEAR)
    for i in range(100):
        view.append(b"text %d\r\n" % i)
        app.processEvents()
        assert top(view) == ("text 0", 0) or at_end(view), i
    assert at_end(view)


def test_clear_again_and_again(app, view, monkeypatch):
    monkeypatch.setattr(Screen, "MAX_LINES", 100)
    for i in range(150):
        view.append(CLEAR + b"page %d\r\n" % i)
        app.processEvents()
        assert top(view) == ("page %d" % i, 0), i
    view.append(CLEAR)
    view.append(CLEAR)
    assert top(view) == ("", 0) and view.text.firstVisibleBlock().next().isValid() is False


def test_the_page_stays_empty_when_the_window_changes(app, view):
    view.append(lines(1, 100) + CLEAR + b"# ")
    for change in WINDOW_CHANGES:
        change(view)
        app.processEvents()
        assert top(view) == ("# ", 0) and not view.latest.isVisible()


def test_latest_is_in_the_corner_of_the_text(app, view):
    view.append(lines(0, 300))
    press(view, "PageUp")
    for size in ((760, 520), (1200, 800)):
        view.resize(*size)
        app.processEvents()
        inside, button = view.text.viewport().geometry(), view.latest.geometry()
        assert inside.contains(button) and view.latest.parentWidget() is view.text
        assert inside.right() - button.right() < 30 and inside.bottom() - button.bottom() < 30
    assert view.latest.text() == "Latest" and view.latest.focusPolicy() == Qt.FocusPolicy.TabFocus


# ---- speed ----

LOG = b"".join(b"[%5d.%03d] eth0: link up, 100 Mbit, full duplex\r\n" % divmod(i, 1000) for i in range(50_000))
SPEED = {                                       # data, and the most CPU seconds that a second of it may take
    "boot log": (LOG, 0.6),
    "garbage without line breaks": (bytes(b for b in random.Random(1).randbytes(100_000) if b not in b"\r\n\x1b"), 0.6),
    "coloured log": (b"".join(b"\x1b[0;32mI (%d) wifi: started, \x1b[1;33mchannel %d\x1b[0m ok\r\n" % (i, i % 11)
                              for i in range(2_000)), 0.8),
    "hex view": (random.Random(2).randbytes(100_000), 0.8),
}


@pytest.mark.parametrize("find_open", [False, True], ids=["", "find open"])
@pytest.mark.parametrize("name", SPEED)
def test_keeps_up_with_921600_baud(app, view, name, find_open):
    view.append(LOG)
    if find_open:
        find(view, "e")                         # nearly everywhere
    view.set_options(hex=name == "hex view")
    app.processEvents()
    (data, limit), second, used = SPEED[name], 92_160, []
    assert len(data) >= second
    for _ in range(3):
        before = time.process_time()            # not the time on the clock: other tests run at the same time
        for i in range(0, second, second // 33 + 1):
            view.append(data[i:min(i + second // 33 + 1, second)])
            app.processEvents()                 # the drawing counts, too
        used.append(time.process_time() - before)
    assert len(view.screen.lines) == 50_000 and at_end(view)
    # The best of three, with the same data: the first time, Qt looks for fonts that have the odd characters.
    # Usual are 0.2 to 0.4 s, and a tenth more on a busy PC. With more than 1 s the view would fall behind.
    assert min(used) < limit, f"{used} s for one second of data each"
