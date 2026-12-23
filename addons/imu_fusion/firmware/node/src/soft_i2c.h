// The node's I2C master, in software: the MPU-6050 is alone on its two wires (config.h, either way round).
// Why not the chip's own I2C: next to the motors its driver sometimes gets no interrupt and then waits 1000 ms, whatever
// Wire.setTimeOut() says (i2c_master_cmd_begin): 961 holes of 1.02 s in 36 recorded sessions, each of them ONE read.
// Here nothing waits for an interrupt and every wait is counted: no transaction lasts over about 1 ms, whatever the bus
// does. A radio task that preempts it only stretches a clock, which I2C allows.
// Test against a simulated sensor: make -C firmware/esp32 test (tests/test_soft_i2c.cpp).
#pragma once
#include <stdint.h>

#define SOFT_SDA (1u << PIN_SDA)
#define SOFT_SCL (1u << PIN_SCL)

#ifndef SOFT_I2C_SIM  // the test brings its own pins and its own clock
#include <Arduino.h>
#include <hal/cpu_ll.h>
#include <soc/gpio_struct.h>
// Open drain: "low" pulls the wire down, "free" leaves it to the pull-up and to the sensor.
static inline void pinsLow(uint32_t pins) { GPIO.out_w1tc.val = pins; }
static inline void pinsFree(uint32_t pins) { GPIO.out_w1ts.val = pins; }
static inline uint32_t pinsRead() { return GPIO.in.val; }
static inline uint32_t cpuCycles() { return cpu_ll_get_cycle_count(); }
static inline void pinsBegin() {
  pinsFree(SOFT_SDA | SOFT_SCL);  // before they become outputs: neither wire moves
  pinMode(PIN_SDA, OUTPUT_OPEN_DRAIN | PULLUP);
  pinMode(PIN_SCL, OUTPUT_OPEN_DRAIN | PULLUP);
}
#endif

// Looks at SCL that one transaction may spend waiting for it to rise, all its clocks together (about 3 each on a good
// bus). A count, not a time: a preemption of 3 ms must not look like a stuck bus.
#define SOFT_LOOKS 2000
static int soft_looks;
static uint32_t soft_edge;  // CPU cycle of the last edge of SCL

// Waits until n CPU cycles (80 MHz: setup()) after t. The turns are counted too, in case the cycle counter ever stood
// still: one takes over 4 cycles, so the count never cuts a wait short.
static inline __attribute__((always_inline)) void softHold(uint32_t t, uint32_t n) {
  for (uint32_t i = 0; i < n / 4 && cpuCycles() - t < n; i++) {}
}

static void softFall() {
  pinsLow(SOFT_SCL);
  soft_edge = cpuCycles();
}

// The low half of a clock: SDA takes its value (1 leaves it to the sensor), then SCL rises and is seen high. False:
// something holds SCL low.
static bool softRise(int bit) {
  softHold(soft_edge, 24);   // SDA moves 0.3 us after SCL fell, never next to its edge: that would be a START or a STOP
  if (bit) pinsFree(SOFT_SDA);
  else pinsLow(SOFT_SDA);
  uint32_t t = cpuCycles();
  softHold(soft_edge, 104);  // SCL low for 1.3 us, the sensor's minimum; its own bit is there after 0.9 us
  softHold(t, 40);           // and SDA settled for 0.5 us, also when a preemption came just before it moved
  pinsFree(SOFT_SCL);
  while (!(pinsRead() & SOFT_SCL))
    if (--soft_looks < 0) return false;
  soft_edge = cpuCycles();
  return true;
}

// One clock: puts a bit on SDA and returns the one seen there while SCL is high (sending a 1 is how a bit is read).
// -1: SCL is held low.
static int softClock(int bit) {
  if (!softRise(bit)) return -1;
  int ones = 0;
  for (int i = 1; i <= 3; i++) {   // SCL high for 0.6 us, its minimum; the majority of three looks, in place of the
    softHold(soft_edge, 16 * i);   // glitch filter of the chip's own I2C
    ones += (pinsRead() & SOFT_SDA) != 0;
  }
  softFall();
  return ones >= 2;
}

// START, at rest or again within a transaction: SDA falls while SCL is high. False: a wire is held low.
static bool softStart() {
  if (!softRise(1)) return false;
  softHold(soft_edge, 48);
  if (!(pinsRead() & SOFT_SDA)) return false;
  pinsLow(SOFT_SDA);
  softHold(cpuCycles(), 48);
  softFall();
  return true;
}

// SDA rises while SCL is high, then the 1.3 us of rest before the next START.
static void softRelease() {
  pinsFree(SOFT_SDA);
  softHold(cpuCycles(), 104);
}

static bool softStop() {
  if (!softRise(0)) return false;
  softHold(soft_edge, 48);
  softRelease();
  return pinsRead() & SOFT_SDA;
}

static bool softSend(uint8_t v) {
  for (int i = 7; i >= 0; i--)
    if (softClock(v >> i & 1) != (v >> i & 1)) return false;  // the wire does not say what we put on it
  return softClock(1) == 0;                                   // acknowledged
}

static bool softReceive(uint8_t *v, bool last) {
  int byte = 0;
  for (int i = 0; i < 8; i++) {
    int bit = softClock(1);
    if (bit < 0) return false;
    byte = byte << 1 | bit;
  }
  *v = byte;
  return softClock(last) == last;  // acknowledge every byte but the last
}

// Frees the bus: after a transaction that failed, and at every init (a power cut can restart the ESP in the middle of
// a byte the sensor was sending: it then holds SDA low and waits for clocks that never come). Clocks SCL until it lets
// go, 9 at most (one byte and its acknowledge), and none once SDA is high: clocks too many could end a byte the sensor
// was receiving, and write a register. Then START and STOP with SCL left high: if SCL fell again the sensor could put
// its next 0 on SDA, and no STOP would get through.
static void softFree() {
  soft_looks = 200;
  for (int i = 0; i < 10; i++) {
    if (!softRise(1)) return;
    softHold(soft_edge, 48);
    if (pinsRead() & SOFT_SDA) {
      pinsLow(SOFT_SDA);
      softHold(cpuCycles(), 48);
      softRelease();
      return;
    }
    if (i < 9) softFall();
  }
}

static void softBegin() {
  pinsBegin();
  softFree();
}

// START, the chip, the register.
static bool softOpen(uint8_t dev, uint8_t reg) {
  if (!(pinsRead() & SOFT_SDA)) softFree();  // SCL was held too when the last one failed: it could not be done then
  soft_looks = SOFT_LOOKS;
  return softStart() && softSend(dev << 1) && softSend(reg);
}

static bool softWrite(uint8_t dev, uint8_t reg, uint8_t val) {
  if (softOpen(dev, reg) && softSend(val) && softStop()) return true;
  softFree();
  return false;
}

static bool softRead(uint8_t dev, uint8_t reg, uint8_t *b, int n) {
  bool ok = softOpen(dev, reg) && softStart() && softSend(dev << 1 | 1);
  for (int i = 0; ok && i < n; i++) ok = softReceive(&b[i], i == n - 1);
  if (ok && softStop()) return true;
  softFree();
  return false;
}

// Writes n registers {register, value}, then reads them all back: noise can change a value, or the register it goes to, and
// the sensor acknowledges it all the same. What fails is done again, 2n tries in all; if one still says something else, the
// whole once more. False: not sure of them. But a register that says the same other value both times is how this chip is
// made: it is used as it is, for this must never silence a sensor.
static bool softSet(uint8_t dev, const uint8_t (*set)[2], int n) {
  int odd[2];  // the register that says something else (<< 8), and what it says
  for (int &o : odd) {
    int i = 0, tries = 2 * n;
    uint8_t v = 0;
    bool read = false;
    while (i < n && tries--) i += softWrite(dev, set[i][0], set[i][1]);
    if (i < n) return false;
    for (i = 0, tries = 2 * n; i < n && tries--;) i += (read = softRead(dev, set[i][0], &v, 1)) && v == set[i][1];
    if (i == n) return true;
    o = read ? i << 8 | v : -1;
  }
  return odd[0] == odd[1] && odd[0] >= 0;
}

// Is a burst of BURST bytes from register 0x3B to be believed? Accelerometer, temperature (bytes 6 and 7), gyro, then
// one byte more, 0x49: the sensor's own auxiliary bus, unused, always 0.
// Noise that adds or hides one clock puts the sensor one bit out of step. It then takes our next acknowledge for a
// refusal and leaves the bus: every byte after that reads 0xFF, the last one too. The temperature alone would not show
// it: 0xFFFF is 36.5 C, what a chip in a car may well have, and it says nothing of the gyro that comes after it.
#define BURST 15
static bool burstGood(const uint8_t *b) {
  static uint8_t left;     // readings that may still be refused for the 0xFF at their end
  static int16_t temp;     // the last one accepted, 340 per degree
  static uint8_t odd = 4;  // jumps refused in a row; 4: the next reading sets the reference, as at boot
  int same = 1;
  while (same < 14 && b[same] == b[0]) same++;
  if (same == 14 && (b[0] == 0xFF || b[0] == 0)) return false;  // nobody on the bus, or SDA held low
  // This chip has 0 there: 0xFF means that it left the bus. 50 in a row do not happen, even when noise spoils 3 readings out
  // of 4: it is then a chip that has 0xFF there, and one disturbed reading had said 0. It must not be silenced for that.
  if (b[14] == 0) left = 50;
  else if (b[14] == 0xFF && left) { left--; return false; }
  int16_t t = (int16_t)(b[6] << 8 | b[7]);
  if ((t > temp + 340 || t < temp - 340) && odd < 4) {  // over 1 degree in 2 ms is a disturbed bit; 5 in a row are a
    odd++;                                              // real change, which must never silence the sensor
    return false;
  }
  odd = 0;
  temp = t;
  return true;
}
