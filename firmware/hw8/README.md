# firmware/hw8 — custom firmware for the Control Unit hardware 8 (STM32G031)

A Control Unit firmware for the Carrera Digital 124/132 CU **hardware 8** board (STM32G031, LQFP48):
the behaviour of the stock hardware 5 firmware **V339**, ported from its byte-exact reconstruction
(`firmware/reconstruction/`, personal use), on a protected bootloader so later versions go in over the
serial port or the AppConnect Bluetooth dongle, exactly like the official updates.

> **Status: builds and passes its tests on a PC; never run on a board.** The pins of the hw8 board are
> not mapped yet (`include/board.h`, all `BOARD_TODO`), so the image does nothing useful on real
> hardware until they are. **Never flash it on a CU whose stock firmware has not been dumped and
> checked** (`~/Desktop/cu-hw8/read_cu.sh` reads it without writing anything).

## What it does

V339 as specified in [`docs/v339-logic.md`](docs/v339-logic.md) and
[`docs/v339-physical.md`](docs/v339-physical.md), both read from the reconstruction and checked
against the stock image running in the simavr emulator ([`tests/v339_diff/`](tests/v339_diff/)):

- rail words bit-exact: Manchester 101 µs bits, per-word gaps (7.51 ms words, 75.1 ms cycle), the
  10-word cycle PRG, PG, ACT, CAR0, CAR4, CAR1, CAR5, CAR2, ACT, CAR3, idle programming words;
- the 33-state machine: start lights 1.05 s apart, false start (phases 8/9), pace car, Code key
  (car address coding), Speed/Brake/Fuel key setting, power-up options, settings kept in flash;
- laps, best lap and sectors, ranking, position tower and lap counter words, the `?` event queue;
- fuel and pit lane through the accessory replies on the rails (pit lane adapter, Check Lanes);
- WIRELESS+ / IR receivers (38 kHz sync burst, word decoder) and wired controllers;
- overcurrent: rails cut, 7.5 s beeping lamp countdown, power back with cars held;
- idle power-off after 19.5 min;
- the serial protocol as V339 speaks it (echo, `$` after execution, 19-byte status, `I`, `C` table).

Deliberate differences from V339:

| Item | Here | Why |
|---|---|---|
| version answer | `8400` | hardware 8; RaceLab tells it from the stock 8339 by the number (400 and up), and apps that only compare the firmware number see it as up to date |
| status phase during an overcurrent | 10 (rails off), 11 (cars held) | what the stock hw8 firmware sends and RaceLab's short-circuit event expects (V339: 0) |
| event queue | 16, in order | V339's 8-record ring overwrites out of order |
| incoming checksums | not checked | as V339 |
| `G` other than `GB`, `E` stream | ignored | the rail update stream has no use here |
| rail edges | timer interrupt at priority 0 | the hw8 rail pin may not be a timer channel |
| overcurrent detection | shunt R49 current | V339 measures a voltage drop |
| rail clock stall | the app steps anyway after 20 ms; `0`, `?`, `GB` always answered | a pacing bug must never block a firmware update |

## Layout

| Path | What |
|---|---|
| `include/hal.h` | the only interface between the logic and the board |
| `include/board.h` | every pin and every value to measure (`BOARD_TODO` = not mapped yet) |
| `app/` | the CU (V339 port): `words.c` scheduler and rail words, `state.c` state machine, `laps.c` lap task and replies, `protocol.c` serial |
| `drivers/` | STM32G031 drivers: rails + back channel, controllers + receivers, sensors, track, panel, settings log, system |
| `boot/` | bootloader: update through `GB` / `E` / `F` (`.HMF` format), 1.2 s anti-brick window at every reset |
| `startup/`, `link/` | vector table; bootloader 0x08000000 (8 KB), application 0x08002000 (22 KB), settings in the last flash page |
| `tools/make_image.py` | application binary → `.HMF` for RaceLab's *Firmware* panel |
| `tests/` | the logic on a PC (`test_app.c`, RaceLab parser check), drivers with mocked registers, the V339 emulator recordings |
| `docs/` | the V339 specifications, the probable hw8 pin map and its continuity sheet |
| `third_party/` | ST and Arm CMSIS headers (Apache-2.0) |

No RTOS: 8 KB of RAM, and the hard real-time parts (rail edges, reply sampling, receiver decoding,
overcurrent cut) live in interrupts. The main loop is paced by the rail words, as V339's was.

## Build and test

```bash
brew install arm-none-eabi-gcc arm-none-eabi-binutils
make               # build/boot.bin, build/app.bin, build/app.HMF
make test          # CU logic on the PC + RaceLab parses the frames
make drivers-test  # drivers against mocked registers
make boot-test     # update path end to end, frames exactly as RaceLab sends them
```

`make BOARD_MAPPED=1` refuses to build while a pin is still `BOARD_TODO`. `make combined` gives
`build/full.bin` (bootloader + application) for the first SWD flash of a board.

## RaceLab

The firmware answers `08400`; the bootloader answers nothing to `0`, which RaceLab reads as "stuck in
update mode" and offers the recovery flash. RaceLab drives bots on it through the `C` table and only
offers it images built here (first record at 0x2000); a hardware 5 image is refused, and the
bootloader itself refuses any record outside the application area. If an application ever hangs,
start RaceLab's recovery flash and power-cycle the CU: the bootloader listens 1.2 s at every reset.

## Bring-up

1. **Dump the stock firmware first** (`~/Desktop/cu-hw8/`). If it is readable, its init code gives
   every pin for certain.
2. Otherwise **map the pins** with [`docs/hw8-pins-guess.md`](docs/hw8-pins-guess.md): a probable map
   from photos and a ~30 min continuity sheet (section 5). Fill `include/board.h`.
3. **Measure** (list in `board.h`, "TODO measure"): rail pin polarity and the rail level while cut, a
   rail-sense input for the accessory replies, the shunt calibration, throttle volts, lap sensor
   polarity, key and lamp wiring.
4. **Compare** with the stock CU on a logic analyzer, and with the emulator recordings in
   `tests/v339_diff/`.
5. First flash on a **second CU**, no car: power, lamps, keys, serial with RaceLab; then one car.

## Not done yet

- A port runner for `tests/v339_diff/` (play the same scenarios on the host build and diff them
  against the V339 recordings): the recordings exist, the comparison is not written.
- Everything that needs the board: pins, polarities, calibration, timings on a real STM32.

## Board photos

The docs cite close-up photos of the board (`docs/pins/`, `docs/pins2/`). They are not
published: the owner keeps them outside the repository.
