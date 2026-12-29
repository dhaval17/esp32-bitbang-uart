"""Find in the terminal view: counting, highlighting and stepping through the matches. Offscreen."""
import multiprocessing
import os
import random

import pytest

pytest.importorskip("pyqtgraph")

from conftest import wait_until  # noqa: E402
from terminal_window import NO_MOD, SHIFT, CTRL, Qt, QTest, QtWidgets  # noqa: E402
from terminal_window import find, key, lines, menu, press, shown, terminal, top, view  # noqa: E402, F401
from uartkit.term import Screen  # noqa: E402


def find_key(v, name, mod=NO_MOD):
    QTest.keyClick(v.find_box, key(name), mod)


def marked(v):
    """The highlighted matches: (line, column, text), the current one last."""
    marks = [s.cursor for s in v.text.extraSelections()]
    return [(c.blockNumber(), c.selectionStart() - c.block().position(), c.selectedText()) for c in marks]


def test_find(view):
    view.append(b"Error one\r\nfine\r\nan error, an ERROR\r\n")
    find(view, "error")
    assert view.find_count.text() == "1 of 3"
    assert marked(view) == [(2, 3, "error"), (2, 13, "ERROR"), (0, 0, "Error")]
    first, current = view.text.extraSelections()[0].format, view.text.extraSelections()[-1].format
    assert first.background() != current.background()
    seen = []
    for step in ("Return", "Enter", "Return"):
        find_key(view, step)
        seen.append((view.find_count.text(), marked(view)[-1][:2]))
    assert seen == [("2 of 3", (2, 3)), ("3 of 3", (2, 13)), ("1 of 3", (0, 0))]
    find_key(view, "Return", SHIFT)
    assert view.find_count.text() == "3 of 3"
    view.find_box.setText("nothing")
    assert view.find_count.text() == "Not found" and marked(view) == []
    find_key(view, "Return")
    view.find_box.setText("")
    assert view.find_count.text() == "" and marked(view) == [] and view.sent == b""


def test_find_buttons(view):
    view.append(b"a b a b a")
    find(view, "a")
    names = {b.accessibleName() or b.text(): b for b in view.findChildren(QtWidgets.QAbstractButton) if b.isVisible()}
    QTest.mouseClick(names["Next match"], Qt.MouseButton.LeftButton)
    assert view.find_count.text() == "2 of 3"
    QTest.keyClick(names["Previous match"], Qt.Key.Key_Space)
    assert view.find_count.text() == "1 of 3"
    QTest.mouseClick(names["Close find"], Qt.MouseButton.LeftButton)
    assert not view.find_box.isVisible() and view.text.hasFocus()


def test_find_takes_the_text_as_it_is(view):
    view.append("a.c abc \U0001f600\u00d1a \u00f1A".encode())
    find(view, "a.c")
    assert view.find_count.text() == "1 of 1"
    view.find_box.setText("\u00f1a")
    assert view.find_count.text() == "1 of 2"
    assert [text for _, _, text in marked(view)] == ["\u00f1A", "\u00d1a"]        # right after a wide character


def test_escape_closes_find_and_goes_back(view):
    view.append(b"text")
    find(view, "text")
    find_key(view, "Escape")
    assert not view.find_box.isVisible() and view.text.hasFocus() and marked(view) == [] and view.sent == b""
    view.append(b"text")                        # nothing is marked any more
    press(view, "Escape")
    assert bytes(view.sent) == b"\x1b"
    press(view, "F", CTRL | SHIFT)              # the last search is still there
    assert view.find_box.selectedText() == "text" and view.find_count.text() == "1 of 2" and len(marked(view)) == 2


def test_the_match_is_in_view_when_find_takes_its_place(app, view):
    view.append(b"text\r\n" * 100)
    find(view, "text")
    find_key(view, "Escape")
    app.processEvents()
    press(view, "F", CTRL | SHIFT)              # this makes the text lower by some lines
    app.processEvents()
    current = int(view.find_count.text().split(" of ")[0]) - 1      # each line has one match
    assert marked(view)[-1][0] == current
    assert view.text.viewport().rect().contains(view.text.cursorRect(view.text.extraSelections()[-1].cursor))


def test_find_goes_to_the_match(app, view):
    view.append(lines(0, 300) + b"needle\r\n" + lines(300, 600))
    find(view, "NEEDLE")
    app.processEvents()
    assert view.find_count.text() == "1 of 1" and view.latest.isVisible() and marked(view) == [(300, 0, "needle")]
    place = view.text.cursorRect(view.text.extraSelections()[0].cursor)
    assert view.text.viewport().rect().contains(place)
    before = top(view)
    view.append(lines(600, 700))
    app.processEvents()
    assert top(view) == before


def test_find_starts_where_the_reader_is(app, view):
    view.append(lines(0, 300))
    view.text.verticalScrollBar().setValue(view.text.document().findBlockByNumber(151).firstLineNumber())
    find(view, "line ")
    assert view.find_count.text() == "152 of 300" and top(view) == ("line 151 ", 0)
    view.find_box.setText("line 1")             # typing on stays at the match, if it still is one
    assert marked(view)[-1] == (151, 0, "line 1")
    view.find_box.setText("line 14")            # nothing below: the nearest above
    app.processEvents()
    assert marked(view)[-1] == (149, 0, "line 14") and view.find_count.text() == "11 of 11"


def test_find_marks_what_comes_into_view(app, view):
    view.append(lines(0, 300))
    find(view, "line")
    for change in (lambda: press(view, "PageUp"), lambda: view.text.verticalScrollBar().setValue(0),
                   lambda: view.resize(900, 1200)):
        change()
        app.processEvents()
        block, y = view.text.firstVisibleBlock(), 0
        visible = []
        while block.isValid() and view.text.blockBoundingGeometry(block).translated(
                view.text.contentOffset()).top() < view.text.viewport().height():
            visible.append(block.blockNumber())
            block = block.next()
        assert set(visible) <= {row for row, _, _ in marked(view)}
        assert len(marked(view)) < 120          # not all of them: that would be slow


def drag_about(seed):
    """Drag the scroll bar about with find open, while text arrives and the times come and go."""
    app, r = QtWidgets.QApplication([]), random.Random(seed)
    v = terminal()
    v.resize(900, 600)
    v.show()
    v.append(lines(0, 3000))
    find(v, "line")
    bar, missing = v.text.verticalScrollBar(), []
    bar.setSliderDown(True)
    for i in range(100):
        bar.setSliderPosition(r.randrange(bar.maximum() + 1))
        if i % 5 == 1:
            v.append(b"text " * 60 + b"\r\n" + b"text\r\n" * 2)
        if i % 10 == 3:
            app.processEvents()
            v.set_options(times=not v.options()["times"])
        app.processEvents()
        first, last = v.text.visible_rows()
        rows = {row for row, _, text in marked(v) if text == "line"}
        if any(row not in rows for row in range(first, min(last + 1, 3000))):
            missing.append((i, first, last))
    assert missing == []                        # what came into view is highlighted
    os._exit(0)         # not by returning: Python can destroy the application before the window, and that crashes, too


def test_scrolling_with_find_open_does_not_crash():
    """In a process of its own: a crash in Qt would end the whole test run."""
    child = multiprocessing.get_context("spawn").Process(target=drag_about, args=(1,))
    child.start()
    child.join(60)
    code = child.exitcode
    child.kill()
    assert code == 0                            # -11: Qt crashed


def test_marks_change_only_after_the_scrolling(app, view, monkeypatch):
    """Qt crashes if they change while it scrolls or lays out the text. Until then, other things can happen."""
    monkeypatch.setattr(Screen, "MAX_LINES", 200)
    view.append(b"ping\r\n" * 150)
    find(view, "ping")
    bar, mark, calls = view.text.verticalScrollBar(), view.text.mark, []
    monkeypatch.setattr(view.text, "mark", lambda *a: (calls.append(a), mark(*a)))

    def scroll():
        bar.setValue(bar.maximum())
        app.processEvents()
        calls.clear()
        bar.setValue(0)
        assert calls == []
    scroll()
    app.processEvents()
    assert calls and {row for row, _, _ in marked(view)} >= {0, 1, 2}
    scroll()
    view.append(b"x\r\n" * 189)               # most of the matches are dropped
    app.processEvents()
    assert sorted(marked(view)) == [(row, 0, "ping") for row in range(10)]
    menu(view, "Clear")
    view.append(b"ping\r\n" * 150)
    scroll()
    menu(view, "Clear")
    app.processEvents()
    assert "".join(text for _, _, text in marked(view)) == ""
    view.append(b"ping\r\n" * 150)
    scroll()
    find_key(view, "Escape")
    app.processEvents()
    assert marked(view) == [] and not view.find_box.isVisible()


def test_find_stays_right_when_text_arrives(app, view, monkeypatch):
    monkeypatch.setattr(Screen, "MAX_LINES", 100)
    view.append(b"x\r\n" * 50 + b"ping 1\r\nping 2\r\nroot# pin")
    find(view, "ping")
    find_key(view, "Return")
    assert view.find_count.text() == "2 of 2" and marked(view)[-1] == (51, 0, "ping")
    view.append(b"g 3")
    assert wait_until(app, lambda: view.find_count.text() == "2 of 3", 1)
    assert sorted(marked(view)) == [(50, 0, "ping"), (51, 0, "ping"), (52, 6, "ping")]
    view.append(b"\r\n" + b"x\r\n" * 98 + b"ping")       # the first two are dropped
    assert wait_until(app, lambda: view.find_count.text() == "1 of 2", 1)
    row = shown(view).split("\n").index("root# ping 3")
    press(view, "PageUp")
    view.text.verticalScrollBar().setValue(0)
    app.processEvents()
    assert marked(view)[-1] == (row, 6, "ping")
    menu(view, "Clear")
    assert wait_until(app, lambda: view.find_count.text() == "Not found", 1) and marked(view) == []
    view.append(b"ping")
    assert wait_until(app, lambda: view.find_count.text() == "1 of 1", 1) and marked(view) == [(0, 0, "ping")]


def test_text_right_behind_a_match_isnt_marked(view):
    view.append(b"ping")
    find(view, "ping")
    view.append(b"ing")
    assert marked(view) == [(0, 0, "ping")]


def test_find_always_agrees_with_the_text(app, view, monkeypatch):
    """Changes of all kinds, some of them while the last ones weren't searched yet."""
    monkeypatch.setattr(Screen, "MAX_LINES", 40)
    r = random.Random(7)
    find(view, "ab")
    pieces = [b"ab", b"a", b"b", b"xab\r\n", b"\r\n", b"\x1b[2A", b"\x1b[J", b"\r", b"\x1b[H\x1b[J", b"\x1b[P",
              b"ab\r\n" * 30]
    for i in range(400):
        view.append(r.choice(pieces))
        if r.random() < 0.3:
            find_key(view, "Return")
        if r.random() < 0.1:
            view.text.verticalScrollBar().setValue(r.randrange(50))
        if i % 10 == 0:
            assert wait_until(app, lambda: not view._find._soon.isActive(), 1)
            count, texts = shown(view).count("ab"), shown(view).split("\n")
            assert view.find_count.text().split(" of ")[-1] == (str(count) if count else "Not found"), i
            assert all(texts[row][col:col + 2] == "ab" == text for row, col, text in marked(view))
