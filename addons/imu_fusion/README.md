# imu-fusion: car positions for RaceLab from crossings, a speed model and (optionally) IMUs

An outside add-on, like `trackloc`: it connects to RaceLab's WebSocket and publishes `track.positions`
(20 Hz) plus a connector card ("IMU", status line, link to its own page). RaceLab does not change.
The wire contract with the car nodes / receiver is [SPEC.md](SPEC.md). It never sends `track.set`: the
map is RaceLab's assembled layout (`meta.track`).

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

* `GET /` page: per car s, v, lane + confidence, off, the active inputs (fix, motor/profile, IMU, camera) and the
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


## Utilisation (français)

```bash
python -m imu_fusion                                   # sans IMU : passages CU + modèle de vitesse
python -m imu_fusion --serial /dev/cu.usbmodem1101     # avec le récepteur USB (--record fichier pour enregistrer)
python -m imu_fusion --replay fichier.txt              # rejouer un enregistrement
```

Ouvrir la page depuis la carte « IMU » de RaceLab (Système, mode avancé) ou sur `http://127.0.0.1:8140/` :
elle montre, par voiture, la position, la vitesse, la voie (avec sa confiance), les entrées actives (passage,
moteur/profil, IMU, caméra) et, par nœud, le débit, les pertes et le gyro. Tous les réglages y sont modifiables
et enregistrés dans `~/.racelab/addons/imu_fusion.json`.

## Camera (trackloc) as one more input

Run trackloc with `--fusion-url http://127.0.0.1:8140/camera`. Its positions then reach this
add-on as camera fixes, weighed against the crossings, the IMU and the speed model, instead of
going to RaceLab directly. RaceLab gets one fused position per car and keeps the assembled map.
