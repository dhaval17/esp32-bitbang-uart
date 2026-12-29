"""Opening the port, leaving it, and the command-line tools that use it."""
import math
import os
import re
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
import serial

from simboard import wait_for, write_wave
from uartkit import device, port as port_module
from uartkit.decode import decode, frames_to_bytes
from uartkit.device import Kit, KitError
from uartkit.port import ESC, PC_BAUD, PacedWriter, PortInUse, open_port, settle
from uartkit.signal import Channel, synthesize

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
TEXT = b"U-Boot 1.1.3 (Jul 29 2015)\r\nBoard: Ralink APSoC DRAM: 64 MB\r\n" * 3

TOOLS = [("tools/capture.py", "PORT", "--seconds", "1", "-o", os.devnull), ("tools/send.py", "PORT", "id"),
         ("-m", "uartkit", "bridge", "PORT")]


def run(*args, **env):
    return subprocess.run([sys.executable, *map(str, args)], cwd=ROOT, capture_output=True, text=True,
                          errors="replace", timeout=30,
                          env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", **env))


def test_a_second_program_cannot_share_the_port(board):
    b = board()
    s = open_port(b.port)
    with pytest.raises(PortInUse, match="in use by another program"):
        open_port(b.port)
    s.close()
    open_port(b.port).close()


@pytest.mark.parametrize("args", TOOLS)
def test_tools_explain_a_busy_port(board, args):
    b = board()
    s = open_port(b.port)
    r = run(*[b.port if a == "PORT" else a for a in args])
    s.close()
    assert r.returncode != 0
    assert "in use by another program" in r.stderr and "Traceback" not in r.stderr


def test_console_does_not_open_a_port_that_another_program_reads(board, tmp_path):
    fake = tmp_path / "picocom"             # the terminal program console.sh would start
    fake.write_text("#!/bin/sh\necho TERMINAL STARTED\n")
    fake.chmod(0o755)
    b = board()
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}")

    def console():
        return subprocess.run([os.path.join(ROOT, "tools", "console.sh"), b.port],
                              env=env, capture_output=True, text=True, timeout=30)
    s = open_port(b.port)
    r = console()
    s.close()
    assert r.returncode != 0 and "in use by another program" in r.stderr
    assert "TERMINAL STARTED" not in r.stdout
    assert "TERMINAL STARTED" in console().stdout


def test_leaving_bridge_mode_alone_sends_nothing(board):
    b = board()
    k = Kit(b.port)
    k.enter_control()
    k.bridge()
    k.bridge()
    k.release()
    k.close()
    assert bytes(b.received) == b""


# ---- requests that get lost, and answers that come late ----

@pytest.mark.parametrize("wait,requests", [(0.7, 1), (0.9, 2), (1.2, 2), (1.4, 3)])
def test_the_last_request_leaves_time_for_its_answer(cable, wait, requests):
    c = cable()
    k = Kit(c.port)
    begin = time.monotonic()
    with pytest.raises(KitError, match="didn't answer"):
        k.enter_control(wait)
    assert wait <= time.monotonic() - begin < wait + 0.4
    k.close()
    assert len(c.requests) == requests


def test_lines_that_keep_coming_bring_no_more_requests(cable):
    # The device's output, or old data that the USB adapter repeats (see uartkit/port.py).
    c = cable()
    k = Kit(c.port)
    over = threading.Event()

    def talk():
        while not over.is_set():
            c.say(b"x\n" * 2000)
    talking = threading.Thread(target=talk)
    talking.start()
    begin = time.monotonic()
    with pytest.raises(KitError, match="didn't answer"):
        k.enter_control(0.9)
    took = time.monotonic() - begin
    over.set()
    talking.join()
    k.close()
    assert len(c.requests) == 2 and took < 1.4


@pytest.fixture
def late(board, cable, monkeypatch):
    """late(...) connects to an ESP32 whose answers take longer than the Kit waits before it asks again.
    So the answer to the second request comes after the pause that follows the first one's."""
    kits = []

    def make(**settings):
        monkeypatch.setattr(device, "ASK_AGAIN", 0.2)
        b = board(**settings)
        c = cable(b)
        c.delay = 0.3
        kits.append(Kit(c.port))
        assert "uartkit" in kits[-1].enter_control()
        assert len(c.requests) >= 3         # for the first one and HELLO: so one was repeated
        return b, c, kits[-1]
    yield make
    for k in kits:
        k.close()


def test_late_answers_do_not_spoil_the_next_commands(late, tmp_path):
    b, c, k = late(wave=write_wave(tmp_path / "w", {16: synthesize(TEXT, 57600)}))
    assert k.status() == "115200 8N1"
    assert k.set_uart(57600) == "57600 8N1"
    capture = k.capture([16], ms=1000, wait_ms=1000)
    assert frames_to_bytes(decode(capture.channels[0], 57600)) == TEXT
    k.bridge()
    b.device_sends(b"login: ")
    assert wait_for(lambda: k.ser.in_waiting)
    assert k.read_available() == b"login: "         # no late answer among the device's output
    assert bytes(b.received) == b""


def test_cancel_works_while_answers_come_late(late):
    b, c, k = late(realtime=1)
    threading.Timer(1.0, k.cancel).start()
    begin = time.monotonic()
    with pytest.raises(KitError, match="cancelled"):
        k.capture([16], wait_ms=20000)
    assert time.monotonic() - begin < 3
    assert k.status() == "115200 8N1"
    k.bridge()
    assert bytes(b.received) == b""


def test_a_late_answer_does_not_count_when_the_esp32_was_restarted(board, cable, monkeypatch):
    # It is in bridge mode then. If our request was lost while it started, a command would go to the device.
    b = board()
    c = cable(b)
    k = Kit(c.port)
    k.enter_control()                       # in control mode each answer is one line
    asked_before_hello = []
    monkeypatch.setattr(device, "settle", lambda ser: (settle(ser), asked_before_hello.append(len(c.requests))))
    c.delay, before = math.inf, len(c.requests)
    connecting = threading.Thread(target=k.enter_control, args=(5,))
    connecting.start()
    assert wait_for(lambda: len(c.requests) >= before + 2 and c.held.count(b"\n") >= 2)
    c.cut = True
    b.reset()
    c.let_a_line_through()                  # the answer to the first request
    assert wait_for(lambda: asked_before_hello and len(c.requests) > asked_before_hello[0])
    c.cut = False                           # it has started, too late for the request before HELLO
    c.delay = 0                             # here is the answer to the second request
    connecting.join(5)
    assert not connecting.is_alive() and bytes(b.received) == b""
    assert k.mode == "control" and k.status() == "115200 8N1"
    k.close()
    assert bytes(b.received) == b""


def test_late_answers_to_the_last_connection_do_not_count_either(board, cable):
    # As above, but the port was closed and opened again before the answers come.
    b = board()
    c = cable(b)
    k = Kit(c.port)
    k.enter_control()                       # in control mode each answer is one line
    k.close()
    c.delay = math.inf
    k = Kit(c.port)
    with pytest.raises(KitError, match="didn't answer"):
        k.enter_control(0.9)                # two requests
    k.close()
    assert wait_for(lambda: c.held.count(b"\n") == 2)
    c.cut = True
    b.reset()
    k = Kit(c.port)
    before = len(c.requests)
    connecting = threading.Thread(target=k.enter_control, args=(5,))
    connecting.start()
    assert wait_for(lambda: len(c.requests) > before)
    c.let_a_line_through()
    assert wait_for(lambda: len(c.requests) > before + 1)
    c.cut, c.delay = False, 0
    connecting.join(5)
    assert not connecting.is_alive() and bytes(b.received) == b""
    assert k.mode == "control" and k.status() == "115200 8N1"
    k.close()
    assert bytes(b.received) == b""


def test_a_request_right_after_going_back_to_bridge_mode(board):
    b = board()
    k = Kit(b.port)
    for _ in range(5):
        k.enter_control()
        k.ser.write(b"BRIDGE\n")            # what release() sends, and nobody waits for the answer
    assert k.status() == "115200 8N1"
    k.bridge()
    k.write(b"ls\n")
    assert wait_for(lambda: b.received)
    k.close()
    assert bytes(b.received) == b"ls\n"


# ---- opening the port ----

def test_the_speed_is_right_after_plugging_in(board, monkeypatch):
    # A CP2102 that was just plugged in and receives data can miss the first speed it is given: seen on a real board.
    # What we send then reaches the device as garbage. Setting a speed that is set already does nothing (Linux).
    class JustPluggedIn(serial.Serial):
        told, chip, sent_wrongly = [9600], 9600, b""        # what Linux and the USB chip think

        def _reconfigure_port(self, *args, **kwargs):
            super()._reconfigure_port(*args, **kwargs)
            if self._baudrate != self.told[-1]:
                self.told.append(self._baudrate)
                self.chip = self._baudrate if len(self.told) > 2 else self.chip

        def write(self, data):
            self.sent_wrongly += data if self.chip != PC_BAUD else b""
            return super().write(data)
    b = board()
    monkeypatch.setattr(serial, "Serial", JustPluggedIn)
    s = open_port(b.port)
    assert s.chip == s.baudrate == PC_BAUD
    s.close()
    k = Kit(b.port)
    assert k.enter_control()["rx"] == "16" and k.ser.sent_wrongly == b""
    k.close()


def test_a_port_that_breaks_while_it_is_opened_is_closed_again(board, monkeypatch):
    b, opened = board(), []

    class Unplugged(serial.Serial):
        def _reconfigure_port(self, *args, **kwargs):
            if opened:
                raise serial.SerialException("unplugged")
            opened.append(self)
            super()._reconfigure_port(*args, **kwargs)
    monkeypatch.setattr(serial, "Serial", Unplugged)
    with pytest.raises(serial.SerialException, match="unplugged"):
        open_port(b.port)
    assert not opened[0].is_open


def test_connecting_to_a_board_that_is_still_starting(board):
    b = board(boot=0.7)                     # what is sent before that is lost
    begin = time.monotonic()
    k = Kit(b.port)
    assert k.enter_control()["rx"] == "16"
    assert 0.4 < time.monotonic() - begin < 1.5
    k.bridge()
    k.close()
    assert bytes(b.received) == b""


def test_detect_works_while_the_board_is_still_starting(board, tmp_path):
    b = board(boot=1.2, wave=write_wave(tmp_path / "w", {16: synthesize(TEXT, 57600)}))
    r = run("-m", "uartkit", "detect", b.port, "--seconds", "1")
    assert r.returncode == 0 and "57600 baud 8N1" in r.stdout, r.stderr
    assert bytes(b.received) == b""


@pytest.mark.parametrize("args,typed", zip(TOOLS, (b"", b"id\n", b"")))
def test_tools_wait_for_a_board_that_is_still_starting(board, args, typed):
    b = board(boot=1.5)                     # what is sent before that is lost
    r = run(*[b.port if a == "PORT" else a for a in args])
    assert r.returncode == 0, r.stderr
    wait_for(lambda: len(b.received) >= len(typed))
    assert bytes(b.received) == typed


def test_send_leaves_a_gap_after_each_character(board):
    b, command = board(), "echo " + "x" * 295     # without a gap all of it arrives within a few ms
    tool = subprocess.Popen([sys.executable, "tools/send.py", b.port, command, "--wait", "0.3"], cwd=ROOT,
                            stdout=subprocess.PIPE, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    assert wait_for(lambda: b.received, 10)
    begin = time.monotonic()
    assert wait_for(lambda: len(b.received) > len(command), 10)
    took = time.monotonic() - begin
    assert tool.wait(10) == 0 and bytes(b.received) == command.encode() + b"\n"
    tool.stdout.close()
    assert took > 0.15


def test_send_sends_everything_before_its_time_limit_counts(board):
    b, command = board(), "x" * 1500
    r = run("tools/send.py", b.port, command, "--timeout", "0.5", "--wait", "0.3")
    assert r.returncode == 0 and wait_for(lambda: len(b.received) > len(command), 2)


@pytest.mark.parametrize("args", [("-m", "uartkit", "detect", "PORT"), *TOOLS])
def test_nothing_is_typed_into_a_device_when_the_kit_never_answered(args):
    # A pseudo-terminal with nothing behind it: any plain text we send would
    # reach whatever is connected there.
    import pty
    import tty
    master, slave = pty.openpty()
    tty.setraw(slave)
    r = run(*[os.ttyname(slave) if a == "PORT" else a for a in args])
    assert r.returncode != 0 and "didn't answer" in r.stderr
    assert re.fullmatch(rb"(\x1dc\d\n)+", os.read(master, 4096))


def test_apply_says_so_when_it_applied_nothing(board, tmp_path):
    ch = synthesize(TEXT, 57600, pin=4)
    b = board(wave=write_wave(tmp_path / "w", {4: ch}))
    r = run("-m", "uartkit", "detect", b.port, "--pins", "4", "--seconds", "1", "--apply")
    assert "57600 baud 8N1" in r.stdout
    assert "Nothing applied" in r.stdout and "GPIO16" in r.stdout


def test_apply_uses_the_pin_the_firmware_was_built_with(board, tmp_path):
    ch = synthesize(TEXT, 57600, pin=4)
    b = board("-DBRIDGE_RX_PIN=4", wave=write_wave(tmp_path / "w", {4: ch}))
    r = run("-m", "uartkit", "detect", b.port, "--seconds", "1", "--apply")
    assert "Capturing GPIO 4" in r.stdout and "Applied: 57600 8N1" in r.stdout


def test_detect_names_the_pin_that_filled_the_buffer(board, tmp_path):
    clock = Channel(4, 0, [i * 5e-6 for i in range(1, 60000)], [i % 2 for i in range(1, 60000)])
    late = synthesize(TEXT, 57600, lead_in=0.5)
    b = board(wave=write_wave(tmp_path / "w", {4: clock, 16: late}))
    r = run("-m", "uartkit", "detect", b.port, "--pins", "16,4")
    line = next(ln for ln in r.stdout.splitlines() if ln.startswith("GPIO16"))
    assert "nothing in the first 0.10 s" in line and "GPIO4" in line


@pytest.mark.parametrize("tool", ["capture", "send"])
def test_unreadable_bytes_do_not_stop_a_tool_with_a_legacy_output_encoding(board, tmp_path, tool):
    b = board()
    threading.Timer(0.9, b.device_sends, [b"bad \xff\xfe bytes\n"]).start()
    threading.Timer(1.3, b.device_sends, [b"later line\n"]).start()
    args = {"capture": ("tools/capture.py", b.port, "--seconds", "2", "-o", tmp_path / "x.log"),
            "send": ("tools/send.py", b.port, "id")}[tool]
    r = run(*args, PYTHONIOENCODING="cp1252")
    assert r.returncode == 0, r.stderr
    assert "later line" in r.stdout


# ---- text that isn't sent yet ----

class FakeSerial:
    port = "fake"

    def __init__(self):
        self.sent = bytearray()

    def write(self, data):
        self.sent += data


@pytest.fixture
def clock(monkeypatch):
    """A clock for the pacing that only moves when the test says so."""
    now = [1000.0]
    monkeypatch.setattr(port_module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


def test_unsent_text_can_be_dropped(clock):
    ser = FakeSerial()
    w = PacedWriter(ser, "9600 8N1")
    left = w.write(b"x" * 5000)
    sent = len(ser.sent)
    assert 0 < sent < 5000 and left == w.unsent == 5000 - sent
    assert w.clear() == left
    assert w.unsent == 0
    clock[0] += 60
    assert w.pump() == 0 and len(ser.sent) == sent


def test_dropping_does_not_forget_what_the_esp32_still_holds(clock):
    ser = FakeSerial()
    w = PacedWriter(ser, "9600 8N1")
    w.write(b"x" * 5000)
    w.clear()
    sent = len(ser.sent)
    assert w.write(b"next") == 4 and len(ser.sent) == sent     # no room yet
    clock[0] += 1
    assert w.pump() == 0 and ser.sent.endswith(b"next")


@pytest.fixture
def paced_kit(monkeypatch, clock):
    ser = FakeSerial()
    monkeypatch.setattr("uartkit.device.open_port", lambda port: ser)
    kit = Kit("fake")
    kit._tx.set_rate("9600 8N1")
    return kit, ser


@pytest.mark.parametrize("baud,gap", [(57600, 0.001), (300, 0.033)])
def test_gentle_sending_leaves_a_gap_after_each_byte(monkeypatch, clock, baud, gap):
    # A real router lost characters in 30 of 1520 pasted lines without a gap, and in none of 400 with one.
    ser = FakeSerial()
    monkeypatch.setattr("uartkit.device.open_port", lambda port: ser)
    kit = Kit("fake", gentle=True)
    kit._tx.set_rate(f"{baud} 8N1")
    kit.write(b"cat /proc/version\n")
    for sent in range(1, 6):
        assert len(ser.sent) == sent
        clock[0] += gap * 0.8
        assert kit.pump() == 18 - sent and len(ser.sent) == sent
        clock[0] += gap * 0.5
        kit.pump()
    clock[0] += 60
    assert kit.pump() == 18 - 7             # a late call doesn't catch up
    kit.drop_unsent()
    clock[0] += 60
    kit.write(b"\x03")
    assert bytes(ser.sent) == b"cat /pr\x03"


@pytest.mark.parametrize("text", [
    b"x" * 5000,                        # no escape keys
    ESC * 500,                          # the cut falls between two pairs
    b"x" + ESC * 500,                   # the cut falls inside a pair
    b"x" * 228 + ESC * 500,             # the queue starts with a whole pair
], ids=["plain", "between pairs", "inside a pair", "before a pair"])
def test_dropping_never_leaves_half_an_escape_pair(paced_kit, clock, text):
    kit, ser = paced_kit
    kit.write(text)
    sent = bytes(ser.sent)
    queued = len(text.replace(ESC, ESC * 2)) - len(sent)
    keep = sent.count(ESC) % 2          # the other half of a pair that is partly sent
    assert kit.unsent == queued and bytes(ser.sent) == sent     # asking sends nothing
    assert kit.drop_unsent() == queued - keep
    assert kit.unsent == keep
    clock[0] += 60
    assert kit.pump() == 0
    assert bytes(ser.sent) == sent + ESC * keep


def test_the_firmware_takes_the_next_key_normally_after_a_drop(board, monkeypatch):
    b = board()
    k = Kit(b.port)
    try:
        k.enter_control()
        k.set_uart(9600)
        k.bridge()
        now = [port_module.time.monotonic() + 100]
        monkeypatch.setattr(port_module, "time", SimpleNamespace(monotonic=lambda: now[0]))
        k.write(b"x" + ESC * 500)           # 228 bytes fit: the cut falls inside a pair
        assert k.drop_unsent() > 0
        now[0] += 60
        assert k.pump() == 0
        k.write(b"c")                       # would switch to control mode if half a pair were waiting
        expected = b"x" + ESC * 114 + b"c"
        assert wait_for(lambda: len(b.received) >= len(expected))
        assert bytes(b.received) == expected
    finally:
        monkeypatch.undo()
        k.close()


def test_switching_modes_after_a_drop_inside_an_escape_pair(board, monkeypatch):
    b = board()
    k = Kit(b.port)
    k.enter_control()
    k.set_uart(9600)
    k.bridge()
    with monkeypatch.context() as m:
        m.setattr(port_module, "time", SimpleNamespace(monotonic=lambda: 1000.0, time=time.time))
        k._tx._at = 1000.0
        k.write(b"x" + ESC * 500)           # the cut falls inside a pair, as above
        assert k.drop_unsent() > 0 and k.unsent == 1
        k.enter_control()                   # at once: that half is still waiting
    k.bridge()
    k.close()
    time.sleep(0.1)
    assert bytes(b.received).strip(ESC) == b"x"     # nothing of our commands
