"""UART Kit desktop app.

    python3 -m uartkit gui [PORT]

1. Detect: record raw edges on one or more pins, then work out baud rate,
   polarity and frame format, with the waveform and decoded text shown.
2. Terminal: read and write the device through the ESP32 with those settings.

Needs a Qt binding (PyQt6, PySide6 or PyQt5), pyqtgraph and numpy
(pip install -r requirements.txt).
"""
from __future__ import annotations

import json
import os
import sys
import time

import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtGui, QtWidgets   # works with PyQt6, PySide6 or PyQt5

Qt, QThread, QTimer = QtCore.Qt, QtCore.QThread, QtCore.QTimer
(QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
 QPushButton, QTabWidget, QVBoxLayout, QWidget) = (getattr(QtWidgets, n) for n in (
    "QApplication", "QCheckBox", "QComboBox", "QFileDialog", "QHBoxLayout", "QLabel", "QMainWindow",
    "QMessageBox", "QPushButton", "QTabWidget", "QVBoxLayout", "QWidget"))

from .detect import STANDARD_BAUDS, PinReport, detect
from .device import Kit, Port, find_again, in_control, usb_ports
from .gui_detect import DetectView
from .gui_look import colours, set_main
from .gui_terminal import TerminalView
from .port import PC_BAUD, PORT_ERRORS
from .signal import Capture

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
DETECT_TAB, TERMINAL_TAB = 0, 1
MIN_BAUD, MAX_BAUD = 300, 5000000      # what the firmware accepts
LOOK_MS = 500               # look for ports
GIVE_UP_AFTER = 30.0        # s. An ESP32 that is back but can't be used for so long has another problem


def settings_store() -> QtCore.QSettings:
    """Where the window's size and the choices in it are kept, on this PC only."""
    return QtCore.QSettings("uartkit", "uartkit")


class Task(QThread):
    """Runs a blocking function off the GUI thread. When `finished` is emitted,
    either `result` or `error` is set."""

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self.fn = fn
        self.result = None
        self.error: Exception | None = None

    def run(self):
        try:
            self.result = self.fn()
        except Exception as e:                       # shown to the user
            self.error = e


def reason(e: Exception) -> str:
    return str(e) or e.__class__.__name__


class MainWindow(QMainWindow):
    def __init__(self, port: str | None = None):
        super().__init__()
        self.setWindowTitle("UART Kit")
        self.kit: Kit | None = None             # only while connected
        self.ports: list[Port] = []             # what can be chosen
        self.given = port                       # on the command line: may be another kind of port
        self.port: Port | None = None           # the latest one we connected to
        self.settings = ""                      # of the device's UART, e.g. "57600 8N1"
        self.connecting = False
        self.lost = False                       # self.port was unplugged or stopped answering: get it back
        self.left = False                       # ... and was gone from the list since then
        self.back_since: float | None = None    # ... and has been there again since then
        self.stopped = False                    # the latest recording, by the user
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
        self.send_timer = QTimer(self)          # for text that can't be sent at once
        self.send_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.send_timer.setInterval(1)
        self.send_timer.timeout.connect(self.send_more)

        self.preferred = os.path.realpath(port) if port else ""     # the port to choose, when it's there
        self.restore()
        self.look_timer = QTimer(self)
        self.look_timer.setInterval(LOOK_MS)
        self.look_timer.timeout.connect(self.look)
        self.look_timer.start()
        self.look()
        self.update_enabled()
        self.statusBar().showMessage("Choose the ESP32's port and click Connect.")

    # -------------------------------------------------------- what is remembered
    def restore(self):
        """Size and choices as they were the last time."""
        self.resize(QtCore.QSize(1280, 860).boundedTo(QApplication.primaryScreen().availableSize()))
        store = settings_store()
        geometry = store.value("geometry")
        if isinstance(geometry, QtCore.QByteArray):
            self.restoreGeometry(geometry)
        try:
            saved = json.loads(store.value("window"))
        except (TypeError, ValueError):         # the first time, or damaged
            return
        if not isinstance(saved, dict):
            return
        for name, use in (("port", lambda port: setattr(self, "preferred", self.preferred or str(port))),
                          ("tab", lambda tab: self.tabs.setCurrentIndex(tab)),
                          ("detect", lambda options: self.detect_view.set_options(**options)),
                          ("terminal", lambda options: self.terminal.set_options(**options))):
            try:
                use(saved[name])
            except (KeyError, TypeError, ValueError):       # from another version
                pass

    def remember(self):
        store = settings_store()
        store.setValue("geometry", self.saveGeometry())
        store.setValue("window", json.dumps({
            "port": self.port_combo.currentData() or self.preferred, "tab": self.tabs.currentIndex(),
            "detect": self.detect_view.options(), "terminal": self.terminal.options()}))

    # ------------------------------------------------------------------ UI
    def _build_connection_bar(self):
        bar = QHBoxLayout()
        bar.addWidget(QLabel("ESP32 port:"))
        self.port_combo = QComboBox()
        self.port_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.port_combo.setMinimumContentsLength(16)        # long names are cut off in a small window
        self.port_combo.setMaximumWidth(420)
        bar.addWidget(self.port_combo, 1)
        self.connect_btn = QPushButton("Connect")
        self.connect_btn.clicked.connect(self.toggle_connect)
        bar.addWidget(self.connect_btn)
        self.conn_label = QLabel("")
        self.conn_label.setWordWrap(True)
        self.conn_label.setMinimumWidth(200)
        bar.addWidget(self.conn_label, 1)
        return bar

    def _build_detect_tab(self):
        self.detect_view = DetectView()
        self.detect_view.record_wanted.connect(self.start_capture)
        self.detect_view.stop_wanted.connect(self.stop_capture)
        self.detect_view.terminal_wanted.connect(self.apply_detected)
        self.detect_view.load_wanted.connect(self.load_capture)
        self.detect_view.save_wanted.connect(self.save_capture)
        return self.detect_view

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
        lay.addLayout(row)

        self.terminal = TerminalView()
        self.terminal.typed.connect(self.send_bytes)
        self.terminal.interrupted.connect(self.interrupt)
        self.terminal.save_wanted.connect(self.save_log)
        lay.addWidget(self.terminal, 1)
        # Tab goes to the device, so this is the way out of the terminal with the keyboard.
        f6 = QtGui.QShortcut(QtGui.QKeySequence("F6"), w)
        f6.activated.connect(self.leave_or_enter_terminal)
        return w

    # ------------------------------------------------------------ helpers
    def busy(self) -> bool:
        return self.task is not None

    def run_task(self, fn, on_done, message: str, on_error=None) -> bool:
        """Run fn() in the background, then on_done(result) or on_error(exception).
        False: something else is running, so this doesn't."""
        if self.busy():
            return False
        self.statusBar().showMessage(message)
        task = self.task = Task(fn, self)

        def finished():
            task.wait()
            task.deleteLater()
            if self.task is not task:           # the window was closed meanwhile
                return
            self.task = None                    # from here on, the next task can start
            self.detect_view.rest()
            if task.error is None:
                on_done(task.result)
            else:
                (on_error or self.show_error)(task.error)
            self.update_enabled()

        task.finished.connect(finished)
        task.start()
        self.update_enabled()
        return True

    def control_task(self, work, on_done, message: str, on_error=None) -> bool:
        """Run work() in the background, with the firmware in control mode. Afterwards the terminal goes on."""
        self.poll()                             # entering control mode throws away what is waiting
        kit = self.kit
        if not kit:
            return False

        def failed(e):
            if kit.mode == "bridge":
                (on_error or self.show_error)(e)
            else:
                self.lose(unplugged=isinstance(e, PORT_ERRORS))
        return self.run_task(lambda: in_control(kit, work), on_done, message, failed)

    def show_error(self, e: Exception):
        self.statusBar().showMessage(f"Error: {reason(e)}")
        QMessageBox.warning(self, "UART Kit", reason(e))

    def update_enabled(self):
        connected = self.kit is not None
        busy = self.busy()
        self.connect_btn.setText("Disconnect" if connected else "Cancel" if self.lost else "Connect")
        self.connect_btn.setEnabled(self.lost or not busy and (connected or bool(self.ports)))
        self.port_combo.setEnabled(not connected and not busy and not self.lost)
        self.show_connection()
        self.detect_view.set_ready(connected, busy)
        self.uart_apply_btn.setEnabled(connected and not busy)

    # -------------------------------------------------------- connection
    def look(self):
        """See which ports there are, unless one is in use. If ours was lost, connect again when it's back."""
        if self.kit or self.busy():
            return
        try:
            ports = usb_ports()
        except Exception:                       # pyserial trips over a port that goes away just then
            return
        if self.given and not any(os.path.realpath(p.device) == os.path.realpath(self.given) for p in ports):
            if sys.platform == "win32" or os.path.exists(self.given):
                ports.append(Port(self.given))
        self.list_ports(ports)
        if self.lost:
            port, now = find_again(self.port, ports), time.monotonic()
            if port is None:
                self.left, self.back_since = True, None
            elif self.back_since is None:       # the system may not have set its permissions yet
                self.back_since = now
            else:
                self.connect_to(port)
        self.update_enabled()

    def list_ports(self, ports: list[Port]):
        if ports == self.ports:
            return
        chosen = self.port_combo.currentData() or self.preferred
        self.ports = ports
        self.port_combo.clear()
        for p in ports:
            self.port_combo.addItem(f"{p.device}  —  {p.name}" if p.name else p.device, p.device)
        self.port_combo.setCurrentIndex(max(0, self.port_combo.findData(chosen)))

    def show_connection(self):
        """Say how things stand, next to the button."""
        look = colours(self)
        dot = look.quiet
        if self.kit:
            dot = look.good
            text = f"Connected: {self.settings}, firmware v{self.kit.info.get('uartkit', '?')}"
        elif self.lost and self.back_since is None and self.left:
            dot = look.bad
            text = "ESP32 unplugged. Plug it back in to go on."
        elif self.lost:
            dot = look.fair
            text = "The ESP32 is back. Connecting…" if self.left else "The ESP32 stopped answering. Trying again…"
        elif self.connecting:
            dot = look.fair
            text = "Connecting…"
        else:
            text = "Not connected" if self.ports else "Plug in your ESP32 with a USB cable."
        self.conn_label.setText(f"<span style='color: {dot}'>●</span> {text}")
        set_main(self.connect_btn, not self.kit and not self.lost)

    def toggle_connect(self):
        if self.kit:
            self.disconnect_kit()
        elif self.lost:                         # don't wait for it any longer
            self.lost = False
            self.statusBar().showMessage("Disconnected.")
            self.update_enabled()
        else:
            port = next((p for p in self.ports if p.device == self.port_combo.currentData()), None)
            if port:
                self.connect_to(port)

    def connect_to(self, port: Port):
        again = self.lost
        self.connecting = True

        def work():
            kit = Kit(port.device, gentle=True)
            try:
                kit.enter_control()
                settings = kit.status()
                kit.bridge()
                return kit, settings
            except Exception:
                kit.release()
                raise

        def done(res):
            self.connecting = False
            kit, settings = res
            if again and not self.lost:         # cancelled meanwhile
                kit.release()
                return
            self.kit, self.port, self.settings, self.lost = kit, port, settings, False
            self.port_combo.setCurrentIndex(self.port_combo.findData(port.device))
            self.conn_label.setToolTip(f"Device TX → GPIO{kit.info.get('rx', '?')}, "
                                       f"device RX ← GPIO{kit.info.get('tx', '?')}")
            self.set_terminal_fields(settings)
            self.detect_view.set_board(int(kit.info.get("rx", 16)))
            self.poll_timer.start()
            self.statusBar().showMessage(f"Connected to {port.device}. Device UART: {settings}")
            if again:
                self.terminal.note(f"connected again, device UART {settings}")
            elif self.tabs.currentIndex() == TERMINAL_TAB:
                self.terminal.setFocus()

        def failed(e):
            self.connecting = False
            if not again:
                self.update_enabled()
                self.show_error(e)
            if not self.lost:
                return
            self.conn_label.setToolTip(reason(e))
            if time.monotonic() - self.back_since > GIVE_UP_AFTER:
                self.lost = False
                self.statusBar().showMessage(f"Could not connect again: {reason(e)}")

        self.run_task(work, done, f"Connecting to {port.device}…", on_error=failed)

    def lose(self, unplugged: bool):
        """The ESP32 is gone. Wait for it to come back."""
        self.poll_timer.stop()
        kit, self.kit = self.kit, None
        kit.close()                             # at once, or it gets another name when it comes back
        self.lost, self.left, self.back_since = True, unplugged, None
        self.conn_label.setToolTip("")
        self.terminal.set_unsent(0)
        self.terminal.note("ESP32 unplugged" if unplugged else "the ESP32 stopped answering")
        self.statusBar().showMessage("The connection to the ESP32 is lost. It comes back by itself.")
        self.update_enabled()

    def disconnect_kit(self):
        self.poll_timer.stop()
        kit, self.kit = self.kit, None
        if kit:
            kit.release()
        self.terminal.set_unsent(0)
        self.conn_label.setToolTip("")
        self.statusBar().showMessage("Disconnected.")
        self.update_enabled()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.PaletteChange and hasattr(self, "look_timer"):
            self.show_connection()

    def closeEvent(self, event):
        self.remember()
        self.look_timer.stop()
        if self.task is not None:
            self.hide()                         # stopping can take a moment
            task, self.task = self.task, None
            if self.kit:
                self.kit.cancel()
            task.wait()                         # two threads must not use the port at once
            if self.connecting and task.result:
                task.result[0].release()
        self.disconnect_kit()
        super().closeEvent(event)

    def on_tab_changed(self, idx):
        if idx == TERMINAL_TAB:
            self.terminal.setFocus()

    # ------------------------------------------------------------- detect
    def start_capture(self):
        view, kit = self.detect_view, self.kit
        try:
            pins = [int(p) for p in view.pins_edit.text().replace(" ", "").split(",") if p]
        except ValueError:
            QMessageBox.warning(self, "UART Kit", "Pins must be GPIO numbers separated by commas, e.g. 16 or 16,4,5")
            return
        if not pins or len(pins) > 7:
            QMessageBox.warning(self, "UART Kit", "Give 1 to 7 pins.")
            return
        seconds, wait = view.rec_spin.value(), view.wait_spin.value()
        self.stopped = False
        kit.forget_cancel()

        def done(cap):
            self.terminal.note("output during the recording isn't shown here")
            if self.stopped:
                self.statusBar().showMessage("Recording stopped.")
            else:
                self.work_out(lambda: cap)

        def failed(e):
            if self.stopped:
                done(None)
            else:
                self.show_error(e)

        if self.control_task(lambda: kit.capture(pins, ms=int(seconds * 1000), wait_ms=int(wait * 1000)),
                             done, "Recording…", failed):
            view.begin(pins, seconds, wait)

    def stop_capture(self):
        self.stopped = True
        if self.kit:
            self.kit.cancel()

    def work_out(self, get_capture):
        """Find the settings in a recording, and show them."""
        def work():
            cap = get_capture()
            return cap, detect(cap)

        if self.run_task(work, lambda res: self.show_results(*res), "Working out the settings…"):
            self.detect_view.working("Working out the settings…")

    def load_capture(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open recording", "", "UART kit recordings (*.json);;All files (*)")
        if path:
            self.work_out(lambda: Capture.load(path))

    def save_capture(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save recording", "capture.json", "UART kit recordings (*.json)")
        if not path:
            return
        try:
            self.detect_view.capture.save(path)
        except OSError as e:
            QMessageBox.warning(self, "UART Kit", f"The recording wasn't saved: {e}")
        else:
            self.statusBar().showMessage(f"Saved {path}")

    def show_results(self, cap: Capture, reports: list[PinReport]):
        self.detect_view.show_results(cap, reports)
        self.statusBar().showMessage(f"Recorded {len(cap.ts)} edges over {cap.duration:.2f} s on pins {cap.pins}"
                                     + (f", {cap.gaps} blind gaps" if cap.gaps else "")
                                     + (". Recording stopped there because its buffer was full." if cap.full else ""))
        self.update_enabled()

    def apply_detected(self):
        rep = self.detect_view.selected_report()
        if not rep or not rep.best or not self.kit:
            return
        b = rep.best
        if rep.pin != int(self.kit.info.get("rx", 16)):
            self.terminal.note(f"the signal was on GPIO {rep.pin}, but the terminal reads "
                               f"GPIO {self.kit.info.get('rx', 16)}: move the wire there")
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

        def done(result):
            self.settings = result
            self.terminal.note(f"device UART set to {result}")
            if baud > PC_BAUD:
                self.terminal.note(f"this is faster than the ESP32's USB link ({PC_BAUD}): long output will have holes")
            self.statusBar().showMessage(f"Terminal: device UART {result}")
            if then_terminal and self.tabs.currentIndex() != TERMINAL_TAB:
                self.tabs.blockSignals(True)
                self.tabs.setCurrentIndex(TERMINAL_TAB)
                self.tabs.blockSignals(False)
            self.terminal.setFocus()

        self.control_task(lambda: kit.set_uart(baud, data, parity, stop, invert), done, "Applying UART settings…")

    def poll(self):
        if not self.kit or self.busy() or self.kit.mode != "bridge":
            return
        try:
            data = self.kit.read_available()
        except PORT_ERRORS:
            self.lose(unplugged=True)
            return
        self.show_unsent()
        if data:
            self.rx_count += len(data)
            self.terminal.append(data)

    def show_unsent(self):
        n = self.kit.unsent
        self.terminal.set_unsent(n if n > 50 else 0)        # not for the few bytes of an arrow key
        if n and not self.send_timer.isActive():
            self.send_timer.start()

    def send_more(self):
        """Send the next byte of a paste. poll() starts this again if it stopped too early."""
        try:
            more = self.kit and not self.busy() and self.kit.mode == "bridge" and self.kit.pump()
        except Exception:                       # unplugged: poll() says so
            more = False
        if not more:
            self.send_timer.stop()

    def send_bytes(self, data: bytes) -> bool:
        if not self.kit or self.busy() or self.kit.mode != "bridge":
            self.statusBar().showMessage("Not sent: the ESP32 is busy. Try again in a moment." if self.kit
                                         else "Not sent: the ESP32 isn't connected.")
            return False
        try:
            self.kit.write(data)
            self.show_unsent()
        except PORT_ERRORS:
            self.lose(unplugged=True)
            self.statusBar().showMessage("Not sent: the ESP32 isn't connected.")
            return False
        self.tx_count += len(data)
        return True

    def interrupt(self):
        """Ctrl+C: also stops a long paste."""
        if self.kit and not self.busy():
            self.kit.drop_unsent()
        self.send_bytes(b"\x03")

    def leave_or_enter_terminal(self):
        if self.focusWidget() is self.terminal.text:
            self.baud_combo.setFocus()
        else:
            self.terminal.setFocus()

    def save_log(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save terminal log", "terminal.log", "Text (*.log *.txt)")
        if not path:
            return
        try:
            self.terminal.save(path)
        except OSError as e:
            QMessageBox.warning(self, "UART Kit", f"The log wasn't saved: {e}")
        else:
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
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else None))
