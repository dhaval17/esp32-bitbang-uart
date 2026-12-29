"""A terminal in a window for the tests, and what a user does with it.

The test files import the fixture from here, so that it doesn't apply to the other tests.
"""
import sys
from datetime import datetime

import pytest
from pyqtgraph.Qt import QtCore, QtTest, QtWidgets
from uartkit.gui_terminal import TerminalView

Qt, QTest, QEvent = QtCore.Qt, QtTest.QTest, QtCore.QEvent
NO_MOD = Qt.KeyboardModifier.NoModifier
SHIFT, CTRL = Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.ControlModifier
START = datetime(2026, 12, 26, 10, 52, 21, 123000).timestamp()


def terminal():
    """view.now is its clock, view.sent and view.interrupts what it emitted."""
    v = TerminalView(clock=lambda: v.now)
    v.now, v.sent, v.interrupts = START, bytearray(), 0
    v.typed.connect(v.sent.extend)

    def interrupted():
        v.interrupts += 1
    v.interrupted.connect(interrupted)
    return v


@pytest.fixture
def view(app, monkeypatch):
    """A terminal in a window. An exception in code that Qt calls fails the test."""
    v, exceptions = terminal(), []
    monkeypatch.setattr(sys, "excepthook", lambda *e: exceptions.append(e))
    v.resize(900, 600)
    v.show()
    v.text.setFocus()
    app.processEvents()
    yield v
    v.close()
    assert exceptions == []


def key(name):
    return getattr(Qt.Key, "Key_" + name)


def press(v, name, mod=NO_MOD):
    """Press a key as QTest does it: shortcuts get it first, as in real life."""
    QTest.keyClick(v.text, name if len(name) == 1 and name.islower() else key(name), mod)


def find(v, text):
    press(v, "F", CTRL | SHIFT)
    v.find_box.setText(text)


def menu(v, *path):
    """Choose something from the menu, by its text."""
    where = v.findChild(QtWidgets.QToolButton, "more").menu()
    for name in path:
        action = next(a for a in where.actions() if a.text() == name)
        where = action.menu()
    action.trigger()


def shown(v):
    return v.text.toPlainText()


def top(v):
    """The first line in view, and how many of its rows are above the view."""
    block = v.text.firstVisibleBlock()
    return block.text(), v.text.verticalScrollBar().value() - block.firstLineNumber()


def lines(first, last):
    """Numbered lines. Every fifth is too long for the window."""
    return b"".join(b"line %d %s\r\n" % (i, b"-" * (300 * (i % 5 == 0))) for i in range(first, last))
