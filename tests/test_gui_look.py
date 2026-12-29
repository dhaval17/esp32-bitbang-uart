"""Colours in light and dark, small screens, and what is remembered."""
import pytest

pytest.importorskip("pyqtgraph")

from conftest import spin  # noqa: E402
from pyqtgraph.Qt import QtGui  # noqa: E402
from test_gui import TEXT, settle, warnings, window  # noqa: E402, F401
from test_gui_detect import CLOCK, SILENT, show  # noqa: E402
from uartkit import gui  # noqa: E402
from uartkit.gui_look import DARK, LIGHT, colours  # noqa: E402
from uartkit.signal import synthesize  # noqa: E402
from usb_ports import CH340, OTHER_SOCKET, usb  # noqa: E402, F401

SURFACES = {LIGHT: ("#ffffff", "#efefef"), DARK: ("#1e1e1e", "#323232", "#464646")}   # text fields, windows, tabs


def palette(window_colour, text):
    p, role = QtGui.QPalette(), QtGui.QPalette.ColorRole
    for r in (role.Window, role.Base, role.Button):
        p.setColor(r, QtGui.QColor(window_colour))
    for r in (role.WindowText, role.Text, role.ButtonText):
        p.setColor(r, QtGui.QColor(text))
    return p


@pytest.fixture
def desktop(app):
    """desktop("dark") or desktop("light") changes the desktop's colours."""
    before = QtGui.QPalette(app.palette())

    def change(kind):
        app.setPalette(palette("#2b2b2b", "#eeeeee") if kind == "dark" else palette("#efefef", "#000000"))
        spin(app, 0.05)
    yield change
    app.setPalette(before)


def brightness(colour):
    c = QtGui.QColor(colour)
    parts = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in (c.redF(), c.greenF(), c.blueF())]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def contrast(a, b):
    a, b = sorted((brightness(a), brightness(b)))
    return (b + 0.05) / (a + 0.05)


# ---- colours ----

@pytest.mark.parametrize("look", [LIGHT, DARK], ids=["light", "dark"])
def test_every_colour_can_be_read(look):
    for surface in SURFACES[look]:
        for name in ("good", "fair", "bad", "quiet"):
            assert contrast(getattr(look, name), surface) >= 4.5, (name, surface)
    for trace in look.traces:
        assert contrast(trace, SURFACES[look][0]) >= 3, trace
    assert contrast(look.main, "#ffffff") >= 4.5


def test_the_window_follows_the_desktops_colours(app, window, desktop):
    desktop("light")
    w = window()
    v = w.detect_view
    show(w, synthesize(TEXT, 57600))
    assert colours(w) is LIGHT and LIGHT.good in v.detail.text()
    assert brightness(v.plot.backgroundBrush().color()) > 0.8
    desktop("dark")                         # while it is open
    assert colours(w) is DARK and DARK.good in v.detail.text() and DARK.quiet in w.conn_label.text()
    assert brightness(v.plot.backgroundBrush().color()) < 0.1
    assert DARK.fair in v.warning.styleSheet()
    pen = v.plot.getPlotItem().listDataItems()[0].opts["pen"]
    assert pen.color().name() == DARK.traces[0]


def main_buttons(w):
    v = w.detect_view
    return [b.text() for b in (w.connect_btn, v.record_btn, v.stop_btn, v.open_btn)
            if b.isVisibleTo(w) and b.property("main")]


def test_one_button_stands_out(app, window, usb):
    w = window()
    assert main_buttons(w) == []            # nothing to click yet
    port = usb.plug(realtime=1)
    spin(app, 0.2)
    assert main_buttons(w) == ["Connect"]
    w.toggle_connect()
    settle(app, w)
    assert main_buttons(w) == ["Start recording"]
    w.start_capture()
    spin(app, 0.2)
    assert main_buttons(w) == ["Stop"] and not w.detect_view.steps.isVisibleTo(w)
    w.stop_capture()
    settle(app, w)
    show(w, synthesize(TEXT, 57600))
    assert main_buttons(w) == ["Open terminal"]
    show(w, SILENT)
    assert main_buttons(w) == ["Record again"]
    assert port in usb.plugged


@pytest.fixture
def usual_letters(app):
    """The size Ubuntu uses. Without a desktop, Qt 5 and 6 pick others."""
    before, font = app.font(), app.font()
    font.setPointSizeF(11)
    app.setFont(font)
    yield
    app.setFont(before)


def test_it_fits_a_small_screen(app, window, usb, usual_letters):
    usb.plug("a-port-with-a-really-long-name-as-on-a-mac-usbserial-0001")
    w = window()
    v, sizes = w.detect_view, {}

    def measure(name):
        spin(app, 0.05)
        sizes[name] = (w.minimumSizeHint().width(), w.minimumSizeHint().height())
    measure("not connected")
    w.toggle_connect()
    settle(app, w)
    measure("connected")
    v.begin([16, 4, 5, 12, 13, 14, 15], 3, 20)
    measure("recording")
    v.rest()
    show(w, CLOCK, SILENT, synthesize(TEXT, 57600))
    measure("result")
    v.more_btn.click()
    measure("measurements")
    v.more_btn.click()                      # it counts for the terminal's tab too
    spin(app, 0.05)
    w.tabs.setCurrentIndex(gui.TERMINAL_TAB)
    w.terminal.set_unsent(100_000)
    measure("terminal")
    assert sizes.pop("measurements")[1] <= 600
    assert {name: size for name, size in sizes.items() if size[0] > 760 or size[1] > 520} == {}


# ---- what is remembered ----

def test_the_choices_are_there_again_next_time(app, window, usb):
    usb.plug()
    other = usb.plug("ttyUSB1", CH340, OTHER_SOCKET)
    w = window()
    w.resize(780, 640)                      # the test screen is 800 wide
    w.port_combo.setCurrentIndex(1)
    w.tabs.setCurrentIndex(gui.TERMINAL_TAB)
    v = w.detect_view
    v.pins_edit.setText("16,4")
    v.rec_spin.setValue(5)
    v.wait_spin.setValue(60)
    v.more_btn.click()
    w.terminal.set_options(times=False, enter="CR")
    w.close()
    w = window(tab=None)
    v = w.detect_view
    assert (w.width(), w.height()) == (780, 640)
    assert w.port_combo.currentData() == other.device and w.tabs.currentIndex() == gui.TERMINAL_TAB
    assert (v.pins_edit.text(), v.rec_spin.value(), v.wait_spin.value()) == ("16,4", 5, 60)
    assert v.more_btn.isChecked()
    assert w.terminal.options()["enter"] == "CR" and not w.terminal.options()["times"]
    assert w.kit is None                    # it doesn't connect without being asked


def test_the_port_from_the_command_line_comes_first(app, window, usb):
    a, b = usb.plug(), usb.plug("ttyUSB1", CH340, OTHER_SOCKET)
    w = window()
    w.port_combo.setCurrentIndex(1)
    w.close()
    assert gui.MainWindow(a.device).port_combo.currentData() == a.device
    assert window().port_combo.currentData() == b.device


@pytest.mark.parametrize("saved", ["", "no json", "[1]", '{"tab": 7, "detect": {"pins": "16", "seconds": "x"}, "terminal": {"enter": "?", "new": 1}}'])
def test_damaged_settings_do_no_harm(app, window, saved):
    store = gui.settings_store()
    store.setValue("window", saved)
    store.setValue("geometry", "x")
    store.sync()
    w = window(tab=None)
    assert w.tabs.currentIndex() == gui.DETECT_TAB and w.detect_view.rec_spin.value() == 3
    assert w.terminal.options()["enter"] == "LF"
