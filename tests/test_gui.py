"""The desktop app, driven offscreen against the real firmware (tests/sim)."""
import time

import pytest

pytest.importorskip("pyqtgraph")

from simboard import wait_for  # noqa: E402
from uartkit import gui  # noqa: E402
from uartkit.device import KitError  # noqa: E402
from uartkit.signal import Capture, Channel, synthesize  # noqa: E402

TEXT = b"U-Boot 1.1.3 (Jul 29 2015)\r\nBoard: Ralink APSoC DRAM: 64 MB\r\n" * 3


@pytest.fixture(scope="session")
def app():
    return gui.QApplication.instance() or gui.QApplication([])


@pytest.fixture
def warnings(monkeypatch):
    shown = []
    for kind in ("warning", "information"):
        monkeypatch.setattr(gui.QMessageBox, kind, staticmethod(lambda *a: shown.append(a[2])))
    return shown


@pytest.fixture
def window(app, warnings):
    windows = []

    def make(port=None, tab=gui.DETECT_TAB):
        w = gui.MainWindow(port)
        windows.append(w)
        w.show()
        w.tabs.setCurrentIndex(tab)
        if port:
            w.toggle_connect()
            settle(app, w)
            assert w.kit
        return w
    yield make
    for w in windows:
        w.close()


def spin(app, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.002)


def settle(app, w, timeout=10):
    """Run the app until no background task is left."""
    end = time.monotonic() + timeout
    spin(app, 0.05)
    while w.busy() and time.monotonic() < end:
        spin(app, 0.02)
    spin(app, 0.1)


def type_line(app, w, text):
    w.input.setText(text)
    w.send_line()
    spin(app, 0.1)


def test_connecting_while_the_esp32_is_still_starting(app, window, warnings, board):
    b = board(boot=0.7)                     # what is sent before that is lost
    w = window(b.port)
    assert "Connected: firmware v2.1" in w.conn_label.text() and warnings == []
    assert bytes(b.received) == b""


def test_disconnecting_from_the_terminal_sends_nothing_to_the_device(app, window, board):
    b = board()
    w = window(b.port, gui.TERMINAL_TAB)
    start = time.monotonic()
    w.toggle_connect()
    assert time.monotonic() - start < 0.5
    time.sleep(0.1)
    assert w.kit is None and bytes(b.received) == b""


def test_terminal_opened_during_a_capture_works_afterwards(app, window, board):
    b = board(realtime=1)
    w = window(b.port)
    w.wait_spin.setValue(1)
    w.start_capture()
    spin(app, 0.2)
    w.tabs.setCurrentIndex(gui.TERMINAL_TAB)
    settle(app, w)
    type_line(app, w, "reboot")
    assert bytes(b.received) == b"reboot\n"
    b.device_sends(b"rebooting")
    spin(app, 0.2)
    assert "rebooting" in w.term.toPlainText()


def test_a_line_that_could_not_be_sent_stays_in_the_box(app, window, board):
    w = window(board().port)                # Detect tab: the firmware is in control mode
    type_line(app, w, "reboot")
    assert w.input.text() == "reboot"


@pytest.mark.parametrize("baud", ["100", "6000000"])
def test_impossible_baud_is_refused_and_the_terminal_keeps_working(app, window, board, warnings, baud):
    b = board()
    w = window(b.port, gui.TERMINAL_TAB)
    w.baud_combo.setCurrentText(baud)
    w.apply_manual()
    settle(app, w)
    type_line(app, w, "ls")
    assert "300" in warnings[0] and bytes(b.received) == b"ls\n"


def test_terminal_survives_settings_the_firmware_rejects(app, window, board, warnings, monkeypatch):
    b = board()
    w = window(b.port, gui.TERMINAL_TAB)

    def reject(*a):
        raise KitError("bad UART settings")
    monkeypatch.setattr(w.kit, "set_uart", reject)
    w.apply_manual()
    settle(app, w)
    type_line(app, w, "ls")
    assert warnings == ["bad UART settings"] and bytes(b.received) == b"ls\n"


def test_a_task_started_by_a_finished_task_always_runs(app, window):
    w = window()
    ran = []
    for i in range(300):
        w.run_task(lambda: i, lambda r: w.run_task(lambda: r, ran.append, "second"), "first")
        end = time.monotonic() + 2
        while len(ran) <= i and time.monotonic() < end:
            app.processEvents()
        assert len(ran) == i + 1, f"round {i}: the second task was dropped"


def test_closing_during_a_capture_is_quick_and_frees_the_board(app, window, board, warnings):
    b = board(realtime=1)
    w = window(b.port)
    w.start_capture()
    spin(app, 0.3)
    start = time.monotonic()
    w.close()
    assert time.monotonic() - start < 1.5
    spin(app, 0.2)
    assert warnings == [] and bytes(b.received) == b""
    b2 = gui.Kit(b.port)                    # the port is free and the board answers at once
    b2.ser.write(b"typed\n")                # ... in bridge mode
    assert wait_for(lambda: bytes(b.received) == b"typed\n", 2)
    b2.close()


def test_log_with_unreadable_bytes_is_saved_whatever_the_system_encoding(app, window, tmp_path, monkeypatch):
    def windows_open(path, mode="r", encoding="cp1252", **kw):
        return open(path, mode, encoding=encoding, **kw)
    monkeypatch.setattr(gui, "open", windows_open, raising=False)
    monkeypatch.setattr(gui.QFileDialog, "getSaveFileName", staticmethod(lambda *a: (str(tmp_path / "t.log"), "")))
    w = window()
    w.append_term("boot \ufffd ok")
    w.save_log()
    assert (tmp_path / "t.log").read_text("utf-8") == "boot \ufffd ok"


def test_a_real_uart_is_preferred_to_a_clock(app, window):
    clock = Channel(4, 1, [i / 9600 for i in range(1, 4000)], [(i + 1) % 2 for i in range(1, 4000)], end=1)
    uart = synthesize(TEXT + bytes(range(128, 200)), 57600, burst_gap=0.002)
    cap = Capture(240e6, [4, 16], 3, [], [], [clock, uart])
    w = window()
    w.show_results(cap, gui.detect(cap))
    assert w.selected_report().pin == 16


def test_a_full_buffer_is_mentioned(app, window):
    cap = Capture.from_records(240e6, [16], 1, [0, 24_000_000], [0, 1], full=True)
    w = window()
    w.show_results(cap, gui.detect(cap))
    assert "buffer" in w.statusBar().currentMessage() and "0.10 s" in w.statusBar().currentMessage()
