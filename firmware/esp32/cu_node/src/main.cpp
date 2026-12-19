// RaceLab CU node: the ESP32-C3 inside the hardware-8 CU, in place of the Carrera AppConnect module. A transparent
// bridge between the CU's PC-unit serial port and the hub on the computer's USB, over ESP-NOW
// (firmware/esp32/README.md, "The CU node"; design: docs/superpowers/specs/2026-12-14-cu-espnow-design.md).
// Bytes from the CU go to the hub as they come, one packet per burst (cu_link.h); bytes from the hub go to the CU
// in order. Node 0 of the radio network, updated over the radio (espnow_ota).
//
// Phase 1. TODO phase 2 (design, "Channel"): the hub's beacon and the channel scan instead of the fixed channel,
// the faster ESP-NOW PHY rate, the switch to 115200 baud with the CU firmware.
#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <driver/gpio.h>
#include <espnow_ota.h>
#include <cu_link.h>

#ifndef CU_RX_PIN
#define CU_RX_PIN 3   // from the CU's TX (PA2, open drain): through a Schottky diode, cathode to the CU; pull-up here
#endif
#ifndef CU_TX_PIN
#define CU_TX_PIN 4   // to the CU's RX (PA3, 5 V tolerant), 3.3 V push-pull
#endif
#ifndef CU_BAUD
#define CU_BAUD 19200  // the CU's PC-unit port, 8N1
#endif
#ifndef WIFI_CHANNEL
#define WIFI_CHANNEL 1  // must equal the hub's
#endif
#ifndef TX_POWER_QDBM
#define TX_POWER_QDBM 60  // 15 dBm, in 0.25 dBm; the hub can change it (espnow_ota SETTX, kept in NVS)
#endif
#define HUB_SILENT_MS 1000  // no packet from the hub for this long: what it sent and the CU has not had is dropped

// What kind of firmware this is: an update image must carry the same marker (espnow_ota).
extern "C" __attribute__((used)) const char RL_ROLE[] = "RLROLE=cu-node;";
static uint8_t getId() { return 0; }  // the CU is node 0, always
static void setId(uint8_t) {}

// Hub -> CU: filled by the radio callback (Wi-Fi task), emptied into the UART by loop(). A packet goes in whole or
// not at all: the CU never gets half of a frame.
static const uint32_t RING = 2048;  // ~1 s of the CU's line
static uint8_t ring[RING];
static volatile uint32_t head, tail;
static cul_rx_t from_hub;
static uint8_t hub_mac[6];
static volatile bool hub_known;   // the hub has spoken: CU bytes before that go nowhere
static volatile uint32_t hub_ms;  // millis() of its last packet

static cul_tx_t to_hub;

#ifdef CU_DEBUG  // bench build: once a second on the USB console, what went each way (README "The CU node")
static volatile uint32_t dbg_hub_pkts, dbg_hub_bytes, dbg_rx_any, dbg_rx_magic;
static uint32_t dbg_to_cu, dbg_from_cu, dbg_sent;
#endif

static void cuPacket(const uint8_t *mac, const uint8_t *data, int len) {
#ifdef CU_DEBUG
  dbg_rx_any = dbg_rx_any + 1;
  dbg_rx_magic = len > 0 ? data[0] | (uint32_t)len << 8 : 0;
#endif
  if (otaOnRecv(mac, data, len)) return;
  int n = cul_take(&from_hub, data, len);
  if (n < 0) return;  // not a CU packet (a car's), or a radio retry
  memcpy(hub_mac, mac, 6);  // the latest wins: a swapped hub is followed
  hub_known = true;
  hub_ms = millis();
#ifdef CU_DEBUG
  dbg_hub_pkts = dbg_hub_pkts + 1;
  dbg_hub_bytes = dbg_hub_bytes + n;
#endif
  if ((uint32_t)n > RING - (head - tail)) return;  // full: lost like a radio packet, RaceLab resends on silence
  for (int i = 0; i < n; i++) ring[(head + i) % RING] = data[CUL_HDR + i];
  head = head + n;  // last: loop() may take them now
}

#if ESP_ARDUINO_VERSION_MAJOR >= 3
static void onRecv(const esp_now_recv_info_t *info, const uint8_t *data, int len) { cuPacket(info->src_addr, data, len); }
#else
static void onRecv(const uint8_t *mac, const uint8_t *data, int len) { cuPacket(mac, data, len); }
#endif

static void sendToHub(const uint8_t *data, int n) {
  uint8_t mac[6], pkt[CUL_HDR + CUL_MAX];
  memcpy(mac, hub_mac, 6);
  if (!esp_now_is_peer_exist(mac)) {
    esp_now_peer_info_t p = {};
    memcpy(p.peer_addr, mac, 6);
    p.channel = 0;  // the current one
    p.ifidx = WIFI_IF_STA;
    esp_now_add_peer(&p);
  }
  esp_now_send(mac, pkt, cul_pack(&to_hub, pkt, data, n));  // unicast: acknowledged, retried by the radio
}

void setup() {
  // GPIO3/4, not GPIO20/21: GPIO21 is the C3's console, where its ROM prints at every restart (README)
  Serial1.setRxBufferSize(1024);  // ~0.5 s of the CU's line: covers a flash write during an update
  Serial1.begin(CU_BAUD, SERIAL_8N1, CU_RX_PIN, CU_TX_PIN);
  // No pull on RX: the CU holds its TX high itself (~4.4 V at the pad, through R56 and D3) but its low is not 0 V
  // (a transistor and D3): the ESP's own ~45 k pull-up lifted that low into the undefined band through the divider,
  // and some 0 bits read as 1 (bench 2026-12-19: every reply came back garbled, always the same way)
  gpio_pullup_dis((gpio_num_t)CU_RX_PIN);
  gpio_pulldown_dis((gpio_num_t)CU_RX_PIN);
  Serial.begin(115200);
  setCpuFrequencyMhz(80);  // plenty for a 19200 baud bridge, and a cooler board inside the CU
  WiFi.mode(WIFI_STA);
  radioPhy();  // long range received always, sent in a -DRADIO_LR build
  WiFi.disconnect();
  esp_wifi_set_ps(WIFI_PS_NONE);  // the radio always listening: the hub talks to us whenever RaceLab does
  esp_wifi_set_max_tx_power(TX_POWER_QDBM);
  esp_wifi_set_channel(WIFI_CHANNEL, WIFI_SECOND_CHAN_NONE);
  if (esp_now_init() != ESP_OK) {
    Serial.println("#esp-now init failed");
    return;
  }
  esp_now_register_recv_cb(onRecv);
  otaInit(RL_ROLE, getId, setId);
  do to_hub.session = (uint16_t)esp_random();  // random once the radio runs; a restart is a new session for the hub
  while (to_hub.session == 0);
  Serial.printf("#racelab cu node, channel %d, CU port %d baud\n", WIFI_CHANNEL, CU_BAUD);
}

void loop() {
  otaLoop();

  // Hub -> CU, in order, never blocking: only what the UART's FIFO takes now. A hub silent for 1 s is gone: what
  // it sent and the CU has not had is dropped, nothing of our own is ever sent, and the CU's own C-table expiry
  // hands the cars back to their controllers (design: link lost = today's safety).
  uint32_t h = head;  // first: a packet the callback adds from here on is fresh (hub_ms too), never dropped
  if (millis() - hub_ms > HUB_SILENT_MS) tail = h;
  uint32_t t = tail;
  if (h != t) {
    uint32_t n = h - t, at = t % RING, room = Serial1.availableForWrite();
    if (n > RING - at) n = RING - at;  // up to the end of the ring, the rest next time
    if (n > room) n = room;
    size_t w = Serial1.write(ring + at, n);
    tail = t + w;
#ifdef CU_DEBUG
    dbg_to_cu += w;
#endif
  }

  // CU -> hub: what came in, one packet per burst (cul_flush_due)
  static uint8_t batch[CUL_MAX];
  static int bn;
  static uint32_t last_us;
  int k = Serial1.available();
  if (k > CUL_MAX - bn) k = CUL_MAX - bn;
  if (k > 0) {
    int r = Serial1.read(batch + bn, k);
    bn += r;
    last_us = micros();
#ifdef CU_DEBUG
    dbg_from_cu += r;
#endif
  }
  if (cul_flush_due(bn, micros(), last_us)) {
    if (hub_known) sendToHub(batch, bn);
#ifdef CU_DEBUG
    if (hub_known) dbg_sent += bn;
#endif
    bn = 0;
  }
#ifdef CU_DEBUG
  static uint32_t dbg_at;
  if (millis() - dbg_at >= 1000) {
    dbg_at = millis();
    uint8_t ch = 0;
    wifi_second_chan_t ch2;
    esp_wifi_get_channel(&ch, &ch2);
    wifi_ps_type_t ps;
    esp_wifi_get_ps(&ps);
    Serial.printf("#dbg channel %u ps %d | ", ch, (int)ps);
    Serial.printf("#dbg radio rx any: %lu (last magic %02lx len %lu) | hub: %lu pkts %lu B | to CU: %lu B | from CU: %lu B | sent to hub: %lu B | hub known %d | RX pin %d\n",
                  (unsigned long)dbg_rx_any, (unsigned long)(dbg_rx_magic & 0xFF), (unsigned long)(dbg_rx_magic >> 8),
                  (unsigned long)dbg_hub_pkts, (unsigned long)dbg_hub_bytes, (unsigned long)dbg_to_cu,
                  (unsigned long)dbg_from_cu, (unsigned long)dbg_sent, (int)hub_known, digitalRead(CU_RX_PIN));
  }
#endif
  delay(1);
}
