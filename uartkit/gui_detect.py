"""The Detect screen: record a signal, then show its settings, waveform and text.

It has no connection of its own. The window records, and tells this screen what
is going on: set_ready(), begin(), working(), rest(), show_results().
"""
from __future__ import annotations

import math
import time

import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets             # works with PyQt6, PySide6 or PyQt5

from .decode import decode
from .detect import PinReport
from .gui_look import LIGHT, Look, colours, set_main
from .gui_terminal import mono_font
from .signal import Capture

Qt, Signal = QtCore.Qt, QtCore.Signal
MAX_LABELS = 400
COLUMNS = ["Pin", "Activity", "Polarity", "Baud", "Measured", "Format", "Frames checked",
           "Framing err", "Parity err", "Text", "Confidence"]


def settings_text(rep: PinReport) -> str:
    return f"{rep.baud} baud, {rep.best.fmt}{', inverted' if rep.best.invert else ''}"


def confidence_colour(rep: PinReport, look: Look) -> str:
    return {"high": look.good, "medium": look.fair}.get(rep.confidence, look.bad)


def describe(rep: PinReport, look: Look) -> tuple[str, str]:
    """A title for this result, and what there is to say about it."""
    b = rep.best
    if not rep.active:
        return (f"No signal on GPIO {rep.pin}",
                f"{rep.note[:1].upper()}{rep.note[1:]}. Check in this order: is the device switched on, is its GND "
                f"connected, and is its TX (not its RX) on GPIO {rep.pin}? Then record again, and wait longer.")
    if b is None:
        return "No UART signal found", f"GPIO {rep.pin}: {rep.note}."
    if rep.note:
        return "Probably not a UART", f"GPIO {rep.pin}: {rep.note}. If it is one, then with {settings_text(rep)}."
    wrong = max(b.framing_err, b.parity_err)
    text = (f"<b style='color: {confidence_colour(rep, look)}'>{rep.confidence.capitalize()} confidence.</b> "
            f"{b.frames:,} characters checked, {f'{wrong:.1%} with errors' if wrong else 'no errors'}.")
    if rep.confidence != "high":
        text += " Record longer, or make the device print more, to be sure."
    return settings_text(rep), text


class DetectView(QtWidgets.QWidget):
    record_wanted = Signal()
    stop_wanted = Signal()
    terminal_wanted = Signal()          # with the settings of selected_report()
    load_wanted = Signal()
    save_wanted = Signal()

    def __init__(self):
        super().__init__()
        self.capture: Capture | None = None
        self.reports: list[PinReport] = []
        self.connected = False
        self.terminal_pin = 16          # the one the terminal reads
        self._until = 0.0               # when the wait for a signal is over
        self._doing = ""                # "recording", "working" or nothing
        self._stopping = False
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._tick)

        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(self._build_head())
        layout.addLayout(self._build_options())
        self.warning = QtWidgets.QLabel(
            "3.3 V logic only. Never connect the device's VCC. RS-232 signals (±12 V) need a level converter: "
            "they will damage the ESP32.")
        self.warning.setWordWrap(True)
        layout.addWidget(self.warning)
        self.steps = QtWidgets.QLabel()
        self.steps.setWordWrap(True)
        self.steps.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.steps, 1)
        self.result = self._build_result()
        layout.addWidget(self.result, 1)
        layout.addStretch(0)                    # keeps the rest at the top while there is no result to show
        self.look = LIGHT
        self.set_ready(False, False)
        self._recolour()

    # ------------------------------------------------------------------ UI
    def _build_head(self):
        """What is going on in big letters, and the button for what comes next."""
        self.title = QtWidgets.QLabel()
        font = self.title.font()
        font.setPointSizeF(font.pointSizeF() * 1.8)
        font.setBold(True)
        self.title.setFont(font)
        self.detail = QtWidgets.QLabel()
        for label in (self.title, self.detail):
            label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.countdown = QtWidgets.QProgressBar()
        self.countdown.setTextVisible(False)
        self.countdown.setMaximumHeight(8)
        self.countdown.setMinimumWidth(100)
        self.record_btn = QtWidgets.QPushButton("Start recording")
        self.record_btn.clicked.connect(self.record_wanted)
        self.stop_btn = QtWidgets.QPushButton("Stop")
        self.stop_btn.clicked.connect(self._stop)
        self.open_btn = QtWidgets.QPushButton("Open terminal")
        self.open_btn.setToolTip("Set the ESP32 to these settings and open the terminal")
        self.open_btn.clicked.connect(self.terminal_wanted)
        texts = QtWidgets.QVBoxLayout()
        for widget in (self.title, self.detail, self.countdown):
            texts.addWidget(widget)
        head = QtWidgets.QHBoxLayout()
        head.addLayout(texts, 1)
        for button in (self.record_btn, self.stop_btn, self.open_btn):
            button.setMinimumHeight(36)
            head.addWidget(button)
        return head

    def _build_options(self):
        self.pins_edit = QtWidgets.QLineEdit("16")
        self.pins_edit.setMaximumWidth(110)
        self.pins_edit.setToolTip("GPIOs to record, comma-separated (up to 7). Device TX normally goes to GPIO 16. "
                                  "Add other GPIOs to find which pin carries data.")
        self.rec_spin, self.wait_spin = QtWidgets.QDoubleSpinBox(), QtWidgets.QDoubleSpinBox()
        self.rec_spin.setRange(0.2, 30)
        self.rec_spin.setValue(3)
        self.rec_spin.setToolTip("How long to record, once the device starts sending")
        self.wait_spin.setRange(1, 120)
        self.wait_spin.setValue(20)
        self.wait_spin.setToolTip("How long to wait for the device to start sending")
        for spin in (self.rec_spin, self.wait_spin):
            spin.setDecimals(1)
            spin.setSuffix(" s")
        self.load_btn = QtWidgets.QPushButton("Open recording…")
        self.load_btn.clicked.connect(self.load_wanted)
        self.save_btn = QtWidgets.QPushButton("Save recording…")
        self.save_btn.clicked.connect(self.save_wanted)
        row = QtWidgets.QHBoxLayout()
        for text, widget in (("Pins:", self.pins_edit), ("Record:", self.rec_spin), ("Wait up to:", self.wait_spin)):
            row.addWidget(QtWidgets.QLabel(text))
            row.addWidget(widget)
        row.addStretch(1)
        row.addWidget(self.load_btn)
        row.addWidget(self.save_btn)
        return row

    def _build_result(self):
        box = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        self._pins = QtWidgets.QHBoxLayout()
        layout.addLayout(self._pins)

        split = QtWidgets.QSplitter(Qt.Orientation.Vertical)
        self.plot = pg.PlotWidget(background="w")
        self.plot.setLabel("bottom", "time", units="s")
        self.plot.showGrid(x=True, y=False, alpha=0.2)
        self.plot.setMouseEnabled(x=True, y=False)
        split.addWidget(self.plot)
        self.preview = QtWidgets.QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(mono_font())
        self.preview.setPlaceholderText("No text")
        split.addWidget(self.preview)
        self.plot.setMinimumHeight(90)
        self.preview.setMinimumHeight(48)
        split.setChildrenCollapsible(False)
        split.setSizes([300, 250])
        layout.addWidget(split, 1)

        self.more_btn = QtWidgets.QToolButton()
        self.more_btn.setText("Measurements and other candidates")
        self.more_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.more_btn.setAutoRaise(True)
        self.more_btn.setCheckable(True)
        self.more_btn.toggled.connect(self._unfold)
        layout.addWidget(self.more_btn)
        self.table = QtWidgets.QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        view = QtWidgets.QAbstractItemView
        self.table.setSelectionBehavior(view.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(view.SelectionMode.SingleSelection)
        self.table.setEditTriggers(view.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setMinimumHeight(70)         # it scrolls if the window is small
        self.table.itemSelectionChanged.connect(self._pin_chosen)
        layout.addWidget(self.table)
        self.alt_label = QtWidgets.QLabel()
        self.alt_label.setWordWrap(True)
        layout.addWidget(self.alt_label)
        self._unfold(False)
        return box

    def _unfold(self, on: bool):
        self.more_btn.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
        self.table.setVisible(on)
        self.alt_label.setVisible(on)

    # ------------------------------------------------- what the window calls
    def set_board(self, rx: int):
        """An ESP32 is connected. Its terminal reads this pin."""
        if self.pins_edit.text() == str(self.terminal_pin):
            self.pins_edit.setText(str(rx))
        self.terminal_pin = rx

    def set_ready(self, connected: bool, busy: bool):
        self.connected = connected
        self.record_btn.setEnabled(connected and not busy)
        for widget in (self.pins_edit, self.rec_spin, self.wait_spin, self.load_btn):
            widget.setEnabled(not busy)
        self.save_btn.setEnabled(self.capture is not None and not busy)
        self.stop_btn.setEnabled(self._doing == "recording" and not self._stopping)
        rep = self.selected_report()
        self.open_btn.setEnabled(connected and not busy and rep is not None and rep.best is not None)
        if not self._doing:
            self.rest()
        self._arrange()

    def options(self) -> dict:
        """The choices, for remembering them."""
        return {"pins": self.pins_edit.text(), "seconds": self.rec_spin.value(), "wait": self.wait_spin.value(),
                "measurements": self.more_btn.isChecked()}

    def set_options(self, pins: str, seconds: float, wait: float, measurements: bool):
        self.pins_edit.setText(pins)
        self.rec_spin.setValue(seconds)
        self.wait_spin.setValue(wait)
        self.more_btn.setChecked(measurements)

    def begin(self, pins: list[int], seconds: float, wait: float):
        """A recording starts."""
        self._doing, self._stopping = "recording", False
        self._until = time.monotonic() + wait
        self._listening = (f"Listening on GPIO {', '.join(map(str, pins))}.", f"Then it records for {seconds:g} s.")
        self.title.setText("Switch your device off and on now")
        self.countdown.setRange(0, round(wait * 1000))
        self.stop_btn.setEnabled(True)
        self._timer.start()
        self._tick()
        self._arrange()

    def working(self, text: str):
        """Something else is going on that takes a moment."""
        self._doing = "working"
        self._timer.stop()
        self.title.setText(text)
        self.detail.setText("")
        self.countdown.setRange(0, 0)
        self._arrange()

    def rest(self):
        """Nothing is going on: show the latest result, or how to begin."""
        self._doing = ""
        self._timer.stop()
        rep = self.selected_report()
        if rep:
            title, detail = describe(rep, self.look)
            if rep.best and self.connected and rep.pin != self.terminal_pin:
                detail += (f" Move the wire from GPIO {rep.pin} to GPIO {self.terminal_pin} for the terminal: "
                           "that's the pin it reads.")
            elif rep.best and not self.connected:
                detail += " Connect the ESP32 to open the terminal."
        else:
            title = "Find the settings of your device"
            detail = ("Record what it sends, and get its baud rate, format and polarity." if self.connected else
                      "Connect the ESP32 first, at the top. A saved recording opens without it.")
            steps = ("Connect GND of the device to GND of the ESP32.",
                     f"Connect TX of the device to GPIO {self.terminal_pin}. Leave its RX open for now: then nothing "
                     "can disturb the device.",
                     "Click <b>Start recording</b>.",
                     "Switch the device off and on, so that it prints something.")
            self.steps.setText(f"<ol>{''.join(f'<li style={chr(34)}margin-bottom: 10px{chr(34)}>{s}</li>' for s in steps)}</ol>")
        self.title.setText(title)
        self.detail.setText(detail)
        self.record_btn.setText("Record again" if self.capture else "Start recording")
        self._arrange()

    def show_results(self, capture: Capture, reports: list[PinReport]):
        self.capture, self.reports = capture, reports
        self.table.blockSignals(True)
        self._fill_table()
        # A note next to a result means it's probably not a UART (a clock, say).
        best_row = max(range(len(reports)), key=lambda i: (reports[i].best is not None, not reports[i].note,
                                                           -(reports[i].best.score if reports[i].best else 0)),
                       default=0)
        self.table.selectRow(best_row)
        self.table.blockSignals(False)
        self._build_pin_buttons()
        self._pin_chosen()

    def selected_report(self) -> PinReport | None:
        rows = self.table.selectionModel().selectedRows()
        return self.reports[rows[0].row()] if rows and rows[0].row() < len(self.reports) else None

    def pin_buttons(self) -> list:
        """One for each recorded pin, if there are several."""
        return [self._pins.itemAt(i).widget() for i in range(self._pins.count()) if self._pins.itemAt(i).widget()]

    # ------------------------------------------------------------- inside
    def _arrange(self):
        """Show what belongs to the present state."""
        recording, result = self._doing == "recording", self.capture is not None and not self._doing
        rep = self.selected_report()
        self.countdown.setVisible(bool(self._doing))
        self.stop_btn.setVisible(recording)
        self.record_btn.setVisible(not self._doing)
        self.open_btn.setVisible(result and rep is not None and rep.best is not None)
        self.steps.setVisible(self.capture is None and not self._doing)
        self.warning.setVisible(self.capture is None)
        self.result.setVisible(self.capture is not None)
        openable = result and self.open_btn.isEnabled()
        set_main(self.open_btn, openable)
        set_main(self.record_btn, not self._doing and not openable)
        set_main(self.stop_btn, recording)

    def changeEvent(self, event: QtCore.QEvent):
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.PaletteChange and hasattr(self, "look"):
            self._recolour()

    def _recolour(self):
        """Use the colours that go with the desktop's."""
        self.look, palette = colours(self), self.palette()
        self.warning.setStyleSheet(f"color: {self.look.fair};")
        self.plot.setBackground(palette.color(palette.ColorRole.Base))
        for name in ("bottom", "left"):
            axis = self.plot.getPlotItem().getAxis(name)
            axis.setPen(pg.mkPen(self.look.quiet))
            axis.setTextPen(pg.mkPen(palette.color(palette.ColorRole.Text)))
        if self.capture:
            self.table.blockSignals(True)
            self._fill_table()
            self.table.blockSignals(False)
            self.draw_waveform(self.selected_report())
        if self._doing:
            self._arrange()
        else:
            self.rest()

    def _tick(self):
        left = self._until - time.monotonic()
        if left > 0:
            listening, then = self._listening
            self.detail.setText(f"{listening} {math.ceil(left)} s left for the signal to start. {then}")
            self.countdown.setValue(round(left * 1000))
        else:                                   # the ESP32 doesn't say when a signal starts
            self.detail.setText("Receiving the recording…")
            self.countdown.setRange(0, 0)

    def _stop(self):
        self._timer.stop()
        self._stopping = True
        self.stop_btn.setEnabled(False)
        self.detail.setText("Stopping…")
        self.stop_wanted.emit()

    def _fill_table(self):
        self.table.setRowCount(len(self.reports))
        for row, rep in enumerate(self.reports):
            b = rep.best
            cells = [
                f"GPIO{rep.pin}",
                f"{rep.edges} edges" if rep.active else "none",
                ("inverted" if rep.invert else "normal") if rep.invert is not None else "",
                str(rep.baud or ""),
                f"{rep.baud_measured:.0f} ({rep.baud_error:+.1%})" if rep.baud_measured else "",
                str(b.fmt) if b else "",
                str(b.frames) if b else "",
                f"{b.framing_err:.1%}" if b else "",
                f"{b.parity_err:.1%}" if b else "",
                f"{b.printable:.0%}" if b else "",
                rep.confidence if b else (rep.note or ""),
            ]
            for col, text in enumerate(cells):
                item = QtWidgets.QTableWidgetItem(text)
                if col == 10 and b:
                    item.setForeground(pg.mkColor(confidence_colour(rep, self.look)))
                self.table.setItem(row, col, item)
        rows = sum(self.table.rowHeight(i) for i in range(len(self.reports)))
        self.table.setMaximumHeight(rows + self.table.horizontalHeader().sizeHint().height()
                                    + self.table.horizontalScrollBar().sizeHint().height() + 4)

    def _build_pin_buttons(self):
        while self._pins.count():
            widget = self._pins.takeAt(0).widget()
            if widget:
                widget.setParent(None)
        if len(self.reports) < 2:
            return
        chosen = self.selected_report()
        for row, rep in enumerate(self.reports):
            button = QtWidgets.QPushButton(f"GPIO {rep.pin}")
            button.setToolTip(rep.summary())
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setChecked(rep is chosen)
            button.clicked.connect(lambda _=False, row=row: self.table.selectRow(row))
            self._pins.addWidget(button)
        self._pins.addStretch(1)

    def _pin_chosen(self):
        rep = self.selected_report()
        self.draw_waveform(rep)
        if not rep:
            return
        if rep.best:
            others = ", ".join(f"{c.label} ({c.score:.2f})" for c in rep.candidates[1:5])
            self.alt_label.setText(f"Score {rep.best.score:.3f} (lower is better). Other candidates: {others}")
        else:
            self.alt_label.setText("")
        self.preview.setPlainText(rep.preview if rep.best else "")
        for button, r in zip(self.pin_buttons(), self.reports):
            button.setChecked(r is rep)
        self.set_ready(self.connected, bool(self._doing))

    def draw_waveform(self, selected: PinReport | None):
        self.plot.clear()
        if not self.capture:
            return
        n = len(self.capture.channels)
        ticks, traces = [], self.look.traces
        ink = self.palette().color(self.palette().ColorRole.Text)
        for i, ch in enumerate(self.capture.channels):
            base = (n - 1 - i) * 2.2
            t = np.asarray(ch.times)
            lv = np.asarray(ch.levels, dtype=float)
            x = np.concatenate(([0.0], np.repeat(t, 2), [max(ch.end, t[-1] if len(t) else 0.0)]))
            prev = np.concatenate(([ch.init], lv[:-1])) if len(lv) else np.array([])
            y = np.concatenate(([ch.init], np.ravel(np.column_stack((prev, lv))), [lv[-1] if len(lv) else ch.init]))
            pen = pg.mkPen(traces[i % len(traces)], width=1.5)
            item = self.plot.plot(x, y + base, pen=pen)
            item.setClipToView(True)
            item.setDownsampling(auto=True, method="peak")
            ticks.append((base + 0.5, f"GPIO{ch.pin}"))
            for r in ch.resyncs:                    # blind gaps
                self.plot.addItem(pg.InfiniteLine(pos=r, angle=90, pen=pg.mkPen(self.look.gap, style=Qt.PenStyle.DotLine)))

            rep = next((r for r in self.reports if r.pin == ch.pin), None)
            if rep is selected and rep and rep.best:
                b = rep.best
                T = 1.0 / rep.baud
                for f in decode(ch, rep.baud, b.fmt, b.invert)[:MAX_LABELS]:
                    v = f.value
                    txt = chr(v) if 32 <= v < 127 else {10: "\\n", 13: "\\r", 9: "\\t"}.get(v, f"{v:02x}")
                    color = ink if f.framing_ok and f.parity_ok else self.look.bad
                    ti = pg.TextItem(txt, color=color, anchor=(0.5, 1))
                    ti.setPos(f.t + b.fmt.bits * T / 2, base + 1.35)
                    self.plot.addItem(ti)
                # Zoom to the first ~40 characters so bits are visible.
                frames_t = ch.times[0] if ch.times else 0
                self.plot.setXRange(frames_t - 2 * T, frames_t + 40 * b.fmt.bits * T, padding=0)
        self.plot.getPlotItem().getAxis("left").setTicks([ticks, []])
        self.plot.setYRange(-0.3, (n - 1) * 2.2 + 1.9)
