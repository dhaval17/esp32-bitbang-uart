"""Detection tests on synthetic UART signals with known settings.

Run:  python3 -m pytest tests
"""
from bisect import bisect_left, bisect_right

import pytest

from uartkit.decode import FrameFormat, decode, frames_to_bytes
from uartkit.detect import detect, detect_channel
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


def with_pauses(ch, blind=0.0012, period=0.150):
    """What the firmware records: blind for about 1 ms after every 150 ms."""
    start, out = ch.times[0], Channel(ch.pin, ch.init, end=ch.end)
    t = start + period + blind
    while t < ch.end:
        out.resyncs.append(t)
        t += period + blind
    events = [(tt, lv) for tt, lv in zip(ch.times, ch.levels)
              if (tt - start) % (period + blind) < period]
    events += [(r, ch.level_at(r)) for r in out.resyncs]        # the level when it looks again
    level = ch.init
    for tt, lv in sorted(events):
        if lv != level:
            out.times.append(tt)
            out.levels.append(lv)
            level = lv
    return out


@pytest.mark.parametrize("baud,fmt,invert,share", [
    (300, "8N1", False, 0.95), (600, "8N1", False, 0.7), (1200, "8N1", False, 0.8),
    (9600, "8N1", False, 0.9), (57600, "8N1", False, 0.95), (57600, "8N1", True, 0.95),
    (115200, "7E1", False, 0.95), (460800, "8N1", False, 0.95),
])
def test_stream_without_pauses_decodes_to_the_end(baud, fmt, invert, share):
    f = FrameFormat.parse(fmt)
    n = min(int(3 * baud / f.bits), 4000)
    text = (BOOT_LOG * 40)[:n]
    ch = with_pauses(synthesize(text, baud, f.data, f.parity, f.stop, invert, idle_bits=(0, 0), **POLL))
    rep = detect_channel(ch)
    assert rep.baud == baud and str(rep.best.fmt) == fmt and rep.invert == invert
    frames = decode(ch, baud, f, invert)
    right = sum(fr.value == text[round((fr.t - 0.001) * baud / f.bits)] for fr in frames)
    assert len(frames) >= share * n
    assert right >= 0.98 * len(frames)


@pytest.mark.parametrize("line_gap", [0.0, 0.004])
@pytest.mark.parametrize("baud", [9600, 57600, 460800])
def test_characters_recorded_before_a_pause_are_kept(baud, line_gap):
    lead_in, span = 0.001, 10 / baud
    text = (BOOT_LOG * 30)[:int(0.7 * baud / 10)]
    ch = synthesize(text, baud, idle_bits=(0, 0), burst_gap=line_gap, lead_in=lead_in)
    starts, t = [], lead_in
    for c in text:
        starts.append(t)
        t += span + (line_gap if c == 0x0A else 0)
    gappy = with_pauses(ch)
    got = {}                                            # position in the text: decoded character
    for f in decode(gappy, baud):
        k = bisect_left(starts, f.t - span / 2)
        assert abs(starts[k] - f.t) < 0.1 / baud and f.value == text[k], "a wrong character"
        got[k] = f.value

    checked = 0
    for r in gappy.resyncs:
        last_edge = max(e for e in gappy.times if e < r)
        seen_until = max(last_edge, r - 0.0015)         # a pause lasts less than 1.5 ms
        for k in range(bisect_left(starts, r - 0.006), bisect_right(starts, seen_until - span)):
            checked += 1
            assert k in got, f"lost a character that ended {(r - starts[k] - span) * 1000:.2f} ms before the marker"
    assert checked


def test_repeated_character_after_a_pause_is_not_guessed_wrong():
    # Every alignment of "......" looks valid, so only certain frames may count.
    ch = with_pauses(synthesize(b"." * 120, 600, idle_bits=(0, 3)))
    assert {f.value for f in decode(ch, 600)} == {ord(".")}


@pytest.mark.parametrize("high,low", [(1, 1), (1, 3), (9, 1), (1, 9)])
def test_clock_or_pwm_is_not_called_a_uart(high, low):
    times, levels, t = [], [], 0.0
    for _ in range(2000):
        for width, lv in ((high, 1), (low, 0)):
            t += width / 9600
            times.append(t)
            levels.append(1 - lv)
    rep = detect_channel(Channel(4, 1, times, levels, end=t))
    assert rep.confidence in ("low", "none")
    assert "clock or PWM" in rep.note and "clock or PWM" in rep.summary()


def test_quiet_pin_in_a_full_capture_is_not_called_inactive(tmp_path):
    n = 2000
    cap = Capture.from_records(240e6, [16, 4], 0b01, [i * 1200 for i in range(n)],
                               [0b01 | (i % 2) << 1 for i in range(1, n + 1)], full=True)
    cap.save(tmp_path / "c.json")
    rep = detect(Capture.load(tmp_path / "c.json"))[0]
    assert "no activity" not in rep.note
    assert "nothing in the first 0.01 s" in rep.note and "GPIO4" in rep.note
