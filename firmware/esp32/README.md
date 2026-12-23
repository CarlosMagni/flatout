# ESP32 nodes: one radio protocol, updates over the air

Every ESP32 of the RaceLab radio network speaks the same protocol, from one library
(`lib/espnow_ota`): the CU's ESP32 (node 0, `cu_node/`, below: "The CU node")
and the cars' IMU nodes (1..8, `addons/imu_fusion/firmware/node`). The hub, the ESP32 on the computer's USB
(`addons/imu_fusion/firmware/receiver`), relays between the computer and the nodes.

What a node gets from the library:

- **Firmware updates over the radio**, from the computer through the hub: no cable, no screwdriver.
- **Its settings kept in the node**, changed over the radio without reflashing: its id (cars), its radio power.
- **A hello at boot, then every 2 s** (id, firmware version, update state, radio power, why it last booted and
  how many times so far): the hub lists every node, even one that sends nothing else (a car whose sensor is dead),
  and a node that reboots shows it (`rst=`).

## Using it

**From RaceLab** (the usual way): plug the hub in. RaceLab finds it by itself and a "Devices" chip appears in the
top bar: every node with its state, signal and version, "Update" (~1 min, three visible steps), its number and
its radio power. Same panel in System, under the CU link; over the API / MCP: `radio.devices`, `radio.update`,
`radio.set`, `radio.build` (docs/api.md, "Radio devices"). The images come from an imported `.bin` or, with
PlatformIO installed, a build from this checkout's sources ("Build from source").

**Without RaceLab**, the command line (same protocol, `racelab/src/racelab/radio/ota.py`):

```bash
python tools/espnow_ota.py --list                                    # the nodes the hub hears
python tools/espnow_ota.py --node 1 path/to/firmware.bin             # update car 1
python tools/espnow_ota.py --node 1 --set-id 3                       # renumber it
python tools/espnow_ota.py --node 1 --tx-power 15                    # its radio power, in dBm (2..21)
```

The hub's port is found by itself (the one Espressif USB device), else `--port`. While RaceLab runs it holds the
hub's port (one reader per serial port): the tool says so and stops; use RaceLab's panel, or quit it first.

The firmware images are PlatformIO's `.pio/build/<env>/firmware.bin`. The hub itself is on USB: it is
flashed with `pio run -t upload`, like any board. **Quit RaceLab first** for any USB flash of an ESP32: it holds
the hub's port and looks at every Espressif port that appears, so it would read the replies the flasher waits for.

**Once per device, over USB**: the first image that contains the library. After that, only the radio.

## Safety

| What can go wrong | What happens | Checked on two ESP32-C3, 2026-12-16 |
|---|---|---|
| Power cut or link lost during the transfer | The image goes to the other flash slot; the running one is not touched: the node boots its old firmware. The tool gives up after ~10 s of silence and says so. Send again. | node restarted at 255 kB of 756: old firmware, retry OK; node silent at 126 kB: tool stopped after 10 s, node still on its old firmware |
| An image that breaks the radio | A new image must be confirmed by the hub (the tool's query) within 30 s of its first boot, else the bootloader goes back to the previous one by itself. | an image that cannot hear the hub (car node built with `-DOTA_TEST_DEAF`): back on the old one after 30 s |
| An image for another kind of device | Each image carries a marker of its kind (`RLROLE=imu-node;`, `RLROLE=cu-node;`): a node refuses an image without its own. The tool says it before sending. | a CU-marked image refused by a car |
| A damaged image | MD5 of the whole image, checked before the slot is switched. | wrong MD5 refused |
| The node's clock jumps ahead (one car, next to its motor: 8 to 176 s, 26 times in 2.3 h of recordings) | The 30 s of a new image, or the 60 s of an update that hears nothing more, can be over at once: the old image stays, or comes back. Update with the motor stopped; send again. | no (read in the code, 2026-12-23) |
| The watchdog of the cars' `node_guard` image cuts an update | It is off from BEGIN to the next boot. | no: the compiled image in an emulator only, 2026-12-23. To do on a spare board before any car (`addons/imu_fusion/README.md`) |

A freshly flashed car comes up as number 8 (`NODE_ID`'s default: no car yet) and RaceLab shows it as a new device
to give a number. Two devices with the same number share one entry in the hub, which sends to whichever it heard
last: RaceLab lists both (a device is its MAC); give one of them its number, then the other.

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
| RESTART | — | status; then the node restarts (300 ms later) |
| hello (node, broadcast, at boot then every 2 s) | info text, session 0 | — |

Info text: `id=1 built=Dec-16-2026_19:27:28 elf=2453b6af2dd9c670 part=app0 state=valid tx=15.0 rst=P/12 RLROLE=imu-node;`
(`elf`: the first 8 bytes of the build's ELF SHA-256, also in the image at byte 176: the tool checks the node
runs exactly the image it sent. `rst`: why it booted, `P` power-on, `B` brown-out, `W` watchdog (with the cars'
`node_guard` image, a crash can show so too), `X` crash, `S` restart asked by software (update, RESTART), `U` other; then its
boot count, 0..999, kept in the node, a boot shorter than 1 s not counted. The text fills the 112-byte field with the
longest role: nothing more fits).
`tools/espnow_ota.py --list` shows it, `--node N --restart` restarts a node.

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

## The CU node (node 0)

`cu_node/`: the ESP32-C3 inside the hardware-8 CU, in place of the Carrera AppConnect module (design:
`docs/superpowers/specs/2026-12-14-cu-espnow-design.md`). A transparent bridge between the CU's PC-unit serial port
(19200 8N1) and the hub, over ESP-NOW: RaceLab speaks the CU protocol in the hub's `C,` lines as it would on a cable
(the echoed letter, the `$`, the bootloader's `GB`/`E`/`F` lines all pass as they are).

- **CU -> hub**: the bytes as they come, no frame reassembly. A 1 ms pause on the line ends a packet, so a burst is
  one packet: the echoed letter of a parameter command goes alone at once, a 19-byte status reply in one; 240
  bytes at most.
- **Hub -> CU**: the bytes in order, a packet whole or not at all (the CU never gets half of a frame).
- **Unicast** both ways (the radio acknowledges and retries); the receiver drops a retry it already has (below).
- **Addresses**: the CU node learns the hub's from the hub's first CU packet, so it is silent until RaceLab sends
  its first `C` line; the hub learns the CU node's from its hello (every 2 s): just after a hub restart, `C` lines
  are dropped for up to 2 s (`#C line dropped: no CU node heard yet`, at most once a second).
- **Hub gone**: after 1 s without a packet from the hub, whatever it sent that the CU has not had yet is dropped,
  and the node never sends anything of its own to the CU. The CU's `C` table expires ~0.75 s after the last frame
  and the cars go back to their controllers: today's safety (design, "Link lost").
- **Updates**: node 0 of `espnow_ota` (`RLROLE=cu-node;`), radio power 15 dBm by default (`--tx-power` changes it).
  `--set-id` on node 0 is answered OK and changes nothing: the CU is always 0. Updating the CU node stops the CU
  link for the ~50 s of the transfer.
- **Phase 1**: Wi-Fi channel 1, fixed, like the hub and the cars. Phase 2 (TODO in `cu_node/src/main.cpp`): the
  hub's beacon and the channel scan, the faster ESP-NOW rate, 115200 baud with the CU firmware.

### From RaceLab (host side)

RaceLab reaches the CU through this bridge when the CU connection is "Radio (ESP32)" (System, `racelab --radio`,
`cu.connect transport: radio`): transport `radio` of the CU link, `racelab/src/racelab/radio/cu.py` and
`cu/link.py`. It goes through the hub's port that RaceLab already reads (one owner of the port: nothing else may
open it, and the `O,` exchanges of the node updates share it).

- One request = one `C,<hex of "...$>` line = one radio packet; never a second request before the reply or its
  timeout. The reply is the bytes of the `C,` lines that come back, up to `$` (or a lone `#`).
- Nothing is resent below RaceLab's CU protocol: a lost request or reply is a timeout, and the link asks again
  (the next poll, the same C table, the same update line). Half a reply left by a timeout is dropped, and a `$` that
  comes alone (the tail of a reply whose echoed letter was lost or dropped) is late, never a refusal (`#`).
- A reply may come after its timeout. So no letter is asked again while its reply may still come: a silent `?` is
  followed by the C table (or a version request `0` when the CU has none), a silent `C` by the same frame. A late
  status or lap event still reaches the race; anything else late is dropped. Counted as `late`.
- The wait for a reply follows the measured round trips (2.5 x their 95th centile, 80 ms at least, `[connection]
  radio_timeout` = 0.25 s at most and until 10 are known). The link is lost after 3 s without any reply.
- Bots: the plain `C` table (no `E`/`F` workaround), refreshed every 150 ms. A refused table goes again: only 3
  refusals in a row (none acknowledged between them) mean the CU does not take C and turn the bots off. Link lost:
  the CU's own expiry (~0.75 s) hands the cars back, as on a cable.
- CU firmware update: `GB` and every `.HMF` line through the same lines, each repeated while unanswered (0.4 s a
  try, 10 s of silence ends the update, the CU then waits in its bootloader: recovery mode). The bootloader takes a
  line once, at its place, so a repeat whose first copy was in is refused and changes nothing.
- What the link saw is in `state.link`: `sent`, `answered`, `timeouts`, `late`, `loss_pct` (last second),
  `rtt_p50_ms`, `rtt_p95_ms`, and `radio` (`{hub, node, online, seen_s}`: the hub's port, the CU node).

With a fake hub (`racelab/tests/test_radio_cu.py`: 33 ms round trip, the measured one; no real radio), a bot's
throttle changing twice a second:

| Exchanges lost | Statuses per second | Longest time between two statuses | Throttle change to the CU, median / 95 % | Longest time between two C tables |
|---|---|---|---|---|
| 0 % | 20 | 80 ms | 60 / 110 ms | 190 ms |
| 10 % | 15 | 320 ms | 70 / 190 ms | 350 ms |
| 30 % | 7 | 760 ms | 180 / 420 ms | 630 ms |
| 50 % | 3 | 1.3 s | 170 / 440 ms | 830 ms |

At 50 % the C table can miss the CU's 0.75 s expiry: a bot's car then stops for a moment (the CU hands it back to
its controller). Lap events are not repeated by the CU: one whose reply is lost on the radio is lost (the radio's
own retries come first; `firmware/hw8/app/protocol.c` pops the event when it answers).

### Wiring

| CU (PC-unit side) | ESP32-C3 SuperMini | Note |
|---|---|---|
| PA2, CU TX (pad 13 / R56) | GPIO3 (RX) | through a small-signal **Schottky** diode (BAT54, BAT43, BAT85), cathode to the CU; the ESP's internal pull-up is on |
| PA3, CU RX (pad 14) | GPIO4 (TX) | 3.3 V push-pull; PA3 is 5 V tolerant and has its own pull-up |
| GND | G | |
| CU supply 15-19 V | 3V3 pin | MP1584 set to 3.3 V, into the 3V3 pin (not 5V: bypasses the board's hot LDO) |

A Schottky because the C3 reads low below ~0.8 V (0.25 x 3.3 V): a silicon diode's 0.6-0.7 V on top of the CU's
own low level leaves no margin. The internal pull-up (~45 kohm) is fine at 19200 baud; at 115200 (phase 2) an
external one (4.7 kohm to 3.3 V on the ESP side) gives sharper edges. Pins and speed are build flags if the
wiring changes: `-DCU_RX_PIN=3 -DCU_TX_PIN=4 -DCU_BAUD=19200` (avoid GPIO 2, 8, 9: strapping pins).

**Why not GPIO20/21, the C3's UART pins.** Decided 2026-12-18, before soldering: GPIO21 is also the C3's console: at power-on, a USB flash, an update or a rollback,
its ROM prints ~250 characters at 115200 baud before the firmware takes the pin (the first thing `setup()` does).
The CU reads them at 19200 as ~50 garbage bytes. Simulated on the computer (3 boot texts, 0-4 idle bits between
characters, clock mismatch +-3 %: 732 cases), the CU's parser (`firmware/hw8/app/protocol.c`) sees a `"` in a
quarter of them but never followed by a parameter command's letter: no command starts, and its 255 ms frame timeout
has cleaned up before the node forwards anything. The one residual case: the garbage holds a `$` in 5 % of the
cases, so a frame the CU was receiving at the very moment of the restart could be ended by garbage. An update's
restart comes 300 ms after the node's last packet (past that timeout); only a crash within the ~8 ms of a frame
on the wire could do it. Harmless almost always, but nothing is soldered yet: GPIO3/4 (free at boot, not strapping
pins, nothing printed on them) remove the question instead of testing it. Still worth one bench check: CU running,
restart the ESP a few times, nothing happens.

### Bench debug builds

`PLATFORMIO_BUILD_FLAGS="-DCU_DEBUG" pio run -t upload` (CU node) prints once a second on its USB console: its
radio channel, every radio packet received, the bytes from the hub, to the CU, from the CU and back to the hub,
and the level of its RX pin. `-DHUB_DEBUG` (hub) prints, for each `C,` line, whether the CU node acknowledged
the radio packet. Found on the bench 2026-12-19 with them: a hub left at the radio's default 20 dBm that nobody
heard (C3 SuperMini boards transmit badly at full power; the hub now uses 15 dBm like the nodes, `HUB_TX_QDBM`),
while it heard everyone. Check both directions before soldering a node in: the hub lists it (it hears the node)
and a query such as `tools/espnow_ota.py --node 0 --tx-power 15` answers (the node hears the hub).

### Flashing

The first time, over USB, before it goes into the CU (bench, USB power only: not with the MP1584 also feeding the
3V3 pin):

```bash
cd firmware/esp32/cu_node
~/.pio-venv/bin/platformio run -t upload        # the C3's native USB; hold BOOT while plugging in if not found
```

Then, inside the CU, only over the radio, through the hub:

```bash
python tools/espnow_ota.py --list                                            # node 0 is listed
python tools/espnow_ota.py --node 0 firmware/esp32/cu_node/.pio/build/cu_node/firmware.bin
```

### Fades: the journal, the cars' repeated samples, a second hub that listens

Design, figures and deployment order: `docs/superpowers/specs/2026-12-20-radio-transport-design.md`. In short:

- **The journal** (`lib/cu_link/cu_journal.h`, packets `0xC8`): the CU node reads every reply of the CU that passes
  through it and keeps the crossings, numbered, until RaceLab acknowledges them; while the hub is silent for 300 ms
  it polls the CU itself (every 100 ms, for 2 minutes at most after RaceLab's last sign of life), so the CU's 16
  places never overflow. RaceLab takes each crossing once, in order, with the time the node saw it. Only for a
  RaceLab that says hello (`J,` lines): for any other the node is the plain bridge. Never during a CU firmware
  update (a `G`/`E`/`F` frame stops the node's own polls until the CU answers a poll again).
- **The cars** send, in each packet, the two samples before it (`lib/imu_link/imu_link.h`, `-DIMU_REDUNDANCY=0..3`):
  the hub prints every sample once, in order. The hub first: one that does not know these packets drops them (the
  car still says hello and can be updated back).
- **A listener**: a second ESP32-C3 on another USB port, elsewhere around the track, flashed with
  `cd addons/imu_fusion/firmware/receiver && pio run -e listener -t upload`. It never transmits (no ESP-NOW,
  promiscuous reception only) and prints what it hears like the hub (`L,` health lines instead of `H,`). RaceLab
  finds it by itself and merges the two (`state.radio.hub.listener`, `devices[].hubs`).
- New hub lines: `S,<session><seq>` before each `C,` line (its packet's numbers, for the merge), `J,<hex>` both ways
  (journal packets and their acks, relayed whole), `Q,<node>,<packets>,<recovered>,<lost>,<rssi>` every second per
  node heard. A RaceLab from before ignores them.
- Since 2026-12-23, per packet of a car and from both hubs: `R,<node>,<seq>,<rssi>`, how strongly it was heard (dBm), after
  its `I,` line; and `N,<node>,<seq>,<t_us>` in place of the `I,` line for a car that runs but whose sensor does not answer
  (`imu_link.h`, "no measure"); and once a second per car `V,<node>,<t_us>,<temperature>,<failed>`, its chip in degrees C and how
  many reads of its sensor have failed since it booted. A RaceLab from before ignores them; a hub from before counts a "no
  measure" number as lost and drops the vitals; a car from before sends neither. RaceLab keeps them all in the session's
  `radio.txt`, `R,` and `V,` with the hub they are from (0 the hub, 1 the listener): `R,<hub>,<node>,<seq>,<rssi>`.
  `addons/imu_fusion/tools/replay_eval.py`, `signals()`, reads them back.
- The channel (CSI) of the cars' packets, off unless the host sends `P,1` to a hub or a listener (`P,0`, or a restart: off again):
  `P,<node>,<seq>,<rssi>,<rate>,<hex>`, 64 sub-carriers of two signed bytes each (imaginary, real; the first two are zeros when the
  radio says they are not valid), 10 times a second and per car at most. RaceLab asks for it with `record_channel` ("listener" or
  "both", nothing by default) and keeps it with the rest. It is measured on the training symbols of OFDM packets, 6 Mbit/s and
  more: the cars send at 1 Mbit/s, which has none, so nothing is expected from them as they are. Not tried yet; the test, five
  minutes with a spare board and no car: `addons/imu_fusion/firmware/bench_rates.py`.

```bash
make -C firmware/esp32 test                                    # the plain-C parts, and the cars' software I2C
python racelab/tests/radiosim.py                               # a fading radio on the computer: the design's tables
```

### Packet and hub lines (`lib/cu_link/cu_link.h`)

| Byte | Content |
|---|---|
| 0 | `0xC7` (IMU samples start with `0xA5`, updates with `0xB7`) |
| 1-2 | the sender's session, u16 little-endian, random at each boot (never 0) |
| 3-4 | its sequence number, u16 little-endian, +1 per packet |
| 5.. | 0..240 bytes of the serial line |

Duplicates: a receiver drops only the exact repeat (same session and seq) of the last packet it took: a radio
retry whose acknowledgement was lost. A gap (lost packets) or a new session (the sender restarted) is taken. No
other retry or acknowledgement: RaceLab resends on silence, as on a cable.

Hub serial lines, CU before everything else (in the hub's queue and between IMU lines):

- host -> hub `C,<hex>`: 1..240 bytes for the CU (node 0), one CU packet; whole frames per line. Refused (a `#`
  line) if it is not clean hex; a line longer than the hub's buffer is dropped whole.
- hub -> host `C,<hex>`: one line per packet from the CU node, lowercase hex. A line that does not fit in the USB
  buffer (the host is not reading) is dropped whole, never cut; the `I,` lines too.
- No flow control: the CU node holds 2 kB for the CU (~1 s of line at 19200), a packet that does not fit is dropped
  whole and silently; the hub queues 16 CU packets for the host. The host paces itself: it waits for the CU's
  replies (as the bootloader exchange does) and never sends faster than the CU's 19200 baud.
- When no program has the port open, the hub's 4 kB USB buffer keeps the last lines: flush the input after opening
  the port.

The packet, the duplicate filter, the batching rule and the hex are plain C, tested on the computer (with the
journal, the cars' packets, and their software I2C against a simulated sensor):

```bash
make -C firmware/esp32 test
```

### Long range

Measured 2026-12-19, node soldered in the closed CU, hub on the Mac's USB, both at 15 dBm, normal PHY (1 Mbit/s):
0 % of exchanges lost at 1-2 m, 17-71 % at 5-6 m, varying with nothing moved; the hub's antenna turned down: 100 %
for a few seconds. A link at its edge: cars and people in the room will do worse.

Measured 2026-12-19 afternoon, same place, nothing moving, hub power lowered step by step (`T,` line) while
polling the CU, twice each way: long range was no better than the normal PHY (losses from ~3.5 dBm in LR, from
~2.5 dBm in normal), and adds ~1 ms per exchange. So every device stays on the normal PHY; LR remains a build flag.
(Part of the evening's losses may also have been the hub's USB output holding replies, fixed since.) Range comes
from placement: the hub on a USB extension in view of the track, the CU node's antenna clear of the board.

Every firmware (hub, CU node, car nodes) sets its radio with `radioPhy()` (`lib/espnow_ota/espnow_ota.h`): it always
receives Espressif's long range PHY (LR) next to b/g/n, and sends LR only when built with `-DRADIO_LR` (500 kbit/s:
more sensitivity, about twice the range per Espressif, at the cost of airtime). Any mix of LR and normal builds
keeps talking, so the switch goes one device at a time and can be undone over the radio:

```bash
cd addons/imu_fusion/firmware/receiver && ~/.pio-venv/bin/platformio run -t upload   # 1. hub (USB), still sending normal
python tools/espnow_ota.py --list                                                    #    the CU node still answers
cd firmware/esp32/cu_node && PLATFORMIO_BUILD_FLAGS=-DRADIO_LR ~/.pio-venv/bin/platformio run
python tools/espnow_ota.py --node 0 firmware/esp32/cu_node/.pio/build/cu_node/firmware.bin  # 2. CU node sends LR
cd addons/imu_fusion/firmware/receiver && PLATFORMIO_BUILD_FLAGS=-DRADIO_LR ~/.pio-venv/bin/platformio run -t upload  # 3. hub sends LR
```

Each step: same range test (poll the CU from 5-6 m). A node whose LR image cannot talk back is rolled back by itself
after 30 s (the update is confirmed only over the radio). Airtime: the CU (a few 20-30 byte frames every ~100 ms) has
plenty; a car node (20-byte broadcasts, 100 per second, ~1.3 ms each at 500 kbit/s with the frame around them, an
estimate) takes ~13 % of the airtime: crowded from about 4-5 cars, full at 8. Fewer packets per second, or several
samples per packet, before going LR with a full grid.

The hub's power can be changed live for a margin test: host line `T,<0.25 dBm steps, 8..80>`, answered `#tx <n>`,
until its next restart. Lower the hub, never a node: a node's power is kept in its NVS, and a node set too low inside
the CU may never be heard again.

### Field notes (2026-12-19/20, the CU node soldered in, four cars)

- **Power the CU node before the CU's track-power gate.** Fed from the rails' side, it dies whenever the CU cuts
  the rails (short, power-down) and, above all, when the CU's bootloader starts: it drives the track power off
  first thing, so a CU firmware update over the radio stops at `GB` with "no response" (no data reached the CU,
  the old application stayed intact; a power cycle brought it back). Take its MP1584 input from the CU's supply
  input; until then, CU updates go through the Carrera module or SWD.
- **Load:** the CU polled at its maximum (44 exchanges/s, 0 lost, 22-24 ms) with four cars at 100 samples/s each
  (~400 packets/s): every car 96-100 received per second, 0-3 % lost. The channel is far from full.
- **Fades are bodies and hands, and they last seconds:** someone standing between the PC and the CU cut the CU link
  for ~15-20 s while every car stayed fine (the node's chip antenna sits inside the case, next to the board); a
  hand around the hub dropped every link at once. During a total fade the CU queues its crossings, but only 16
  (`NUM_EVENTS`, oldest dropped: six cars overflow it in ~11 s), and in a partial fade a request that gets through
  pops a crossing whose reply may be lost: laps ARE lost today (the fix, a journal in the CU node, is on the
  `radio-transport` branch). Bots stop by the CU's own `C` expiry (0.75 s). Fixes in order:
  the hub on a USB extension, raised above the track; boards with an external antenna; the CU node's antenna out of
  the case; then the transport work in `docs/superpowers/specs/2026-12-20-radio-transport-design.md`.
- **Car power cuts:** the 100 µF hold-up rides through cuts of ~50 ms; longer ones reboot the node, back with good
  samples ~0.2-0.3 s later (reset reason and boot count in its hello, `rst=P/<n>`). Without a series resistor the
  capacitor's inrush can trip the CU's short detection. A sensor wired with SDA on GPIO9 (the C3's boot strap) can
  leave the node in its ROM loader after a cut: wire SDA to GPIO8 and SCL to GPIO9.
