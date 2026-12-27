# RaceLab

Run a Carrera Digital 124/132 slot-car track from a laptop, and let software drive the cars.

*(The repository is `flatout`; the app is RaceLab.)*

## What it can do

- Run races: start lights, live timing, qualifying, race, fuel and pit stops, position tower, big screen.
- Drive any car with a game pad (PlayStation, Xbox or another): press a button, choose a car, go.
- Give any car to the computer, or to your own AI agent through an API.
- Work on both Control Units Carrera makes: hardware 5 (AVR) and hardware 8 (STM32).
- Know where each car is on the track: lap sensors, an IMU in the car, or a camera.
- Try all of it without a track, on a simulated one.

## The app

RaceLab talks to the CU over Bluetooth or a serial cable and shows everything in a browser page. A tap on a
car says who drives it: its Carrera controller, a game pad or the keyboard, or the computer. Agents
connect over WebSocket/REST, with a Python client and a Gymnasium-style environment
([`docs/api.md`](docs/api.md)).

## Do I have to flash my CU?

To race, no. For bots, it depends on your CU and on the adapter: [`docs/flash-the-cu.md`](docs/flash-the-cu.md) starts
with the answer, then says how, and what cannot be undone.

## Hardware 5 CU (AVR)

Nothing to flash: on a cable ([not any cable](docs/flash-the-cu.md#do-you-need-this)), the stock firmware (V338/V339)
takes a command, `C`, that lets the computer hold a car's throttle ([`docs/bot-protocol.md`](docs/bot-protocol.md)).
For going further, the V339 firmware is rebuilt from C, byte for byte, with an optional bot module
([`firmware/`](firmware/README.md)).

## Hardware 8 CU (STM32)

Through the Carrera Bluetooth module, its stock firmware takes no bot command: the module drops `C` (see
below). On a cable in the PC UNIT socket ([not any cable](docs/flash-the-cu.md#do-you-need-this)), the stock 8339 most
likely takes `C` like the hardware 5 does: untested, our 8339 was erased before we found out it was the module. Two sure
ways meanwhile:

- **build your own controller**: anything plugged into a controller socket can play a hand controller, and
  the CU stays stock. Everything is described ([`docs/controller-interface.md`](docs/controller-interface.md)),
  with a Raspberry Pi Pico as the worked example ([`controller_interfaces/pico/`](controller_interfaces/pico/README.md));
- **our own firmware** for the CU, running on a real one: bots, over-the-air updates, same track signal as
  the original ([`firmware/hw8/`](firmware/hw8/README.md)). Installing it erases the stock firmware for good
  ([what you lose, and how](docs/flash-the-cu.md#hardware-8-the-first-time)).

## The Carrera Bluetooth module, on both CUs

It is the weak link: it only relays the commands the Carrera app uses, one at a time (~127 ms each). Measured
on a hardware 8 CU, bots reach the car in ~470 ms through it, against 64 ms with the Pico controller
([why](docs/protocol.md#7-firmware-update)). Next step: an ESP32 inside the CU on an ESP-NOW network
([design](docs/superpowers/specs/2026-12-14-cu-espnow-design.md)).

## Add-ons

- [`addons/bots`](addons/bots): the race brain and its pilots.
- [`addons/imu_fusion`](addons/imu_fusion): an ESP32 and an MPU-6050 in each car; their measurements are
  fused with the lap sensors into a position on the track.
- [`trackloc`](trackloc/README.md): car tracking with a phone or webcam above the track.

## Install

| System | How |
|---|---|
| macOS | double-click `Install RaceLab.command`, then open `RaceLab.app` |
| Windows | double-click `Install RaceLab.bat`, then the **RaceLab** shortcut |
| Linux | `python3 install.py`, then **RaceLab** in your applications menu |

Python 3.11+, no admin rights. Pick your CU at first launch, or **Virtual CU** to try without a track.
Guide: [`docs/getting-started.md`](docs/getting-started.md).

```bash
python3 -m venv .venv
.venv/bin/pip install -e carreralib/ -e "racelab[bt-serial]"   # the plugins (bots, camera…) download from Settings › Extensions
.venv/bin/racelab --sim        # simulated track, opens http://localhost:8130
```

Before a session, `python tools/ready.py` answers "ready to drive" or says what is missing, in under 90 s.
It changes nothing: it checks the checkout, the ports, settings, garage and car image, then simulates on a copy.
`python tools/rehearse.py` plays the radio packets of a recorded session into the real RaceLab, nothing plugged in: what the
virtual CU never runs (the IMU add-on's locators, the pilots that need a car's sheet) runs there. Do both before a session.
Before a commit, `python tools/check.py` runs the test suites at once (`--changed`: only what your changes touch).

## Safety

Slot cars leave the track at speed. Test bots and firmware with the car lifted first
([bench test](docs/user-guide.md#before-the-first-real-test-the-bench)). If RaceLab goes silent, the CU
gives every car back to its controller within a second.

## More

[User guide](docs/user-guide.md) · [Flash the CU](docs/flash-the-cu.md) · [CU protocol](docs/protocol.md) ·
[Architecture](docs/architecture.md) · [All docs](docs/README.md) · [Contributing](CONTRIBUTING.md)

MIT ([`LICENSE`](LICENSE)). `carreralib/` is a modified copy of [carreralib](https://github.com/tkem/carreralib)
by Thomas Kemmer (MIT). Not affiliated with or endorsed by Carrera or Stadlbauer Marketing + Vertrieb GmbH;
"Carrera" and "Carrera Digital" are trademarks of their owners.
