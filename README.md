# ESP32 bit-banged UART

A software UART (8N1) on a classic ESP32. Bits go out and come in through
plain GPIO pins, timed with the CPU cycle counter, without the UART peripheral.
The ESP32's hardware UART2 checks the result in both directions.

## Wiring

| Wire | From                   | To                      |
|------|------------------------|-------------------------|
| 1    | GPIO 25 (soft TX)      | GPIO 16 (Serial2 RX)    |
| 2    | GPIO 17 (Serial2 TX)   | GPIO 26 (soft RX)       |

## Build and flash (arduino-cli)

```bash
arduino-cli compile --fqbn esp32:esp32:esp32 .
arduino-cli upload  --fqbn esp32:esp32:esp32 -p /dev/ttyUSB0 .
arduino-cli monitor -p /dev/ttyUSB0 -c baudrate=115200
```

You can also open the `.ino` in the Arduino IDE and pick **ESP32 Dev Module**.

## Expected output

```
[HW received] Hello from bit-bang TX!
[SW received] Hello from hardware TX!
  (errors: 0)
```

## Verified result

Tested 2026-12-19 on a classic ESP32 (ESP32-WROOM-32 DevKit, CP210x USB bridge),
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

## Experiments

1. Raise `BAUD` (57600, 115200, ...) and find where errors start.
2. Remove the critical sections and turn on Wi-Fi to see interrupt jitter.
3. Add a parity bit (8E1).
4. Make RX interrupt-driven with `attachInterrupt()` on the falling edge.
5. Detune the baud by 3% and then 5% to find the timing tolerance.
