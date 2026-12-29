"""The terminal: shows what the device sends, and turns keys into bytes for it.

TerminalText draws a Screen (term.py) and reads the keys. TerminalView puts the
toolbar and the menu around it, and says what to send. It doesn't know the ESP32:
the window connects the two.
"""
from __future__ import annotations

import re
import sys
import time
from contextlib import contextmanager
from dataclasses import replace
from functools import lru_cache
from typing import Callable

from pyqtgraph.Qt import QtCore, QtGui, QtWidgets       # works with PyQt6, PySide6 or PyQt5

from .gui_find import BAR_MARGINS, PADDING, FindBar, tool_button
from .term import PLAIN, Line, Screen, Style, is_error

Qt, QEvent, Signal = QtCore.Qt, QtCore.QEvent, QtCore.Signal
END, KEEP = QtGui.QTextCursor.MoveOperation.End, QtGui.QTextCursor.MoveMode.KeepAnchor
Key, Modifier, StandardKey = Qt.Key, Qt.KeyboardModifier, QtGui.QKeySequence.StandardKey

MAC = sys.platform == "darwin"
BACKGROUND, TEXT, ERROR, TIME = "#161616", "#dddddd", "#f09595", "#8a8a8a"
SELECTION, MATCH, CURRENT_MATCH = "#2f5f8f", "#6b5a00", "#ffc93c"
COLOURS = ("#6a6a6a", "#e5534b", "#57ab5a", "#c69026", "#539bf5", "#b083f0", "#39c5cf", "#bbbbbb",
           "#8a8a8a", "#ff938a", "#6bc46d", "#daaa3f", "#6cb6ff", "#dcbdfb", "#56d4dd", "#ffffff")
STYLE = f"""
QPlainTextEdit {{ background: {BACKGROUND}; color: {TEXT}; border: none;
                  selection-background-color: {SELECTION}; selection-color: #ffffff; }}
QScrollBar {{ background: {BACKGROUND}; width: 14px; border: none; }}
QScrollBar::handle {{ background: #666666; min-height: 30px; margin: 2px; border-radius: 5px; }}
QScrollBar::handle:hover {{ background: #888888; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QPushButton {{ background: #3a3a3a; color: #ffffff; border: 1px solid {TIME}; border-radius: 4px; padding: 5px 14px; }}
QPushButton:hover {{ background: #4a4a4a; }}
QPushButton:focus {{ border: 2px solid #ffffff; }}
"""

KEYS = {
    Key.Key_Return: "enter", Key.Key_Enter: "enter", Key.Key_PageUp: "page up", Key.Key_PageDown: "page down",
    Key.Key_Backspace: b"\x7f", Key.Key_Tab: b"\t", Key.Key_Backtab: b"\x1b[Z", Key.Key_Escape: b"\x1b",
    Key.Key_Up: b"\x1b[A", Key.Key_Down: b"\x1b[B", Key.Key_Right: b"\x1b[C", Key.Key_Left: b"\x1b[D",
    Key.Key_Home: b"\x1b[H", Key.Key_End: b"\x1b[F", Key.Key_Delete: b"\x1b[3~",
}
OWN_KEYS = {Key.Key_C: "copy", Key.Key_V: "paste", Key.Key_F: "find"}       # with Ctrl+Shift
MAC_KEYS = ((StandardKey.Copy, "copy"), (StandardKey.Paste, "paste"), (StandardKey.Find, "find"))
ENTER = {"LF": b"\n", "CR": b"\r", "CRLF": b"\r\n", "none": b""}
NOT_PASTED = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def key_meaning(event: QtGui.QKeyEvent) -> bytes | str | None:
    """Bytes for the device, or "enter", "page up", "page down", "copy", "paste" or "find".
    None: nothing for the terminal, the window may use it."""
    key, text, mods = event.key(), event.text(), event.modifiers()
    shift, alt = bool(mods & Modifier.ShiftModifier), bool(mods & Modifier.AltModifier)
    ctrl, other = bool(mods & Modifier.ControlModifier), bool(mods & Modifier.MetaModifier)
    if MAC:                                             # there Qt says Ctrl for Cmd, and Meta for Ctrl
        if ctrl:
            return next((name for keys, name in MAC_KEYS if event.matches(keys)), None)
        ctrl, other = other, False
    if other:                                           # the Windows key
        return None
    typed = utf8(text) if text and min(text) >= " " and text != "\x7f" else None
    if alt:             # characters come with Option on a Mac, and with AltGr = Ctrl+Alt on Windows
        return typed if ctrl != MAC else None
    if ctrl:
        if shift and not MAC and key in OWN_KEYS:
            return OWN_KEYS[key]
        if key == Key.Key_Space:
            return b"\x00"
        if Key.Key_At <= key <= Key.Key_Underscore and not (shift and Key.Key_A <= key <= Key.Key_Z):
            return bytes([key - Key.Key_At])
        if (key == Key.Key_unknown or key < Key.Key_Escape) and len(text) == 1 and text < " " and not shift:
            return utf8(text)                           # the key has no Latin letter, but the system knows the code
        return None
    if key == Key.Key_Tab and shift:
        key = Key.Key_Backtab
    return KEYS.get(key, typed)


def utf8(text: str) -> bytes:
    return text.encode("utf-8", "ignore")               # ignore: half a surrogate pair


def mono_font() -> QtGui.QFont:
    font = QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont)
    if not QtGui.QFontInfo(font).fixedPitch():
        font = QtGui.QFont("monospace")
        font.setStyleHint(QtGui.QFont.StyleHint.Monospace)
    font.setPointSizeF(max(font.pointSizeF(), 12 if MAC else 10))
    return font


@lru_cache(maxsize=1000)
def text_format(style: Style) -> QtGui.QTextCharFormat:
    def colour(value: int | str | None, default: str) -> QtGui.QColor:
        return QtGui.QColor(default if value is None else COLOURS[value] if isinstance(value, int) else value)

    fg, bg = colour(style.fg, TEXT), colour(style.bg, BACKGROUND)
    if style.fg == 0 and style.bg is not None:          # black on a colour
        fg = QtGui.QColor(BACKGROUND)
    elif isinstance(style.bg, int) and style.bg % 8 != 7:
        bg = bg.darker(200)                             # so that light text can be read on it
    if style.inverse:
        fg, bg = bg, fg
    f = QtGui.QTextCharFormat()
    if style.fg is not None or style.inverse:
        f.setForeground(fg)
    if style.bg is not None or style.inverse:
        f.setBackground(bg)
    if style.bold:
        f.setFontWeight(QtGui.QFont.Weight.Bold)
    return f


def units(text: str) -> int:
    """How long the text is for Qt, which counts characters above U+FFFF twice."""
    return len(text) if text.isascii() else len(text.encode("utf-16-le")) // 2


def x_of(line: QtGui.QTextLine, position: int) -> float:
    x = line.cursorToX(position)
    return x[0] if isinstance(x, tuple) else x


class TimesMargin(QtWidgets.QWidget):
    """The times, beside the text and not in it, so that they are never copied."""

    def __init__(self, text: TerminalText):
        super().__init__(text)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter, text = QtGui.QPainter(self), self.parentWidget()
        painter.setFont(text.font())
        painter.setPen(QtGui.QColor(TIME))
        ascent = QtGui.QFontMetricsF(text.font()).ascent()
        for y, time_text in text.visible_times():
            painter.drawText(QtCore.QPointF(PADDING, y + ascent), time_text)

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        QtWidgets.QApplication.sendEvent(self.parentWidget().viewport(), event)


class TerminalText(QtWidgets.QPlainTextEdit):
    """Draws a Screen, and reads the keys."""
    pressed = Signal(object)            # what key_meaning() says, except for the keys that this class handles
    changed = Signal(int, int)          # the text: from this line on, after so many were dropped at the top
    moved = Signal()                    # other lines may be in view now

    def __init__(self, screen: Screen):
        super().__init__()
        self.screen = screen
        self._errors = True             # show them in red
        self._following = True          # keep the end in view
        self._changing = False          # the text or the size changes, and the scroll bar with it
        self._times = TimesMargin(self)
        self.updateRequest.connect(self._updated)
        self.setReadOnly(True)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled)     # after setReadOnly, which turns it off
        self.setInputMethodHints(Qt.InputMethodHint.ImhNoPredictiveText | Qt.InputMethodHint.ImhNoAutoUppercase)
        self.setUndoRedoEnabled(False)
        self.setAccessibleName("Terminal")
        self.setWordWrapMode(QtGui.QTextOption.WrapMode.WrapAnywhere)   # as terminals do
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)       # or the lines wrap anew
        self.latest = QtWidgets.QPushButton("Latest", self)
        self.latest.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.latest.hide()
        self.latest.clicked.connect(self.go_to_end)
        self.latest.clicked.connect(lambda: self.setFocus())
        self.verticalScrollBar().rangeChanged.connect(self._make_room)
        self.selectionChanged.connect(self._selected)
        self.setStyleSheet(STYLE)
        self.setFont(mono_font())

    # ---- the text ----
    def refresh(self, first: int) -> None:
        """Follow the screen after a change: `screen.dropped` lines went away at the top, and then the
        lines changed from `first` on."""
        with self._steady(self.screen.dropped), self._same_selection(self.screen.dropped):
            self._edit(first)
        self.viewport().update()        # the cursor may have moved without a change in the text
        if self.hasFocus():
            self.updateMicroFocus()     # an input method shows its window at the cursor
        self.changed.emit(first, self.screen.dropped)

    def _edit(self, first: int) -> None:
        doc, edit = self.document(), QtGui.QTextCursor(self.document())
        if self.screen.dropped:         # not in the same edit block: Qt would lay out everything in between again
            top = doc.findBlockByNumber(self.screen.dropped)
            if top.isValid():
                edit.setPosition(top.position(), KEEP)
            else:
                edit.movePosition(END, KEEP)
            edit.removeSelectedText()

        lines = self.screen.lines[first:]
        text = "\n".join(line.text for line in lines)
        text = text.replace("\ufdd0", "\ufffd").replace("\ufdd1", "\ufffd")     # Qt would start a new line at these
        edit.beginEditBlock()
        block = doc.findBlockByNumber(first)
        if not block.isValid():
            edit.movePosition(END)
            text = "\n" + text
        elif text.startswith(block.text()):             # mostly: something was added to the last line
            edit.setPosition(block.position() + block.length() - 1)
            text = text[len(block.text()):]
        else:
            edit.setPosition(block.position())
        edit.movePosition(END, KEEP)
        edit.insertText(text)
        block = doc.findBlockByNumber(first)
        for line in lines:
            coloured = any(style.fg is not None or style.bg is not None for _, style in line.runs())
            block.setUserState(1 if not coloured and is_error(line.text) else 0)        # remembered: it takes long
            self._colour(block, line)
            block = block.next()
        edit.endEditBlock()

    @contextmanager
    def _same_selection(self, dropped: int):
        """Qt would extend a selection by text added right behind it, and lose it in a line that changes."""
        doc, places = self.document(), []
        for position in (self.textCursor().anchor(), self.textCursor().position()):
            block = doc.findBlock(position)
            places.append((block.blockNumber() - dropped, position - block.position()))
        yield
        positions = []
        for row, col in places:
            block = doc.findBlockByNumber(max(0, row))
            if row < 0 or not block.isValid():          # the line is gone, at the top or at the end
                positions.append(0 if row < 0 else doc.characterCount() - 1)
            else:
                positions.append(block.position() + min(col, block.length() - 1))
        cursor = self.textCursor()
        if [cursor.anchor(), cursor.position()] != positions:
            cursor.setPosition(positions[0])
            cursor.setPosition(positions[1], KEEP)
            self.setTextCursor(cursor)

    def _colour(self, block: QtGui.QTextBlock, line: Line) -> None:
        formats, start, error = [], 0, self._errors and block.userState() == 1
        for text, style in line.runs():
            r = QtGui.QTextLayout.FormatRange()
            r.start, r.length = start, units(text)
            start += r.length
            if error:
                style = replace(style, fg=ERROR)
            if style != PLAIN:
                r.format = text_format(style)
                formats.append(r)
        if formats or block.layout().formats():
            block.layout().setFormats(formats)          # not in the text itself, so a selection stays as it is

    def show_errors(self, on: bool) -> None:
        self._errors = on
        edit = QtGui.QTextCursor(self.document())
        edit.beginEditBlock()
        block = self.document().firstBlock()
        for line in self.screen.lines:
            if block.userState() == 1:
                self._colour(block, line)
            block = block.next()
        edit.endEditBlock()

    # ---- times and cursor ----
    def show_times(self, on: bool) -> None:
        self._times.setVisible(on)
        self._set_margins()

    def _set_margins(self) -> None:
        example = "00:00:00.000  " if self._times.isVisibleTo(self) else ""
        width = int(QtGui.QFontMetricsF(self.font()).horizontalAdvance(example))
        self.setViewportMargins(PADDING + width, PADDING // 2, 0, PADDING // 2)

    def visible_times(self) -> list[tuple[float, str]]:
        """The times on the screen, each with its place from the top."""
        times = []
        if self._times.isVisibleTo(self):
            block = self.firstVisibleBlock()
            y = self.blockBoundingGeometry(block).translated(self.contentOffset()).top()
            while block.isValid() and y < self.viewport().height():
                shown = self.screen.lines[block.blockNumber()].shown_time()
                if shown:
                    times.append((y, shown))
                y += self.blockBoundingRect(block).height()
                block = block.next()
        return times

    def cursor_place(self) -> tuple[QtCore.QRectF, float]:
        """The device's cursor in the viewport, and the height at which the text stands there."""
        text, col = self.screen.lines[self.screen.row].text, self.screen.col
        block = self.document().findBlockByNumber(self.screen.row)
        place = self.blockBoundingGeometry(block).translated(self.contentOffset())
        start, end = units(text[:col]), units(text[:col + 1])
        line = block.layout().lineForTextPosition(start)
        cell = QtGui.QFontMetricsF(self.font()).horizontalAdvance("0")
        x, after = x_of(line, start), x_of(line, end)
        width = abs(after - x) or cell
        x = min(x, after) + max(0, col - len(text)) * cell      # after comes first in Arabic, for example
        rect = QtCore.QRectF(min(x, self.viewport().width() - cell), place.top() + line.y(), width, line.height())
        return rect, rect.top() + line.ascent()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        painter, (rect, base) = QtGui.QPainter(self.viewport()), self.cursor_place()
        if not self.hasFocus():
            painter.setPen(QtGui.QColor(TEXT))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
            return
        painter.fillRect(rect, QtGui.QColor(TEXT))
        painter.setPen(QtGui.QColor(BACKGROUND))
        painter.setFont(self.font())
        char = self.screen.lines[self.screen.row].text[self.screen.col:self.screen.col + 1]
        painter.drawText(QtCore.QPointF(rect.left(), base), char)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.FontChange:              # Qt zooms with Ctrl and the mouse wheel
            with self._steady():
                super().changeEvent(event)
                self._set_margins()
        else:
            super().changeEvent(event)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        with self._steady():
            super().resizeEvent(event)
        inside = self.viewport().geometry()
        self._times.setGeometry(0, inside.y(), inside.x(), inside.height())
        self.latest.adjustSize()
        self.latest.move(inside.bottomRight() - self.latest.rect().bottomRight() - QtCore.QPoint(PADDING, PADDING))
        self.moved.emit()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        with self._steady():                                    # for text that was added while hidden
            super().showEvent(event)

    def _measure(self) -> None:
        """Let Qt work out how far one can scroll. It counts the rows of a line when it lays the line out, and then
        doesn't always look again: not when lines above the last one are rewritten, nor in Qt 5 after a resize."""
        size = self.viewport().size()
        super().resizeEvent(QtGui.QResizeEvent(size, size))

    # ---- scrolling ----
    @contextmanager
    def _steady(self, dropped: int = 0):
        """While the text or the size changes: stay at the end, or keep the first visible line where it is."""
        bar, top = self.verticalScrollBar(), self.firstVisibleBlock()
        row, inside = top.blockNumber() - dropped, bar.value() - top.firstLineNumber()
        nested, self._changing = self._changing, True
        try:
            yield
            self._measure()
            self._make_room()
            top = self.document().findBlockByNumber(max(0, row))
            if self._following or not top.isValid():    # not valid: the device erased it
                bar.setValue(bar.maximum())
            else:
                bar.setValue(top.firstLineNumber() + (min(inside, top.lineCount() - 1) if row >= 0 else 0))
            self._following |= self._at_end() and not self.textCursor().hasSelection()
        finally:
            self._changing = nested
        self.latest.setVisible(not self._at_end())

    def _at_end(self) -> bool:
        return self.verticalScrollBar().value() >= self.verticalScrollBar().maximum()

    def _make_room(self) -> None:
        """After `clear` the view must scroll further than Qt would: until the device's page is at the top."""
        bar, page = self.verticalScrollBar(), self.document().findBlockByNumber(self.screen.page_top)
        if bar.maximum() < page.firstLineNumber():
            bar.setMaximum(page.firstLineNumber())

    def _updated(self, rect: QtCore.QRect, scrolled: int) -> None:
        """Qt will draw this part again, or has moved the text by so many pixels. The scroll bar doesn't tell of
        every move: Qt 5 is silent when it goes by a page or to a selection."""
        self._times.update()
        if scrolled and not self._changing:             # it was the user
            self._make_room()                           # lines on the way may have turned out to be longer
            self._following = self._at_end()
            self.latest.setVisible(not self._following)
            self.moved.emit()

    def _selected(self) -> None:
        if not self._changing:          # don't scroll the text away while it's being selected
            self._following = self._at_end() and not self.textCursor().hasSelection()

    def go_to_end(self) -> None:
        self._following = True          # also when text is selected
        with self._steady():            # this goes there
            pass
        self.moved.emit()

    # ---- for find ----
    def visible_rows(self) -> tuple[int, int]:
        """The first and the last line in view."""
        bottom = self.cursorForPosition(self.viewport().rect().bottomLeft())
        return self.firstVisibleBlock().blockNumber(), bottom.blockNumber()

    def mark(self, places: list[tuple[int, int]], length: int, current: tuple[int, int] | None = None) -> None:
        """Highlight so many characters at each (line, column)."""
        marks = []
        for row, col in sorted(places, key=lambda place: place == current):     # that one last, over the others
            text, start = self.screen.lines[row].text, self.document().findBlockByNumber(row).position()
            cursor, look = QtGui.QTextCursor(self.document()), QtGui.QTextCharFormat()
            cursor.setPosition(start + units(text[:col]))
            cursor.setPosition(start + units(text[:col + length]), KEEP)
            cursor.setKeepPositionOnInsert(True)
            now = (row, col) == current
            look.setBackground(QtGui.QColor(CURRENT_MATCH if now else MATCH))
            look.setForeground(QtGui.QColor(BACKGROUND if now else "#ffffff"))
            mark = QtWidgets.QTextEdit.ExtraSelection()
            mark.cursor, mark.format = cursor, look
            marks.append(mark)
        self.setExtraSelections(marks)

    def reveal(self, row: int, col: int) -> None:
        """Scroll, if this place isn't in view."""
        block, bar = self.document().findBlockByNumber(row), self.verticalScrollBar()
        top = self.blockBoundingGeometry(block).translated(self.contentOffset()).top()
        line = block.layout().lineForTextPosition(units(self.screen.lines[row].text[:col]))
        if top + line.y() < 0 or top + line.y() + line.height() > self.viewport().height():
            bar.setValue(block.firstLineNumber() + line.lineNumber() - bar.pageStep() // 2)

    # ---- the keys ----
    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.ShortcutOverride:        # accepted: it's no shortcut of the window
            event.setAccepted(key_meaning(event) is not None)
            return True
        return super().event(event)

    def focusNextPrevChild(self, forward: bool) -> bool:
        return False                                            # Tab is for the device

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        meaning = key_meaning(event)
        action = QtWidgets.QAbstractSlider.SliderAction
        if meaning is None:
            event.ignore()
        elif meaning == "page up":
            self.verticalScrollBar().triggerAction(action.SliderPageStepSub)
        elif meaning == "page down":
            self.verticalScrollBar().triggerAction(action.SliderPageStepAdd)
        elif meaning == "copy":
            self.copy()
        else:
            self.pressed.emit(meaning)

    def inputMethodEvent(self, event: QtGui.QInputMethodEvent) -> None:
        if event.commitString():
            self.pressed.emit(utf8(event.commitString()))
        event.accept()

    def inputMethodQuery(self, query: Qt.InputMethodQuery) -> object:
        ask = Qt.InputMethodQuery
        if query == ask.ImEnabled:
            return True
        if query == getattr(ask, "ImReadOnly", None):           # Qt 6 only
            return False
        if query == ask.ImCursorRectangle and not self._changing:       # Qt also asks in the middle of an edit
            return self.cursor_place()[0].toAlignedRect().translated(self.viewport().pos())
        if query in (ask.ImHints, ask.ImFont):
            return super().inputMethodQuery(query)
        return None                                             # the text around it belongs to the device

    # ---- copying ----
    def createMimeDataFromSelection(self) -> QtCore.QMimeData:
        """Plain text only, with the line breaks of the device."""
        data = QtCore.QMimeData()
        data.setText(self.textCursor().selectedText().replace("\u2029", "\n"))
        return data

    def context_menu(self) -> QtWidgets.QMenu:
        """Qt's own menu would say Ctrl+C for Copy."""
        menu = QtWidgets.QMenu(self)
        copy = menu.addAction("Copy\t" + own_key("C"), self.copy)
        copy.setEnabled(self.textCursor().hasSelection())
        menu.addAction("Paste\t" + own_key("V"), lambda: self.pressed.emit("paste"))
        menu.addAction("Select all", self.selectAll)
        return menu

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        menu = self.context_menu()
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(event.globalPos())


def own_key(letter: str) -> str:
    """How this system writes the shortcut for copy, paste or find."""
    keys = QtGui.QKeySequence(("Ctrl+" if MAC else "Ctrl+Shift+") + letter)
    return keys.toString(QtGui.QKeySequence.SequenceFormat.NativeText)


class TerminalView(QtWidgets.QWidget):
    """The Terminal screen of the window."""
    typed = Signal(bytes)
    interrupted = Signal()              # Ctrl+C: the window drops unsent text, then sends 03
    save_wanted = Signal()              # the window asks where, and calls save()

    def __init__(self, clock: Callable[[], float] = time.time):
        super().__init__()
        self.screen = Screen()
        self._clock = clock
        self._was_hex = False           # how the last bytes were shown
        self.text = TerminalText(self.screen)
        self.text.pressed.connect(self._pressed)
        self.latest = self.text.latest
        self._find = FindBar(self.text)
        self.find_box, self.find_count = self._find.box, self._find.count
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(self._build_toolbar())
        layout.addWidget(self._find)
        layout.addWidget(self.text, 1)
        self.setFocusProxy(self.text)

    def _build_toolbar(self) -> QtWidgets.QHBoxLayout:
        def switch(text: str) -> QtGui.QAction:
            action = menu.addAction(text)
            action.setCheckable(True)
            return action

        find, times = tool_button("Find", tip=own_key("F")), tool_button("Times on", tip="Show when each line arrived")
        save, more = tool_button("Save log"), tool_button("\u22ef", "More", "More")
        find.clicked.connect(self._find.open)
        times.setCheckable(True)
        times.setChecked(True)
        times.toggled.connect(self.text.show_times)
        times.toggled.connect(lambda on: times.setText("Times on" if on else "Times off"))
        save.clicked.connect(self.save_wanted)
        self.sending = QtWidgets.QLabel()
        self.sending.hide()
        menu = QtWidgets.QMenu(more)
        more.setObjectName("more")
        more.setStyleSheet("QToolButton::menu-indicator { image: none; }")      # the dots say it
        more.setMenu(menu)
        more.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)

        menu.addAction("Clear", self._clear)
        hex_view = switch("Hex view")
        self._enter = {}
        enter_menu, group = menu.addMenu("Enter sends"), QtGui.QActionGroup(menu)
        for name in ENTER:
            action = self._enter[name] = group.addAction(enter_menu.addAction("Nothing" if name == "none" else name))
            action.setCheckable(True)
        self._enter["LF"].setChecked(True)
        echo, errors = switch("Show what I type"), switch("Highlight errors")
        errors.setChecked(True)
        errors.toggled.connect(self.text.show_errors)
        self._switches = {"times": times, "errors": errors, "hex": hex_view, "echo": echo}

        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(*BAR_MARGINS)
        for widget in (find, times, self.sending, save, more):
            bar.addWidget(widget)
        bar.insertStretch(2, 1)
        return bar

    # ---- what the window calls ----
    def append(self, data: bytes) -> None:
        """Show what the device sent."""
        hex_view, now = self._switches["hex"].isChecked(), self._clock()
        if hex_view != self._was_hex:               # what is there stays: go on below
            self._was_hex = hex_view
            self.text.refresh(self.screen.feed_hex(b"", now))       # goes to the end
            if self.screen.col:
                self.text.refresh(self.screen.feed(b"\r\n", now))
        feed = self.screen.feed_hex if hex_view else self.screen.feed
        self.text.refresh(feed(data, now))

    def note(self, text: str) -> None:
        """Add a line of our own."""
        self.text.refresh(self.screen.note(" ".join(text.split()), self._clock()))

    def set_unsent(self, n: int) -> None:
        self.sending.setText(f"Sending, {n:,} characters left")
        self.sending.setVisible(n > 0)

    def save(self, path: str) -> None:
        text = self.screen.text(times=self._switches["times"].isChecked())
        with open(path, "w", encoding="utf-8") as f:            # last, because this empties the file
            f.write(text)

    def options(self) -> dict:
        """The choices, for remembering them."""
        enter = next(name for name, action in self._enter.items() if action.isChecked())
        return {**{name: switch.isChecked() for name, switch in self._switches.items()}, "enter": enter}

    def set_options(self, **changes) -> None:
        for name, value in changes.items():
            if name == "enter":
                self._enter[value].setChecked(True)
            else:
                self._switches[name].setChecked(value)

    # ---- what the user does ----
    def _pressed(self, meaning: bytes | str) -> None:
        enter = ENTER[self.options()["enter"]]
        if meaning == "find":
            self._find.open()
        elif meaning == "paste":
            text = NOT_PASTED.sub("", QtWidgets.QApplication.clipboard().text())
            lines = [utf8(line) for line in re.split(r"\r\n|\r|\n", text)]
            self._send(enter.join(lines), b"\r\n".join(lines))
        elif meaning == "enter":
            self._send(enter, b"\r\n")
        elif meaning == b"\x03":
            self.text.go_to_end()
            self.interrupted.emit()
        elif meaning == b"\x7f":
            self._send(meaning, b"\b\x1b[P" if self.screen.col else b"")
        else:
            self._send(meaning, b"" if meaning != b"\t" and meaning < b" " else meaning)

    def _send(self, data: bytes, shown: bytes) -> None:
        """Send this, and show it if the user wants to see what they type."""
        self.text.go_to_end()
        if self._switches["echo"].isChecked():
            if self._switches["hex"].isChecked():
                self.append(data)
                if shown == b"\r\n" and self.screen.col:
                    self.text.refresh(self.screen.feed(shown, self._clock()))
            elif shown:
                self.append(shown)
        if data:
            self.typed.emit(data)

    def _clear(self) -> None:
        self.screen.clear()
        self.text.refresh(0)
