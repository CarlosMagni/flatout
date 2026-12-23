// RaceLab hub (was the IMU receiver): ESP-NOW packets in, text lines on USB serial out, and back (SPEC §2,
// firmware/esp32/README.md). Lines to the host, CU first:
//   S,<hex>    the session and sequence number (4 + 4 hex digits) of the CU packet in the C line that follows:
//              what a host that reads two hubs needs to take each packet once
//   C,<hex>    bytes from the CU, as the CU node sent them (one radio packet per line, lowercase hex)
//   J,<hex>    a journal packet of the CU node, whole (cu_journal.h: the crossings it keeps until acknowledged)
//   I,...      an IMU sample of a car (SPEC §2), each once and in order, also those a later packet brought
//              (imu_link.h)
//   N,<node>,<seq>,<t_us>   a car that runs and whose sensor does not answer: that number has no sample (imu_link.h)
//   R,<node>,<seq>,<rssi>   how strongly packet <seq> of a car was heard, in dBm: once per packet, after its I or N line
//   V,<node>,<t_us>,<temperature>,<failed>   once a second, a car's chip in degrees C (nan: not known) and how many reads
//              of its sensor have failed since it booted
//   P,<node>,<seq>,<rssi>,<rate>,<hex>   the channel (CSI) of a packet, only after "P,1": 64 sub-carriers, two signed
//              bytes each (imaginary, real), 10 times a second and per car at most. <seq>: the last number heard from
//              it, this packet's or the one before; <rate>: the radio's code (0: 1 Mbit/s, 11: 6 Mbit/s)
//   H,...      health, every second (a listener: L,... with the same fields)
//   Q,<node>,<packets>,<recovered>,<lost>,<rssi>   per node heard in the last second: its packets, the samples a
//              later packet brought, those lost for good, its last signal in dBm (0: not known)
//   O,...      answers to update requests (below), #... comments
// Lines from the host:
//   C,<hex>    1..240 bytes for the CU (node 0), sent as one CU packet: whole frames per line, never half of one
//   J,<hex>    an ack packet for the CU node's journal, sent as it is
//   O,...      update relay (otaCommand)
//   P,1 P,0    measure the channel (P lines above; R lines then end with the packet's rate too), or not: off at each start
//
// Built with -DHUB_LISTENER (pio run -e listener) this is a second hub that only listens: placed elsewhere around
// the track, it gives the host what the main hub missed. It never transmits (no ESP-NOW, no acknowledgement: the
// radio is in promiscuous mode and only reads), prints the same lines except H (L instead: a RaceLab that does not
// know listeners never takes one for the hub) and takes no line from the host but P.
#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <espnow_ota.h>  // OTA_MAGIC and the reply layout: the hub relays updates to the nodes (firmware/esp32/README.md)
#include <cu_link.h>     // the CU packets: the hub relays the CU's serial line (firmware/esp32/README.md, "The CU node")
#include <cu_journal.h>  // the CU node's journal packets, relayed whole both ways
#include <imu_link.h>    // the cars' packets: each also carries the samples before it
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
struct Heard : Packet {
  int8_t rssi;  // of the packet it came in; 0: not known, or a sample that a later packet brought
  uint8_t rate;
  char kind;    // 'I': a sample; 'N': no values, the car's sensor does not answer; 'V': its vitals, in a[0] and a[1]
};
static Heard ring[RING];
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
  char kind;  // 'C': serial bytes (with their packet's session and seq), 'J': a journal packet, whole
  uint8_t n;
  uint16_t session, seq;
  uint8_t d[250];
};
static const int CU_Q = 16;
static CuMsg cu_q[CU_Q];
static volatile uint32_t cu_head = 0, cu_tail = 0;
static cul_rx_t from_cu;  // drops the CU node's radio retries
static cul_tx_t to_cu;    // our own session and sequence to the CU node
static iml_rx_t imu_rx[9];  // per car: the last sample printed
// per node, since the last Q line: packets heard, samples brought by a later packet, samples lost, last signal
static volatile uint16_t q_rx[9], q_rec[9], q_lost[9];
static volatile int8_t q_rssi[9];

// The channel of the cars' packets (CSI), if the host asked for it. Same kind of ring as the others.
struct Csi {
  uint8_t node, rate;
  int8_t rssi;
  uint16_t seq;
  uint8_t d[128];
};
static const int CSI_Q = 8;
static Csi csi_q[CSI_Q];
static volatile uint32_t csi_head = 0, csi_tail = 0;
static volatile bool csi_on;

static void onCsi(void *, wifi_csi_info_t *c) {
  static uint32_t at[9];
  if (!csi_on || c->len < sizeof Csi::d || csi_head - csi_tail >= CSI_Q) return;
  int node = 1;
  while (node <= 8 && !(node_known[node] && !memcmp(node_mac[node], c->mac, 6))) node++;
  if (node > 8 || millis() - at[node] < 100) return;  // not a car, or already 10 a second
  at[node] = millis();
  Csi &q = csi_q[csi_head % CSI_Q];
  q.node = (uint8_t)node;
  q.rate = c->rx_ctrl.rate;
  q.rssi = c->rx_ctrl.rssi;
  q.seq = imu_rx[node].seq;
  memcpy(q.d, c->buf, sizeof q.d);
  if (c->first_word_invalid) memset(q.d, 0, 4);
  csi_head = csi_head + 1;
}

// A packet of the radio network, from the device `mac` (rssi: 0 = not known; rate: known if rssi is).
static void onPacket(const uint8_t *mac, const uint8_t *data, int len, int rssi, int rate) {
  if (len > 0 && (data[0] == CUL_MAGIC || data[0] == CUJ_MAGIC)) {  // from the CU node
#ifdef HUB_LISTENER  // which also hears the hub's own packets to the CU node: only the node's, known by its hello
    if (!node_known[0] || memcmp(mac, node_mac[0], 6)) return;
#endif
    CuMsg &m = cu_q[cu_head % CU_Q];
    int n = len;
    if (data[0] == CUL_MAGIC) {  // the CU's serial bytes
      n = cul_take(&from_cu, data, len);
      if (n <= 0) return;  // a radio retry
      data += CUL_HDR;
    } else if (len < CUJ_HDR || len > (int)sizeof m.d || data[1] != CUJ_JOURNAL) {
      return;
    }
    memcpy(node_mac[0], mac, 6);
    node_known[0] = true;
    node_seen[0] = millis();
    q_rx[0] = q_rx[0] + 1;
    q_rssi[0] = (int8_t)rssi;
    if (cu_head - cu_tail >= CU_Q) return;
    m.kind = n == len ? 'J' : 'C';
    m.n = (uint8_t)n;
    m.session = from_cu.session;
    m.seq = from_cu.seq;
    memcpy(m.d, data, n);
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
  // a car's samples: this packet's, and before it those of the packets missed that it still carries (imu_link.h)
  iml_out_t out[IML_MAX_K + 1];
  int lost, k = iml_unpack(imu_rx, data, len, out, &lost);
  char kind = 'I';
  if (k < 0) {
    if (iml_unblank(imu_rx, data, len, out, &lost)) kind = 'N';
    else if (iml_unvitals(data, len, out)) kind = 'V';
    else return;
    k = 1;
  }
  const int node = data[1] & 15;
  memcpy(node_mac[node], mac, 6);
  node_known[node] = true;
  node_seen[node] = millis();
  if (kind != 'V') {  // (no number: it says nothing about losses)
    q_rx[node] = q_rx[node] + 1;
    q_lost[node] = q_lost[node] + lost;
    q_rssi[node] = (int8_t)rssi;
  }
  if (k > 1) q_rec[node] = q_rec[node] + (k - 1);
  for (int i = 0; i < k && head - tail < RING; i++) {
    Heard &p = ring[head % RING];
    p.rssi = i == k - 1 && kind != 'V' ? (int8_t)rssi : 0;
    p.rate = (uint8_t)rate;
    p.kind = kind;
    p.magic = 0xA5;
    p.node = out[i].node;
    p.seq = out[i].seq;
    p.t_us = out[i].s.t_us;
    memcpy(p.a, out[i].s.v, sizeof p.a);
    memcpy(p.g, out[i].s.v + 3, sizeof p.g);
    head = head + 1;
  }
}

#ifdef HUB_LISTENER
// Every management frame on the channel (the neighbours' beacons too): ESP-NOW's are vendor action frames. 24
// bytes of 802.11 header (the sender's address at 10), category 127, Espressif's OUI, 4 random bytes, then one
// vendor element: 221, its length, the OUI again, type 4, version, and the ESP-NOW payload (length - 5 bytes).
static void onSniff(void *buf, wifi_promiscuous_pkt_type_t type) {
  if (type != WIFI_PKT_MGMT) return;
  const wifi_promiscuous_pkt_t *pkt = (const wifi_promiscuous_pkt_t *)buf;
  const uint8_t *f = pkt->payload;
  static const uint8_t oui[3] = {0x18, 0xFE, 0x34};
  const int len = pkt->rx_ctrl.sig_len;
  if (len < 39 || f[0] != 0xD0 || f[24] != 127 || memcmp(f + 25, oui, 3) || f[32] != 221 || f[33] < 5
      || memcmp(f + 34, oui, 3) || f[37] != 4 || 39 + f[33] - 5 > len) return;
  onPacket(f + 10, f + 39, f[33] - 5, pkt->rx_ctrl.rssi, pkt->rx_ctrl.rate);
}
#elif ESP_ARDUINO_VERSION_MAJOR >= 3
static void onRecv(const esp_now_recv_info_t *info, const uint8_t *data, int len) {
  onPacket(info->src_addr, data, len, info->rx_ctrl ? info->rx_ctrl->rssi : 0, info->rx_ctrl ? info->rx_ctrl->rate : 0);
}
#else
// This SDK's ESP-NOW does not say how strong the packet was, but the data it hands over lies in the radio's own buffer, not
// in a copy (read in libnet80211's ieee80211_recv_action_vendor_spec): after the 39 bytes of frame that onSniff
// checks one by one, and the header the radio puts before every frame. Believed only if that header has this very frame's
// length (its checksum, 4 bytes, included).
static void onRecv(const uint8_t *mac, const uint8_t *data, int len) {
  const wifi_promiscuous_pkt_t *pkt = (const wifi_promiscuous_pkt_t *)(data - 39 - sizeof(wifi_pkt_rx_ctrl_t));
  const bool known = pkt->payload[0] == 0xD0 && (int)pkt->rx_ctrl.sig_len == 39 + len + 4;
  onPacket(mac, data, len, known ? pkt->rx_ctrl.rssi : 0, known ? pkt->rx_ctrl.rate : 0);
}
#endif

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
  static char line[11 + 2 + 2 * sizeof(CuMsg::d) + 1];
  while (cu_tail != cu_head) {
    const CuMsg &m = cu_q[cu_tail % CU_Q];
    // S and C together or not at all: a C line never goes with another packet's numbers
    int k = m.kind == 'C' ? snprintf(line, 12, "S,%04x%04x\n", m.session, m.seq) : 0;
    line[k++] = m.kind;
    line[k++] = ',';
    cul_hex(m.d, m.n, line + k);
    k += 2 * m.n;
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

// Host -> CU node: "J,<hex>", an ack packet for the node's journal (cu_journal.h), sent as it is.
static void journalCommand(const char *hex) {
  uint8_t pkt[CUJ_ACK_LEN];
  if (cul_unhex(hex, pkt, sizeof pkt) != CUJ_ACK_LEN || pkt[0] != CUJ_MAGIC || pkt[1] != CUJ_ACK || !node_known[0]) return;
  addPeer(node_mac[0]);
  esp_now_send(node_mac[0], pkt, sizeof pkt);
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

// Host -> hub or listener: "P,1" measures the channel of the cars' packets from now on, "P,0" no longer. The radio gives it
// only for packets sent in OFDM, 6 Mbit/s and more (expected; firmware/bench_rates.py finds out), and only in promiscuous
// mode, where a listener always is and the main hub only for this.
static void csiCommand(bool on) {
#ifndef HUB_LISTENER
  const wifi_promiscuous_filter_t only_mgmt = {.filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT};
  esp_wifi_set_promiscuous_filter(&only_mgmt);
  if (on) esp_wifi_set_promiscuous(true);
#endif
  wifi_csi_config_t c = {};
  c.lltf_en = true;  // the 64 sub-carriers every OFDM packet has; as measured: not smoothed across them
  esp_err_t e = esp_wifi_set_csi_config(&c);
  if (e == ESP_OK) e = esp_wifi_set_csi_rx_cb(onCsi, nullptr);
  if (e == ESP_OK) e = esp_wifi_set_csi(on);
#ifndef HUB_LISTENER
  if (!on || e != ESP_OK) esp_wifi_set_promiscuous(false);
#endif
  csi_on = on && e == ESP_OK;
  Serial.printf("#channel measure %s%s%s\n", csi_on ? "on" : "off", e == ESP_OK ? "" : ": ", e == ESP_OK ? "" : esp_err_to_name(e));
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
      if (!cut && n == 3 && line[0] == 'P' && line[1] == ',') {
        csiCommand(line[2] == '1');
        n = 0;
        continue;
      }
#ifdef HUB_LISTENER  // receive only: nothing a host says makes it transmit
      static uint32_t told;
      if (n > 0 && millis() - told >= 1000) {
        told = millis();
        Serial.println("#listener: receive only, no line is taken");
      }
#else
      if (!cut && n > 2 && line[1] == ',') {
        if (line[0] == 'C') cuCommand(line + 2);
        else if (line[0] == 'J') journalCommand(line + 2);
        else if (line[0] == 'T') txCommand(line + 2);
        else if (line[0] == 'O') otaCommand(line);
      }
#endif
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
#ifdef HUB_LISTENER
  // No ESP-NOW at all: nothing here can send. Promiscuous mode hands over the frames addressed to others (the CU
  // node's unicast replies to the main hub) without acknowledging them: the radio only acknowledges its own.
  const wifi_promiscuous_filter_t only_mgmt = {.filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT};
  esp_wifi_set_promiscuous_filter(&only_mgmt);
  esp_wifi_set_promiscuous_rx_cb(onSniff);
  esp_wifi_set_promiscuous(true);
  esp_wifi_set_channel(WIFI_CHANNEL, WIFI_SECOND_CHAN_NONE);
  Serial.printf("#racelab-imu receiver, channel %d, 921600 baud, listener\n", WIFI_CHANNEL);
  return;
#endif
  if (esp_now_init() != ESP_OK) {
    Serial.println("#esp-now init failed");
    return;
  }
#ifndef HUB_LISTENER
  esp_now_register_recv_cb(onRecv);
#endif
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
    const Heard p = ring[tail % RING];
    tail = tail + 1;
    char line[112];
    int k;
    if (p.kind == 'V') {
      k = snprintf(line, sizeof line, "V,%u,%lu,%.1f,%u\n", p.node, (unsigned long)p.t_us,
                   p.a[0] == IML_NO_TEMP ? NAN : p.a[0] / 10.0, (uint16_t)p.a[1]);
    } else {
      n++;
      if (seen[p.node]) {
        uint16_t gap = (uint16_t)(p.seq - last[p.node] - 1);
        if (gap < 1000) lost += gap;  // a huge "gap" is a node reboot, not loss
      }
      seen[p.node] = true;
      last[p.node] = p.seq;
      k = p.kind == 'N' ? snprintf(line, sizeof line, "N,%u,%u,%lu\n", p.node, p.seq, (unsigned long)p.t_us)
                        : snprintf(line, sizeof line, "I,%u,%u,%lu,%d,%d,%d,%d,%d,%d\n", p.node, p.seq, (unsigned long)p.t_us,
                                   p.a[0], p.a[1], p.a[2], p.g[0], p.g[1], p.g[2]);
      if (p.rssi && csi_on) k += snprintf(line + k, sizeof line - k, "R,%u,%u,%d,%u\n", p.node, p.seq, p.rssi, p.rate);
      else if (p.rssi) k += snprintf(line + k, sizeof line - k, "R,%u,%u,%d\n", p.node, p.seq, p.rssi);
    }
    if (Serial.availableForWrite() >= k) Serial.write((const uint8_t *)line, k);  // whole lines or none
  }
  while (csi_tail != csi_head) {
    static char line[32 + 2 * sizeof(Csi::d)];
    const Csi &q = csi_q[csi_tail % CSI_Q];
    int k = snprintf(line, 32, "P,%u,%u,%d,%u,", q.node, q.seq, q.rssi, q.rate);
    cul_hex(q.d, sizeof q.d, line + k);
    k += 2 * sizeof q.d;
    line[k++] = '\n';
    if (Serial.availableForWrite() >= k) Serial.write((const uint8_t *)line, k);
    csi_tail = csi_tail + 1;
  }
  if (millis() - tH >= 1000) {
    tH += 1000;
#ifdef HUB_LISTENER
    Serial.printf("L,%lu,%lu,%lu\n", (unsigned long)micros(), (unsigned long)n, (unsigned long)lost);
#else
    Serial.printf("H,%lu,%lu,%lu\n", (unsigned long)micros(), (unsigned long)n, (unsigned long)lost);
#endif
    n = lost = 0;
    for (int i = 0; i <= 8; i++) {
      if (!q_rx[i]) continue;
      Serial.printf("Q,%d,%u,%u,%u,%d\n", i, q_rx[i], q_rec[i], q_lost[i], q_rssi[i]);
      q_rx[i] = q_rec[i] = q_lost[i] = 0;
    }
  }
  usbKick();  // the IMU lines and anything printed above
  delay(1);
}
