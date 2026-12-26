# firmware/car — the program of a flashed car

> **It has never run on a real car, nor on a real chip.** Only on a PC, with the words of the real Control Unit code, and
> in sdcc's simulator. Flashing it replaces Carrera's program; on a protected chip there is no way back (see below).

It goes into the stock decoder board of a Carrera Digital 124 car whose chip is an **STM8S003F3** (20 pins, marked
`S033`), and makes it car 5, 6, 7 or 8 of a CU in eight-car mode. The contract with the CU, which it follows to the
letter, is [`../hw8/docs/eight-cars.md`](../hw8/docs/eight-cars.md). On an ordinary CU, car 5 or 6 behaves as a stock car
and 7 and 8 stand still.

| File | What |
|---|---|
| `car.c`, `car.h` | everything the car decides, without a register: rail edges in, orders out |
| `stm8.c` | the board: pins, timers, watchdog, EEPROM; every register with its place in ST's documents |
| `tests/test_car.c`, `tests/words.c` | `car.c` on a PC, on rails driven by the real code of `../hw8/app` |
| `tests/sim.py` | the real binary in `ucsim_stm8`: same orders, cycles, stack |

```bash
brew install sdcc
make            # build/car.ihx
make test       # some 10 s
make sim        # under a minute
```

## Choices

| | Here | Why |
|---|---|---|
| Clock | internal, 16 MHz; the core sleeps (`wfi`) between interrupts | the only one on the board, 5 % off at worst; asleep the chip takes 0.9 mA instead of 3.7, so its capacitor should carry it over most changers |
| Motor | 15.6 kHz, 1024 steps | what the stock program switches this board at |
| Throttle | 16 steps in a straight line, a table in `car.c` | Carrera's curve is not published. The motor transistor lets go late (29 us after its pin on a sister board, of 64): expect more push than the table says at the low end, and measure before drawing it again |
| Brake | the whole of it, steady, at throttle 0 | the transistor across the motor brakes less and less as the car slows: nothing to modulate, nothing to heat |
| Both transistors off | 0.5 to 0.8 ms at every change of side | they would short the rails: 29 us to let go, and up to 64 us for a new order to reach the pin |
| Lights | headlights on (blinking: no number); rear lights at 20 %, full when it brakes | |
| Orders | taken 0.4 to 0.7 ms after the word | the rail must be up again 0.4 ms after it |
| Hang | watchdog, 0.26 s, fed only while the clock ticks | the timers would go on with the last order |
| Option bytes | none to change | motor, brake and LED sit on the default outputs of the timers |

Between a reset and the first instructions every pin floats; resistors on the board hold the two big transistors off.
Then the outputs are low, and nothing moves before the car's first own word.

**A changer**, seen from the program: the rail falls and stays down for 18 to 160 ms (as recorded on this track), sometimes
with a few ms of bounce on both sides. After 0.25 to 0.5 ms it lets go of everything: motor, brake, light. If the chip has
lived through it, the last order goes on as soon as the rail is back, unless it is 340 ms old. If not, it starts again with
its number, mode and clock trim from the EEPROM, and coasts until its next word, some 90 ms at most.

It costs 1948 bytes of flash (of 8192), 47 of RAM and 55 of stack at worst (of 1024). An edge takes 165 cycles, a tick 95,
a pass of the main loop 640 at most, interrupts included; the rails' half bit is 800.

## Reading the chip, then flashing it

With an ST-LINK V3 and OpenOCD 0.12, over SWIM. Four wires: SWIM (pin 15), NRST (pin 1), ground (pin 4), and the chip's
own supply (pin 6) to the probe's T_VCC, which is an input: never the rails' voltage there. On the MB1440 adapter, fit JP4
and JP6, open by default: they cut SWIM. The board is powered as usual, on a supply limited to 0.3 A, motor unplugged.
Never a bare `halt`: the timers go on, and with them the motor. `reset halt` stops before the first instruction.

**1. Read, always.** Nothing is written:

```bash
ST="openocd -f interface/stlink-dap.cfg -f target/stm8s003.cfg"
$ST -c "init; reset halt; dump_image options.bin 0x4800 11; dump_image eeprom.bin 0x4000 128" \
    -c "dump_image stock.bin 0x8000 8192; shutdown"
xxd options.bin; xxd stock.bin | head -2
```

(`interface/stlink.cfg` refuses SWIM.) `options.bin` should be `00  00 ff  00 ff  00 ff  00 ff  00 ff`:

- **First byte `aa`, or every byte of `stock.bin` the same: the chip is protected.** Carrera's program cannot be read, so it
  cannot be put back. The chip only opens by erasing itself (`stm8_reset_rop` in OpenOCD): **one way, for good.** Do it
  only to a decoder you can do without.
- First byte `00` and `stock.bin` starting with `82`: open. Read it twice, compare, and keep `stock.bin`: writing it back
  the same way makes the car a stock car again.
- The other bytes go by pairs, a value and its complement. The second pair must be `00 ff` (OPT2: it would move the motor,
  the brake or the LED to other pins), the first too (OPT1: write protection), and the third (OPT3: a watchdog this program
  does not feed). If they are not, `mwb 0x4803 0x00; mwb 0x4804 0xff` for OPT2, and so on, then read again.

**2. Flash.** ST guarantees 100 writes of the chip.

```bash
$ST -c "init; reset halt; load_image build/car.ihx 0 ihex; verify_image build/car.ihx 0 ihex; reset run; shutdown"
```

What Carrera's program left in the EEPROM does not matter: only values written by this one are believed. Take the power off
before unplugging the probe.

## First run: wheels in the air, limited supply

1. Bench supply, 12 to 15 V, 0.3 A, **motor unplugged**. Rear lights bright after a third of a second (it brakes),
   headlights blinking twice a second (no number), a few tens of mA. If the supply hits its limit, stop: both big transistors
   may be on.
2. Motor plugged in, 1 A: still nothing moves.
3. On the rails of the CU, eight-car mode on, wheels in the air. Give it its number from the app: headlights steady for a
   second, then as many short blinks as its number.
4. Trigger, one step at a time: the wheels start, speed up at each step, and stop dead at 0. Feel the two big transistors:
   cold.
5. Stop the CU's words (close the app): stopped within 0.35 s. Lift the pickups: it coasts, and drives on when they are
   back.
6. Its light: push it over the finish line by hand, button up, then down; the CU must name it both times.
7. Only then the track, at a low trigger, alone.

## Not known

- Anything about the real board under this program: supply at the chip, capacitor, how late the motor transistor lets go.
- The first word on a real rail: the board tells a cut later than a return of the power. Up to 15 us of that are harmless.
- `ucsim` has no port interrupts, no `wfi`, no watchdog, and never stops the core for an EEPROM write: see the head of
  `tests/sim.py` for what stands in for them.
