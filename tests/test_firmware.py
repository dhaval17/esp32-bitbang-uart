"""The real firmware, run on the PC (tests/sim), driven by the real PC-side code."""
import threading
import time

import pytest

from simboard import wait_for, write_wave
from uartkit.decode import decode, frames_to_bytes
from uartkit.device import Kit, KitError
from uartkit.port import ensure_bridge, open_port
from uartkit.signal import Channel, synthesize

TEXT = b"U-Boot 1.1.3 (Jul 29 2015)\r\nBoard: Ralink APSoC DRAM: 64 MB\r\n"


@pytest.fixture
def kit():
    kits = []

    def connect(b):
        kits.append(Kit(b.port))
        kits[-1].enter_control()
        return kits[-1]
    yield connect
    for k in kits:
        k.close()


def shifted(ch, by, before=()):
    """The channel delayed by `by` seconds, with extra (time, level) edges before it."""
    return Channel(ch.pin, ch.init, [t for t, _ in before] + [t + by for t in ch.times],
                   [lv for _, lv in before] + ch.levels, end=ch.end + by)


# ---- Ctrl+] ----

def test_forgotten_escape_key_does_not_leak_the_next_tool_into_the_device(board):
    b = board(speed=10)
    s = open_port(b.port)
    s.write(b"\x1d")                    # Ctrl+], then the terminal is closed
    time.sleep(0.4)                     # 4 s for the firmware
    assert ensure_bridge(s) == "115200 8N1"
    s.close()
    assert bytes(b.received) == b""


def test_escape_key_still_waits_for_a_human_to_press_the_second_key(board):
    b = board()
    s = open_port(b.port)
    s.reset_input_buffer()
    s.write(b"\x1d")
    time.sleep(0.8)
    s.write(b"-")
    time.sleep(0.2)
    assert b"device = 74880 8N1 (saved)" in s.read(4096)
    s.close()


# ---- reset while connected ----

def test_commands_after_a_reset_do_not_reach_the_device(board, kit):
    b = board()
    k = kit(b)
    b.reset()                           # the firmware is back in bridge mode
    assert k.set_uart(57600) == "57600 8N1"
    assert bytes(b.received) == b""


# ---- capture ----

def test_usb_pins_are_refused_and_the_link_survives(board, kit):
    k = kit(board())
    for pin in (1, 3):
        with pytest.raises(KitError, match=f"bad pin {pin}"):
            k.capture([16, pin], ms=100, wait_ms=100)
    assert k.status() == "115200 8N1"


def test_power_cycle_records_the_boot_log_not_the_power_switch(board, kit, tmp_path):
    off_on = [(0.5, 0), (2.5, 1)]       # TX drops at power-off, rises at power-on
    ch = shifted(synthesize(TEXT * 3, 115200), 4.0, before=off_on)
    k = kit(board(wave=write_wave(tmp_path / "w", {16: ch})))
    cap = k.capture([16], ms=3000, wait_ms=20000)
    assert frames_to_bytes(decode(cap.channels[0], 115200)) == TEXT * 3


def test_a_few_lone_edges_are_still_reported_when_nothing_else_comes(board, kit, tmp_path):
    ch = Channel(16, 1, [0.5, 2.5], [0, 1])
    k = kit(board(wave=write_wave(tmp_path / "w", {16: ch})))
    assert k.capture([16], ms=3000, wait_ms=5000).channels[0].edge_count == 2


def test_slow_text_starts_the_recording(board, kit, tmp_path):
    ch = shifted(synthesize(TEXT[:40], 300), 1.0)
    k = kit(board(wave=write_wave(tmp_path / "w", {16: ch})))
    cap = k.capture([16], ms=3000, wait_ms=20000)
    assert frames_to_bytes(decode(cap.channels[0], 300)) == TEXT[:40]


def test_capture_says_when_a_busy_pin_filled_the_buffer(board, kit, tmp_path):
    clock = Channel(4, 0, [i * 5e-6 for i in range(1, 60000)], [i % 2 for i in range(1, 60000)])
    uart = shifted(synthesize(TEXT, 57600), 0.5)
    k = kit(board(wave=write_wave(tmp_path / "w", {4: clock, 16: uart})))
    assert k.capture([16, 4], ms=3000).full
    assert not k.capture([5], ms=100, wait_ms=100).full


def test_capture_can_be_cancelled(board, kit):
    k = kit(board(realtime=1))
    threading.Timer(0.3, k.cancel).start()
    start = time.monotonic()
    with pytest.raises(KitError, match="cancelled"):
        k.capture([16], wait_ms=20000)
    assert time.monotonic() - start < 1.5
    assert k.status() == "115200 8N1"


def test_another_tool_can_take_over_a_board_left_capturing(board):
    b = board(realtime=1)
    s = open_port(b.port)
    s.write(b"\x1dc\nCAPTURE pins=16 wait_ms=20000\n")
    time.sleep(0.4)                     # the program that asked is gone
    assert ensure_bridge(s) == "115200 8N1"
    s.close()
    assert bytes(b.received) == b""


# ---- device UART ----

def test_changing_settings_keeps_the_device_line_idle(board, kit):
    b = board()
    k = kit(b)
    k.set_uart(57600)
    k.set_uart(9600, 7, "E", 1)
    k.set_uart(9600, 7, "E", 1, invert=True)
    k.set_uart(9600, 7, "E", 1, invert=True)
    assert k.set_uart(115200) == "115200 8N1"
    time.sleep(0.1)
    assert "TX_NOT_IDLE" not in b.log


def test_keys_work_while_the_device_streams_faster_than_usb(board, kit):
    b = board(pace=1)
    k = kit(b)
    k.set_uart(1500000)
    k.bridge()
    stop = threading.Event()

    def stream():
        while not stop.is_set():
            b.device_sends(b"x" * 1024)

    def read():
        while not stop.is_set():
            k.ser.read(4096)
    threads = [threading.Thread(target=f, daemon=True) for f in (stream, read)]
    for t in threads:
        t.start()
    time.sleep(0.3)
    k.write(b"stop\n")
    got = wait_for(lambda: b.received == b"stop\n", 1.5)
    stop.set()
    for t in threads:
        t.join(2)
    assert got


def test_a_long_paste_from_a_plain_terminal_arrives_whole(board, kit):
    b = board(pace=1)
    k = kit(b)
    k.set_uart(115200)
    k.bridge()
    paste = b"".join(b"line %05d\n" % i for i in range(1100))       # 12 KB, sent at once
    k.ser.write(paste)
    wait_for(lambda: len(b.received) >= len(paste), 3)
    assert bytes(b.received) == paste


def test_the_app_can_send_more_than_the_firmware_can_buffer(board, kit):
    b = board(pace=1)
    k = kit(b)
    k.set_uart(230400)
    k.bridge()
    data = b"".join(b"line %05d\n" % i for i in range(3600))        # 40 KB
    k.write(data)
    assert wait_for(lambda: k.pump() == 0, 5)
    wait_for(lambda: len(b.received) >= len(data), 2)
    assert bytes(b.received) == data


def test_stepping_through_rates_stops_at_what_usb_can_carry(board, kit):
    b = board()
    k = kit(b)
    k.set_uart(921600)
    k.bridge()
    k.ser.write(b"\x1d+")
    time.sleep(0.2)
    assert b"device = 1200 8N1" in k.ser.read(4096)
