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
