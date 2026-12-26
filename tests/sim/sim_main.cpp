// Runs the real uart_bridge.ino on a PC, for tests (see tests/simboard.py).
//
//   USB side      a pseudo-terminal; its name is printed on stderr as "PORT <name>"
//   device side   stdin = what the device sends, stdout = what the device receives
//   GPIO inputs   SIM_WAVE=<file>: "<initial levels>" then "<cycle> <pin> <level>"
//                 lines, counted from the firmware's first look at the pins
//   SIGUSR1       resets the ESP32: the firmware restarts, the USB port stays open
//
// Modelled because bugs depended on it: bounded UART buffers that drop bytes
// when full, pinMode() cutting off the UART that owns a pin, and the TX pin
// showing the GPIO output latch while its UART is stopped (reported on stderr
// as "TX_NOT_IDLE").
//
//   SIM_PACE=1    both UARTs run at their real speed (default: instant)
//   SIM_SPEED=N   clock speed outside captures (default 1)
//   SIM_REALTIME=1  captures take real time (default: as fast as possible)
//   SIM_BOOT=S    starting takes S seconds, and what the PC sends meanwhile is lost
#include "Arduino.h"

#include <atomic>
#include <chrono>
#include <deque>
#include <mutex>
#include <thread>
#include <vector>
#include <fcntl.h>
#include <poll.h>
#include <pty.h>
#include <signal.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <termios.h>
#include <unistd.h>

#include "driver/gpio.h"

static const uint64_t CYC_PER_MS = 240000;
static int ptyFd;
static bool pace, realtime;
static double speed;

static double wall() {
  using namespace std::chrono;
  return duration<double>(steady_clock::now().time_since_epoch()).count();
}
static void nap(double s) { if (s > 0) usleep((useconds_t)(s * 1e6)); }

// ---- clock: CPU cycles, moved on by loop() passes, delay() and pin reads ----
static uint64_t cycles;
static double lastWall;
static void followWall() {
  double w = wall();
  cycles += (uint64_t)((w - lastWall) * speed * 1000 * CYC_PER_MS);
  lastWall = w;
}
uint32_t millis() { return (uint32_t)(cycles / CYC_PER_MS); }
uint32_t EspClass::getCycleCount() { return (uint32_t)cycles; }
void delay(uint32_t ms) {
  static uint64_t startCycles = cycles;
  static double startWall = wall();
  cycles += ms * CYC_PER_MS;
  if (realtime) nap((cycles - startCycles) / 1000.0 / CYC_PER_MS - (wall() - startWall));
  lastWall = wall();
}

// ---- GPIO ----
struct Edge { uint64_t at; int pin, level; };
static std::vector<Edge> wave;
static size_t waveNext;
static uint32_t levels;
static uint64_t waveStart;
static bool waveRunning;
uint32_t simReadPins() {
  if (!waveRunning) { waveRunning = true; waveStart = cycles; }
  cycles += 48;                               // the real polling loop takes 0.1-0.2 us
  while (waveNext < wave.size() && wave[waveNext].at <= cycles - waveStart) {
    const Edge &e = wave[waveNext++];
    levels = e.level ? levels | (1u << e.pin) : levels & ~(1u << e.pin);
  }
  return levels;
}
static void loadWave(const char *path) {
  FILE *f = path ? fopen(path, "r") : nullptr;
  if (!f) { levels = 1u << 16; return; }      // nothing connected: RX pulled up
  Edge e;
  if (fscanf(f, "%u", &levels) != 1) exit(2);
  while (fscanf(f, "%lu %d %d", &e.at, &e.pin, &e.level) == 3) wave.push_back(e);
  fclose(f);
}

// ---- UARTs: 0 = USB, 1 = device ----
struct Port {
  std::mutex m;
  std::deque<uint8_t> rx;
  std::atomic<unsigned long> baud{0};         // 0 = stopped or cut off from its pins
  double txFreeAt = 0;                        // when everything written so far is sent
  int inFd = -1, outFd = -1, txPin = -1;
  bool invert = false;
} ports[2];
static unsigned latch[40];                    // GPIO output register: 0 after a reset
int gpio_set_level(gpio_num_t pin, unsigned level) { latch[pin] = level; return 0; }

HardwareSerial Serial(0), Serial1(1);
EspClass ESP;

static double byteTime(Port &p) { return pace && p.baud ? 10.0 / p.baud : 0; }

static void receive(HardwareSerial *s) {      // the wire and the interrupt handler
  Port &p = ports[s->id];
  uint8_t buf[64];
  double next = wall();
  for (;;) {
    ssize_t n = read(p.inFd, buf, pace ? 16 : sizeof(buf));
    if (n <= 0) { if (s->id == 1) return; usleep(1000); continue; }
    next = std::max(next, wall() - 0.01) + n * byteTime(p);         // catch up after a late wake-up
    nap(next - wall());
    std::lock_guard<std::mutex> l(p.m);
    for (ssize_t i = 0; i < n && p.baud; i++)
      if (p.rx.size() < s->rxCap + 128) p.rx.push_back(buf[i]);   // full: the byte is lost
  }
}
void HardwareSerial::begin(unsigned long baud, uint32_t, int, int tx, bool invert) {
  ports[id].baud = baud; ports[id].txPin = tx; ports[id].invert = invert;
}
void HardwareSerial::end() {
  Port &p = ports[id];
  if (p.baud && p.txPin >= 0 && latch[p.txPin] != (p.invert ? 0u : 1u)) fprintf(stderr, "TX_NOT_IDLE\n");
  p.baud = 0;
}
void HardwareSerial::updateBaudRate(unsigned long b) { ports[id].baud = b; }
int HardwareSerial::available() {
  std::lock_guard<std::mutex> l(ports[id].m);
  return (int)ports[id].rx.size();
}
int HardwareSerial::peek() {
  std::lock_guard<std::mutex> l(ports[id].m);
  return ports[id].rx.empty() ? -1 : ports[id].rx.front();
}
int HardwareSerial::read() { uint8_t c; return readBytes(&c, 1) ? c : -1; }
size_t HardwareSerial::readBytes(uint8_t *buf, size_t n) {
  Port &p = ports[id];
  std::lock_guard<std::mutex> l(p.m);
  n = std::min(n, p.rx.size());
  std::copy(p.rx.begin(), p.rx.begin() + n, buf);
  p.rx.erase(p.rx.begin(), p.rx.begin() + n);
  return n;
}
int HardwareSerial::availableForWrite() {
  Port &p = ports[id];
  double t = byteTime(p), queued = t ? std::max(0.0, p.txFreeAt - wall()) / t : 0;
  return std::max(0, (int)(txCap + 128 - queued));
}
size_t HardwareSerial::write(const uint8_t *buf, size_t n) {
  Port &p = ports[id];
  if (!p.baud) return 0;
  double t = byteTime(p);
  p.txFreeAt = std::max(p.txFreeAt, wall()) + n * t;
  nap(p.txFreeAt - wall() - (txCap + 128) * t);                   // full: wait for room
  for (size_t i = 0; i < n;) {
    ssize_t k = ::write(p.outFd, buf + i, n - i);
    if (k > 0) { i += k; continue; }
    pollfd f = {p.outFd, POLLOUT, 0};
    if (::poll(&f, 1, 500) <= 0) break;                           // nobody is reading
  }
  return n;
}
void pinMode(int pin, int) { if (pin == SOC_RX0 || pin == SOC_TX0) ports[0].baud = 0; }

// ---------------------------------------------------------------------------
#include "uart_bridge.ino"

static void boot(double seconds) {            // nobody listens yet
  uint8_t lost[64];
  for (double end = wall() + seconds; wall() < end;) {
    pollfd f = {ptyFd, POLLIN, 0};
    if (::poll(&f, 1, 5) > 0 && ::read(ptyFd, lost, sizeof(lost)) <= 0) usleep(1000);
  }
}

static void runFirmware() {
  prctl(PR_SET_PDEATHSIG, SIGKILL);
  signal(SIGUSR1, SIG_DFL);
  if (const char *s = getenv("SIM_BOOT")) boot(atof(s));
  loadWave(getenv("SIM_WAVE"));
  ports[0].inFd = ports[0].outFd = ptyFd;
  ports[1].inFd = 0; ports[1].outFd = 1;
  std::thread(receive, &Serial).detach();
  std::thread(receive, &Serial1).detach();
  lastWall = wall();
  setup();
  for (;;) {
    loop();
    followWall();
    if (!ports[0].rx.size() && !ports[1].rx.size()) usleep(200);
  }
}

int main() {
  const char *s = getenv("SIM_SPEED");
  speed = s ? atof(s) : 1;
  pace = getenv("SIM_PACE") != nullptr;
  realtime = getenv("SIM_REALTIME") != nullptr;
  int slave;                                  // kept open so the port never hangs up
  char name[128];
  if (openpty(&ptyFd, &slave, name, nullptr, nullptr)) return 1;
  termios t;
  tcgetattr(slave, &t); cfmakeraw(&t); tcsetattr(slave, TCSANOW, &t);
  signal(SIGPIPE, SIG_IGN);
  sigset_t set;
  sigemptyset(&set); sigaddset(&set, SIGUSR1); sigaddset(&set, SIGTERM);
  sigprocmask(SIG_BLOCK, &set, nullptr);
  fprintf(stderr, "PORT %s\n", name);
  for (;;) {
    pid_t child = fork();
    if (child == 0) { sigprocmask(SIG_UNBLOCK, &set, nullptr); runFirmware(); }
    int sig;
    sigwait(&set, &sig);
    kill(child, SIGKILL);
    waitpid(child, nullptr, 0);
    if (sig == SIGTERM) return 0;
    fprintf(stderr, "RESET\n");
  }
}
