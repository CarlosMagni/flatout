// Host test of the car node's software I2C (addons/imu_fusion/firmware/node/src/soft_i2c.h): make -C firmware/esp32 test
// The bus is two wires that anybody can pull low, run one CPU cycle at a time (80 MHz); the simulated MPU-6050 sees nothing
// but their edges, as the real one. Every fault is tried all along a read, and after each the next read, 2 ms later, must
// be right. Prints the longest time of each case.
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define MPU_ADDR 0x68
static int pin_sda = 8, pin_scl = 9;
#define PIN_SDA pin_sda
#define PIN_SCL pin_scl

static int fails;
#define CHECK(c) do { if (!(c) && fails++ < 20) printf("FAIL line %d: %s\n", __LINE__, #c); } while (0)

// ---- time, wires, faults ----
typedef unsigned long long cyc;                    // CPU cycles, 80 per us
struct Span { cyc from, to; bool in(cyc t) const { return t >= from && t < to; } };
struct Wire { bool low, level; cyc freed; };       // low: pulled by the ESP
static cyc now, preempted;
static Wire sda, scl;
static int rise, sda_lag;                          // cycles a wire takes to rise once everybody has let it go; SDA's
                                                   // more than SCL's (GPIO8 also has the board's LED)
static int c_write = 5, c_look = 14, c_turn = 7;   // cycles of an access and its loop, from the compiled code
static bool clock_stopped;                         // the cycle counter stands still
static Span hold_sda, hold_scl;                    // held low from outside
static Span flip_sda, flip_scl;                    // noise: the sensor alone sees the wire the other way round
static long pulses, hidden;                        // SCL pulses so far, and the one that the sensor does not see
static long turns, preempt_at, abandon_at;         // accesses so far: one per turn of any waiting loop
static long looks, noisy_sda, noisy_scl;           // looks at the wires so far, and the one that sees a wire wrong
struct Abandoned {};                               // the ESP restarts in the middle of a transaction

// ---- the sensor ----
static uint8_t regs[128];
static bool present = true;
static int own = -1, own_step;                     // a register that keeps its own value, + own_step at each write; -1: that it
                                                   // does not acknowledge
static int writes, broken;                         // registers written; I2C's minimum times not kept (datasheet, fast mode)
static struct {
  enum { IDLE, RECEIVE, ACK, SEND } st;
  int what, n;                                     // receiving: 0 address, 1 register, 2 data; bits so far
  uint8_t sh, ptr;
  bool acked, c, d, low, next;                     // c, d: the wires as last seen; low: it pulls SDA; next: it is about to
  cyc next_at, c_rose, c_fell, d_moved, stopped;
} s;
#define KEEP(since, min) do { if (now - (since) < (min)) broken++; } while (0)

static void drive(bool bit) { s.next = !bit; s.next_at = now + 72; }  // its bit moves 0.9 us after SCL fell, the latest
static void send() { s.sh = regs[s.ptr++ & 127]; s.st = s.SEND; s.n = 0; drive(s.sh >> 7); }
static void sclFell() {
  if (s.st == s.RECEIVE && s.n == 8) {
    if (s.what == 0 && (s.sh >> 1 != MPU_ADDR || !present)) { s.st = s.IDLE; return; }
    if (s.what == 2) {
      if (s.ptr == own && own_step < 0) { s.st = s.IDLE; return; }
      if (s.ptr == own) regs[own] += own_step;
      else if (s.ptr < 0x3B || s.ptr > 0x60) { regs[s.ptr & 127] = s.sh; writes++; }  // the readings cannot be written
      s.ptr++;
    }
    s.st = s.ACK;
    drive(0);
  } else if (s.st == s.ACK) {
    drive(1);
    if (s.what == 1) s.ptr = s.sh;
    if (s.what == 0 && (s.sh & 1)) { send(); return; }
    s.what = s.what ? 2 : 1;
    s.st = s.RECEIVE;
    s.n = 0;
  } else if (s.st == s.SEND) {
    if (s.n < 8) drive(s.sh >> (7 - s.n) & 1);
    else if (s.n == 8) drive(1);                   // the ESP's acknowledge
    else if (s.acked) send();
    else { s.st = s.IDLE; drive(1); }              // refused: it leaves the bus until the next START
  }
}
static void sclRose(bool d) {
  if (s.st == s.RECEIVE && s.n < 8) { s.sh = (uint8_t)(s.sh << 1 | d); s.n++; }
  else if (s.st == s.SEND && s.n < 8) s.n++;
  else if (s.st == s.SEND && s.n == 8) { s.acked = !d; s.n = 9; }
}
static void sensor(bool c, bool d) {
  if (d != s.d) {
    if (s.c && c) {
      KEEP(s.c_rose, 48);
      if (!d) { KEEP(s.stopped, 104); s.st = s.RECEIVE; s.what = s.n = 0; }  // START
      else { s.st = s.IDLE; s.stopped = now; }                               // STOP
      drive(1);
    } else {
      KEEP(s.c_fell, 24);  // 0.3 us after SCL fell, for its slow edge
    }
    s.d_moved = now;
  }
  if (c != s.c) {
    if (c) { KEEP(s.c_fell, 104); KEEP(s.d_moved, 8); s.c_rose = now; sclRose(d); }
    else { KEEP(s.c_rose, 48); KEEP(s.d_moved, 48); s.c_fell = now; sclFell(); }
  }
  s.c = c;
  s.d = d;
}

static void wire(Wire &w, bool low, int slow) {
  if (low) { w.level = false; w.freed = now; }
  else if (now - w.freed >= (cyc)slow) w.level = true;
}
static void run(cyc n) {
  while (n--) {
    now++;
    if (s.low != s.next && now >= s.next_at) s.low = s.next;
    bool was = scl.level;
    wire(scl, scl.low || hold_scl.in(now), rise);
    wire(sda, sda.low || s.low || hold_sda.in(now), rise + sda_lag);
    if (scl.level && !was) pulses++;
    sensor((scl.level && pulses != hidden) != flip_scl.in(now), sda.level != flip_sda.in(now));
  }
}
static void spend(int n) {
  turns++;
  if (turns == abandon_at) throw Abandoned();
  if (turns == preempt_at) { run(1000); now += 240000 - 1000; preempted = 240000; }  // 3 ms: all is still after 12 us
  run((cyc)n);
}

// ---- what the header needs ----
#define SOFT_I2C_SIM
#define BIT_SDA (1u << pin_sda)
#define BIT_SCL (1u << pin_scl)
static void pull(uint32_t pins, bool low) {
  spend(c_write);
  if (pins & BIT_SDA) sda.low = low;
  if (pins & BIT_SCL) scl.low = low;
}
static void pinsLow(uint32_t pins) { pull(pins, true); }
static void pinsFree(uint32_t pins) { pull(pins, false); }
static uint32_t pinsRead() {
  spend(c_look);
  looks++;
  return (sda.level != (looks == noisy_sda) ? BIT_SDA : 0) | (scl.level != (looks == noisy_scl) ? BIT_SCL : 0) |
         ~(BIT_SDA | BIT_SCL);
}
static uint32_t cpuCycles() { spend(c_turn); return clock_stopped ? 0 : (uint32_t)now; }
static void pinsBegin() { pinsFree(BIT_SDA | BIT_SCL); }
#include "../../../addons/imu_fusion/firmware/node/src/soft_i2c.h"

// ---- the cases ----
static const uint8_t bursts[][BURST] = {
  // standing still, chip at 36.4 C: there a sensor that left the bus (0xFF) seems to have the right temperature
  {0x00, 0x1E, 0xFF, 0xC9, 0x1F, 0xD6, 0xFF, 0xD0, 0xFF, 0xF4, 0x00, 0x08, 0xFF, 0xFD, 0x00},
  // turning hard, 28 C
  {0x0B, 0xB8, 0xD8, 0xF0, 0x20, 0x11, 0xF4, 0xAA, 0x01, 0x40, 0xFE, 0x70, 0x55, 0xAA, 0x00}};
static const uint8_t *truth;
static double longest;  // us, in the current case
static long most;       // turns

static void quiet() {  // no fault any more, and 2 ms to the next read
  hold_sda = hold_scl = flip_sda = flip_scl = Span();
  preempt_at = abandon_at = noisy_sda = noisy_scl = 0;
  hidden = -1;
  clock_stopped = false;
  rise = 24;  // 0.3 us, the slowest I2C allows
  sda_lag = 0;
  run(2000);
  now += 158000;
}
// One read with the faults set by the caller. 0: refused, 1: accepted and right, -1: accepted and wrong.
static int reading() {
  uint8_t b[BURST];
  turns = looks = pulses = 0;
  preempted = 0;
  cyc t = now;
  bool ok = softRead(MPU_ADDR, 0x3B, b, BURST);
  double us = (double)(now - t - preempted) / 80;
  if (us > longest) longest = us;
  if (turns > most) most = turns;
  if (!ok || !burstGood(b)) return 0;
  return memcmp(b, truth, 14) ? -1 : 1;
}
static int refused, right, wrong;
static void after(int r) {  // counts what the read gave; the next one must be right
  (r ? r > 0 ? right : wrong : refused)++;
  quiet();
  double us = longest;
  long n = most;
  CHECK(reading() == 1);
  longest = us;
  most = n;
  quiet();
}
static void report(const char *name) {
  printf("  %-42s %4.0f us %5ld turns", name, longest, most);
  if (refused + right + wrong) printf("; %d right, %d refused, %d wrong ones taken", right, refused, wrong);
  puts("");
  CHECK(longest < 1000);
  longest = most = refused = right = wrong = 0;
}

static void all(int step) {  // step 1: everywhere; more: here and there
  // a good read: the right values, the wires left free, none of I2C's minimum times cut, however fast the code runs, how
  // slowly the wires rise, and with a cycle counter that stands still
  broken = 0;
  for (int speed = 0; speed < 3; speed++)
    for (int r = 0; r <= 80; r += 8) {
      if (speed == 0) { c_write = 1; c_look = 8; c_turn = 5; }
      clock_stopped = speed == 2;
      rise = r;
      CHECK(reading() == 1);
      CHECK(!sda.low && !scl.low);
      c_write = 5; c_look = 14; c_turn = 7;
      quiet();
    }
  CHECK(broken == 0);
  longest = most = 0;
  cyc t = now;
  CHECK(reading() == 1);
  const cyc length = now - t;
  const long all_turns = turns, all_looks = looks, all_pulses = pulses;
  report("a good read");
  quiet();

  present = false;
  int r = reading();
  present = true;
  after(r);
  CHECK(refused == 1);
  report("no acknowledge");

  // a wire held low from any moment on, for good or for 20 us
  static const char *held[] = {"SDA held low", "SCL held low", "SDA held low for 20 us", "SCL held low for 20 us"};
  for (int kind = 0; kind < 4; kind++) {
    for (cyc at = 0; at < length; at += 40 * step) {
      (kind & 1 ? hold_scl : hold_sda) = {now + at, kind & 2 ? now + at + 1600 : ~0ull};
      after(reading());
    }
    if (kind != 2) CHECK(wrong == 0);  // 20 us of SDA low are 7 bits of a value read as 0: nothing can tell
    report(held[kind]);
  }
  for (int slow = 0; slow < 1600; slow += 4 * step) { rise = slow; after(reading()); }  // the most it can be made to last
  CHECK(wrong == 0);
  report("SCL slower and slower to rise");

  // noise that only the sensor sees, at any moment: a pulse of 0.1 us on SCL (one clock too many), a clock missed, a pulse
  // on SDA (with SCL high: a START and a STOP)
  static const char *noise[] = {"one clock more seen by the sensor", "one clock less", "a pulse on SDA seen by the sensor"};
  for (int kind = 0; kind < 3; kind++) {
    for (long i = 0; i < (kind == 1 ? all_pulses : (long)length / 24); i += step) {
      Span pulse = {now + (cyc)i * 24, now + (cyc)i * 24 + 8};
      if (kind == 0) flip_scl = pulse;
      else if (kind == 1) hidden = i;
      else flip_sda = pulse;
      after(reading());
    }
    CHECK(wrong == 0);
    report(noise[kind]);
  }
  // noise at one of our own looks at the wires
  for (long i = 1; i <= all_looks; i += step) { noisy_sda = i; after(reading()); noisy_scl = i; after(reading()); }
  CHECK(wrong == 0);
  report("one of our looks sees a wire wrong");

  // a radio task takes the CPU for 3 ms at any moment: the same values, the minimum times still kept
  broken = 0;
  for (long i = 1; i <= all_turns; i += step) { preempt_at = i; sda_lag = i % 2 * 24; after(reading()); }
  CHECK(broken == 0 && !refused && !wrong);
  report("another task for 3 ms (not counted)");

  // the ESP restarts at any moment of a read or of a write: the init frees the bus, no register moves, and the first read
  // is right
  for (long i = 1; i <= all_turns; i += step)
    for (int write = 0; write < 2; write++) {
      uint8_t b[BURST];
      regs[0x1B] = 0;
      writes = turns = 0;
      abandon_at = i;
      try {
        if (write) softWrite(MPU_ADDR, 0x1B, 0x08);
        else softRead(MPU_ADDR, 0x3B, b, BURST);
      } catch (Abandoned &) {}
      sda.low = scl.low = false;
      int before = writes;
      quiet();
      softBegin();
      CHECK(writes == before && regs[0x1B] == (writes ? 0x08 : 0));
      after(reading());
    }
  CHECK(!refused && !wrong);
  report("restarted in the middle: the next read");
}

static const uint8_t wanted[][2] = {{0x6B, 0x01}, {0x6C, 0x00}, {0x1A, 0x02}, {0x19, 1}, {0x1B, 0x08}, {0x1C, 0x08}};
static int unlike() {  // registers that do not hold what they were given
  int k = 0;
  for (auto &r : wanted) k += regs[r[0]] != r[1];
  return k;
}
static bool setting() {
  for (auto &r : wanted) if (r[0] != own) regs[r[0]] = 0x40;
  cyc t = now;
  bool ok = softSet(MPU_ADDR, wanted, 6);
  double us = (double)(now - t) / 80;
  if (us > longest) longest = us;
  return ok;
}
static void settings() {  // softSet: never said good with another value in a register
  quiet();
  longest = 0;
  CHECK(setting() && !unlike());
  const cyc length = (cyc)(longest * 80);
  printf("softSet: %.0f us", longest);
  // the sensor alone sees a wire the other way round, for 1.2 to 20 us (a shift between the two grounds), at any moment
  static const int widths[] = {96, 160, 240, 400, 1600};
  for (int width : widths)
    for (cyc at = 0; at < length; at += 211) {
      quiet();
      (at & 1 ? flip_scl : flip_sda) = {now + at, now + at + width};
      CHECK(setting() && !unlike());
    }
  printf(", disturbed once %.0f us at most", longest);
  longest = 0;
  hold_scl = {now, ~0ull};
  CHECK(!setting());
  printf(", SCL held low %.0f us\n", longest);
  quiet();
  own = 0x19;  // a chip with a value of its own there: used as it is
  regs[own] = 7;
  CHECK(setting() && unlike() == 1);
  own_step = 1;  // another one each time: that is noise, never sure
  CHECK(!setting());
  own_step = -1;  // a write that never gets through: those after it were not done
  CHECK(!setting());
  own = -1;
  present = false;  // nobody: told at once, the boot does not wait (setup)
  longest = 0;
  CHECK(!setting() && longest < 1000);
  present = true;
}

static void believed() {  // burstGood by itself
  uint8_t b[BURST];
  memcpy(b, bursts[0], BURST);
  for (int i = 0; i < 5; i++) burstGood(b);  // whatever the reference was
  CHECK(burstGood(b));
  b[7] = 0x50;  // 0.3 degree less at once: taken
  CHECK(burstGood(b));
  b[6] = 0x01;  // 1.5 degrees more: refused 4 times, then taken for true
  for (int i = 0; i < 4; i++) CHECK(!burstGood(b));
  CHECK(burstGood(b) && burstGood(b));
  for (int v = 0; v <= 0xFF; v += 0xFF) {  // a dead bus is never taken, however long it lasts
    memset(b, v, BURST);
    for (int i = 0; i < 50; i++) CHECK(!burstGood(b));
  }
}

int main() {
  uint8_t b[BURST];  // burstGood's end mark. A chip that has 0xFF in 0x49 is read at once, also after a disturbed bit there
  memcpy(b, bursts[0], BURST);
  static const uint8_t ends[] = {0xFF, 0xFF, 0x7F, 0xFF, 0};
  for (uint8_t v : ends) { b[14] = v; CHECK(burstGood(b)); }
  b[14] = 0xFF;  // the others have said 0: refused, however dense the noise; but not for ever, in case it was the first chip
  for (int i = 0; i < 50; i++) CHECK(!burstGood(b));
  CHECK(burstGood(b) && burstGood(b));

  now = 1000000;
  for (int i = 0; i < 4; i++) {
    pin_sda = i < 2 ? 8 : 9;
    pin_scl = 17 - pin_sda;
    truth = bursts[i & 1];
    memcpy(regs + 0x3B, truth, BURST);
    quiet();
    softBegin();
    for (int k = 0; k < 5; k++) { quiet(); reading(); }  // another temperature: taken after 4 refusals
    longest = most = 0;
    printf("soft_i2c, SDA on GPIO%d, SCL on GPIO%d, %s\n", pin_sda, pin_scl, i & 1 ? "turning, 28 C" : "still, 36.4 C");
    all(i ? 23 : 3);  // all(1) for every place there is: 8 s
  }
  settings();
  believed();
  puts(fails ? "FAILED: soft_i2c" : "ok: soft_i2c");
  return fails != 0;
}
