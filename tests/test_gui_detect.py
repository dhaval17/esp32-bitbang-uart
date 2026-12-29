"""The Detect screen: recording, stopping, and what it says about the result."""
import time

import pytest

pytest.importorskip("pyqtgraph")

from conftest import spin, wait_until  # noqa: E402
from simboard import write_wave  # noqa: E402
from terminal_window import shown  # noqa: E402
from test_gui import TEXT, settle, type_line, warnings, window  # noqa: E402, F401
from uartkit import gui  # noqa: E402
from uartkit.signal import Capture, Channel, synthesize  # noqa: E402

CLOCK = Channel(4, 1, [i / 9600 for i in range(1, 4000)], [(i + 1) % 2 for i in range(1, 4000)], end=1)
SILENT = Channel(5, 1, [], [], end=1)


def recording(*channels):
    return Capture(240e6, [ch.pin for ch in channels], (1 << len(channels)) - 1, [], [], list(channels))


def show(w, *channels):
    """Show this recording's result. Returns the title and the text below it."""
    cap = recording(*channels)
    w.show_results(cap, gui.detect(cap))
    return w.detect_view.title.text(), w.detect_view.detail.text()


def seen(w, widget):
    return widget.isVisibleTo(w)


# ---- before a recording ----

def test_the_first_screen_says_what_to_do(app, window, board):
    w = window(board("-DBRIDGE_RX_PIN=4").port)
    v = w.detect_view
    assert "GND" in v.steps.text() and "GPIO 4" in v.steps.text()
    assert v.pins_edit.text() == "4"
    assert seen(w, v.steps) and v.record_btn.text() == "Start recording" and v.record_btn.isEnabled()
    assert not any(seen(w, x) for x in (v.plot, v.preview, v.table, v.open_btn, v.stop_btn, v.countdown))


def test_without_an_esp32_it_says_to_connect_one(app, window):
    w = window()
    assert not w.detect_view.record_btn.isEnabled() and "Connect the ESP32 first" in w.detect_view.detail.text()
    assert w.detect_view.load_btn.isEnabled()


# ---- while recording ----

def test_the_time_left_is_shown_while_it_waits(app, window, board):
    w = window(board(realtime=1).port)
    v = w.detect_view
    v.wait_spin.setValue(2)
    v.record_btn.click()
    spin(app, 0.3)
    assert "off and on" in v.title.text() and "2 s left" in v.detail.text() and "GPIO 16" in v.detail.text()
    assert seen(w, v.stop_btn) and seen(w, v.countdown) and not seen(w, v.record_btn)
    first = v.countdown.value()
    assert wait_until(app, lambda: "1 s left" in v.detail.text(), 2)
    assert 0 < v.countdown.value() < first
    settle(app, w)
    assert not seen(w, v.countdown) and not seen(w, v.stop_btn) and seen(w, v.record_btn)


def test_when_the_time_is_over_it_says_that_the_recording_arrives(app, window, board):
    w = window(board(realtime=1).port)
    w.detect_view.wait_spin.setValue(20)
    w.start_capture()
    spin(app, 0.2)
    w.detect_view._until = time.monotonic()
    assert wait_until(app, lambda: "Receiving" in w.detect_view.detail.text(), 1)
    w.detect_view.stop_btn.click()
    settle(app, w)


def test_stop_ends_a_recording_at_once(app, window, board, warnings):
    b = board(realtime=1)
    w = window(b.port)
    v = w.detect_view
    for _ in range(2):                      # the second one must not be stopped by the first Stop
        v.record_btn.click()
        spin(app, 0.7)
        assert w.busy()
        start = time.monotonic()
        v.stop_btn.click()
        assert not v.stop_btn.isEnabled()
        assert wait_until(app, lambda: not w.busy())
        assert time.monotonic() - start < 1.5
        assert seen(w, v.steps) and seen(w, v.record_btn) and "stopped" in w.statusBar().currentMessage()
    assert warnings == [] and v.capture is None
    w.tabs.setCurrentIndex(gui.TERMINAL_TAB)
    type_line(app, w, "ls")
    assert bytes(b.received) == b"ls\n"


def test_stop_at_the_very_end_does_not_stop_the_next_recording(app, window, board, tmp_path, monkeypatch):
    w = window(board(wave=write_wave(tmp_path / "w", {16: synthesize(TEXT, 57600)})).port)
    v, capture = w.detect_view, w.kit.capture

    def late(*a, **kw):
        cap = capture(*a, **kw)
        time.sleep(0.5)                     # it's over, but the window doesn't know yet
        return cap
    with monkeypatch.context() as m:
        m.setattr(w.kit, "capture", late)
        v.record_btn.click()
        spin(app, 0.1)
        assert wait_until(app, lambda: w.kit.mode == "control")
        spin(app, 0.3)
        v.stop_btn.click()
        settle(app, w)
    assert v.capture is None and seen(w, v.steps)
    v.record_btn.click()
    settle(app, w)
    assert v.capture is not None


def test_after_stop_the_earlier_result_is_there_again(app, window, board):
    w = window(board(realtime=1).port)
    v = w.detect_view
    before = show(w, synthesize(TEXT, 57600))
    v.record_btn.click()
    spin(app, 0.3)
    assert "57600" not in v.title.text() and not v.open_btn.isEnabled()
    v.stop_btn.click()
    settle(app, w)
    assert (v.title.text(), v.detail.text()) == before and v.open_btn.isEnabled()


# ---- the result ----

def test_from_the_recording_to_the_terminal(app, window, board, tmp_path):
    b = board(wave=write_wave(tmp_path / "w", {16: synthesize(TEXT, 57600, burst_gap=0.002)}))
    w = window(b.port)
    v = w.detect_view
    v.record_btn.click()
    settle(app, w)
    assert v.title.text() == "57600 baud, 8N1"
    assert "High confidence" in v.detail.text() and "no errors" in v.detail.text()
    assert f"{len(TEXT)} characters" in v.detail.text()
    assert v.title.font().pointSizeF() > 1.5 * v.detail.font().pointSizeF()
    assert seen(w, v.plot) and "U-Boot" in v.preview.toPlainText() and not seen(w, v.steps)
    assert v.record_btn.text() == "Record again"
    v.open_btn.click()
    settle(app, w)
    assert w.tabs.currentIndex() == gui.TERMINAL_TAB and w.kit.status() == "57600 8N1"
    assert "57600 8N1" in w.conn_label.text()


def test_an_inverted_signal_is_named(app, window):
    title, _ = show(window(), synthesize(TEXT, 9600, invert=True))
    assert title == "9600 baud, 8N1, inverted"


def test_errors_in_the_signal_are_counted(app, window, monkeypatch):
    w, cap = window(), recording(synthesize(TEXT, 57600))
    reports = gui.detect(cap)
    reports[0].best.framing_err, reports[0].confidence = 0.03, "medium"
    w.show_results(cap, reports)
    text = w.detect_view.detail.text()
    assert "Medium confidence" in text and "3.0% with errors" in text and "ecord longer" in text


def test_no_signal_says_what_to_check(app, window):
    w = window()
    title, detail = show(w, SILENT)
    assert title == "No signal on GPIO 5" and "GND" in detail and "TX" in detail
    assert not seen(w, w.detect_view.open_btn)


def test_a_clock_is_not_called_a_uart(app, window):
    title, detail = show(window(), CLOCK)
    assert title == "Probably not a UART" and "clock" in detail


def test_with_several_pins_each_result_can_be_chosen(app, window, board):
    w = window(board().port)
    v = w.detect_view
    title, _ = show(w, CLOCK, SILENT, synthesize(TEXT, 57600))
    assert title == "57600 baud, 8N1" and [b.text() for b in v.pin_buttons()] == ["GPIO 4", "GPIO 5", "GPIO 16"]
    assert [b.isChecked() for b in v.pin_buttons()] == [False, False, True]
    v.pin_buttons()[1].click()
    assert v.title.text() == "No signal on GPIO 5" and w.detect_view.selected_report().pin == 5
    show(w, synthesize(TEXT, 57600))
    assert not v.pin_buttons()                      # nothing to choose


def test_a_signal_on_another_pin_than_the_terminals(app, window, board, warnings):
    w = window(board().port)
    _, detail = show(w, synthesize(TEXT, 57600, pin=4))
    assert "Move the wire from GPIO 4 to GPIO 16" in detail
    w.detect_view.open_btn.click()
    settle(app, w)
    assert w.tabs.currentIndex() == gui.TERMINAL_TAB and "GPIO 16" in shown(w.terminal) and warnings == []


def test_the_table_is_folded_away(app, window):
    w = window()
    show(w, synthesize(TEXT, 57600))
    v = w.detect_view
    assert not seen(w, v.table)
    v.more_btn.click()
    assert seen(w, v.table) and seen(w, v.alt_label) and v.table.item(0, 3).text() == "57600"
    v.more_btn.click()
    assert not seen(w, v.table)


def test_a_saved_recording_opens_without_an_esp32(app, window, tmp_path, monkeypatch):
    path = str(tmp_path / "c.json")
    ch = synthesize(TEXT, 57600)
    Capture.from_records(1e6, [16], 1, [round(t * 1e6) for t in ch.times], ch.levels).save(path)
    monkeypatch.setattr(gui.QFileDialog, "getOpenFileName", staticmethod(lambda *a: (path, "")))
    w = window()
    w.detect_view.load_btn.click()
    settle(app, w)
    v = w.detect_view
    assert v.title.text() == "57600 baud, 8N1" and "Connect the ESP32" in v.detail.text()
    assert not v.open_btn.isEnabled() and v.save_btn.isEnabled()


def test_a_file_that_is_no_recording(app, window, tmp_path, monkeypatch, warnings):
    path = tmp_path / "c.json"
    path.write_text("{}")
    monkeypatch.setattr(gui.QFileDialog, "getOpenFileName", staticmethod(lambda *a: (str(path), "")))
    w = window()
    w.detect_view.load_btn.click()
    settle(app, w)
    assert len(warnings) == 1 and seen(w, w.detect_view.steps)


@pytest.mark.parametrize("text", ["abc", "", "1,2,3,4,5,6,7,8"])
def test_pins_that_make_no_sense_are_refused(app, window, board, warnings, text):
    w = window(board().port)
    w.detect_view.pins_edit.setText(text)
    w.detect_view.record_btn.click()
    assert len(warnings) == 1 and not w.busy()
