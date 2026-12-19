// Firmware update over ESP-NOW, through the hub (docs: firmware/esp32/README.md).
//
// The node side: include this, call otaOnRecv() from the ESP-NOW receive callback and otaLoop() from loop().
// The image goes to the inactive OTA slot through the Arduino Update class (MD5 checked, boot slot switched only
// after a complete good image), and a new image must be confirmed by the hub (an INFO query) within
// OTA_CONFIRM_MS of its first boot, else the bootloader goes back to the previous one.
#pragma once
#include <stdint.h>
#include <esp_now.h>   // esp_wifi_config_espnow_rate
#include <esp_wifi.h>

// The radio of every RaceLab ESP-NOW device: it always receives Espressif's long range PHY (LR) next to b/g/n, and
// sends LR only in a -DRADIO_LR build (500 kbit/s: more range, less airtime). Any mix of LR and normal builds keeps
// talking. Call right after WiFi.mode(WIFI_STA): the ESP-NOW rate can only change while the radio is stopped.
inline void radioPhy() {
  esp_wifi_stop();
  esp_wifi_set_protocol(WIFI_IF_STA, WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G | WIFI_PROTOCOL_11N | WIFI_PROTOCOL_LR);
#ifdef RADIO_LR
  esp_wifi_config_espnow_rate(WIFI_IF_STA, WIFI_PHY_RATE_LORA_500K);
#endif
  esp_wifi_start();
}

#define OTA_MAGIC 0xB7  // IMU samples start with 0xA5: the two never mix
#define OTA_DATA_MAX 240
#define OTA_CONFIRM_MS 30000

enum : uint8_t { OTA_BEGIN = 1, OTA_DATA = 2, OTA_END = 3, OTA_INFO = 4, OTA_SETID = 5, OTA_SETTX = 6,
                 OTA_RESTART = 7,  // the node answers, then restarts 300 ms later (bench: boot time)
                 OTA_REPLY = 0x80 };
// reply status
enum : int8_t { OTA_OK = 0, OTA_ERR_ROLE = 1, OTA_ERR_BEGIN = 2, OTA_ERR_ORDER = 3, OTA_ERR_WRITE = 4,
                OTA_ERR_END = 5, OTA_ERR_SESSION = 6 };

struct __attribute__((packed)) OtaHdr {
  uint8_t magic, type;
  uint16_t session;
};
struct __attribute__((packed)) OtaBegin {  // hub -> node
  OtaHdr h;
  uint32_t size;
  char md5[32];  // hex, of the whole image
};
struct __attribute__((packed)) OtaData {  // hub -> node
  OtaHdr h;
  uint32_t off;
  uint8_t data[OTA_DATA_MAX];  // the packet's length tells how many
};
struct __attribute__((packed)) OtaReply {  // node -> hub
  OtaHdr h;        // type = request type | OTA_REPLY
  int8_t status;
  uint32_t next;   // the image offset the node expects next
  char info[112];  // INFO: "id=<n> built=<date_time> elf=<16 hex> part=<slot> state=<pending|valid> tx=<dBm>
                   // rst=<why>/<boots> <role>" (session 0 = the node's own broadcast "hello": one at boot, then
                   // every 2 s). rst: why this boot (P power-on, B brown-out, W watchdog, X crash, S software
                   // restart, U other) and how many boots so far (0..999, kept in NVS, counted after 1 s up).
                   // 111 characters at most with the longest role ("RLROLE=imu-node;"): nothing more fits.
};

// role_marker: a string that is in this firmware's image and in no other kind ("RLROLE=imu-node;"): an image
// without it is refused. get_id/set_id: the node's identity (NVS), reported by INFO, changed by SETID.
// Call after esp_now_init(): it also applies the radio power kept in NVS (SETTX, 0.25 dBm steps), if any.
void otaInit(const char *role_marker, uint8_t (*get_id)(), void (*set_id)(uint8_t));
bool otaOnRecv(const uint8_t *mac, const uint8_t *data, int len);  // true if it was an OTA packet
void otaLoop();
bool otaBusy();  // an update is being received
