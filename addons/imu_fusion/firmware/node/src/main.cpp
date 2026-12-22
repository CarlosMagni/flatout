// RaceLab IMU node: MPU-6050 read at 500 Hz, the mean of 5 readings in each 100 Hz 20-byte packet
// (addons/imu_fusion/SPEC.md §1). Over ESP-NOW each packet also carries the IMU_REDUNDANCY samples before it
// (imu_link.h): a packet lost on the radio costs nothing while one of the next ones gets through.
// over ESP-NOW (broadcast, no pairing) and/or a BLE GATT notify characteristic.
#include <Arduino.h>
#include <Wire.h>
#include <Preferences.h>
#include <esp_task_wdt.h>
#include "config.h"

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
extern "C" __attribute__((used)) const char RL_ROLE[] = "RLROLE=imu-node;";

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
static bool mpuWrite(uint8_t reg, uint8_t val) {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(reg);
  Wire.write(val);
  return Wire.endTransmission() == 0;
}

// A power cut can restart the ESP in the middle of a byte the sensor was sending: the sensor then holds SDA low
// and waits for clocks that never come, and no I2C start gets through. Clock SCL until it lets go (9 at most:
// one byte and its ack), then a STOP.
static void busRecover() {
  pinMode(PIN_SDA, INPUT_PULLUP);
  pinMode(PIN_SCL, OUTPUT_OPEN_DRAIN);
  digitalWrite(PIN_SCL, HIGH);
  for (int i = 0; i < 9 && !digitalRead(PIN_SDA); i++) {
    digitalWrite(PIN_SCL, LOW);
    delayMicroseconds(5);
    digitalWrite(PIN_SCL, HIGH);
    delayMicroseconds(5);
  }
  digitalWrite(PIN_SCL, LOW);  // STOP: SDA rises while SCL is high
  pinMode(PIN_SDA, OUTPUT_OPEN_DRAIN);
  digitalWrite(PIN_SDA, LOW);
  delayMicroseconds(5);
  digitalWrite(PIN_SCL, HIGH);
  delayMicroseconds(5);
  digitalWrite(PIN_SDA, HIGH);
  delayMicroseconds(5);
}

// reset: the chip's own reset first, 100 ms. Not at boot (every register we depend on is written below, whether
// the chip just powered up or kept our settings through an ESP restart: 100 ms sooner on the air), only when a
// running sensor stopped answering or lost its settings.
static bool mpuInit(bool reset) {
  Wire.end();
  busRecover();
  Wire.begin(PIN_SDA, PIN_SCL, 400000);
  Wire.setTimeOut(5);  // ms: never hang the loop on a stuck bus
  if (reset) {
    if (!mpuWrite(0x6B, 0x80)) return false;
    delay(100);
  }
  mpu_at = millis();
  return mpuWrite(0x6B, 0x01)     // wake, clock = gyro X PLL
      && mpuWrite(0x6C, 0x00)     // no axis in standby
      && mpuWrite(0x1A, 0x02)     // DLPF ~94 Hz accel / 98 Hz gyro: anti-aliasing for the 500 Hz reads
      && mpuWrite(0x19, 1)        // sample rate 1 kHz / (1 + 1) = 500 Hz: the registers refresh as fast as we read
      && mpuWrite(0x1B, 0x08)     // gyro  +-500 deg/s
      && mpuWrite(0x1C, 0x08);    // accel +-4 g
}

// The sensor lost its power and we did not (it then sleeps and answers every read with the same values)?
static bool mpuAsleep() {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(0x6B);
  if (Wire.endTransmission(false) != 0 || Wire.requestFrom((uint8_t)MPU_ADDR, (uint8_t)1) != 1) return false;
  return Wire.read() != 0x01;  // a read that fails is the failed reads' business (loop)
}

// 14-byte burst from 0x3B: ax ay az temp gx gy gz, big-endian. Fills car-frame a[3], g[3].
static bool mpuRead(int16_t a[3], int16_t g[3]) {
  Wire.beginTransmission(MPU_ADDR);
  Wire.write(0x3B);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((uint8_t)MPU_ADDR, (uint8_t)14) != 14) return false;
  uint8_t b[14];
  for (auto &x : b) x = Wire.read();
  auto be = [&](int i) { return (int16_t)((b[i] << 8) | b[i + 1]); };
  const int16_t ca[3] = {be(0), be(2), be(4)}, cg[3] = {be(8), be(10), be(12)};
  static const int8_t axis[3] = CAR_AXIS, sign[3] = CAR_SIGN;
  for (int i = 0; i < 3; i++) {
    a[i] = (int16_t)(sign[i] * ca[axis[i]]);  // -(-32768) wraps; irrelevant at +-4 g in practice
    g[i] = (int16_t)(sign[i] * cg[axis[i]]);
  }
  return true;
}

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

// redundant: with the samples before it (the cars' stream; not the bench packets of BOOT_TRACE)
static void transportSend(const Packet &p, bool redundant = true) {
#if TRANSPORT & TR_ESPNOW
  static const uint8_t bc[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  static iml_tx_t history;
  uint8_t pkt[IML_MAX];
  int len = sizeof p;
  if (redundant) {
    iml_sample_t s;
    s.t_us = p.t_us;
    memcpy(s.v, p.a, sizeof p.a);
    memcpy(s.v + 3, p.g, sizeof p.g);
    len = iml_pack(&history, pkt, p.node, p.seq, &s, IMU_REDUNDANCY);
  } else {
    memcpy(pkt, &p, sizeof p);
  }
  // queued, returns at once; a failure is just a lost sample, 3 s of nothing but failures is a radio that will
  // not send again: restart
  static uint16_t bad;
  if (esp_now_send(bc, pkt, len) == ESP_OK) bad = 0;
  else if (++bad >= 300 && !otaBusy()) ESP.restart();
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
  loadId();
  mpu_ok = mpuInit(false);   // first: the sensor wakes and its filters settle while the radio starts (5 ms each
  TRACE(1);                  // at most if it does not answer: a node whose sensor is dead can still be updated)
  transportInit();
  TRACE(3);
  t_base = esp_random();
  Serial.printf("#racelab-imu node %d ready%s\n", node_id, mpu_ok ? "" : ", no sensor yet");
}

void loop() {
#if TRANSPORT & TR_ESPNOW
  otaLoop();
#endif
  if (!mpu_ok) {  // no sensor answered at boot (still powering up?): try again 20 times a second, keep the radio
    static uint32_t tryAt;  // side alive
    if (millis() - tryAt < 50) { delay(1); return; }
    tryAt = millis();
    mpu_ok = mpuInit(false);
    return;
  }
  // A sensor that just woke up gives wrong values for ~30 ms (seen: the first 3 packets after its reset, gyro
  // hundreds of counts off): nothing is read before 40 ms. At boot the radio takes longer than that to start.
  if (millis() - mpu_at < 40) { delay(1); return; }
  static uint32_t next = micros() + READ_PERIOD_US;
  static uint8_t fails = 0, tries = 0;  // reads in a row without an answer; re-inits in a row without a read
  static int32_t sa[3], sg[3];  // sums of the readings of the current packet
  static uint32_t t0 = 0;       // time of its first reading
  static uint8_t n = 0;         // readings summed
  static uint8_t reads = 0;     // read slots used (a failed read still uses one: packets stay at 100 Hz)
  // Pace on micros(); spin the last part of the wait.
  int32_t wait = (int32_t)(next - micros());
  if (wait > 1500) { delay(1); return; }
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
  } else if (++fails == 10) {
    // The sensor stopped answering: a knock on a wire, a dip of its supply, the bus stuck in the middle of a byte.
    // Freeing the bus and writing the settings again should be enough (5 ms, then the 40 ms wake above; expected, not
    // measured: every recovery recorded so far had the reset), so it is done after 10 reads; the chip's own reset
    // (100 ms) only every 8th try. It was 250 reads, then the reset: the car
    // drove blind for 1.03 s each time, 490 times in 105 minutes on the Porsche, 17 % of its driving (2026-12-21).
    mpuInit(++tries % 8 == 0);
    fails = 0;
    n = reads = 0;  // the readings from before the hole are not averaged with those from after it
    return;
  }
  if (++reads < READS_PER_PACKET) return;
  // 2. every 5 read slots: send the mean, stamped at the middle of the readings it averages
  reads = 0;
  if (n == 0) return;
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
  // the node (rst=W in its hello) after 3 s. Once: the next boot is not a software restart.
  if (esp_reset_reason() == ESP_RST_SW && millis() > 20000) while (millis() < 35000) {}
#endif
  static uint8_t since;  // once a second
  if (++since >= 100) {
    since = 0;
    if (mpuAsleep()) mpuInit(true);
  }
}
