// Software (bit-banged) UART on a classic ESP32.
//
// Wiring (two jumpers, the hardware UART2 acts as a known-good "referee"):
//   GPIO 25 (soft TX)  ->  GPIO 16 (Serial2 RX)
//   GPIO 17 (Serial2 TX) -> GPIO 26 (soft RX)
//
// Open a serial monitor at 115200 baud to see the results.

#include <Arduino.h>
#include "soc/gpio_reg.h"

// ---- Configuration ----
const int      TX_PIN = 25;      // bit-banged TX
const int      RX_PIN = 26;      // bit-banged RX
const uint32_t BAUD   = 9600;

uint32_t bitCycles;              // CPU cycles per bit (25000 at 240 MHz / 9600 baud)
portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;

// ---- Fast GPIO via direct register access (much faster than digitalWrite) ----
inline void txHigh() { REG_WRITE(GPIO_OUT_W1TS_REG, 1UL << TX_PIN); }
inline void txLow()  { REG_WRITE(GPIO_OUT_W1TC_REG, 1UL << TX_PIN); }
inline int  rxRead() { return (REG_READ(GPIO_IN_REG) >> RX_PIN) & 1; }

// Busy-wait until the cycle counter reaches 'target' (handles wraparound)
inline void waitUntil(uint32_t target) {
  while ((int32_t)(ESP.getCycleCount() - target) < 0) { }
}

// ---- Transmit one byte: start bit, 8 data bits LSB-first, stop bit (8N1) ----
void softWrite(uint8_t b) {
  portENTER_CRITICAL(&mux);              // no interrupts = no timing jitter
  uint32_t t = ESP.getCycleCount();

  txLow();                               // start bit (line goes LOW)
  t += bitCycles; waitUntil(t);

  for (int i = 0; i < 8; i++) {          // data bits, least significant first
    if (b & 1) txHigh(); else txLow();
    b >>= 1;
    t += bitCycles; waitUntil(t);
  }

  txHigh();                              // stop bit (line returns HIGH = idle)
  t += bitCycles; waitUntil(t);
  portEXIT_CRITICAL(&mux);
}

void softPrint(const char *s) {
  while (*s) softWrite(*s++);
}

// ---- Receive one byte. Returns 0-255, or negative on timeout/error ----
//   -1 = timeout, -2 = glitch (start bit not held), -3 = framing error
int softRead(uint32_t timeoutMs) {
  uint32_t startMs = millis();
  while (rxRead() == 1) {                // idle line is HIGH; wait for falling edge
    if (millis() - startMs > timeoutMs) return -1;
  }

  portENTER_CRITICAL(&mux);
  uint32_t t = ESP.getCycleCount() + bitCycles / 2;  // aim for MIDDLE of start bit
  waitUntil(t);
  if (rxRead() != 0) {                   // went back high = noise glitch
    portEXIT_CRITICAL(&mux);
    return -2;
  }

  uint8_t b = 0;
  for (int i = 0; i < 8; i++) {          // sample each data bit at its center
    t += bitCycles; waitUntil(t);
    b >>= 1;
    if (rxRead()) b |= 0x80;
  }

  t += bitCycles; waitUntil(t);
  bool stopOk = (rxRead() == 1);         // stop bit must be HIGH
  portEXIT_CRITICAL(&mux);

  return stopOk ? b : -3;
}

void setup() {
  Serial.begin(115200);                              // USB to your PC
  Serial2.begin(BAUD, SERIAL_8N1, 16, 17);           // hardware UART (the "referee")

  pinMode(TX_PIN, OUTPUT);
  txHigh();                                          // UART idles HIGH
  pinMode(RX_PIN, INPUT_PULLUP);

  bitCycles = getCpuFrequencyMhz() * 1000000UL / BAUD;
  Serial.printf("\nBit-bang UART @ %lu baud, %lu cycles/bit\n",
                (unsigned long)BAUD, (unsigned long)bitCycles);
}

void loop() {
  // Test 1: bit-banged TX -> hardware RX
  while (Serial2.available()) Serial2.read();        // flush stale bytes
  softPrint("Hello from bit-bang TX!\n");
  delay(50);
  Serial.print("[HW received] ");
  while (Serial2.available()) Serial.write(Serial2.read());

  // Test 2: hardware TX -> bit-banged RX
  Serial2.print("Hello from hardware TX!\n");
  char buf[64];
  int n = 0, errors = 0;
  while (n < (int)sizeof(buf) - 1) {
    int c = softRead(100);
    if (c == -1) break;                  // no more data
    if (c < 0) { errors++; continue; }
    buf[n++] = (char)c;
  }
  buf[n] = '\0';
  Serial.printf("[SW received] %s  (errors: %d)\n\n", buf, errors);

  delay(2000);
}
