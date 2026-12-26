#!/usr/bin/env python3
"""Estimate a device's real baud rate from a capture taken at the wrong one.

    python3 tools/detect_baud.py captures/boot.log --captured-at 115200

How it works: each captured byte is 8 samples of the line, one per bit-time at
the capture baud (least significant bit first). If the device is slower by a
factor k, each of its bits lasts k samples, so runs of equal bits inside a byte
come in multiples of k (k=2 gives runs of 2, 4, 6). The device baud is then
capture_baud / k. Example: a router sending at 57600 captured at 115200 gives
runs of 2, 4 and 6 only.

This only works when the device is slower than the capture rate, by 2-4x. If the
runs show no pattern, try a higher capture baud; if the device turns out to be
much slower, a lower one. Or use the bridge's live auto-detect instead (Ctrl+]
then a in the console).
"""
import argparse
import collections
import sys

STANDARD = [1200, 2400, 4800, 9600, 19200, 38400, 57600, 74880, 115200,
            230400, 250000, 460800, 500000, 921600, 1000000, 1500000]


def interior_runs(data):
    """Count lengths of runs of equal bits that don't touch either end of a byte."""
    hist = collections.Counter()
    for b in data:
        bits = [(b >> i) & 1 for i in range(8)]
        i = 0
        while i < 8:
            j = i
            while j < 8 and bits[j] == bits[i]:
                j += 1
            if i > 0 and j < 8:          # complete run, fully inside this byte
                hist[j - i] += 1
            i = j
    return hist


def slower(baud):
    """The standard rate to capture at next: about 6 times slower."""
    return max((r for r in STANDARD if r <= baud / 6), default=STANDARD[0])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("capture", help="raw capture file (e.g. from tools/capture.py)")
    ap.add_argument("--captured-at", type=int, default=115200, help="baud the bridge used (default 115200)")
    args = ap.parse_args()

    data = open(args.capture, "rb").read()
    if not data:
        sys.exit("The capture is empty: check wiring (device TX -> GPIO 16, GND -> GND).")

    printable = sum(1 for b in data if 32 <= b < 127 or b in (9, 10, 13)) / len(data)
    print(f"{len(data)} bytes, {printable:.1%} printable text")
    if printable > 0.95:
        print(f"The capture baud ({args.captured_at}) already looks correct.")
        return

    hist = interior_runs(data)
    total = sum(hist.values())
    if total < 100 and len(data) >= 500:
        # Each device bit spans most of a byte or more, so no run fits inside one.
        sys.exit(f"The device is much slower than the capture baud: probably {args.captured_at // 6} baud or less.\n"
                 f"Capture again with the bridge at {slower(args.captured_at)} baud (Ctrl+] then - in the console), then run\n"
                 f"this with --captured-at {slower(args.captured_at)}. Or use the bridge's live auto-detect (Ctrl+] then a).")
    if total < 100:
        sys.exit("Too little data to analyze; capture more (a full boot log is ideal).")

    print("Runs of equal bits inside bytes:")
    for k in sorted(hist):
        print(f"  {k} bit(s): {hist[k]:7d}  ({hist[k] / total:.1%})")

    # Largest k (1..4) such that nearly all runs are multiples of k.
    best_k = 1
    for k in (2, 3, 4):
        share = sum(n for length, n in hist.items() if length % k == 0) / total
        if share >= 0.9:
            best_k = k
    if best_k == 1:
        print("\nNo clear pattern: the device is probably faster than the capture rate,\n"
              "or not using 8N1 framing. Capture again at a higher baud, or use the\n"
              "bridge's live auto-detect (Ctrl+] then a).")
        return

    estimate = args.captured_at / best_k
    nearest = min(STANDARD, key=lambda r: abs(r - estimate))
    print(f"\nEach device bit lasts {best_k} capture bit-times.")
    print(f"Estimated device baud: {estimate:.0f}  ->  nearest standard rate: {nearest}")
    print("Set it in the console with Ctrl+] then + or - until the bridge shows it.")


if __name__ == "__main__":
    main()
