// Node side of the ESP-NOW firmware update (espnow_ota.h).
#include "espnow_ota.h"

#include <Arduino.h>
#include <Update.h>
#include <Preferences.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <esp_ota_ops.h>
#include <string.h>

// Arduino marks a new image valid at boot unless this says "later": we confirm it ourselves (otaLoop), so an
// image that cannot be updated any more goes back to the previous one.
extern "C" bool verifyRollbackLater() { return true; }

static const char *marker;
static size_t marker_len;
static uint8_t (*get_id)();
static void (*set_id)(uint8_t);

// One request at a time: the hub waits for each reply before the next (stop-and-wait). Filled in the Wi-Fi
// task (receive callback), emptied in loop(): flash is never written from the callback.
static uint8_t in_buf[sizeof(OtaData)];
static uint8_t in_mac[6];
static volatile int in_len = 0;  // 0 = empty

static bool active;              // an update in progress
static uint16_t session;
static uint32_t size, next;
static bool marker_seen;
static uint8_t tail[32];         // the image's last bytes, for a marker split across two packets
static size_t tail_len;
static bool pending;             // this image has not been confirmed yet
static bool done;                // a complete image was accepted: restart after the reply
static uint32_t last_rx;
static uint16_t boots;           // this boot's number (NVS), in the info

bool otaBusy() { return active; }

void otaInit(const char *role_marker, uint8_t (*getid)(), void (*setid)(uint8_t)) {
  marker = role_marker;
  marker_len = strlen(role_marker);
  get_id = getid;
  set_id = setid;
  esp_ota_img_states_t st;
  pending = esp_ota_get_state_partition(esp_ota_get_running_partition(), &st) == ESP_OK &&
            st == ESP_OTA_IMG_PENDING_VERIFY;
  Preferences p;  // the radio power set over the air wins over the firmware's own default
  p.begin("racelab", true);
  if (p.isKey("tx")) esp_wifi_set_max_tx_power((int8_t)p.getUChar("tx"));
  boots = (p.getUShort("boots", 0) + 1) % 1000;  // written back by otaLoop, off the boot path
  p.end();
}

static char resetLetter() {
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON: return 'P';
    case ESP_RST_BROWNOUT: return 'B';
    case ESP_RST_INT_WDT: case ESP_RST_TASK_WDT: case ESP_RST_WDT: return 'W';
    case ESP_RST_PANIC: return 'X';
    case ESP_RST_SW: return 'S';
    default: return 'U';
  }
}

bool otaOnRecv(const uint8_t *mac, const uint8_t *data, int len) {
  if (len < (int)sizeof(OtaHdr) || data[0] != OTA_MAGIC) return false;
  if (in_len == 0 && len <= (int)sizeof in_buf && !(data[1] & OTA_REPLY)) {
    memcpy(in_mac, mac, 6);
    memcpy(in_buf, data, len);
    in_len = len;  // last: loop() may take it now
  }
  return true;  // busy: dropped, the hub resends
}

static void scan_marker(const uint8_t *d, size_t n) {
  if (marker_seen || marker_len > sizeof tail) return;
  uint8_t w[sizeof tail + OTA_DATA_MAX];
  memcpy(w, tail, tail_len);
  memcpy(w + tail_len, d, n);
  size_t wn = tail_len + n;
  marker_seen = memmem(w, wn, marker, marker_len) != nullptr;
  tail_len = wn < marker_len - 1 ? wn : marker_len - 1;
  memcpy(tail, w + wn - tail_len, tail_len);
}

static void info(char *out, size_t n) {
  char elf[17] = "?";
  esp_ota_get_app_elf_sha256(elf, sizeof elf);
  const esp_partition_t *p = esp_ota_get_running_partition();
  char built[] = __DATE__ "_" __TIME__;  // "Dec 16 2026_19:14:04" -> "Dec-16-2026_19:14:04": one token
  for (char *c = built; *c; c++)
    if (*c == ' ') *c = '-';
  int8_t tx = 0;
  esp_wifi_get_max_tx_power(&tx);
  snprintf(out, n, "id=%u built=%s elf=%s part=%s state=%s tx=%.1f rst=%c/%u %s", get_id(), built, elf,
           p ? p->label : "?", pending ? "pending" : "valid", tx / 4.0, resetLetter(), boots, marker);
}

// At boot, then every 2 s, broadcast who we are (an INFO reply with session 0): the hub learns this node's MAC and version even
// when it sends nothing else (no sensor), and lists it.
static void hello() {
  static const uint8_t bc[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  if (!esp_now_is_peer_exist(bc)) {
    esp_now_peer_info_t p = {};
    memcpy(p.peer_addr, bc, 6);
    p.ifidx = WIFI_IF_STA;
    esp_now_add_peer(&p);
  }
  OtaReply r = {};
  r.h = {OTA_MAGIC, (uint8_t)(OTA_INFO | OTA_REPLY), 0};
  r.next = next;
  info(r.info, sizeof r.info);
  esp_now_send(bc, (const uint8_t *)&r, sizeof r);
}

static void reply(const OtaHdr &h, int8_t status) {
  if (!esp_now_is_peer_exist(in_mac)) {
    esp_now_peer_info_t p = {};
    memcpy(p.peer_addr, in_mac, 6);
    p.channel = 0;  // the current one
    p.ifidx = WIFI_IF_STA;
    esp_now_add_peer(&p);
  }
  OtaReply r = {};
  r.h = {OTA_MAGIC, (uint8_t)(h.type | OTA_REPLY), h.session};
  r.status = status;
  r.next = next;
  if (h.type == OTA_INFO) info(r.info, sizeof r.info);
  esp_now_send(in_mac, (const uint8_t *)&r, sizeof r);
}

static int8_t handle(const uint8_t *d, int len) {
  const OtaHdr &h = *(const OtaHdr *)d;
  switch (h.type) {
    case OTA_BEGIN: {
      if (len < (int)sizeof(OtaBegin)) return OTA_ERR_BEGIN;
      const OtaBegin &b = *(const OtaBegin *)d;
      if (active) Update.abort();
      active = false;
      next = 0;
      char md5[33];
      memcpy(md5, b.md5, 32);
      md5[32] = 0;
      if (!Update.begin(b.size) || !Update.setMD5(md5)) return OTA_ERR_BEGIN;
      active = true;
      session = h.session;
      size = b.size;
      marker_seen = false;
      tail_len = 0;
      return OTA_OK;
    }
    case OTA_DATA: {
      if (!active || h.session != session) return OTA_ERR_SESSION;
      const OtaData &p = *(const OtaData *)d;
      size_t n = len - offsetof(OtaData, data);
      if (p.off < next) return OTA_OK;           // a resend of what we have: say where we are
      if (p.off > next || n == 0 || next + n > size) return OTA_ERR_ORDER;
      scan_marker(p.data, n);
      if (Update.write((uint8_t *)p.data, n) != n) {
        Update.abort();
        active = false;
        return OTA_ERR_WRITE;
      }
      next += n;
      return OTA_OK;
    }
    case OTA_END: {
      if (!active || h.session != session) return next == size && size ? OTA_OK : OTA_ERR_SESSION;  // resent END
      active = false;
      if (!marker_seen) {
        Update.abort();
        return OTA_ERR_ROLE;  // not an image for this kind of device
      }
      done = Update.end();  // size and MD5 checked, boot slot switched
      return done ? OTA_OK : OTA_ERR_END;
    }
    case OTA_INFO:
      if (pending && esp_ota_mark_app_valid_cancel_rollback() == ESP_OK) pending = false;  // the hub hears us
      return OTA_OK;
    case OTA_SETID:
      if (len > (int)sizeof(OtaHdr) && d[sizeof(OtaHdr)] >= 1 && d[sizeof(OtaHdr)] <= 8) {
        set_id(d[sizeof(OtaHdr)]);
        return OTA_OK;
      }
      return OTA_ERR_BEGIN;
    case OTA_RESTART:
      done = true;  // otaLoop: reply, then restart
      return OTA_OK;
    case OTA_SETTX:  // radio power in 0.25 dBm (8..84 = 2..21 dBm), kept in NVS
      if (len > (int)sizeof(OtaHdr) && d[sizeof(OtaHdr)] >= 8 && d[sizeof(OtaHdr)] <= 84) {
        Preferences p;
        p.begin("racelab", false);
        p.putUChar("tx", d[sizeof(OtaHdr)]);
        p.end();
        esp_wifi_set_max_tx_power((int8_t)d[sizeof(OtaHdr)]);
        return OTA_OK;
      }
      return OTA_ERR_BEGIN;
  }
  return OTA_ERR_SESSION;
}

void otaLoop() {
  if (pending && millis() > OTA_CONFIRM_MS)
    esp_ota_mark_app_invalid_rollback_and_reboot();  // never heard from the hub: back to the previous image
  if (active && millis() - last_rx > 60000) {      // the hub went away mid-update
    Update.abort();
    active = false;
  }
  static uint32_t hello_at;
  static bool said, counted;
  if (!active && (!said || millis() - hello_at >= 2000)) {  // the first one at once: a reboot shows right away
    said = true;
    hello_at = millis();
    hello();
  }
  if (!counted && millis() > 1000) {  // a flash write: after the first packets, not before. A boot that dies within
    counted = true;                   // its first second is not counted.
    Preferences p;
    p.begin("racelab", false);
    p.putUShort("boots", boots);
    p.end();
  }
  if (in_len == 0) return;
  const OtaHdr h = *(const OtaHdr *)in_buf;
  int8_t st = handle(in_buf, in_len);
  last_rx = millis();
  reply(h, st);
  in_len = 0;
  if (done) {
    delay(300);  // let the reply go out
    ESP.restart();
  }
}
