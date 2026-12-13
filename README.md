# RaceLab

*(This repository is `flatout`; the app it contains is RaceLab.)*

Race management and software drivers ("bots") for **Carrera Digital 124/132** slot-car tracks, from a laptop.

## What is in here

- **RaceLab, the app.** Runs your races (start lights, live timing, practice, qualifying, race, endurance,
  fuel and pit stops, position tower, history, a big-screen view) and lets software drive any of the 6
  cars: a fader, autopilots, or your own agent through an API (WebSocket/REST, Python client,
  Gymnasium-style environment). A built-in virtual CU lets you try everything without a track.
- **Hardware 5 CU (AVR, stock V338/V339).** Bots need **no firmware change**: the stock `C` command lets the
  host hold a car's throttle ([`docs/bot-protocol.md`](docs/bot-protocol.md)). For going further, the V339
  firmware is rebuilt **from C, byte-identical to the original**, and a bot module patches it
  ([`firmware/`](firmware/README.md)). No binary is stored: everything is rebuilt and checked by SHA-256.
- **Hardware 8 CU (STM32G031).** The stock 8339 firmware has no bot command, so there are two ways:
  - a **controller interface** on a controller socket that plays the controllers (reference: a Raspberry Pi
    Pico, [`controller_interfaces/pico/`](controller_interfaces/pico/README.md)), stock CU untouched;
  - **our own firmware** for the CU, a port of V339 to the STM32, **running on a real CU**
    ([`firmware/hw8/`](firmware/hw8/README.md)): bots through the `C` table, its own bootloader with
    updates over the air (Carrera Bluetooth module included), same rails as the 8339. Flashing it erases
    the stock firmware for good.
- **Add-ons.** [`addons/bots`](addons/bots) (race brain and its pilots), [`addons/imu_fusion`](addons/imu_fusion)
  (car positions from IMUs in the cars, ESP32 + MPU-6050, fused with the CU's crossings),
  [`trackloc`](trackloc/README.md) (camera tracking).

### The Carrera Bluetooth module is a filter

The AppConnect module (item 30369) is not a transparent cable: it only lets through what the Carrera app
uses. Measured on a hardware 8 CU (2026-12-14):

- **Letters**: it relays only `0 ? : = G J T E`. Every other command, including the bot commands `C` and
  `B`, is silently dropped. Each frame is re-packed with the module's own parameter count and checksum.
- **One command at a time**, ~127 ms per exchange; whatever arrives meanwhile is dropped.
- **Its update channel** (`F` blocks then `E`) is the only way to carry arbitrary bytes: the blocks are
  accepted only after a bare `G` (an `F` before it hangs the module until a power cycle), and the CU
  receives them as one `E` frame. The module sends a frame's parameters only once the CU has echoed its
  letter.

So over this module our hw8 firmware takes the bot table as `E` + "A" + the table (~470 ms from command to
car, against 64 ms through the Pico interface). Details: [`docs/protocol.md`](docs/protocol.md) section 7,
[`firmware/hw8/README.md`](firmware/hw8/README.md).

Next: one ESP-NOW network for the CU and the cars instead of this module
([design draft](docs/superpowers/specs/2026-12-14-cu-espnow-design.md)).

## Install

| System | How |
|---|---|
| macOS | double-click `Install RaceLab.command`, then open `RaceLab.app` |
| Windows | double-click `Install RaceLab.bat`, then the **RaceLab** shortcut |
| Linux | `python3 install.py`, then **RaceLab** in your applications menu |

Python 3.11+, Internet, no admin rights. On first launch pick your CU, or **Virtual CU** to try without
hardware. Guide: [`docs/getting-started.md`](docs/getting-started.md) ([français](docs/fr/getting-started.md)).
Updates: **System → Updates**.

From a terminal:

```bash
python3 -m venv .venv
.venv/bin/pip install -e carreralib/ -e "racelab[bt-serial]" -e "addons/bots[mpc]"
.venv/bin/racelab --sim        # virtual CU, opens http://localhost:8130
```

## Safety

Slot cars leave the track at speed: keep a hand near the power supply during first tests, and try bots
and any firmware with the car lifted first ([bench test](docs/user-guide.md#before-the-first-real-test-the-bench)).
If RaceLab goes silent, the CU gives every car back to its controller after about 750 ms.

## Documentation

| File | Content |
|---|---|
| [`docs/getting-started.md`](docs/getting-started.md) | getting started |
| [`docs/user-guide.md`](docs/user-guide.md) | the app in detail, firmware updates |
| [`docs/api.md`](docs/api.md) | API and track connectors |
| [`docs/protocol.md`](docs/protocol.md) / [`docs/bot-protocol.md`](docs/bot-protocol.md) | CU protocol, bot commands |
| [`docs/architecture.md`](docs/architecture.md) | modules and their contracts |

Index: [`docs/README.md`](docs/README.md).

## Layout

```
racelab/               the app: CU link, simulator, race engine, bots, API, web UI
addons/                bots (race brain), imu_fusion (IMU positions)
controller_interfaces/ the Pico controller interface (hardware 8, stock firmware)
firmware/              V339 in C + bot module (hardware 5); hw8/: our STM32 firmware
carreralib/            carreralib (MIT, Thomas Kemmer) with our additions
trackloc/, strategist/ camera tracking; RL strategist (optional)
docs/, tools/, install.py
```

## Contributing, license

See [`CONTRIBUTING.md`](CONTRIBUTING.md). MIT ([`LICENSE`](LICENSE)). `carreralib/` is a modified copy of
[carreralib](https://github.com/tkem/carreralib) by Thomas Kemmer (MIT). Protocol knowledge builds on
carreralib and slotbaer.de.

RaceLab is not affiliated with or endorsed by Carrera or Stadlbauer Marketing + Vertrieb GmbH. "Carrera" and
"Carrera Digital" are trademarks of their owners, used here only to say what the software is compatible with.
