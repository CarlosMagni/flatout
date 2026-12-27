# IMU fusion add-on: contract

Goal: each car carries an IMU (MPU-6050 on an ESP32-C3). This add-on turns the IMU samples, the
CU's lap crossings and the assembled track map into car positions, and gives them to RaceLab as a
track connector. RaceLab itself does not change: the add-on is an outside program, like trackloc.

## 1. Car node -> receiver (ESP-NOW, ESP32-C3)

One packet every 10 ms (100 Hz), little-endian, 20 bytes. The node reads the MPU-6050 at 500 Hz (its own low-pass at
~94 Hz) and sends the mean of 5 readings, stamped at their middle: clean raw data, no aliasing of the motor and wheel
vibrations, barely smoothed. The filtering that depends on the car is the add-on's (below, "Per-car IMU filtering").

| offset | type | field |
|---|---|---|
| 0 | u8 | magic `0xA5` |
| 1 | u8 | low half: node id (1..8, set in the node's firmware); high half: k, how many earlier samples follow the 20 bytes (0..3; 0 = the packet of before) |
| 2 | u16 | sequence number (wraps) |
| 4 | u32 | node time, µs (wraps); starts from a random value at each boot, so a reboot is a jump no clock mistakes for late packets |
| 8 | i16 x3 | accelerometer x, y, z, raw MPU-6050 counts, range ±4 g (8192 LSB/g) |
| 14 | i16 x3 | gyro x, y, z, raw counts, range ±500 °/s (65.5 LSB/°/s) |

Then, over ESP-NOW only, k times 14 bytes, newest first: the samples of the k packets before this one
(`IMU_REDUNDANCY`, 2 by default): `u16` how long before this packet's node time (µs), then the same 6 values. A
packet lost on the radio costs nothing while one of the next k gets through: the receiver prints every sample
once, in order (`firmware/esp32/lib/imu_link/imu_link.h`; why: docs/superpowers/specs/2026-12-20-radio-transport-design.md).

Axes on the car: x forward, y left, z up (the node firmware remaps the chip's axes with a
compile-time setting; the add-on can flip signs per node).

A car whose sensor does not answer sends its first 8 bytes only (high half of the node byte: 15), at the same pace: that number
has no sample, but the car runs and is heard. Over ESP-NOW only. Once a second, 12 bytes (high half: 14, number 0) say how
warm its chip is (i16, 0.1 °C) and how many reads have failed since it booted (u16): no sample either. A power cut or a hung chip sends nothing.

The same 20-byte struct is the value of a BLE GATT notify characteristic, for a node used over
Bluetooth directly (no receiver):
- service `6e400001-b5a3-f393-e0a9-e50e24dcca9e`;
- characteristic `6e400003-b5a3-f393-e0a9-e50e24dcca9e`;
- device name `racelab-imu-<id>`.

## 2. Receiver -> computer (USB serial, 921600 baud, text lines)

- `I,<id>,<seq>,<t_us>,<ax>,<ay>,<az>,<gx>,<gy>,<gz>` once per sample (same raw values), in order: a received
  packet's own, and before it those of the lost packets that it still carries;
- `N,<id>,<seq>,<t_us>` in its place when the car runs and its sensor does not answer: that number has no sample;
- `R,<id>,<seq>,<dBm>` how strongly packet `seq` was heard, after its line;
- `V,<id>,<t_us>,<degrees C>,<failed reads>` once a second: the car's chip, and its sensor since it booted;
- `H,<receiver_t_us>,<packets_last_s>,<lost_last_s>` once a second;
- `#...` for comments (boot banner, errors). Unknown lines are ignored.

## 3. Add-on -> RaceLab (the existing API, docs/api.md)

- **Reads:**
  - `meta` → `track` (the assembled map: points, length_m per lane, finish, changers, pit, sectors);
  - the WebSocket events `crossing` / `lap` (slot, sector, cu_ts), plus `state` (cars, bots).
- **Publishes:** `track.positions` (cars: slot, s from the finish line, lane, v m/s, off, conf 0..1, heard: s since its
  sensor's last sample) at 20 Hz. Plus `connector.set` with its name, a status line and `ui_url` = its own page.
- **The map:** it does NOT send `track.set`. RaceLab's map is the assembled layout.

Camera: trackloc's positions can come in as a second measurement on the add-on's own HTTP API
(`POST /camera`, same body as `track.positions`). The add-on is the only one publishing to
RaceLab, so there is never a conflict over who owns the track.

## 4. Add-on's own page and API (http://127.0.0.1:8140)

- `GET /`: the settings and live page, opened from the connector card in RaceLab (System, advanced
  mode). It shows each source (state, records, outliers gated, last record), each node (link, rate, losses,
  live gyro) and each car: s, position confidence, v, lane, off and the innovation of the last fixes.
- `GET /api/status`: JSON of the above.
- `GET /api/params`, `POST /api/params`: every tunable (node id -> slot, axis signs, filter noises,
  off-track thresholds, publish rate), saved to `~/.racelab/addons/imu_fusion.json`.
- `POST /camera`: camera positions (see §3).

RaceLab's MCP reaches this API through the connector card's `ui_url`.

## 5. Sources: the common interface

Every localisation input is a `Source` (`measure.py`) that turns what it sees into `Measurement`s and calls
`hub.emit(m)`; the EKF (`ekf.py`) consumes them generically by `kind` and never knows who sent them. Adding a source
(a second camera, more IMUs) means writing one class and `hub.add(it)`; the filter is not touched.

`Measurement(slot, t, kind, value, sigma, source)`: `t` is the add-on's clock (`time.monotonic`) at which the value is
true, `sigma` its standard deviation in its own unit, `source` the emitter's name.

| kind | value | sigma | gated |
|---|---|---|---|
| `pos` | s in m along the centre line from the finish line | m | yes |
| `sector` | CU line crossing at a known s: 0 = finish line (the CU's T0), k >= 1 = the map's k-th Check Lane | m | no |
| `speed` | speed m/s | m/s | no |
| `yaw` / `ay` | gyro z minus bias rad/s (= v·κ) / lateral accel m/s² (= v²·κ) | same unit | yes |
| `accel` | forward accel m/s²: moves v between measurements, marks the IMU alive | - | no |
| `restart` | the IMU samples are back after `value` s without any | 1 = the node rebooted (it had no power), 0 = it kept its clock (out of radio range) | no |
| `dspeed` | change of speed (the speed model's feed-forward) | - | no |
| `lane` / `off` | 0 or 1: a lane vote / off the track | - | no |

Gating: a gated record whose innovation is beyond `gate_sigma` is down-weighted (its noise is inflated to the gate),
never dropped, so a lost filter cannot lock itself out. Crossings are not gated: they are the reference.

`Source`: `name`, `stale_s`, `start()`, `stop()`, `health() -> dict`. Implemented: `CuSource` (CU sector n -> `sector` n-1,
timestamp minus `fix_delay_s`), `CameraSource` (`POST /camera` -> `pos`, `speed`, `lane`, `off`), `ImuSource` (a serial / BLE /
replay transport -> `yaw`, `accel`, `off` on impact), `SpeedModelSource` (motor model / lap profile -> `speed`, `dspeed`).

Output: per car `conf` in 0..1 from the position standard deviation `sqrt(P[s,s])`, one function `Params.conf`: 1 at
<= `conf_sigma_hi_m` (2 cm), 0 at >= `conf_sigma_lo_m` (1.5 m), linear between. It is published in `track.positions`
(optional field, see docs/api.md) and in `GET /api/status` (`cars[].conf`, plus `sources[]`: name, state ok / stale / idle,
records, outliers gated, age, extras).

### A car with an IMU: the particle locator (locator.py)

From its first sample a car has a particle filter on (s, lane, v), `pf_n` hypotheses, stepped at `pf_hz`. Each is moved
by the forward acceleration (`ax_gain`, noise `pf_accel_sigma`, speed in 0..`v_max`) and weighted by two readings:

- the yaw rate against v·κ (noise `pf_yaw_sigma` + `pf_yaw_rel` of the rate, a floor `pf_outlier`);
- in a curve, the sideways acceleration over the yaw rate squared: the radius driven, whatever the speed. The two slots
  of an R1 read 0.215 and 0.325 m, so this tells the lane (`pf_ay_sigma`, `pf_ay_rel`).

κ is the slot's as the car's body follows it: the guide tows the body like a trailer, `tow_m` behind (`trackmap.towed`).
A hypothesis changes lane where the track lets it: at a merge always, at a changer for a share of them
(`lane_change_human`, `_asked`, `_unasked`). The lane belongs in the filter: between a yaw rate and a speed stands the
slot's radius, and a car believed on the wrong one leaves a curve 17 % too slow or too fast.

The weighted circular mean and standard deviation are the car's s and sigma (so `conf`), the weight of the hypotheses on
lane 1 its lane. Camera, CU lane sensor and crossings weigh or move the same hypotheses.

- a CU crossing puts every hypothesis at the line plus what it has driven since the crossing's own time (each keeps
  3 s of its own odometer: a crossing heard 1.5 s late is placed exactly);
- no crossing needed: a car is found from the sequence of curves alone, and locked once its sigma is under `conf_sigma_lo_m`;
- samples back after a hole (`restart`): the node kept its clock = radio hole, the hypotheses drive on for that long;
  it rebooted = the car had no power: it coasted (`coast_decel`), and after `off_silence_s` or more it was taken off
  and put back: each hypothesis is moved by `putback_sigma_m` (std dev) and a share `putback_any` of them restart anywhere;
- lost (the mean likelihood under `pf_lost_fit` over `pf_lost_s`): a share `pf_lost_share` of the least likely
  hypotheses restart where the gyro fits now (a curve turning that way, or a straight), near a current hypothesis first.
  From then on the car is doubtful (`conf` at most 0.25), as it is after a put-back: until it went through two turns or
  crossed the line, or, not after a put-back, until it is found again (one cluster, the gyro explained) within 2 s where
  it can have driven since the last place it was sure of: from 1 m behind it to 1 m further than its speed takes it;
- while an IMU car is silent it stands still (`off`), it is not driven by the speed model. One that tumbled (roll or pitch over 3.5 rad/s in
  its last half second) is `off` after `tumble_s`, 0.4 s, where it was last heard; any other after `off_silence_s`, where it rolled out. Exception: a car seen
  crossing the line while silent drives without its IMU (`blind`): speed model through the silences, a wide locator
  at each return, used once it has found the car, until a whole lap with the node alive. Driven by hand it is not `off` in
  its silences, `conf` 0 from 1.4 s after the last sample or line on (`mute_line`; one packet in ten of a car was heard on
  2026-12-26: told off 114 times while it drove, 36 so), unless it tumbled just before (over 3.5 rad/s: it lies there) or missed its next
  pass. Nor is one whose last sample is older than its crossing, by however little: it stays where it was told, and its locator takes
  over again when the samples come back.

- standing: a car whose acceleration does not shake (fast noise over ~0.1 s under `still_vib_ms2`; measured 0.02-0.03
  m/s² standing, over 0.6 as soon as the motor turns) is not moving: every hypothesis is held at speed 0;
- a hole in the samples of a human's car in its rhythm (the lap before was driven through with no crash, no put-back,
  the locator never lost) is driven at the car's own lap profile.

### The exact locator (grid.py): the default; `grid` = 0 goes back to the particles

The same readings, the same noise models, no particles: the chance of every (slot, speed, place), on a grid of 2 x 54 x
about 490 cells (0.1 m/s, 4 cm), 25 steps a second. Nothing is drawn at random, thrown away or thrown back in, so the rules
above for a lost car are gone: a car put back is everywhere it may be, each place with its chance, and the turns settle it. It
is believed (`conf` over 0.25) after one turn or the line, not two.

- the forward acceleration changes the speed of every hypothesis alike: the rows' own speed moves (row j is v0 + 0.1 j), and
  nothing is smeared from one row to the next; a row moves by whole cells and keeps its remainder;
- told: the metre of track that holds the most chance, and as `sigma_s` the spread around it, a hypothesis further than
  3 m counting for 3 m (`FAR_M`): a few per cent of chance on the other side of the track are a doubt, not a panic;
- after a hole of 0.25 s or more a small network (comeback.py: 26 inputs, 32 wide) says how far the car went, give or take,
  the chance that it is around there at all, and its speed; the grid is moved and widened by that much. It starts from the
  physics (the motor of the car's sheet on the orders really given, or a human's pace) and says how far from there;
- a car back within 9 s of a short circuit (RaceLab's `short_circuit` event: the CU cuts all the rails for 7 s) was most likely not put back by hand:
  it is where it rolled out (`coast_decel`), or stood, 0.3 m give or take, with a chance of 0.8, else anywhere, on the slot it was on, and is believed
  as soon as its spread says so (`cut_stays`). That lap teaches no pace. Told 7 s late, as the car is back already (once in 12: the CU's own link
  went first), the event does nothing;
- a changer's rails cross 0.2 m after its place on the map: a hypothesis goes over there, once, in a hole too (the power is cut
  where the rail is, at the changers);
- a crossing of the line always wins, however sure the grid was of another place, however late it is heard (the grid keeps its
  odometer), and in a hole of the samples the hole starts again from there.

Both filters: during a hole the car is told where its motor takes it on the bot's orders (a human's car: his pace), and `conf`
falls as that gets wrong: 0.9 t^1.5 m after t seconds.

How well: the table in README.md. The rebuilt trajectories it is judged on are the same model run forwards and backwards in
time over the whole recording; they find 98.6 % of the line crossings hidden from them to better than 0.5 m.

### The ear (ear.py): a network taught on this track, when there is one; `ear` = 0 for the locator alone, 2 and 3 for the two in one

The locator is only as good as its model of the car and of its sensor: in the longest straight of the home track it told the cars
0.1 to 0.3 m too far on and 0.2 to 0.4 m/s too fast. A recurrent network (53 numbers heard each 50 ms, 192 of memory) was taught on
recorded sessions instead, against the trajectories rebuilt afterwards. It hears the calibrated samples as they arrived, how long the
car has been silent, a node's restart, the crossings as the CU told them, the orders in RaceLab's state, a pending lane request, the
motor of the car; no place, no speed, no lane, no map.

- it knows one track and the cars it was taught: its weights are a file of this RaceLab, `<data>/addons/imu_fusion/*.npz`, that holds
  the track's print (length, heading all round, switches), the cars and the motors they were taught with. No file for the track
  in use, a car it does not know or one with no calibration sheet: the locator alone;
- the locator still runs for every car. It keeps what is off, put back, standing, or gone silent; the ear gives the place, the
  lane, the speed and the confidence that are published;
- a step waits 30 ms for its last samples (RaceLab hands the radio's lines over in batches of 20 ms); what is published is carried on
  from the step to now by the accelerometer's own samples, as the locator's is;
- a car that stands has nothing to hear, and the ear forgets where it is (sure 0.9 to 0.1 in seconds; an Audi put 7.6 m away in 78 s,
  2026-12-23). The surer of the two is published, and it does not move. When the car goes again, or falls silent there, the locator
  is published until the ear is the surer: 79 cars sure of their place, made to stand 20 s more, 0.3 s after they went: 54 would have
  crawled and 27 were over 0.5 m wrong by the ear, 0 and 5 this way (replayed);
- a loop that stood still makes up the steps it missed, at its second turn: on the real programs, stopped for 0.9 to 4.5 s, the first
  one comes before the lines that waited are read, and is left to the locator. These lines keep the hours they came in at
  (`SAME_CLOCK_S`). Over 5 s behind, the delay of that second turn included (0.5 s after a stop of 4.5 s), the ear starts from nothing;
- its confidence is the chance it gives to the 0.6 m around the place it tells, put on the locator's scale so that both are sure
  as often (`conf` in the file); a lane is told from the least chance `lane` on;
- it and the locator over 1 m apart for over 2 s: one of them is lost, `conf` is 0.25 at most;
- a fast car heard as a slow one is left to the locator: the motor of its sheet, on the orders it was sent, says over 3 m/s, the ear
  0.8 less for 0.1 s, and the locator is nearer the motor (a power cut, that the motor does not know of, is not that). For a second
  each time, and for good after five times in a minute: then this network does not suit this car. Not in a silence of the sensor: the
  locator then only repeats the motor, and full throttle is where the chips fall silent (2026-12-23: 18 of 31 times, one Audi left to
  the locator for good). Of the times that remain, the ear was the nearer to the truth in all 9 that could be judged that day.

With `ear` = 2 (the default) the two are published in one (`GridLocator.with_ear`), at each publication:

- the grid's chance of every slot and 5 cm of the centre line (in a hole of the samples: spread by how unsure the metres driven since are)
  and the network's, brought to the same instant;
- their geometric mean. The powers add up to 1: the two heard the same samples, and their errors go together (correlation 0.5), so their
  product would count the same evidence twice. Each has its power by what it knows, the information of its distribution over "anywhere";
  at equal knowledge the network has 0.7. One that knows nothing (a car that stood long, a start) thus leaves the other as it is;
- the place, the lane and the spread are read on it as on the grid. The spread is told 1.25 times wider, for the errors in common. Where
  both are sure (`conf` over 0.5) of places over 1 m apart, `conf` is 0.25 at most: the place told was wrong 58 % of the time then. And
  they are never surer together than the surer of the two;
- the speed is that of the grid's hypotheses at that place; for a human's car, whose motor the grid cannot hear, the network's;
- nothing goes back into the grid: a network sure and wrong takes no place away from it. Off: the locator alone, as above. Standing: it too, but where
  both had the car as it stopped (by the locator alone it jumped, up to 2 m, and back as it went).
- `ear` = 3: the same, but a bot whose motor the grid hears (`motor`, its sheet, its orders) keeps the grid's place, speed and `conf`; only
  its lane is read on the two. For a network that never heard such bots: the grid knows their motor, it does not.

What a network of this kind leans on is not always what one would think. The first one, taught on real sessions alone, knew a car's
speed by how much its sensor shook (roll and pitch: 0.15 rad/s at a crawl, 0.9 at 4 m/s): right on every real car, and 1.5 m/s
too slow on a simulated one whose sensor shook as little at any speed. Teach it on cars that shake more, less and not at all, and
judge it on fast laps set aside, not only on an evening of slow ones.

The forward acceleration can be trusted over a straight only when the chip's vertical is right: with the calibration
sheet (docs/calibration.md) it gives the map's lengths to about 1 % (2026-12-22, five straights); with a vertical learnt
while driving, wrong by up to 19 degrees, it said nothing of the speed there.

A node reboot is told from a radio hole by its sample counter and its clock no longer agreeing on the time since the
last sample (`Node.rebooted`); its clock map then starts anew.

Two faults of an accelerometer whose gyro is right (the Porsche's, and the BMW's on 2026-12-21; why is not known):

- stuck at the end of its range, one axis or three: such a sample is not heard (`acc_stuck`). It is the mean of 5 readings, so a knock costs one of
  them at most. The car is then silent: off, or driving unheard (`mute_line`);
- its zero off by 1 to 2 g until it starts again (`Node._zeroed`, `acc_zero_s`): the median of the 1.5 s after each start of the node, or of its sensor
  alone, against the vertical of the car's sheet. Over 3.5 m/s² off along the car or 2.4 upward (sideways alone it may be a turn), and its length over
  2 m/s² from 1 g (or the car lies askew), it is taken off every sample until the next start. Nothing is put back in those 1.5 s, nor when the zero
  moves later, in mid-drive (at least four times in five days, 4 to 17 s after a start). The status shows it (`nodes[].zero`).

The CU's clock restarts with each session start: RaceLab's `session` event with state `grid` resets the CU clock map
(`Hub.session`); without the event, two crossings in a row the same amount later than the clock says do.

### Per-car IMU filtering (vibration.py)

Each IMU sample goes through one straight pipeline (`ImuSource.ingest`): convert (counts -> SI, the car's calibration sheet, gyro bias
learnt while standing) -> filter the yaw rate and the three accelerations -> crash test -> emit `off` / `accel` / `yaw`. The filter of each signal is one `AdaptiveLowPass` per car:

- vibration level: the second difference of the samples (zero for a smoothly moving signal, a corner entry included)
  averaged over `vib_tau_s` gives the RMS of the car's fast noise;
- low-pass: a 2nd-order Butterworth whose cut-off is set from that level so that about `yaw_noise` / `acc_noise` is
  left, between `*_fc_min` and `*_fc_max`: a smooth car keeps a high cut-off (little delay), a shaky one is smoothed more;
- the filter's delay is given back (the value is emitted at the sample time minus its group delay), and the noise it
  leaves is added to the measurement's sigma: a shaky car's IMU counts for less;
- crash: the high-passed acceleration (input minus low-pass) above both `impact_ms2` and `impact_k` times the car's own
  vibration = `off`. A car that has always shaken does not set it off; a jolt does. No IMU sample for `off_silence_s` is
  `off` too (a deslotted car loses its power: with the node's 100 µF hold-up capacitor, a braid bounce does not).

The page shows per node its vibration (yaw, accel) and the cut-offs it got.

### Time, late data, learnt accuracy, calibration

- **One clock.** `Measurement.t` is the capture time on the add-on's clock (`time.monotonic`), never the arrival time;
  `rx` is the arrival. IMU node time (µs, wraps) and the CU's `cu_ts` (ms, in the `crossing` event) are mapped by
  `ClockMap` (`clock.py`): offset = minimum over a sliding window (`clock_window_s`, `cu_clock_window_s`) of
  arrival − source time, which contains the smallest transport delay; `link_latency_s` (IMU) or `fix_delay_s` (CU) is
  subtracted again. Drift is followed (old samples leave the window); a source clock that restarts is re-learnt after 5 far-off
  samples. A crossing without `cu_ts` is placed at arrival − `fix_delay_s`.
- **Camera.** `POST /camera` takes an optional top-level `age_ms`: how old the frame was when the poster sent it, measured
  by the poster (frame grab to send). Capture = arrival − age. No shared clock is needed and nothing to keep in sync; a poster
  that cannot say sends nothing and the camera's lag is learnt from the crossings (below).
- **Late measurements.** Each car keeps `hist_window_s` (0.5 s) of history (state before every measurement / clock step).
  A measurement older than the car's time goes back to its time and replays what came after (exact: the same result as if it
  had arrived on time). Older than the history: applied at the oldest kept state, its own sigma inflated with its age
  (a position: + `late_speed_rel`·v·age and carried forward; other kinds: × (1 + age / `late_tau_s`)). Only the
  measurement's sigma is inflated, never the state covariance, so a late record can only reduce the uncertainty.
- **Learnt accuracy.** Per source and kind (`pos`, `speed`; not the CU, not the speed model) an exponentially
  weighted mean (`acc_alpha`) of the normalised innovation² (`y²/S`, gated outliers excluded) scales the sigma the source reports
  by its square root, clamped to [`acc_min`, `acc_max`] = 0.5..4.
- **CU crossings are the anchors**: near-certain (`fix_sigma_m` = 1 cm), never gated. At each T0 crossing the car's true s is
  known, so each `pos` source is calibrated (`calib.py`): its series read at the crossing is off by b − v·d (bias b, lag d);
  a 2-parameter recursive least squares tracks both and later records are corrected (t − d, value − b). The other sectors'
  sensor offsets (undocumented position inside the piece) are learnt as an EWMA of the calibrated camera's s at the crossing
  minus the map's, bounded to ±5 cm; T0 is the datum (offset 0). Shown per source on the page ("calibration").
- **Load.** `/api/status.load`: `cpu_share` (time inside the filter / wall time, last 5 s), `latency_ms_mean` / `_max`
  (time to apply one measurement), `replays_s`, `records_s`. The page shows it in its top line.
