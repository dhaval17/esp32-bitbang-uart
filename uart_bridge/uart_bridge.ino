// USB <-> UART bridge: use the ESP32 as a serial adapter for another device
// (for example a router's debug console).
//
// Wiring (3.3 V logic only, don't connect VCC):
//   device GND -> ESP32 GND
//   device TX  -> GPIO 16 (Serial2 RX)
//   device RX  -> GPIO 17 (Serial2 TX)   (optional: only needed to type)
//
// On the PC, open the ESP32's port at PC_BAUD (921600), not the device's baud.

#include <Arduino.h>

const uint32_t DEVICE_BAUD = 57600;    // router console baud (found by bit-run analysis)
const uint32_t PC_BAUD     = 921600;   // faster than the device, so bursts never back up

void setup() {
  Serial.setRxBufferSize(1024);
  Serial.begin(PC_BAUD);
  Serial2.setRxBufferSize(8192);       // room for fast boot-log bursts
  Serial2.begin(DEVICE_BAUD, SERIAL_8N1, 16, 17);
}

void loop() {
  uint8_t buf[256];
  size_t n;
  while ((n = Serial2.available()) > 0) {            // device -> PC
    n = Serial2.readBytes(buf, min(n, sizeof(buf)));
    Serial.write(buf, n);
  }
  while ((n = Serial.available()) > 0) {             // PC -> device
    n = Serial.readBytes(buf, min(n, sizeof(buf)));
    Serial2.write(buf, n);
  }
}
