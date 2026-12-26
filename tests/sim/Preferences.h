#pragma once
#include <map>
struct Preferences {                          // kept in memory: gone after a simulated reset
  std::map<std::string, uint32_t> m;
  uint32_t get(const char *k, uint32_t d) { return m.count(k) ? m[k] : d; }
  bool begin(const char *, bool) { return true; }
  void putUInt(const char *k, uint32_t v) { m[k] = v; }
  void putUChar(const char *k, uint8_t v) { m[k] = v; }
  void putBool(const char *k, bool v) { m[k] = v; }
  uint32_t getUInt(const char *k, uint32_t d) { return get(k, d); }
  uint8_t getUChar(const char *k, uint8_t d) { return (uint8_t)get(k, d); }
  bool getBool(const char *k, bool d) { return get(k, d) != 0; }
};
