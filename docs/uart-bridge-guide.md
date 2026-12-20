# Turn an ESP32 into a UART reader/writer

This guide turns any ESP32 dev board into a USB serial adapter for another
device's UART: a router's debug console, an IP camera, a GPS module, a 3D
printer board. You can read what the device prints, including its full boot
log, and type into it.

```
  PC  <── USB, 921600 baud ──>  ESP32  <── UART, device baud ──>  device
                                 GPIO 16  <───────  TX
                                 GPIO 17  ───────>  RX
                                 GND      ────────  GND
```

The bridge firmware lets you change the device's baud rate, or auto-detect it,
from your terminal without reflashing.

**Tested on:** a classic ESP32 dev board (CP210x USB chip) with arduino-esp32
4.0.0, reading and writing the console of a MediaTek MT7620 router at
57,600 baud. Other ESP32 variants should work but are untested.

---

## What you need

- An ESP32 dev board and its USB cable
- 3 female-to-female jumper wires (or test hooks or a soldered header, if the
  device has bare pads)
- A multimeter, to identify the pins and check the voltage
- A computer with Linux or macOS (on Windows, use the Arduino IDE and PuTTY;
  see [Windows](#windows))

## Safety first

- **The ESP32 is a 3.3 V device.** Most debug UARTs are 3.3 V too, but some
  are 5 V or 1.8 V. **Measure before you connect** (step 3).
- **Never connect the device's VCC pin.** Both boards have their own power.
  Connecting VCC can damage one or both.
- **Connect GND first** and disconnect it last.
- **Only open devices you own** or have permission to test.
- A debug console often gives **root access with no password.** Look before
  you change anything. In particular, never write to or erase flash
  partitions (`/dev/mtd*`): the "factory" or "art" partition holds per-unit
  radio calibration that no download can replace.

---

## Step 1: Install the toolchain (one time)

```bash
tools/install_toolchain.sh
```

This installs `arduino-cli` to `~/.local/bin` and the ESP32 board package,
which is about 1 GB and can take 10+ minutes. **Run it in a single terminal
and let it finish.** Running two installs at the same time makes them fight
over the same files.

Python scripts need pyserial: `pip install pyserial` (often already installed).

## Step 2: Flash the bridge firmware

Plug in the ESP32. Nothing else needs to be connected yet.

```bash
tools/flash.sh
```

It finds the serial port (`/dev/ttyUSB0` on Linux, `/dev/cu.*` on macOS),
compiles `uart_bridge/` and flashes it. If you have several serial devices,
pass the port: `tools/flash.sh /dev/ttyUSB0`.

On Linux, if you get "permission denied", add yourself to the `dialout`
group (`sudo usermod -aG dialout $USER`), then log out and back in.

## Step 3: Find the device's UART pins

Open the device and look for a row of 3 or 4 pins or pads, often labeled
`J1`, `JP1`, `CON1`, or `TX RX GND VCC`. With the device **powered on** and
the multimeter on DC volts, black probe on ground (a metal shield or the
power jack's outer ring):

| Pin | What you'll see |
|-----|-----------------|
| GND | 0 V, with continuity to ground (check that with the device off) |
| VCC | A steady 3.3 V (or 5 V / 1.8 V) |
| TX  | Jumps around while the device boots, then settles high. The jumping is the boot log. |
| RX  | Steady high, or near 0 V if nothing drives it |

**Check the TX voltage:** about 3.3 V is fine to connect directly. If it's
5 V, put a voltage divider between TX and GPIO 16 (1 kΩ in series, 2 kΩ to
ground). If it's 1.8 V, you need a level shifter.

## Step 4: Wire it up, listen-only first

| Device pin | ESP32 pin | When |
|------------|-----------|------|
| GND | GND | First |
| TX  | GPIO 16 | Now |
| RX  | GPIO 17 | Later (step 7), once you can read it |
| VCC | (none) | Never |

TX always goes to RX: what the device sends, the ESP32 receives. Starting
listen-only means nothing can disturb the device while you find its settings.

## Step 5: Open the console and power on the device

```bash
tools/console.sh
```

You'll see the bridge's banner:

```
[bridge] ready: device 115200 8N1, device TX->GPIO16, device RX<-GPIO17. Ctrl+] then ? for help.
```

A line of garbage just before the banner is normal. It's the ESP32's own
startup messages, which its chip prints at 115,200 baud, not 921,600.

Now power on or reboot the device. If its boot log scrolls past as readable
text, skip to step 7.

## Step 6: Find the baud rate (if you see garbage)

Unreadable symbols mean the baud rate is wrong. The bridge starts at 115,200,
the most common rate, and the new setting is saved in the ESP32's flash, so
you only find it once per device. Three ways:

**A. Auto-detect (easiest).** In the console, press **Ctrl+]** then **a**,
then reboot the device within 15 seconds. The bridge times the pulses on the
wire and picks the nearest standard rate:

```
[bridge] auto-detect: measured about 58309 baud from 400 pulses
[bridge] device baud = 57600 (saved)
```

(That's real output: the bridge started at the wrong rate, 115,200, and found
the router's 57,600 from its live traffic.)

**B. Step through rates.** Press **Ctrl+]** then **-** or **+** to move to the
previous or next standard rate (... 38400, 57600, 74880, 115200, 230400 ...),
and reboot the device after each change.

**C. Analyze a capture offline.** Record the garbage, then estimate the rate
from it:

```bash
python3 tools/capture.py /dev/ttyUSB0 --seconds 60 -o captures/wrong.log
python3 tools/detect_baud.py captures/wrong.log --captured-at 115200
```

This works when the device is slower than the capture rate. For example, a
router at 57,600 captured at 115,200 shows every bit as exactly 2 samples:

```
Each device bit lasts 2 capture bit-times.
Estimated device baud: 57600  ->  nearest standard rate: 57600
```

Common rates: 115200 (most devices), 57600 (many Ralink/MediaTek routers),
38400, 9600 (simple sensors, GPS modules), 74880 (ESP8266 boot messages).

## Step 7: Connect RX and type

Connect **device RX → GPIO 17**. Press Enter in the console. A shell answers
with its prompt (`#` usually means root):

```
# id
uid=0(Admin) gid=0(Admin)
```

If the first command fails with junk characters in front of it (such as
`/bin/sh: ���id: not found`), just press Enter and type it again. Some
terminal programs reset the ESP32 when they open the port, and while it
restarts GPIO 17 floats, which the device reads as random characters. (The
Python tools here open the port without a reset.) A **10 kΩ resistor from
GPIO 17 to 3.3 V** holds the line high and prevents it.

## Step 8: Script it

Close the interactive console first: only one program should use the port
at a time.

**Record a boot log:**

```bash
python3 tools/capture.py /dev/ttyUSB0 -o captures/boot.log
```

Start it, then reboot the device. Press Ctrl+C when done. Raw bytes are saved
unchanged.

**Run a command and print the reply:**

```bash
python3 tools/send.py /dev/ttyUSB0 "cat /proc/cpuinfo"
python3 tools/send.py /dev/ttyUSB0 "cat /proc/mtd"
```

It stops once the device has been quiet for 1.5 seconds (`--wait`). Some
devices want `--eol crlf`.

**Safe first commands on an embedded Linux console** (all read-only):
`cat /proc/cpuinfo`, `cat /proc/mtd`, `cat /proc/version`, `free`, `df`,
`ps`, `ifconfig`, `ls /bin /sbin`.

---

## Bridge commands

In the console, press **Ctrl+]**, then:

| Key | Action |
|-----|--------|
| `?` | Show help and current settings |
| `+` | Next standard baud rate (saved) |
| `-` | Previous standard baud rate (saved) |
| `a` | Auto-detect the baud rate from live traffic (15 s window) |
| Ctrl+] | Send a literal Ctrl+] to the device |

Bridge messages always start with `[bridge]` on their own line, so they can't
be mistaken for device output.

## Troubleshooting

| Symptom | Likely cause and fix |
|---------|----------------------|
| Nothing at all | GND missing, or TX/RX swapped (labels are sometimes from the other side's point of view). Some devices print only during boot, so reboot it. |
| Garbage characters | Wrong baud rate: see step 6. |
| You can read but typing does nothing | RX not connected; some devices disable console input, or the RX pad is unconnected on the board (often a missing 0 Ω resistor). |
| Junk characters before your first command | GPIO 17 floats while the ESP32 resets; add a 10 kΩ pull-up to 3.3 V (step 7). |
| `tools/flash.sh` says the port is in use | Close the console (or any other serial terminal) first. |
| A capture shows huge amounts of repeated text, more than the line could carry | Seen once or twice right after rewiring; it's a host-side glitch, not the device. Close and reopen the port. |
| ESP32 resets in a loop or won't flash | GPIO 12 / 0 / 2 / 15 are boot-strapping pins. Don't wire anything to them. |

## Windows

1. Install the [Arduino IDE](https://www.arduino.cc/en/software). In Boards
   Manager install **esp32 by Espressif Systems**, and select
   **ESP32 Dev Module**.
2. Open `uart_bridge/uart_bridge.ino` and click Upload.
3. In Device Manager, find the ESP32's COM port (install the CP210x or CH340
   driver if it doesn't show up).
4. Open **PuTTY**: connection type Serial, your COM port, speed **921600**.
   The bridge commands (Ctrl+]) work the same way.
5. The Python tools work on Windows too: `python tools\send.py COM5 "id"`.

## Changing pins

The bridge uses GPIO 16 (RX) and GPIO 17 (TX). To use others, edit
`BRIDGE_RX_PIN` and `BRIDGE_TX_PIN` at the top of `uart_bridge.ino`. Avoid
GPIO 6–11 (wired to flash), the strapping pins 0, 2, 5, 12 and 15, and
34–39 for TX (input only). Auto-detect needs the RX pin to be GPIO 0–31.

## How auto-detect works

The ESP32 polls the RX pin with interrupts off, timestamping each edge with
the CPU cycle counter (240 cycles per microsecond). It collects up to 400
pulse widths. Since single-bit pulses are very common in normal traffic, the
5th-percentile width is one bit time, which also ignores the occasional
glitch. `baud = CPU Hz / cycles per bit`, which it then rounds to the
nearest standard rate (within 12%).
