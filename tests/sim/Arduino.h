// Just enough of the Arduino/ESP32 API to run uart_bridge.ino on a PC.
// See sim_main.cpp for what is modelled.
#pragma once
#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>

#define SOC_RX0 3
#define SOC_TX0 1
#define INPUT_PULLDOWN 0x09
#define REG_READ(reg) simReadPins()

typedef int portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(mux) ((void)(mux))
#define portEXIT_CRITICAL(mux) ((void)(mux))

enum { SERIAL_5N1 = 1, SERIAL_5N2, SERIAL_5E1, SERIAL_5E2, SERIAL_5O1, SERIAL_5O2,
       SERIAL_6N1, SERIAL_6N2, SERIAL_6E1, SERIAL_6E2, SERIAL_6O1, SERIAL_6O2,
       SERIAL_7N1, SERIAL_7N2, SERIAL_7E1, SERIAL_7E2, SERIAL_7O1, SERIAL_7O2,
       SERIAL_8N1, SERIAL_8N2, SERIAL_8E1, SERIAL_8E2, SERIAL_8O1, SERIAL_8O2 };

uint32_t simReadPins();
uint32_t millis();
void delay(uint32_t ms);
void pinMode(int pin, int mode);

class String {
  std::string s;
 public:
  String(const char *c = "") : s(c) {}
  explicit String(int v) : s(std::to_string(v)) {}
  String(const std::string &v) : s(v) {}
  size_t length() const { return s.size(); }
  const char *c_str() const { return s.c_str(); }
  char operator[](size_t i) const { return s[i]; }
  String &operator+=(const char *c) { s += c; return *this; }
  String &operator+=(char c) { s += c; return *this; }
  String &operator+=(int v) { s += std::to_string(v); return *this; }
  bool operator==(const char *c) const { return s == c; }
  int indexOf(char c, int from = 0) const { return (int)s.find(c, from); }
  int indexOf(const String &t) const { return (int)s.find(t.s); }
  String substring(int a, int b) const { return String(s.substr(a, b - a)); }
  long toInt() const { return strtol(s.c_str(), nullptr, 10); }
  void toUpperCase() { for (char &c : s) c = (char)toupper(c); }
  void trim() {
    while (!s.empty() && isspace((unsigned char)s.back())) s.pop_back();
    while (!s.empty() && isspace((unsigned char)s.front())) s.erase(0, 1);
  }
  friend String operator+(const String &a, const String &b) { return String(a.s + b.s); }
  friend String operator+(const String &a, const char *b) { return String(a.s + b); }
  friend String operator+(const char *a, const String &b) { return String(a + b.s); }
};

struct HardwareSerial {
  int id;
  size_t rxCap = 256, txCap = 0;
  explicit HardwareSerial(int n) : id(n) {}
  void setRxBufferSize(size_t n) { rxCap = n; }
  void setTxBufferSize(size_t n) { txCap = n; }
  void begin(unsigned long baud, uint32_t config = SERIAL_8N1, int rx = -1, int tx = -1, bool invert = false);
  void end();
  void updateBaudRate(unsigned long baud);
  int available();
  int availableForWrite();
  int read();
  int peek();
  size_t readBytes(uint8_t *buf, size_t n);
  size_t write(const uint8_t *buf, size_t n);
  size_t write(uint8_t c) { return write(&c, 1); }
  size_t print(const char *s) { return write((const uint8_t *)s, strlen(s)); }
  size_t print(char c) { return write((uint8_t)c); }
  void flush() {}
};
extern HardwareSerial Serial, Serial1;

struct EspClass {
  uint32_t getCycleCount();
  uint32_t getCpuFreqMHz() { return 240; }
};
extern EspClass ESP;
