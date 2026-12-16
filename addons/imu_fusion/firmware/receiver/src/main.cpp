// RaceLab IMU receiver: ESP-NOW packets in, text lines on USB serial out (SPEC §2).
#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <espnow_ota.h>  // OTA_MAGIC and the reply layout: the hub relays updates to the nodes (firmware/esp32/README.md)

#ifndef WIFI_CHANNEL
#define WIFI_CHANNEL 1  // must equal the nodes'
#endif

struct __attribute__((packed)) Packet {
  uint8_t magic;
  uint8_t node;
  uint16_t seq;
  uint32_t t_us;
  int16_t a[3];
  int16_t g[3];
};
static_assert(sizeof(Packet) == 20, "packet must be 20 bytes");

// Single-producer (WiFi task) / single-consumer (loop) ring; if full, the packet is dropped
// (and then shows up as a seq gap -> "lost"). The radio callback never waits on the USB.
static const int RING = 128;
static Packet ring[RING];
static volatile uint32_t head = 0, tail = 0;

// Each node's MAC, learnt from its packets: the update relay talks to it by id (0 = the CU, 1..8 = cars).
static uint8_t node_mac[9][6];
static volatile bool node_known[9];
static volatile uint32_t node_seen[9];  // millis() of its last packet
static char node_info[9][sizeof(OtaReply::info)];  // its last hello: version, update state
// The update reply being waited for (one at a time: the host sends the next request after it).
static uint8_t ota_reply[sizeof(OtaReply)];
static volatile int ota_reply_len = 0;

#if ESP_ARDUINO_VERSION_MAJOR >= 3
static void onRecv(const esp_now_recv_info_t *info, const uint8_t *data, int len) {
  const uint8_t *mac = info->src_addr;
#else
static void onRecv(const uint8_t *mac, const uint8_t *data, int len) {
#endif
  if (len >= (int)sizeof(OtaHdr) && data[0] == OTA_MAGIC && (data[1] & OTA_REPLY)) {
    // A node's info (0 = the CU): learn where it is. Any length: older and newer nodes may have a shorter or a
    // longer info field than this hub.
    const OtaReply *r = (const OtaReply *)data;
    const int at = offsetof(OtaReply, info);
    int n = len - at < (int)sizeof node_info[0] - 1 ? len - at : (int)sizeof node_info[0] - 1;
    int id = n > 3 && !strncmp(r->info, "id=", 3) ? atoi(r->info + 3) : -1;
    if (id >= 0 && id <= 8) {
      memcpy(node_mac[id], mac, 6);
      memcpy(node_info[id], r->info, n);
      node_info[id][n] = 0;
      node_known[id] = true;
      node_seen[id] = millis();
    }
    if (r->h.session == 0) return;  // a hello, not an answer
    if (ota_reply_len == 0) {  // a longer reply (newer node) is cut: status and offset come first
      int k = len < (int)sizeof ota_reply ? len : (int)sizeof ota_reply;
      memcpy(ota_reply, data, k);
      ota_reply_len = k;
    }
    return;
  }
  if (len != sizeof(Packet) || data[0] != 0xA5 || data[1] < 1 || data[1] > 8) return;
  memcpy(node_mac[data[1]], mac, 6);
  node_known[data[1]] = true;
  node_seen[data[1]] = millis();
  if (head - tail >= RING) return;
  memcpy(&ring[head % RING], data, sizeof(Packet));
  head = head + 1;
}

static int hexval(char c) { return c <= '9' ? c - '0' : (c | 0x20) - 'a' + 10; }

// Host -> hub: "O,<node>,<hex packet>" sends an update packet to that node and waits for its answer:
// "O,<node>,<hex reply>" or "O,<node>,timeout". "O,?" lists the nodes heard:
// "O,node,<id>,<mac>,seen=<ms ago> <its info>", then "O,end".
static void otaCommand(char *line) {
  if (line[2] == '?') {
    for (int i = 0; i <= 8; i++)
      if (node_known[i]) {
        const uint8_t *m = node_mac[i];
        Serial.printf("O,node,%d,%02x:%02x:%02x:%02x:%02x:%02x,seen=%lu %s\n", i, m[0], m[1], m[2], m[3], m[4],
                      m[5], (unsigned long)(millis() - node_seen[i]), node_info[i]);
      }
    Serial.println("O,end");
    return;
  }
  char *hex = strchr(line + 2, ',');
  int node = atoi(line + 2);
  if (!hex || node < 0 || node > 8 || !node_known[node]) {
    Serial.printf("O,%d,unknown\n", node);
    return;
  }
  hex++;
  uint8_t pkt[sizeof(OtaData)];
  int n = 0;
  for (; hex[0] && hex[1] && n < (int)sizeof pkt; hex += 2) pkt[n++] = (uint8_t)(hexval(hex[0]) << 4 | hexval(hex[1]));
  if (!esp_now_is_peer_exist(node_mac[node])) {
    esp_now_peer_info_t p = {};
    memcpy(p.peer_addr, node_mac[node], 6);
    p.channel = 0;
    p.ifidx = WIFI_IF_STA;
    esp_now_add_peer(&p);
  }
  for (int attempt = 0; attempt < 8; attempt++) {  // unicast: the radio retries too; a flash erase can take a while
    ota_reply_len = 0;
    esp_now_send(node_mac[node], pkt, n);
    for (uint32_t t0 = millis(); millis() - t0 < 250;) {
      const OtaHdr *rh = (const OtaHdr *)ota_reply, *qh = (const OtaHdr *)pkt;
      if (ota_reply_len && rh->type == (qh->type | OTA_REPLY) && rh->session == qh->session) {
        Serial.printf("O,%d,", node);
        for (int i = 0; i < ota_reply_len; i++) Serial.printf("%02x", ota_reply[i]);
        Serial.print("\n");
        ota_reply_len = 0;
        return;
      }
      delay(1);
    }
  }
  Serial.printf("O,%d,timeout\n", node);
}

static void readHost() {
  static char line[2 * sizeof(OtaData) + 16];
  static int n = 0;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      line[n] = 0;
      if (n > 2 && line[0] == 'O' && line[1] == ',') otaCommand(line);
      n = 0;
    } else if (n < (int)sizeof line - 1) {
      line[n++] = c;
    }
  }
}

void setup() {
  setCpuFrequencyMhz(80);  // plenty for the relay, and a cooler board (its 3.3 V regulator sits by the USB-C)
  Serial.setRxBufferSize(2048);  // an update line is ~500 characters
  Serial.begin(921600);
  Serial.setTxTimeoutMs(0);  // no host reading: drop output instead of stalling
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
  esp_wifi_set_channel(WIFI_CHANNEL, WIFI_SECOND_CHAN_NONE);
  if (esp_now_init() != ESP_OK) {
    Serial.println("#esp-now init failed");
    return;
  }
  esp_now_register_recv_cb(onRecv);
  Serial.printf("#racelab-imu receiver, channel %d, 921600 baud\n", WIFI_CHANNEL);
}

void loop() {
  readHost();
  static uint16_t last[9];
  static bool seen[9];
  static uint32_t n = 0, lost = 0, tH = millis();

  while (tail != head) {
    Packet p;
    memcpy(&p, &ring[tail % RING], sizeof p);
    tail = tail + 1;
    n++;
    if (seen[p.node]) {
      uint16_t gap = (uint16_t)(p.seq - last[p.node] - 1);
      if (gap < 1000) lost += gap;  // a huge "gap" is a node reboot, not loss
    }
    seen[p.node] = true;
    last[p.node] = p.seq;
    char line[96];
    int k = snprintf(line, sizeof line, "I,%u,%u,%lu,%d,%d,%d,%d,%d,%d\n", p.node, p.seq, (unsigned long)p.t_us,
                     p.a[0], p.a[1], p.a[2], p.g[0], p.g[1], p.g[2]);
    Serial.write((const uint8_t *)line, k);
  }
  if (millis() - tH >= 1000) {
    tH += 1000;
    Serial.printf("H,%lu,%lu,%lu\n", (unsigned long)micros(), (unsigned long)n, (unsigned long)lost);
    n = lost = 0;
  }
  delay(1);
}
