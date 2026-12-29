"""The terminal's find bar, and the kind of button that this bar and the toolbar have."""
from __future__ import annotations

import re
from bisect import bisect_left
from typing import TYPE_CHECKING

from pyqtgraph.Qt import QtCore, QtWidgets              # works with PyQt6, PySide6 or PyQt5

if TYPE_CHECKING:                                       # gui_terminal imports this file, not the other way round
    from .gui_terminal import TerminalText

Qt, QEvent = QtCore.Qt, QtCore.QEvent
Key, Modifier = Qt.Key, Qt.KeyboardModifier

PADDING = 12                        # beside the terminal's text, and the bars line up with it
BAR_MARGINS = PADDING - 4, 4, PADDING - 4, 4        # the buttons have some room inside


def tool_button(text: str, name: str = "", tip: str = "") -> QtWidgets.QToolButton:
    button = QtWidgets.QToolButton()
    button.setText(text)
    button.setAccessibleName(name)
    button.setToolTip(tip)
    button.setAutoRaise(True)
    button.setFocusPolicy(Qt.FocusPolicy.TabFocus)      # a click leaves the keys with the device
    return button


class FindBar(QtWidgets.QWidget):
    """Counts the matches, highlights those in view, and steps through them."""

    def __init__(self, text: TerminalText):
        super().__init__()
        self._text = text
        self._pattern: re.Pattern | None = None         # None: nothing to find
        # Places are (line, column). Lines are counted from the first there ever was, so that nothing changes
        # when some are dropped.
        self._matches: list[tuple[int, int]] = []
        self._current = (0, 0)
        self._dropped = 0
        self._searched = 0                              # up to this line
        self._soon = QtCore.QTimer(self)                # with fast output, search ten times a second and not more
        self._soon.setSingleShot(True)
        self._soon.setInterval(100)
        self._soon.timeout.connect(self._search)
        text.changed.connect(self._text_changed)
        # Queued: `moved` can come while Qt lays out lines, even inside setExtraSelections(). Calling that again
        # from there crashes PyQt6. The marks still change before the next drawing.
        text.moved.connect(self._mark, Qt.ConnectionType.QueuedConnection)

        self.box, self.count = QtWidgets.QLineEdit(), QtWidgets.QLabel()
        self.box.setPlaceholderText("Find")
        self.box.setAccessibleName("Find")
        self.box.textChanged.connect(self._new_search)
        back, on = tool_button("Previous", "Previous match", "Shift+Enter"), tool_button("Next", "Next match", "Enter")
        close = tool_button("Close", "Close find", "Esc")
        back.clicked.connect(lambda: self._step(-1))
        on.clicked.connect(lambda: self._step(1))
        close.clicked.connect(self.leave)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(*BAR_MARGINS)
        for widget in (self.box, self.count, back, on, close):
            layout.addWidget(widget, 1 if widget is self.box else 0)
            widget.installEventFilter(self)
        self.hide()

    def open(self) -> None:
        self.show()
        self.box.setFocus()
        self.box.selectAll()
        self._new_search()

    def leave(self) -> None:
        self.hide()
        self._pattern, self._matches = None, []
        self._text.mark([], 0)
        self._text.setFocus()

    def eventFilter(self, watched: QtCore.QObject, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride):
            enter = watched is self.box and event.key() in (Key.Key_Return, Key.Key_Enter)
            if enter or event.key() == Key.Key_Escape:
                event.accept()                          # it's no shortcut of the window
                if event.type() == QEvent.Type.KeyPress and enter:
                    self._step(-1 if event.modifiers() & Modifier.ShiftModifier else 1)
                elif event.type() == QEvent.Type.KeyPress:
                    self.leave()
                return True
        return super().eventFilter(watched, event)

    def _new_search(self) -> None:
        if not self._matches:                           # else stay at the match, if it still is one
            self._current = self._dropped + self._text.visible_rows()[0], 0
        word = self.box.text()
        self._pattern = re.compile(re.escape(word), re.IGNORECASE) if word else None
        self._searched = 0
        self._search()
        self._reveal()

    def _text_changed(self, first: int, dropped: int) -> None:
        self._dropped += dropped
        self._searched = min(self._searched, self._dropped + first)
        if self._pattern and not self._soon.isActive():
            self._soon.start()

    def _search(self) -> None:
        """Search the lines that are new or changed, and show the result."""
        self._soon.stop()
        start, lines, word = max(self._searched, self._dropped), self._text.screen.lines, self.box.text().lower()
        del self._matches[bisect_left(self._matches, (start, 0)):]
        del self._matches[:bisect_left(self._matches, (self._dropped, 0))]
        if self._pattern:
            for row, line in enumerate(lines[start - self._dropped:], start):
                if word in line.text.lower():           # most lines have none, and this is quick
                    self._matches += [(row, m.start()) for m in self._pattern.finditer(line.text)]
        self._searched = self._dropped + len(lines)
        self._show()

    def _show(self) -> None:
        if self._matches:                               # the current one, or if it's gone, the nearest
            index = min(bisect_left(self._matches, self._current), len(self._matches) - 1)
            self._current = self._matches[index]
            self.count.setText(f"{index + 1:,} of {len(self._matches):,}")
        else:
            self.count.setText("Not found" if self._pattern else "")
        self._mark()

    def _mark(self) -> None:
        if self._pattern:
            first, last = self._text.visible_rows()
            start, end = (bisect_left(self._matches, (self._dropped + row, 0)) for row in (first, last + 1))
            self._text.mark([(row - self._dropped, col) for row, col in self._matches[start:end]],
                            len(self.box.text()), (self._current[0] - self._dropped, self._current[1]))

    def _step(self, by: int) -> None:
        self._search()                                  # what came in the meantime
        if self._matches:
            index = bisect_left(self._matches, self._current) + by
            self._current = self._matches[index % len(self._matches)]
            self._show()
            self._reveal()

    def _reveal(self) -> None:
        if self._matches:
            self._text.reveal(self._current[0] - self._dropped, self._current[1])
