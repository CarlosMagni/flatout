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
| IMU samples | yaw rate = v·κ(s), lateral accel = v²·κ(s) (κ from `racelab.bots.profiles.curvature`, in the lane's own curvature), forward accel moves v between measurements, gyro bias |
| camera (`POST /camera`) | absolute fix (+ speed, lane) |
| lane | log-odds votes: IMU curve radius (a_y/ω² against each lane's radius), camera lane, and a bot's lane request at a changer (the map's `changer_moves`); the published lane flips only past a hysteresis |
| `off` | an impact (|a| over a threshold) or no IMU sample for 300 ms; cleared by the next fix |

Time is one clock: every record carries its capture time, source clocks (IMU node, CU `cu_ts`) are learnt automatically, late
data is replayed or applied with its own sigma inflated, a source's accuracy and a camera's lag / bias are learnt from the CU's
crossings, nothing to set (SPEC.md §5). `POST /camera` accepts an optional `age_ms` (age of the frame at send time).

Each car also carries `conf` (0..1, from the position standard deviation: 1 at <= 2 cm, 0 at >= 50 cm, thresholds
`conf_sigma_hi_m` / `conf_sigma_lo_m`), published in `track.positions` and `/api/status`.

`track.positions` never carries `lane: null`: an unsure lane is published as the most likely one, and
the page / `GET /api/status` show `lane_known` and `lane_confidence`. A human car with no IMU and no
fix for `lost_laps` laps is dropped from the positions.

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

**Run**: with RaceLab, switch the extension on (Settings › Extensions): RaceLab owns the receiver's port (its
radio network) and hands this add-on the lines (`subscribe {radio: true}`, `sources.RaceLabSource`). Without
RaceLab: plug the receiver in, find its port (`ls /dev/cu.usbmodem*`), then
`python -m imu_fusion --serial /dev/cu.usbmodem1101`. The receiver prints `#` comments, one `I,...` line per packet
and an `H,...` line each second. For a node used over BLE alone, set `TRANSPORT TR_BLE` and run `python -m imu_fusion --ble`.
