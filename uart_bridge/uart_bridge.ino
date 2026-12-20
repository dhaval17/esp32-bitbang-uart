// ESP32 UART bridge: turns an ESP32 dev board into a USB serial reader/writer
// for another device's UART (a router's debug console, a GPS module, ...).
//
//   PC  <--USB (921600 baud)-->  ESP32  <--UART1 (device baud)-->  device
//
// Wiring (3.3 V logic only; never connect the device's VCC):
//   device GND -> ESP32 GND            (connect first)
//   device TX  -> GPIO 16              (ESP32 receives)
//   device RX  -> GPIO 17              (ESP32 transmits; only needed to type)
//
// The device baud rate can be changed while running, without reflashing.
// It is saved in flash (NVS), so it survives resets. In your serial terminal
// press Ctrl+] and then:
//   +   next standard baud rate        -   previous standard baud rate
//   a   auto-detect the baud rate (the device must be printing something)
//   ?   help and current settings      Ctrl+]   send a literal Ctrl+]
//
// Full guide: docs/uart-bridge-guide.md

#include <Arduino.h>
#include <Preferences.h>
#include <algorithm>
#include <stdarg.h>
#include "soc/gpio_reg.h"

// ---- Settings (override with -D at build time if you need different pins) ----
#ifndef BRIDGE_RX_PIN
#define BRIDGE_RX_PIN 16                  // device TX goes here
#endif
#ifndef BRIDGE_TX_PIN
#define BRIDGE_TX_PIN 17                  // device RX goes here
#endif
#ifndef PC_BAUD
#define PC_BAUD 921600                    // USB side: faster than any common device rate
#endif
#ifndef DEFAULT_DEVICE_BAUD
#define DEFAULT_DEVICE_BAUD 115200        // most common console rate
#endif
static_assert(BRIDGE_RX_PIN < 32, "auto-detect reads GPIO_IN_REG, which covers GPIO 0-31");

HardwareSerial &Device = Serial1;         // UART1 exists on every ESP32 variant
Preferences prefs;
uint32_t deviceBaud;

const uint32_t RATES[] = {
  1200, 2400, 4800, 9600, 19200, 38400, 57600, 74880, 115200,
  230400, 250000, 460800, 500000, 921600, 1000000, 1500000
};
const int NRATES = sizeof(RATES) / sizeof(RATES[0]);

const uint8_t ESC = 0x1D;                 // Ctrl+]
bool escPending = false;
portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;

// Print a bridge message on its own line, marked so it can't be mistaken
// for device output.
void say(const char *fmt, ...) {
  char buf[200];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(buf, sizeof(buf), fmt, ap);
  va_end(ap);
  Serial.print("\r\n[bridge] ");
  Serial.print(buf);
  Serial.print("\r\n");
}

int nearestRateIndex(uint32_t baud) {
  int best = 0;
  for (int i = 1; i < NRATES; i++) {
    if (labs((long)RATES[i] - (long)baud) < labs((long)RATES[best] - (long)baud)) best = i;
  }
  return best;
}

void applyBaud(uint32_t baud) {
  deviceBaud = baud;
  Device.updateBaudRate(baud);
  while (Device.available()) Device.read();   // drop bytes decoded at the old rate
  prefs.putUInt("baud", baud);
  say("device baud = %lu (saved)", (unsigned long)baud);
}

void help() {
  say("ESP32 UART bridge: device %lu 8N1, device TX -> GPIO%d, device RX <- GPIO%d",
      (unsigned long)deviceBaud, BRIDGE_RX_PIN, BRIDGE_TX_PIN);
  Serial.print("  Press Ctrl+] then:\r\n"
               "    +       next baud rate\r\n"
               "    -       previous baud rate\r\n"
               "    a       auto-detect baud (device must print during the next 15 s)\r\n"
               "    ?       this help\r\n"
               "    Ctrl+]  send a literal Ctrl+] to the device\r\n");
}

// Measure the device's bit time by timing the gaps between edges on the RX pin.
// Returns CPU cycles per bit (0 if too little traffic) and the edge count.
uint32_t measureBitCycles(uint32_t windowMs, int *runsOut) {
  const int MAXRUNS = 400;
  static uint32_t runs[MAXRUNS];
  int n = 0;
  const uint32_t mask = 1UL << BRIDGE_RX_PIN;
  const uint32_t chunk = ESP.getCpuFreqMHz() * 20000UL;   // 20 ms of polling at a time
  uint32_t startMs = millis();

  while (n < MAXRUNS && millis() - startMs < windowMs) {
    // Poll with interrupts off so edge timestamps aren't delayed; release
    // every 20 ms so the rest of the system (and its watchdogs) keep running.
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
        lastEdge = t;
        seenEdge = true;
        level = now;
      }
    }
    portEXIT_CRITICAL(&mux);
    delay(2);
  }

  *runsOut = n;
  if (n < 40) return 0;
  std::sort(runs, runs + n);
  // Single-bit runs are very common in normal traffic, so a low percentile is
  // one bit time, while still ignoring the odd glitch shorter than a bit.
  return runs[n / 20];
}

void autodetect() {
  say("auto-detect: listening on GPIO%d for up to 15 s. Make the device print now "
      "(for example, power-cycle it).", BRIDGE_RX_PIN);
  int runs;
  uint32_t bitCycles = measureBitCycles(15000, &runs);
  while (Device.available()) Device.read();      // discard what arrived meanwhile
  if (bitCycles == 0) {
    say("auto-detect: not enough traffic (%d pulses); baud unchanged", runs);
    return;
  }
  float measured = ESP.getCpuFreqMHz() * 1e6f / bitCycles;
  int best = nearestRateIndex((uint32_t)measured);
  float err = fabsf(measured - RATES[best]) / RATES[best];
  if (err > 0.12f) {
    say("auto-detect: measured about %lu baud, not near a standard rate; baud unchanged",
        (unsigned long)measured);
    return;
  }
  say("auto-detect: measured about %lu baud from %d pulses", (unsigned long)measured, runs);
  applyBaud(RATES[best]);
}

void handleCommand(int c) {
  switch (c) {
    case '+': applyBaud(RATES[(nearestRateIndex(deviceBaud) + 1) % NRATES]); break;
    case '-': applyBaud(RATES[(nearestRateIndex(deviceBaud) + NRATES - 1) % NRATES]); break;
    case 'a': case 'A': autodetect(); break;
    case '?': case 'h': case 'H': help(); break;
    case ESC: Device.write(ESC); break;
    default:  Device.write(ESC); Device.write((uint8_t)c); break;  // not a command: pass both on
  }
}

void setup() {
  Serial.setRxBufferSize(2048);
  Serial.begin(PC_BAUD);

  prefs.begin("uartbridge", false);
  deviceBaud = prefs.getUInt("baud", DEFAULT_DEVICE_BAUD);

  Device.setRxBufferSize(8192);           // room for fast boot-log bursts
  Device.setTxBufferSize(1024);
  Device.begin(deviceBaud, SERIAL_8N1, BRIDGE_RX_PIN, BRIDGE_TX_PIN);

  delay(100);
  say("ready: device %lu 8N1, device TX->GPIO%d, device RX<-GPIO%d. Ctrl+] then ? for help.",
      (unsigned long)deviceBaud, BRIDGE_RX_PIN, BRIDGE_TX_PIN);
}

void loop() {
  uint8_t buf[256];
  int n;

  while ((n = Device.available()) > 0) {                     // device -> PC
    n = Device.readBytes(buf, std::min(n, (int)sizeof(buf)));
    Serial.write(buf, n);
  }

  while (Serial.available() > 0) {                           // PC -> device
    int c = Serial.read();
    if (escPending) {
      escPending = false;
      handleCommand(c);
    } else if (c == ESC) {
      escPending = true;
    } else {
      Device.write((uint8_t)c);
    }
  }
}
