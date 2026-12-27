# Contributing

Thanks for helping! A few rules keep the project safe and publishable.

## Firmware

Everything is in [`firmware/`](firmware/README.md). No firmware image is committed:
`python3 firmware/build.py` builds the stock image from the C reconstruction and the bot
image on top of it, in the pinned toolchain (Docker), and checks both against
`firmware/manifest.json`; CI runs `build.py --check`. `python tools/check_public.py` (also in
CI) refuses any `.hmf`/`.bin`/`.hex` file and disassembly listings.

## Development setup

```bash
python3 -m venv .venv
.venv/bin/pip install -e carreralib/ -e "racelab[dev,bt-serial]" -e "addons/bots[dev,mpc]" -e "trackloc[dev]"
cd racelab && ../.venv/bin/python -m pytest -q             # app
cd addons/bots && ../../.venv/bin/python -m pytest -q      # bots extension: race brain, pilots, learning
cd carreralib && ../.venv/bin/python -m pytest tests -q    # carreralib with our additions
cd trackloc && ../.venv/bin/python -m pytest -q           # camera localisation (imports racelab, never the reverse)
.venv/bin/racelab --sim                                    # try the UI on the virtual CU
```

Everything can be developed against the virtual CU (`--sim`, or
`--sim --stock-firmware` to test bots on a stock CU (`C` command) and firmware updates;
set `[sim] firmware = "337"` to see an older CU that cannot take bots).

## Code

- Python ≥ 3.11, standard library first; new dependencies need a good reason.
- The web UI is plain ES modules and CSS, no build step and no CDN (it must run
  offline next to the track).
- Module contracts are in [`docs/architecture.md`](docs/architecture.md); API
  changes go into [`docs/api.md`](docs/api.md) first.
- Anything that can move a car is safety-critical: add a test for the failure
  path (link loss, agent disconnect, emergency stop) with every change there.
- The UI is English with a French option: user-visible strings need both
  languages.
- Documentation is in English (`docs/`).

## UI style

A page should look made for this track, not generated. `racelab/tests/test_ui_style.py` checks what a
program can check; the rest is for the eye:

- Colour means something: a car, a lap time, a state. No gradient, glow, frosted glass or stripes as decoration.
- One box, never a box in a box: inside a panel, a thin line or some space separates things. No coloured edge on a
  card or a note.
- Labels and column heads in sentence case. A label never repeats the title next to it.
- Nothing to show: say so or leave it out, no empty counter.
- Short plain sentences that say what happens. No facts strung on middle dots, no dash inside a sentence, no emoji.
- What belongs to racing stays: the car strips of the classification, purple and green laps, kerbs, start lights, the
  capitals of the big screen and of STOP.

## Hardware reports

Bug reports from real tracks are gold. Please include the CU version (shown in
System → Connection), the transport (AppConnect Bluetooth or serial cable), the
log (System → Log) and what the cars did.
