# ESP32 nodes: one radio protocol, updates over the air

Every ESP32 of the RaceLab radio network speaks the same protocol, from one library
(`lib/espnow_ota`): the CU's ESP32 (node 0, planned: `docs/superpowers/specs/2026-12-14-cu-espnow-design.md`)
and the cars' IMU nodes (1..8, `addons/imu_fusion/firmware/node`). The hub, the ESP32 on the computer's USB
(`addons/imu_fusion/firmware/receiver`), relays between the computer and the nodes.

What a node gets from the library:

- **Firmware updates over the radio**, from the computer through the hub: no cable, no screwdriver.
- **Its settings kept in the node**, changed over the radio without reflashing: its id (cars), its radio power.
- **A hello every 2 s** (id, firmware version, update state, radio power): the hub lists every node, even one
  that sends nothing else (a car whose sensor is dead).

## Using it

```bash
python tools/espnow_ota.py --list                                    # the nodes the hub hears
python tools/espnow_ota.py --node 1 path/to/firmware.bin             # update car 1
python tools/espnow_ota.py --node 1 --set-id 3                       # renumber it
python tools/espnow_ota.py --node 1 --tx-power 15                    # its radio power, in dBm (2..21)
```

The hub's port is found by itself (the one Espressif USB device), else `--port`. If RaceLab's imu plugin is
reading the hub, the tool switches it off for the update and back on after (one reader per serial port).

The firmware images are PlatformIO's `.pio/build/<env>/firmware.bin`. The hub itself is on USB: it is
flashed with `pio run -t upload`, like any board.

**Once per device, over USB**: the first image that contains the library. After that, only the radio.

## Safety

| What can go wrong | What happens | Checked on two ESP32-C3, 2026-12-16 |
|---|---|---|
| Power cut or link lost during the transfer | The image goes to the other flash slot; the running one is not touched: the node boots its old firmware. The tool gives up after ~10 s of silence and says so. Send again. | node restarted at 255 kB of 756: old firmware, retry OK; node silent at 126 kB: tool stopped after 10 s, node still on its old firmware |
| An image that breaks the radio | A new image must be confirmed by the hub (the tool's query) within 30 s of its first boot, else the bootloader goes back to the previous one by itself. | an image that cannot hear the hub (car node built with `-DOTA_TEST_DEAF`): back on the old one after 30 s |
| An image for another kind of device | Each image carries a marker of its kind (`RLROLE=imu-node;`, `RLROLE=cu-node;`): a node refuses an image without its own. The tool says it before sending. | a CU-marked image refused by a car |
| A damaged image | MD5 of the whole image, checked before the slot is switched. | wrong MD5 refused |

Two cars with the same id (both USB-flashed with the default `NODE_ID=1`) share one entry in the hub, which
cannot tell them apart: give each car its own `NODE_ID` at its USB flash.

Not protected: anyone with an ESP32 and this protocol within radio range could send a valid image. The
network is a private bench network (the design's non-goal: no encryption); revisit if it ever leaves the house.

## Speed

A 756 kB car image: **~50 s** from the start to the node confirmed on its new firmware (transfer ~40 s at
~19 kB/s, restart and confirmation ~8 s). One 240-byte chunk per radio round trip, each acknowledged by the
node with the offset it expects next (a lost or repeated chunk costs one round trip, never a corrupt image).

## Protocol (`lib/espnow_ota/espnow_ota.h`)

ESP-NOW unicast from the hub to the node, and back; first byte `0xB7` (IMU samples start with `0xA5`).

| Packet | Content | Reply |
|---|---|---|
| BEGIN | size, MD5 (hex) | status |
| DATA | offset, up to 240 bytes | status, next offset expected |
| END | — | status; then the node restarts on the new image |
| INFO | — | status, info text; confirms a new image |
| SETID | id 1..8 | status |
| SETTX | power in 0.25 dBm (8..84) | status |
| hello (node, broadcast, every 2 s) | info text, session 0 | — |

Info text: `id=1 built=Dec-16-2026_19:27:28 elf=2453b6af2dd9c670 part=app0 state=valid tx=15.0 RLROLE=imu-node;`
(`elf`: the first 8 bytes of the build's ELF SHA-256, also in the image at byte 176: the tool checks the node
runs exactly the image it sent).

Hub serial lines (USB, among the `I,`/`H,` IMU lines): the computer sends `O,<node>,<hex packet>`, the hub
answers `O,<node>,<hex reply>`, `O,<node>,timeout` or `O,<node>,unknown`; `O,?` lists the nodes heard
(`O,node,<id>,<mac>,seen=<ms since its last packet> <info>` lines, then `O,end`).

## Adding it to a firmware

```ini
; platformio.ini
lib_extra_dirs = <path to>/firmware/esp32/lib
; partitions: the default two-slot table. Never huge_app (one slot: no update over the air), and a partition
; table only changes over USB: pick it before the device's last USB flash.
```

```cpp
#include <espnow_ota.h>
extern "C" __attribute__((used)) const char RL_ROLE[] = "RLROLE=imu-node;";  // this firmware's kind
// after esp_now_init():
esp_now_register_recv_cb(onRecv);       // onRecv(...) { otaOnRecv(mac, data, len); ... }
otaInit(RL_ROLE, getId, setId);         // id kept in NVS by the firmware
// in loop():
otaLoop();
```
