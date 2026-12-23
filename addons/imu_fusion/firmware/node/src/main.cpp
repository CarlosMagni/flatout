// RaceLab IMU node: MPU-6050 read at 500 Hz, the mean of 5 readings in each 100 Hz 20-byte packet
// (addons/imu_fusion/SPEC.md §1). Over ESP-NOW each packet also carries the IMU_REDUNDANCY samples before it
// (imu_link.h): a packet lost on the radio costs nothing while one of the next ones gets through. While the sensor does not
// answer, "no measure" packets take their place at the same pace: the car is still heard, and how strongly.
// over ESP-NOW (broadcast, no pairing) and/or a BLE GATT notify characteristic.
#include <Arduino.h>
#include <Preferences.h>
#include <esp_task_wdt.h>
#include "config.h"
#include "soft_i2c.h"
#if GUARD
extern "C" void guardStop();           // guard.c
extern "C" void guardFeed(bool wide);
#endif

#if TRANSPORT & TR_ESPNOW
#include <esp_event.h>
#include <esp_netif.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <espnow_ota.h>
#include <imu_link.h>
extern "C" void phy_bbpll_en_usb(bool en);
#endif
#if TRANSPORT & TR_BLE
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLE2902.h>
#endif

struct __attribute__((packed)) Packet {
  uint8_t magic;
  uint8_t node;
  uint16_t seq;
  uint32_t t_us;
  int16_t a[3];
  int16_t g[3];
};
static_assert(sizeof(Packet) == 20, "packet must be 20 bytes");  // ESP32-C3 is little-endian

static uint16_t seq = 0;
static bool mpu_ok;
static uint32_t mpu_at;  // millis() when the sensor was last configured
// The packets' clock starts from a random value at each boot. A car loses its power at every braid bounce and
// reboots: a clock restarting from 0 a moment after its last value looks like packets from the past (the
// fusion's clock map would need 2 s of difference to tell); a random jump cannot be mistaken (1 chance in 2000).
static uint32_t t_base;

#ifdef BOOT_TRACE  // bench build: where the boot time goes. The times (0.1 ms on micros(), which starts with the
// chip) of: 0 setup() entered, 1 sensor configured, 2 Wi-Fi started, 3 ESP-NOW and updates ready, 4 first good
// reading, 5 first packet; sent as the six values of a "node 8" packet next to each of the first 50 packets (the
// hub prints I,8,...).
static uint32_t tr[6];
#define TRACE(i) do { if (!tr[i]) tr[i] = micros(); } while (0)
#else
#define TRACE(i) do {} while (0)
#endif

// What kind of firmware this is: an update image must carry the same marker (espnow_ota), so a CU node image
// never lands on a car. `used`: kept in the image even though nothing reads it.
#ifdef BENCH_RATES
extern "C" __attribute__((used)) const char RL_ROLE[] = "RLROLE=bench;";
#else
extern "C" __attribute__((used)) const char RL_ROLE[] = "RLROLE=imu-node;";
#endif

// The car's id lives in NVS, so one image fits every car: NODE_ID (config.h) is only the first value, stored at
// the first boot; the hub can change it (espnow_ota SETID).
static uint8_t node_id = NODE_ID;
static uint8_t getId() { return node_id; }
static void setId(uint8_t id) {
  Preferences p;
  p.begin("racelab", false);
  p.putUChar("id", id);
  p.end();
  node_id = id;
}
static void loadId() {
  Preferences p;
  p.begin("racelab", false);
  if (p.isKey("id")) node_id = p.getUChar("id", NODE_ID);
  else p.putUChar("id", NODE_ID);
  p.end();
}

// ---- MPU-6050, registers directly ----
// reset: the chip's own reset first, 100 ms. Not at boot (every register we depend on is written below, whether
// the chip just powered up or kept our settings through an ESP restart: 100 ms sooner on the air), only when a
// running sensor stopped answering or lost its settings.
static bool mpuInit(bool reset) {
  softBegin();
  if (reset) {
    if (!softWrite(MPU_ADDR, 0x6B, 0x80)) return false;
    delay(100);
  }
  mpu_at = millis();
  static const uint8_t set[][2] = {
      {0x6B, 0x01},   // wake, clock = gyro X PLL
      {0x6C, 0x00},   // no axis in standby
      {0x1A, 0x02},   // DLPF ~94 Hz accel / 98 Hz gyro: anti-aliasing for the 500 Hz reads
      {0x19, 1},      // sample rate 1 kHz / (1 + 1) = 500 Hz: the registers refresh as fast as we read
      {0x1B, 0x08},   // gyro  +-500 deg/s
      {0x1C, 0x08}};  // accel +-4 g
  return softSet(MPU_ADDR, set, sizeof set / sizeof *set);
}

// The sensor lost its power and we did not (it then sleeps and answers every read with the same values)?
static bool mpuAsleep() {
  uint8_t v;
  for (int i = 0; i < 2; i++)  // two answers: one disturbed bit must not cost a reset, 140 ms without a reading
    if (!softRead(MPU_ADDR, 0x6B, &v, 1) || v == 0x01) return false;  // none: the failed reads' business (loop)
  return true;
}

// Burst from 0x3B: ax ay az temp gx gy gz, big-endian. Fills car-frame a[3], g[3]. False: no answer, or one that is not
// to be believed (burstGood).
static bool mpuRead(int16_t a[3], int16_t g[3]) {
  uint8_t b[BURST];
  if (!softRead(MPU_ADDR, 0x3B, b, BURST) || !burstGood(b)) return false;
  auto be = [&](int i) { return (int16_t)((b[i] << 8) | b[i + 1]); };
  const int16_t ca[3] = {be(0), be(2), be(4)}, cg[3] = {be(8), be(10), be(12)};
  static const int8_t axis[3] = CAR_AXIS, sign[3] = CAR_SIGN;
  for (int i = 0; i < 3; i++) {
    a[i] = (int16_t)(sign[i] * ca[axis[i]]);  // -(-32768) wraps; irrelevant at +-4 g in practice
    g[i] = (int16_t)(sign[i] * cg[axis[i]]);
  }
  return true;
}

// ---- the guard: the RTC watchdog, a last resort (-DGUARD=1) ----
#if GUARD
// Next to the motors the chip sometimes hangs: 9.22 s of silence each time. The watchdog of setup() asks for an interrupt
// at 3 s that is never served, resets the chip 6 s later, and it boots in 0.21 s. Or 6.5 to 6.9 s when it crashed: the
// crash handler hangs in its turn, until the RTC watchdog that it had set to 7 s.
// The guard is that RTC watchdog, on all the time: its own clock, no interrupt, a system reset 0.5 s after the last
// loop() whatever the CPU does. The crash handler leaves it as it is when it is already on. (Its clock is an RC, up to
// 10 % fast: 0.45 s. The longest thing done under it is a sensor reset, 0.1 s.)
// It must never cut a flash write: outside an update these are all in otaLoop() (a new image confirmed, the car's number,
// the boot count), where it waits 10 s.
// Nor keep a car from being updated over the radio. An update switches it off, from its first packet to the next boot: the
// one way back into a closed car must not depend on how this watchdog behaves. And after 3 watchdog resets in a row it stays
// off, and the car does what it did without it. 5 s of normal running, or a power cut, end the row. (So the row alone would
// not save an update: its transfer lasts longer than that. Of the 317 hangs in the recorded sessions, 313 would have found
// the guard on.) A new image that it resets before the hub has confirmed it goes back to the one before.
#define GUARD_KEY 0x47554152
RTC_NOINIT_ATTR static uint32_t guard_key, guard_resets;  // RTC memory: a reset leaves it as it is, a power cut does not
static bool guard_on;

static void guardInit() {  // decides for this boot; nothing runs before the first loop()
  esp_reset_reason_t why = esp_reset_reason();
  bool watchdog = why == ESP_RST_WDT || why == ESP_RST_TASK_WDT || why == ESP_RST_INT_WDT;
  if (guard_key != GUARD_KEY) guard_resets = watchdog ? 3 : 0;  // a watchdog reset, and the count is gone: this memory
  else if (watchdog) guard_resets++;                            // does not hold it, so no guard
  else if (why == ESP_RST_POWERON || why == ESP_RST_BROWNOUT) guard_resets = 0;
  guard_key = GUARD_KEY;
  guard_on = guard_resets < 3;
  guardStop();
}

// Once a millisecond, not at every turn of a loop() that spins: a hang that falls in the wide setting lasts as before.
static void guardedOtaLoop() {
  static uint32_t last;
  uint32_t ms = millis();
  if (ms == last) return;
  last = ms;
  if (guard_on) guardFeed(true);
  otaLoop();
  if (guard_on && otaBusy()) {  // an update begins (nothing is written yet)
    guardStop();
    guard_on = false;
  }
  if (guard_on && millis() - ms > 100) {  // a long flash write: the 0.5 s may be just about to end, and a feed takes a
    guardFeed(true);                      // few ticks to get there
    delay(2);
  }
  if (guard_on) guardFeed(false);
  if (ms > 5000) guard_resets = 0;  // (30 s: next to the motors the Audi hung every 10 to 25 s, and every fourth one cost 9 s again)
}
#endif

// ---- transports ----
#if TRANSPORT & TR_BLE
static BLECharacteristic *bleChar;
static volatile bool bleUp = false;
struct ServerCb : BLEServerCallbacks {
  void onConnect(BLEServer *) override { bleUp = true; }
  void onDisconnect(BLEServer *s) override { bleUp = false; s->getAdvertising()->start(); }
};
#endif

#if TRANSPORT & TR_ESPNOW
#if ESP_ARDUINO_VERSION_MAJOR >= 3
static void onRecv(const esp_now_recv_info_t *info, const uint8_t *data, int len) { otaOnRecv(info->src_addr, data, len); }
#else
static void onRecv(const uint8_t *mac, const uint8_t *data, int len) { otaOnRecv(mac, data, len); }
#endif
#endif

static void transportInit() {
#if TRANSPORT & TR_ESPNOW
  // The Wi-Fi driver directly, not Arduino's WiFi class: that one starts the radio, and radioPhy() must stop it
  // and start it again; it also creates network interfaces ESP-NOW never uses (13 ms of every boot, 38 kB).
  esp_netif_init();
  esp_event_loop_create_default();
  wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
  esp_wifi_init(&cfg);
  phy_bbpll_en_usb(true);  // as Arduino does: the C3's USB console stays up next to the radio
  esp_wifi_set_storage(WIFI_STORAGE_RAM);
  esp_wifi_set_mode(WIFI_MODE_STA);
  radioPhy();  // starts it; long range received always, sent in a -DRADIO_LR build
  esp_wifi_set_max_tx_power(TX_POWER_QDBM);
  esp_wifi_set_channel(WIFI_CHANNEL, WIFI_SECOND_CHAN_NONE);
  TRACE(2);
  if (esp_now_init() != ESP_OK) { Serial.println("#esp-now init failed"); return; }
  esp_now_peer_info_t p = {};
  memset(p.peer_addr, 0xFF, 6);  // broadcast: no pairing, no ack, never blocks
  p.channel = WIFI_CHANNEL;
  p.ifidx = WIFI_IF_STA;
  p.encrypt = false;
  esp_now_add_peer(&p);
#ifndef OTA_TEST_DEAF  // test build: a firmware that cannot hear the hub must roll back by itself (firmware/esp32/README.md)
  esp_now_register_recv_cb(onRecv);  // updates from the hub (espnow_ota)
#endif
  otaInit(RL_ROLE, getId, setId);
#endif
#if TRANSPORT & TR_BLE
  char name[24];
  snprintf(name, sizeof name, "racelab-imu-%d", node_id);  // its number now (flash), not the first one
  BLEDevice::init(name);
  BLEServer *srv = BLEDevice::createServer();
  srv->setCallbacks(new ServerCb());
  BLEService *svc = srv->createService("6e400001-b5a3-f393-e0a9-e50e24dcca9e");
  bleChar = svc->createCharacteristic("6e400003-b5a3-f393-e0a9-e50e24dcca9e", BLECharacteristic::PROPERTY_NOTIFY);
  bleChar->addDescriptor(new BLE2902());
  svc->start();
  BLEAdvertising *adv = BLEDevice::getAdvertising();
  adv->addServiceUUID("6e400001-b5a3-f393-e0a9-e50e24dcca9e");
  adv->start();
#endif
}

static uint32_t sent_at;  // micros() of the last packet of the cars' stream
static uint16_t bad_reads;  // reads of the sensor without an answer, or with one not to be believed, since the boot

#if TRANSPORT & TR_ESPNOW
static iml_tx_t history;  // the last samples sent, which the next packets carry again

static void radioSend(const uint8_t *pkt, int len) {
  static const uint8_t bc[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  // queued, returns at once; a failure is just a lost sample, 3 s of nothing but failures is a radio that will
  // not send again: restart
  static uint16_t bad;
  if (esp_now_send(bc, pkt, len) == ESP_OK) bad = 0;
  else if (++bad >= 300 && !otaBusy()) {
#if GUARD
    if (guard_on) guardFeed(true);  // it runs on through a restart, until the bootloader takes it over
#endif
    ESP.restart();
  }
}
#endif

// The sensor does not answer: this number has no sample. Called as often as one likes, sent at the pace of the samples.
static void noMeasure() {
#if TRANSPORT & TR_ESPNOW
  const uint32_t t = micros();
  if (t - sent_at < 9000) return;
  sent_at = t;
  uint8_t pkt[IML_BLANK];
  radioSend(pkt, iml_blank(&history, pkt, node_id, seq++, t_base + t));
#endif
}

// Once a second: how warm the chip is (does a car lose its packets as it warms up?) and how many reads have failed.
static void sayVitals() {
#if TRANSPORT & TR_ESPNOW
  static uint32_t at = (uint32_t)-1000;  // the first one at once
  if (millis() - at < 1000) return;
  at = millis();
  const float c = temperatureRead();  // the driver shares the chip's thermometer with the radio, which also uses it
  uint8_t pkt[IML_VITALS];
  radioSend(pkt, iml_vitals(pkt, node_id, t_base + micros(), c > -100 && c < 200 ? (int16_t)(c * 10) : IML_NO_TEMP, bad_reads));
#endif
}

#ifdef BENCH_RATES  // bench build for the spare board (no sensor), never a car: a car's packets, 5 s at the cars' rate, 1 Mbit/s,
// as node 7, then 5 s at 6 Mbit/s (OFDM) as node 8, and so on: same place, same power (firmware/bench_rates.py reads the hub)
static void benchRates() {
  static uint32_t next;
  static uint16_t n[2];
  static iml_tx_t sent[2];
  static int rate = -1;
  if ((int32_t)(micros() - next) < 0) return;
  next = micros() + 10000;
  const int r = millis() / 5000 % 2;
  if (r != rate) esp_wifi_config_espnow_rate(WIFI_IF_STA, r ? WIFI_PHY_RATE_6M : WIFI_PHY_RATE_1M_L);
  rate = r;
  iml_sample_t s = {};
  s.t_us = t_base + micros();
  s.v[2] = 8192;
  uint8_t pkt[IML_MAX];
  radioSend(pkt, iml_pack(&sent[r], pkt, (uint8_t)(7 + r), n[r]++, &s, IMU_REDUNDANCY));
}
#endif

// redundant: with the samples before it (the cars' stream; not the bench packets of BOOT_TRACE)
static void transportSend(const Packet &p, bool redundant = true) {
#if TRANSPORT & TR_ESPNOW
  uint8_t pkt[IML_MAX];
  int len = sizeof p;
  if (redundant) {
    iml_sample_t s;
    s.t_us = p.t_us;
    memcpy(s.v, p.a, sizeof p.a);
    memcpy(s.v + 3, p.g, sizeof p.g);
    len = iml_pack(&history, pkt, p.node, p.seq, &s, IMU_REDUNDANCY);
    sent_at = micros();
  } else {
    memcpy(pkt, &p, sizeof p);
  }
  radioSend(pkt, len);
#endif
#if TRANSPORT & TR_BLE
  if (bleUp) { bleChar->setValue((uint8_t *)&p, sizeof p); bleChar->notify(); }
#endif
}

void setup() {
  Serial.begin(115200);
  setCpuFrequencyMhz(80);  // enough for 100 Hz, saves battery
  TRACE(0);
  // A loop() that stops turning for 3 s (a hung bus driver, anything) restarts the node. The longest things it
  // does: checking a received image (~0.5 s), the 300 ms before a restart, a sensor reset (100 ms).
  esp_task_wdt_init(3, true);
  enableLoopWDT();
#if GUARD
  guardInit();
#endif
  loadId();
  mpu_ok = mpuInit(false);   // first: the sensor wakes and its filters settle while the radio starts (under 1 ms if it
  TRACE(1);                  // does not answer: a node whose sensor is dead can still be updated)
  transportInit();
  TRACE(3);
  t_base = esp_random();
  // Here for the first time, before the hub can confirm a new image: one that crashed on them would go back to the one before.
  sayVitals();
  noMeasure();
  Serial.printf("#racelab-imu node %d ready%s\n", node_id, mpu_ok ? "" : ", no sensor yet");
}

void loop() {
#if GUARD
  guardedOtaLoop();
#elif TRANSPORT & TR_ESPNOW
  otaLoop();
#endif
  sayVitals();
#ifdef BENCH_RATES
  benchRates();
  return;
#endif
  if (!mpu_ok) {  // no sensor took its settings (still powering up?): try again 20 times a second, keep the radio
    noMeasure();
    static uint32_t tryAt;  // side alive
    if (millis() - tryAt < 50) { delay(1); return; }
    tryAt = millis();
    mpu_ok = mpuInit(false);
    return;
  }
  // A sensor that just woke up gives wrong values for ~30 ms (seen: the first 3 packets after its reset, gyro
  // hundreds of counts off): nothing is read before 40 ms. At boot the radio takes longer than that to start.
  if (millis() - mpu_at < 40) { noMeasure(); delay(1); return; }
  static uint32_t next = micros() + READ_PERIOD_US;
  static uint8_t fails = 0, tries = 0;  // reads in a row without an answer; re-inits in a row without a read
  static int32_t sa[3], sg[3];  // sums of the readings of the current packet
  static uint32_t t0 = 0;       // time of its first reading
  static uint8_t n = 0;         // readings summed
  static uint8_t reads = 0;     // read slots used (a failed read still uses one: packets stay at 100 Hz)
  // Pace on micros(); spin the last part of the wait. delay(1) ends at the next tick, 1 ms at most: over 1100 us it
  // cannot be late. (It was 1500: a read now keeps the CPU for about 450 us, the loop would hardly ever sleep.)
  int32_t wait = (int32_t)(next - micros());
  if (wait > 1100) { delay(1); return; }
  if (wait > 0) return;
  next += READ_PERIOD_US;
  if ((int32_t)(micros() - next) > 0) next = micros() + READ_PERIOD_US;  // fell behind: resync, don't burst

  // 1. read
  int16_t a[3], g[3];
  uint32_t t = micros();
  if (mpuRead(a, g)) {
    if (n == 0) { t0 = t; for (int i = 0; i < 3; i++) sa[i] = sg[i] = 0; }
    for (int i = 0; i < 3; i++) { sa[i] += a[i]; sg[i] += g[i]; }
    n++;
    fails = 0;
    tries = 0;
    TRACE(4);
  } else if (bad_reads++, ++fails == 10) {
    // The sensor stopped answering, or says nothing that can be believed: a knock on a wire, a dip of its supply. Each
    // failed read has freed the bus and lasted under 1 ms, so these 10 are the 20 ms they are meant to be (with the
    // chip's own I2C one read could block for 1 s and count as one: this was never reached). Writing the settings again
    // should be enough (then the 40 ms wake above; expected, not measured: every recovery recorded so far had the
    // reset); the chip's own reset (100 ms) only every 8th try. Settings that do not get through are written again
    // above, and so are those that do not read back (softSet): a sensor half set, with another range, is not read.
    mpu_ok = mpuInit(++tries % 8 == 0);
    fails = 0;
    n = reads = 0;  // the readings from before the hole are not averaged with those from after it
    return;
  }
  if (++reads < READS_PER_PACKET) return;
  // 2. every 5 read slots: send the mean, stamped at the middle of the readings it averages
  reads = 0;
  if (n == 0) { noMeasure(); return; }
  Packet p;
  p.magic = 0xA5;
  p.node = node_id;
  p.t_us = t_base + t0 + (t - t0) / 2;
  for (int i = 0; i < 3; i++) { p.a[i] = (int16_t)(sa[i] / n); p.g[i] = (int16_t)(sg[i] / n); }
  n = 0;
  p.seq = seq++;
  transportSend(p);
  TRACE(5);
#ifdef BOOT_TRACE
  if (seq <= 50) {
    Packet q = p;
    q.node = 8;
    q.t_us = micros();
    for (int i = 0; i < 3; i++) { q.a[i] = (int16_t)(tr[i] / 100); q.g[i] = (int16_t)(tr[3 + i] / 100); }
    transportSend(q, false);
  }
#endif
#ifdef TEST_HANG  // bench build: 20 s after a software restart, loop() stops for 15 s: the watchdog must restart
  // the node (rst=W in its hello) after 3 s, the guard after 0.5 s. Once: the next boot is not a software restart. It stops
  // in the middle of a read, the worst moment: SCL, GPIO9, the boot strap, is low, and the sensor is sending.
  if (esp_reset_reason() == ESP_RST_SW && millis() > 20000) {
    if (softOpen(MPU_ADDR, 0x3B) && softStart()) softSend(MPU_ADDR << 1 | 1);
    while (millis() < 35000) {}
  }
#endif
  static uint8_t since;  // once a second
  if (++since >= 100) {
    since = 0;
    if (mpuAsleep()) mpu_ok = mpuInit(true);
  }
}
