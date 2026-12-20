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
import sys
import time

try:
    import serial
except ImportError:
    sys.exit("pyserial is missing: pip install pyserial")

PC_BAUD = 921600
EOLS = {"lf": b"\n", "cr": b"\r", "crlf": b"\r\n"}


def open_without_reset(port):
    """Open the port without resetting the ESP32.

    Dev boards wire DTR and RTS to the ESP32's reset and boot pins. Linux turns
    both on when a port opens, which the board ignores, and pyserial's default
    keeps them on. Switching them off one at a time would pulse reset, which
    restarts the bridge and sends junk to the device while GPIO 17 floats.
    """
    return serial.Serial(port, PC_BAUD, timeout=0.05)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port", help="ESP32 serial port, e.g. /dev/ttyUSB0 or COM5")
    ap.add_argument("command", help="text to send (an end-of-line is added)")
    ap.add_argument("--eol", choices=EOLS, default="lf", help="line ending to send (default: lf)")
    ap.add_argument("--wait", type=float, default=1.5, help="stop after this many quiet seconds (default 1.5)")
    ap.add_argument("--timeout", type=float, default=30, help="stop after this many seconds in total (default 30)")
    args = ap.parse_args()

    s = open_without_reset(args.port)
    time.sleep(0.2)
    s.reset_input_buffer()
    s.write(args.command.encode() + EOLS[args.eol])

    start = last = time.time()
    try:
        while True:
            data = s.read(4096)
            now = time.time()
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
