"""Opening the port, leaving it, and the command-line tools that use it."""
import os
import subprocess
import sys

import pytest

from simboard import write_wave
from uartkit.device import Kit
from uartkit.port import PortInUse, open_port
from uartkit.signal import Channel, synthesize

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
TEXT = b"U-Boot 1.1.3 (Jul 29 2015)\r\nBoard: Ralink APSoC DRAM: 64 MB\r\n" * 3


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


@pytest.mark.parametrize("args", [
    ("tools/capture.py", "PORT", "--seconds", "1", "-o", os.devnull),
    ("tools/send.py", "PORT", "id"),
    ("-m", "uartkit", "bridge", "PORT"),
])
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


def test_detect_does_not_type_into_a_device_when_the_kit_never_answered(tmp_path):
    # A pseudo-terminal with nothing behind it: any plain text we send would
    # reach whatever is connected there.
    import pty
    import tty
    master, slave = pty.openpty()
    tty.setraw(slave)
    r = run("-m", "uartkit", "detect", os.ttyname(slave))
    assert r.returncode != 0
    assert b"BRIDGE" not in os.read(master, 4096)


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
    import threading
    b = board()
    threading.Timer(0.9, b.device_sends, [b"bad \xff\xfe bytes\n"]).start()
    threading.Timer(1.3, b.device_sends, [b"later line\n"]).start()
    args = {"capture": ("tools/capture.py", b.port, "--seconds", "2", "-o", tmp_path / "x.log"),
            "send": ("tools/send.py", b.port, "id")}[tool]
    r = run(*args, PYTHONIOENCODING="cp1252")
    assert r.returncode == 0, r.stderr
    assert "later line" in r.stdout
