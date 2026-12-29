"""The desktop app, driven offscreen against the real firmware (tests/sim)."""
import time

import pytest

pytest.importorskip("pyqtgraph")

from conftest import spin, wait_until  # noqa: E402
from simboard import wait_for  # noqa: E402
from terminal_window import CTRL, SHIFT, QTest, press, shown  # noqa: E402
from uartkit import gui, gui_terminal  # noqa: E402
from uartkit.device import KitError  # noqa: E402
from uartkit.signal import Capture, Channel, synthesize  # noqa: E402

TEXT = b"U-Boot 1.1.3 (Jul 29 2015)\r\nBoard: Ralink APSoC DRAM: 64 MB\r\n" * 3


@pytest.fixture
def warnings(monkeypatch):
    shown = []
    for kind in ("warning", "information"):
        monkeypatch.setattr(gui.QMessageBox, kind, staticmethod(lambda *a: shown.append(a[2])))
    return shown


@pytest.fixture
def window(app, warnings, tmp_path, monkeypatch):
    windows = []
    path = str(tmp_path / "settings.ini")           # not the user's own
    monkeypatch.setattr(gui, "settings_store",
                        lambda: gui.QtCore.QSettings(path, gui.QtCore.QSettings.Format.IniFormat), raising=False)

    def make(port=None, tab=gui.DETECT_TAB):
        w = gui.MainWindow(port)
        windows.append(w)
        w.show()
        if tab is not None:
            w.tabs.setCurrentIndex(tab)
        if port:
            w.toggle_connect()
            settle(app, w)
            assert w.kit
        return w
    yield make
    for w in windows:
        w.close()


def settle(app, w, timeout=10):
    """Run the app until no background task is left."""
    end = time.monotonic() + timeout
    spin(app, 0.05)
    while w.busy() and time.monotonic() < end:
        spin(app, 0.02)
    spin(app, 0.1)


def type_line(app, w, text):
    QTest.keyClicks(w.terminal.text, text)
    press(w.terminal, "Return")
    spin(app, 0.1)


def test_connecting_while_the_esp32_is_still_starting(app, window, warnings, board):
    b = board(boot=0.7)                     # what is sent before that is lost
    w = window(b.port)
    assert "Connected: 115200 8N1, firmware v2.1" in w.conn_label.text() and warnings == []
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
    w.detect_view.wait_spin.setValue(1)
    w.start_capture()
    spin(app, 0.2)
    w.tabs.setCurrentIndex(gui.TERMINAL_TAB)
    settle(app, w)
    type_line(app, w, "reboot")
    assert bytes(b.received) == b"reboot\n"
    b.device_sends(b"rebooting")
    spin(app, 0.2)
    assert "rebooting" in shown(w.terminal)


# ---- typing in the terminal ----

def test_every_key_goes_to_the_device_at_once(app, window, board):
    b = board()
    w = window(b.port, gui.TERMINAL_TAB)
    press(w.terminal, "4")                  # stops U-Boot: one key, without Enter
    assert wait_until(app, lambda: bytes(b.received) == b"4")
    QTest.keyClicks(w.terminal.text, "ls")
    for name in ("Tab", "Up", "Backspace"):
        press(w.terminal, name)
    assert wait_until(app, lambda: bytes(b.received) == b"4ls\t\x1b[A\x7f")
    assert shown(w.terminal) == ""          # the device does the echo


def test_what_the_device_sends_is_shown(app, window, board):
    b = board()
    w = window(b.port, gui.TERMINAL_TAB)
    b.device_sends(b"# lx\b \b\x1b[1;32ms\x1b[0m\r\nbin\r\n# ")
    assert wait_until(app, lambda: shown(w.terminal) == "# ls\nbin\n# ")


@pytest.mark.parametrize("recording", [True, False])
def test_typing_that_cannot_be_sent_is_reported(app, window, board, recording):
    b = board(realtime=1)
    w = window(b.port if recording else None)
    if recording:
        w.start_capture()
        spin(app, 0.3)
    type_line(app, w, "reboot")
    assert "Not sent" in w.statusBar().currentMessage() and bytes(b.received) == b""


def test_the_keys_go_to_the_terminal_when_it_opens(app, window, board):
    b = board()
    w = window(b.port)
    w.tabs.tabBar().setFocus()
    w.tabs.setCurrentIndex(gui.TERMINAL_TAB)
    settle(app, w)
    assert w.focusWidget() is w.terminal.text
    w.uart_apply_btn.setFocus()
    w.apply_manual()
    settle(app, w)
    assert w.focusWidget() is w.terminal.text
    w.toggle_connect()
    w.connect_btn.setFocus()
    w.toggle_connect()
    settle(app, w)
    assert w.focusWidget() is w.terminal.text


def test_f6_goes_to_the_settings_and_back(app, window, board):
    b = board()                             # Tab belongs to the device
    w = window(b.port, gui.TERMINAL_TAB)
    w.activateWindow()
    press(w.terminal, "F6")
    assert w.focusWidget() in (w.baud_combo, w.baud_combo.lineEdit())
    QTest.keyClick(w.focusWidget(), gui.Qt.Key.Key_F6)
    assert w.focusWidget() is w.terminal.text and bytes(b.received) == b""


@pytest.mark.parametrize("stop", ["ctrl+c", "disconnect"])
def test_a_long_paste_can_be_stopped(app, window, board, stop):
    b = board()
    w = window(b.port, gui.TERMINAL_TAB)
    app.clipboard().setText("x" * 20_000)
    press(w.terminal, "V", CTRL | SHIFT)
    spin(app, 0.1)
    assert w.terminal.sending.isVisibleTo(w) and "characters left" in w.terminal.sending.text()
    assert 10 < len(b.received) < 500       # with a gap between the characters, see PacedWriter
    if stop == "ctrl+c":
        press(w.terminal, "c", CTRL)
        assert wait_until(app, lambda: b.received.endswith(b"\x03"))
    else:
        w.toggle_connect()
    n = len(b.received)
    spin(app, 0.3)
    assert not w.terminal.sending.isVisibleTo(w)
    assert len(b.received) < 1000 and (stop == "disconnect" or len(b.received) == n)


def test_the_text_is_not_drawn_again_for_every_pasted_character(app, window, board, monkeypatch):
    b, reads = board(), []                  # it made pasting five times slower on a real board
    w = window(b.port, gui.TERMINAL_TAB)
    read = w.kit.read_available
    monkeypatch.setattr(w.kit, "read_available", lambda: reads.append(1) or read())
    app.clipboard().setText("x" * 200)
    press(w.terminal, "V", CTRL | SHIFT)
    assert wait_until(app, lambda: len(b.received) == 200)
    assert len(reads) < 100


def test_a_paste_goes_on_after_a_recording(app, window, board):
    b = board()
    w = window(b.port, gui.TERMINAL_TAB)
    w.detect_view.wait_spin.setValue(1)
    app.clipboard().setText("x" * 500)
    press(w.terminal, "V", CTRL | SHIFT)
    w.tabs.setCurrentIndex(gui.DETECT_TAB)
    w.start_capture()
    assert w.busy() and len(b.received) < 200
    assert wait_until(app, lambda: bytes(b.received) == b"x" * 500, 10)


def test_a_long_paste_arrives_completely(app, window, board):
    b, text = board(), "".join(f"line {i}\n" for i in range(50))
    w = window(b.port, gui.TERMINAL_TAB)
    app.clipboard().setText(text)
    press(w.terminal, "V", CTRL | SHIFT)
    assert wait_until(app, lambda: len(b.received) >= len(text), 10)
    spin(app, 0.1)
    assert bytes(b.received).decode() == text and not w.terminal.sending.isVisibleTo(w)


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
    monkeypatch.setattr(gui_terminal, "open", windows_open, raising=False)
    monkeypatch.setattr(gui.QFileDialog, "getSaveFileName", staticmethod(lambda *a: (str(tmp_path / "t.log"), "")))
    w = window()
    w.terminal.append(b"boot \xff ok")
    w.terminal.set_options(times=False)
    w.terminal.save_wanted.emit()
    assert (tmp_path / "t.log").read_text("utf-8") == "boot \ufffd ok"


def test_a_log_that_cannot_be_saved_is_reported(app, window, warnings, tmp_path, monkeypatch):
    missing = str(tmp_path / "missing" / "t.log")
    monkeypatch.setattr(gui.QFileDialog, "getSaveFileName", staticmethod(lambda *a: (missing, "")))
    window().save_log()
    assert len(warnings) == 1 and "missing" in warnings[0]


def test_a_real_uart_is_preferred_to_a_clock(app, window):
    clock = Channel(4, 1, [i / 9600 for i in range(1, 4000)], [(i + 1) % 2 for i in range(1, 4000)], end=1)
    uart = synthesize(TEXT + bytes(range(128, 200)), 57600, burst_gap=0.002)
    cap = Capture(240e6, [4, 16], 3, [], [], [clock, uart])
    w = window()
    w.show_results(cap, gui.detect(cap))
    assert w.detect_view.selected_report().pin == 16


def test_a_full_buffer_is_mentioned(app, window):
    cap = Capture.from_records(240e6, [16], 1, [0, 24_000_000], [0, 1], full=True)
    w = window()
    w.show_results(cap, gui.detect(cap))
    assert "buffer" in w.statusBar().currentMessage() and "0.10 s" in w.statusBar().currentMessage()
