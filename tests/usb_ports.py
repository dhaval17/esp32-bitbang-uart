"""Simulated USB ports: ESP32s that can be unplugged and plugged in again.

The test files import the fixture from here, so that it doesn't apply to the other tests.
"""
import os
import pty
import tty

import pytest
from uartkit import gui
from uartkit.device import Port

CP2102, CH340 = (0x10C4, 0xEA60, "0001"), (0x1A86, 0x7523, "")
SOCKET, OTHER_SOCKET = "1-7.3", "1-2"


class Usb:
    """The PC's USB ports. Each is a link to a simulated ESP32, so it can come and go."""

    def __init__(self, folder, start):
        self.folder, self.start = folder, start
        self.plugged = {}                   # Port: SimBoard, or None if nothing answers there
        self._fds = []

    def ports(self):
        return list(self.plugged)

    def plug(self, name="ttyUSB0", usb=CP2102, socket=SOCKET, answers=True, **settings) -> Port:
        """settings: for the simulated ESP32, see SimBoard."""
        port = Port(str(self.folder / name), "USB to UART", usb, socket)
        sim = self.start(**settings) if answers else None
        if sim is None:
            master, slave = pty.openpty()
            tty.setraw(slave)
            self._fds += [master, slave]
        os.symlink(sim.port if sim else os.ttyname(slave), port.device)
        self.plugged[port] = sim
        return port

    def unplug(self, port):
        os.unlink(port.device)
        sim = self.plugged.pop(port)
        if sim:
            sim.close()

    def close(self):
        for fd in self._fds:
            os.close(fd)


@pytest.fixture
def usb(tmp_path, board, monkeypatch):
    ports = Usb(tmp_path, board)
    monkeypatch.setattr(gui, "usb_ports", ports.ports)
    monkeypatch.setattr(gui, "LOOK_MS", 50)
    yield ports
    ports.close()
