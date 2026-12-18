# One ESP-NOW network for the CU and the cars (design)

Date: 2026-12-14. Status: draft for the owner's review.

## Intent

Replace the Carrera AppConnect BLE module inside the hardware 8 CU (firmware/hw8, version 8400) with an
ESP32-C3, and put the CU and the cars' IMU nodes (addons/imu_fusion) on one ESP-NOW network that reaches the
computer through a single USB "hub" ESP32. RaceLab is the only client: no phone, no Carrera app.

Why: the BLE module is the bottleneck. Bench 2026-12-13/14 (RaceLab command to the throttle held by the CU,
median of 8): Carrera module ~470 ms (127 ms per exchange, one command at a time, letters filtered), Pico
controller interface 64 ms. Measured today between two ESP32-C3 (`~/Desktop/cu-hw8/esp-latency`):

| Link | Round trip median | p95 | Loss |
|---|---|---|---|
| ESP-NOW, receiver running nothing else | 2.0 ms | ~6 ms | 0 % |
| ESP-NOW, receiver also advertising BLE | 2.0 ms | ~6-12 ms | 3-17 % |
| Wi-Fi UDP Mac <-> ESP32 through the home box | 11.5 ms | 94 ms | 0.8 % |

ESP-NOW alone is the fastest and the steadiest; BLE on the same radio costs IMU packets; Wi-Fi through a box
has 100 ms spikes. So everything is ESP-NOW, and the Mac gets a USB hub.

## Goals

- RaceLab <-> CU over ESP-NOW: commands, status, bots (`C` table, no more `E`/F-block workaround), firmware
  OTA (~1 min instead of ~13).
- Cars' IMU nodes on the same network and hub as today's add-on receiver.
- The network finds a quiet channel by itself; every device finds the hub by itself.
- Link health visible in RaceLab: per device online/offline, RSSI, loss.
- Reversible: the CU can go back to the Carrera module in a minute (connector, no permanent solder on the
  UART path).

## Non-goals

- BLE in the CU, phone or Carrera-app compatibility (RaceLab only, owner 2026-12-14).
- Changing the CU's 75 ms rail cycle: the link gets fast, the per-car word cadence stays (a later topic).
- Multi-hub, mesh, encryption (single private bench network; revisit if it ever leaves the house).

## Anti-goals

- A CU that behaves differently from today on the track because of the radio (rails, sounds, controllers,
  lap counting, short-circuit protection must not change).
- A command executed twice because a radio retry delivered it twice.
- Bot latency that depends on how many IMU cars are running.

## Hardware

### Hub (computer side)
ESP32-C3 SuperMini on USB (native USB-CDC). Today's `cc:68:c7:f8:64:bc` (add-on receiver) becomes the hub.

### Inside the CU
- ESP32-C3 SuperMini, antenna clear of metal and of the supply parts, inside the plastic case.
- Power: MP1584 buck from the CU supply input (15-19 V) set to 3.3 V, into the ESP32's **3.3 pin** (bypasses
  its onboard LDO, which is what makes these boards hot). Not the CU's 5 V (IC4, linear: ~1.2 W more heat).
  Same hold-up rule as the cars is not needed: the CU supply does not bounce.
- UART on the PC-unit port, through a small connector so the Carrera module can be put back:

| CU | ESP32-C3 | Note |
|---|---|---|
| PA2, CU TX (pad 13 / R56) | GPIO20 (RX) | if the line is still pulled to ~5 V with the module out: series diode (cathode to the CU) and the ESP32's 3.3 V pull-up |
| PA3, CU RX (pad 14) | GPIO21 (TX) | 3.3 V push-pull, PA3 is 5 V tolerant |
| GND | G | |

- Open question to measure before soldering: R56's port-side voltage with the module unplugged (tells
  whether the 5 V pull-up is on the board or was the module's).
- Once the module is out for good, the CU firmware may drive PA2 push-pull and both ends move to 115200 baud
  (a frame drops from ~5 ms to under 1 ms). 19200 stays the fallback (bootloader, module).

### Cars
Unchanged wiring (IMU node, `addons/imu_fusion/firmware/node`). TX power raised from 8.5 to ~15 dBm
(`TX_POWER_QDBM 60`): track-powered, no battery to save; 20 dBm heats the SuperMini for little gain at 2-3 m.
The 100 uF hold-up capacitor goes back with 10-22 ohm in series (without it the CU's short detection tripped).

## Radio protocol

All devices: ESP-NOW, one channel, PHY rate raised from the default 1 Mbit/s (12-24 Mbit/s,
`esp_wifi_config_espnow_rate`) so ~600 packets/s use a few percent of airtime.

### Roles and addressing
- Hub: the coordinator. Broadcasts a beacon every ~100 ms: network id, channel, hub MAC, time.
- CU node: unicast to the hub (ESP-NOW MAC-level ACK and hardware retries).
- Car nodes: broadcast, no ACK (as today: a lost IMU packet is replaced 10 ms later).
- Device identity: CU = id 0; cars = their `NODE_ID` 1..8 (unchanged).

### CU link
- Transparent: each CU serial frame (`"<letter><params>$` one way, the replies the other way) travels as one
  ESP-NOW packet (250 bytes max: an OTA line of ~90 fits, no fragmentation).
- Each packet carries a sequence number; the receiver drops duplicates (a MAC retry whose ACK was lost).
- No application-level ACK/retry in the radio layer: the CU protocol is question-reply and RaceLab already
  resends on silence, as on a serial link.
- Lessons kept from the BLE work: the CU echoes the letter of parameter commands at once (V339); the bootloader
  does too. The bridge forwards bytes as they come, it does not reassemble frames.

### Channel
- Hub at start: scans 1, 6, 11 (non-overlapping), picks the quietest (Wi-Fi networks seen and noise), keeps it
  in flash.
- Nodes at start: try the last channel they knew (flash) first; else hop channels until they hear a beacon
  (~2 s worst case). Matters for the cars, which boot every time they are put on the track.
- Change: only between sessions, on sustained loss; the hub announces "moving to channel X" in its beacons for
  ~1 s, then moves; nodes that miss it rescan.

### Hub -> computer (USB serial)
One stream of typed text lines, CU first:
- `C,<hex or escaped bytes>` CU traffic (priority: queued ahead of everything else, in the hub and in RaceLab),
- `I,...` IMU packets (the add-on's existing format),
- `H,...` network health each second: channel, per device online, RSSI, received, lost.
RaceLab demultiplexes: CU lines to the CU link, I/H lines to the IMU add-on.

## RaceLab side

- New CU transport "espnow": opens the hub's serial port, speaks the CU protocol through `C` lines (behaves
  like the serial transport: `C` table for bots, real echo + `$`, OTA through `GB`/`E` lines at full speed).
- The IMU add-on reads the same port (I/H lines) instead of its own receiver; one process owns the port and
  hands the lines out (design detail for the plan: RaceLab owns it and forwards to the add-on, or the add-on
  connects through RaceLab's API).
- System > Connection shows the hub and each device's health.

## Approaches considered

| | Mac link | Cars | Hub on the Mac | Verdict |
|---|---|---|---|---|
| A. BLE in the CU | BLE (~15-30 ms, macOS) | ESP-NOW on the same C3 | no | rejected: 3-17 % IMU loss from radio sharing |
| B. Wi-Fi (UDP) in the CU | Wi-Fi via box or CU's AP | ESP-NOW on the same C3 | no | rejected: 94 ms p95 via the box; own AP cuts the Mac's internet |
| **C. All ESP-NOW + USB hub** | ESP-NOW | ESP-NOW | yes | **chosen**: ~1 ms, 0 % loss, no BLE, owner OK with one USB device |

Library: FBSeletronica/ESPNowProtocol was reviewed and not adopted (stop-and-wait ACK with 100 ms timeout, no
duplicate filtering, 32-byte payload); its ideas kept: discovery beacon, heartbeat, per-peer RSSI.

## Left to the builder (plan)

- Exact packet layouts of the beacon and the health line (the CU packet and the `C` lines: settled, below).
- How RaceLab and the IMU add-on share the hub port.
- Baud switch handshake between CU firmware and the CU node (keep 19200 as the fallback).

## Calls made in this design (owner to check)

- **Every ESP32 node updates over the radio** (owner, 2026-12-16: the CU first, the cars too, no screwdriver).
  One library for all nodes (`firmware/esp32/lib/espnow_ota`, `firmware/esp32/README.md`): image to the other
  slot through the hub, MD5 and kind-of-device checked by the node, automatic rollback unless the hub confirms
  the new image within 30 s; ~50 s for a 756 kB image. Settings that differ per node (car id, radio power) live
  in the node and change over the radio. The hub stays on USB (`pio run -t upload`). Built and bench-tested on
  two ESP32-C3 (normal update, power cut mid-transfer, an image that cannot hear the hub, a wrong image).

- **Cars listen too.** At boot a car node listens for the hub's beacon (last channel first, then 1/6/11) before
  sending IMU data; ~0.1 s when the channel is known, up to ~2 s otherwise, with no IMU data meanwhile. It also
  follows the hub's "moving to channel X" announce. Car firmware is therefore in scope (beacon listen, channel
  in flash, TX power 15 dBm).
- **Link lost = today's safety.** The radio adds no new rule: the CU's `C` table already expires ~0.75 s after
  the last frame, so the cars go back to their controllers. RaceLab shows the link lost and stops bots as it does
  on a serial loss. The CU node keeps the UART quiet when the hub is gone.
- **Duplicates.** Sequence numbers are per sender, 16 bits, and a sender's boot announces a new session id in
  every packet: a receiver resets its duplicate window when the session id changes. Only an exact (session, seq)
  repeat is dropped. RaceLab resends on silence only the commands it already resends on a serial link.
- **Hub power-cycle.** The hub reuses its saved channel; nodes that hear no beacon for 1 s rescan.
  "Sustained loss" for a channel change = more than 10 % loss over 30 s, checked only between sessions.
- **Hub transport.** Native USB-CDC (the baud figure is nominal); `C` lines carry the raw frame bytes in hex.
- **Discovery by beacon.** Nodes learn the hub's MAC from its beacon; no MAC is configured anywhere.
- **Budget.** 8 cars x 100 Hz + CU ~20 packets/s, ~40 bytes each, at 12 Mbit/s: under 5 % airtime. The ESP-NOW
  rate call must be checked on the pinned Arduino core (espressif32 6.9, IDF 4.4) during the plan.
- **CU link, phase 1** (built 2026-12-18: `firmware/esp32/cu_node`, `firmware/esp32/lib/cu_link`, the hub's `C`
  lines; `firmware/esp32/README.md`, "The CU node"). Packet: `0xC7`, session u16, seq u16 (little-endian), 0..240
  bytes of the serial line. One packet per burst: a 1 ms pause on the CU's line ends it (an echoed letter alone, a
  status reply in one), no frame parsing. Duplicates: only a repeat of the last packet taken (same session and seq)
  is dropped. `C` lines: lowercase hex, one per packet, 1..240 bytes per host line (whole frames). Hub: 16 CU
  packets queued, written before every `I` line; a line that does not fit in the USB buffer is dropped whole, never
  cut nor kept stale. Addresses until the beacon exists: the hub learns the CU node's from its hello, the CU node
  the hub's from its first CU packet (RaceLab speaks first). Hub silent 1 s: the CU node drops what the CU has not
  had yet and sends nothing of its own. Fixed channel 1 like the cars; beacon, channel scan, PHY rate and 115200
  baud are phase 2. The diode on the CU's TX is a Schottky (the C3 reads low below ~0.8 V).

## Owner decisions (2026-12-14)

RaceLab only; all ESP-NOW with a USB hub; automatic channel; CU traffic before IMU; the MPU tilt is handled by
the add-on's automatic levelling (done); reversible CU wiring.
