# Getting started: flash a new ESP32 and open the app

This takes you from a brand-new ESP32 dev board to the UART Kit desktop app,
step by step. Allow about 20 minutes, most of it the one-time toolchain
download.

When you're done, the ESP32 runs the UART Kit firmware and the app on your
computer can detect an unknown serial port's settings and talk to it. Wiring
the ESP32 to a target device comes afterwards, in
[uart-bridge-guide.md](uart-bridge-guide.md) (steps 3-4).

**Tested path:** Ubuntu (Python 3.14), a classic ESP32 dev board with a CP2102
USB chip, arduino-esp32 4.0.0. macOS and Windows steps are given but untested.

---

## What you need

- An **ESP32 dev board**: the classic ESP32 ("ESP32 DevKit", "ESP32-WROOM-32",
  "NodeMCU-32S"). Other variants (S2, S3, C3) may work but are untested.
- A **USB cable that carries data.** Many cheap cables are charge-only and the
  board then never shows up as a serial port.
- A computer with Linux, macOS or Windows, and internet access for the
  one-time downloads.

Flashing **replaces whatever program is on the ESP32.** There's no undo unless
you back it up first.

---

## Step 1: Get the code

```bash
git clone https://github.com/dhaval17/esp32-bitbang-uart
cd esp32-bitbang-uart
```

To use exactly this release instead of the latest code:

```bash
git clone --branch v2.0 https://github.com/dhaval17/esp32-bitbang-uart
```

All commands below run from this `esp32-bitbang-uart` folder.

## Step 2: Plug in the ESP32 and find its port

Connect the board with the USB cable, then:

**Linux**

```bash
ls /dev/ttyUSB* /dev/ttyACM*
```

You should see something like `/dev/ttyUSB0`. To check which chip the board
uses: `lsusb` shows `Silicon Labs CP210x` or `QinHeng CH340`.

- **Nothing appears?** Try another cable (charge-only cables are the most
  common cause) and another USB port.
- **Ubuntu with a CH340 board:** the `brltty` package (braille display support)
  can grab the CH340 and make the port disappear a second after it appears.
  If you don't use a braille display: `sudo apt remove brltty`, then replug.
- **Permission denied** later on? Add yourself to the `dialout` group, then
  log out and back in:

  ```bash
  sudo usermod -aG dialout $USER
  ```

**macOS:** `ls /dev/cu.*` shows `/dev/cu.usbserial-…` or `/dev/cu.SLAB_USBtoUART`.
Older macOS versions need the Silicon Labs CP210x or WCH CH340 driver.

**Windows:** Device Manager → Ports (COM & LPT) shows e.g. `COM5`. Install the
CP210x or CH340 driver if the board shows up with a warning icon.

## Step 3: Install the ESP32 toolchain (one time)

**Linux and macOS:**

```bash
tools/install_toolchain.sh
```

This installs `arduino-cli` into `~/.local/bin` and Espressif's ESP32 board
package (about 1 GB of compilers). It can take 10+ minutes.

- **Run it in one terminal only** and let it finish. Two installs at once
  fight over the same files and can leave a broken install.
- It ends with a line like `esp32:esp32  4.0.0  4.0.0  esp32`. You can check
  anytime with `~/.local/bin/arduino-cli core list`.
- If it stops partway (a network hiccup), run it again: it reuses what was
  already downloaded.

**Windows:** install the [Arduino IDE](https://www.arduino.cc/en/software).
Open **Tools → Board → Boards Manager**, search **esp32**, and install
**esp32 by Espressif Systems**.

## Step 4: Flash the UART Kit firmware

**Linux and macOS:**

```bash
tools/flash.sh /dev/ttyUSB0
```

Use your port from step 2. If you leave it out, the script uses the first
serial port it finds. It compiles `uart_bridge/` and uploads it. A successful
flash ends with:

```
Hash of data verified.
Hard resetting via RTS pin...

Flashed uart_bridge to /dev/ttyUSB0.
```

**Windows (Arduino IDE):** open `uart_bridge/uart_bridge.ino`, select
**Tools → Board → esp32 → ESP32 Dev Module** and **Tools → Port → COM5** (your
port), then click **Upload** (the → button).

**If flashing fails** with `Failed to connect to ESP32: No serial data received`
or `Timed out waiting for packet header`, your board doesn't enter flash mode
automatically. Run the flash again, and when the output shows
`Connecting....`, **hold the BOOT button** (sometimes labeled IO0) until
writing starts.

**Other ESP32 variants:** set the board type first, e.g.
`FQBN=esp32:esp32:esp32s3 tools/flash.sh /dev/ttyACM0` (untested). Pins 16 and
17 may not suit every variant; see "Changing pins" in the
[bridge guide](uart-bridge-guide.md#changing-pins).

## Step 5: Check the firmware is running

```bash
python3 -m uartkit bridge /dev/ttyUSB0
```

A freshly flashed board answers:

```
Bridge mode, device UART 115200 8N1
```

If it says the ESP32 didn't answer, re-check step 4. If this complains that a
module is missing, install the Python packages first (step 6), then try again.

## Step 6: Install the app's Python packages

The app needs pyserial, pyqtgraph, numpy and a Qt binding.

**Ubuntu / Debian (tested):** use the system packages.

```bash
sudo apt install python3-serial python3-pyqtgraph python3-pyqt6 python3-numpy
```

A plain `pip install` doesn't work on recent Ubuntu and Debian: the system
Python refuses it with an `externally-managed-environment` error. Use the
packages above, or the virtual environment below.

**Other Linux, macOS, Windows:** use a virtual environment.

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Activate the environment (the `source` line) again in every new terminal
before starting the app.

Check that everything is importable:

```bash
python3 -c "import serial, pyqtgraph, numpy; from pyqtgraph.Qt import QtCore; print('OK, Qt', QtCore.qVersion())"
```

## Step 7: Start the app

```bash
python3 -m uartkit gui /dev/ttyUSB0
```

The port is optional: without it, choose it from the list in the window. The
list shows USB ports only, and follows what you plug in.

1. Click **Connect**. The top bar shows a green dot and
   `Connected: 115200 8N1, firmware v2.1`.
2. Nothing is wired to the ESP32 yet, so there's nothing to detect. Next, wire
   it to your target device: [uart-bridge-guide.md](uart-bridge-guide.md),
   steps 3 (find the pins) and 4 (wire it up).
3. Then on the **Detect** tab click **Start recording** and power-cycle the
   device. When the settings appear, click **Open terminal**.
   Details are in step 5 of the bridge guide.

**Optional (Linux): add it to your app list.** This puts UART Kit, with its
icon, in your desktop's app search, so you can pin it to the dock. If you use a
virtual environment, activate it first: the icon starts the app with that Python.

```bash
tools/install_desktop_entry.sh            # --uninstall removes it
```

While the app is connected it holds the serial port, so `tools/console.sh`
and the other tools can't use it: they stop with "in use by another program".
Click **Disconnect** (or close the window) first: that also puts the firmware
back into terminal mode. (`screen`, started by hand, doesn't check and would
take part of the data.)

---

## Quick reference

| Task | Command |
|------|---------|
| Install toolchain (once) | `tools/install_toolchain.sh` |
| Flash firmware | `tools/flash.sh /dev/ttyUSB0` |
| Check firmware | `python3 -m uartkit bridge /dev/ttyUSB0` |
| Start the app | `python3 -m uartkit gui /dev/ttyUSB0` |
| Add to the Linux app list | `tools/install_desktop_entry.sh` |
| Detect from the command line | `python3 -m uartkit detect /dev/ttyUSB0 --apply` |
| Plain terminal | `tools/console.sh /dev/ttyUSB0` |
| Run the tests | `python3 -m pytest tests` |

## Troubleshooting

| Problem | Fix |
|---------|-----|
| No `/dev/ttyUSB*` port | Data-capable cable; another USB port; on Ubuntu with CH340, remove `brltty` |
| `Permission denied` opening the port | `sudo usermod -aG dialout $USER`, then log out and in |
| `arduino-cli not found` | Run `tools/install_toolchain.sh`; it installs to `~/.local/bin` |
| `ESP32 board package missing` | The toolchain install didn't finish: run it again |
| Flash: `Failed to connect` / `Timed out` | Hold BOOT while it says `Connecting....` |
| "in use by another program" | Click Disconnect in the app, or close the other tool or terminal |
| Flash: port is in use | Close the app, `screen` or any other serial terminal |
| `externally-managed-environment` from pip | Use the apt packages or a virtual environment (step 6) |
| `No module named uartkit` | Run commands from the repository folder |
| `No module named 'PyQt6'` (or similar) | Install a Qt binding: `python3-pyqt6` (apt) or `pip install PyQt6` |
| App: "the ESP32 didn't answer" | Flash the firmware (step 4) |
