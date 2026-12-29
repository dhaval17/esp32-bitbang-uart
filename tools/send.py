#!/usr/bin/env python3
"""Send a command to the device through the ESP32 bridge and print the reply.

    python3 tools/send.py /dev/ttyUSB0 "cat /proc/cpuinfo"
    python3 tools/send.py /dev/ttyUSB0 "uname -a" --wait 1 --eol crlf

It waits until the device has been quiet for --wait seconds (or --timeout is
reached), so it suits commands that print and finish. Use tools/console.sh for
interactive programs. Close any serial terminal before running this.
Needs pyserial (pip install pyserial).

Careful: whatever you send runs on the device, often as root.
"""
import argparse
import os
import sys
import time

try:
    import serial  # noqa: F401
except ImportError:
    sys.exit("pyserial is missing: pip install pyserial")

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from uartkit.device import ensure_bridge  # noqa: E402
from uartkit.port import PacedWriter, open_port  # noqa: E402

EOLS = {"lf": b"\n", "cr": b"\r", "crlf": b"\r\n"}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port", help="ESP32 serial port, e.g. /dev/ttyUSB0 or COM5")
    ap.add_argument("command", help="text to send (an end-of-line is added)")
    ap.add_argument("--eol", choices=EOLS, default="lf", help="line ending to send (default: lf)")
    ap.add_argument("--wait", type=float, default=1.5, help="stop after this many quiet seconds (default 1.5)")
    ap.add_argument("--timeout", type=float, default=30, help="stop this many seconds after sending (default 30)")
    args = ap.parse_args()

    try:
        s = open_port(args.port)
        settings = ensure_bridge(s)    # bridge mode, stale/replayed data cleared
    except RuntimeError as e:
        sys.exit(str(e))
    sys.stdout.reconfigure(errors="replace")     # some encodings can't show every character
    out = PacedWriter(s, settings, gentle=True)
    out.write(args.command.encode() + EOLS[args.eol])

    start = last = time.time()
    try:
        while True:
            if out.unsent:
                time.sleep(0.001)       # one character goes out each time
                data = s.read(s.in_waiting)
            else:
                data = s.read(4096)
            now = time.time()
            if out.pump():
                start = last = now      # still sending
            if data:
                last = now
                sys.stdout.write(data.decode("utf-8", "replace").replace("\r", ""))
                sys.stdout.flush()
            if now - last > args.wait or now - start > args.timeout:
                break
    except KeyboardInterrupt:
        pass
    finally:
        s.close()
    print()


if __name__ == "__main__":
    main()
