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

You never need to reflash to try settings. The firmware has two modes:

- **Control mode** (used by the desktop app): records the raw signal on up to 7
  pins and sets the UART to any baud rate, frame format and polarity.
- **Bridge mode** (the default at power-on): passes bytes straight through, for
  any serial terminal, with Ctrl+] key commands to change the baud rate.

The **desktop app** (`python3 -m uartkit gui`) uses control mode to work out
an unknown port's baud rate, polarity and frame format from the raw signal,
then gives you a terminal. That's the easiest path, covered in step 5.

**Tested on:** a classic ESP32 dev board (CP210x USB chip) with arduino-esp32
4.0.0 and the v2 desktop app, reading and writing the console of a MediaTek MT7620 router at
57,600 baud. Other ESP32 variants should work but are untested.

---

> New ESP32 board? Start with [getting-started.md](getting-started.md): it
> covers flashing and starting the app. This guide covers using it on a device.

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

Then the Python side (pyserial, pyqtgraph, numpy and a Qt binding):

```bash
pip install -r requirements.txt
```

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

## Step 5: Detect the settings with the app

```bash
python3 -m uartkit gui
```

1. Choose the ESP32's port and click **Connect**.
2. On the **Detect** tab, keep pins at `16` (or list several, e.g. `16,4,5`,
   to find which pin carries data), click **Start recording**, then
   **power-cycle the device** before the time shown runs out. Recording starts
   when the device sends something; switching it off and on doesn't count.
   **Stop** ends it without a result.
3. The app shows:
   - the **settings** in big letters: baud rate, frame format, and `inverted` if
     the polarity is. Below them, how sure that is, or what to check if there was
     no signal,
   - the **waveform** of each pin, with the decoded characters above the bits
     (red means a framing or parity error),
   - the **decoded text** with these settings,
   - under **Measurements and other candidates**, a table per pin with the
     measured baud rate, error rates and how much of it is readable text, plus
     the runner-up settings.
   If you recorded several pins, the buttons above the waveform choose one.
4. Click **Open terminal**. The ESP32's UART is set to the detected settings
   (saved in its flash), and you can read the device and type commands. **Save
   recording…** keeps the raw signal for later:
   `python3 -m uartkit analyze capture.json`.

**If you unplug the ESP32,** the app says so and connects again by itself when it's
back. The text in the terminal stays. **Cancel** stops the waiting.

The terminal also goes on while the **Detect** tab is open. Only during a
recording, what the device prints isn't shown there.

The app remembers its window size, the port and your choices for the next time. It
doesn't connect until you click **Connect**.

In the terminal you type straight to the device. Every key is sent at once, so
Tab, the arrow keys and the command history work as far as the device supports
them, and one key is enough to stop U-Boot. Nothing you type shows up unless the
device echoes it. If it doesn't, turn on **⋯ → Show what I type**.

| Key | What it does |
|---|---|
| Ctrl+C | Goes to the device, and stops a long paste |
| Ctrl+Shift+C, Ctrl+Shift+V | Copy, paste (Cmd+C, Cmd+V on a Mac) |
| Ctrl+Shift+F | Find (Cmd+F on a Mac) |
| Page Up, Page Down, mouse wheel | Scroll. **Latest** goes back to the end |
| F6 | To the baud rate, and back to the terminal |

- **Times** shows when each line arrived. A saved log has the times too while
  they are shown.
- Pasted text goes out at up to 1,000 characters per second, see **Pasting long
  text** below.
- Lines that look like an error are red. **⋯ → Highlight errors** turns that off.
- **⋯** also has **Clear**, **Hex view**, and what **Enter sends** (LF, CR, CRLF
  or nothing).
- Programs that use the whole screen, such as `vi` or `top`, don't work here. Use
  `tools/console.sh` for those.

Without the app, the same detection runs from the command line:

```bash
python3 -m uartkit detect /dev/ttyUSB0 --apply
```

`--pins 16,4,5` records other pins too. `--apply` only uses what was detected on
the pin the bridge listens on (GPIO 16), and says so if that was nothing.

### Or use a plain terminal

```bash
tools/console.sh
```

You'll see the bridge's banner:

```
[bridge] ready: UART kit v2.1, device 115200 8N1, device TX->GPIO16, device RX<-GPIO17. Ctrl+] then ? for help.
```

A line of garbage just before the banner is normal. It's the ESP32's own
startup messages, which its chip prints at 115,200 baud, not 921,600.

Now power on or reboot the device. If its boot log scrolls past as readable
text, skip to step 7.

## Step 6: Find the baud rate (if you see garbage)

Unreadable symbols mean the settings are wrong. The app (step 5) finds the
baud rate, polarity and format in one go. In a plain terminal, the bridge
starts at 115,200, the most common rate, and any new setting is saved in the
ESP32's flash, so you only find it once per device. Three terminal-only ways:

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
previous or next standard rate (... 38400, 57600, 74880, 115200, 230400 ...,
up to 921600), and reboot the device after each change.

**C. Analyze a capture offline.** Record the garbage, then estimate the rate
from it:

```bash
python3 tools/capture.py /dev/ttyUSB0 --seconds 60 -o captures/wrong.log
python3 tools/detect_baud.py captures/wrong.log --captured-at 115200
```

This works when the device is 2 to 4 times slower than the capture rate. If it is
slower than that, the tool tells you which rate to capture at next. For example, a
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

Close the interactive console first: only one program can use the port at a
time.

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
| `c` | Switch to control mode (what the app uses; `python3 -m uartkit bridge PORT` switches back) |
| Ctrl+] | Send a literal Ctrl+] to the device |

Press the second key within 2 seconds. After that the Ctrl+] is forgotten, and
nothing is sent to the device.

Bridge messages always start with `[bridge]` on their own line, so they can't
be mistaken for device output.

**Pasting long text.** The app and `tools/send.py` send one character at a time,
with a small gap after each, up to 1,000 per second. The MT7620 router this was
tested on can't always keep up without the gap: it dropped or changed a few
characters in about 2 of 100 lines and printed `ttyS1: 1 input overrun(s)`. With
the gap, more than 1,000 lines arrived whole. For a file, still compare its size
with `wc` before you rely on it.

A plain terminal sends at USB speed, without gaps. The ESP32 holds about 16 KB, and
anything beyond that is lost, so paste longer text in parts.

## Troubleshooting

| Symptom | Likely cause and fix |
|---------|----------------------|
| Nothing at all | GND missing, or TX/RX swapped (labels are sometimes from the other side's point of view). Some devices print only during boot, so reboot it. |
| Garbage characters | Wrong baud rate: see step 6. |
| You can read but typing does nothing | RX not connected; some devices disable console input, or the RX pad is unconnected on the board (often a missing 0 Ω resistor). |
| Junk characters before your first command | GPIO 17 floats while the ESP32 resets; add a 10 kΩ pull-up to 3.3 V (step 7). |
| `tools/flash.sh` says the port is in use | Close the console (or any other serial terminal) first. |
| A terminal shows the same text repeating endlessly, faster than the line could carry it | A USB-adapter glitch after an ESP32 reset: it replays the last data until the ESP32 sends something new. The app and Python tools clear it automatically; in a plain terminal press Ctrl+] then `?`. |
| The app says the ESP32 didn't answer | Flash the v2 firmware (`tools/flash.sh`). |
| "in use by another program" | Click Disconnect in the app, or close the other tool or terminal. |
| Detection says "low" confidence | Record longer, or make the device print more (a full boot log is ideal). Check GND. If it says "probably a clock or PWM", that pin isn't a UART. |
| Detection says another pin filled the recording | That pin changes too fast. Record the pin you're interested in on its own. |
| Output has holes at 1 Mbaud or more | The USB link carries 921,600 baud. Short bursts get through; a steady stream doesn't. |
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
GPIO 1 and 3 carry the ESP32's own USB connection, so they can't be recorded.

## How the terminal's auto-detect works (Ctrl+] a)

The ESP32 polls the RX pin with interrupts off, timestamping each edge with
the CPU cycle counter (240 cycles per microsecond). It collects up to 400
pulse widths. Since single-bit pulses are very common in normal traffic, the
5th-percentile width is one bit time, which also ignores the occasional
glitch. `baud = CPU Hz / cycles per bit`, which it then rounds to the
nearest standard rate (within 12%).

## How detection works (v2)

**Raw capture (ESP32).** The firmware polls the chosen pins with interrupts
off and stores a CPU-cycle timestamp (4.2 ns at 240 MHz) and the pin levels at
every change. Timing resolution is about 0.1–0.2 µs, set by the polling loop.
Every 150 ms it pauses for about 1 ms so the ESP32's watchdog stays happy;
those pauses are marked as blind gaps and shown as dotted lines on the
waveform. Characters sent during a pause are missing from the decoded text, with
nothing there to show it: about 7 at 57600 baud, 13 at 115200. The terminal has
no such pauses, so read long logs there. A capture holds up to 20,000 edges, about 4,000 characters, shared by
all recorded pins, then is uploaded to the PC. The recording time starts once the
device sends (20 edges without a pause of about half a second); the few edges made
by switching it off and on don't start it.

**Analysis (PC), per pin:**

1. **Bit time.** Every pulse lasts a whole number of bit times. A low percentile
   of pulse widths gives a first guess, which is then refined so all pulses fit
   whole multiples as closely as possible. The result is rounded to a standard
   rate if within 4%, otherwise the measured rate is used (e.g. MIDI's 31,250).
2. **Polarity.** Inside a frame the active level lasts at most 9 bit times, so
   any stretch longer than 11 bit times is the idle level: idle HIGH is normal,
   idle LOW is inverted. With no pauses at all (dense traffic), the level
   before the first edge decides, and the decode quality settles it.
3. **Frame format.** The signal is decoded with every common format
   (7 or 8 data bits; no, even or odd parity; 1 or 2 stop bits) in both
   polarities. Each is scored on framing errors, parity errors and how much
   of the result is readable text, with a small preference for common formats.
   (8N2 traffic decodes perfectly as 8N1, so 8N1 is reported; for receiving
   they're equivalent.) After each blind gap the decoder finds the frames again
   by trying each possible start bit and keeping the one that decodes cleanly.
4. **Sanity check.** A clock or PWM signal also decodes without errors, as one
   character repeated forever. That is reported with low confidence and a note.

**Limits.** Detection works up to about 1 Mbaud, which covers practically every
debug console. Inverted means inverted 3.3 V logic: true RS-232 (±12 V) must go
through a level converter such as a MAX3232, or it will damage the ESP32.

**Control protocol** (for scripts): in control mode the firmware takes text
commands (`HELLO`, `STATUS`, `UART baud=… data=… parity=… stop=… invert=…`,
`CAPTURE pins=… ms=… wait_ms=… edges=…`, `BRIDGE`) and answers with lines
starting with `#`. Ctrl+] stops a running capture. See the top of `uart_bridge/uart_bridge.ino`, or use the
`uartkit.device.Kit` class in Python.
