# Pin finder: which pin does what, without a multimeter

A small diagnostic firmware for the hardware 8 Control Unit (STM32G031C6T7, LQFP48). It is meant to
be **the very first program flashed** on the board. It drives nothing: it listens to all the
pins and records what changes. A script on the Mac reads these records over the SWD cable while the
board runs. You press a key, you move a controller: the pin that reacts is printed.

> **Never tried on a board.** Built and tested on the PC only (`make pinfinder-test`).

## What it does

- Every 2 ms, it reads the level of all pins of ports A, B, C, D, F and measures the pins of the
  analog list with the ADC. Each change (time, pin, new level) goes into a ring of 128 entries in
  RAM. The latest ADC values and a heartbeat counter are kept there too.
- Everything is stored in one structure at a fixed address, **0x20000000** (start of RAM).
  `tools/pinfinder.py` reads it over SWD while the processor runs and prints, for example:
  ```
  PB4 -> 0 (12.345 s)
  PB4 -> 1 (12.890 s)
  ADC PB12 = 2210 (~1.78 V)
  ```
- At startup: the **PB13** lamp lights for 300 ms, then the **PB9** one (and first a 300 ms beep with
  `-DPF_BEEP`, off by default so it does not beep at every flash).
  This proves it runs, and tells which LED is on which pin.

## What it never does

- **Outputs: PB0, PB9, PB13, plus PB14 held high** (front panel supply through T2, like the
  8339: without it, no lamps and no speaker, tested on 13 December). The three other pins were traced on the copper to the
  base resistor of a transistor (R16 3.3 kΩ speaker, R5 and R4 3.3 kΩ lamps). They
  stay low (transistor off) outside the beep and the startup blink.
- **All other pins stay inputs**, with no pull: this is the electrical state of the
  board during a reset. No rail (PA8, PB1), no burst on PF0, no serial TX (except the
  `PF_UART` option). PA13/PA14 (SWD) and PF2 (NRST) are not touched.
- Internal HSI16 clock. The crystal is never turned on (it is on PC14/PC15, and PF0 is a signal).
- No write to flash or to the option bytes. No watchdog, no sleep mode.
- `make pinfinder-test` checks on simulated registers that the pin configuration is
  exactly this (outputs, SWD, NRST, analog pins, pulls).

## Before flashing: RDP 1 protection (read this)

- The chip is currently in **RDP level 1** (`FLASH_OPTR = 0xFFFFFFBB`, read by
  `~/Desktop/cu-hw8/read_cu.sh` on 5 December). The Carrera **8339** firmware could not be read:
  **no copy of it exists.**
- Flashing anything forces the chip back to level 0, and this step **erases the whole
  flash: the 8339 of this board is gone for good**, with no way back.
- **This decision is yours.** Nothing here makes it for you, and this folder gives no
  command to remove the protection. The other way (`firmware_maison.md`): a second used
  hardware 8 CU for the tests, keeping this one intact.
- If you run the flash command below on the chip while it is still protected, it **fails**:
  this is the protection doing its job. Stop there, do not try to "fix" it.

## Build

```bash
cd ~/Desktop/flatout/firmware/hw8
make pinfinder          # build/pinfinder.elf, .bin (~1.5 KB, for 0x08000000), .map
make pinfinder-test     # pin configuration + ring on the PC, and script self-test
```

Options, always with `make pinfinder PINFINDER_FLAGS='...'` (then flash again):

| Option | Effect | When |
|---|---|---|
| `-DPF_PANEL_PULLUPS` | internal pull-up (~40 kΩ to 3.3 V) on PA12 PA15 PD2 PD3 PB3 PB4 PB5 PB6, the 8 key lines | if a key does not react (step 2) |
| `-DPF_SENSOR_PULLUPS` | internal pull-up on PD0 PD1 (presumed LM339 outputs) | **only** if step 2 of the beep sheet (`docs/hw8-pins.md` §5) shows there is no external pull-up to 5 V: an internal pull-up is forbidden on a pin that sees more than 4 V |
| `-DPF_UART` | PA2 becomes the TX of USART2, 19200 baud 8N1: one line per change, `PB4 0 12345` (pin, level, ms) | only if you want a second channel without SWD. PA2 then becomes an output, on the strength of a "constraint only" trace |
| `-DPF_ANALOG_A=0x0010` | port A pins read by the ADC (mask, bit n = PAn: PA0 0x0001, PA1 0x0002, PA4 0x0010, PA5 0x0020, PA7 0x0080) | default 0: none. Once the trigger of a bottom socket is found (step 4), put its pin here to see its values |
| `-DPF_ANALOG_B=0x1C04` | port B pins read by the ADC (PB1 0x0002, PB2 0x0004, PB10 0x0400, PB11 0x0800, PB12 0x1000) | default: PB2 PB10 PB11 PB12, the firmest deductions of `docs/hw8-pins.md` (triggers of the top sockets, rail driver measurements). `0x0000` to make everything digital |

Why a fixed list: the G0 manual requires analog mode to measure with the ADC, and an
analog pin always reads 0 as a digital input. PA0, PA1, PA4, PA5 and PA7 stay digital by
default: each of these groups carries only one trigger, the other lines may rise toward the
controller supply (~4.4 V), and an `FT_a` pin only tolerates 4 V while the ADC measures it
(DS12992, table 18, note 3), whereas as a digital input it tolerates 5 V. A trigger
also shows up digitally: the pin flips around the middle of the travel.

## Flash (blank chip, RDP 0 only)

Wiring: the one in `~/Desktop/cu-hw8/README.md` (JP1: top SWDIO, middle GND, bottom SWCLK). The
5 December logs read a target voltage of 0.66 V then 0.002 V (VTref not connected) and reading
the registers worked anyway: keep the same wiring. If OpenOCD complains about the
voltage, connect VTref to the board 3.3 V (same README). CU on its power supply, nothing on
the rails.

```bash
cd ~/Desktop/flatout/firmware/hw8
openocd -f interface/stlink.cfg -f target/stm32g0x.cfg -c "adapter speed 1000" \
    -c "program build/pinfinder.bin verify reset exit 0x08000000"
```

With the Pico debugprobe: replace `interface/stlink.cfg` with `interface/cmsis-dap.cfg`.
Expected: `** Verified OK **`, then the beep and the two lamps. **No beep?** Cut the CU power
for a few seconds, then restore it: on a G0 that was just erased, a simple reset can
still start ST's bootloader. Only a real power cycle re-reads the "flash full" state
(not verified on this board).

## Run the script

```bash
cd ~/Desktop/flatout/firmware/hw8
python3 tools/pinfinder.py | tee pinfinder-$(date +%H%M).log     # ST-Link
python3 tools/pinfinder.py --probe pico                          # Pico debugprobe
```

It starts OpenOCD, checks that the board really runs the pin finder (otherwise it stops without
doing anything), then prints a summary: monitored pins, ADC pins, **pins at 1 and at 0 when
idle**, starting ADC values. Then one line per change. Ctrl-C to stop.

**Run it only once the pin finder is flashed.** On the original CU (8339, RDP 1), connecting
the probe can freeze the board until a power cut (see `~/Desktop/cu-hw8/README.md`).
The script refuses to continue, but only after connecting. If this happens: unplug the
probe, cut the power for a few seconds.

It only **reads**: no write to memory or to a peripheral, no reset, no flash
command. Connecting the probe only enables the core debug mode (like
`read_cu.sh`), and the two writes that the OpenOCD target script usually does on connect
(DBGMCU registers) are disabled. Useful options:

- `--ignore PB15,PA11`: silence pins that move by themselves;
- `--adc-step 50`: ADC difference above which a new value is printed (out of 4095);
- `--burst 20`: above 20 changes per second on a pin, one summary line
  ("fast signal or floating pin") instead of every change;
- `--reset`: restarts the board once at the start (the only case where the script acts on the target).

Messages: `!! N changes lost` (more than 128 changes between two reads, harmless),
`!! heartbeat frozen` (the firmware no longer runs), `-- board restarted --`.

## Step by step (about 30 min)

**Preparation.** CU on its power supply, **no car, no other track section,
nothing on the rails**: the pin finder does not drive the rails (their state is that of a chip in
reset, unknown) and nothing would cut a short circuit. Controllers unplugged. Run the script
with `| tee` to keep a trace. Between two actions, wait 3 s: the lines separate better.

| # | Action | To note |
|---|---|---|
| 0 | Power on | Beep heard? Which LED lights first (PB13, LED3 expected, near the big hole) then second (PB9, LED2 expected)? |
| 1 | Nothing, 30 s | The "idle at 1 / at 0" lists and the starting ADC values. Pins that move by themselves: floating or a signal; run again with `--ignore` |
| 2 | Keys one by one, press 2 s then release: SW1, SW2, SW5, SW6, SW7, SW8 (silkscreen numbers) | For each key: the pin, the pressed level, the released level. A silent key, or one that changes once then nothing: normal without a pull-up → `PF_PANEL_PULLUPS` |
| 3 | Fuel switch, each position, then the other switch | Pins that change at each position (two contacts expected) |
| 4 | Controllers, one socket at a time (T-A, T-B, B-A, B-B): plug in, trigger slowly to the end then release, lane button, unplug | Pins that change on plug-in; the trigger: ADC values idle / full travel (PB11, PB12 expected on top) or the digital pin that flips (at the bottom: one of PA4 PA5 PA7, one of PA0 PA1); button pin and its pressed level |
| 5 | Lap sensor: a TV remote pointed at the sensor, key held; first one lane, the other hidden by hand, then the other | The pin of each lane (PD0 / PD1 expected), probably in bursts. Nothing? LM339 outputs without a pull-up → step 2 of the beep sheet, then `PF_SENSOR_PULLUPS` |
| 6 | PC UNIT socket: plug in the PC cable, send characters in a loop from a serial terminal at 19200 baud | The receive pin (PA3 expected): changes while it sends. A connected rev counter or position tower, if you have one |
| 7 | Nothing | The idle ADC values of PB10 and PB2: rail voltage or shunt measurement |

**To fill in**

| Item | Pin | Idle | Active | ADC idle / max |
|---|---|---|---|---|
| Beep / LED 1st / LED 2nd | PB0 / PB13 / PB9 | | | |
| Keys SW1, SW2, SW5, SW6, SW7, SW8 | | | | |
| Fuel switch (2 contacts), other switch | | | | |
| Triggers T-A, T-B, B-A, B-B | | | | |
| Lane buttons T-A, T-B, B-A, B-B | | | | |
| Lines that change when a controller is plugged in | | | | |
| Sensor lane A / lane B | | | | |
| PC UNIT receive, rev counter | | | | |
| Pins that move by themselves | | | | |

## What this tool will not find

The chip **outputs**: the lamps LED1, LED4, LED5 (PC13, PB14, PA10 presumed), the rail
control (PA8, PB1), the 38 kHz burst (PF0), the start pulse, the serial TX. The pin finder does not
drive them, on purpose: they are left for the beep sheet (`docs/hw8-pins.md` §5) or the
logic analyzer.

## What has not been verified

- The firmware has never run: the ADC init (taken from `drivers/track.c`, never tried either),
  the 2 kHz beep, the level reading, the 19200 baud of the UART option.
- Reading RAM with OpenOCD while the processor runs (`read_memory` on ST-Link),
  the replacement of `examine-end` and the Tcl RPC port: syntax taken from the OpenOCD 0.12 doc, not
  tried against a probe.
- The behavior of a freshly erased G0 after `program ... reset` (the beep may need a power
  cycle), and the option bytes left by Carrera (boot mode) after the switch to
  level 0.
- The pin assignments in this document (lamps, keys, sensor, UART): they are the
  hypotheses of `docs/hw8-pins.md`, which the pin finder is there to confirm.
