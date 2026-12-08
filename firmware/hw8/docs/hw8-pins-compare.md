# hw8 pin map: the two independent readings compared (2026-12-06)

`hw8-pins.md` (first reading, with the netlist) and `hw8-pins-blind.md` (second reading, done
without seeing the first). Only what both support goes into `include/board.h`; the rest stays
`BOARD_TODO` until the pin finder (`pinfinder/`) or a continuity check settles it.

## Agreed: in board.h

| Signal | Pin | First reading | Blind reading |
|---|---|---|---|
| Speaker (R16 → T7 → R39) | 19 PB0 | traced end to end | traced end to end |
| Lamp on T3 (R5 / R24, LED2 on the silk) | 48 PB9 | traced end to end | traced + bus order |
| Lamp on T5 (R4 / R18, LED3) | 25 PB13 | traced end to end | guess (T5 ← PB13) |
| Keys: one pin per key, other leg to ground, two footprints per key | 34, 41-45 | constraint (set of lines) | traced |
| PACE/ESC, START, SPEED, BRAKE, FUEL, CODE | 45 PB6, 42 PB3, 44 PB5, 43 PB4, 41 PD3, 34 PA12 | consistent with the line groups seen | traced (PACE, START, FUEL), bus order (SPEED, BRAKE, CODE) |
| Fuel slide switch contacts | 37 PA15, 40 PD2 (which is "fuel", which "real": unknown) | constraint (set) | traced |
| NRST, SWD, test pads | 10; 35/36; 33, 27 | traced | traced |

All agreed outputs (speaker, two lamps) are NPN stages through 3.3 kΩ base resistors: high = on.
Keys and contacts are inputs with the internal pull-up, active low. A wrong key assignment cannot
damage anything; the pin finder confirms it in one minute.

## Disagreements: stay BOARD_TODO

| Signal | First reading | Blind reading | How to settle |
|---|---|---|---|
| Crystal X1 | pins 2/3 (PC14/PC15), crop `pins2/06` | pins 8/9, constraint only (route hidden) | does not matter for the firmware: HSI16 only, PF0/PF1 and PC14/PC15 never used as oscillator pins |
| Lap sensors (LM339 outputs) | under the chip to 38 PD0 / 39 PD1 (constraint) | traced into the top-right corner, landing on 24 or 25 (guess); 38/39 look unconnected | **pin finder** (pass a car on each lane) or continuity LM339 pins 1, 2 ↔ MCU 24, 25, 38, 39 |
| 38 kHz sync burst | 8 PF0 → R37 (traced + constraint) | 17 PA6 (guess) | continuity R37 ↔ pin 8 and pin 17 |
| UART to PC UNIT | 13 PA2 / 14 PA3 (constraint) | not found; candidates 13/14, 29/32, 23/22 | **pin finder** finds RX (send frames from RaceLab), TX is its USART pair |
| Rail drive | 28 PA8 → R41/T12 (traced + constraint) | guess: 21 or one of 28-32 | continuity R41 ↔ pin 28 |
| Track power gate | 20 PB1 through D6 (guess) | senses on 20/22 (guess) | continuity D6 ↔ pin 20 |
| Supply / current senses | 21 PB2, 22 PB10 | 20 PB1, 22 PB10 | continuity of the divider R34/R28 and the shunt amplifier to pins 20-22 |
| Throttles | upper 23/24, lower among PA0-PA7 | upper 23/24 if the lap line is on 25, lower among 11-17 | **pin finder** (move each controller) |
| PB14 (26) | → R1 pad, lamp on T8 or T6 | → R2 → T2 next to IC2 (power hold?) | continuity R2 ↔ pin 26 |
| Other three lamps | PC13 (T9), PB14/PA10 (T8/T6), guesses | not found | lamps light at boot under the pin finder only for PB9/PB13; others by continuity |

New from the blind reading: T13/T14 are marked "2F" (MMBT2907A, PNP), not 1P: the burst driver
stage is not a plain NPN switch, polarity of `BOARD_CTRL_SYNC_IDLE_HIGH` to be checked there.

## What this leaves

- Inputs (sensors, throttles, lane buttons, receiver lines, UART RX, lap counter detect): the pin
  finder identifies them on the running board, no multimeter.
- Outputs it cannot see (rail drive, track power, burst, UART TX, three lamps, start pulse): five
  continuity checks above, ~15 minutes.
