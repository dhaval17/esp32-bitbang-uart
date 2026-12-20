# ESP32 UART toolkit

Two things built on a plain ESP32 dev board:

1. **A UART reader/writer.** The ESP32 works as a USB serial adapter for
   another device's debug port, such as a router, camera or GPS module. It
   can auto-detect the baud rate. Step-by-step guide:
   [docs/uart-bridge-guide.md](docs/uart-bridge-guide.md).
2. **A bit-banged UART.** A software UART on plain GPIO pins, plus a sweep
   that finds its speed limit (TX clean to 4 Mbaud, RX to 1.5 Mbaud).

## Quick start: read and write a device's UART

```bash
tools/install_toolchain.sh        # once: arduino-cli + ESP32 board package
tools/flash.sh                    # build and flash the bridge firmware
tools/console.sh                  # interactive terminal (921600 on the PC side)
```

Wire **device GND → ESP32 GND**, **device TX → GPIO 16**, and (to type)
**device RX → GPIO 17**. Never connect VCC, and check that the device's UART
is 3.3 V first.

In the console, press **Ctrl+]** then `a` to auto-detect the device's baud
rate, `+`/`-` to step through rates, or `?` for help. The rate is saved in the
ESP32 and survives resets.

| Script | What it does |
|--------|--------------|
| `tools/install_toolchain.sh` | Installs arduino-cli and the ESP32 board package (Linux, macOS) |
| `tools/flash.sh [port] [sketch]` | Builds and flashes a sketch (default `uart_bridge`) |
| `tools/console.sh [port]` | Opens picocom, screen or miniterm at 921600 |
| `tools/capture.py port [-o file]` | Records raw output to a file, such as a boot log |
| `tools/send.py port "command"` | Sends one command and prints the reply |
| `tools/detect_baud.py capture --captured-at N` | Estimates the real baud rate from a garbled capture |

Tested on a classic ESP32 dev board (CP210x) with arduino-esp32 4.0.0, reading
and typing into a MediaTek MT7620 router's root console at 57,600 baud.

## Repository layout

```
uart_bridge/        USB <-> UART bridge firmware (runtime baud, auto-detect)
tools/              install, flash, console, capture, send, baud detection
docs/               step-by-step guide for the reader/writer
esp32-bitbang-uart.ino   bit-banged UART demo (one message each way)
baud_sweep/         bit-banged UART speed test, 9600 baud to 4 Mbaud
```

---

# Part 2: Bit-banged UART

A software UART (8N1) on a classic ESP32. Bits go out and come in through
plain GPIO pins, timed with the CPU cycle counter, without the UART peripheral.
The ESP32's hardware UART2 checks the result in both directions.

## Wiring

| Wire | From                   | To                      |
|------|------------------------|-------------------------|
| 1    | GPIO 25 (soft TX)      | GPIO 16 (Serial2 RX)    |
| 2    | GPIO 17 (Serial2 TX)   | GPIO 26 (soft RX)       |

These are loopback jumpers on the ESP32 itself. Remove them before using the
bridge.

## Build and flash

```bash
tools/flash.sh /dev/ttyUSB0 .             # the demo (sketch in the repo root)
tools/flash.sh /dev/ttyUSB0 baud_sweep    # the speed sweep
arduino-cli monitor -p /dev/ttyUSB0 -c baudrate=115200
```

You can also open the `.ino` in the Arduino IDE and pick **ESP32 Dev Module**.

## Verified result

Tested 2026-12-19 on a classic ESP32 dev board (CP210x USB bridge),
arduino-esp32 core 4.0.0, at 9600 baud (25,000 CPU cycles per bit at 240 MHz):

```
0.90s  [HW received] Hello from bit-bang TX!
1.10s  [SW received] Hello from hardware TX!
         (errors: 0)
3.11s  [HW received] Hello from bit-bang TX!
3.31s  [SW received] Hello from hardware TX!
         (errors: 0)
```

Both directions work, with no framing errors.

## How it works

- **Frame:** the line idles HIGH. Each byte is a LOW start bit, 8 data bits
  (least significant first), then a HIGH stop bit.
- **Timing:** each bit lasts `CPU_Hz / BAUD` cycles (25,000 at 240 MHz and
  9600 baud). Deadlines build on each other (`t += bitCycles`), so timing
  errors don't add up.
- **RX sampling:** after the falling edge of the start bit, the receiver waits
  half a bit, then samples once per bit, near the center of each one.
- **Jitter:** each byte runs inside a critical section, so FreeRTOS and Wi-Fi
  interrupts can't stretch a bit.

## Baud-rate sweep (`baud_sweep/`)

`baud_sweep/baud_sweep.ino` tests 14 baud rates in a single flash, using the
same wiring. At each rate it sends all 256 byte values in each direction, as
four back-to-back bursts of 64 bytes, and counts wrong or missing bytes. The
bit loops run from internal RAM (`IRAM_ATTR`), so flash-cache misses can't
stretch a bit.

Result on 2026-12-19 (identical across three consecutive sweeps):

```
   baud   cyc/bit  timing err   TX errs   RX errs  RX framing
-------  --------  ----------  --------  --------  ----------
   9600     25000      +0.00%     0/256     0/256           0
 115200      2083      +0.02%     0/256     0/256           0
 921600       260      +0.16%     0/256     0/256           0
1500000       160      +0.00%     0/256     0/256           0
2000000       120      +0.00%     0/256   250/256          95
3000000        80      +0.00%     0/256   256/256         119
4000000        60      +0.00%     0/256   255/256         134
Highest baud with zero errors both ways: 1500000
```

(Rows are trimmed; every rate from 9600 to 1.5 Mbaud was error-free.)

What it shows:

- **TX is clean up to 4 Mbaud**, the fastest rate tested, not a limit that
  was found. Sending only needs register writes at fixed deadlines.
- **RX is clean up to 1.5 Mbaud and breaks abruptly at 2 Mbaud.** An abrupt
  cliff (250/256 wrong) points to a systematic error, not random jitter. The
  likely cause, not yet measured: the receiver finds the start bit by polling
  `GPIO_IN_REG`, and on the classic ESP32 each peripheral-register read takes
  many CPU cycles. The edge is therefore detected late, which shifts every
  sample point late. At 2 Mbaud there are only 60 cycles from the edge to
  the middle of the bit, and that delay uses up most of them.
- **Test-harness lesson:** the first version of the RX test sent the burst
  before arming the receiver. It missed the start of the burst at 38,400 baud
  and above, which looked like a receiver failure. The hardware sender now
  runs on core 0, so the receiver on core 1 is already waiting.

## Experiments

1. Measure the start-bit detection delay and subtract it from the half-bit
   wait, to push the receiver past 2 Mbaud.
2. Remove the critical sections and turn on Wi-Fi to see interrupt jitter.
3. Add a parity bit (8E1).
4. Make RX interrupt-driven with `attachInterrupt()` on the falling edge.
5. Detune the baud by 3% and then 5% to find the timing tolerance.

## License

MIT: see [LICENSE](LICENSE). You may use, modify and share this code, including
commercially, as long as you keep the copyright notice.
