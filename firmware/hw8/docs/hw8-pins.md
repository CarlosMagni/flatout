# hw8 pin map from the board itself (videos + photos 2026-12-06, meter 2026-12-12)

Which STM32G031C6T7 pin does what on the Carrera Control Unit "hardware 8" board, read from the
copper: Charles's two videos (IMG_3228 component side, IMG_3229 other face), the ten close-up photos
and the stills IMG_3219/IMG_3220. It replaces `hw8-pins-guess.md`; where the two disagree, this one
was traced and the old one was not (speaker, lap sensor, crystal: section 6).

**Sections 1 to 7 were read from images; section 0 was measured with a meter (2026-12-12) and wins
where they differ.** Rows it contradicts are marked **Wrong** or **Corrected 2026-12-12**. Each row
says how it was obtained:

| Level | Meaning |
|---|---|
| **measured** | continuity / ohms on the unpowered board, 2026-12-12 (section 0) |
| **traced end to end** | copper followed on the images from the IC1 pad to the part, every hop seen (vias included) |
| **traced + pin constraint** | copper followed, but one hop is weak (a blurry jumper, a part hiding the end); the pin's peripheral agrees |
| **constraint only** | the trace is lost (under IC1, or into a bundle); the pin is what remains once directions and peripherals are applied |
| **guess** | plausible, nothing more |

Pin data (alternate functions, ADC channels, 5 V tolerance) is copied from DS12992 Rev 4:
`ds12992-g031-lqfp48.md`. Annotated crops: `pins2/`. Machine-readable nets: `hw8-netlist.json`.

## 0. Measured 2026-12-12 (continuity / ohms, CU unpowered)

Source: `~/Desktop/cu-hw8/bipbip/RESULTATS.md` and the photos next to it, plus the readings sent the
same day for R30, socket T-A and IC3. Pad = LQFP48 number; functions and AF numbers from
`ds12992-g031-lqfp48.md`. `include/board.h` carries each value with the same source.

| Pad | Pin (functions) | Measured | Role | board.h |
|---|---|---|---|---|
| 28 | PA8 (TIM1_CH1 AF2) | R41 -> T12 | rail data drive: confirmed | `BOARD_RAIL_DATA` |
| 8 | PF0 (TIM14_CH1 AF2) | R37 | 38 kHz sync burst to the controller sockets: confirmed | `BOARD_CTRL_SYNC` |
| 13 | PA2 (USART2_TX AF1) | R56, PC UNIT side | serial TX to the PC UNIT | `BOARD_UART_TX` |
| 14 | PA3 (USART2_RX) | no trace | unused | - |
| 17 | PA6 (TIM3_CH1 AF1, TIM16_CH1 AF5, ADC_IN6, TIM1_BKIN) | R15 (1 k) with zener D3 | most likely the receive line from the PC UNIT. PA6 is no USART RX pin: the stock firmware presumably decodes it with a timer; here TIM3_CH1 captures its edges (`BOARD_UART_RX_TIMER`) | `BOARD_UART_RX` |
| 12 | PA1 (USART2_RTS_DE_CK, TIM2_CH2, ADC_IN1) | R9 (~0 ohm), PC UNIT side | unknown (driver enable? input?) | not configured |
| 11 | PA0 (USART2_CTS, WKUP1, ADC_IN0) | R17 + R12, a 2-resistor network, PC UNIT side | unknown (wake-up, presence?) | not configured |
| 38 | PD0 (TIM16_CH1 AF2) | IC3 (LM339) pin 1 = OUT2 | lap sensor | `BOARD_SENSOR_A` (A/B: assumption) |
| 39 | PD1 (TIM17_CH1 AF2) | IC3 pin 2 = OUT1 | lap sensor | `BOARD_SENSOR_B` |
| - | - | IC3 pins 13, 14 (OUT4, OUT3) | reach no MCU pad: unused | - |
| 21 | PB2 (ADC_IN10) | ~0 ohm to one end of R30 (100 ohm, "101"), whose other end is on the hot side of the shunt R49 (R025, 0.02 ohm to ground); R28 (1 k) on the same pad-21 node | current sense, no amplifier. The ohm readings around the shunt are ambiguous: **assumption, to verify** (powered voltage test) | `BOARD_SHUNT_ADC_CH 10`, `BOARD_SHUNT_MA_PER_LSB 35.45` (computed: (3300 mV / 4096) / (0.025 ohm x 1000 / 1100); verify with a known load) |
| 22 | PB10 (ADC_IN11) | R34 | voltage sense, separate from pad 21: the rails after the switch or the supply before it, unknown. **Assumption, to verify** | `BOARD_RAIL_SENSE_ADC_CH 11` |
| 23 | PB11 (ADC_IN15) | socket T-A, R6 | wired throttle T-A | comment only: the car address of a socket is unknown |
| 16 | PA5 (ADC_IN5) | socket B-A, R10 | wired throttle B-A | comment only |
| 30 | PC6 (TIM3_CH1 AF1, TIM2_CH3 AF2) | socket T-A, R13 (1 k, "102"); contact 1 has a 1 k pull-up to contact 3 (~4.4 V) | data line, contact 1 | `BOARD_CTRL_DATA_A` (A: assumption, the socket of the Pico bot interface); `BOARD_CTRL_DATA_PULL 0` (over 4 V the internal pulls must be off) |
| 20 | PB1 | D6 reaches **no** MCU pad (it sits by T12: 1.68 k to R41's left end, beeps with R48's right end) | **not** the track power gate | `BOARD_TRACK_POWER` stays `BOARD_TODO` |
| 26 | PB14 | - | still unknown | - |

Read over SWD the same week (read-only, 2026-12-05, `~/Desktop/cu-hw8/dumps/20261205-202311/openocd.log`):
`DBGMCU_IDCODE = 0x10016466` (DEV_ID 0x466, REV_ID 0x1001); `FLASH_OPTR = 0xFFFFFFBB`: RDP 0xBB =
level 1, every other bit 1 (boot from flash, software watchdogs, RAM parity check off, nRST_SHDW = 1,
NRST_MODE = 11). With RDP 1 the first SWD flash erases the stock 8339 for good.

Since the two analog lines are not settled, both are scanned, both go to the host (`?` status bytes
15-16, one nibble per status, `app/protocol.c`) and either signature cuts the rails: current over the
limit, or the voltage under half its level, or under a floor, for 10 ms (`drivers/track.c`).

Timers: the rails run on TIM1 (PA8's timer; the pin is driven as a GPIO), TIM3_CH1 captures the
receive line on PA6, so PC6 (also TIM3_CH1) stays an EXTI input; TIM2 is the 1 us clock and the
receiver timeout, TIM14 the burst, TIM16 the speaker; the lap sensors PD0/PD1 are EXTI inputs, which
leaves TIM16_CH1/TIM17_CH1 free for a capture version later (TIM17 is unused, the speaker can move).

**Still unknown**: the track power gate (pin and polarity); what PA8 high does to the rails
(`BOARD_RAIL_IDLE_HIGH`); which ADC line is the current; the shunt calibration on a known load; the
roles of PA1 and PA0; the receive line's idle level; sensor A/B order; which car address each socket
drives and what an empty socket reads; sockets T-B and B-B; data line B; the lane buttons; lamps L1, L4,
L5 (PB14?); the key order; lap counter detect and start pulse.

## 1. The two faces

**IMG_3229 shows the other face of the same PCB, not a separate front-panel board.** Evidence:
- JP1's three plated holes are the three gold oval pads next to the silk "G2412 1 2 4 8"
  (`pins2/05`, left half). That silk is a date/revision mark; there are no solder straps.
- The big round hole near IC2 is there, with the yellow/blue sensor wires passing through it.
- The three via groups of the component side reappear mirrored with the same counts
  (`pins2/04`, `pins2/05`): 11 + 11 vias (one isolated, one row split 5 | 6), 5 + 4, 5 + 4 + 1.
- Same outline and mounting holes; the top face carries only through-hole parts: tact switches
  SW1.1 to SW8.2, two slide switches, LED1 to LED5 on long leads, R1 (power resistor), C3/C4, the
  four modular jacks (controller sockets). Its copper is a ground pour plus short jumpers.

So the board is two-layer and **every signal runs on the component side**, except three small
jumper fields on the top face. Top-face views are mirrored left-right; up/down is kept (power end
at the top, as on IMG_3219).

| Field | Component side | Top face (jumpers read on video frames, 38.1 s) | Image |
|---|---|---|---|
| **J1** | two diagonal via rows above IC2/D4: VA (11 vias, from IC1) and VB (11, to the top strip) | reorders the 11 lines of the upper bus | `pins2/04` |
| **J2** | two via columns right of IC1's top-right corner: VL (4) and VR (5) | straight bars VR1-VL1, VR2-VL2, VR4-VL3, VR5-VL4; VR3 (wide 3.3 V trace) goes to a gold-ring via | `pins2/05` left |
| **J3** | two via columns where the bundle enters the lower strip: L (5) and R (4) + 1 + a pair | bars L1-R1, L2-R2, L3-single via, L4-R3, L5-R4; PA6's via pair | `pins2/05` right, `pins2/10` |

Block layout, component side (silk "BB086C BOT"), top to bottom (`pins2/01`):
power input D8 (SK56C), shunt R49 (R025) and the TRACK-/TRACK+ wires; sockets T-A and T-B (2 x 3
pads each); rail driver (T12, T16, R40, R41, R34, R35, R28, D5, D6); T8 lamp stage; J1; IC2 (3.3 V),
IC4 (5 V), D4, T18; the big hole; R4/T5 lamp stage; IC3 (LM339) with the two blue/yellow sensor
pairs and the speaker pair; IC1 with JP1, X1, NRST; J2; R5/T3 lamp stage; J3; lower strip with
sockets B-A and B-B, the burst stage (T10, T13, T14, R51, R52), T9 lamp stage, the PC UNIT socket
(8 pads) with T19, T20, T4, R12, R17, R56, D3. The left wing carries the key pads.

IC1 pads were numbered on IMG_3219 (`pins2/03`): ST logo upright, dot bottom-left, pins 1-12 left
to right along the bottom. The silk pads confirm the count: "PA11" = pin 33, "PB15" = pin 27,
"NRST" = pin 10.

## 2. Signal -> pin -> board.h knob

"V339" = what the hardware 5 firmware does (`v339-physical.md`). Pin = LQFP48 number.

### 2.1 Traced

| Signal | Pin | board.h | Level | Evidence | Polarity seen |
|---|---|---|---|---|---|
| Speaker | **19 PB0** (TIM3_CH3 AF1) | `BOARD_SPEAKER` | traced end to end | IMG_3219: pad 19 -> through the "I" of the silk "IC1" -> R16 (3.3 k) -> T7 base; T7 -> R39 (470) -> speaker pads (`pins2/07`, photo 5f07fd71) | NPN low-side stage: pin high = current in the speaker, idle low |
| Lamp at R18 (LED3 by position) | **25 PB13** | `BOARD_LAMP[2]` | traced end to end | pad 25 -> VL2 -> J2 bar -> VR2 -> R4 (3.3 k) -> T5 base; T5 -> R18 (1.5 k) -> lamp pads beside the big hole. Top face: "LED3" is the LED beside that hole | NPN stage: high = lit |
| Lamp at R24 (LED2 by position) | **48 PB9** | `BOARD_LAMP[1]` | traced end to end | pad 48 -> left of X1 -> diagonal -> L3 -> J3 -> single via -> R5 (3.3 k) -> T3 base; T3 -> R24 (1.5 k) -> lamp pads by C33 (`pins2/10`, IMG_3220) | high = lit |
| Rail drive | **28 PA8** (TIM1_CH1 AF2) | `BOARD_RAIL_DATA` | **measured** (R41) | pad 28 -> upper bus (5th trace) -> VA5 -> J1 (second arch) -> VB8 -> node N1 = R35 (2.7 k) + D6 + R41 (3.3 k) -> T12 base (`pins2/04`, `pins2/08`). Weak hop: the J1 jumper. PA8 is the only TIM1 main output of the four lines that reach the driver | high turns T12 (NPN) on. What T12 does to the rails is **not traced** (power stage) |
| Second driver line | **Wrong (measured 2026-12-12): D6 reaches no MCU pad.** 20 PB1 (TIM3_CH4 AF1, TIM14_CH1 AF0, ADC_IN9) | ~~`BOARD_TRACK_POWER` ?~~ | wiring: traced + pin constraint; role: guess | pad 20 -> upper bus -> VA10 -> J1 -> VB9 -> lower pad of D6; D6's other pad is on N1 | a diode between this pin and N1: with the cathode on the pin, pin low holds T12 off (diode AND). Diode direction not readable |
| 38 kHz sync burst | **8 PF0** (TIM14_CH1 AF2) | `BOARD_CTRL_SYNC` | **measured** (R37) | pad 8 -> around C9 -> **under the body of R57** -> L1 -> J3 -> R1 -> top pad of R37 (3.3 k), next to T10 (`pins2/06`, `pins2/10`, `pins2/11`). Not followed from R37 to the transistor | 3.3 k into a base: idle low expected, as V339 |
| NRST | 10 | - | traced end to end | pad 10 -> NRST pad; R57 (10 k) from the pad to the C9/3.3 V node | - |
| SWD | 35 PA13, 36 PA14 | - | traced end to end (and Charles's continuity) | JP1: end pad nearest IC1 = PA13, middle = GND, far end = PA14 | - |
| Test pads | 33 PA11, 27 PB15 | - | traced end to end | each trace ends on its silk pad, nothing else | - |

### 2.2 Constraint only

| Signal | Pin(s) | board.h | Why |
|---|---|---|---|
| UART to the PC UNIT socket | **Stock 8339 over SWD (2026-12-13): RX = 14 PA3 (USART2_RX, pull-up), TX = 13 PA2 open-drain; PA6/PA7 are TIM3 captures, role unknown.** Before: TX 13 PA2 (USART2, AF1) measured; 14 PA3 has no trace; receive most likely 17 PA6 (TIM3_CH1 capture) | `BOARD_UART_INDEX 2`, `_TX`, `_RX`, `_AF 1`, `_RX_TIMER 1`, `_RX_AF 1` | Was: TX 13 PA2, RX 14 PA3. Four traces stay together down the left edge into the lower strip (socket B-B, PC UNIT): pad 12, T2, T1, pad 13. T1 and T2 come out from **under IC1** at its bottom-right corner; the only pads there without an outer trace are 14 (PA3) and 11 (PA0), and each comes out on its own side (`pins2/07`). PA2/PA3 is the one USART pair of that bundle. Not followed to T19/T20 |
| Lap sensor A, B | **38 PD0 (TIM16_CH1 AF2), 39 PD1 (TIM17_CH1 AF2)**, measured 2026-12-12: OUT2 -> PD0, OUT1 -> PD1 | `BOARD_SENSOR_A`, `_B` | IC3 pins 1 and 2 (LM339 outputs) -> two traces -> VR4, VR5 -> J2 bars -> VL3, VL4 -> **under IC1** at its top-right corner (`pins2/05`, `pins2/09`). Pads with no outer trace: 9, 11, 14, 38, 39; 11 and 14 are taken above. PD0/PD1 are two timer capture channels on plain FT pins. Which output is which lane: unknown |
| Throttle, sockets T-A / T-B | **24 PB12 (ADC_IN16), 23 PB11 (ADC_IN15)**; measured 2026-12-12: T-A = 23 PB11 | `BOARD_CTRL_ADC_CH` | The five lines that J1 sends to the top strip are PB12, PB11, PC7, PC6, PA9; only these two have an ADC. Which socket is which: unknown |
| Button / data, sockets T-A / T-B | among **31 PC7, 30 PC6, 29 PA9**; measured 2026-12-12: T-A data (contact 1) = 30 PC6 | `BOARD_CTRL_BUTTON`, `BOARD_CTRL_DATA_*` | the three digital lines of that group; one may be the T6 lamp instead |
| Rail / supply / shunt senses | **22 PB10 (ADC_IN11), 21 PB2 (ADC_IN10)**. **Corrected 2026-12-12:** 21 = current (on R30 to the shunt), 22 = voltage via R34 (assumption, to verify); R28 is on pad 21's node, not under R34 | `BOARD_RAIL_SENSE_ADC_CH 11`, `BOARD_SHUNT_ADC_CH 10` | J1 sends four lines to the driver area: PA8, PB1 (above) and these two ADC pins. VB7 (PB10) passes D5 toward the divider R34 (3.9 k) / R28 (1 k) with C37; VB6 (PB2) goes straight up. Which measures what: unknown |
| Throttle, socket B-A | one of **15 PA4, 16 PA5, 18 PA7** (ADC_IN4/5/7); measured 2026-12-12: 16 PA5 via R10 | `BOARD_CTRL_ADC_CH` | these three end on socket B-A's R10 (100 k) / C28 / R19 (10 k) group (`pins2/11`); not separated |
| Throttle, socket B-B | **Wrong (measured 2026-12-12):** 11 PA0 and 12 PA1 go to the PC UNIT side. B-B: not found | `BOARD_CTRL_ADC_CH` | they run past socket B-A to the B-B / PC UNIT end with the UART pair |
| Front panel: 6 keys + 2 slide-switch contacts | **34 PA12, 37 PA15, 40 PD2, 41 PD3, 42 PB3, 43 PB4, 44 PB5, 45 PB6** | `BOARD_KEYS_MATRIX 0`, `BOARD_BTN_*`, `BOARD_SW_FUEL*` | exactly eight lines leave IC1 toward the key pads (`pins2/12`). Each key has two footprints (SWn.1, SWn.2) on one net, the other pad in a pour: one pin per key, no matrix. Key numbers on the silk are V339's codes: SW1, SW2, SW5, SW6, SW7, SW8. Which pin is which key: not traced. PB4/PB5 go to the far column (SW5 to SW8); PB6 ends near SW1.1; PD3/PB3, PA15/PD2 and PA12 run up toward SW2 and the slide switches |

### 2.3 Guess

| Signal | Candidate | board.h | Note |
|---|---|---|---|
| Track power gate | **Wrong (measured 2026-12-12):** not 20 PB1 through D6, D6 reaches no MCU pad | `BOARD_TRACK_POWER` | not found; or PA8 does both, as V339's single pin |
| Lamp at T9 / R33 (lower strip, LED1 by position) | 1 PC13 -> left of X1 -> L2 -> J3 -> R2 -> R32 (3.3 k) | `BOARD_LAMP[0]` | traced to R32's top pad; R32 -> T9 base assumed (T9 has no 3.3 k of its own). The start of this trace at the chip corner is in shadow: pad 1 rather than pad 2 because pad 2 goes to X1 |
| Lamps at T8 / R42 (LED4) and T6 / R29 (LED5) | 26 PB14 and 32 PA10 | `BOARD_LAMP[3]`, `[4]` | J1 sends these two around R1's pad; one ends on R25 (3.3 k, T8 base), the other goes on up |
| Lane button / data, sockets B-A, B-B | 46 PB7 (-> R26, 1 k), 47 PB8 (-> R31, 0 ohm), 17 PA6 (via pair), the rest of PA4/PA5/PA7, PA0/PA1 | `BOARD_CTRL_BUTTON`, `BOARD_CTRL_DATA_*` | PB7/PB8 traced to the resistor's top pad only |
| Lap counter detect, start pulse | among PA6, PB7, PB8 and the PC UNIT transistors T4/T19/T20 | `BOARD_LAP_COUNTER`, `BOARD_START_PULSE` | not found |

**Count** (images only, before section 0). board.h asks for 35 signals (2 UART, rail data, track power, 2 senses, 4 throttles,
4 lane buttons, 2 data lines, burst, 2 sensors, 5 lamps, 6 keys, 2 fuel contacts, speaker, lap
counter detect, start pulse): **3 traced end to end** (speaker, two lamps), **2 traced + pin
constraint** (rail drive, burst), **18 constraint only** (2 UART, 2 sensors, 4 throttles, 2 senses,
the 8 panel lines as a set), **12 guess** (track-power gate, 3 lamps, 4 buttons, 2 data, lap counter,
start pulse). Inside the "constraint only" sets, which throttle is which socket and which line is
which key is still open. Infrastructure traced end to end: NRST, SWD, the two test pads, X1.

## 3. IC1 pins 1 to 48: what was seen

"Up" = toward the power end, "down" = toward the PC UNIT end, as on IMG_3219. A = VA via of J1
(A1 nearest the board edge), B = VB via. The J1 column is the top-face jumper as read (section 4.1).

| Pin | Name | Seen on the board | Role |
|---|---|---|---|
| 1 | PC13 | leaves left at the bottom-left corner (in shadow), runs down the left of X1, diagonal to L2 -> R2 -> R32 (3.3 k) top pad | lamp at T9? (guess) |
| 2 | PC14-OSC32_IN | S-shaped trace to the left, under C6, to X1 | **crystal X1** |
| 3 | PC15-OSC32_OUT | curve to C6's right terminal and X1 | **crystal X1** |
| 4 to 7 | VBAT, VREF+, VDD, VSS | short traces to C7/C8 (which pad on which capacitor end not separated) | supply, ground |
| 8 | PF0-OSC_IN | around C9, under R57's body, L1 -> R1 -> R37 (3.3 k) top pad | sync burst (TIM14_CH1); **measured** (R37) |
| 9 | PF1-OSC_OUT | **no trace** leaves the pad | unused, or under the chip |
| 10 | PF2-NRST | NRST pad, R57 10 k to 3.3 V | reset |
| 11 | PA0 | **no outer trace**; T2 comes out from under the chip beside pad 12 | **Measured:** R17 + R12, PC UNIT side; role unknown (not a throttle) |
| 12 | PA1 | lower bundle, first trace, continues past socket B-A down the left edge | **Measured:** R9, PC UNIT side; role unknown (not a throttle) |
| 13 | PA2 | lower bundle, 4th trace, same route | UART TX (USART2); **measured** (R56) |
| 14 | PA3 | **no outer trace**; T1 comes out from under the chip beside pad 13 | **Wrong:** no trace at all (measured); unused |
| 15 | PA4 | lower bundle -> socket B-A (R10 / C28 / R19 group) | socket B-A |
| 16 | PA5 | idem | socket B-A throttle, **measured** (R10) |
| 17 | PA6 | lower bundle -> via (ends there) -> top-face link -> second via 3 mm lower | **Measured:** R15 (1 k) + zener D3, PC UNIT side: most likely the receive line |
| 18 | PA7 | lower bundle, outermost -> socket B-A group | socket B-A |
| 19 | PB0 | R16 -> T7 -> R39 -> speaker | **speaker** |
| 20 | PB1 | up, between VL and VR -> A10 -> J1 -> B9 -> D6 | **Wrong:** D6 reaches no MCU pad (measured); role unknown |
| 21 | PB2 | up -> A9 -> J1 -> B6 -> straight up | current sense: R30 to the shunt, R28 on the node (**measured**; assumption) |
| 22 | PB10 | up -> A8 -> J1 -> B7 -> past D5 to R28/C37/R34 | voltage sense via R34 (**measured**; assumption); R28 is on pad 21, not here |
| 23 | PB11 | up -> A7 -> J1 -> B3 (jumper not clear) -> top strip | throttle T-A, **measured** (R6) |
| 24 | PB12 | up -> A6 -> J1 -> B1 (jumper not clear) -> top strip | throttle T-A/T-B |
| 25 | PB13 | VL2 -> VR2 -> R4 -> T5 -> R18 -> lamp | **lamp (LED3)** |
| 26 | PB14 | VL1 -> VR1 -> joins the upper bus as A11 -> J1 -> B10 -> around R1's pad | lamp T8 or T6? |
| 27 | PB15 | "PB15" pad only | test pad |
| 28 | PA8 | upper bus -> A5 -> J1 -> B8 -> N1 (R35, D6, R41) | **rail drive**, **measured** (R41) |
| 29 | PA9 | upper bus -> A4 -> J1 -> B5 -> top strip | socket T-A/T-B, digital |
| 30 | PC6 | upper bus -> A3 -> J1 -> B4 -> top strip | socket T-A data (contact 1), **measured** (R13) |
| 31 | PC7 | upper bus -> A2 -> J1 -> B2 -> top strip | idem |
| 32 | PA10 | upper bus, outermost -> A1 -> J1 outer loop -> B11 -> around R1's pad | lamp T8 or T6? |
| 33 | PA11 | "PA11" pad only | test pad |
| 34 | PA12 | left, then up-left past JP1 | panel |
| 35 | PA13 | JP1 | SWDIO |
| 36 | PA14 | JP1 | SWCLK |
| 37 | PA15 | left, then up | panel |
| 38 | PD0 | **no outer trace** | lap sensor, **measured** (IC3 OUT2) |
| 39 | PD1 | **no outer trace** | lap sensor, **measured** (IC3 OUT1) |
| 40 | PD2 | left, then up | panel |
| 41 | PD3 | left, then up between the pad columns | panel |
| 42 | PB3 | idem | panel |
| 43 | PB4 | left and down-left, far column | panel (SW5 to SW8 side) |
| 44 | PB5 | idem | panel (SW5 to SW8 side) |
| 45 | PB6 | left along the lower row of pads | panel (near SW1.1) |
| 46 | PB7 | down the left of X1 -> L5 -> R4 -> R26 (1 k) top pad | socket B-A line? |
| 47 | PB8 | idem -> L4 -> R3 -> R31 (0 ohm) top pad | socket / PC UNIT line? |
| 48 | PB9 | idem -> L3 -> single via -> R5 -> T3 -> R24 -> lamp | **lamp (LED2)** |

All 46 signal pads are accounted for: 41 leave on visible copper, 5 do not (9, 11, 14, 38, 39), and
four traces go under the chip (T1, T2 at the bottom-right corner, VL3, VL4 at the top-right corner).

## 4. Circuits and what they say about polarity

### 4.1 J1, the only uncertain jumper field

The upper bus has 11 traces. At the VA row, left to right on IMG_3219: pins 32, 31, 30, 29, 28, 24,
23, 22, 21, 20, 26 (A1 to A11). On the top face (`pins2/04`, a stack of 25 video frames):

| VB via | From | Pin | Jumper | Sure? |
|---|---|---|---|---|
| B11 | A1 | 32 PA10 | outer loop around the whole field | yes |
| B10 | A11 | 26 PB14 | short link at the low end | yes |
| B9 | A10 | 20 PB1 | short link at the low end | fairly |
| B8 | A5 | 28 PA8 | outer arch around B6 | fairly |
| B7 | A8 | 22 PB10 | inner arch around B6 | fairly |
| B6 | A9 | 21 PB2 | straight down from B6 | yes |
| B5 | A4 | 29 PA9 | straight bar | yes |
| B4 | A3 | 30 PC6 | straight bar | yes |
| B3 | A7 | 23 PB11 | by elimination: no bar seen at B3 | **no** |
| B2 | A2 | 31 PC7 | bar with an elbow | yes |
| B1 | A6 | 24 PB12 | around the right side of the field | **no** |

One line too many was counted on the low-left side of the field (seven for six vias), so one of
the "fairly" rows may be wrong. The grouping is firmer than the rows: B1-B5 run to the top strip,
B6-B9 to the driver area, B10/B11 around R1's pad to the T8 stage, and the ADC-capable pins fall
where analog inputs are needed (two in the socket group, two in the driver group, none in the lamp
group). Step 4 of the bip sheet bypasses J1 entirely.

### 4.2 Lamps

Five identical stages: pin -> 3.3 k -> NPN (marked 1P, MMBT2222A) base; collector -> 1.5 k -> a
pair of oval pads for the LED leads. T5 (R4, R18), T3 (R5, R24), T9 (R33), T8 (R25, R42), T6 (R29).
**High = lit** for all five (NPN low side). LED numbers by position along the board: T9 lowest
(LED1), T3 (LED2), T5 by the big hole (LED3, read on the top-face silk), T8 (LED4), T6 (LED5).
Only LED2 and LED3 were read on the silk; check the order once by lighting one lamp.

### 4.3 Rail driver

Three traces arrive from J1 (`pins2/08`): VB8 ends on node N1, where R35 (2.7 k), D6 and R41
(3.3 k) meet; R41 feeds T12's base. VB9 ends on D6's other pad. VB7 goes on past D5. R35's other
end goes to the single pad (collector) of the SOT-23 beside R40 (3.3 k, T16 by its position). The
power stage itself (what T12 and T16 switch, the MOSFETs near D8) is outside the sharp images.
So: one timer pin drives T12 through 3.3 k (active high at the base), and a second pin can act on
the same node through a diode. **Wrong (measured 2026-12-12):** D6 reaches no MCU pad, so PB1 does
not act on N1; the track power control pin is unknown. **Rail level versus pin level is not known.** V339 says "pin high =
rails powered"; measure before trusting `BOARD_TRACK_POWER_ACTIVE_HIGH` and `BOARD_RAIL_IDLE_HIGH`.
Sense divider beside it: R34 (3.9 k) on top of R28 (1 k) in parallel with C37, ratio 1/4.9 if
R28 is the ground leg (14.8 V -> 3.0 V), D5 as clamp. **Corrected 2026-12-12:** R28 is on pad 21's
node with R30 (current sense), so this 1/4.9 divider does not hold; the ratio on R34 (pad 22) is unknown.

### 4.4 Lap sensor front end (IC3 = LM339)

`pins2/09`. Dot = pin 1. Pins 1 and 2 (OUT2, OUT1) leave the dot corner as a pair of traces to VR5
and VR4 (which is which: not resolved). Measured 2026-12-12: OUT2 (pin 1) -> pad 38 PD0, OUT1
(pin 2) -> pad 39 PD1; OUT3/OUT4 reach no MCU pad. Pin 3 = VCC, pin 12 = GND, C36 across. R21 (10 k) and R22
(1.8 k) sit at the pin 7 / pin 8 end: the threshold, 0.153 x VCC = 0.76 V on 5 V. Comparators 3
and 4 (pins 8 to 14) show only stubs: unused. The four big pads take the two blue/yellow pairs
from the track's IR sensor; **R36 and R43 (1 k) are on those pads**, from a small supply island
with its own via: they are the sensors' load resistors, on the 5 V that Charles measured there.

- **Output pull-ups.** No resistor sits on the two output traces between IC3 and VR4/VR5, and the
  top face has no parts. So the open-collector outputs are pulled up either by IC1's internal
  pull-ups (3.3 V) or by a part on the hidden section under IC1 (unlikely). Step 2 measures it.
- **If they are pulled to 5 V**, the pins must be 5 V tolerant with their internal pulls off
  (DS12992 Table 18 notes 2 and 3). Candidates: PD0 and PD1 are plain FT: fine. PF1 is FT: fine.
  PA0 (FT_a) and PA3 (FT_ea) are tolerant as digital inputs only, not with the ADC switch closed.
  Every candidate passes, so 5 V does not narrow the choice.
- **Edge.** With the sensor line idling high (1 k to 5 V) and pulled down by the IR pulse, and the
  threshold on the + input, the output is released (high) during a pulse and low at rest: rising
  edges, idle low, as V339 (`BOARD_SENSOR_EDGE_FALLING 0`). The inputs were not traced, so this is
  the expected reading, not a seen one. An input with no pull-up at all would then read low forever:
  enable the internal pull-ups.

### 4.5 Sockets, burst, PC UNIT

Four sockets (modular jacks), each a 2 x 3 pad group with 100 k, 10 k, 1 k and two capacitors:
T-A (R6, R13), T-B (R7, R14), B-A (R10, R19, R26), B-B (R11, R20, R27, R8, R15). Burst stage:
T10 (NPN), T13 and T14 (marked 2F, PNP), R46/R47 (4.7 k), R51/R52 (330 ohm, one per output),
R45 (0 ohm); its input is R37 or R32 (3.3 k), reached by PF0 and PC13. PC UNIT socket: 8 pads,
T19, T20, T4 with R56, R17, R12 (4.7 k) and D3: level shifting, not traced. Measured 2026-12-12:
R56 -> PA2 (TX), R15 (1 k) + D3 -> PA6 (receive, most likely), R9 -> PA1, R17 + R12 -> PA0.

### 4.6 Front panel

Top face (`pins2/12`, right): SW1.1, SW1.2, SW2.1, SW2.2 and two large slide switches in one column;
SW5.1 to SW8.2 in the column by the board edge. Component side: each key's two footprints share
one net to IC1 and the other pads sit in a pour. That is **one pin per key, active low if the pour
is ground** (pull-ups internal: no resistor network is fitted). Eight lines for six keys and the
slide switch contacts.

### 4.7 Clock: X1 is not on the HSE pins

X1 (marked 16.000) and its capacitors C5/C6 connect to **pads 2 and 3 (PC14/PC15)**. Pad 8 (PF0)
carries the burst signal and pad 9 (PF1) has no trace (`pins2/06`). On the LQFP48 the HSE
oscillator is on PF0/PF1 only (DS12992 Table 12), so **this crystal cannot be the HSE source**.
`board.h` says "crystal X1 16 MHz on PF0/PF1" and sets `HSE_HZ`: a firmware that waits for HSERDY
will hang. Use HSI16 (PLL to 64 MHz) until step 1 of the bip sheet says otherwise. Why a 16 MHz
part sits on the 32 kHz pins is not explained by the images.

### 4.8 Power

IC2 (1117-3.3) feeds VR3's wide trace and, through C9/C10, IC1. IC4 = 1117-5.0. T2 with R2 (3.3 k)
beside IC2 and T18 with R38 (3.3 k) / R47 (4.7 k) beside D4 were not traced: one of them may be
V339's "PC1 high at boot" (power hold). R1, the power resistor on the top face, has one lead on
the octagonal pad next to J1.

## 5. Feuille de bips (FR) : seulement ce qui reste flou, environ 27 min

Faite le 2026-12-12 : résultats en section 0 (et `~/Desktop/cu-hw8/bipbip/RESULTATS.md`).

**Préparation.** CU débranchée (alimentation, piste, manettes). Multimètre en continuité, pointe
fine. Numéros de broches d'IC1 : photo `pins2/03` (point en bas à gauche ; rangée du bas 1→12 de
gauche à droite, colonne droite 13→24 de bas en haut, rangée du haut 25→36 de droite à gauche,
colonne gauche 37→48 de haut en bas). « Balayer » = glisser la pointe le long des pattes, puis
revenir sur celle qui bipe. Le bip ne traverse pas une résistance : pour une prise ou une
résistance, passer en ohmmètre.

| # | Min | Point sur la carte | Côté IC1 | Attendu → à noter |
|---|---|---|---|---|
| 1 | 2 | Quartz X1 : sa pastille côté C6, puis sa pastille côté C5 | 1, 2, 3, puis 8, 9 | Bip sur **2 et 3** (la 1 part vers R32), rien sur 8 et 9 → pas de HSE, firmware sur HSI16. Si 8/9 bipent, tout le § 4.7 tombe |
| 2 | 3 | IC3 patte 1 puis patte 2 (les deux pattes du coin marqué par le point, `pins2/09`) | balayer 38, 39, puis 9, 11, 14 | Capteurs A et B : **38 et 39** attendus. Noter quelle patte va où. Puis ohmmètre : IC3 patte 1 ↔ IC2 patte 2 (3,3 V) et ↔ IC4 patte 2 (5 V) : une valeur de 1 à 10 kΩ = tirage externe, rien = tirage interne d'IC1. IC3 patte 3 ↔ IC4 patte 2 : bip = LM339 alimenté en 5 V |
| 3 | 2 | Zone PC UNIT : pastilles de R56, R17, R12, pattes de T19, T20, T4 (`pins2/01`) | 13, puis 14, puis 11 | UART : 13 = TX et 14 = RX attendus (l'un arrive sur une base, l'autre sur un collecteur). Noter aussi où va 11 |
| 4 | 4 | Pilote des rails (`pins2/08`) : R41, pastille côté R35 ; D6, pastille du bas ; R40, ses deux pastilles ; nœud R28/C37 côté R34 ; R30 (100 Ω près de TRACK-) | 28 ; 20 ; balayer 20-32 ; 22 puis 21 ; 21 puis 22 | **28** sur R41 et **20** sur D6 attendus (cela contourne les cavaliers J1). Noter la broche de R40, celle du diviseur (mesure rail) et celle de R30 (shunt) |
| 5 | 3 | Feux : R25, pastille opposée à T8 ; la 3,3 kΩ près de C25 (base de T6) ; R32 et R37, pastille du bas ↔ base de T9 et base de T10 ; R32 pastille du haut | 26 puis 32 ; 32, 26, puis 29-31 ; — ; 1 puis 2 | Feu 4 et feu 5 ; laquelle de R32/R37 commande le feu du bas (T9) et laquelle la salve (T10) ; **1** attendu sur R32 |
| 6 | 4 | Prises du haut T-A puis T-B, repérées avec le câble Pico (blanc 1, noir 2, rouge 3, vert 4, jaune 5, bleu 6), câble retiré, ohmmètre | contact 5 : 24, 23 ; contacts 4 et 1 : 29, 30, 31 | Manette, bouton, data de chaque prise (noter la valeur lue en série) |
| 7 | 4 | Prises du bas B-A puis B-B, même méthode | contact 5 : 15, 16, 18, puis 11, 12 ; contacts 4 et 1 : 46 (à travers R26, 1 kΩ), 47 (R31), 17, et le reste | Idem |
| 8 | 3 | Touches SW1, SW2, SW5, SW6, SW7, SW8 : une pastille de chaque (l'autre doit biper avec la masse = trou du milieu de JP1) ; puis les contacts de l'inverseur essence | balayer 34, 37, 40-45 | Une broche par touche ; les deux broches restantes = inverseur |
| 9 | 2 | Prise PC UNIT : les pastilles non prises par l'UART ; T4 | 17, 46, 47 | Détection compte-tours, impulsion de départ |

**Ensuite, à l'analyseur logique ou à l'oscilloscope, firmware Carrera en marche** (le bip ne
donne pas les polarités) : niveau des rails quand la broche 28 est haute, rôle de la broche 20 ;
niveau de repos des sorties d'IC3 ; niveau de repos de la salve sur PF0 ; un feu allumé = niveau
haut (attendu) et ordre des feux.

**À remplir**

| Signal | Broche | Signal | Broche |
|---|---|---|---|
| X1 (2/3 ou 8/9) | | Capteur A / B | / |
| UART TX / RX | / | Tirage sorties IC3 (3,3 V / 5 V / interne) | |
| R41 / D6 / R40 | / / | Diviseur rail / R30 shunt | / |
| Feux 1 … 5 | | Salve (R32 ou R37) | |
| Manettes T-A, T-B, B-A, B-B | | Boutons T-A, T-B, B-A, B-B | |
| Data (contact 1) | | Touches 1, 2, 5, 6, 7, 8 | |
| Inverseur essence (2 contacts) | / | Compte-tours / départ | / |

## 6. Proposed board.h block (text only, nothing edited)

Superseded by `include/board.h` (2026-12-12). Lines contradicted by section 0 are corrected below
and marked.

```c
/* hw8-pins.md, 2026-12-06. Read on photos, nothing measured. Level after each value. */
/* HSE_HZ: X1 is on PC14/PC15 (pins 2/3), not PF0/PF1: no HSE. Run HSI16 -> PLL 64 MHz.   traced end to end */

#define BOARD_UART_INDEX 2                       /* constraint only: USART2 */
#define BOARD_UART_TX BOARD_PIN(A, 2)            /* constraint only: pin 13 */
#define BOARD_UART_RX BOARD_PIN(A, 6)            /* corrected 2026-12-12: pin 14 has no trace; pin 17 (R15/D3), TIM3_CH1 capture */
#define BOARD_UART_AF 1                          /* DS12992 Table 13: USART2 on PA2/PA3 = AF1 */

#define BOARD_RAIL_DATA BOARD_PIN(A, 8)          /* traced + pin constraint: pin 28, TIM1_CH1 = AF2 */
#define BOARD_RAIL_IDLE_HIGH 1                   /* not seen: V339 value, measure */
#define BOARD_TRACK_POWER BOARD_TODO              /* corrected 2026-12-12: D6 reaches no MCU pad, PB1 excluded */
#define BOARD_TRACK_POWER_ACTIVE_HIGH 1          /* not seen: measure */
#define BOARD_RAIL_SENSE_ADC_CH 11               /* measured 2026-12-12: PB10 pin 22 via R34 (assumption, to verify) */
#define BOARD_SHUNT_ADC_CH 10                    /* measured 2026-12-12: PB2 pin 21 on R30 to the shunt (assumption) */

#define BOARD_CTRL_ADC_CH { BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO }
        /* corrected 2026-12-12: T-A = IN15 (PB11), B-A = IN5 (PA5) measured; B-B is not IN0/IN1 (PC UNIT
         * side); left TODO while the car address of each socket is unknown */
#define BOARD_CTRL_BUTTON { BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO }
        /* guess: top among PC7, PC6, PA9; bottom among PB7, PB8, PA6 and the rest of PA4/PA5/PA7 */
#define BOARD_CTRL_DATA_A BOARD_PIN(C, 6)        /* measured 2026-12-12: socket T-A contact 1, R13 */
#define BOARD_CTRL_DATA_B BOARD_TODO             /* guess: same candidates */
#define BOARD_CTRL_SYNC BOARD_PIN(F, 0)          /* traced + pin constraint: pin 8, TIM14_CH1 = AF2 */
#define BOARD_CTRL_SYNC_IDLE_HIGH 0              /* expected (3.3 k into an NPN base), not seen */

#define BOARD_SENSOR_A BOARD_PIN(D, 0)           /* constraint only: pin 38, TIM16_CH1 = AF2 (A/B order unknown) */
#define BOARD_SENSOR_B BOARD_PIN(D, 1)           /* constraint only: pin 39, TIM17_CH1 = AF2 */
#define BOARD_SENSOR_EDGE_FALLING 0              /* expected from the LM339 layout, not seen; needs the internal pull-up */

#define BOARD_LAMP { BOARD_PIN(C, 13), BOARD_PIN(B, 9), BOARD_PIN(B, 13), BOARD_PIN(B, 14), BOARD_PIN(A, 10) }
        /* L1 guess (pin 1 -> R32); L2 traced end to end (pin 48); L3 traced end to end (pin 25);
         * L4, L5 guess (pins 26 and 32, either order). L numbers by position on the board */
#define BOARD_LAMP_ACTIVE_HIGH 1                 /* seen: NPN low-side stage on every lamp */

#define BOARD_KEYS_MATRIX 0                      /* constraint only: 8 direct lines, no matrix */
        /* BOARD_BTN_PACE, _START, _SPEED, _BRAKE, _FUEL, _CODE, BOARD_SW_FUEL, BOARD_SW_FUEL_REAL:
         * the eight of PA12, PA15, PD2, PD3, PB3, PB4, PB5, PB6 (pins 34, 37, 40-45); order not traced */
#define BOARD_KEY_ACTIVE_LOW 1                   /* expected: other pad of each key in a pour, internal pull-ups */

#define BOARD_SPEAKER BOARD_PIN(B, 0)            /* traced end to end: pin 19, TIM3_CH3 = AF1, high = on */
#define BOARD_LAP_COUNTER BOARD_TODO             /* not found */
#define BOARD_START_PULSE BOARD_TODO             /* not found */
```

EXTI check for the inputs proposed: PD0 (line 0), PD1 (1), PC6 (6, data A) do not collide; the
receive line PA6 uses TIM3 capture, no EXTI line. The eight panel
lines use numbers 12, 15, 2, 3, 3 (PB3 with PD3), 4, 5, 6: **PD3 and PB3 share EXTI line 3**, so the
panel is polled (as V339 does), not interrupt driven. PA0 (line 0) collides with PD0 if both were
interrupt inputs: use timer capture for the sensors.

## 7. What changed against hw8-pins-guess.md, and the limits

- **Speaker is pin 19 (PB0), not pin 18.** Pad 18's trace turns down into the lower bundle; pad
  19's goes through the silk to R16. The "lap sensor A = PB0" of the old sheet falls with it.
- **Lap sensors are not on a visible pad**: both LM339 outputs dive under IC1.
- **X1 is on PC14/PC15**; PF0 is a signal.
- **No key matrix, no solder straps.**
- The other face is known now, so no via is a dead end any more, except under IC1.

Not traced, and why:
- Under IC1: four traces (to pads 11, 14 at one corner; from VL3, VL4 at the other). Rows marked
  "constraint only" for UART RX, PA0 and the two sensors rest on this.
- J1: two jumpers unclear, one count mismatch (section 4.1).
- Top strip beyond J1 (which line reaches which socket contact, T6), the power stage after
  T12/T16, the lower strip beyond the first resistor row, the PC UNIT level shifters, the key
  wing beyond IC1's first centimetres. The video resolution (about 30 px/mm) does not carry a
  0.2 mm trace through those areas, and the sharp photos do not cover them.
- Every polarity except "NPN stage, high = on" for lamps and speaker.

## 8. Images (`pins2/`)

| File | Shows |
|---|---|
| `01-component-side-overview.jpg` | whole component side (stitched from IMG_3228), blocks named |
| `02-top-face-overview.jpg` | top face (IMG_3229, 38.1 s): J1, J2, J3, JP1 pads, keys, LEDs |
| `03-ic1-pin-numbers.jpg` | IC1 on IMG_3219 with pin numbers; orange = pad with no outer trace |
| `04-top-j1-jumpers.jpg` | J1 on the top face (25 stacked frames, difference of Gaussians), vias named |
| `05-top-j2-j3-jumpers.jpg` | J2 and J3 on the top face |
| `06-x1-on-pins-2-3.jpg` | IC1 bottom row on IMG_3220: X1 to pads 2/3, PF0 trace, pad 9 empty |
| `07-corner-pa0-pa3.jpg` | IC1 bottom-right corner: pad 19 to the speaker, pads 11/14 empty, T1/T2 from under the chip |
| `08-rail-driver.jpg` | driver area (stacked frames at 13.0 s): N1, R35, D6, R41, T12, sense divider |
| `09-ic3-lm339.jpg` | IC3 with pin numbers, sensor pads, R36/R43, R21/R22 (photo a6bbe63a) |
| `10-lower-bundle-vias.jpg` | lower bundle and the L / R via columns on IMG_3220 |
| `11-socket-ba-resistor-row.jpg` | arrivals on R26, R31, R32, R37 |
| `12-panel-lines-and-keys.jpg` | the eight panel lines on IMG_3219; key names on the top face |

Sources: `/Users/charles/Downloads/IMG_3228.MOV`, `IMG_3229.MOV`; stills IMG_3219/IMG_3220; photos
250e04b3 (power area), 2f2ff406 (lower strip), 3f1c752b (key pads), 5f07fd71, a6bbe63a, 97a5e79e.
