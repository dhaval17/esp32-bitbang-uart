"""Command line for the UART kit.

    python3 -m uartkit gui                                   # desktop app
    python3 -m uartkit detect /dev/ttyUSB0 --pins 16 --save cap.json
    python3 -m uartkit analyze cap.json
    python3 -m uartkit bridge /dev/ttyUSB0                   # back to terminal mode
"""
from __future__ import annotations

import argparse
import sys


def print_reports(reports):
    for rep in reports:
        print(rep.summary())
        if rep.candidates:
            print("    other candidates:",
                  ", ".join(f"{c.label} (score {c.score:.2f})" for c in rep.candidates[1:5]))
        if rep.preview:
            text = rep.preview[:400].replace("\n", "\n    | ")
            print(f"    | {text}")
        print()


def cmd_detect(args):
    from .detect import detect
    from .device import Kit
    from .port import PortInUse
    try:
        kit = Kit(args.port)
    except PortInUse as e:
        sys.exit(str(e))
    try:
        info = kit.enter_control()
        print(f"Connected: firmware v{info.get('uartkit', '?')}, CPU {int(info.get('cpu_hz', 0)) // 10**6} MHz")
        rx = int(info.get("rx", 16))        # the pin the bridge listens on
        pins = [int(p) for p in args.pins.split(",")] if args.pins else [rx]
        print(f"Capturing GPIO {','.join(map(str, pins))}: waiting up to {args.wait:g} s for a signal, "
              f"then recording {args.seconds:g} s ...")
        cap = kit.capture(pins, ms=int(args.seconds * 1000), wait_ms=int(args.wait * 1000),
                          edges=args.edges)
        print(f"Got {len(cap.ts)} records over {cap.duration:.2f} s ({cap.gaps} blind gaps).")
        if cap.full:
            print("The recording buffer filled up, so recording stopped there.")
        print()
        if args.save:
            cap.save(args.save)
            print(f"Saved capture to {args.save}\n")
        reports = detect(cap)
        print_reports(reports)
        best = next((r for r in reports if r.best and r.pin == rx), None)
        if args.apply and best:
            b = best.best
            print("Applied:", kit.set_uart(best.baud, b.fmt.data, b.fmt.parity, b.fmt.stop, b.invert))
        elif args.apply:
            print(f"Nothing applied: the bridge listens on GPIO{rx}, and no UART was detected there.")
    finally:
        kit.release()


def cmd_analyze(args):
    from .detect import detect
    from .signal import Capture
    cap = Capture.load(args.file)
    print(f"{args.file}: {len(cap.ts)} records over {cap.duration:.2f} s, pins {cap.pins}\n")
    print_reports(detect(cap))


def cmd_bridge(args):
    from .device import ensure_bridge
    from .port import PortInUse, open_port
    try:
        ser = open_port(args.port)
    except PortInUse as e:
        print(e, file=sys.stderr)
        sys.exit(3)                         # tools/console.sh stops on this one
    try:
        print(f"Bridge mode, device UART {ensure_bridge(ser)}")
    finally:
        ser.close()


def cmd_gui(args):
    from .gui import main
    sys.exit(main(args.port))


def main():
    ap = argparse.ArgumentParser(prog="python3 -m uartkit", description="ESP32 UART kit tools")
    sub = ap.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("gui", help="open the desktop app")
    g.add_argument("port", nargs="?", help="serial port to preselect")
    g.set_defaults(func=cmd_gui)

    d = sub.add_parser("detect", help="capture from the ESP32 and detect UART settings")
    d.add_argument("port")
    d.add_argument("--pins", help="comma-separated GPIOs to record (default: the bridge's RX pin, normally 16)")
    d.add_argument("--seconds", type=float, default=3, help="recording time once the device starts sending")
    d.add_argument("--wait", type=float, default=15, help="max seconds to wait for a signal")
    d.add_argument("--edges", type=int, default=20000, help="max edges to record")
    d.add_argument("--save", help="save the raw capture (JSON) for later analysis")
    d.add_argument("--apply", action="store_true", help="configure the bridge with what was detected on its RX pin")
    d.set_defaults(func=cmd_detect)

    b = sub.add_parser("bridge", help="put the firmware in bridge mode and clear stale data")
    b.add_argument("port")
    b.set_defaults(func=cmd_bridge)

    a = sub.add_parser("analyze", help="detect UART settings in a saved capture")
    a.add_argument("file")
    a.set_defaults(func=cmd_analyze)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
