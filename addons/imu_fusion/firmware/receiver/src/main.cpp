// RaceLab hub (was the IMU receiver): ESP-NOW packets in, text lines on USB serial out, and back (SPEC §2,
// firmware/esp32/README.md). Lines to the host, CU first:
//   C,<hex>    bytes from the CU, as the CU node sent them (one radio packet per line, lowercase hex)
//   I,...      an IMU sample of a car (SPEC §2)
//   H,...      health, every second
//   O,...      answers to update requests (below), #... comments
// Lines from the host:
//   C,<hex>    1..240 bytes for the CU (node 0), sent as one CU packet: whole frames per line, never half of one
//   O,...      update relay (otaCommand)
#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <espnow_ota.h>  // OTA_MAGIC and the reply layout: the hub relays updates to the nodes (firmware/esp32/README.md)
#include <cu_link.h>     // the CU packets: the hub relays the CU's serial line (firmware/esp32/README.md, "The CU node")
#include <hal/usb_serial_jtag_ll.h>

// The C3's USB serial (Arduino's HWCDC) arms its send interrupt only while it believes a host is there, and that
// belief drops now and then: what was written then waits in its buffer for the next write. Bench 2026-12-19: 16 % of
// the CU's replies reached the Mac 0.2-1 s late, always together with the next once-a-second H line. So after each
// batch, while bytes wait: a flush (an empty FIFO then sends a zero-length packet, whose end raises "FIFO empty")
// and the interrupt armed. Arming alone left 1 % stuck: the "empty" event fires on the change, not the state.
static int usb_free_idle;  // the send buffer's free space with nothing in it
static inline void usbKick() {
  if (Serial.availableForWrite() >= usb_free_idle) return;
  usb_serial_jtag_ll_txfifo_flush();
  usb_serial_jtag_ll_ena_intr_mask(USB_SERIAL_JTAG_INTR_SERIAL_IN_EMPTY);
}

#ifndef HUB_TX_QDBM
#define HUB_TX_QDBM 60  // 15 dBm, in 0.25 dBm steps, like the nodes
#endif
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

// CU -> host: the CU node's packets, one line each, written before any IMU line. Same single-producer ring as the
// IMU one; if full (loop() held up), the packet is lost and RaceLab resends on silence.
struct CuMsg {
  uint8_t n;
  uint8_t d[CUL_MAX];
};
static const int CU_Q = 16;
static CuMsg cu_q[CU_Q];
static volatile uint32_t cu_head = 0, cu_tail = 0;
static cul_rx_t from_cu;  // drops the CU node's radio retries
static cul_tx_t to_cu;    // our own session and sequence to the CU node

#if ESP_ARDUINO_VERSION_MAJOR >= 3
static void onRecv(const esp_now_recv_info_t *info, const uint8_t *data, int len) {
  const uint8_t *mac = info->src_addr;
#else
static void onRecv(const uint8_t *mac, const uint8_t *data, int len) {
#endif
  if (len > 0 && data[0] == CUL_MAGIC) {  // the CU's serial bytes
    int n = cul_take(&from_cu, data, len);
    if (n <= 0) return;  // a radio retry
    memcpy(node_mac[0], mac, 6);
    node_known[0] = true;
    node_seen[0] = millis();
    if (cu_head - cu_tail >= CU_Q) return;
    cu_q[cu_head % CU_Q].n = (uint8_t)n;
    memcpy(cu_q[cu_head % CU_Q].d, data + CUL_HDR, n);
    cu_head = cu_head + 1;
    return;
  }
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

#ifdef HUB_DEBUG
static volatile int dbg_last_status = -1;
static void onSent(const uint8_t *, esp_now_send_status_t s) { dbg_last_status = s; }
#endif

static void addPeer(const uint8_t *mac) {
  if (esp_now_is_peer_exist(mac)) return;
  esp_now_peer_info_t p = {};
  memcpy(p.peer_addr, mac, 6);
  p.channel = 0;  // the current one
  p.ifidx = WIFI_IF_STA;
  esp_now_add_peer(&p);
}

// The CU's lines to the host, called before every IMU line. Whole lines or none: a line that does not fit in the
// USB buffer (the host is not reading) is dropped, not cut (a cut line would also swallow the start of the next
// one) and not kept (it would reach the host stale); RaceLab resends on silence.
static void flushCu() {
  static char line[2 + 2 * CUL_MAX + 1];
  while (cu_tail != cu_head) {
    const CuMsg &m = cu_q[cu_tail % CU_Q];
    line[0] = 'C';
    line[1] = ',';
    cul_hex(m.d, m.n, line + 2);
    int k = 2 + 2 * m.n;
    line[k++] = '\n';
    if (Serial.availableForWrite() >= k) Serial.write((const uint8_t *)line, k);
    cu_tail = cu_tail + 1;
  }
  usbKick();
}

// Host -> CU: "C,<hex>", 1..240 bytes, one CU packet to node 0 (unicast: acknowledged and retried by the radio).
// Not sent before the CU node's first hello (its address) or if the line is not clean hex.
static void cuCommand(const char *hex) {
  uint8_t d[CUL_MAX], pkt[CUL_HDR + CUL_MAX];
  int n = cul_unhex(hex, d, CUL_MAX);
  if (n <= 0) {
    Serial.println("#C line refused: 1 to 240 bytes in hex");
    return;
  }
  if (!node_known[0]) {
    static uint32_t told;
    if (millis() - told >= 1000) {
      told = millis();
      Serial.println("#C line dropped: no CU node heard yet");
    }
    return;
  }
  addPeer(node_mac[0]);
  esp_err_t e = esp_now_send(node_mac[0], pkt, cul_pack(&to_cu, pkt, d, n));
#ifdef HUB_DEBUG
  const uint8_t *m = node_mac[0];
  delay(30);  // the radio's own retries: then the acknowledgement status of this packet
  Serial.printf("#dbg C sent to %02x:%02x:%02x:%02x:%02x:%02x: %s, delivered: %s\n", m[0], m[1], m[2], m[3], m[4],
                m[5], esp_err_to_name(e), dbg_last_status == 0 ? "yes (acked)" : dbg_last_status == 1 ? "NO (no ack)" : "?");
  dbg_last_status = -1;
#else
  (void)e;
#endif
}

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
  addPeer(node_mac[node]);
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
      flushCu();  // the CU's replies do not wait for a car's update
      delay(1);
    }
  }
  Serial.printf("O,%d,timeout\n", node);
}

// Host -> hub: "T,<power>" sets the hub's radio power now, in 0.25 dBm (8..80), until the next restart (bench: how
// much margin a link has). Answers "#tx <power>".
static void txCommand(const char *arg) {
  int q = atoi(arg);
  if (q < 8 || q > 80) {
    Serial.println("#T line refused: 8 to 80 (0.25 dBm steps)");
    return;
  }
  esp_wifi_set_max_tx_power((int8_t)q);
  int8_t now = 0;
  esp_wifi_get_max_tx_power(&now);
  Serial.printf("#tx %d\n", now);
}

static void readHost() {
  static char line[2 * sizeof(OtaData) + 16];  // a C line of 240 bytes is 482 characters
  static int n = 0;
  static bool cut = false;  // longer than the buffer: dropped whole, never sent in part
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      line[n] = 0;
      if (!cut && n > 2 && line[1] == ',') {
        if (line[0] == 'C') cuCommand(line + 2);
        else if (line[0] == 'T') txCommand(line + 2);
        else if (line[0] == 'O') otaCommand(line);
      }
      n = 0;
      cut = false;
    } else if (n < (int)sizeof line - 1) {
      line[n++] = c;
    } else {
      cut = true;
    }
  }
}

void setup() {
  setCpuFrequencyMhz(80);  // plenty for the relay, and a cooler board (its 3.3 V regulator sits by the USB-C)
  Serial.setRxBufferSize(2048);  // an update line is ~500 characters
  Serial.setTxBufferSize(4096);  // whole lines or none (flushCu): room for full C lines among the IMU ones
  Serial.begin(921600);
  Serial.setTxTimeoutMs(0);  // no host reading: drop output instead of stalling
  usb_free_idle = Serial.availableForWrite();
  WiFi.mode(WIFI_STA);
  radioPhy();  // long range received always, sent in a -DRADIO_LR build
  WiFi.disconnect();
  esp_wifi_set_ps(WIFI_PS_NONE);       // always listening
  esp_wifi_set_max_tx_power(HUB_TX_QDBM);  // never full power: C3 SuperMini boards transmit badly at 20 dBm (seen
                                           // 2026-12-19: a hub at the default 20 dBm was heard by nobody)
  esp_wifi_set_channel(WIFI_CHANNEL, WIFI_SECOND_CHAN_NONE);
  if (esp_now_init() != ESP_OK) {
    Serial.println("#esp-now init failed");
    return;
  }
  esp_now_register_recv_cb(onRecv);
#ifdef HUB_DEBUG
  esp_now_register_send_cb(onSent);
#endif
  do to_cu.session = (uint16_t)esp_random();  // random once the radio runs: a restart is a new session for the CU node
  while (to_cu.session == 0);
#ifdef RADIO_LR
  Serial.printf("#racelab-imu receiver, channel %d, 921600 baud, long range\n", WIFI_CHANNEL);
#else
  Serial.printf("#racelab-imu receiver, channel %d, 921600 baud\n", WIFI_CHANNEL);
#endif
}

void loop() {
  readHost();
  static uint16_t last[9];
  static bool seen[9];
  static uint32_t n = 0, lost = 0, tH = millis();

  for (;;) {
    flushCu();  // CU first, also between IMU lines
    if (tail == head) break;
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
    if (Serial.availableForWrite() >= k) Serial.write((const uint8_t *)line, k);  // whole lines or none
  }
  if (millis() - tH >= 1000) {
    tH += 1000;
    Serial.printf("H,%lu,%lu,%lu\n", (unsigned long)micros(), (unsigned long)n, (unsigned long)lost);
    n = lost = 0;
  }
  usbKick();  // the IMU lines and anything printed above
  delay(1);
}
