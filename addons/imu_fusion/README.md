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
| `off` | no IMU sample for `off_silence_s`, or for `tumble_s` if it rolled or pitched over 3.5 rad/s as it was last heard (a jolt alone is not an off: 5 in 6 are no crash; `impact_hold_s` > 0 brings it back): the node is powered by the rails, so a silent IMU car has no power. It stands where it stopped (it is not driven on by a speed model) until its samples are back; then it is looked for around there, and anywhere |

Time is one clock: every record carries its capture time, source clocks (IMU node, CU `cu_ts`) are learnt automatically, late
data is replayed or applied with its own sigma inflated, a source's accuracy and a camera's lag / bias are learnt from the CU's
crossings, nothing to set (SPEC.md §5). `POST /camera` accepts an optional `age_ms` (age of the frame at send time).

Each car also carries `conf` (0..1, from the position standard deviation: 1 at <= 2 cm, 0 at >= 1.5 m (so the bots' minimum of 0.3 is a place known to about a metre), thresholds
`conf_sigma_hi_m` / `conf_sigma_lo_m`), published in `track.positions` and `/api/status`.

A car put back by hand may be near where it left or anywhere: its `conf` is 0.25 at most until a turn or the line has settled it
(with `grid` = 0: two turns). After a short circuit, which cuts every car's power for 7 s, a car is looked for where it rolled out, or stood,
first (`cut_stays`): in a race of 12 of them, replayed, the bots were right and sure of their place 0.3 to 0.5 s sooner (by two ways to rebuild
where they were). One car in ten is carried elsewhere meanwhile, and is then looked for in the wrong place first: one that drove into the cut is
believed there for 0.3 s in place of 0.2 (25 such returns, made up of real pieces).

An accelerometer can lie while its gyro is right: the Porsche's did, on and off, on 2026-12-26. Stuck at the end of its range, for up to
44 s, its samples are not heard (`acc_stuck`): its car is told as one that nobody hears, not as one that stands on the track while it drives.
Its zero can be off by 1 to 2 g too, until its next start. That is looked for in the 1.5 s after each start and put back (`acc_zero_s`; for a car
with its calibration sheet): 47 times in 3579 starts of five days, right each of the 35 times that lasted long enough to be checked. A zero that
moves in mid-drive is not seen before the next start. In the race where it was off for 60 s, replayed, the Porsche was more than 0.5 m wrong
4.3 % of its time in place of 10.1 (by another way to rebuild where it was, that counts the 44 s above too, 11 % in place of 16), and the other
cars were told as before.

A car whose lane is not known is published without `lane`: RaceLab then draws it between the lanes and a bot drives the
tighter one; the page / `GET /api/status` show `lane_known` and `lane_confidence`. A car with no IMU whose crossing is
`overdue_laps` lap times late stops where the speed model had it, with `conf` 0; a human car with no sample
and no fix for `lost_laps` laps is dropped from the positions. A car seen crossing the line while its node was
silent (worn braids: the node keeps restarting while the car drives) is driven on the speed model through its
silences, until it does a whole lap with its node alive. A hand-driven one is not `off` in them (`mute_line`), nor is one whose silence began
just before the line, unless it rolled or pitched over 3.5 rad/s in its last half second or missed its next pass: its place is soon worth
nothing (`conf` 0, 1.4 s after the last sign of it). The `conf` of a silent car's place falls to 0 over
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

A bot's motor is a sensor too (`motor` = 1; 0: as until 2026-12-23, even while the cars drive). On a straight nothing else tells the
speed: 0.5 m/s too much out of a corner, or out of a hole, stayed until the next corner, and the bot braked a metre too soon. On the
order it was sent, a measured motor (the car's calibration sheet) gives the acceleration that is felt at one speed only, or the car is
blocked. In a hole it pushes no harder than the wheels hold (`push_max` of the sheet), and a hole that lasts begins with 0.1 s without
power. A human's throttle is not known: his car is told exactly as before. Tuned on the evening of 2026-12-22 and one session of the
23rd, judged on another (a bot, 25 laps with a hole every 3 s, fed again as live):

| share of the driving time, or metres | `motor` = 0 | 1, no `push_max` | 1 |
|---|---|---|---|
| the place told is more than 0.5 m wrong | 8.3 % | 4.6 % | **3.5 %** |
| ... and a bot would drive on it | 5.3 % | 3.7 % | **2.4 %** |
| at the end of the longest straight, the place is too far by (median, nine times in ten under) | 0.43, 1.03 m | 0.30, 0.73 m | **0.21, 0.65 m** |
| `conf` under 0.7 | 12.8 % | 9.3 % | **9.2 %** |

### A network taught on your track (`ear.py`; `ear`: 0 to do without, 1 the network, 2 and 3 with the grid)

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

The next day it had not heard either (2026-12-23: 157 laps of bots and humans, 22 minutes, more silences of the sensors): over 0.5 m
wrong 12.8 % of the time by the locator, 7.8 % with the network; a bot would drive on it 6.5 and 3.0 %; crawl 12.0 and 11.4 %; the
lane right 77 and 86 %, wrong 2.0 and 3.4 %. Four fifths of that is won in the silences of the sensors and the 3 s after them (55 % of
the driving that day); during those of half a second that the cars' new firmware leaves: 49 and 22 % wrong. At the line, 125 crossings:
16 and 11 wrong, too few to tell them apart. Over 3 m/s the network alone hears one car, the Audi, 0.3 m/s too slow, on both days.

Those are the figures of the network alone (`ear` = 1) against the grid as it was then, without the motor. With `ear` = 2, the default, the
grid and the network say one place together (SPEC.md). How, was chosen on the evening of 2026-12-22 and one session of the 23rd. The network
taught again with four sessions of the 23rd, on the fifth, that it had not heard (fed again as live, the motor heard):

| share of the driving time, or seconds | `ear` = 0 | 1 | 2 |
|---|---|---|---|
| a bot (BMW, 25 laps, 4 min): the place told is more than 0.5 m wrong | 4.4 % | 1.9 % | **1.8 %** |
| ... and it would drive on it | 3.2 % | **1.6 %** | **1.6 %** |
| ... told over 1 m too far, `conf` 0.7 and more (it brakes too early) | 2.8 s | 0.2 s | **0.0 s** |
| ... told over 1 m behind, `conf` 0.7 and more (it brakes too late) | **0.0 s** | 0.2 s | **0.0 s** |
| `conf` under 0.7 | 10.5 % | 11.5 % | **6.8 %** |
| the lane told is the right one / the wrong one | 84.4 / 1.6 % | 92.0 / 0.9 % | **92.1 / 0.8 %** |
| by hand (Audi, 35 laps, 4 min): the place told is more than 0.5 m wrong | 14.5 % | 5.0 % | **4.9 %** |
| ... and a bot would drive on it | 8.5 % | **1.7 %** | 2.2 % |
| the lane told is the right one / the wrong one | 77.1 / 5.3 % | 90.8 / 3.0 % | **91.2 / 2.4 %** |

Against the grid the gains of 2 hold when the laps are drawn again (that bot, place: -2.6 points, -4.0 to -1.3 nine times in ten). Against the
network alone the errors are the same; what 2 brings is less doubt (-4.7 points, -7.1 to -2.5). No other bot could be judged: the network has
heard all their sessions.

A network that never heard the bots of the day is another matter. The one before it, on three sessions of the 23rd (36 laps of bots): at the
end of the longest straight both together are more than 0.5 m wrong 32 % of the time, the grid alone 22 %. For such a network, 3: a bot whose
motor the grid hears keeps the grid's place, and only its lane is told by both (88.5 % right, the grid 81.3 %).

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
- never mute while it runs: when the sensor does not answer, "no measure" packets keep the pace (SPEC.md §1), so the hub still
  hears the car and how strongly. Once a second it also says how warm its chip is and how many reads have failed since it
  booted. Both start before the hub can confirm a new image, so one that crashed on them goes back to the one before.
  Emulated only (2026-12-23): 107 a second while the sensor is gone, no gap in the numbers;
- never stuck: the I2C is done in software (`firmware/node/src/soft_i2c.h`; the chip's own could block one read for
  1.02 s next to the motors, 961 times in 36 sessions), so a read that goes wrong costs 2 ms, frees the bus, and is
  refused if a disturbed clock spoiled it; the bus is also freed before every sensor init (a cut can leave the sensor
  holding SDA low), a missing sensor is tried again every 50 ms, a sensor that stops answering for 10 reads (20 ms) gets
  its settings again (read back: noise must not leave it on another range), its own reset every 8th try, one that lost
  its settings (it lost its power and the ESP did not) is reset, a `loop()` stopped for 3 s restarts the node (watchdog; a
  `-DTEST_HANG` build shows it), and so do 3 s of packets the radio refuses;
- the guard, only in the `node_guard` image (`pio run -e node_guard`): a chip that hangs next to the motors (9.2 s of
  silence each time, 6.5 to 6.9 s when it crashed) is reset by the RTC watchdog after 0.5 s. It waits 10 s around flash
  writes, is off from the start of an update to the next boot, and stays off after 3 watchdog resets in a row (5 s of
  normal running or a power cut end the row): such a car does what it does without the guard, and can still be updated
  over the radio. Its resets show as `rst=W`, like those of the other watchdogs, and a crash can show so too: the guard
  does not wait for the end of the crash handler;
- each boot is seen from the computer: the node's hello (at boot, then every 2 s) carries why it booted and its
  boot count (`rst=P/12`, `firmware/esp32/README.md`), `tools/espnow_ota.py --list` shows it;
- its packets' clock starts from a random value at each boot (SPEC §1).

**The software I2C, the guard: what each is for, and in which order** (2026-12-23: simulated and emulated only, neither
has run on hardware). They answer two different faults: the car that hangs the most (74 of the 141 hangs of 9.2 s) had 2
blocked reads, the one with the most blocked reads (597) hung 36 times. So the standard image should end the holes of
1.02 s and leave the hangs. There it looks like the chip itself is upset: on the car that hangs the most, its clock also
jumps ahead (8 to 176 s, 26 times in 2.3 h), 5 times in the half second before a hang. The guard only makes them short;
the cure is more likely in the car (supply and ground of the ESP32, noise suppression on the motor).
1. The standard image, on one car, the one with the most blocked reads. No second car before the first one has: driven 5
   minutes with no hole of 1 s, about 100 samples/s (the `I,` lines: a mute sensor now sends as many `N,` ones, which must
   stay a few per boot), and no restart but its power cuts; shown the acceleration and the gyro it had before, at rest; taken an update that starts from this image, and come back `state=valid`.
2. `node_guard`, on no car before a spare ESP32-C3 with a sensor, USB at hand, has: run for over 60 s with the same boot
   count (`rst=`); come back by itself, `rst=W`, from a hang in the middle of a read (`PLATFORMIO_BUILD_FLAGS=-DTEST_HANG
   pio run -e node_guard`, then a restart over the radio: about 0.7 s of silence 20 s later); taken two updates that start
   from it, after over 30 s of running: to itself, then to the standard image.

The receiver cannot sleep between packets with this SDK (Arduino 2.0.17 / IDF 4.4: the ESP-NOW wake window is
accepted and changes nothing, the node answered the hub in 12 ms at any time), so the node draws the same as before.

**Run**: with RaceLab, switch the extension on (Settings › Extensions): RaceLab owns the receiver's port (its
radio network) and hands this add-on the lines (`subscribe {radio: true}`, `sources.RaceLabSource`). Without
RaceLab: plug the receiver in, find its port (`ls /dev/cu.usbmodem*`), then
`python -m imu_fusion --serial /dev/cu.usbmodem1101`. The receiver prints `#` comments, one `I,...` line per packet
and an `H,...` line each second. For a node used over BLE alone, set `TRANSPORT TR_BLE` and run `python -m imu_fusion --ble`.
