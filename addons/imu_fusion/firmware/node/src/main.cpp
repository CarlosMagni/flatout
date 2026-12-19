// RaceLab IMU node: MPU-6050 read at 500 Hz, the mean of 5 readings in each 100 Hz 20-byte packet
// (addons/imu_fusion/SPEC.md §1)
// over ESP-NOW (broadcast, no pairing) and/or a BLE GATT notify characteristic.
#include <Arduino.h>
#include <Wire.h>
#include <Preferences.h>
#include "config.h"

#if TRANSPORT & TR_ESPNOW
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <espnow_ota.h>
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

static bool mpuInit() {
  Wire.begin(PIN_SDA, PIN_SCL, 400000);
  Wire.setTimeOut(5);  // ms: never hang the loop on a stuck bus
  bool ok = mpuWrite(0x6B, 0x80);  // reset
  delay(100);
  ok &= mpuWrite(0x6B, 0x01);      // wake, clock = gyro X PLL
  ok &= mpuWrite(0x1A, 0x02);      // DLPF ~94 Hz accel / 98 Hz gyro: anti-aliasing for the 500 Hz reads
  ok &= mpuWrite(0x19, 1);         // sample rate 1 kHz / (1 + 1) = 500 Hz: the registers refresh as fast as we read
  ok &= mpuWrite(0x1B, 0x08);      // gyro  +-500 deg/s
  ok &= mpuWrite(0x1C, 0x08);      // accel +-4 g
  return ok;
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
  WiFi.mode(WIFI_STA);
  radioPhy();  // long range received always, sent in a -DRADIO_LR build
  WiFi.disconnect();
  esp_wifi_set_max_tx_power(TX_POWER_QDBM);
  esp_wifi_set_channel(WIFI_CHANNEL, WIFI_SECOND_CHAN_NONE);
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

static void transportSend(const Packet &p) {
#if TRANSPORT & TR_ESPNOW
  static const uint8_t bc[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  esp_now_send(bc, (const uint8_t *)&p, sizeof p);  // queued, returns at once; a failure is just a lost sample
#endif
#if TRANSPORT & TR_BLE
  if (bleUp) { bleChar->setValue((uint8_t *)&p, sizeof p); bleChar->notify(); }
#endif
}

void setup() {
  Serial.begin(115200);
  setCpuFrequencyMhz(80);  // enough for 100 Hz, saves battery
  loadId();
  transportInit();  // first: a node whose sensor is dead can still be updated
  mpu_ok = mpuInit();
  Serial.printf("#racelab-imu node %d ready%s\n", node_id, mpu_ok ? "" : ", no sensor yet");
}

void loop() {
#if TRANSPORT & TR_ESPNOW
  otaLoop();
#endif
  if (!mpu_ok) {  // no sensor answered at boot: try again every second, keep the radio side alive
    static uint32_t tryAt;
    if (millis() - tryAt < 1000) { delay(1); return; }
    tryAt = millis();
    mpu_ok = mpuInit();
    return;
  }
  static uint32_t next = micros() + READ_PERIOD_US;
  static uint16_t fails = 0;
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
  } else if (++fails == 250) {
    mpuInit();  // sensor dropped out for 0.5 s (brown-out / bumped wire): re-init
    fails = 0;
  }
  if (++reads < READS_PER_PACKET) return;
  // 2. every 5 read slots: send the mean, stamped at the middle of the readings it averages
  reads = 0;
  if (n == 0) return;
  Packet p;
  p.magic = 0xA5;
  p.node = node_id;
  p.t_us = t0 + (t - t0) / 2;
  for (int i = 0; i < 3; i++) { p.a[i] = (int16_t)(sa[i] / n); p.g[i] = (int16_t)(sg[i] / n); }
  n = 0;
  p.seq = seq++;
  transportSend(p);
}
