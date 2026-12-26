// UART kit firmware v2: turns an ESP32 dev board into a USB serial
// reader/writer for another device's UART, plus a raw signal recorder that
// lets the PC work out an unknown UART's settings.
//
//   PC  <--USB (921600 baud)-->  ESP32  <--UART1 / raw pins-->  device
//
// Wiring (3.3 V logic only; never connect the device's VCC, and never
// connect RS-232 level signals (+/-12 V) directly):
//   device GND -> ESP32 GND            (connect first)
//   device TX  -> GPIO 16              (ESP32 receives)
//   device RX  -> GPIO 17              (ESP32 transmits; only needed to type)
//
// Two modes:
//
// BRIDGE (default at power-on, same as v1): bytes pass straight through. In a
// serial terminal press Ctrl+] then:
//   +  next baud    -  previous baud    a  auto-detect baud    ?  help
//   c  switch to control mode (used by the GUI)    Ctrl+]  literal Ctrl+]
// If no second key follows within 2 seconds, the Ctrl+] is forgotten.
//
// CONTROL (used by the PC tools/GUI): newline-terminated text commands, replies
// are lines starting with '#'.
//   HELLO
//   STATUS
//   UART baud=57600 data=8 parity=N stop=1 invert=0      (saved to flash)
//   CAPTURE pins=16 ms=3000 wait_ms=15000 edges=20000
//       Records raw edges on up to 7 pins, once the device starts sending, then
//       replies
//       "#CAP n=<records> tick_hz=<Hz> pins=<list> init=<levels> gaps=<g> full=<0|1>"
//       (full=1: the buffer filled up before the time was over)
//       followed by n uint32 timestamps (little-endian CPU cycles) and then
//       n level bytes (bit i = pin i; bit 7 set = resync point after a gap).
//       Sending Ctrl+] stops it early: "#ERR cancelled".
//   BRIDGE                                                 (back to bridge mode)
//
// Full guide: docs/uart-bridge-guide.md

#include <Arduino.h>
#include <Preferences.h>
#include <algorithm>
#include <stdarg.h>
#include "soc/gpio_reg.h"
#include "esp_heap_caps.h"

// ---- Settings ----
#ifndef BRIDGE_RX_PIN
#define BRIDGE_RX_PIN 16                  // device TX goes here
#endif
#ifndef BRIDGE_TX_PIN
#define BRIDGE_TX_PIN 17                  // device RX goes here
#endif
#ifndef PC_BAUD
#define PC_BAUD 921600                    // USB side
#endif
#ifndef DEFAULT_DEVICE_BAUD
#define DEFAULT_DEVICE_BAUD 115200
#endif
#define FW_VERSION "2.1"
static_assert(BRIDGE_RX_PIN < 32, "raw capture reads GPIO_IN_REG, which covers GPIO 0-31");

HardwareSerial &Device = Serial1;         // UART1 exists on every ESP32 variant
Preferences prefs;

struct UartCfg {
  uint32_t baud;
  uint8_t data;      // 5..8
  char parity;       // 'N', 'E', 'O'
  uint8_t stop;      // 1, 2
  bool invert;       // inverted logic levels (idle LOW)
} cfg;

struct CaptureResult {
  uint32_t n;                             // records in capTs/capLv
  uint8_t init;                           // levels before the first record
  uint32_t gaps;
  bool full, cancelled;
};

const uint32_t RATES[] = {
  1200, 2400, 4800, 9600, 19200, 38400, 57600, 74880, 115200,
  230400, 250000, 460800, 500000, 921600, 1000000, 1500000
};
const int NRATES = sizeof(RATES) / sizeof(RATES[0]);

const uint8_t ESC = 0x1D;                 // Ctrl+]
const uint32_t ESC_TIMEOUT_MS = 2000;
enum Mode { BRIDGE, CONTROL } mode = BRIDGE;
bool escPending = false;                  // Ctrl+] seen, waiting for the second key...
uint32_t escMs = 0;                       // ...since then
portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

void say(const char *fmt, ...) {          // bridge-mode message, own line
  char buf[200];
  va_list ap; va_start(ap, fmt); vsnprintf(buf, sizeof(buf), fmt, ap); va_end(ap);
  Serial.print("\r\n[bridge] ");
  Serial.print(buf);
  Serial.print("\r\n");
}

void reply(const char *fmt, ...) {        // control-mode reply line
  char buf[240];
  va_list ap; va_start(ap, fmt); vsnprintf(buf, sizeof(buf), fmt, ap); va_end(ap);
  Serial.print('#');
  Serial.print(buf);
  Serial.print('\n');
}

uint32_t serialConfig(uint8_t data, char parity, uint8_t stop) {
  static const uint32_t table[4][3][2] = {
    {{SERIAL_5N1, SERIAL_5N2}, {SERIAL_5E1, SERIAL_5E2}, {SERIAL_5O1, SERIAL_5O2}},
    {{SERIAL_6N1, SERIAL_6N2}, {SERIAL_6E1, SERIAL_6E2}, {SERIAL_6O1, SERIAL_6O2}},
    {{SERIAL_7N1, SERIAL_7N2}, {SERIAL_7E1, SERIAL_7E2}, {SERIAL_7O1, SERIAL_7O2}},
    {{SERIAL_8N1, SERIAL_8N2}, {SERIAL_8E1, SERIAL_8E2}, {SERIAL_8O1, SERIAL_8O2}},
  };
  int p = parity == 'E' ? 1 : parity == 'O' ? 2 : 0;
  return table[data - 5][p][stop - 1];
}

void startDeviceUart() {
  Device.setRxBufferSize(8192);           // room for fast boot-log bursts
  Device.setTxBufferSize(1024);
  Device.begin(cfg.baud, serialConfig(cfg.data, cfg.parity, cfg.stop),
               BRIDGE_RX_PIN, BRIDGE_TX_PIN, cfg.invert);
}

void stopDeviceUart() {
  // end() turns the TX pin into a plain GPIO output. Give that the line's idle
  // level first, or the device sees a low pulse and reads it as a character.
  gpio_set_level((gpio_num_t)BRIDGE_TX_PIN, cfg.invert ? 0 : 1);
  Device.end();
}

void saveCfg() {
  prefs.putUInt("baud", cfg.baud);
  prefs.putUChar("data", cfg.data);
  prefs.putUChar("parity", (uint8_t)cfg.parity);
  prefs.putUChar("stop", cfg.stop);
  prefs.putBool("invert", cfg.invert);
}

void loadCfg() {
  cfg.baud   = prefs.getUInt("baud", DEFAULT_DEVICE_BAUD);
  cfg.data   = prefs.getUChar("data", 8);
  cfg.parity = (char)prefs.getUChar("parity", 'N');
  cfg.stop   = prefs.getUChar("stop", 1);
  cfg.invert = prefs.getBool("invert", false);
  if (cfg.data < 5 || cfg.data > 8) cfg.data = 8;
  if (cfg.parity != 'N' && cfg.parity != 'E' && cfg.parity != 'O') cfg.parity = 'N';
  if (cfg.stop != 1 && cfg.stop != 2) cfg.stop = 1;
}

const char *cfgString() {                 // e.g. "57600 8N1" or "9600 7E1 inverted"
  static char s[40];
  snprintf(s, sizeof(s), "%lu %u%c%u%s", (unsigned long)cfg.baud, cfg.data, cfg.parity,
           cfg.stop, cfg.invert ? " inverted" : "");
  return s;
}

int nearestRateIndex(uint32_t baud) {
  int best = 0;
  for (int i = 1; i < NRATES; i++)
    if (labs((long)RATES[i] - (long)baud) < labs((long)RATES[best] - (long)baud)) best = i;
  return best;
}

void applyBaud(uint32_t baud) {
  cfg.baud = baud;
  Device.updateBaudRate(baud);
  while (Device.available()) Device.read();   // drop bytes decoded at the old rate
  saveCfg();
  say("device = %s (saved)", cfgString());
  if (baud > PC_BAUD) say("this is faster than the USB side (%d baud): long output will have holes", PC_BAUD);
}

void stepBaud(int dir) {                  // next or previous rate that USB can keep up with
  int i = nearestRateIndex(cfg.baud);
  do i = (i + dir + NRATES) % NRATES; while (RATES[i] > PC_BAUD);
  applyBaud(RATES[i]);
}

// ---------------------------------------------------------------------------
// Bridge-mode baud auto-detect (same as v1): time pulse widths on the RX pin
// ---------------------------------------------------------------------------

uint32_t measureBitCycles(uint32_t windowMs, int *runsOut) {
  const int MAXRUNS = 400;
  static uint32_t runs[MAXRUNS];
  int n = 0;
  const uint32_t mask = 1UL << BRIDGE_RX_PIN;
  const uint32_t chunk = ESP.getCpuFreqMHz() * 20000UL;   // 20 ms
  uint32_t startMs = millis();
  while (n < MAXRUNS && millis() - startMs < windowMs) {
    portENTER_CRITICAL(&mux);
    uint32_t end = ESP.getCycleCount() + chunk;
    uint32_t level = REG_READ(GPIO_IN_REG) & mask;
    uint32_t lastEdge = 0;
    bool seenEdge = false;
    while ((int32_t)(ESP.getCycleCount() - end) < 0 && n < MAXRUNS) {
      uint32_t now = REG_READ(GPIO_IN_REG) & mask;
      if (now != level) {
        uint32_t t = ESP.getCycleCount();
        if (seenEdge) runs[n++] = t - lastEdge;
        lastEdge = t; seenEdge = true; level = now;
      }
    }
    portEXIT_CRITICAL(&mux);
    delay(2);
  }
  *runsOut = n;
  if (n < 40) return 0;
  std::sort(runs, runs + n);
  return runs[n / 20];
}

void autodetect() {
  say("auto-detect: listening on GPIO%d for up to 15 s. Make the device print now "
      "(for example, power-cycle it).", BRIDGE_RX_PIN);
  int runs;
  uint32_t bitCycles = measureBitCycles(15000, &runs);
  while (Device.available()) Device.read();
  if (bitCycles == 0) { say("auto-detect: not enough traffic (%d pulses); baud unchanged", runs); return; }
  float measured = ESP.getCpuFreqMHz() * 1e6f / bitCycles;
  int best = nearestRateIndex((uint32_t)measured);
  if (fabsf(measured - RATES[best]) / RATES[best] > 0.12f) {
    say("auto-detect: measured about %lu baud, not near a standard rate; baud unchanged",
        (unsigned long)measured);
    return;
  }
  say("auto-detect: measured about %lu baud from %d pulses", (unsigned long)measured, runs);
  applyBaud(RATES[best]);
}

// ---------------------------------------------------------------------------
// Raw edge capture (control mode)
// ---------------------------------------------------------------------------

uint32_t *capTs = nullptr;                // edge timestamps (CPU cycles)
uint8_t  *capLv = nullptr;                // levels after each edge (bit i = pin i)
uint32_t capMax = 0;

bool allocCapture(uint32_t want) {
  if (capTs && capMax >= want) return true;
  free(capTs); free(capLv);
  capTs = nullptr; capLv = nullptr; capMax = 0;
  for (uint32_t n = want; n >= 1000; n /= 2) {
    capTs = (uint32_t *)heap_caps_malloc(n * 4, MALLOC_CAP_8BIT);
    capLv = (uint8_t *)heap_caps_malloc(n, MALLOC_CAP_8BIT);
    if (capTs && capLv) { capMax = n; return true; }
    free(capTs); free(capLv);
    capTs = nullptr; capLv = nullptr;
  }
  return false;
}

static inline uint8_t packLevels(uint32_t reg, const int *pins, int npins) {
  uint8_t v = 0;
  for (int i = 0; i < npins; i++) if ((reg >> pins[i]) & 1) v |= 1 << i;
  return v;
}

// Polls the pins with interrupts off, in 150 ms chunks (the interrupt watchdog
// fires at 300 ms). Between chunks interrupts run for ~1 ms; the first record
// of each later chunk is a resync point (bit 7) so the PC knows about the gap.
//
// Recording runs for durMs from the moment the device starts sending: 20 edges
// without a pause of about half a second. Fewer are kept but don't start the
// clock, because switching a device off and on makes a few edges long before it
// prints anything. If it never starts sending, whatever was seen within waitMs
// is returned. Also stops when the buffer is full, or when the PC sends Ctrl+].
const uint32_t BURST_EDGES = 20;
const uint32_t BURST_PAUSE_MS = 400;

CaptureResult capture(const int *pins, int npins, uint32_t durMs, uint32_t waitMs, uint32_t maxN) {
  uint32_t inMask = 0;
  for (int i = 0; i < npins; i++) inMask |= 1UL << pins[i];
  const uint32_t chunk = ESP.getCpuFreqMHz() * 150000UL;   // 150 ms in cycles

  CaptureResult res = {};
  uint32_t n = 0;
  uint32_t burstEdges = 0, burstStart = 0;  // latest run of edges without a pause
  bool sending = false;
  uint32_t armedMs = millis(), sendingMs = 0, lastEdgeMs = 0;

  while (n < maxN) {
    if (Serial.peek() == ESC) { res.cancelled = true; return res; }
    uint32_t chunkStartMs = millis();
    if (!sending && chunkStartMs - armedMs > waitMs) break;
    if (sending && chunkStartMs - sendingMs > durMs) break;
    if (!sending && chunkStartMs - lastEdgeMs > BURST_PAUSE_MS) burstEdges = 0;
    uint32_t edgesBefore = burstEdges;

    portENTER_CRITICAL(&mux);
    uint32_t r = REG_READ(GPIO_IN_REG) & inMask;
    if (n > 0) {                                             // resync after the gap
      capTs[n] = ESP.getCycleCount();
      capLv[n] = packLevels(r, pins, npins) | 0x80;
      n++;
    } else {
      res.init = packLevels(r, pins, npins);                 // levels before the first edge
    }
    uint32_t last = r;
    uint32_t end = ESP.getCycleCount() + chunk;
    while ((int32_t)(ESP.getCycleCount() - end) < 0 && n < maxN) {
      uint32_t v = REG_READ(GPIO_IN_REG) & inMask;
      if (v != last) {
        uint32_t t = ESP.getCycleCount();
        if (burstEdges++ == 0) burstStart = n;
        capTs[n] = t;
        capLv[n] = packLevels(v, pins, npins);
        n++;
        last = v;
      }
    }
    portEXIT_CRITICAL(&mux);

    if (burstEdges != edgesBefore) lastEdgeMs = chunkStartMs;
    if (!sending && burstEdges >= BURST_EDGES) { sending = true; sendingMs = chunkStartMs; }
    delay(1);
  }

  res.full = n >= maxN;
  if (sending && burstStart > 0) {        // drop the lone edges from before
    res.init = capLv[burstStart - 1] & 0x7F;
    n -= burstStart;
    memmove(capTs, capTs + burstStart, n * 4);
    memmove(capLv, capLv + burstStart, n);
  }
  for (uint32_t i = 0; i < n; i++) if (capLv[i] & 0x80) res.gaps++;
  res.n = n;
  return res;
}

// ---------------------------------------------------------------------------
// Control-mode command parsing
// ---------------------------------------------------------------------------

// Find "key=value" in a command line; returns false if absent.
bool getArg(const String &line, const char *key, String &out) {
  String k = String(" ") + key + "=";
  int i = (" " + line).indexOf(k);
  if (i < 0) return false;
  int start = i + k.length() - 1;
  int end = line.indexOf(' ', start);
  out = line.substring(start, end < 0 ? line.length() : end);
  return true;
}

uint32_t getNum(const String &line, const char *key, uint32_t def) {
  String v;
  return getArg(line, key, v) ? (uint32_t)v.toInt() : def;
}

void enterControl() {
  mode = CONTROL;
  escPending = false;
  Serial.print("\n#UARTKIT READY " FW_VERSION "\n");
}

void cmdCapture(const String &line) {
  String pinStr;
  if (!getArg(line, "pins", pinStr)) pinStr = String(BRIDGE_RX_PIN);
  int pins[7], npins = 0;
  int from = 0;
  while (npins < 7 && from < (int)pinStr.length()) {
    int comma = pinStr.indexOf(',', from);
    String p = pinStr.substring(from, comma < 0 ? pinStr.length() : comma);
    int pin = p.toInt();
    // pinMode() on the USB serial pins would cut our own link to the PC.
    if (pin < 0 || pin > 31 || pin == BRIDGE_TX_PIN || (pin >= 6 && pin <= 11) ||
        pin == (int)SOC_RX0 || pin == (int)SOC_TX0) {
      reply("ERR bad pin %d (allowed: GPIO 0-31 except 6-11, the TX pin %d and the USB serial pins %d and %d)",
            pin, BRIDGE_TX_PIN, (int)SOC_TX0, (int)SOC_RX0);
      return;
    }
    pins[npins++] = pin;
    if (comma < 0) break;
    from = comma + 1;
  }
  if (npins == 0) { reply("ERR no pins"); return; }

  uint32_t durMs  = getNum(line, "ms", 3000);
  uint32_t waitMs = getNum(line, "wait_ms", 15000);
  uint32_t want   = getNum(line, "edges", 20000);
  if (!allocCapture(want)) { reply("ERR out of memory"); return; }
  uint32_t maxN = std::min(want, capMax);

  // The RX pin is left exactly as UART1 configured it (input with pull-up):
  // calling pinMode() on it detaches the UART and can leave the input disabled.
  // Other probe pins get a weak pull-down so an unconnected pin reads a steady
  // LOW instead of noise; a real TX line easily overpowers it.
  for (int i = 0; i < npins; i++) {
    if (pins[i] != BRIDGE_RX_PIN) pinMode(pins[i], INPUT_PULLDOWN);
  }
  reply("ARMED max=%lu", (unsigned long)maxN);
  Serial.flush();

  CaptureResult res = capture(pins, npins, durMs, waitMs, maxN);
  while (Device.available()) Device.read();   // UART1 also saw this traffic; drop it
  if (res.cancelled) { reply("ERR cancelled"); return; }

  String pinList;
  for (int i = 0; i < npins; i++) { if (i) pinList += ","; pinList += pins[i]; }
  reply("CAP n=%lu tick_hz=%lu pins=%s init=%u gaps=%lu full=%d",
        (unsigned long)res.n, (unsigned long)(ESP.getCpuFreqMHz() * 1000000UL),
        pinList.c_str(), res.init, (unsigned long)res.gaps, res.full);
  Serial.write((const uint8_t *)capTs, res.n * 4);
  Serial.write(capLv, res.n);
  Serial.flush();
}

void cmdUart(const String &line) {
  String v;
  UartCfg c = cfg;
  c.baud = getNum(line, "baud", cfg.baud);
  c.data = getNum(line, "data", cfg.data);
  c.stop = getNum(line, "stop", cfg.stop);
  if (getArg(line, "parity", v) && v.length()) c.parity = toupper(v[0]);
  if (getArg(line, "invert", v)) c.invert = v.toInt() != 0;
  if (c.baud < 300 || c.baud > 5000000 || c.data < 5 || c.data > 8 ||
      (c.stop != 1 && c.stop != 2) || (c.parity != 'N' && c.parity != 'E' && c.parity != 'O')) {
    reply("ERR bad UART settings");
    return;
  }
  bool same = c.baud == cfg.baud && c.data == cfg.data && c.parity == cfg.parity &&
              c.stop == cfg.stop && c.invert == cfg.invert;
  if (!same) {
    stopDeviceUart();
    cfg = c;
    startDeviceUart();
    saveCfg();
  }
  reply("OK uart %s", cfgString());
}

void handleControlLine(String line) {
  line.trim();
  if (line.length() == 0) return;
  String cmd = line;
  int sp = line.indexOf(' ');
  if (sp > 0) cmd = line.substring(0, sp);
  cmd.toUpperCase();

  if (cmd == "HELLO") {
    reply("OK uartkit=" FW_VERSION " cpu_hz=%lu rx=%d tx=%d", (unsigned long)(ESP.getCpuFreqMHz() * 1000000UL),
          BRIDGE_RX_PIN, BRIDGE_TX_PIN);
  } else if (cmd == "STATUS") {
    reply("OK uart %s", cfgString());
  } else if (cmd == "UART") {
    cmdUart(line);
  } else if (cmd == "CAPTURE") {
    cmdCapture(line);
  } else if (cmd == "BRIDGE") {
    while (Device.available()) Device.read();
    reply("OK bridge %s", cfgString());
    mode = BRIDGE;
  } else {
    reply("ERR unknown command %s", cmd.c_str());
  }
}

// ---------------------------------------------------------------------------
// Bridge-mode key commands
// ---------------------------------------------------------------------------

void help() {
  say("UART kit v" FW_VERSION ": device %s, device TX -> GPIO%d, device RX <- GPIO%d",
      cfgString(), BRIDGE_RX_PIN, BRIDGE_TX_PIN);
  Serial.print("  Press Ctrl+] then:\r\n"
               "    +       next baud rate\r\n"
               "    -       previous baud rate\r\n"
               "    a       auto-detect baud (device must print during the next 15 s)\r\n"
               "    c       control mode (for the PC tools / GUI)\r\n"
               "    ?       this help\r\n"
               "    Ctrl+]  send a literal Ctrl+] to the device\r\n");
}

void handleKey(int c) {
  switch (c) {
    case '+': stepBaud(+1); break;
    case '-': stepBaud(-1); break;
    case 'a': case 'A': autodetect(); break;
    case 'c': case 'C': enterControl(); break;
    case '?': case 'h': case 'H': help(); break;
    case ESC: Device.write(ESC); break;
    default:  Device.write(ESC); Device.write((uint8_t)c); break;
  }
}

// ---------------------------------------------------------------------------

void setup() {
  Serial.setRxBufferSize(16384);          // room for text pasted into a plain terminal
  Serial.setTxBufferSize(4096);
  Serial.begin(PC_BAUD);
  prefs.begin("uartbridge", false);       // same namespace as v1: keeps a saved baud
  loadCfg();
  startDeviceUart();
  delay(100);
  say("ready: UART kit v" FW_VERSION ", device %s, device TX->GPIO%d, device RX<-GPIO%d. "
      "Ctrl+] then ? for help.", cfgString(), BRIDGE_RX_PIN, BRIDGE_TX_PIN);
}

void loop() {
  static String lineBuf;
  uint8_t buf[256];

  // Each pass moves at most 256 bytes each way and never waits for the device,
  // so a flood in one direction can't block the other.
  int n = std::min(Device.available(), (int)sizeof(buf));    // device -> PC
  if (n > 0) {
    n = Device.readBytes(buf, n);
    if (mode == BRIDGE) Serial.write(buf, n);                // control mode: don't mix device data in
  }

  if (escPending && millis() - escMs > ESC_TIMEOUT_MS) escPending = false;

  int room = mode == BRIDGE ? std::min((int)Device.availableForWrite(), 256) : 256;
  while (room-- > 0 && Serial.available() > 0) {             // PC -> device
    int c = Serial.read();
    if (mode == CONTROL) {
      if (c == ESC) continue;
      if (c == '\n') { handleControlLine(lineBuf); lineBuf = ""; }
      else if (c != '\r' && lineBuf.length() < 200) lineBuf += (char)c;
      if (mode == BRIDGE) break;                             // switched: rest is device data
    } else if (escPending) {
      escPending = false;
      handleKey(c);
    } else if (c == ESC) {
      escPending = true;
      escMs = millis();
    } else {
      Device.write((uint8_t)c);
    }
  }
}
