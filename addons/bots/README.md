# RaceLab bots extension

The race brain and its pilots, as an extension of RaceLab kept in this repository:

- `brain.py`: the race brain (profile kind `brain`): a pilot, a lane planner, a pit planner and a small
  arbiter ([api.md](../../docs/api.md#race-brain-profile-brain));
- `corners.py`: corner speed from the positions and the track shape (kind `corners`, the default pilot),
  with what each bot learns per corner (limits, confidences, crash speeds, fair learning);
- `table.py`: the MPC pilot with the throttle read in a table (beta): for every place, speed and lane, the one that
  gets the car round soonest, its risk of an off priced in seconds. Worked out in about 2 s from the car's motor sheet, the track map and
  the chance of leaving a corner measured on 7900 real ones; made again when a corner proves to hold less. `risk` sets how much an off
  costs (12 s careful, 4 s bold) and how unsure of its place and speed the car takes itself to be. Left on auto it is `bold` (0.5, 0 to 1)
  that says so, for the table alone: `risk` is the MPC pilot's too, on the laps it drives. `care_at` (`{"5.53": 3}`: m after the line
  where a corner begins, how many times) names the corners it must not be bold in, those that a car leaves more often than that chance
  says or would come into at speeds it was lost at: over `bold` 0.5 an off there costs up to so many times more. No motor sheet: the MPC
  pilot drives.
  `as_held` (0, the default, to 1; live with `bot.params`) brings its corners from what they were to what the car's drivers held there,
  by its sheet ([calibration.md](../../docs/calibration.md)), never faster. Real passes whose place and lane were sure, each session
  judged with a sheet made without it: 34 cars lost in 7237 under that bound, 273 in 4415 over it. The bound is there as soon as the
  setting leaves 0, the entries come with it: half way, the car may be slower than at 0, whose exits go over it;
- `net.py`: the MPC pilot with a small neural network on the throttle of a free road (beta). Trained by `tools/train_net.py` for one
  track and cars with a motor sheet; anywhere else it is the MPC pilot. In `closed_loop.py` with the errors of a real place replayed
  (3 cars, 42 starts), against the MPC on the same ones: offs 34 -> 18 in 100 laps, 1.4 s a lap less when an off costs 8 s, 0.9 s when
  it costs 5. Not judged on the track yet: that is what its `trial` is for, one lap in two drawn by lot for the MPC pilot, and
  `tools/trial.py`, which counts the laps and the offs of both from the recorded sessions;
- `mpc.py`: the predictive pilot (needs numpy: `pip install -e "addons/bots[mpc]"`);
- `copy_pilot.py`: follows a reference lap recorded from a person;
- `train.py`: headless races as fast as the CPU goes, learning kept like the app does:
  `python -m racelab_bots.train --data-dir DIR --layout "Maison (brouillon)" --preset maison --races 4 --laps 60`.

RaceLab's core keeps what a bot needs to be safe and to run: the bot manager (gate, dead man, E-STOP, the link
to the CU), the profile interface and the simple profiles (constant throttle, target pace, rival, throttle
map), the learned store and the reference laps. It finds this package through the `racelab.bots` entry point
(`racelab.bots.profiles.load_extensions`); importing it registers its kinds. It is a plugin
(`plugin.json`): RaceLab downloads it the first time a car is given to the computer (or its switch, **Driving by
RaceLab**, is turned on in Settings › Extensions), then restarts. `racelab_bots.register(api)` adds the bots-only ops (`bot.profile`, `bot.brain`,
`bot.params`, `ai.references`, `ai.reference.delete`, `ai.record`), `meta.pilots` and the rival and training
session types, present only while the plugin is on ([api.md](../../docs/api.md#writing-a-plugin)); `web/`
holds its screens (`plugin.js` entry: the profile drawer, the words about what the computer does, their texts). Who drives
each car, the driving ops, E-STOP, the mode and the STOP button are the core's.
By hand, for development:

```bash
.venv/bin/pip install -e "addons/bots[mpc,dev]"
cd addons/bots && ../../.venv/bin/python -m pytest
```

## What a real track taught (and the pilots now assume)

- **A throttle under about 5 does not drive a car.** 1-4 brake it and keep the motor humming; a car already
  rolling crawls on at 0.5 m/s. Every profile sends 0 or at least `min_move` (5; 0 = no threshold, the simulator);
  the MPC's motor model and plans know it.
- **A lane button must be down while the car is over the changer.** The brain's request is held until its switch
  point is passed (`lane_held`, `BotModel.hold_lane`), not pressed for 0.12 s two metres before. And 0.6 m further
  (`lane.past_m`): the place told runs up to 0.5 m ahead of the car. Of 300 requests of 2026-12-22, 151 in 170 changed
  lane when the button was let go once the car had really passed the changer's mark, 18 in 130 before it.
- **No place at all: slowly, to the line at most.** A car with a sensor (its calibration sheet) has no place until it
  has driven a few metres; the line places it 0.2 s after it at the latest (39 times in 39). Until then it only rolls;
  over the line and still no place, or a place lost for a second, its tracking is off or mute: it stops and says so
  (`blind_stop`, 0 = the lap pace, blind).
- **Switch pieces have a dead spot.** The MPC carries at least `switch_speed` (1 m/s) over lane changers,
  narrowings and pit entries: a lower bound in its plan next to the corners' upper ones. A car that goes silent at
  a crawl on one stalled there: `brain.pilot_why` = `pilot.why.stalled_switch` (push it), no crash is learnt.
  And the last order before the dead spot counts: under 1.8 m/s, a bot whose order 0.10 to 0.15 s before it was 0 stayed on it 18 times
  in 201, with some throttle 6 in 1319 (bots, 2026-12-21 to 23). So the MPC and the table never send a slow car a 0 that reaches it
  between a changer and 0.8 m after it (`cut_care`, 0 = as before), unless another car is within 1.8 m ahead or its own place is lost.
- **A narrowing is not a corner.** Its slots move sideways on a straight road; a real car feels half of that bend
  (`SHIFT_SHARE`, an armed changer too). Taken for corners, the three bends of a narrowing in the longest straight held
  the bots at throttle 8 and 2.5 m/s. Real cars were off 3 times in 94 passes at over 3 m/s, 12 times in 727 slower ones.
- **The shorter lane is the inside of the corners, not the faster lane.** A lane is worth a change when its path is
  7 % shorter (`SHORTER_PCT`), until the clock has timed the stretch on both.
- **An "off" is often a power cut, not a crash.** A corner's limit never goes under the speed the car's other
  drivers hold there (`held_at` in the learned file, from `racelab.bots.cardata` live and
  `addons/imu_fusion/tools/fit_car_data.py` offline; per bot option `car_data`), and an off slower than that
  teaches nothing.
- **A car's measured grip seeds its pilot** (`corners.grip_seed`): on a real track the manager hands the pilot what
  the garage holds of the slot's car; from the IMU add-on's `physics` section the grip prior is 0.85 x the p95 of
  the grip held in its curve passes by hand (the bots' only without 50 of those: `grip_by_hand`), the ceiling of the learning
  1.15 x the grip it leaves the track at (never under that p95). Known to 15 %, a measurement only lowers `a_lat` and
  `a_lat` x `f_max`² (the saved settings stay as they are); none when the car's accelerometer reads far from g at rest. Learnt factors are saved with the prior
  they are of (`a_lat` in the learned file) and keep their speeds under another one; the ceiling cuts neither a
  corner the bot proved (confidence 0.8+, never crashed at) nor the humans' floor; the per-setting motor and
  `held_at` are untouched. `tools/closed_loop.py --physics FILE` drives a model car with it.
- **Behind a car, the same hand.** A pilot with a table (or a network) keeps the throttle behind a car and by a wreck: what is ahead only
  says how fast it may go, the speed from which 85 % of its sheet's brake stops it in the room there is and in what that car needs to
  stop. So it lifts when it must and not from 4 m, follows 1.2 m behind (centres) at 1.5 m/s and 1.7 m at 3, and stops only behind a car
  that crawls (under about 0.6 m/s). The MPC used to take over there, 42 to 54 % of the time on the table's own laps of 2026-12-26
  (`far_off` 0: it does again, and for a car off anywhere on the track).
- **A wreck lies where it was last heard.** A car that crashed has no power: it is told driving on for 1.1 s, then off, over 0.5 m from
  where it lies half of the time, and less and less surely. So the bots are told the place it had when last heard, until it is heard
  again, crosses the line, or the session changes, 12 s at most (`[safety] wreck_s`; 0: as it is told), and 1.5 s more for the hand that
  puts it back. In its lane they let go of the throttle a metre before it and stand 0.7 m from it (centres, median); in the other they
  pass at the lowest throttle, from 1 m before it to 0.3 m after. Taken away for good, it is waited for all the same: about 10 s, where it was
  6 (simulated). A cut of the rails is no crash, and a car told off that moves, no reason given, drives with a silent sensor.
- **Not sure: the lowest throttle, neither a stop nor a race.** A car told standing with a confidence under 0.2, believed less than 15 s
  before, stands near 91 times in 100 but within 1 m of there only 47 (2026-12-26). In its lane, or in a single-file zone, the bots go by
  that place at the lowest throttle, from 1 m before to 1 m after; the same for a wreck whose place was told at 0.2 to 0.5, or 12 to 27 s
  after its crash. A car that was never believed is nobody.
- **What was behind is not ahead.** A car that came up behind a standing bot and touches it is told up to 0.3 m ahead of it: each waited for
  the other, 12 s (2026-12-26). Told over 0.6 m behind while the bot stands, a car is ahead of it only once told over 0.6 m ahead.
- **Stuck, it lets go and says so.** 70 real starts in 71 rolled within 0.65 s, whatever the first throttle; twice on 2026-12-26 a bot
  stood at throttle 10 for 5 and 6 s until a hand came. Told under 0.25 m/s for 2 s with its throttle on (`[safety] stuck_s`; 0: it
  pushes on), a bot lets go for 2 s, starts again from its breakaway throttle, and says it is stuck until it rolls. Not under the
  lights, nor in the pits.
- **The split:** the brain decides strategy (lane wanted, pit or not, which changer); speed and throttle are the
  pilot's. The default of a bot slot is the brain with the MPC (`profiles.DEFAULT_PROFILE`).
- `brain.confidence` = `{corner, position, risk}` (0..1, live): where the pilot is not sure.
- **A hand on a trigger, not a relay** (MPC, alone on its road): each throttle of a plan is held 0.15 s, the
  candidates always include what a driver does ("hold", "hold then lift", "on it, a short hard brake, then the
  throttle that carries the car through", "lift then go"), the plan in hand is kept unless another one is better
  by `KEEP_M`, and the throttle is squeezed on (`RATE_STEP` notches a step) and let go at once. Behind a car the
  planner reacts as before.
- **A real car's motor is not the virtual CU's** (`mpc.REAL_CAR`, measured on bot laps: sent throttle against the
  accelerometer and the speed in the curves): a lift shorts the motor and brakes at b0 + b1 v down to a stop, the
  speed goes to k u + c, an eased throttle only coasts, curves drag, a standing car needs its breakaway throttle.
  With the first-order motor in its head the pilot lifted and stood, crawled into corners and never used the
  straights. The manager tells a pilot its car is real (any layout but "sim:..."); the model is kept per CU
  setting of the car (`cars` in the learned file, key "speed/brake", "?" = not known): a new brake level takes
  the model learnt at it, or the one in hand scaled; the gain and the lift braking are re-estimated while driving
  (never from a standing car).
- **Unsure of its place** (a long straight: `conf` falls) a plan is scored from both ends of the position's spread
  (`POS_AHEAD` sigmas, `profiles.pos_sigma`: conf = 1 - sigma / 1.5 m) and counts for its worse: it keeps going on
  the straight, brakes where the corner may begin, goes back on the throttle where it may well be over.
- **Crashes are learnt at the speed the car had when it went** (an off is told a second late; until then its
  position coasts), with a real margin under it (`CRASH_CAP`); what other drivers held is a floor for the wide
  lane, scaled for the tight one, and gives way after two offs there. An off far under what a corner holds
  teaches and frightens nothing; a crash of its own cuts the boldness by 0.15 for 8 s.
  Learned files from before (`v` < 2) keep only the held speeds and the motor.
- `tools/closed_loop.py`: the pilot on that car model, on a real layout, with the fusion's drifting position, node
  dropouts, a brake level changed mid-session; lap times, offs, stops, throttle moves, and how alike the braking
  points and corner speeds are from lap to lap. `tests/test_closed_loop.py` keeps it honest.
