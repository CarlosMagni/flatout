# imu-fusion: car positions for RaceLab from crossings, a speed model and (optionally) IMUs

An outside add-on, like `trackloc`: it connects to RaceLab's WebSocket and publishes `track.positions`
(20 Hz) plus a connector card ("IMU", status line, link to its own page). RaceLab does not change.
The wire contract with the car nodes / receiver is [SPEC.md](SPEC.md). It never sends `track.set`: the
map is RaceLab's assembled layout (`meta.track`).

Every input is a `Source` emitting `Measurement`s to the hub (kinds, gating and `conf`: [SPEC.md §5](SPEC.md)), so a new
camera or more IMUs plug in without touching the filter.

It is useful **before any IMU exists**: one EKF per car, `[s, v, gyro z bias]`, fed by whatever is there.

| input | what it gives |
|---|---|
| CU `crossing` events | absolute fixes: sector 1 = finish line (s = 0), sectors 2/3 = the map's `sectors` |
| a bot's throttle (`state.bots[].applied`) | speed between fixes: RaceLab's simulator motor model (`racelab.sim.physics`), its gain learnt per car at each fix |
| a human car (no throttle known) | speed between fixes: its own lap-time profile along s, rescaled at each fix (and refined by the IMU when there is one) |
| IMU samples | where the car is, from the curves it takes: the chance of every (place, speed, lane) of the track (`grid.py`; or 2000 particles, `locator.py`, with `grid` = 0), moved by the forward accel and weighted by the yaw rate against v·κ(s) (κ from `racelab.bots.profiles.curvature`). It finds a car with no crossing at all, and again after a crash; two possible places = a low `conf` |
| camera (`POST /camera`) | absolute fix (+ speed, lane) |
| lane | each hypothesis of the locator has its lane: in a curve the sideways acceleration over the turn rate squared is the radius driven, and the lane whose radius it is wins; a narrowing of the map (`merges`: every car ends on one lane), camera lane, a bot's lane request at a changer; told only when the odds are clear (`lane_llr_hyst`), else not known |
| `off` | no IMU sample for `off_silence_s` (a jolt alone is not an off: 5 in 6 are no crash; `impact_hold_s` > 0 brings it back): the node is powered by the rails, so a silent IMU car has no power. It stands where it stopped (it is not driven on by a speed model) until its samples are back; then it is looked for around there, and anywhere |

Time is one clock: every record carries its capture time, source clocks (IMU node, CU `cu_ts`) are learnt automatically, late
data is replayed or applied with its own sigma inflated, a source's accuracy and a camera's lag / bias are learnt from the CU's
crossings, nothing to set (SPEC.md §5). `POST /camera` accepts an optional `age_ms` (age of the frame at send time).

Each car also carries `conf` (0..1, from the position standard deviation: 1 at <= 2 cm, 0 at >= 1.5 m (so the bots' minimum of 0.3 is a place known to about a metre), thresholds
`conf_sigma_hi_m` / `conf_sigma_lo_m`), published in `track.positions` and `/api/status`.

A car put back by hand may be near where it left or anywhere: its `conf` is 0.25 at most until a turn or the line has settled it
(with `grid` = 0: two turns).

A car whose lane is not known is published without `lane`: RaceLab then draws it between the lanes and a bot drives the
tighter one; the page / `GET /api/status` show `lane_known` and `lane_confidence`. A car with no IMU whose crossing is
`overdue_laps` lap times late stops where the speed model had it, with `conf` 0; a human car with no sample
and no fix for `lost_laps` laps is dropped from the positions. A car seen crossing the line while its node was
silent (worn braids: the node keeps restarting while the car drives) is driven on the speed model through its
silences, until it does a whole lap with its node alive. The `conf` of a silent car's place falls to 0 over
`silent_forget_s`: by then it was picked up or moved, and no bot should wait behind it.

How well it does: the add-on itself fed again with 195 minutes of recorded driving (2026-12-21 and 22, humans and bots, 51
car-sessions, sensors with holes), against trajectories rebuilt afterwards from both ends of each recording; the network of
holes had never seen the session it was judged on.

| share of the driving time | particles (`grid` = 0) | grid |
|---|---|---|
| a bot would crawl, for want of a place (`conf` under 0.3, until 0.5) | 21.5 % | **6.4 %** |
| the place told is more than 0.5 m wrong | 14.3 % | **5.4 %** |
| ... and a bot would drive on it | 3.3 % | **2.9 %** |
| ... more than 1.5 m wrong, and a bot would drive on it | 0.97 % | **0.59 %** |
| the lane told is the right one / the wrong one (else: not known) | 68.7 / 5.5 % | **80.0 / 2.0 %** |

On its last evening alone (38 minutes of bots, the nodes' firmware of 2026-12-22): crawling 17.3 -> 4.0 %, more than 0.5 m wrong
11.2 -> 4.6 %, more than 1.5 m wrong and driving 0.54 -> 0.19 %.

At the CU's line, which owes nothing to either model, just before the car is told of its crossing and with its sensor heard
(1587 crossings): more than 0.5 m wrong 19.1 -> 10.1 %, crawling 22 -> 9 %, wrong and driving 4.0 -> 5.0 %.

In a hole of the sensor (33 real ones of a second or so, bots): the speed told is 0.5 m/s wrong at its end instead of 2.3, the place
0.7 m instead of 1.6.

### A network taught on your track (`ear.py`, `ear` = 0 to do without)

On a track and with cars it was taught, a recurrent network that hears the raw samples says where a car is, how fast, on which
lane, and how sure that is; the locator runs next to it and keeps all the rest (off, put back, standing). Its weights are not in
this repository, they know one track: a file in `<RaceLab data>/addons/imu_fusion/*.npz`, found by the track's print when the map
is loaded (SPEC.md). Without one, nothing changes.

The add-on itself, fed again with an evening the network had never heard (4 cars, 29 minutes driven by bots, 2026-12-22), lines and
loop as late as they are live, judged at the moment each position is published:

| share of the driving time | locator (grid) | with the network |
|---|---|---|
| a bot would crawl, for want of a place | **5.0 %** | 6.3 % |
| the place told is more than 0.5 m wrong | 6.4 % | **3.7 %** |
| ... and a bot would drive on it | 4.4 % | **1.6 %** |
| ... more than 1.5 m wrong, and a bot would drive on it | 0.30 % | **0.05 %** |
| the lane told is the right one / the wrong one (else: not known) | 70.3 / 3.4 % | **92.1 / 1.7 %** |
| error of the speed told, on average | 0.23 m/s | **0.18 m/s** |

It was set to doubt a little more than the locator does: in a simulated chain of the same cars at racing speed, crawling cost less than
the offs it saved.

The trajectories it is judged on were rebuilt from the same sensors. At the CU's line, which owes them nothing, the two are as good
as each other so far (125 crossings: 4 more than 0.5 m wrong for both). On fast laps it had never heard either (humans, under 10 s, with the
orders a bot would have sent), over 3 m/s: 1.1 % of the places wrong, the speed right to 0.02 m/s on average.

## Install and run

```bash
.venv/bin/pip install -e racelab -e addons/imu_fusion        # from the repository root
.venv/bin/pip install -e "addons/imu_fusion[serial]"         # + pyserial; [ble] adds bleak
python -m imu_fusion                                         # no IMU: crossings + speed model
python -m imu_fusion --serial /dev/cu.usbmodem1101 --record imu.txt
python -m imu_fusion --ble
python -m imu_fusion --replay imu.txt [--speed 4] [--racelab '']
```

`--racelab` defaults to `http://127.0.0.1:8130` (`--token` if RaceLab has one); the page is on
`http://127.0.0.1:8140/` (`--port`). Open it from the connector card in RaceLab (System, advanced mode).

* `GET /` page: per source state, records, outliers; per car s, position confidence, v, lane + its confidence, off, the active inputs (fix, motor/profile, IMU, camera) and the
  last innovations; per node link rate, losses, live gyro, learnt bias; every parameter editable.
* `GET /api/status`, `GET|POST /api/params` (saved to `~/.racelab/addons/imu_fusion.json`), `POST /camera`
  (`{"cars": [{slot, s, lane?, v?, off?}]}`, the body of `track.positions`).
* The server answers loopback `Host` only and refuses requests with a foreign `Origin`.

Replay files are the lines `--record` writes: `<host seconds> I,<id>,<seq>,<t_us>,...` (a raw serial dump works too).

## Tests

```bash
cd addons/imu_fusion && ../../.venv/bin/python -m pytest -s
```

Synthetic data comes from RaceLab's simulator (`sim.physics.Car` on an assembled layout with a changer and a Check
Lane); the IMU is built from the true curvature of the simulated lane plus noise and gyro bias. No hardware.


## Measuring and tuning on recordings (tools/)

`tools/replay_eval.py` replays recordings of real driving (the hub's lines, RaceLab's events and state, as written by
a recorder) through a fresh Hub, faster than real time, and compares what it would have published with what is known
of where the cars were: the CU's crossings at their own time (s = 0 there), and the gyro heading aligned on the map's
heading (s inside the curves). It reports two sets apart: **good laps** (no hole in the node's samples, no pit, a lap
time within 25 % of the car's median: the trusted set) and **odd laps** (crash, put back by hand, a stop: how fast the
fusion recovers). One figure sums it up, in metres: the error of a position the bots would use (capped at 2 m), 0.5 m
for a position they would ignore (`conf` < 0.3).

`tools/tune.py` searches the parameters that minimise that figure on some recordings and reports it on others it
never saw (`--fit`, `--validate`); keep a set of values only if both improve. Recordings are private data: they are
given on the command line, never stored in the repository.

```bash
../../.venv/bin/python tools/replay_eval.py RECORDINGS_DIR --params '{"node_slots": {"1": 0}}'
cd tools && ../../../.venv/bin/python tune.py --fit REC_A --validate REC_B --out best.json
```

### The gate: tools/bench.py

A change of the filter passes `tools/bench.py` before it reaches a car: every recorded session replayed as after a restart
of the app (a fresh Hub, nothing learnt), about two minutes with 3 processes, one table per car and day and the list of
violated invariants. It looks at what live fixes broke on 2026-12-22 and unit tests did not see: the chip's vertical, the speed
told to a car that stands or turns, the place told when a turn really starts (late = a bot brakes late), the lane,
the status page's JSON. Exit code 1: an invariant is violated; 2: a figure got worse than in `--baseline`.

```bash
cd tools && python bench.py ~/.racelab/sessions --track TRACK.json --params ~/.racelab/addons/imu_fusion.json --json before.json
python bench.py ~/.racelab/sessions --track TRACK.json --params ... --baseline before.json     # after the change
```

`--sheets FILE` gives each car its calibration sheet (without it: what a car nobody calibrated gets), `--only 20261222` keeps
one day, `IMU_FUSION_SRC=DIR` tests another copy of the sources. The limits are what the bots need, not what the
code reaches: those it misses are listed with their cause (`KNOWN` in the file), never loosened; until they are fixed, judge a
change with `--baseline`.

The lanes really driven come from the raw samples alone: a pass's radius falls in one of two clusters 10 cm apart, whose
middle gives the car's own offsets (radius and sideways). Checked on 2026-12-21 and 22: no bot that asked for nothing was ever seen
off the narrowing's lane in the turn after it (132 of 132), nor changing lane between that turn and the next one (122 of 122); two turns
with no changer between them agree 97 times in 100.

## Each car's physics, in RaceLab's garage

While the cars drive, `physics.py` measures each one (the car of a slot is RaceLab's drivers config, human or bot
is its `driven_by`) with the definitions of `tools/car_physics.py` (they share `pass_figures`): curve speed and grip
held in the passes, by lane, slides, yaw oscillation, offs and the grip just before them, laps, vibration, power cuts
and sensor dropouts, the accelerometer at rest. Every 3 minutes, at the end of each session and when RaceLab stops the
add-on, it adds what was measured to the car's section `physics` in RaceLab's garage (`garage.section.set`, written
with the rev it read: never over somebody else's write). The section holds:

- `data`: the figures, the shape of `car_physics.py`'s output, `schema: 1`: `human` / `bot` (each driver kind apart:
  `laps`, `lap_best_s`, `lap_median_s`, `drive_min`, `curve_passes`, `curve_speed_ms`, `grip_held_ms2`,
  `grip_by_radius.{inner,outer}`, `slide_beta_deg`, `yaw_oscillation`, `offs`, `offs_per_lap`, `offs_in_curve`,
  `a_lat_before_off_ms2`), `vibration`, `reliability`, `calibration` (`scale_ok`: the accel at rest within 15 % of
  g, else no absolute figure is to be trusted), `accuracy`, `seed`. A figure is `{value (median), ci95 (half-width of
  its 95 % interval, statistics only), n}` plus `p95` / `max` / `p90` where they mean something;
- `summary`: the headline figures for the garage list (of the driver kind with the most passes);
- `state`: per figure a histogram and counters, so that a session adds to what was known (over 5000 passes of a kind
  it all halves, so that a car that changes is followed).

A car the garage has no section for is seeded once from `~/.racelab/cars/physics/<car>.json` (the tool's output),
and its notes lose the "Physique mesurée" paragraph that held the profile before. Absolute accelerations and speeds
are known to about 15 % (sensor scale); a sensor that reads far off g at rest gets `scale_ok` false.

## Usage

```bash
python -m imu_fusion                                   # no IMU: CU crossings + speed model
python -m imu_fusion --serial /dev/cu.usbmodem1101     # with the USB receiver (--record FILE to record)
python -m imu_fusion --replay file.txt                 # replay a recording
```

Open the page from the "IMU" card in RaceLab (System, advanced mode) or at `http://127.0.0.1:8140/`.
It shows, per car, the position, the speed, the lane (with its confidence) and the active inputs (crossing,
motor/profile, IMU, camera). Per node, it shows the rate, the losses and the gyro. All settings can be changed
there and are saved in `~/.racelab/addons/imu_fusion.json`.

## Camera (trackloc) as one more input

Run trackloc with `--fusion-url http://127.0.0.1:8140/camera`. Its positions then reach this
add-on as camera fixes, weighed against the crossings, the IMU and the speed model, instead of
going to RaceLab directly. RaceLab gets one fused position per car and keeps the assembled map.

## Firmware

PlatformIO projects (Arduino, ESP32-C3) in `firmware/`: `node/` rides on the car, `receiver/` plugs into the computer.
`firmware/check_packet.py` checks the byte layout against SPEC.md and this add-on's parser
(`.venv/bin/python addons/imu_fusion/firmware/check_packet.py`).

**Wiring** (ESP32-C3 to MPU-6050 breakout): `3V3` to `VCC`, `GND` to `GND`, `GPIO8` to `SDA`, `GPIO9` to `SCL`
(pins in `firmware/node/src/config.h`). `AD0` to GND gives address `0x68`, to 3V3 gives `0x69` (`MPU_ADDR`).

**Settings**: everything is in `firmware/node/src/config.h` (or `build_flags = -DNODE_ID=3 ...` in `node/platformio.ini`):
`NODE_ID` (1..8, default 8 = no car yet: RaceLab's Devices panel shows it as a new device to give a number; matched
to a slot in the add-on page; only the first value: the node keeps its id
in flash, changed over the radio from RaceLab's Devices panel or `tools/espnow_ota.py --set-id`, so one image fits every car), `PIN_SDA`/`PIN_SCL`, `MPU_ADDR`,
`CAR_AXIS`/`CAR_SIGN` (chip axes to car x forward, y left, z up), `TRANSPORT` (`TR_ESPNOW`, `TR_BLE`, `TR_ESPNOW | TR_BLE`),
`WIFI_CHANNEL` (the receiver's `WIFI_CHANNEL` must be the same).

**Flash** (quit RaceLab first: it reads the hub's port and any ESP32 port that appears):
```bash
cd addons/imu_fusion/firmware/node     && pio run -t upload    # once per car over USB; its number in RaceLab after
cd addons/imu_fusion/firmware/receiver && pio run -t upload
```

**Updates over the radio**: after that one USB flash, a car is updated from the computer through the receiver
(the hub), its sensor answering or not, in ~50 s, with automatic rollback if the new firmware cannot hear the
hub: RaceLab's Devices panel (top bar), or without RaceLab
`python tools/espnow_ota.py --node 1 firmware/node/.pio/build/node/firmware.bin`. Its radio power is set the
same way (`--tx-power 15`). Details and safety: `firmware/esp32/README.md`.

**Power cuts** (a car loses its power at every braid bounce; measured 2026-12-19 on a car with a 100 µF capacitor
before its regulator: 12 cuts by hand and rolling, every one restarted the node, none was bridged):
- back on the air 208 ms after a restart (337 ms before: the sensor is configured first, without its 100 ms reset,
  and settles while the radio starts; the Wi-Fi driver is started once, without Arduino's WiFi class). Where the
  208 ms go: ~153 ms before `setup()` (the chip's ROM, the bootloader checking the image, ~0.14 ms per kB, and the
  system's start: nothing an update over the radio can change), 2 ms sensor, 47 ms radio, 12 ms to the first packet
  (the mean of 5 readings). A `-DBOOT_TRACE` build reports these times over the radio (`main.cpp`);
- nothing read for 40 ms after the sensor wakes (its first values are wrong): the first packet is a good one;
- never stuck: the I2C bus is freed before every sensor init (a cut can leave the sensor holding SDA low: up to
  9 clocks, then a STOP), a missing sensor is tried again every 50 ms, a sensor that stops answering
  for 10 reads (20 ms) gets its bus freed and its settings again, its own reset every 8th try (before 2026-12-22: after
  250 reads, a 1 s hole each time), one that lost its settings (it lost its power and the ESP did not) is reset, a `loop()` stopped for 3 s
  restarts the node (watchdog; a `-DTEST_HANG` build shows it), and so do 3 s of packets the radio refuses;
- each boot is seen from the computer: the node's hello (at boot, then every 2 s) carries why it booted and its
  boot count (`rst=P/12`, `firmware/esp32/README.md`), `tools/espnow_ota.py --list` shows it;
- its packets' clock starts from a random value at each boot (SPEC §1).

The receiver cannot sleep between packets with this SDK (Arduino 2.0.17 / IDF 4.4: the ESP-NOW wake window is
accepted and changes nothing, the node answered the hub in 12 ms at any time), so the node draws the same as before.

**Run**: with RaceLab, switch the extension on (Settings › Extensions): RaceLab owns the receiver's port (its
radio network) and hands this add-on the lines (`subscribe {radio: true}`, `sources.RaceLabSource`). Without
RaceLab: plug the receiver in, find its port (`ls /dev/cu.usbmodem*`), then
`python -m imu_fusion --serial /dev/cu.usbmodem1101`. The receiver prints `#` comments, one `I,...` line per packet
and an `H,...` line each second. For a node used over BLE alone, set `TRANSPORT TR_BLE` and run `python -m imu_fusion --ble`.
