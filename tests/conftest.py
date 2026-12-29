import os
import shutil
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, ".."), HERE]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from simboard import Cable, SimBoard, compile_firmware  # noqa: E402


@pytest.fixture(scope="session")
def firmware(tmp_path_factory):
    """Compiles uart_bridge.ino for the PC, once per set of -D options."""
    if not shutil.which("g++") or not sys.platform.startswith("linux"):
        pytest.skip("the firmware tests need Linux and g++")
    built = {}

    def get(*defines):
        if defines not in built:
            built[defines] = compile_firmware(tmp_path_factory.mktemp("fw") / "fw", *defines)
        return built[defines]
    return get


@pytest.fixture
def board(firmware):
    """board(...) starts a simulated ESP32; see SimBoard for the settings."""
    boards = []

    def start(*defines, **settings):
        boards.append(SimBoard(firmware(*defines), **settings))
        return boards[-1]
    yield start
    for b in boards:
        b.close()


@pytest.fixture
def cable(board):
    """cable(sim) puts a cable in front of a simulated ESP32; see Cable. cable(): nobody is there."""
    cables = []

    def make(sim=None):
        cables.append(Cable(sim))
        return cables[-1]
    yield make
    for c in cables:
        c.close()


@pytest.fixture(scope="session")
def app(tmp_path_factory):
    """The Qt application. Qt is imported here only: the firmware tests also run without it."""
    qt = pytest.importorskip("pyqtgraph.Qt")
    settings = qt.QtCore.QSettings              # whatever a test does, it can't touch the user's own
    settings.setPath(settings.Format.NativeFormat, settings.Scope.UserScope, str(tmp_path_factory.mktemp("settings")))
    return qt.QtWidgets.QApplication.instance() or qt.QtWidgets.QApplication([])


def spin(app, seconds):
    """Run the app for a while."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.002)


def wait_until(app, cond, timeout=5.0):
    """Run the app until cond() is true. False: it still isn't after `timeout` seconds."""
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() >= end:
            return False
        app.processEvents()
        time.sleep(0.002)
    return True
