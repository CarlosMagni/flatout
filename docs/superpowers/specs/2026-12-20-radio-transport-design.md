# Radio transport: fades of seconds that cost nothing (design)

Date: 2026-12-20. Status: prototype on the branch `radio-transport`, nothing flashed, nothing tried on the real
radio. For the owner's review, to deploy after the demo.

## The problem, with the numbers

The network (firmware/esp32/README.md): the Mac's hub ESP32-C3, the CU node inside the CU (a transparent bridge to
the CU's 19200 baud line, unicast both ways), four car nodes (20-byte IMU samples, broadcast, 100 a second). ESP-NOW,
channel 1, 1 Mbit/s, 15 dBm.

Measured on the track, 2026-12-19/20:

| | Normal | In a fade |
|---|---|---|
| CU link | 0 % lost, 22-24 ms round trip, 44 exchanges/s at most | 100 % lost for 15-20 s with somebody between the PC and the CU, every car fine meanwhile; 9 % lost over 3.5 min with somebody moving, 4 of 42 five-second windows above 50 % |
| Each car | 96-100 packets/s, 0-3 % lost | 20-45 % lost for 5-15 s depending on its spot |
| Everything | ~400 packets/s without saturation | a hand around the hub: every link at once |
| A car's power cut (braids) | rides through 50 ms | longer: reboot, back in 0.2-0.3 s |

Not the radio's rate or power: long range gained no margin, 20 dBm transmits badly on these boards. Fades are bodies
and hands near an antenna, and they last seconds. The hardware fixes (hub raised on a USB extension, external
antennas, the CU node's antenna out of the case) attack their cause and stay first. This design makes what remains
harmless.

What a fade costs today, read in the code:

1. **Laps.** The CU pops a crossing from its queue when it answers a poll (`firmware/hw8/app/protocol.c`), so a
   reply lost on the radio is a lap lost. And the queue holds 16 crossings, the oldest goes
   (`firmware/hw8/app/laps.c`): six cars lapping in ~4 s fill it in ~11 s. So the field note "laps are not lost
   during a fade" holds only for a total fade shorter than 16 crossings. A partial fade is worse than a total one:
   the requests that get through make the CU give its crossings, and the replies that do not are gone.
2. **Seconds after the fade.** The link is lost after 3 s of silence; RaceLab then waits `reconnect_delay` (1.5 s)
   between tries, each with the full 0.25 s wait: back 0.3 to 2.7 s after the path.
3. **The cars' position.** Lost samples are lost. Measured on the add-on's simulated car
   (`addons/imu_fusion/tests/test_estimator.py`, position error, 95th centile): none lost 0.071 m; 3 % lost 0.074 m;
   35 % lost 0.17 m and up to 1.5 m with another draw (the filter loses its place until the next crossings).
4. **Bots.** The CU drops the `C` table 0.75 s after the last frame and the cars go back to their controllers.
   That is the safety, and it stays.

## Options compared

"Sim": `python racelab/tests/radiosim.py`, the firmware's own C code and RaceLab's around a channel that fades in
bursts (below). Airtime at 1 Mbit/s: 192 µs of preamble + 8 µs a byte of 802.11 header (24), ESP-NOW header (15),
payload and checksum (4).

### CU link

| Option | What it fixes | Cost | Verdict |
|---|---|---|---|
| A. RaceLab only: reconnect at once after a fade, keep the learnt reply wait | the seconds after the fade (back 0.1-0.2 s after the path) | 15 lines, no firmware | **kept** |
| B. Request numbers and a reply cache in the CU node (a repeated request gets the cached reply) | a lap whose reply was lost | the node must frame every request and reply; the CU's 16-deep queue still overflows in a long fade; RaceLab's link rewritten around request ids | dropped: C does more with less in RaceLab |
| C. **Journal** in the CU node: it reads the replies that pass, keeps the crossings numbered until RaceLab acknowledges them (cumulative ack, resent), and polls the CU itself while the hub is silent | every lap, across a fade of any length, in order, each once, with the time the node saw it | 210 lines of plain C (tested on the computer) + 70 in the node, 110 in RaceLab; one 26-byte packet and one 8-byte ack per crossing (1.3 ms of air); during a fade one packet of up to 246 bytes every 0.5 s (2.5 ms, times the radio's retries: 5 % of the air at worst); the node now sends `"?$` to the CU by itself | **kept** |
| D. A CU firmware that keeps its crossings until acknowledged | the same, at the source | a CU update, which the radio cannot do until the node is rewired (field notes) | dropped for now; C needs no CU change |
| E. Bots kept alive by the node during a fade (it repeats the last `C` table) | cars keep running blind | a car driven by nobody's eyes | dropped: the CU's 0.75 s expiry is the safety |
| F. A status cache in RaceLab | nothing that matters: RaceLab's state already holds the last status | — | dropped; the journal packet carries the CU's status while the node polls (18 bytes), which a listener brings live |
| G. Backoff on retries | nothing: one 13-byte request every 80 ms is 0.7 % of the air | — | dropped: a fixed short retry finds the path back sooner |

### Cars

| Option | What it fixes | Cost | Verdict |
|---|---|---|---|
| H. **Each packet repeats the k samples before it**; the hub prints each sample once, in order | scattered losses: 3 % -> 0.00 %, a bad spot at 35 % -> 0.5 % (k = 2, sim); the fusion's error back to 0.075 m | 14 bytes per repeat: 7.0 % of the air per car today, 8.1 % at k = 1, **9.2 % at k = 2**, 10.3 % at k = 3; 100 lines of plain C | **kept, k = 2** (four cars: 37 % of the air instead of 28 %). Eight cars would take 74 %: k = 1 there, or 50 packets a second of 4 samples |
| I. Catch-up after a fade: the node keeps the last N samples and resends on request | the samples of a multi-second gap, late | a request path to the cars while racing, and a fusion that rewinds and replays | dropped: across a gap the fusion already runs on its speed model (bots: the throttle; humans: their learnt profile), 0.12 m at the 95th centile across 2 s gaps on its simulated car lapping alike, and the next crossing puts it back (an erratic driver is lost until then, with or without the samples' late arrival) |
| J. What the fusion does across a gap | — | — | nothing to change: it coasts (`Car.advance` in `ekf.py`: the last acceleration is dropped after 0.3 s, then the speed model). Shortening that 0.3 s was tried and changed little (2 s gaps: 0.12 -> 0.11 m), so it stays. One open point below ("off" by silence) |

### Shared

| Option | What it fixes | Cost | Verdict |
|---|---|---|---|
| K. **A second hub that only listens**, merged in RaceLab | a fade near the main hub (a hand, a body on that side): the cars' samples (2 s total fades every 30 s: 3.4 % -> 0.6 % lost when the fades sit at the hubs), the CU's crossings live during a CU-link fade (with C), some poll replies | a spare C3 on a second USB port; 40 lines in the hub firmware (`-DHUB_LISTENER`), 150 in RaceLab; no airtime: it never transmits | **kept** |
| L. Per-device link quality | seeing which link fades | RaceLab already had loss per car and the CU link's own figures; added: per hub and per node, packets, samples recovered, lost, signal (`Q,` lines) | **kept**, small |
| M. Automatic channel choice | interference | every node must follow a channel change or be stranded; the CU node is only reachable by radio | dropped: the fades measured are bodies, not interference (0 % lost when nobody stands in the way, on a channel shared with two networks). If it comes back: the hub announces the change in its packets for 10 s, moves, and every node that hears nothing for 30 s goes home to channel 1, where the hub also looks every 30 s |

## The chosen design

### 1. The journal (CU node, `firmware/esp32/lib/cu_link/cu_journal.h`)

The bridge stays as it is: `0xC7` packets carry the serial bytes both ways, untouched. Next to it:

- **Sniffer.** Every byte from the CU also goes through a 20-line parser: a message ending in `$` that is a timer
  event with a good checksum is copied into the journal (64 places, 4x the CU's queue; the oldest goes when full,
  counted), with the node's `millis()`. A status is kept as "the last status".
- **Journal packets** (`0xC8`, node -> host): the events not yet acknowledged, 15 per packet, each with its age.
  Sent when a crossing is recorded, again every 0.5 s while unacknowledged, and at once when any packet of the hub
  is heard (the path is back); never two closer than 20 ms. When more than 15 wait, the packets take turns through
  them, so a host that hears but cannot answer (through a listener) still gets them all.
- **Ack packets** (`0xC8`, host -> node): "every event before number n is in". Cumulative, so a lost ack costs one
  repeat. RaceLab also sends one each second as a hello: it is what tells the node a host that knows the journal
  is there.
- **Polls of its own.** While a host's ack is less than 2 minutes old, the CU was last seen answering polls, and
  the hub has been silent for 300 ms, the node sends `"?$` to the CU every 100 ms (at once after a crossing: the CU
  may hold more). The reply is the node's (crossing into the journal, status kept), not forwarded; nothing of the
  hub's goes to the CU until it has ended (50 ms at most). The hub heard again: the polls stop at once.
- **Guards.** No host ack ever seen (a RaceLab of before): no journal packet, no poll, the node is the bridge of
  before. A `G`, `E` or `F` frame from the hub (a CU firmware update): no polls until the CU answers a poll again,
  so the bootloader never gets one. Two minutes without an ack: the polls stop and the CU can fall asleep, its own
  queue takes over as today. The node never sends anything but `"?$`, never a `C` table.

RaceLab (`racelab/radio/journal.py`, `cu/link.py`):

- takes each crossing once, in number order, from whichever hub brought the packet; a crossing's time is "now
  minus its age": the session clock and the IMU add-on get the time of the crossing, not of the end of the fade;
- once the node has answered a hello, the crossings found in poll replies are skipped: the journal brings them too,
  in their place. If the node stops answering hellos while the CU answers (5 in a row), RaceLab goes back to the
  poll replies. The race engine drops repeats anyway (`(address, timestamp, sector)`);
- lap times are differences of CU timestamps, as before: a lap delivered 20 s late has its exact time;
- an event kept more than 10 minutes without a host is dropped (another day's race);
- after a link lost on the radio: the next try 0.1 s later, with the reply wait learnt before the fade.

### 2. The cars' repeated samples (`firmware/esp32/lib/imu_link/imu_link.h`)

The node keeps its last 3 samples and appends `IMU_REDUNDANCY` (2) of them to each packet. The hub, per car, prints
the samples of the packets it missed that this one still carries, then this one's: the `I,` lines do not change,
neither does the add-on. A sample older than 65 ms is not repeated (the node was not sending). BLE keeps the
20-byte packet.

### 3. The listener (`addons/imu_fusion/firmware/receiver`, `-e listener`)

Settled points:

- **The CU node's packets are unicast to the main hub**: a plain ESP-NOW receiver filters them out. The listener
  runs no ESP-NOW at all: the radio in promiscuous mode, management frames only, and a filter on Espressif's
  vendor action frame (802.11 header 24 bytes with the sender at 10; category 127; OUI 18:FE:34; 4 random bytes;
  element 221, length, OUI, type 4, version; the payload from byte 39). The cars' broadcasts come the same way.
  It hears both directions of the CU link and keeps the node's side (the sender is the CU node's address, known
  from its hello).
- **It never transmits and never acknowledges**: a radio only acknowledges frames addressed to itself, promiscuous
  or not, and nothing in this build calls a send (`esp_now_init` is not even called; no line from the host is
  taken). So the retries between the CU node and the main hub are not disturbed.
- **Load**: ~400 frames a second plus the neighbours' beacons (tens a second), a 40-byte comparison each; the same
  `I,` lines as the main hub already prints (~20 kB/s on a USB port that carries 1 MB/s). Not measured on a board.
- **Never taken for the hub**: its health line starts with `L,`, not `H,`. A RaceLab of before probes it, finds no
  `H,` and leaves it alone.
- **Merging** (`racelab/radio/__init__.py`): a third thread reads it into the same line handler. Car samples: taken
  if newer than the last one taken for that car (number and node time), so each once and in order; a late copy is
  dropped. CU packets: the hub and the listener print `S,<session><seq>` before each `C,` line; a packet is taken
  once, never one older than the last taken (the bytes stay in the CU's order). Journal packets: as often as they
  come, the journal sorts them by number.
- **Time alignment**: none needed. A sample carries its node's own time and number, a crossing the CU's timestamp
  and its age; the hubs' clocks are in no figure. The only thing two USB ports change is the order of arrival, and
  the "newer than the last taken" rule absorbs it: a sample the main hub missed arrives from the listener ~10 ms
  before the main hub's next one; if USB ever delays it past that, it is dropped as late (a loss, not a disorder).
- **One hub unplugged**: the listener gone, the main hub carries on alone (`radio.listener` event,
  `state.radio.hub.listener: null`). The main hub gone, the CU link is lost as today (it is the only one that
  sends); the listener's samples and journal packets still come in.
- **The downlink gains nothing**: requests to the CU go through the main hub only. It matters little: a lost
  request is resent 80 ms later and loses nothing; what a fade must not lose (crossings) travels uplink, and the
  node no longer needs a request to produce it. Bots stop in a CU-link fade with or without a listener, by design.

## Wire formats

Everything new is ignored by what is in the field today (checked in the code of each side at e5a0bec).

**CU journal** (new packets, first byte `0xC8`; the hub and node of today drop any packet that is not `0xC7`,
`0xB7` or a 20-byte `0xA5`). Little-endian.

| Journal, node -> host | | Ack, host -> node | |
|---|---|---|---|
| 0 | `0xC8` | 0 | `0xC8` |
| 1 | 1 | 1 | 2 |
| 2 | version (1) | 2 | version (1) |
| 3 | flags: bit 0 = the node is polling the CU itself | 3 | flags: bit 0 = answer with a journal packet (hello) |
| 4-5 | session, random at each boot, never 0 | 4-5 | the node's session (0: not known yet) |
| 6-7 | base: number of the oldest event kept | 6-7 | acked: every event before this number is in |
| 8-9 | first: number of the first event below | | |
| 10 | count (0..15) | | |
| 11 | status length (0, or 17-19 while polling) | | |
| 12.. | count x 14 bytes: the CU's event (12 bytes, without `$`), age u16 in 10 ms (65535 = more) | | |
| .. | the CU's last status | | |

Version flag: byte 2, and the capability is discovered, not assumed: a node without the journal never answers the
hello, so RaceLab's journal stays inactive and nothing changes; a host that never says hello leaves the node a
plain bridge.

**Cars** (the 20-byte packet, SPEC.md §1): the high half of byte 1 (the node number, 1..8, uses the low half) is k,
the count of 14-byte repeats that follow (`u16` µs before this packet's time, 6 values). k = 0 is today's packet,
byte for byte: the new hub takes today's cars, and a car built with `-DIMU_REDUNDANCY=0` talks to today's hub.
A packet with k > 0 is dropped by today's hub (it wants exactly 20 bytes): **the hub goes first**.

**Hub lines.** New, hub -> host: `S,<8 hex>` (session and seq of the CU packet in the next `C,` line), `J,<hex>`
(a journal packet), `Q,<node>,<packets>,<recovered>,<lost>,<rssi>` (each second, per node heard), and a listener's
`L,` instead of `H,`. New, host -> hub: `J,<hex>` (an ack, sent as it is to node 0). A RaceLab of before ignores
the new lines; a hub of before ignores `J,`.

## Deployment order (nothing is ever stranded)

Each step works with everything before it still old, and can be undone.

| # | What | How | If it goes wrong |
|---|---|---|---|
| 0 | Before anything: keep today's images at hand (the ones in RaceLab's image library, or the `.bin` of the three firmwares built from e5a0bec) | | |
| 1 | RaceLab from this branch | on the Mac | `git checkout main`. With the old hub and nodes it behaves as before: its hello is ignored, the journal stays inactive |
| 2 | The hub | USB (`pio run -t upload`, RaceLab closed) | USB again. It takes today's cars and CU node unchanged |
| 3 | The CU node, on a spare C3 first | USB flash of a spare board with the CU switched off (one node 0 at a time): it must be listed, answer `--tx-power`, and `state.radio.hub.journal.active` must turn true | nothing in the CU was touched |
| 4 | The CU node in the CU | over the radio (`radio.update` / `tools/espnow_ota.py --node 0`) | an image that cannot hear the hub rolls back by itself after 30 s; one that hears it but bridges badly is still node 0 on the radio: send the old image the same way. The update protocol is untouched by this branch |
| 5 | The cars, one at a time | over the radio; **car 2 (BMW) with its own image `node_swapped_i2c`, never the standard one** | the old image over the radio. A car is never silent to the update protocol, even on a hub that drops its samples |
| 6 | The listener | a spare C3, `pio run -e listener -t upload`, on a USB extension on the other side of the track | unplug it |

Steps 4 and 5 need step 2 first (step 5 strictly: a new car is invisible to the IMU on an old hub). Step 6 is
independent of 3-5 for the cars; its live crossings need step 4.

## What the simulation says

`python racelab/tests/radiosim.py` (simulated time, 1 ms steps; assumptions in its header: fades good/bad by the
millisecond, 5 radio attempts per unicast packet all inside the same fade state, the CU answering in 12 ms).

A 20 s total fade of the CU link, six cars lapping in 3.5-5 s (58 crossings in 45 s):

| | Laps lost | CU queue overflowed | First reply after the fade | Every lap of the fade in RaceLab | Laps received during the fade |
|---|---|---|---|---|---|
| Today (bridge only) | **13** | 13 | 86 ms | (13 never) | 0 |
| Journal | **0** | 0 | 86 ms | 86 ms after its end | 0 |
| Journal + listener | **0** | 0 | 32 ms | as they happen | 28 |

Somebody moving for 3.5 min: fades of 5 s on average every 45 s, 90 % of the packets lost inside (289 crossings):

| | Exchanges lost | Laps lost | Lap delay, median / worst |
|---|---|---|---|
| Half of the fades near the CU: today | 6.7 % | **26** | 31 / 773 ms |
| ... journal | 6.7 % | **0** | 32 / 1619 ms |
| ... journal + listener | 5.8 % | **0** | 32 / 313 ms |
| Every fade near a hub: today | 6.5 % | **31** | 31 / 724 ms |
| ... journal | 6.6 % | **0** | 32 / 1727 ms |
| ... journal + listener | 5.5 % | **0** | 33 / 342 ms |

The listener brings few poll replies (the request must get through the main hub first) but brings the crossings
five times sooner.

A car's samples lost over 10 min, % (longest gap):

| Losses | k = 0 (today) | k = 1 | k = 2 | k = 3 | k = 2 + listener, half of the fades at the car | k = 2 + listener, fades at the hubs |
|---|---|---|---|---|---|---|
| 3 %, each packet on its own | 3.04 (30 ms) | 0.11 | 0.00 | 0.00 | 0.00 | 0.00 |
| Fades of 8 s every 40 s, 35 % lost inside, each on its own | 5.4 (70 ms) | 1.58 | 0.52 | 0.19 | 0.02 | 0.00 |
| The same, lost in runs of 40 ms | 5.5 (390 ms) | 3.61 | 2.84 | 2.26 | 0.50 | 0.16 |
| Fades of 2 s every 30 s, everything lost inside | 4.45 (2.9 s) | 3.48 | 3.44 | 3.41 | 1.73 | 0.59 |

Repeats remove scattered losses and do nothing for a run longer than k packets; the listener removes what is lost
near a hub and nothing of what is lost at the car. They add up.

In real time, RaceLab's real link and radio reader on a fake hub whose CU node runs the firmware's journal
(`racelab/tests/test_radio_fade.py`): a 4.5 s fade with 46 crossings (the CU keeps 16): none lost, each once, in
order, stamped within 0.5 s of the crossing, **the link connected again 108 ms after the fade**. The same fade on a
node without the journal: 16 of the 46 arrive.

## Not validated: needs the hardware

- The listener on a real C3: that promiscuous mode hands over the ESP-NOW frames at ~400 a second (header offsets
  from Espressif's documented frame format), that it hears long-range frames too, its USB under that load.
- The journal against the real CU: the node's own `"?$` on the CU's line (timing between a forwarded frame and a
  poll: the node waits for the reply's `$`, 50 ms at most), the CU kept awake up to 2 minutes after RaceLab stops.
- How losses are grouped inside a real fade (independent or in runs): it decides between the two middle rows above.
  The hub's new `Q,` lines give it: `recovered` against `lost`, per car, per second.
- The radio's retry count for ESP-NOW unicast (5 assumed): it scales the figures inside partial fades, not the
  conclusions.
- Two USB ports' arrival order (the merge's 10 ms margin).
- Air with eight cars at k = 2 (74 % computed): k = 1, or half the packets with twice the samples, before a full grid.

## Left open

- The add-on calls a car "off" when its IMU is silent for 0.3 to 3 s (`Car.off`): a radio fade of a
  second looks like a car off the track. All cars silent at once is the hub's side, not four crashes; a node that
  comes back with its clock continuous did not lose power. Not changed here.
- Bots after a fade longer than 3 s are held at zero until the app takes them back, as after any lost link.
- The CU firmware change (D) becomes easy once the node is rewired for CU updates over the radio; the journal then
  only keeps its polling role.
