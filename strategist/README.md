# strategist — the RL strategist (Strategy v2)

The pilot keeps the throttle (Tier 1); the strategist learns to race (Tier 2). A few times
per lap it picks among the race brain's legal moves — a lane change at the next changer, a
pit stop at the next entry, the MPC pilot's `risk` — and it learns from race results. It is
an **add-on**: it imports `racelab`, and RaceLab never imports or names it. The design is
below ("Design"); this package implements the headless training environment and the first PPO strategist.

## Layout

| file | what |
|---|---|
| `src/strategist/observation.py` | the 78-float observation, computed from the RaceLab snapshot only — the same code in training and live |
| `src/strategist/env.py` | the headless environment: RaceLab's virtual CU and physics, the real race brain on slot 0, simulated humans on the others |
| `src/strategist/policy.py` | the policy (2×64 MLP): numpy inference + checkpoints (`.npz`) — runs without torch |
| `src/strategist/train.py` | PPO (torch in the main process, rollouts in worker processes with the numpy policy) |
| `src/strategist/evaluate.py` | fixed-seed comparisons and ablations: strategist vs rule brain vs random |
| `src/strategist/live.py` | a RaceLab client that runs a checkpoint on the real track |

## Decisions, observations, reward

- **Action** (12 discrete): lane (stay / change at the next changer) × pit (no / yes at the
  next entry) × risk (0 / 0.5 / 1, applied in place through `bot.params` — the learned grip
  and the estimators are kept). Decided at the grid and after each completed lap; the brain
  still times the requests and its safety gates come first.
- **Per-changer decisions** (`--per-changer`, `RaceEnv(per_changer=True)`, saved in the checkpoint as
  `meta_per_changer`): besides the decision at the line, one on the approach of each lane changer
  (0.6 s of driving + 0.5 m before it), so a plan can span several changers ("blocked ahead: take
  this one, then that one"). The lane action counts at a changer only; at the line only pit and risk
  do. A "stay" cancels a change still waiting. The observation carries the distance to the next
  changer and how many are left before the line.
- **Fuel switchable**: with the CU's fuel mode off the fuel features read "none" and the pit flag 0, and
  the pit action does nothing (env) / is never sent (live; `--no-fuel` forces it). Training can mix
  fuel-off races (`--fuel-off-prob`).
- **Observation** (78 floats, snapshot-computable; 0-19 as in the first version, but gaps are now in
  metres — they used the lap fraction before): laps done/left, remaining time, fuel and
  fuel per lap, laps of fuel left, lane, last clean lap per lane, gaps and speeds ahead (same
  and other lane) and behind, whether the other lane is free at the next changer, stops, in
  pit, race position, whether a pit stop is allowed (`pit.min_laps` spacing). Added: our CU speed
  setting and relative to the others (`cars[].settings.speed`, a bridled car is known), the two
  nearest cars ahead (gap, speed, lane), two track facts (pit stop time lost, lap length) and the
  **chain of nodes ahead** (`nodes.py`): the next 4 of changer / single-file start / single-file end /
  pit entry / pit exit / sensor / tight corner, each with its distance and the stretch up to it (length,
  which lane is shorter, tight corners, side by side possible). Nodes come from any geometry
  (assembled layouts, generated tracks — which now get 0-2 single-file zones), so the policy
  generalises across layouts.
  An older checkpoint (20 inputs) loads, the new inputs padded with zero weights.
- **Reward**, summed per lap: a pace shaping on each clean lap plus the *current* position
  and progress (dense: the learner reacts every lap); penalties: running dry — the tank
  emptied without a stop — −2.0, off-tracks −0.15 each (capped). The rule brain is the
  baseline to beat; the environment is deterministic per seed.

## Contacts

The `maison` preset turns the simulator's car-to-car contacts on (`contacts`, `car_length_m`,
`contact_speed`): a gentle touch equalises the speeds, a hard one deslots the hit car (and the hitter
half of the time). The reward costs −0.3 per contact we cause and −0.05 per contact we suffer (capped,
5 each); `info()` and the evaluation table carry them (`hits` = contacts caused). The MPC pilot follows
a slower car in its lane (predicting the leader's braking over the whole horizon) and its auto risk
only rises when an overtake is possible.

## Racing on your own track

```bash
# the saved layout "Maison (brouillon)", the calibrated simulator (racelab.config.SIM_PRESETS["maison"]:
# grip 6, top speed 5.2, drift loss 6, slip limit 0.2, skilled humans, a 1 m lane-change S), physics
# and CU settings randomised per episode, pilot calibrated to the sim's grip (a_lat 6, not 19.5):
python -m strategist.train --layout Maison --preset maison --randomize --per-changer \
    --pilot-params '{"a_lat": 6.0}' --laps 26 --opponents 3 --ref-lap-ms 9500 --out out/maison
python -m strategist.evaluate --policy out/maison/policy.npz --baseline rule --layout Maison \
    --preset maison --randomize --pilot-params '{"a_lat": 6.0}' --races 24 --laps 26 --opponents 3
```

`--layout` is a saved layout's name (prefix ok) or a JSON file (a layout or its geometry). The virtual
CU of the app uses the same preset through `settings.json` (`{"sim": {"preset": "maison"}}`).

## Running it

The environment needs the repo's virtualenv with `racelab`'s dependencies (numpy, pytest,
torch — see the root README). From this directory:

```bash
pip install -e .[train,dev]        # or: use the repo venv and the PYTHONPATH below
PYTHONPATH=src:../racelab/src:../carreralib/src ../.venv/bin/python -m strategist.train --quick
PYTHONPATH=src:../racelab/src:../carreralib/src ../.venv/bin/python -m strategist.train \
    --updates 60 --workers 8 --episodes-per-worker 4 --laps 8 --opponents 2 --pilot mpc --out out/run1
PYTHONPATH=src:../racelab/src:../carreralib/src ../.venv/bin/python -m strategist.evaluate \
    --policy out/run1/policy.npz --baseline both --races 12
PYTHONPATH=src:../racelab/src:../carreralib/src ../.venv/bin/python -m strategist.evaluate \
    --policy out/run1/policy.npz --ablate lane        # pit / risk: same idea
# live (car configured as Auto / Race brain in the UI):
PYTHONPATH=src:../racelab/src:../carreralib/src ../.venv/bin/python -m strategist.live \
    --policy out/run1/policy.npz --slot 0 --dry-run
```

Tests: `cd strategist && ../.venv/bin/python -m pytest -q` (the pyproject sets the paths).

## Status, limits

- **Results**: the run5 strategist beat the rule brain on the default track (1.58 vs 2.92,
  58 % wins); run7c adds multi-track training — it matches the engineered rules on unseen
  generated tracks (1.83 vs 1.83, 67 % wins, 2.3 s a race faster, the pit decisions essential,
  random far behind) — see [RESULTS.md](RESULTS.md).
- Nothing here has run on real hardware yet (like everything else on this branch).
- Every episode can drive **its own generated track** (`track_per_seed`, the default in
  train/evaluate; `--single-track` keeps the old behaviour): `racelab.sim` builds one
  layout per seed, changers on the straightest stretches. Opponents are the sim's
  simulated humans (skill, mistakes, pit under `PIT_FUEL`, lane changes under
  `LANE_CHANGE_PROB`); **human replay ghosts** from field recordings are a natural next
  opponent.
- Decisions: per lap, or per lap + per changer (`--per-changer`).
- `live.py` is a skeleton: it assumes the car is already configured as the race brain and
  sends `bot.brain` / `bot.params`; it cannot cancel a lane request already sent (the env does). The operator's manual requests stay above it (the app).

## Design (Strategy v2 spec)

The pilot keeps the throttle. The strategist only picks among the brain's legal moves, a few times
per lap; the manager's safety gates (STOP, dead-man, link, lights) stay in front of everything it says.

- **Package**: a new add-on next to `trackloc/` (say `strategist/`) that imports `racelab`. RaceLab
  never imports or names it; when RaceLab lacks a hook, add a generic one to RaceLab.
- **Decisions**, at the finish line and before each changer / pit entry:
  - lane: stay, or change at the next changer (`BrainProfile.request("lane")`, op `bot.brain`);
  - pit: at the next pit entry or not (`request("pit")`, with `pit.policy` `off` so the rules do not
    pit on their own);
  - optional, pace: the mpc's `risk` from 3 levels. Gap: `bot.profile` builds a new profile, which
    drops the learned grip and the estimators; a live change needs a generic RaceLab op that updates
    parameters in place.
- **Observation**: laps done and left (or time left), fuel (0-15) and fuel per lap, lane, recent
  clean lap time per lane, gap and speed to the cars ahead and behind, whether the other lane is free
  at the next changer, stops made. Compute it from the snapshot only (`cars[]` fuel and laps,
  positions, `brain.fuel_per_lap`), the same code in the training environment and live: a `/ws`
  client cannot read the brain's internals.
- **Environment**: headless and faster than real time on `racelab.sim` (virtual CU and physics: fuel
  with `EMPTY_SCALE`, pit lane `PIT_SPEED` / `PIT_STOP_S`, lane changers, simulated humans that pit
  under `PIT_FUEL` and change lane with `LANE_CHANGE_PROB`), driving the real `BrainProfile`. The tick
  loop of `drive()` in `racelab/tests/test_corners.py` is the starting point. Randomise the track, the
  opponents' number and pace, the fuel use and the race length.
- **Reward**: the race result (finishing position, laps), minus running dry and deslots; per-lap
  shaping is fine.
- **Algorithm**: PPO with a small MLP (torch or numpy, a dependency of the add-on only); the lab's
  `rl.py` has a vectorised PPO loop to reuse. About one decision per lap keeps episodes short.
- **Baseline to beat**: the rule brain (`lane` `fastest` or `overtake`, `pit` `auto`) on the same seeds;
  report finishing position and race time over N races.
- **Runtime**: the add-on is a client of RaceLab's WebSocket API (`/ws`, see [api.md](api.md)): it
  reads the snapshot and sends `bot.brain`.
- **Tests** (it decides for a moving car): never two pit requests within `pit.min_laps`, nothing sent
  for a stopped or gated slot, the environment deterministic for a seed.
