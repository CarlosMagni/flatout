# firmware/hw8 — custom firmware for the Control Unit hardware 8 (STM32G031)

A Control Unit firmware for the Carrera Digital 124/132 CU **hardware 8** board (STM32G031, LQFP48):
the behaviour of the stock hardware 5 firmware **V339**, ported from its byte-exact reconstruction
(`firmware/reconstruction/`, personal use), on a protected bootloader so later versions go in over the
serial port or the AppConnect Bluetooth dongle, exactly like the official updates.

> **Status: runs on a real hardware 8 CU** (since 2026-12-13): rails, WIRELESS+ receivers, CU keys,
> lamps, sound, fuel switch, lap counting, the arch and position tower, over-the-air updates. Still to
> measure: wired controllers (lane buttons, throttle law), current-sense calibration, lap counter and
> start pulse pins (see "Not done yet"). Flashing it erases the stock 8339 for good.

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
| version answer | `8402` | hardware 8; RaceLab tells it from the stock 8339 by the number (400 and up), and apps that only compare the firmware number see it as up to date |
| status phase during an overcurrent | 10 (rails off), 11 (cars held) | what the stock hw8 firmware sends and RaceLab's short-circuit event expects (V339: 0) |
| `C` table | a 7th entry drives address 6 (car 7), in the place of the second ACT word; until it is used the rails are V339's, bit for bit | V339 sends address 6 no word ([`docs/ghost-car-research.md`](docs/ghost-car-research.md)); whether a Carrera car obeys one is to be tried on the track |
| eight driven cars (8402) | one switch kept in the car-count byte (6, 8, now 9), off by default: cars 5-8 run our own program, share the lights of addresses 4 and 5, and get their words as [`docs/eight-cars.md`](docs/eight-cars.md) says; an 8th `C` entry | off, the rails are 8401's bit for bit; on, the words of cars 1-4 do not change. One addition to that document: a light of 280 to 287 us at the line is car 8's (`drivers/sensors.c`). Nothing of it has run on a track yet |
| event queue | 16, in order | V339's 8-record ring overwrites out of order |
| incoming checksums | not checked, but for a `C` table with a 7th or 8th entry and for the switch of the eight cars | as V339 |
| `I` | the last light seen at the finish line and the last power cut, in numbers ([`docs/protocol.md`](../../docs/protocol.md) 3.4) | V339 answers the letter; how long the sensor sees a car and what the rails carry are not known yet |
| a receiver's word that does not come | the last one stands in, 2 cycles (150 ms) at most, once that controller has sent a throttle 0 (one that goes quiet instead is let go at once) | V339 drops to throttle 0 at once: the car brakes for a whole cycle |
| `G` other than `GB`, `E` stream | ignored | the rail update stream has no use here |
| rail edges | TIM1 compare interrupt at priority 0, PA8 driven as a GPIO | PA8 is TIM1_CH1, but what its stage does to the rails is not measured yet |
| overcurrent detection | shunt R49 current, and a rail voltage collapse (either cuts) | V339 measures a voltage drop; which hw8 ADC line is the current is not settled |
| no overcurrent protection (shunt unmapped or uncalibrated) | rails never powered, status phase 10 | never power rails nothing watches |
| serial receive | PA6 edges captured by TIM3, decoded in software (app and bootloader) | the hw8 receive line is no USART RX pin |
| status bytes 15-16 | one nibble per `?` (`app/protocol.c`): k 0-5 the raw shunt and rail sense samples, k 6-7 each car's lane at its last finish-line crossing (sensor A or B) | RaceLab: `state.link.rail_v` / `track_a`, and the `cu_lane` event the position merger uses |
| rail clock stall | the app steps anyway after 20 ms; `0`, `?`, `GB` always answered | a pacing bug must never block a firmware update |

## Layout

| Path | What |
|---|---|
| `include/hal.h` | the only interface between the logic and the board |
| `include/board.h` | every pin and every board value (`BOARD_TODO` = still to measure) |
| `app/` | the CU (V339 port): `words.c` scheduler and rail words, `state.c` state machine, `laps.c` lap task and replies, `protocol.c` serial |
| `drivers/` | STM32G031 drivers: rails + back channel, controllers + receivers, sensors, track, panel, settings log, system |
| `boot/` | bootloader: update through `GB` / `E` / `F` (`.HMF` format), 1.2 s anti-brick window at every reset |
| `startup/`, `link/` | vector table; bootloader 0x08000000 (8 KB), application 0x08002000 (22 KB), settings in the last flash page |
| `tools/make_image.py` | application binary → `.HMF` for RaceLab's *Firmware* panel |
| `tests/` | the logic on a PC (`test_app.c`, RaceLab parser check), drivers with mocked registers, the V339 emulator recordings |
| `docs/` | the V339 specifications, eight driven cars, the measured hw8 pin map, reference-manual reviews |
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

`make BOARD_MAPPED=1` refuses to build while a pin is still `BOARD_TODO`. `make combined
BOARD_MAPPED=1` gives `build/full.bin` (bootloader + application) for the first SWD flash of a board;
without `BOARD_MAPPED=1` it refuses.

`make combined BOARD_MAPPED=1 B=build/remap7 EXTRA_CFLAGS=-DTEST_REMAP7=1` gives the smallest trial of a
car at address 6 instead of the 7th `C` entry: slot 5's words go out with address 6, the rest and the
version answer stay 8400's (`make test` checks both). Its own folder, because objects do not follow
`EXTRA_CFLAGS`.

## RaceLab

The firmware answers `08402`; the bootloader answers `#` to `0`, which RaceLab reads as "stuck in
update mode" and offers the recovery flash. RaceLab drives bots on it through the `C` table on a
serial link, through `E` ("A" + the table as F blocks) over the Carrera BLE module, which drops `C`,
or through a controller interface (the Pico). It only offers it images built here (first record at
0x2000); a hardware 5 image is refused, and the bootloader itself refuses any record outside the
application area. If an application ever hangs, start RaceLab's recovery flash and power-cycle the
CU: the bootloader listens 1.2 s at every reset.

## Putting it on a CU

The stock 8339 is read-protected (RDP level 1): leaving that level mass-erases it, so the stock
firmware is gone for good. Done once over SWD (an ST-Link on the JP1 header: SWDIO, GND, SWCLK, plus
3.3 V to the probe's VTref; NRST on its pad):

1. `make combined BOARD_MAPPED=1` builds `build/full.bin` (bootloader + app).
2. With STM32CubeProgrammer's CLI: set RDP to level 0 (mass erase), then write `full.bin` at
   0x08000000 and verify. Never use its GUI on the CU: it offers option-byte changes.
3. From then on, updates go over the air from RaceLab (System > Advanced options), through the
   Carrera Bluetooth module or a serial link; the bootloader is never rewritten that way.

The pin map is in `include/board.h` and [`docs/hw8-pins.md`](docs/hw8-pins.md).

## On the real CU (2026-12-13/14)

The stock 8339 was erased (RDP 1 -> 0) and this firmware runs on Charles's CU, updated over SWD or
over the Carrera BLE module (OTA). Bench findings, the details are in the code comments:

- Rails: same words as the 8339 (cycle 75.13 ms vs 75.18 ms), captured with an ESP32 rail sniffer.
- WIRELESS+ receiver data: PA6 (socket 1), PA7 (socket 2); the lane bit is the button (pressed = 1).
- PB14 feeds the lamps, the speaker **and the Carrera BLE module**: the bootloader holds it high,
  else an OTA dies at `GB`.
- The Carrera BLE module relays only `0 ? : = G J T E`, re-packs every frame with its own parameter
  count and checksum, accepts F blocks only after a bare `G` (an F before it hangs the module until
  a power cycle), turns F blocks + `E` into one `E<line><cs>` frame to the CU, and sends a frame's
  parameters only after the CU echoed its letter (V339 echoes at once): the bootloader echoes too.
- Latency, RaceLab command to the throttle in the CU (median of 8): Pico 64 ms, BLE module `E`
  ~470 ms (one command at a time, ~127 ms per exchange). OTA over the module: ~0.75 s per line,
  ~13 min for the app.
- The Pico interface syncs on the CU's burst only with a supply of ~14-15 V or more (at 10 V the
  burst on contact 6 peaks at 1.9 V); 21 V is the limit of its divider.
- The speaker transistor must never be left driven (a stray TIM16 interrupt once held PB0 high,
  ~100 mA DC, hot buzzer): fixed in panel.c.

## Not done yet

- Eight driven cars: tried on a PC only. First the measures that need no such car: `I` after passes of ordinary ones
  (how many mm the sensor sees), then the list at the end of [`docs/eight-cars.md`](docs/eight-cars.md).
- Wired controllers: lane buttons (PC6/PC7?), empty-socket reading, throttle law.
- Current sense (PB2) calibration and a real short-circuit test. (Standby: the Speed key, on
  WKUP6, wakes the CU; frames from an app keep it awake.)
- External lap counter: not supported. The hardware 5 firmware detects one and sends it a 150 ms
  start pulse at lights out; on hardware 8 neither pin is known. Best guess for the pulse: PA0
  (pad 11, PC UNIT side through R17 + R12), which the stock 8339 holds as an output at 0, and
  so does this firmware. Checking it needs a stock 8339 watched during a race start.
- Rail voltage reading (`state.link.rail_v` in RaceLab): right up to ~14 V on the rails, flat
  around 15.5 V above that (the ADC input clips); not checked against a meter at 18-20 V.
- Mute as a user setting; the 8339's own startup tune (ours is a stand-in).
- A port runner for `tests/v339_diff/` (play the same scenarios on the host build and diff them
  against the V339 recordings): the recordings exist, the comparison is not written.

## Board photos

The docs cite close-up photos of the board (`docs/pins/`, `docs/pins2/`). They are not
published: the owner keeps them outside the repository.
