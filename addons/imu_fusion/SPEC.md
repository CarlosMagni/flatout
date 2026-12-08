# IMU fusion add-on: contract

Goal: each car carries an IMU (MPU-6050 on an ESP32-C3). This add-on turns the IMU samples, the
CU's lap crossings and the assembled track map into car positions, and gives them to RaceLab as a
track connector. RaceLab itself does not change: the add-on is an outside program, like trackloc.

## 1. Car node -> receiver (ESP-NOW, ESP32-C3)

One packet per sample, 100 Hz, little-endian, 20 bytes:

| offset | type | field |
|---|---|---|
| 0 | u8 | magic `0xA5` |
| 1 | u8 | node id (1..8, set in the node's firmware) |
| 2 | u16 | sequence number (wraps) |
| 4 | u32 | node time, µs since boot (wraps) |
| 8 | i16 x3 | accelerometer x, y, z, raw MPU-6050 counts, range ±4 g (8192 LSB/g) |
| 14 | i16 x3 | gyro x, y, z, raw counts, range ±500 °/s (65.5 LSB/°/s) |

Axes on the car: x forward, y left, z up (the node firmware remaps the chip's axes with a
compile-time setting; the add-on can flip signs per node).

The same 20-byte struct is the value of a BLE GATT notify characteristic, for a node used over
Bluetooth directly (no receiver):
- service `6e400001-b5a3-f393-e0a9-e50e24dcca9e`;
- characteristic `6e400003-b5a3-f393-e0a9-e50e24dcca9e`;
- device name `racelab-imu-<id>`.

## 2. Receiver -> computer (USB serial, 921600 baud, text lines)

- `I,<id>,<seq>,<t_us>,<ax>,<ay>,<az>,<gx>,<gy>,<gz>` once per received packet (same raw values);
- `H,<receiver_t_us>,<packets_last_s>,<lost_last_s>` once a second;
- `#...` for comments (boot banner, errors). Unknown lines are ignored.

## 3. Add-on -> RaceLab (the existing API, docs/api.md)

- **Reads:**
  - `meta` → `track` (the assembled map: points, length_m per lane, finish, changers, pit, sectors);
  - the WebSocket events `crossing` / `lap` (slot, sector, cu_ts), plus `state` (cars, bots).
- **Publishes:** `track.positions` (cars: slot, s from the finish line, lane, v m/s, off) at
  20 Hz. Plus `connector.set` with its name, a status line and `ui_url` = its own page.
- **The map:** it does NOT send `track.set`. RaceLab's map is the assembled layout.

Camera: trackloc's positions can come in as a second measurement on the add-on's own HTTP API
(`POST /camera`, same body as `track.positions`). The add-on is the only one publishing to
RaceLab, so there is never a conflict over who owns the track.

## 4. Add-on's own page and API (http://127.0.0.1:8140)

- `GET /`: the settings and live page, opened from the connector card in RaceLab (System, advanced
  mode). It shows each node: link, rate, losses and live gyro, and each car: s, v, lane, off and the
  innovation of the last fixes.
- `GET /api/status`: JSON of the above.
- `GET /api/params`, `POST /api/params`: every tunable (node id -> slot, axis signs, filter noises,
  off-track thresholds, publish rate), saved to `~/.racelab/addons/imu_fusion.json`.
- `POST /camera`: camera positions (see §3).

RaceLab's MCP reaches this API through the connector card's `ui_url`.
