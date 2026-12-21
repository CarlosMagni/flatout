# RaceLab bots extension

The race brain and its pilots, as an extension of RaceLab kept in this repository:

- `brain.py`: the race brain (profile kind `brain`): a pilot, a lane planner, a pit planner and a small
  arbiter ([api.md](../../docs/api.md#race-brain-profile-brain));
- `corners.py`: corner speed from the positions and the track shape (kind `corners`, the default pilot),
  with what each bot learns per corner (limits, confidences, crash speeds, fair learning);
- `mpc.py`: the predictive pilot (needs numpy: `pip install -e "addons/bots[mpc]"`);
- `copy_pilot.py`: follows a reference lap recorded from a person;
- `train.py`: headless races as fast as the CPU goes, learning kept like the app does:
  `python -m racelab_bots.train --data-dir DIR --layout "Maison (brouillon)" --preset maison --races 4 --laps 60`.

RaceLab's core keeps what a bot needs to be safe and to run: the bot manager (gate, dead man, E-STOP, the link
to the CU), the profile interface and the simple profiles (constant throttle, target pace, rival, throttle
map), the learned store and the reference laps. It finds this package through the `racelab.bots` entry point
(`racelab.bots.profiles.load_extensions`); importing it registers its kinds. It is a plugin
(`plugin.json`): RaceLab downloads it the first time the Bots switch is turned on (Settings › Extensions),
then restarts. `racelab_bots.register(api)` adds the bots-only ops (`bot.profile`, `bot.brain`,
`bot.params`, `ai.references`, `ai.reference.delete`, `ai.record`), `meta.pilots` and the rival and training
session types, present only while the plugin is on ([api.md](../../docs/api.md#writing-a-plugin)); `web/`
holds its screens (`plugin.js` entry: the bots panel on Race, the profile drawer, the controllers under the
Bots switch in Settings, their texts). The driving ops, E-STOP, the mode and the STOP button stay in the core.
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
  point is passed (`lane_held`, `BotModel.hold_lane`), not pressed for 0.12 s two metres before.
- **Switch pieces have a dead spot.** The MPC carries at least `switch_speed` (1 m/s) over lane changers,
  narrowings and pit entries: a lower bound in its plan next to the corners' upper ones. A car that goes silent at
  a crawl on one stalled there: `brain.pilot_why` = `pilot.why.stalled_switch` (push it), no crash is learnt.
- **An "off" is often a power cut, not a crash.** A corner's limit never goes under the speed the car's other
  drivers hold there (`held_at` in the learned file, from `racelab.bots.cardata` live and
  `addons/imu_fusion/tools/fit_car_data.py` offline; per bot option `car_data`), and an off slower than that
  teaches nothing.
- **The split:** the brain decides strategy (lane wanted, pit or not, which changer); speed and throttle are the
  pilot's. The default of a bot slot is the brain with the MPC (`profiles.DEFAULT_PROFILE`).
- `brain.confidence` = `{corner, position, risk}` (0..1, live): where the pilot is not sure.
- **A hand on a trigger, not a relay** (MPC, alone on its road): each throttle of a plan is held 0.15 s, every move
  costs (`MOVE_COST`, `SMOOTH_BASE` on top of `smooth`), the candidates always include "hold", "hold then lift" and
  "lift then go"; the throttle is squeezed on (`RATE_STEP` notches a step) and let go at once, but a rolling car
  only drops under `min_move` once the plan has wanted it for `LIFT_S` (braking for a corner, a car or a wreck
  apart). Behind a car the planner reacts as before.
- **Crashes are learnt at the speed of the moment the car left** (an off is told a second late, at speed 0), an off
  under what a corner plausibly holds teaches and frightens nothing, a crash of its own cuts the boldness by 0.15
  for 8 s only, and braking points come earlier when the position is unsure (`POS_AHEAD_M` x (1 - conf)).
  Learned files from before this (`v` < 2) keep only the held speeds and the motor.
