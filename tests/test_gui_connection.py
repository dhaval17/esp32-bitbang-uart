"""What the window shows about the ESP32's connection: finding it, unplugging it, connecting again."""
from types import SimpleNamespace

import pytest

pytest.importorskip("pyqtgraph")

from conftest import spin, wait_until  # noqa: E402
from terminal_window import CTRL, SHIFT, press, shown  # noqa: E402
from test_gui import settle, type_line, warnings, window  # noqa: E402, F401
from uartkit import device, gui  # noqa: E402
from uartkit.device import KitError, Port, find_again, usb_ports  # noqa: E402
from uartkit.port import open_port  # noqa: E402
from usb_ports import CH340, CP2102, OTHER_SOCKET, SOCKET, usb  # noqa: E402, F401

ESP = Port("/dev/ttyUSB0", "CP2102", CP2102, SOCKET)


# ---- which ports there are ----

def test_only_usb_ports_are_listed_and_likely_ones_first(monkeypatch):
    def port(name, description, vid=None):
        return SimpleNamespace(device=name, description=description, vid=vid, pid=1, serial_number=None, location=None)
    monkeypatch.setattr(device.serial.tools.list_ports, "comports", lambda: [
        port("/dev/ttyS0", "n/a"), port("/dev/ttyACM0", "Modem", 5),
        port("/dev/ttyUSB1", "CP2102 Bridge - CP2102 Bridge", 6), port("/dev/ttyS1", "ttyS1")])
    assert usb_ports() == [Port("/dev/ttyUSB1", "CP2102 Bridge", (6, 1, ""), None),
                           Port("/dev/ttyACM0", "Modem", (5, 1, ""), None)]


@pytest.mark.parametrize("port,same", [
    (Port("/dev/ttyUSB1", "CP2102", CP2102, SOCKET), True),         # the usual case: another name
    (Port("/dev/ttyUSB0", "CP2102", CP2102, OTHER_SOCKET), True),   # another socket
    (Port("/dev/ttyUSB1", "CP2102", CP2102, OTHER_SOCKET), False),  # many boards have the serial number 0001
    (Port("/dev/ttyUSB0", "CH340", CH340, SOCKET), False)])
def test_the_same_esp32_is_recognised(port, same):
    assert find_again(ESP, [port]) == (port if same else None)


def test_the_port_list_follows_what_is_plugged_in(app, window, usb):
    w = window()
    assert w.port_combo.count() == 0 and not w.connect_btn.isEnabled() and "Plug" in w.conn_label.text()
    a = usb.plug()
    assert wait_until(app, lambda: w.port_combo.currentData() == a.device)
    assert w.connect_btn.isEnabled() and "Not connected" in w.conn_label.text()
    usb.plug("ttyACM0", CH340, OTHER_SOCKET)
    assert wait_until(app, lambda: w.port_combo.count() == 2)
    assert w.port_combo.currentData() == a.device           # what was chosen stays
    usb.unplug(a)
    assert wait_until(app, lambda: w.port_combo.count() == 1)


def test_an_open_port_list_is_left_alone(app, window, usb, monkeypatch):
    usb.plug()
    w = window()
    cleared = []
    monkeypatch.setattr(w.port_combo, "clear", lambda: cleared.append(1))
    spin(app, 0.3)
    assert cleared == []


def test_a_port_from_the_command_line_can_be_of_another_kind(app, window, usb, board):
    usb.plug()
    b = board()
    w = window(b.port)                      # connects
    assert w.port_combo.currentData() == b.port and w.port_combo.count() == 2
    w.toggle_connect()
    spin(app, 0.2)
    assert w.port_combo.currentData() == b.port and w.port_combo.count() == 2


# ---- unplugging ----

def connected(app, window, port, tab=gui.TERMINAL_TAB):
    w = window(port.device, tab)
    assert "Connected: 115200 8N1" in w.conn_label.text()
    return w


@pytest.mark.parametrize("tab", [gui.TERMINAL_TAB, gui.DETECT_TAB])
def test_it_connects_again_after_unplugging(app, window, usb, warnings, tab):
    old = usb.plug()
    w = connected(app, window, old, tab)
    usb.plugged[old].device_sends(b"before\r\n")
    assert wait_until(app, lambda: "before" in shown(w.terminal))
    usb.unplug(old)
    assert wait_until(app, lambda: "unplugged" in w.conn_label.text(), 1)
    assert w.kit is None and w.connect_btn.text() == "Cancel" and "unplugged" in shown(w.terminal)
    spin(app, 0.3)
    new = usb.plug("ttyUSB1", boot=0.5)
    assert wait_until(app, lambda: "Connected" in w.conn_label.text(), 5)
    usb.plugged[new].device_sends(b"after\r\n")
    assert wait_until(app, lambda: "after" in shown(w.terminal))
    assert "before" in shown(w.terminal) and warnings == [] and w.tabs.currentIndex() == tab
    assert w.port_combo.currentData() == new.device and bytes(usb.plugged[new].received) == b""


def test_the_rest_of_a_paste_is_forgotten_when_it_is_unplugged(app, window, usb):
    port = usb.plug()
    w = connected(app, window, port)
    app.clipboard().setText("x" * 5000)
    press(w.terminal, "V", CTRL | SHIFT)
    spin(app, 0.1)
    usb.unplug(port)
    assert wait_until(app, lambda: "unplugged" in w.conn_label.text())
    assert not w.terminal.sending.isVisibleTo(w)
    type_line(app, w, "ls")
    assert "Not sent" in w.statusBar().currentMessage()
    port = usb.plug()
    assert wait_until(app, lambda: w.kit)
    spin(app, 0.2)
    assert bytes(usb.plugged[port].received) == b""


def test_unplugging_during_a_recording(app, window, usb, warnings):
    port = usb.plug(realtime=1)
    w = connected(app, window, port, gui.DETECT_TAB)
    w.start_capture()
    spin(app, 0.4)
    usb.unplug(port)
    assert wait_until(app, lambda: "unplugged" in w.conn_label.text())
    usb.plug()
    assert wait_until(app, lambda: w.kit and not w.busy())
    assert warnings == [] and w.detect_view.record_btn.isEnabled()


def test_waiting_for_it_can_be_cancelled(app, window, usb):
    port = usb.plug()
    w = connected(app, window, port)
    usb.unplug(port)
    assert wait_until(app, lambda: "unplugged" in w.conn_label.text())
    w.connect_btn.click()
    assert "unplugged" not in w.conn_label.text()
    usb.plug()
    spin(app, 0.8)
    assert w.kit is None and w.connect_btn.text() == "Connect" and w.connect_btn.isEnabled()


def test_cancelling_while_it_connects_again(app, window, usb):
    port = usb.plug()
    w = connected(app, window, port)
    usb.unplug(port)
    assert wait_until(app, lambda: w.lost)
    port = usb.plug(boot=0.7)
    assert wait_until(app, w.busy)
    assert w.connect_btn.isEnabled()
    w.connect_btn.click()
    settle(app, w)
    assert w.kit is None and not w.lost
    open_port(port.device).close()          # it's free


def test_another_esp32_is_not_taken_for_the_unplugged_one(app, window, usb):
    port = usb.plug()
    w = connected(app, window, port)
    usb.unplug(port)
    assert wait_until(app, lambda: "unplugged" in w.conn_label.text())
    usb.plug("ttyUSB1", CP2102, OTHER_SOCKET)
    spin(app, 0.8)
    assert w.kit is None and "unplugged" in w.conn_label.text()


def test_it_waits_for_another_program_that_took_the_port_first(app, window, usb, warnings):
    port = usb.plug()                       # some systems look at new ports to see if they are modems
    w = connected(app, window, port)
    usb.unplug(port)
    assert wait_until(app, lambda: w.lost)
    port = usb.plug()
    other = open_port(port.device)
    spin(app, 0.8)
    assert w.kit is None and "in use" in w.conn_label.toolTip()
    other.close()
    assert wait_until(app, lambda: w.kit) and warnings == []


def test_it_gives_up_on_one_that_never_answers(app, window, usb, warnings, monkeypatch):
    monkeypatch.setattr(gui, "GIVE_UP_AFTER", 1.0)
    port = usb.plug()
    w = connected(app, window, port)
    usb.unplug(port)
    assert wait_until(app, lambda: w.lost)
    usb.plug(answers=False)
    assert wait_until(app, lambda: not w.lost, 10)
    assert "didn't answer" in w.statusBar().currentMessage() and warnings == []
    assert w.connect_btn.text() == "Connect" and w.connect_btn.isEnabled()


def test_it_connects_again_when_the_esp32_stopped_answering(app, window, usb, monkeypatch):
    w = connected(app, window, usb.plug(), gui.DETECT_TAB)

    def silent(*a, **kw):
        w.kit.mode = "unknown"
        raise KitError("the ESP32 stopped answering during the capture")
    monkeypatch.setattr(w.kit, "capture", silent)
    monkeypatch.setattr(w.kit, "bridge", silent)
    w.start_capture()
    assert wait_until(app, lambda: "stopped answering" in w.conn_label.text())
    assert wait_until(app, lambda: w.kit)


# ---- the terminal goes on ----

def test_the_detect_tab_does_not_interrupt_the_terminal(app, window, usb):
    port = usb.plug()
    w = connected(app, window, port)
    w.tabs.setCurrentIndex(gui.DETECT_TAB)
    settle(app, w)
    usb.plugged[port].device_sends(b"still here\r\n")
    assert wait_until(app, lambda: "still here" in shown(w.terminal))


def test_a_recording_leaves_a_note_in_the_terminal(app, window, usb):
    port = usb.plug()
    w = connected(app, window, port, gui.DETECT_TAB)
    w.detect_view.wait_spin.setValue(1)
    usb.plugged[port].device_sends(b"just before\r\n")
    spin(app, 0.01)
    w.start_capture()
    settle(app, w)
    text = shown(w.terminal)
    assert "just before" in text and "recording" in text.splitlines()[-1]
    usb.plugged[port].device_sends(b"afterwards\r\n")
    assert wait_until(app, lambda: "afterwards" in shown(w.terminal))
