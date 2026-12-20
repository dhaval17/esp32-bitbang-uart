#!/usr/bin/env python3
"""Record everything the device prints, through the ESP32 bridge, to a file.

    python3 tools/capture.py /dev/ttyUSB0                  # until Ctrl+C
    python3 tools/capture.py /dev/ttyUSB0 --seconds 120 -o boot.log

Start it, then power on (or reboot) the device to catch its boot log. The raw
bytes are saved unchanged; the output is also shown live unless --quiet.
If the result is unreadable, the baud rate is wrong: see tools/detect_baud.py.
Needs pyserial (pip install pyserial). Close any serial terminal first.
"""
import argparse
import os
import sys
import time

try:
    import serial
except ImportError:
    sys.exit("pyserial is missing: pip install pyserial")

PC_BAUD = 921600


def open_without_reset(port):
    """Open the port without resetting the ESP32.

    Dev boards wire DTR and RTS to the ESP32's reset and boot pins. Linux turns
    both on when a port opens, which the board ignores, and pyserial's default
    keeps them on. Switching them off one at a time would pulse reset, which
    restarts the bridge and sends junk to the device while GPIO 17 floats.
    """
    return serial.Serial(port, PC_BAUD, timeout=0.2)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port", help="ESP32 serial port, e.g. /dev/ttyUSB0 or COM5")
    ap.add_argument("-o", "--output", help="output file (default: captures/capture-<time>.log)")
    ap.add_argument("--seconds", type=float, default=0, help="stop after this many seconds (default: Ctrl+C)")
    ap.add_argument("--quiet", action="store_true", help="don't echo the output to the screen")
    args = ap.parse_args()

    out = args.output or os.path.join("captures", time.strftime("capture-%Y%m%d-%H%M%S.log"))
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)

    s = open_without_reset(args.port)
    time.sleep(0.2)
    s.reset_input_buffer()
    print(f"Recording {args.port} to {out}. Power on or reboot the device now. Ctrl+C to stop.",
          file=sys.stderr)

    total = printable = 0
    start = time.time()
    try:
        with open(out, "wb") as f:
            while not args.seconds or time.time() - start < args.seconds:
                data = s.read(4096)
                if not data:
                    continue
                f.write(data)
                f.flush()
                total += len(data)
                printable += sum(1 for b in data if 32 <= b < 127 or b in (9, 10, 13))
                if not args.quiet:
                    sys.stdout.write(data.decode("utf-8", "replace"))
                    sys.stdout.flush()
    except KeyboardInterrupt:
        pass
    finally:
        s.close()

    print(f"\n\nSaved {total} bytes to {out}.", file=sys.stderr)
    if total:
        pct = 100.0 * printable / total
        print(f"{pct:.1f}% of it is printable text.", file=sys.stderr)
        if pct < 90:
            print("Looks like the wrong baud rate. Estimate the right one with:\n"
                  f"  python3 tools/detect_baud.py {out} --captured-at <bridge baud>\n"
                  "or use the bridge's auto-detect (Ctrl+] then a in the console).", file=sys.stderr)


if __name__ == "__main__":
    main()
