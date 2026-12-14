# v339_diff — the stock V339 CU firmware as a reference recording

This harness runs the real stock image (`firmware/build/v339-stock.bin`, ATmega16 at 8 MHz) in
simavr through `firmware/emu`. It plays a scenario of timed inputs and records what the CU does at
its pins. The hw8 port can then be checked against it word for word, byte for byte, and edge for
edge.

```bash
python3 firmware/hw8/tests/v339_diff/run.py                 # every scenario -> v339/<name>.jsonl (~4 s)
python3 firmware/hw8/tests/v339_diff/run.py idle queries    # some of them
python3 firmware/hw8/tests/v339_diff/decode.py v339/idle.jsonl [--spec] [--words] [--at MS]
python3 firmware/hw8/tests/v339_diff/decode.py diff A.jsonl B.jsonl
python3 firmware/hw8/tests/v339_diff/decode.py --selftest
```

The recordings are not stored in the repository: `run.py` writes them (`v339/`, git-ignored). It needs Docker. The first run builds the emulator image (`emu.docker_tag()`, ~30 s). Do not use
the older `flatout-cu-emu:latest`: it predates the GIFR fix in `simavr.patch`. Runs are
deterministic: a re-run gives byte-identical recordings (checked on `idle` and `start_sequence`).

| File | What |
|---|---|
| `run.py` | Scenario → recording. The scenario format and the record format are in its docstring. |
| `diff_emu.c` | The C glue. It `#include`s `firmware/emu/cu_emu.c`, reuses its serial pump, ADC model and pin setter, and adds the pin recorders, the key matrix (follows PC0) and the lap-sensor pulse trains. It is compiled inside the container at each run. |
| `decode.py` | Rail words from the PD4 edges alone, the 10-word cycle, the serial/lamp/beep timeline, and `diff`. |
| `scenarios/*.json` | Inputs, using logical names only (`uart`, `key`, `throttle`, `lane`, `lap`). |
| `v339/*.jsonl` | The recordings (18–172 KB each). |

## Contradictions found

Nothing in the rail words or serial replies covered below contradicts `v339-physical.md` §0/§3 or
`v339-logic.md` §6. What does not agree:

1. **Stale cross-reference between the two docs.** `v339-physical.md` §3.2 says `v339-logic.md`
   §0.1 "counts the start bit as a full 101 µs period (7611 µs, 76.1 ms)". It does not:
   `v339-logic.md` §0.1 gives 7510 µs, which is what the emulator measures (7510 / 7513 / 7508 µs,
   cycle 75 099 µs). Delete that sentence from physical.md.
2. **Speaker pitch (cannot be checked here: an emulator artifact, not a firmware fact).** On PD7,
   simavr gives:
   - tone 4 (`TCCR2 0x7b`, fast PWM): pulses ≈ 256 µs high and 246 µs low, so ≈ 2 kHz;
   - tone 2 (`0x1b`, CTC toggle): a toggle every 501.6 µs, so ≈ 1 kHz.

   The docs say 1000 Hz and 500 Hz. Those follow from the datasheet: one period or one toggle per
   250-count overflow, after the firmware's `TCNT2 += 6`. simavr's TCNT write handler re-bases the
   timer and re-runs its overflow path (`avr_timer_tcnt_write` → `avr_timer_tov`), which very
   likely doubles the events. Keep the docs' values and confirm them on the hardware. The
   `beep_hz` field of the recordings is wrong by this factor. Note timing and durations are fine
   (L240 measures 247.4 ms, i.e. 16 or 17 timer ticks).

## Facts the emulator confirms (scenarios `idle`, `queries`, plus the PRG word of `j_prog`)

Bit convention: **1 = falling mid-bit edge on PD4** (high → low). "High = rails powered" is still
the docs' [I] polarity.

Timing:
- **Line code.** Half bits are 51 µs then 50 µs, the bit is 101 µs, and mid-bit edges are exactly
  101 µs apart.
- **Start bit.** Each word starts with a falling edge after the high gap (a start bit 1 with its
  first half merged into the gap).
- **Gaps.** The gap is measured from the end of the last bit (last mid-bit edge + 50.5 µs) to the
  next start edge.

**Cycle** (`decode.py v339/idle.jsonl --spec`), idle, at 1850 ms:

| Pos | Word | n | Wire bits | Period µs | Gap µs | Back-channel dip after it |
|---|---|---|---|---|---|---|
| 0 | PRG (idle: word 4, address 3, value 0) | 12 | `0000 00100 110` | 7513 | 6250.5 | none |
| 1 | PG, address 7 | 9 | `111 0 1100 0`, next cycle `111 0 0100 0` | 7510 | 6550.5 | none |
| 2 | ACT | 7 | `000000 0` | 7508 | 6750.5 | +2372 µs, 46.9 µs wide |
| 3 | CAR0 | 9 | `000 1 0000 0` | 7510 | 6550.5 | +2374 / 46.9 |
| 4 | CAR4 | 9 | `100 1 0000 0` | 7510 | 6550.5 | +2371 / 46.9 |
| 5 | CAR1 | 9 | `001 1 0000 0` | 7510 | 6550.5 | +2374 / 46.9 |
| 6 | CAR5 | 9 | `101 1 0000 0` | 7510 | 6550.5 | +2373 / 46.9 |
| 7 | CAR2 | 9 | `010 1 0000 0` | 7510 | 6550.5 | +2378 / 46.9 |
| 8 | ACT | 7 | `000000 0` | 7508 | 6750.5 | +2374 / 46.9 |
| 9 | CAR3 | 9 | `011 1 0000 0` | 7510 | 6550.5 | +2372 / 46.9 |

The table confirms the following:
- **Cycle order.** It is PRG, PG, ACT, CAR0, CAR4, CAR1, CAR5, CAR2, ACT, CAR3, and lasts 75 099 µs.
- **Controller word.** The layout is `R2 R1 R0 SW G3..G0 TA`: address MSB first, SW = 1 when
  released, TA = 0.
- **PG word.** Its throttle field alternates 12 / 4 on every cycle, with SW = 0.
- **ACT word.** Six zero flags plus a parity bit of 0.
- **Idle PRG.** The value, word and address fields are each sent LSB first. The address cycles
  0…5, one address per cycle.
- **`J0492?` PRG word.** It is `1001 00000 010`, exactly the physical.md §3.4 example (value 9,
  word 0, address 2).

Back-channel dips:
- They come after words 0-5, 8 and 9, never after PRG or PG.
- Each dip is 2371–2380 µs after the end of the word, matching "TCNT1 ≥ 2369, polled".
- Each dip is 46.9 µs wide, within the docs' [I] estimate of 40–55 µs. This width relies on the
  ADC-timing fix in `diff_emu.c`; stock simavr gives 70.5 µs.

Power-up sequence:
- The PRG slot carries, in order:
  - word 10 / address 4 = 15 at 48 ms (the "first car processed outside CU fuel mode", here
    address 4);
  - F3 (19/7 = 0) at 573 ms;
  - F4 (20/7 = 15) at 648 ms;
  - then the idle round robin.
- L3 comes on at 649.7 ms.
- **Not in the docs:** the rails come on 1.29 ms after reset. A 2.2 ms burst of Manchester-like
  bits follows (the shifter running before `slots_init`) and is left unparsed. The first gap then
  holds two dips 245 µs apart. The first real word, at 10.13 ms, is CAR1.

Serial replies (`decode.py v339/queries.jsonl`). The `t` of a `tx` byte is its UDR write, i.e.
its start bit. The `t` of an `rx` byte is when the CU's receiver has it.

| Host | CU reply | First reply byte after the host `$` |
|---|---|---|
| `"0$` | `053394$` | +986 µs |
| `"?$` | `?:000000000000800` `2$`: 19 bytes. Fuel 0×6, `00`, phase 0, flags 0, pit 0 0, display `8`, `00`, checksum `2` | +3601 µs |
| `"I$` | `II9$` | +6106 µs |
| `"J0492?$` | `J` 8 µs after the host's `J`, then `$` 5.7 ms after the host `$` (8.3 ms after the frame) | — |
| `"C008150<0P0?09$` | `C` 7 µs after the host's `C`, then `$` 1.5 ms after the host `$` | — |

These timings confirm logic.md §6.1:
- No-parameter queries are not echoed at reception. The letter and its reply leave together
  when the main loop runs (once per word, so 0–7.5 ms after the frame).
- Parameter commands echo their letter at once, and send `$` after execution.

One more observation, from the unreviewed `start_sequence` recording: a `?` can be answered
**before the host's `$` arrives**. The letter alone moves the receiver to state 6, and the
dispatcher may run in between. The `$` then arrives during the reply and is ignored.

## Emulator model (what the recorded pins are)

- **PD4 and PD7 as the hardware drives them.** simavr makes a compare output by writing the PORT
  bit, and keeps it when the firmware disconnects the output. The glue therefore uses PD4 =
  COM1B ? OC1B latch : 0, and the same for PD7/OC2. The firmware never sets PORTD4 or PORTD7
  (reconstruction `main_exit.c:71`, `batch_15xx_1axx.c:75,212`, `state_machine.c:808`).
  Without this, the back-channel dips and every track-power cut would be invisible.
- **Edge times.** OC1B edges are stamped on Timer1's 8-cycle grid. Times are exact to 1/8 µs.
- **ADC conversion time.** simavr takes 24 ADC clocks per conversion; the ATmega16 takes 13 (25
  for the first). The glue fixes this, because the probe's 9 conversions set the width of each
  dip. This fix (with the speaker issue) belongs in `firmware/emu/simavr.patch`, which was left
  untouched here.
- **Inputs.** Neutral inputs are those of `cu_emu.c`: no accessory, PB1 low, ADC7 = 0 while the
  rail is released. The EEPROM starts blank, so the settings are the defaults (display 8, sound
  on).
- **Keys.** They go through the 2×4 matrix as v339-physical.md §7.2 describes. START (group B,
  PC5) is confirmed to arm the start: lamps L1-L5, phase `1`.

## Next steps

- **Review the remaining recordings.** `c_frame`, `j_prog` (only the PRG word and the echo were
  checked), `start_sequence`, `false_start` and `lap_crossing` are recorded, but not reviewed
  against the docs, because of the budget. What they seem to show so far:
  - `start_sequence`: lamps step every 1.051 s and the status phase goes 0 → 1 → 2… These look
    consistent with logic.md §3.
  - `lap_crossing`: before trusting it, check that its events reach the ring (slot fuel ≠ 0,
    exclusion mask 0).
- **Fix the Timer2 TCNT-write artifact in simavr**, then re-record so that `beep_hz` is right.
- **`port_runner`**: a host build of `app/` with a fake `hal.h`. It reads the same scenario JSON
  and writes the same record kinds:
  - `uart` → `hal_uart_getc` bytes at the same times;
  - `key` → `hal_buttons`;
  - `throttle` / `lane` → `hal_controllers_read`;
  - `lap` → one `hal_sensor_event` (address `car`, input A/B, at the end of the pass);
  - `hal_uart_write` → `tx`, `hal_lamps` → `lamp` L1..L5, `hal_beep` → `beep_hz` / `ms`,
    `hal_start_pulse` → `start_pulse`;
  - `hal_rail_load` words → `rail` edges, synthesized with the hal.h line code: start bit 1 merged
    into the gap, 101 µs bits, a dip at +2369 µs when `listen` is set.

  The runner drives `hal_rail_sent` every word period, and its clock is the sum of the word
  periods. Then `decode.py diff v339/x.jsonl port/x.jsonl` compares the decoded words (bits and
  period ±1 µs) and the serial byte order. The serial timing is printed by the report, not diffed.
