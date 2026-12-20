"""Detection tests on synthetic UART signals with known settings.

Run:  python3 -m pytest tests
"""
import pytest

from uartkit.decode import FrameFormat, decode, frames_to_bytes
from uartkit.detect import detect_channel
from uartkit.signal import Capture, Channel, synthesize

BOOT_LOG = (b"U-Boot 1.1.3 (Jul 29 2015)\r\nBoard: Ralink APSoC DRAM: 64 MB\r\n"
            b"Please choose the operation:\r\n   1: Load system code via TFTP.\r\n"
            b"Starting kernel ...\r\nLinux version 2.6.36 #26 Thu Apr 30 2015\r\n"
            b"console [ttyS1] enabled\r\nBusyBox v1.12.1 built-in shell (ash)\r\n# ") * 6

POLL = dict(jitter_s=60e-9, resolution_s=1 / 240e6 * 30)   # ~ESP32 polling noise


@pytest.mark.parametrize("baud,fmt,invert", [
    (115200, "8N1", False),
    (57600, "8N1", False),
    (57600, "8N1", True),
    (9600, "7E1", False),
    (19200, "8E1", True),
    (38400, "8O1", False),
    (4800, "7O1", False),
    (230400, "8N1", False),
    (460800, "8N1", True),
    (921600, "8N1", False),
])
def test_detects_settings(baud, fmt, invert):
    f = FrameFormat.parse(fmt)
    ch = synthesize(BOOT_LOG, baud, f.data, f.parity, f.stop, invert, burst_gap=0.002, **POLL)
    rep = detect_channel(ch)
    assert rep.active
    assert rep.baud == baud
    assert rep.invert == invert
    assert str(rep.best.fmt) == fmt, [c.label for c in rep.candidates[:4]]
    assert rep.confidence in ("high", "medium")
    payload = BOOT_LOG if f.data == 8 else bytes(b & 0x7F for b in BOOT_LOG)
    assert frames_to_bytes(decode(ch, rep.baud, rep.best.fmt, rep.invert)) == payload


def test_two_stop_bits_read_fine_as_one():
    # 8N2 traffic is indistinguishable from 8N1 with idle gaps, and decodes
    # perfectly as 8N1, which is what a receiver needs.
    ch = synthesize(BOOT_LOG, 115200, 8, "N", 2, **POLL)
    rep = detect_channel(ch)
    assert rep.baud == 115200 and str(rep.best.fmt) in ("8N1", "8N2")
    assert frames_to_bytes(decode(ch, rep.baud, rep.best.fmt)) == BOOT_LOG


def test_back_to_back_frames():
    ch = synthesize(BOOT_LOG, 57600, idle_bits=(0, 0), **POLL)
    rep = detect_channel(ch)
    assert rep.baud == 57600 and str(rep.best.fmt) == "8N1" and rep.confidence == "high"


@pytest.mark.parametrize("invert", [False, True])
def test_dense_text_captured_mid_stream(invert):
    # Real case: a router dumping dmesg back-to-back, capture armed mid-stream.
    # Dense ASCII has long LOW runs (a space is 6 bits low) and no pauses, so
    # polarity must not come from "the longest runs" alone.
    ch = synthesize(BOOT_LOG, 57600, idle_bits=(0, 0), invert=invert, **POLL)
    k = len(ch.times) // 3
    mid = Channel(pin=16, init=ch.levels[k - 1], times=ch.times[k:], levels=ch.levels[k:], end=ch.end)
    rep = detect_channel(mid)
    assert rep.baud == 57600 and str(rep.best.fmt) == "8N1" and rep.invert == invert
    assert rep.best.printable > 0.95


def test_non_standard_baud_reported_as_measured():
    ch = synthesize(BOOT_LOG, 31250, **POLL)          # MIDI rate, not in the list
    rep = detect_channel(ch)
    assert abs(rep.baud_measured - 31250) / 31250 < 0.01


def test_slightly_off_clock_still_snaps():
    ch = synthesize(BOOT_LOG, 57600 * 1.02, **POLL)   # device clock 2% fast
    rep = detect_channel(ch)
    assert rep.baud == 57600
    assert frames_to_bytes(decode(ch, rep.baud, rep.best.fmt)) == BOOT_LOG


def test_idle_line_is_inactive():
    rep = detect_channel(Channel(pin=4, init=1, end=3.0))
    assert not rep.active and rep.idle_level == 1


def test_blind_gaps_drop_only_affected_frames():
    ch = synthesize(BOOT_LOG, 115200, burst_gap=0.0005, **POLL)
    # Simulate the firmware's pauses: remove edges in 1 ms windows every 15 ms.
    keep_t, keep_l, resyncs = [], [], []
    t = 0.015
    while t < ch.end:
        resyncs.append(t)
        t += 0.015
    for tt, lv in zip(ch.times, ch.levels):
        if not any(r - 0.001 < tt < r for r in resyncs):
            keep_t.append(tt)
            keep_l.append(lv)
    gappy = Channel(pin=16, init=1, times=keep_t, levels=keep_l, resyncs=resyncs, end=ch.end)
    rep = detect_channel(gappy)
    assert rep.baud == 115200 and str(rep.best.fmt) == "8N1"
    assert rep.best.framing_err < 0.01


def test_capture_records_round_trip(tmp_path):
    # Build firmware-style records for two pins: pin 0 carries UART, pin 1 idles low.
    ch = synthesize(b"hello world\r\n" * 20, 9600)
    tick = 240e6
    ts = [int(t * tick) & 0xFFFFFFFF for t in ch.times]
    lv = [l for l in ch.levels]
    cap = Capture.from_records(tick, [16, 4], init=0b01, ts=ts, lv=lv)
    path = tmp_path / "cap.json"
    cap.save(path)
    cap2 = Capture.load(path)
    rep16 = detect_channel(cap2.channels[0])
    rep4 = detect_channel(cap2.channels[1])
    assert rep16.baud == 9600 and b"hello world" in frames_to_bytes(
        decode(cap2.channels[0], 9600, rep16.best.fmt))
    assert not rep4.active
