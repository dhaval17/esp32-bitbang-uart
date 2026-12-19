// Baud-rate sweep for the bit-banged UART.
//
// Same wiring as the main sketch:
//   GPIO 25 (soft TX)    -> GPIO 16 (Serial2 RX)
//   GPIO 17 (Serial2 TX) -> GPIO 26 (soft RX)
//
// For every baud rate in BAUDS[] it sends all 256 byte values in each
// direction (in 4 back-to-back blocks of 64) and counts errors:
//   TX test: soft TX  -> hardware UART2 RX
//   RX test: hardware UART2 TX -> soft RX
// Results print as a table on Serial (115200 baud), repeating every 15 s.

#include <Arduino.h>
#include "soc/gpio_reg.h"

const int TX_PIN = 25, RX_PIN = 26;   // bit-banged pins
const int HW_RX  = 16, HW_TX  = 17;   // hardware UART2 pins

const uint32_t BAUDS[] = {
  9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600,
  1000000, 1500000, 2000000, 2500000, 3000000, 4000000
};
const int NBAUDS = sizeof(BAUDS) / sizeof(BAUDS[0]);
const int BLOCK  = 64;                // bytes per back-to-back burst
const int BLOCKS = 4;                 // 4 x 64 = all 256 byte values

uint32_t bitCycles;                   // CPU cycles per bit at the current baud
portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;

// ---- Timing-critical helpers: all inlined, callers live in IRAM ----
// Code running from flash can stall on a cache miss, which would add jitter
// at high baud rates, so the bit loops run from internal RAM (IRAM_ATTR).
static inline __attribute__((always_inline)) uint32_t ccount() {
  uint32_t c;
  asm volatile("rsr %0, ccount" : "=a"(c));   // Xtensa CPU cycle counter
  return c;
}
static inline __attribute__((always_inline)) void waitUntil(uint32_t target) {
  while ((int32_t)(ccount() - target) < 0) { }
}
static inline __attribute__((always_inline)) void txHigh() { REG_WRITE(GPIO_OUT_W1TS_REG, 1UL << TX_PIN); }
static inline __attribute__((always_inline)) void txLow()  { REG_WRITE(GPIO_OUT_W1TC_REG, 1UL << TX_PIN); }
static inline __attribute__((always_inline)) int  rxRead() { return (REG_READ(GPIO_IN_REG) >> RX_PIN) & 1; }

// Send n bytes back-to-back (8N1), no idle time between frames.
IRAM_ATTR void softWriteBlock(const uint8_t *data, int n) {
  portENTER_CRITICAL(&mux);
  uint32_t t = ccount();
  for (int k = 0; k < n; k++) {
    uint8_t b = data[k];
    txLow();                                   // start bit
    t += bitCycles; waitUntil(t);
    for (int i = 0; i < 8; i++) {              // data bits, LSB first
      if (b & 1) txHigh(); else txLow();
      b >>= 1;
      t += bitCycles; waitUntil(t);
    }
    txHigh();                                  // stop bit
    t += bitCycles; waitUntil(t);
  }
  portEXIT_CRITICAL(&mux);
}

// Receive up to n back-to-back bytes. Returns how many arrived.
// firstTimeout: cycles to wait for the first start bit. After that, an idle
// gap of 20 bit-times ends the block. Counts stop bits that read LOW.
IRAM_ATTR int softReadBlock(uint8_t *out, int n, uint32_t firstTimeout, int *framing) {
  int got = 0;
  *framing = 0;
  uint32_t idleLimit = firstTimeout;
  bool timedOut = false;

  portENTER_CRITICAL(&mux);
  while (got < n && !timedOut) {
    uint32_t start = ccount();
    while (rxRead()) {                         // wait for the falling edge
      if (ccount() - start > idleLimit) { timedOut = true; break; }
    }
    if (timedOut) break;

    uint32_t t = ccount() + bitCycles / 2;     // middle of the start bit
    waitUntil(t);
    if (rxRead()) continue;                    // glitch, not a real start bit

    uint8_t b = 0;
    for (int i = 0; i < 8; i++) {              // sample each bit at its center
      t += bitCycles; waitUntil(t);
      b >>= 1;
      if (rxRead()) b |= 0x80;
    }
    t += bitCycles; waitUntil(t);
    if (!rxRead()) (*framing)++;               // stop bit should be HIGH
    out[got++] = b;
    idleLimit = bitCycles * 20;
  }
  portEXIT_CRITICAL(&mux);
  return got;
}

uint8_t pattern[256];

void setupBaud(uint32_t baud) {
  Serial2.end();
  Serial2.setRxBufferSize(1024);
  Serial2.begin(baud, SERIAL_8N1, HW_RX, HW_TX);
  Serial2.setTimeout(50);
  bitCycles = getCpuFrequencyMhz() * 1000000UL / baud;
  delay(20);
  while (Serial2.available()) Serial2.read();  // drop anything left over
}

// TX test: bit-banged out, hardware UART in. Returns wrong + missing bytes.
int testTx() {
  int errors = 0;
  uint8_t rx[BLOCK];
  for (int blk = 0; blk < BLOCKS; blk++) {
    const uint8_t *exp = pattern + blk * BLOCK;
    softWriteBlock(exp, BLOCK);
    int got = Serial2.readBytes(rx, BLOCK);
    for (int i = 0; i < got; i++) if (rx[i] != exp[i]) errors++;
    errors += BLOCK - got;
    delay(5);
    while (Serial2.available()) { Serial2.read(); errors++; }  // extra junk bytes
  }
  return errors;
}

// The hardware UART's burst is sent from a task on core 0. That way the
// bit-banged receiver on core 1 is already armed and waiting for the first
// start bit. (If core 1 sent first and armed afterwards, it could miss the
// start of the burst at high baud rates.)
TaskHandle_t senderTask;
const uint8_t *volatile sendPtr;

void senderLoop(void *) {
  for (;;) {
    ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
    delayMicroseconds(200);                    // give the receiver time to arm
    Serial2.write(sendPtr, BLOCK);             // lands in the 128-byte HW FIFO
  }
}

// RX test: hardware UART out, bit-banged in. Returns wrong + missing bytes.
int testRx(int *framingTotal) {
  int errors = 0;
  *framingTotal = 0;
  uint8_t rx[BLOCK];
  uint32_t firstTimeout = getCpuFrequencyMhz() * 1000UL * 50;   // 50 ms
  for (int blk = 0; blk < BLOCKS; blk++) {
    const uint8_t *exp = pattern + blk * BLOCK;
    sendPtr = exp;
    xTaskNotifyGive(senderTask);               // core 0 sends in ~200 us
    int framing;
    int got = softReadBlock(rx, BLOCK, firstTimeout, &framing);
    *framingTotal += framing;
    for (int i = 0; i < got; i++) if (rx[i] != exp[i]) errors++;
    errors += BLOCK - got;
    Serial2.flush();
    delay(5);
  }
  return errors;
}

void runSweep() {
  Serial.println();
  Serial.println("   baud   cyc/bit  timing err   TX errs   RX errs  RX framing");
  Serial.println("-------  --------  ----------  --------  --------  ----------");
  uint32_t bestBoth = 0;
  for (int i = 0; i < NBAUDS; i++) {
    uint32_t baud = BAUDS[i];
    setupBaud(baud);
    float actual = (float)getCpuFrequencyMhz() * 1e6f / bitCycles;
    float errPct = (actual - baud) * 100.0f / baud;

    int txErr = testTx();
    int framing;
    int rxErr = testRx(&framing);

    Serial.printf("%7lu  %8lu  %+9.2f%%  %4d/256  %4d/256  %10d\n",
                  (unsigned long)baud, (unsigned long)bitCycles, errPct,
                  txErr, rxErr, framing);
    if (txErr == 0 && rxErr == 0 && framing == 0) bestBoth = baud;
  }
  Serial.printf("Highest baud with zero errors both ways: %lu\n", (unsigned long)bestBoth);
  Serial.println("SWEEP DONE");
}

void setup() {
  Serial.begin(115200);
  pinMode(TX_PIN, OUTPUT);
  txHigh();                                    // idle HIGH
  pinMode(RX_PIN, INPUT_PULLUP);
  for (int i = 0; i < 256; i++) pattern[i] = i;
  xTaskCreatePinnedToCore(senderLoop, "hwSender", 4096, nullptr, 5, &senderTask, 0);
  delay(500);
  Serial.printf("\nBit-bang UART baud sweep, CPU %lu MHz\n", (unsigned long)getCpuFrequencyMhz());
}

void loop() {
  runSweep();
  delay(15000);
}
