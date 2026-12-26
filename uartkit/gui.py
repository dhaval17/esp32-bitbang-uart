"""UART Kit desktop app.

    python3 -m uartkit gui [PORT]

1. Detect: record raw edges on one or more pins, then work out baud rate,
   polarity and frame format, with the waveform and decoded text shown.
2. Terminal: read and write the device through the ESP32 with those settings.

Needs a Qt binding (PyQt6, PySide6 or PyQt5), pyqtgraph and numpy
(pip install -r requirements.txt).
"""
from __future__ import annotations

import os
import re
import sys

import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtGui, QtWidgets   # works with PyQt6, PySide6 or PyQt5

Qt, QThread, QTimer = QtCore.Qt, QtCore.QThread, QtCore.QTimer
QFont, QFontDatabase, QTextCursor = QtGui.QFont, QtGui.QFontDatabase, QtGui.QTextCursor
(QAbstractItemView, QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QGroupBox,
 QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
 QProgressBar, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout,
 QWidget) = (getattr(QtWidgets, n) for n in (
    "QAbstractItemView", "QApplication", "QCheckBox", "QComboBox", "QDoubleSpinBox", "QFileDialog",
    "QGroupBox", "QHBoxLayout", "QHeaderView", "QLabel", "QLineEdit", "QMainWindow", "QMessageBox",
    "QPlainTextEdit", "QProgressBar", "QPushButton", "QSplitter", "QTableWidget", "QTableWidgetItem",
    "QTabWidget", "QVBoxLayout", "QWidget"))

from .decode import FrameFormat, decode
from .detect import STANDARD_BAUDS, PinReport, detect
from .device import Kit, list_ports
from .port import PC_BAUD
from .signal import Capture

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
DETECT_TAB, TERMINAL_TAB = 0, 1
TRACE_COLORS = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd", "#ff7f0e", "#17becf", "#8c564b"]
MAX_LABELS = 400
MIN_BAUD, MAX_BAUD = 300, 5000000      # what the firmware accepts


class Task(QThread):
    """Runs a blocking function off the GUI thread. When `finished` is emitted,
    either `result` or `error` is set."""

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self.fn = fn
        self.result = None
        self.error: str | None = None

    def run(self):
        try:
            self.result = self.fn()
        except Exception as e:                       # shown to the user
            self.error = str(e) or e.__class__.__name__


def mono_font() -> QFont:
    f = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    f.setPointSize(10)
    return f


class MainWindow(QMainWindow):
    def __init__(self, port: str | None = None):
        super().__init__()
        self.setWindowTitle("UART Kit")
        self.kit: Kit | None = None
        self.capture: Capture | None = None
        self.reports: list[PinReport] = []
        self.task: Task | None = None
        self.rx_count = 0
        self.tx_count = 0

        central = QWidget()
        root = QVBoxLayout(central)
        root.addLayout(self._build_connection_bar())
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_detect_tab(), "1. Detect")
        self.tabs.addTab(self._build_terminal_tab(), "2. Terminal")
        self.tabs.currentChanged.connect(self.on_tab_changed)
        root.addWidget(self.tabs)
        self.setCentralWidget(central)

        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(30)
        self.poll_timer.timeout.connect(self.poll)

        self.refresh_ports(select=port)
        self.update_enabled()
        self.statusBar().showMessage("Not connected. Choose the ESP32's port and click Connect.")

    # ------------------------------------------------------------------ UI
    def _build_connection_bar(self):
        bar = QHBoxLayout()
        bar.addWidget(QLabel("ESP32 port:"))
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(320)
        bar.addWidget(self.port_combo)
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.clicked.connect(lambda: self.refresh_ports())
        bar.addWidget(self.refresh_btn)
        self.connect_btn = QPushButton("Connect")
        self.connect_btn.clicked.connect(self.toggle_connect)
        bar.addWidget(self.connect_btn)
        self.conn_label = QLabel("")
        bar.addWidget(self.conn_label, 1)
        return bar

    def _build_detect_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)

        warn = QLabel("3.3 V logic only. Never connect the device's VCC. RS-232 signals (±12 V) "
                      "need a level converter: they will damage the ESP32.")
        warn.setStyleSheet("color: #9a5b00;")
        warn.setWordWrap(True)
        lay.addWidget(warn)

        row = QHBoxLayout()
        row.addWidget(QLabel("Pins:"))
        self.pins_edit = QLineEdit("16")
        self.pins_edit.setMaximumWidth(120)
        self.pins_edit.setToolTip("GPIOs to record, comma-separated (up to 7). Device TX normally "
                                  "goes to GPIO 16. Add other GPIOs to find which pin carries data.")
        row.addWidget(self.pins_edit)
        row.addWidget(QLabel("Record for (s):"))
        self.rec_spin = QDoubleSpinBox()
        self.rec_spin.setRange(0.2, 30)
        self.rec_spin.setValue(3)
        row.addWidget(self.rec_spin)
        row.addWidget(QLabel("Wait for signal up to (s):"))
        self.wait_spin = QDoubleSpinBox()
        self.wait_spin.setRange(1, 120)
        self.wait_spin.setValue(20)
        row.addWidget(self.wait_spin)
        self.capture_btn = QPushButton("Capture && detect")
        self.capture_btn.setDefault(True)
        self.capture_btn.clicked.connect(self.start_capture)
        row.addWidget(self.capture_btn)
        self.load_btn = QPushButton("Load capture…")
        self.load_btn.clicked.connect(self.load_capture)
        row.addWidget(self.load_btn)
        self.save_btn = QPushButton("Save capture…")
        self.save_btn.clicked.connect(self.save_capture)
        row.addWidget(self.save_btn)
        row.addStretch(1)
        lay.addLayout(row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setVisible(False)
        lay.addWidget(self.progress)

        split = QSplitter(Qt.Orientation.Vertical)
        self.plot = pg.PlotWidget(background="w")
        self.plot.setLabel("bottom", "time", units="s")
        self.plot.showGrid(x=True, y=False, alpha=0.2)
        self.plot.setMouseEnabled(x=True, y=False)
        split.addWidget(self.plot)

        self.table = QTableWidget(0, 11)
        self.table.setHorizontalHeaderLabels(
            ["Pin", "Activity", "Polarity", "Baud", "Measured", "Format", "Frames checked",
             "Framing err", "Parity err", "Text", "Confidence"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self.on_pin_selected)
        split.addWidget(self.table)

        prev_box = QGroupBox("Decoded text (selected pin, best settings)")
        pl = QVBoxLayout(prev_box)
        self.alt_label = QLabel("")
        self.alt_label.setWordWrap(True)
        pl.addWidget(self.alt_label)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setFont(mono_font())
        pl.addWidget(self.preview)
        split.addWidget(prev_box)
        split.setSizes([300, 150, 250])
        lay.addWidget(split, 1)

        bottom = QHBoxLayout()
        self.result_label = QLabel("Click “Capture & detect”, then power-cycle the device "
                                   "(or make it print something).")
        bottom.addWidget(self.result_label, 1)
        self.apply_btn = QPushButton("Use these settings → Terminal")
        self.apply_btn.clicked.connect(self.apply_detected)
        bottom.addWidget(self.apply_btn)
        lay.addLayout(bottom)
        return w

    def _build_terminal_tab(self):
        w = QWidget()
        lay = QVBoxLayout(w)

        row = QHBoxLayout()
        row.addWidget(QLabel("Baud:"))
        self.baud_combo = QComboBox()
        self.baud_combo.setEditable(True)
        for b in STANDARD_BAUDS:
            self.baud_combo.addItem(str(b))
        self.baud_combo.setCurrentText("115200")
        row.addWidget(self.baud_combo)
        row.addWidget(QLabel("Data:"))
        self.data_combo = QComboBox()
        self.data_combo.addItems(["8", "7", "6", "5"])
        row.addWidget(self.data_combo)
        row.addWidget(QLabel("Parity:"))
        self.parity_combo = QComboBox()
        self.parity_combo.addItems(["N", "E", "O"])
        row.addWidget(self.parity_combo)
        row.addWidget(QLabel("Stop:"))
        self.stop_combo = QComboBox()
        self.stop_combo.addItems(["1", "2"])
        row.addWidget(self.stop_combo)
        self.invert_check = QCheckBox("Inverted")
        row.addWidget(self.invert_check)
        self.uart_apply_btn = QPushButton("Apply")
        self.uart_apply_btn.clicked.connect(self.apply_manual)
        row.addWidget(self.uart_apply_btn)
        row.addStretch(1)
        self.hex_check = QCheckBox("Hex view")
        row.addWidget(self.hex_check)
        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(lambda: self.term.clear())
        row.addWidget(clear_btn)
        save_btn = QPushButton("Save log…")
        save_btn.clicked.connect(self.save_log)
        row.addWidget(save_btn)
        lay.addLayout(row)

        self.term = QPlainTextEdit()
        self.term.setReadOnly(True)
        self.term.setFont(mono_font())
        self.term.setMaximumBlockCount(50000)
        self.term.setStyleSheet("QPlainTextEdit { background: #111; color: #ddd; }")
        lay.addWidget(self.term, 1)

        inp = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setFont(mono_font())
        self.input.setPlaceholderText("Type a command and press Enter")
        self.input.returnPressed.connect(self.send_line)
        inp.addWidget(self.input, 1)
        inp.addWidget(QLabel("Line end:"))
        self.eol_combo = QComboBox()
        self.eol_combo.addItems(["LF", "CR", "CRLF", "none"])
        inp.addWidget(self.eol_combo)
        self.send_btn = QPushButton("Send")
        self.send_btn.clicked.connect(self.send_line)
        inp.addWidget(self.send_btn)
        self.ctrlc_btn = QPushButton("Ctrl+C")
        self.ctrlc_btn.setToolTip("Send Ctrl+C (interrupt) to the device")
        self.ctrlc_btn.clicked.connect(lambda: self.send_bytes(b"\x03"))
        inp.addWidget(self.ctrlc_btn)
        lay.addLayout(inp)
        return w

    # ------------------------------------------------------------ helpers
    def busy(self) -> bool:
        return self.task is not None

    def run_task(self, fn, on_done, message: str, show_progress=False):
        if self.busy():
            return
        self.statusBar().showMessage(message)
        self.progress.setVisible(show_progress)
        task = self.task = Task(fn, self)

        def finished():
            task.wait()
            task.deleteLater()
            if self.task is not task:           # the window was closed meanwhile
                return
            self.task = None                    # from here on, the next task can start
            self.progress.setVisible(False)
            if task.error is None:
                on_done(task.result)
                self.sync_mode()
            else:
                self.statusBar().showMessage(f"Error: {task.error}")
                QMessageBox.warning(self, "UART Kit", task.error)
                if self.kit and self.kit.mode != "unknown":     # else it isn't answering: don't insist
                    self.sync_mode()
            self.update_enabled()

        task.finished.connect(finished)
        task.start()
        self.update_enabled()

    def update_enabled(self):
        connected = self.kit is not None
        busy = self.busy()
        self.connect_btn.setText("Disconnect" if connected else "Connect")
        self.connect_btn.setEnabled(not busy)
        self.port_combo.setEnabled(not connected and not busy)
        self.refresh_btn.setEnabled(not connected and not busy)
        self.capture_btn.setEnabled(connected and not busy)
        self.load_btn.setEnabled(not busy)
        self.save_btn.setEnabled(self.capture is not None and not busy)
        best = self.selected_report()
        self.apply_btn.setEnabled(connected and not busy and best is not None and best.best is not None)
        for wdg in (self.uart_apply_btn, self.send_btn, self.ctrlc_btn, self.input):
            wdg.setEnabled(connected and not busy)

    def refresh_ports(self, select: str | None = None):
        current = select or self.port_combo.currentData()
        self.port_combo.clear()
        for dev, desc in list_ports():
            self.port_combo.addItem(f"{dev}  —  {desc}" if desc else dev, dev)
        if current:
            i = self.port_combo.findData(current)
            if i >= 0:
                self.port_combo.setCurrentIndex(i)
            elif select:
                self.port_combo.addItem(select, select)
                self.port_combo.setCurrentIndex(self.port_combo.count() - 1)

    # -------------------------------------------------------- connection
    def toggle_connect(self):
        if self.kit:
            self.disconnect_kit()
            return
        port = self.port_combo.currentData()
        if not port:
            QMessageBox.information(self, "UART Kit", "No serial port found. Plug in the ESP32 and click Refresh.")
            return

        def work():
            kit = Kit(port)
            try:
                info = kit.enter_control()
                return kit, info, kit.status()
            except Exception:
                kit.close()
                raise

        def done(res):
            self.kit, info, status = res
            self.conn_label.setText(f"Connected: firmware v{info.get('uartkit', '?')}, "
                                    f"device TX → GPIO{info.get('rx', '?')}, device RX ← GPIO{info.get('tx', '?')}")
            self.set_terminal_fields(status)
            self.statusBar().showMessage(f"Connected to {port}. Device UART: {status}")

        self.run_task(work, done, f"Connecting to {port}…")

    def disconnect_kit(self):
        self.poll_timer.stop()
        kit, self.kit = self.kit, None
        if kit:
            kit.release()
        self.conn_label.setText("")
        self.statusBar().showMessage("Disconnected.")
        self.update_enabled()

    def closeEvent(self, event):
        if self.task is not None:
            self.hide()                         # stopping can take a moment
            task, self.task = self.task, None
            if self.kit:
                self.kit.cancel()
            task.wait()                         # two threads must not use the port at once
        self.disconnect_kit()
        super().closeEvent(event)

    # --------------------------------------------------------------- modes
    def on_tab_changed(self, idx):
        self.sync_mode()

    def sync_mode(self):
        """Put the firmware in the mode the open tab needs. While a task is
        running this does nothing; it is called again when the task ends."""
        if not self.kit or self.busy():
            return
        if self.tabs.currentIndex() == TERMINAL_TAB:
            self.go_bridge()
        else:
            self.go_control()

    def go_bridge(self):
        if self.kit.mode == "bridge":
            self.poll_timer.start()
            return
        self.run_task(self.kit.bridge,
                      lambda _: self.statusBar().showMessage(f"Terminal: device UART {self.terminal_settings_text()}"),
                      "Switching to terminal…")

    def go_control(self):
        self.poll_timer.stop()
        if self.kit.mode == "control":
            return
        self.run_task(self.kit.enter_control, lambda _: self.statusBar().showMessage("Ready to capture."),
                      "Switching to capture mode…")

    # ------------------------------------------------------------- detect
    def start_capture(self):
        try:
            pins = [int(p) for p in self.pins_edit.text().replace(" ", "").split(",") if p]
        except ValueError:
            QMessageBox.warning(self, "UART Kit", "Pins must be GPIO numbers separated by commas, e.g. 16 or 16,4,5")
            return
        if not pins or len(pins) > 7:
            QMessageBox.warning(self, "UART Kit", "Give 1 to 7 pins.")
            return
        rec_ms = int(self.rec_spin.value() * 1000)
        wait_ms = int(self.wait_spin.value() * 1000)
        kit = self.kit
        self.poll_timer.stop()

        def work():
            if kit.mode != "control":
                kit.enter_control()
            cap = kit.capture(pins, ms=rec_ms, wait_ms=wait_ms)
            return cap, detect(cap)

        self.run_task(work, lambda res: self.show_results(*res),
                      f"Waiting up to {self.wait_spin.value():g} s for a signal on GPIO "
                      f"{', '.join(map(str, pins))}: power-cycle the device or make it print now…",
                      show_progress=True)

    def load_capture(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load capture", "", "UART kit captures (*.json);;All files (*)")
        if not path:
            return

        def work():
            cap = Capture.load(path)
            return cap, detect(cap)

        self.run_task(work, lambda res: self.show_results(*res), f"Loading {path}…")

    def save_capture(self):
        if not self.capture:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save capture", "capture.json", "UART kit captures (*.json)")
        if path:
            self.capture.save(path)
            self.statusBar().showMessage(f"Saved {path}")

    def show_results(self, cap: Capture, reports: list[PinReport]):
        self.capture, self.reports = cap, reports
        self.table.setRowCount(len(reports))
        for row, rep in enumerate(reports):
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
                item = QTableWidgetItem(text)
                if col == 10 and b:
                    item.setForeground(pg.mkColor({"high": "#1a7f37", "medium": "#9a6700"}.get(rep.confidence, "#cf222e")))
                self.table.setItem(row, col, item)
        # A note next to a result means it's probably not a UART (a clock, say).
        best_row = max(range(len(reports)), key=lambda i: (reports[i].best is not None, not reports[i].note,
                                                           -(reports[i].best.score if reports[i].best else 0)),
                       default=0)
        self.table.selectRow(best_row)
        n = len(cap.ts)
        self.statusBar().showMessage(f"Captured {n} edges over {cap.duration:.2f} s on pins {cap.pins}"
                                     + (f", {cap.gaps} blind gaps" if cap.gaps else "")
                                     + (". Recording stopped there because its buffer was full." if cap.full else ""))
        self.on_pin_selected()
        self.update_enabled()

    def selected_report(self) -> PinReport | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows or rows[0].row() >= len(self.reports):
            return None
        return self.reports[rows[0].row()]

    def on_pin_selected(self):
        rep = self.selected_report()
        self.draw_waveform(rep)
        if not rep:
            return
        if rep.best:
            b = rep.best
            self.result_label.setText(
                f"<b>GPIO{rep.pin}: {rep.baud} baud, {b.fmt}, "
                f"{'inverted' if b.invert else 'normal'} polarity</b> — confidence {rep.confidence}"
                f"{': ' + rep.note if rep.note else ''}")
            alts = ", ".join(f"{c.label} ({c.score:.2f})" for c in rep.candidates[1:5])
            self.alt_label.setText(f"Score {b.score:.3f} (lower is better). Runners-up: {alts}")
            self.preview.setPlainText(rep.preview)
        else:
            self.result_label.setText(f"GPIO{rep.pin}: {rep.note or 'no UART signal found'}")
            self.alt_label.setText("")
            self.preview.setPlainText("")
        self.update_enabled()

    def draw_waveform(self, selected: PinReport | None):
        self.plot.clear()
        if not self.capture:
            return
        n = len(self.capture.channels)
        ticks = []
        for i, ch in enumerate(self.capture.channels):
            base = (n - 1 - i) * 2.2
            t = np.asarray(ch.times)
            lv = np.asarray(ch.levels, dtype=float)
            x = np.concatenate(([0.0], np.repeat(t, 2), [max(ch.end, t[-1] if len(t) else 0.0)]))
            prev = np.concatenate(([ch.init], lv[:-1])) if len(lv) else np.array([])
            y = np.concatenate(([ch.init], np.ravel(np.column_stack((prev, lv))), [lv[-1] if len(lv) else ch.init]))
            pen = pg.mkPen(TRACE_COLORS[i % len(TRACE_COLORS)], width=1.5)
            item = self.plot.plot(x, y + base, pen=pen)
            item.setClipToView(True)
            item.setDownsampling(auto=True, method="peak")
            ticks.append((base + 0.5, f"GPIO{ch.pin}"))
            for r in ch.resyncs:                    # blind gaps
                self.plot.addItem(pg.InfiniteLine(pos=r, angle=90, pen=pg.mkPen("#bbbbbb", style=Qt.PenStyle.DotLine)))

            rep = next((r for r in self.reports if r.pin == ch.pin), None)
            if rep is selected and rep and rep.best:
                b = rep.best
                T = 1.0 / rep.baud
                for f in decode(ch, rep.baud, b.fmt, b.invert)[:MAX_LABELS]:
                    v = f.value
                    txt = chr(v) if 32 <= v < 127 else {10: "\\n", 13: "\\r", 9: "\\t"}.get(v, f"{v:02x}")
                    color = "#000000" if f.framing_ok and f.parity_ok else "#cf222e"
                    ti = pg.TextItem(txt, color=color, anchor=(0.5, 1))
                    ti.setPos(f.t + b.fmt.bits * T / 2, base + 1.35)
                    self.plot.addItem(ti)
                # Zoom to the first ~40 characters so bits are visible.
                frames_t = ch.times[0] if ch.times else 0
                self.plot.setXRange(frames_t - 2 * T, frames_t + 40 * b.fmt.bits * T, padding=0)
        self.plot.getPlotItem().getAxis("left").setTicks([ticks, []])
        self.plot.setYRange(-0.3, (n - 1) * 2.2 + 1.9)

    def apply_detected(self):
        rep = self.selected_report()
        if not rep or not rep.best or not self.kit:
            return
        b = rep.best
        if rep.pin != int(self.kit.info.get("rx", 16)):
            QMessageBox.information(
                self, "UART Kit",
                f"The signal is on GPIO{rep.pin}, but the terminal reads GPIO{self.kit.info.get('rx', 16)}.\n"
                f"Move that wire to GPIO{self.kit.info.get('rx', 16)}, then apply again.")
        self.baud_combo.setCurrentText(str(rep.baud))
        self.data_combo.setCurrentText(str(b.fmt.data))
        self.parity_combo.setCurrentText(b.fmt.parity)
        self.stop_combo.setCurrentText(str(b.fmt.stop))
        self.invert_check.setChecked(b.invert)
        self.apply_uart(then_terminal=True)

    # ------------------------------------------------------------ terminal
    def terminal_settings_text(self) -> str:
        return (f"{self.baud_combo.currentText()} {self.data_combo.currentText()}"
                f"{self.parity_combo.currentText()}{self.stop_combo.currentText()}"
                f"{' inverted' if self.invert_check.isChecked() else ''}")

    def set_terminal_fields(self, status: str):
        # status like "57600 8N1" or "9600 7E1 inverted"
        parts = status.split()
        if len(parts) >= 2 and len(parts[1]) == 3:
            self.baud_combo.setCurrentText(parts[0])
            self.data_combo.setCurrentText(parts[1][0])
            self.parity_combo.setCurrentText(parts[1][1])
            self.stop_combo.setCurrentText(parts[1][2])
            self.invert_check.setChecked("inverted" in parts)

    def apply_manual(self):
        self.apply_uart(then_terminal=True)

    def apply_uart(self, then_terminal: bool):
        try:
            baud = int(self.baud_combo.currentText())
        except ValueError:
            QMessageBox.warning(self, "UART Kit", "Baud must be a number.")
            return
        if not MIN_BAUD <= baud <= MAX_BAUD:
            QMessageBox.warning(self, "UART Kit", f"Baud must be between {MIN_BAUD} and {MAX_BAUD}.")
            return
        data, parity = int(self.data_combo.currentText()), self.parity_combo.currentText()
        stop, invert = int(self.stop_combo.currentText()), self.invert_check.isChecked()
        kit = self.kit
        self.poll_timer.stop()

        def work():
            if kit.mode != "control":
                kit.enter_control()
            result = kit.set_uart(baud, data, parity, stop, invert)
            kit.bridge()
            return result

        def done(result):
            self.term_note(f"device UART set to {result}")
            if baud > PC_BAUD:
                self.term_note(f"this is faster than the ESP32's USB link ({PC_BAUD}): long output will have holes")
            self.statusBar().showMessage(f"Terminal: device UART {result}")
            if then_terminal and self.tabs.currentIndex() != TERMINAL_TAB:
                self.tabs.blockSignals(True)
                self.tabs.setCurrentIndex(TERMINAL_TAB)
                self.tabs.blockSignals(False)
            self.input.setFocus()

        self.run_task(work, done, "Applying UART settings…")

    def term_note(self, text: str):
        self.append_term(f"\n[uart kit] {text}\n")

    def append_term(self, text: str):
        bar = self.term.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 4
        cur = self.term.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        cur.insertText(text)
        if at_bottom:
            bar.setValue(bar.maximum())

    def poll(self):
        if not self.kit or self.busy() or self.kit.mode != "bridge":
            return
        try:
            data = self.kit.read_available()
            self.kit.pump()                     # the rest of a long send
        except Exception as e:
            self.poll_timer.stop()
            self.statusBar().showMessage(f"Serial port error: {e}")
            return
        if not data:
            return
        self.rx_count += len(data)
        if self.hex_check.isChecked():
            text = " ".join(f"{b:02x}" for b in data).replace("0a", "0a\n") + " "
        else:
            text = ANSI.sub("", data.decode("utf-8", "replace")).replace("\r", "")
        self.append_term(text)

    def send_bytes(self, data: bytes) -> bool:
        if not self.kit or self.busy() or self.kit.mode != "bridge":
            self.statusBar().showMessage("Not sent: the terminal isn't connected to the device right now.")
            return False
        try:
            self.kit.write(data)
        except Exception as e:
            self.statusBar().showMessage(f"Not sent: {e}")
            return False
        self.tx_count += len(data)
        return True

    def send_line(self):
        eol = {"LF": b"\n", "CR": b"\r", "CRLF": b"\r\n", "none": b""}[self.eol_combo.currentText()]
        if self.send_bytes(self.input.text().encode() + eol):
            self.input.clear()

    def save_log(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save terminal log", "terminal.log", "Text (*.log *.txt)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.term.toPlainText())
            self.statusBar().showMessage(f"Saved {path}")


def app_icon() -> QtGui.QIcon:
    """The app icon, at every size drawn by tools/make_icon.py."""
    icon = QtGui.QIcon()
    for s in (16, 24, 32, 48, 64, 128, 256, 512):
        path = os.path.join(ASSETS, f"icon-{s}.png")
        if os.path.exists(path):
            icon.addFile(path, QtCore.QSize(s, s))
    return icon


def main(port: str | None = None) -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("UART Kit")
    # On Wayland the dock looks up the icon by this name in uartkit.desktop
    # (tools/install_desktop_entry.sh); elsewhere the window icon is used.
    app.setDesktopFileName("uartkit")
    app.setWindowIcon(app_icon())
    pg.setConfigOptions(antialias=False)
    w = MainWindow(port)
    w.resize(1280, 860)
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else None))
