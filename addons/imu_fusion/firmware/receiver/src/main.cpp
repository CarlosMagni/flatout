// RaceLab IMU receiver: ESP-NOW packets in, text lines on USB serial out (SPEC §2).
#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>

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

#if ESP_ARDUINO_VERSION_MAJOR >= 3
static void onRecv(const esp_now_recv_info_t *, const uint8_t *data, int len) {
#else
static void onRecv(const uint8_t *, const uint8_t *data, int len) {
#endif
  if (len != sizeof(Packet) || data[0] != 0xA5 || data[1] < 1 || data[1] > 8) return;
  if (head - tail >= RING) return;
  memcpy(&ring[head % RING], data, sizeof(Packet));
  head = head + 1;
}

void setup() {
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
