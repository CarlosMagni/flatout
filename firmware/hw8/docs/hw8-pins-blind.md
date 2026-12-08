# hw8 (STM32G031C6T7, LQFP48) pin map — blind analysis

Independent of hw8-pins.md, hw8-netlist.json, hw8-pins-guess.md, hw8-schematic.html, docs/pins*/ and
scratchpad/work/ (none opened). Inputs: photos IMG_3219_up / IMG_3220_up (4284x5712), uploads
(250e04b3, 2f2ff406, 97a5e79e, 3f1c752b, a6bbe63a, 5f07fd71), video frames IMG_3228 (component side) and
IMG_3229 (panel side). Pin facts used: v339-physical.md §0, 2, 4-7 and ds12992-g031-lqfp48.md.
Evidence crops: `/private/tmp/claude-501/-Users-charles-Desktop/fc44dfe2-e7a5-4d85-a15e-9d9ada37518e/scratchpad/blind/`
(`A_*` upper strip, `B_*` lower strip, `C_*` panel/keys, the rest MCU surroundings).
Coordinates "(x,y)" are full-resolution IMG_3219_up pixels unless stated.

Confidence: **traced** = every copper segment seen (both sides of a via); **traced+order** = one link
rests on the order of parallel traces in a bus; **constraint** = only the pin's capabilities fit;
**guess** = position/ordinal reasoning only.

## 1. Signals

| Signal | MCU pin | Confidence | Evidence |
|---|---|---|---|
| Crystal X1 (16.000 MHz, "HY 16.000D", 4-pad SMD, load caps C5/C6) | 8 PF0-OSC_IN, 9 PF1-OSC_OUT | constraint (HSE only on 8/9; X1 sits under pins 1-4, the route past C7/C8 is not visible) | bot19.jpg, b20_bot.jpg |
| UART to PC UNIT, TX | not found. Candidate pairs (TX/RX): 13/14 PA2/PA3 (USART2 or LPUART1; on the lower bus that runs to the ST5 end, most plausible for a lower-end jack), 29/32 PA9/PA10 (USART1; upper strip, near a 4-hole row by TRACK+), 23/22 PB11/PB10 (LPUART1; upper strip, conflicts with the analog count, see lap row), 46 PB7 = USART1_RX only (to the ST5 end; its TX partner would be 45, a key, or 29 at the opposite end) | constraint only | A_*, B_topedge, B_end |
| UART to PC UNIT, RX | not found (see TX row for the pair list) | constraint only | — |
| Rail data / track power drive (R41 332 → T12; second line R40 332 → T11) | conditional: if pin 25 carries the lap line, 21 PB2 (ordinal); if pin 24 carries it, one of 28-32 (PA8/PA9/PA10 TIM1, PC6/PC7 TIM3) | guess | A_drv3, A_hp_drv2 |
| Track sense A (R35 272 / R28 102 / C37 / D5) | 22 PB10 (ADC_IN11), within the analog set below | guess (ordinal) | A_drv3 |
| Track sense B (toward T12 / R53 / T15) | 20 PB1 (ADC_IN9) | guess (ordinal) | A_drv3 |
| 38 kHz sync burst to socket contact 6 (driver T10 + R32/R37 3k3, T13/T14 "2F" + R51/R52 330 Ω) | 17 PA6 is the only net seen splitting to both lower sockets (PA6 = TIM3_CH1/TIM16_CH1 can make 38 kHz) | guess | B_rgrp, B_lowhop37 |
| Lap sensor lines (LM339 IC3 OUT1/OUT2, pins 2/1) | both run left to vias (1990,2660)/(1990,2735), hop straight across on the panel face to (1790,2657)/(1790,2733); (1790,2657) → short trace into the MCU top-right corner = inner end of pin 24 (PB12) **or** pin 25 (PB13); (1790,2733) has no visible top trace. The second lap line: not found. Consistency: the upper strip needs 4 analog inputs (2 throttles + 2 senses) and exactly 5 ADC lines (20-24) reach it, so **lap on 24 ⇒ analog = 20-23 and rail drive ∈ 28-32; lap on 25 ⇒ drive 21, senses 20/22, throttles 23/24** | IC3→vias→hops traced; landing pin guess (24 or 25) | ic3_20, rbus2, hbus, rcol, rcol_down, vias, corner_e19/e20, hop_t022.82 (lower cluster, same pattern), B_ic3hop37 |
| Speaker | 19 PB0 (TIM3_CH3) → R16 (332) → T7 base; T7 collector → 470 Ω → speaker (black pair) | traced | rbus3, rcol_down, hbus, spk |
| Start lamp on T3 (R5 332 base, R24 152, LED pads below T3; 4th LED from the TRACK end) | 48 PB9 | traced+order (pin → vertical x≈1200 by ridge-follow; line → via (2130,4223) by bus order; R5's pad drop to that via seen independently in lbus.jpg at (2128,4219)) | junc19*, B_pin47_path (its "47" is pin 48, see §4) |
| Start lamp on T8 (R25 332, R42 152; upper strip) | not found | — | A_hp_bus1 |
| Start lamp on T6 (R23 332, R29 152; TRACK end) | not found | — | A_hp_sock |
| Start lamp at R18 (152; near IC4) | not found (driver not identified) | — | — |
| Start lamp on T9 (R33 152; lower strip end) | not found | — | B_topedge |
| Key PACE/ESC (SW1.1 ‖ SW1.2) | 45 PB6 | traced | C_l19, C_legC, C_row58b; diag confirmed by ridge-follow (pin 45 goes left, not down) |
| Key START (SW2.1 ‖ SW2.2) | 42 PB3 | traced | C_legA, C_legB |
| Key SPEED (SW5) | 44 PB5 | traced+order | C_row58b, C_diag2 |
| Key BRAKE (SW6) | 43 PB4 | traced+order | C_row58b, C_diag |
| Key FUEL (SW7) | 41 PD3 | traced (two photos joined) | C_legA, C_slider, C_row58a |
| Key CODE (SW8) | 34 PA12 | traced+order (two photos) | C_top3436, C_v4, C_3f_lines |
| Keys: matrix? | **No — one pin per key**, other leg of every switch in the ground pour; each key = two parallel tactile switches (.1/.2 footprints) | traced | C_keys_annot |
| Fuel slide switch (3-pos, 4 pins, the "4-pin row" at (515,288-825)) | contact pin 1 → 37 PA15; contact pin 3 → 40 PD2; pins 2/4 no top trace (common to GND on panel face?). Which is "fuel" vs "real": not resolved | traced | C_slider, C_v37, C_jp1 |
| Throttle, upper-strip socket A (R6 104, R13 102, C13/C17/C25) | conditional on the lap row: 23/24 (lap on 25) or two of 20-23 (lap on 24); pins 20-24 are all ADC | guess (ordinal) | A_hp_sock |
| Throttle, upper-strip socket B (R7 104, R14 102, C14/C18/C26) | as socket A | guess (ordinal) | A_hp_sock |
| Throttle, lower-strip sockets C/D (R10/R19/R26/C21/C28/C29; R8/R11/R20/R27/C15/C20/C22/C30-C32) | among 11-17 (PA0-PA6, all ADC) | constraint only | B_sockA*, B_fan |
| Lane buttons, upper sockets | among 28 PA8, 29 PA9, 30 PC6, 31 PC7, 32 PA10 | constraint only | A_* |
| Lane buttons, lower sockets | among 11-17 | constraint only | B_* |
| Receiver data lines (contact 1) | not resolved (upper: among 28-32; lower: among 11-17, 46, 47, 1) | constraint only | — |
| T2 (1P, base R2 332, next to IC2 3.3 V LDO) | 26 PB14 → via (1790,2433) → panel-face hop → (1990,2438) → bundle east edge → R2 | traced+order; function guess: power hold (= hw5 PC1) | vias, hop_t022.82, A_b_r2z, A_t2 |
| T5 (1P, base R4 332, next to IC3/R21/R22) | 25 PB13 (via (1790,2507) → hop → (1990,2512) → R4) or the (1990,2583) net | guess | rvias_up, rcol |
| Lap counter detect / start pulse (hw5 PB1 / PD5) | not found. ST6 (round SMD jack, with T4/R17/R12/C35/D3/R15) is the likely accessory jack; lines from 1 PC13 / 47 PB8 / 46 PB7 / 17 PA6 run toward that end | not found | B_st56, B_end |
| NRST | 10 → R57 (103) + NRST pad | traced | given + B_br20 |
| SWD | 35 PA13, 36 PA14 → JP1 (JP1 back = the 3 gold pads by "G2412" on the panel face) | traced | given, C report |

## 2. All 48 pads

| Pin | Name | Trace leaves pad | Destination (summary) | Confidence |
|---|---|---|---|---|
| 1 | PC13 | yes, left round the corner | 4th line of the lower via column (x≈1227) → down the lower strip (toward T19/T20/ST5 end) | traced to bus |
| 2 | PC14 | not seen | — | — |
| 3 | PC15 | not seen | — | — |
| 4 | VBAT | to C7 area | supply | visible |
| 5 | VREF+ | to C7 | supply | visible |
| 6 | VDD | to C7/C8 | supply | visible |
| 7 | VSS | to C8 / GND pour vias | GND | visible |
| 8 | PF0-OSC_IN | hidden | X1 | constraint |
| 9 | PF1-OSC_OUT | hidden | X1 | constraint |
| 10 | NRST | yes | R57, NRST pad | traced |
| 11 | PA0 | yes | lower bus | traced into bus |
| 12 | PA1 | yes | lower bus | traced into bus |
| 13 | PA2 | yes, down | lower bus | traced into bus |
| 14 | PA3 | yes, down | lower bus | traced into bus |
| 15 | PA4 | yes, down | lower bus | traced into bus |
| 16 | PA5 | yes, down | lower bus | traced into bus |
| 17 | PA6 | yes, down | lower bus, splits to both lower sockets (burst?) | traced to split |
| 18 | PA7 | yes, right then down-right along the GND-pour edge | not followed | — |
| 19 | PB0 | yes, right | speaker (R16→T7) | traced |
| 20 | PB1 | yes, right then up | upper bundle → track sense B? | bundle traced, end guess |
| 21 | PB2 | yes, up | upper bundle → track drive R41/T12 (if lap on 25) or analog (if lap on 24) | bundle traced, end guess |
| 22 | PB10 | yes, up | upper bundle → track sense A? | bundle traced, end guess |
| 23 | PB11 | yes, up | upper bundle → socket throttle (either case) | bundle traced, end guess |
| 24 | PB12 | yes, up (+ possible inner-end branch to lap via) | upper bundle → throttle (if lap on 25) or lap line (if lap on 24) | bundle traced, end guess |
| 25 | PB13 | yes, to via (1790,2507) | hop → (1990,2512) → R4/T5?; lap line? | traced to via |
| 26 | PB14 | yes, to via (1790,2433) | hop → R2 → T2 base | traced+order |
| 27 | PB15 | yes | test pad PB15 only | traced |
| 28 | PA8 | yes, up | upper bundle (non-ADC) | bundle |
| 29 | PA9 | yes, up | upper bundle (non-ADC; USART1_TX) | bundle |
| 30 | PC6 | yes, up | upper bundle (non-ADC) | bundle |
| 31 | PC7 | yes, up | upper bundle (non-ADC) | bundle |
| 32 | PA10 | yes, up | upper bundle (non-ADC; USART1_RX) | bundle |
| 33 | PA11 | yes | test pad PA11 only | traced |
| 34 | PA12 | yes, up then left | CODE key | traced+order |
| 35 | PA13 | yes | JP1 SWDIO | given |
| 36 | PA14 | yes | JP1 SWCLK | given |
| 37 | PA15 | yes, left then up | fuel slider contact 1 | traced |
| 38 | PD0 | **no** (bare substrate band, both photos) | — | — |
| 39 | PD1 | **no** (bare substrate band, both photos) | — | — |
| 40 | PD2 | yes, left then up | fuel slider contact 3 | traced |
| 41 | PD3 | yes, left | FUEL key | traced |
| 42 | PB3 | yes, left | START key | traced |
| 43 | PB4 | yes, diag left | BRAKE key | traced+order |
| 44 | PB5 | yes, diag left | SPEED key | traced+order |
| 45 | PB6 | yes, diag left | PACE/ESC key | traced |
| 46 | PB7 | yes, down | lower via column → right-hand group → T19/T20/ST5 end | traced to bus |
| 47 | PB8 | yes, down | lower via column → right-hand group → ST5 end | traced to bus |
| 48 | PB9 | yes, down | lower via column → hop → R5 → T3 lamp | traced+order |

**Pads with no visible trace:** 38 (PD0), 39 (PD1); 2 (PC14), 3 (PC15) not seen leaving (hidden by
X1/C6 area, so "not seen" rather than "absent"). Note: the hw5 UART pins' namesakes PD0/PD1 are unused here.

## 3. Board facts found on the way
- X1 = 16.000 MHz. IC3 marking LM339G; pin 1 = dot at its bottom-right (IMG_3219 orientation), comparators 1/2 used.
- Transistors: 1P on T2, T3, T5, T8 (and T6/T7/T9 by footprint); **T13/T14 are marked "2F"** (MMBT2907A PNP?), not 1P.
- Lamps = 5 THT LEDs on the strip, each NPN + 3k3 base + 1k5 collector: (TRACK end) T6/R29, T8/R42, R18, T3/R24, T9/R33 (lower end).
- Sockets: two 2x3 pad groups on each strip. ST5 = shielded 8-pad modular jack, ST6 = round SMD jack, both at the lower-strip end. R49 = R025 shunt by TRACK-.
- ST5 (2x4 pads + shield pins) has two small transistors T19/T20 (+ R56 472) right next to it, a likely level-shift pair for a serial port; ST6 has T4 (+ R17/R12 472, C35). Lines reaching them not identified (st5_end.jpg, 2f2ff406).
- Signals cross the trace bundles by straight via hops on the panel face (two 4+5 via clusters: by IC3 and by NRST).

## 4. Cross-checks and corrections
- Sub-results from the lower strip had indexed the four down-going lines as pins 45-48. A ridge-follow on IMG_3219
  (`blind/follow.py`; junc19*, corner_bl) shows 43/44/45 go left to the keys and the four lines are **46, 47, 48 and pin 1**
  (x≈1141, 1170, 1200, 1227). All lower-strip assignments above use the corrected index (T3 lamp = 48, not 47; the "45/46 UART"
  idea becomes 46/47, and PB8 has no USART, so it is dropped).
- Pin 34 is the west-most line leaving the MCU top but peels off left to the CODE key; the upper bundle to the strip is 32-28 + 24-20 (+ the 26 hop net).

## 5. Not resolved
- UART TX/RX to the PC UNIT socket; which jack is PC UNIT (ST5 likely) and how it is wired.
- Rail drive and both track senses (ordinal guesses only; wires hide T16/T11/R48 in the lit photo, video too dark).
- Per-socket throttle / lane / data pins on all four sockets; the sync-burst driver input.
- Four of the five lamp drivers (T6, T8, R18-LED, T9).
- Lap sensor last millimetre (pins 24/25 inner pad ends under the corner silk); which lap line is lane A/B.
- Pin 18 (PA7) destination; pins 2/3; two lines fork B saw leaving the MCU bottom-right corner with no visible pad.
- Fuel vs "real" between slider contacts on 37/40; the second (OFF/ON) slide switch goes toward the upper strip, not traced.
