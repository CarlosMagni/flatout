# Calibration: what a car is, measured once

A slot car has facts that do not change while it drives: how its sensor chip is glued, what its motor gives at each
throttle, how hard it brakes. Until 2026-12-22 RaceLab learnt them again while driving, in five places. One bad moment
(a car braking, a hole in the samples, a car in somebody's hand) spoilt them, and nobody could see it: a chip tilted 10
degrees was believed at 29, the car was told at 4.6 m/s while it stood, and its bot drove off the track.

The rule since then:

| | Changes while driving? | Where it lives | Who writes it |
|---|---|---|---|
| Sensor: node, axis signs, vertical, z offset, radius offset | no | the car's **sheet** | the calibration tool only |
| Motor: speed and pull per throttle, braking, lowest throttle, latency | no (a changed CU speed or brake level is a new sheet) | the car's **sheet** | the calibration tool only |
| Corners: speeds the car's drivers held, on one track | no | the car's **sheet** | worked out once, from recorded sessions |
| Gyro bias | yes (temperature) | memory, learnt at rest | the IMU add-on |
| Corner limits, switches it stalls on | yes | `bots/learned/<layout>__<car>.json` | the bot |
| Measured physics (grip, offs) | yes, slowly | garage section `physics` | the IMU add-on |

While driving, the sheet is **checked, never changed**. When the car no longer matches it, RaceLab says so.

## The sheet

Garage section `calibration` of a car (`garage.section`), owned by the add-on `imu`. Read and validated in one place,
`racelab/src/racelab/calibration.py`. Every part is optional: a car may have its sensor measured and not its motor.

```json
{"schema": 1,
 "sensor": {"node": 4, "signs": [1, 1, 1, 1, 1, 1], "up": [-0.18, -0.02, 0.98], "z_offset": 0.0, "radius_offset": 0.0,
            "stands": 112, "spread_deg": 1.1, "date": "2026-12-22"},
 "motor": {"k": 0.2, "c": 0.8, "tau_acc": 0.45, "tau_coast": 1.5, "b0": 2.5, "b1": 1.3, "drag": 0.35,
           "min_move": 3, "breakaway": 8, "latency_s": 0.1,
           "samples": 1900, "error_ms": 0.2, "date": "2026-12-22"},
 "corners": {"length_m": 19.466, "date": "2026-12-24",
             "held": [{"lane": 0, "from_m": 1.88, "v": [2.69, 2.6, 2.5, 2.41, "..."], "n": 168}]}}
```

- `up`: gravity at rest on the track, unit vector, chip axes after `signs`. `z_offset` (m/s²) is taken off the z reading
  first. `radius_offset` (m): the sensor is not on the guide, a curve's radius reads this much larger.
- `k u + c` is the speed (m/s) a throttle `u` goes to on a straight, reached in `tau_acc` (s) when that is faster,
  `tau_coast` when slower. Under `min_move` the car brakes: `b0 + b1 v` (m/s²). A curve slows it by `drag` x curvature x v.
  `breakaway`: the throttle a standing car needs. `latency_s`: from the order to the acceleration.
- `push_max` (m/s², optional; without it: 4.0): the most the car gains, whatever `k`, `c` and `tau_acc` say: past that the wheels
  slip. At throttle 12 to 15 and 2 m/s those give 6 to 8, the four cars did 4.0 (3.8 to 4.1, 140 pushes, 2026-12-22 evening and 23).
  `motor_fit.py` does not measure it: a new motor part has to be given it again.
- `held`: per corner and lane, every 5 cm from `from_m` (m after the finish line), the fastest a bot may go there (`as_held` of the
  "table" pilot, 1 unless it is set lower): the highest speed that ten clean passes of people reached at that very place, and at which the car was lost one
  time in twenty at most, out of 20 clean passes in two sessions at least. A corner that is missing is driven as before. Another
  track (`length_m`) is another sheet: ignored.
- `error_ms`: the root mean square error (m/s) of the speed predicted 0.5 s ahead on recordings it was not fitted on.

## No sheet

A car without a sheet still drives: the add-on learns its vertical the first time it stands (and does not trust the
speed before), the bot uses the cautious default motor and refines it as before. The Garage says "to calibrate".

## Measuring it

From recorded sessions (RaceLab keeps them all), one command per part. Each prints what it found, refuses with too little
data, and with `--write` (RaceLab closed) stores its part in the Garage without touching the other one.

- the sensor, from any session: `python -m imu_fusion.calibrate --car Audi --node 4 SESSION...`
- the motor, from sessions a bot drove: `python addons/imu_fusion/tools/motor_fit.py --car Audi --track TRACK.json SESSION...`
