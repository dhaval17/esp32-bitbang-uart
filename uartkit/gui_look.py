"""The window's colours, for light and dark desktops."""
from __future__ import annotations

from dataclasses import dataclass

from pyqtgraph.Qt import QtGui, QtWidgets             # works with PyQt6, PySide6 or PyQt5


@dataclass(frozen=True)
class Look:
    good: str
    fair: str
    bad: str
    quiet: str                  # for what matters less
    main: str                   # behind the white text of the button to click next
    main_hover: str
    gap: str                    # in the waveform, where the recording paused
    traces: tuple[str, ...]     # one for each recorded pin


LIGHT = Look(good="#18702f", fair="#855600", bad="#b81f2b", quiet="#5f5f5f",
             main="#1a63b8", main_hover="#2272d0", gap="#bbbbbb",
             traces=("#1f77b4", "#d62728", "#218a21", "#9467bd", "#c25a00", "#0f8a97", "#8c564b"))
DARK = Look(good="#6fce78", fair="#e3b341", bad="#ffa198", quiet="#b8b8b8",
            main="#2b6cb8", main_hover="#3478c9", gap="#666666",
            traces=("#6cb6ff", "#ff7b72", "#6bc46d", "#c8a5f5", "#f0953f", "#56d4dd", "#d8a08f"))


def colours(widget: QtWidgets.QWidget) -> Look:
    """The ones that go with the window's background. Not every Qt can tell which the desktop uses."""
    return DARK if widget.palette().color(QtGui.QPalette.ColorRole.Window).lightness() < 128 else LIGHT


def set_main(button: QtWidgets.QPushButton, on: bool) -> None:
    """Make this the button that stands out, or an ordinary one."""
    look = colours(button.window())
    style = f"""
        QPushButton {{ background: {look.main}; color: #ffffff; border: 1px solid {look.main}; border-radius: 4px;
                       padding: 5px 16px; font-weight: bold; }}
        QPushButton:hover {{ background: {look.main_hover}; }}
        QPushButton:focus {{ border: 2px solid palette(window-text); }}""" if on and button.isEnabled() else ""
    button.setProperty("main", bool(style))
    if button.styleSheet() != style:
        button.setStyleSheet(style)
