# hw8 pin map: probable, from photos (2026-12-05)

A **probable** pin map of the Carrera Control Unit hardware 8 board (IC1 = STM32G031C6T7, LQFP48),
built from Charles's photos IMG_3219 to IMG_3223. Every row is either **seen** on the photos,
**constrained** by the peripherals plus the direction its trace leaves IC1, or a **guess**. Nothing here
goes into `include/board.h` or onto a board until the bip sheet (section 5) confirms it.

- **Tags.** **SEEN**: the trace was followed on the photo from the IC1 pin to the part named.
  **CONSTR**: the pin's trace leaves toward the right area, and the function needs a peripheral
  (timer output or capture, ADC, USART) that only a few of those pins have. **GUESS**: plausibility
  only.
- **Crops.** Every crop is in `docs/pins/`, cropped from the EXIF-upright photo at full resolution.
  The yellow pin numbers come from one calibration on IMG_3219, and that calibration checks against
  six anchors (section 0).
- **What the photos cannot show.** All five photos show the **same face** (silkscreen "BB086C BOT").
  Nothing of the other face is visible. Within 2 to 4 mm of IC1, about a third of the traces drop
  into vias, and those cannot be followed. The left part of the board (front-panel parts) is mostly
  outside the frame. Traces that run under IC3's body are hidden. The photos are of a
  flux-covered area near the sensor wires.

## 0. Reading the pins on the board

The ST logo reads upright and the dot is at the **bottom-left**, so the pin numbers run as follows
(crop `01`):

| Side | Pins | Direction |
|---|---|---|
| Bottom row | 1 to 12 | left to right |
| Right column | 13 to 24 | bottom to top |
| Top row | 25 to 36 | right to left |
| Left column | 37 to 48 | top to bottom |

Anchors that confirm the count (crops `02`, `03`):

| Anchor | Pin | How |
|---|---|---|
| JP1, the end pad closest to IC1 and the PA11 pad ("top" for Charles) | 35 PA13 | trace seen, plus Charles's continuity |
| JP1, the other end pad, farthest from IC1 ("bottom") | 36 PA14 | trace seen; the middle pad sits in the GND pour |
| PA11 test pad | 33 | the trace of pin 33 ends in the pad |
| PB15 test pad | 27 | the trace of pin 27 ends in the pad |
| NRST pad (+ R57 10 kΩ) | 10 | directly below pin 10 |
| C7/C8 | 5 to 7 | the decoupling sits at VREF+/VDD/VSS |
| X1 | 8/9 | crystal next to the bottom row (Charles) |

**LQFP48 pinout used** (DS12992 Fig. 9). Pins 6 to 10, 27, 29 and 32 to 48 come from the task
statement. The rest (1 to 5, 11 to 26, 28, 30, 31) is from my recollection of DS12992. It is
consistent with the anchors: PA9 is at 29, PA10 at 32, and 11 to 27 is
PA0 to PA7, PB0 to PB2, PB10 to PB15. The photo also matches it: pin 18 drives a transistor, and
PA7 is timer-capable; pin 19 reaches the comparator corner of IC3, and PB0 has a TIM3 capture
channel. Confidence: high for the pinout. The alternate functions in section 3 are recalled, not
copied, so check the 5 or 6 that matter in DS12992 Tables 13 to 15 before coding.

## 1. Board blocks seen

| Block | Where | What is there | Crop |
|---|---|---|---|
| Top strip | IMG_3222 | Two 2×3 through-hole groups (**sockets T-A, T-B**), each with a 100 kΩ resistor (R6, R7), a cap and a 1 kΩ resistor (R13, R14). R49 R025 shunt; TRACK-/TRACK+ wire pads; R30 100 Ω on the TRACK- side (likely the shunt sense RC). Drive area T12/T16 with R40/R41 3.3 kΩ base resistors, R35 2.7 kΩ, R34 3.9 kΩ, R28 1 kΩ, D5/D6/D7. Two 4-hole rows (connector to a separate board?). LED channels T6 (R29 1.5 kΩ) and T8 (R25 3.3 kΩ base, R42 1.5 kΩ) | `07`, `08` |
| Bottom strip | IMG_3223 | Two 2×3 groups (**sockets B-A, B-B**). Per socket: 100 kΩ (R10, R11), 10 kΩ (R19, R20), 1 kΩ (R26, R27), caps, R31 0 Ω. Push-pull-looking stage T10/T13/T14 (T14 is marked 2F = MMBT2907A PNP) with R32/R37 3.3 kΩ bases, R46/R47 4.7 kΩ, R51/R52 330 Ω and R45 0 Ω: probably the **38 kHz burst driver** to contact 6 [I]. LED channel T9 + R33 1.5 kΩ | `09` |
| 8-pad socket + 3 shield legs | IMG_3223 bottom | Probably the **PC UNIT mini-DIN**, with T19/T20/T4 and R56/R17/R12 4.7 kΩ (level shifters?) | `10` |
| Centre | IMG_3219 | IC3 SOIC-14 by the two blue/yellow pairs, with R21 10 kΩ / R22 1.8 kΩ (threshold divider?) and R36/R43 1 kΩ. T5 (1P = MMBT2222A) with R4 3.3 kΩ base and R18 1.5 kΩ, which feeds a 2-lead part. T3 with R5 3.3 kΩ and R24 1.5 kΩ feeds another 2-lead part. T7 with R16 3.3 kΩ feeds 470 Ω and the speaker pair. T2 + R2 3.3 kΩ sits by IC2; T18 + R38/R47 sits by D4 | `04`, `06` |
| Left | IMG_3219 left edge | At least 8 two-lead through-hole parts with clinched leads, in two columns. They are either the front keys (with the fuel switch) or LEDs; one column shares a common trace. Mostly outside the frame | `11` |

**Five LED-like channels.** Each is a 1.5 kΩ resistor feeding a pair of oval through-hole pads,
switched by a SOT-23 transistor: R18/T5, R24/T3, R29/T6, R42/T8 and R33/T9. Where the base
resistor is visible it is 3.3 kΩ (R4, R5, R25, and the 332 next to T6). Five channels matches the
**5 start lamps** [I]. This could be wrong if those
pads are something else, for example connectors to the separate lights board.

**Four sockets are visible**, not six. If the case has more, they are outside these photos.

## 2. Signal → probable pin

The signal list comes from `v339-physical.md` §0, §2, §4 to §8 and from `include/board.h`.

| # | Signal (hw5 pin) / board.h knob | Probable pin(s) | Tag | Evidence (photo, crop) |
|---|---|---|---|---|
| 1 | Speaker (PD7 OC2) / `BOARD_SPEAKER` | **18 PA7** (TIM3_CH2 AF1, TIM14_CH1 AF4, TIM17_CH1 AF5) | **SEEN** | 3219: pin 18 is the lowest of the 4 traces in the right-hand bundle. It runs to R16 3.3 kΩ, then the T7 base, then 470 Ω, then the speaker pads (`04`, `05`) |
| 2 | Lap sensor A (PD6 ICP1) / `BOARD_SENSOR_FINISH` | **19 PB0** (TIM3_CH3 AF1, input capture) | **SEEN** to IC3 | 3219: the 3rd trace of the bundle climbs to IC3's dot corner, where pins 1 and 2 are (`04`). Which IC3 pin, which lane, and the polarity are not settled |
| 3 | Lap sensor B (PD3 INT1) / `BOARD_SENSOR_CHECKLANE` (rename: lane B) | **unknown**. IC3's corner also receives two traces that come out of vias **VR4/VR5** from the other face. A capture pin is likely: 20 PB1 (TIM3_CH4), 17 PA6 (TIM3_CH1), 30/31 PC6/PC7, 43/44 PB4/PB5 | GUESS | 3219 `03`, `04`. VR4 faces VL3, whose trace dives toward IC1's top-right corner, so it could also be a supply. Bip it |
| 4 | Rail data + track power (PD4 OC1B) / `BOARD_RAIL_DATA`, `BOARD_TRACK_POWER` | A timer output reaching T12/T16 (R40/R41 3.3 kΩ). Best bet **28 PA8** (TIM1_CH1). Others that head to the top: 29 PA9, 32 PA10 (TIM1_CH2/CH3), 30/31 PC6/PC7 (TIM3_CH1/CH2), 25/26 PB13/PB14 (TIM1_CH1N/CH2N, via VL2/VL1) | GUESS (CONSTR to that set) | 3222 `08`. The drive stage sits by R49; pins 25 to 32 all run toward the top strip (`02`, `03`) |
| 5 | Shunt R49 / `BOARD_SHUNT_ADC_CH` | An ADC pin among **20 to 24**: PB1 IN9, PB2 IN10, PB10 IN11, PB11 IN15, PB12 IN16 | CONSTR | These five are the only ADC pins whose traces go straight up to the top strip (`03`). R30 100 Ω on the TRACK- side is the likely sense resistor (`07`). If it is not one of these, it is 11 to 17 through a via |
| 6 | Supply-side sense (PA6 ADC6) | Among **20 to 24**, if it exists. Candidate dividers: R34 3.9 kΩ, R35 2.7 kΩ, R28 1 kΩ | GUESS | 3222 `07`, `08`. board.h has no such input |
| 7 | Rail-side sense, back channel (PA7 ADC7) | Among **20 to 24**, if it exists | GUESS | idem. Without it there is no pit lane adapter and no Check Lane (v339 §8.2.4) |
| 8 | Throttle, top sockets T-A, T-B (ADC0/1) / `BOARD_CTRL_ADC_CH` | ADC among **20 to 24** | CONSTR | Sockets T-A/T-B (`07`). Same reasoning as row 5 |
| 9 | Throttle, bottom sockets B-A, B-B (ADC2/3) | ADC among **11 to 17** (PA0 to PA6 = IN0 to IN6) | CONSTR | 3219/3221: pins 11 to 17 all fan out into the downward bundle (`05`). It ends at the B-A resistor row R10/R19/R26/R31/R32/R37 (`09`) |
| 10 | Lane buttons ×4 (PB4 to PB7) / `BOARD_CTRL_BUTTON` | GPIO. Top: among 25 to 32. Bottom: among 11 to 17 | GUESS | Same bundles. A 1 kΩ or 10 kΩ per socket sits in the path |
| 11 | Receiver data, contact 1 (PD2/PB2, INT0/INT2) / `BOARD_CTRL_DATA` | Any EXTI pin. Top: 25 to 32. Bottom: 11 to 17. hw8 may share one decoder for all sockets (Charles's 2026-10-22 test) | GUESS | — |
| 12 | 38 kHz sync burst, contact 6 (PB3 OC0) | A timer pin in **11 to 17** (PA0/PA1/PA2/PA3/PA5 = TIM2_CH1 to CH4, PA4 = TIM14_CH1, PA6 = TIM3_CH1/TIM16_CH1), driving R32/R37 into T10/T13/T14 | GUESS | 3223 `09`. One driver with two 330 Ω outputs, so the top sockets probably take contact 6 from it over the other face [I] |
| 13 | UART to PC UNIT (PD0/PD1) / `BOARD_UART_*` | **13 PA2 TX / 14 PA3 RX = USART2** (AF1). Others: USART1 on 45/46 PB6/PB7 (AF0) or 29/32 PA9/PA10 (AF1) | CONSTR (weak) | The 8-pad socket is in the bottom strip and pins 13/14 go down (`05`, `10`). Pin 14's own trace was not resolved |
| 14 | Lap-counter detect (PB1) / `BOARD_LAP_COUNTER` | GPIO near the PC UNIT socket (T4/T19/T20), or one of the 4-hole rows | GUESS | `10`, `07` |
| 15 | Start pulse (PD5) | idem | GUESS | — |
| 16 | Start lamps L1 to L5 (PA4, PA5, PC7, PC2, PC3) / `BOARD_LIGHT_RED` | 5 GPIOs driving R4 (T5), R5 (T3), the T6 base resistor, R25 (T8) and the T9 base resistor. R4 is fed from via VR3 and R5 from a via just below it, both from the other face | GUESS | 3219 `03`, `06`; 3221/3219 around T3; 3222 `07`/`08`; 3223 `09` |
| 17 | Keys 1/2/5/6/7/8 (PC0 select + PC4 to PC6, PB0) / `BOARD_BTN_*` | Among **34, 37, 40 to 48** (11 traces run left), plus possibly 1 to 3 | CONSTR (direction) | 3219 `11`, `02` |
| 18 | Fuel switch contacts / `BOARD_SW_FUEL`, `_REAL` | idem | GUESS | — |
| 19 | hw5 PC1, "high at boot" (power hold?) | T2 + R2 3.3 kΩ by IC2 (LDO), or T18 + R38/R47 by D4 | GUESS | 3219 `06` |
| 20 | Pit lane adapter / `BOARD_PIT_ADAPTER` | **no pin**: the rail back channel (v339 §8.1) | — | — |
| — | PA11 / PB15 test pads | 33 and 27, nothing else on this face | SEEN | `02`. Possibly factory serial (33 can be remapped to PA9 = USART1_TX) |

**Pin budget, as a sanity check.**
- The bottom bundle has exactly 7 pins (PA0 to PA6). That is 2 throttles + 2 buttons + 2 data lines
  + the burst, or the same with UART TX/RX in place of the data lines.
- The top side has 12 pins (20 to 26, 28 to 32): 5 ADC pins (shunt, 2 throttles, 2 senses) and 7
  others (rail, 2 buttons, 2 data, 2 lamps).
- Both fit. The map is plausible, but the counts do not prove it.

## 3. IC1 pins 1 to 48

AFs are recalled from DS12992 and limited to TIM / ADC / USART / LPUART. "Up", "down" and "left"
are the direction of the trace on IMG_3219.

| Pin | Name | Useful AFs | Seen on photo (first hop) | Probable role |
|---|---|---|---|---|
| 1 | PC13 | TIM1_BKIN | bottom-left corner; trace not resolved | key/lamp? |
| 2 | PC14-OSC32_IN | TIM1_BKIN2 | idem | ? |
| 3 | PC15-OSC32_OUT | — | idem | ? |
| 4 | VBAT | — | toward C7/C8 | supply |
| 5 | VREF+ | — | C7/C8 | supply |
| 6 | VDD/VDDA | — | C7/C8 | supply |
| 7 | VSS/VSSA | — | — | GND |
| 8 | PF0-OSC_IN | TIM14_CH1 | X1 | HSE 16 MHz |
| 9 | PF1-OSC_OUT | — | X1 | HSE |
| 10 | PF2-NRST | — | NRST pad + R57 10 kΩ | reset (SEEN) |
| 11 | PA0 | ADC_IN0, TIM2_CH1_ETR, USART2_CTS | down bundle | bottom socket |
| 12 | PA1 | ADC_IN1, TIM2_CH2, USART2_RTS | down | bottom socket |
| 13 | PA2 | ADC_IN2, TIM2_CH3, USART2_TX, LPUART1_TX | down | UART TX? / socket |
| 14 | PA3 | ADC_IN3, TIM2_CH4, USART2_RX, LPUART1_RX | trace not seen (under silkscreen?) | UART RX? / socket |
| 15 | PA4 | ADC_IN4, TIM14_CH1 | down | burst? / socket |
| 16 | PA5 | ADC_IN5, TIM2_CH1_ETR | down | socket |
| 17 | PA6 | ADC_IN6, TIM3_CH1, TIM16_CH1, TIM1_BKIN | down | burst? / socket |
| 18 | PA7 | ADC_IN7, TIM3_CH2, TIM14_CH1, TIM17_CH1, TIM1_CH1N | right: R16 → T7 → speaker | **speaker** (SEEN) |
| 19 | PB0 | ADC_IN8, TIM3_CH3, TIM1_CH2N | right → IC3 dot corner | **lap sensor A** (SEEN) |
| 20 | PB1 | ADC_IN9, TIM3_CH4, TIM14_CH1, TIM1_CH3N | up, between via columns | analog (top) / lap B? |
| 21 | PB2 | ADC_IN10 | up | analog (top) |
| 22 | PB10 | ADC_IN11, TIM2_CH3, LPUART1_RX | up | analog (top) |
| 23 | PB11 | ADC_IN15, TIM2_CH4, LPUART1_TX | up | analog (top) |
| 24 | PB12 | ADC_IN16, TIM1_BKIN | up | analog (top) |
| 25 | PB13 | TIM1_CH1N, LPUART1_CTS | via VL2 (other face) | top strip |
| 26 | PB14 | TIM1_CH2N, LPUART1_RTS | via VL1 | top strip |
| 27 | PB15 | TIM1_CH3N | PB15 test pad only | test (SEEN) |
| 28 | PA8 | TIM1_CH1, MCO | up, bundle around the hole | rail? |
| 29 | PA9 | TIM1_CH2, USART1_TX | up | top strip |
| 30 | PC6 | TIM3_CH1, TIM2_CH3 | up | top strip |
| 31 | PC7 | TIM3_CH2, TIM2_CH4 | up | top strip |
| 32 | PA10 | TIM1_CH3, USART1_RX | up | top strip |
| 33 | PA11 [PA9] | TIM1_CH4 (remap: USART1_TX) | PA11 test pad only | test (SEEN) |
| 34 | PA12 [PA10] | TIM1_ETR (remap: USART1_RX) | trace runs left | panel |
| 35 | PA13 | SWDIO | JP1 | SWD (SEEN) |
| 36 | PA14-BOOT0 | SWCLK, USART2_TX | JP1 | SWD (SEEN) |
| 37 | PA15 | TIM2_CH1_ETR, USART2_RX | left, then up-left | panel |
| 38 | PD0 | TIM16_CH1 | no trace seen on this face | unused? |
| 39 | PD1 | TIM17_CH1 | no trace seen | unused? |
| 40 | PD2 | TIM3_ETR, TIM1_CH1N | left | panel |
| 41 | PD3 | TIM1_CH2N, USART2_CTS | left | panel |
| 42 | PB3 | TIM1_CH2, TIM2_CH2 | left | panel |
| 43 | PB4 | TIM3_CH1 | left, then down-left | panel / lap B? |
| 44 | PB5 | TIM3_CH2, TIM16_BKIN | down-left | panel |
| 45 | PB6 | USART1_TX, TIM1_CH3, TIM16_CH1N | down-left | panel / UART? |
| 46 | PB7 | USART1_RX, TIM17_CH1N | down-left | panel / UART? |
| 47 | PB8 | TIM16_CH1 | down-left | panel |
| 48 | PB9 | TIM17_CH1, IR_OUT | down-left | panel |

ADC IN12 to IN14 are internal (temperature, VREFINT, VBAT); IN17/IN18 are PA13/PA14. IN15/IN16 on
PB11/PB12 is recalled, so verify it.

**Vias at IC1's top-right corner** (crop `03`).
- Left column: **VL1 to VL4**. VL1 takes pin 26 and VL2 takes pin 25. VL3's trace dives toward the
  corner, possibly under the body. VL4 has no visible trace.
- Right column: **VR1 to VR5**, at the same heights as VL1/VL2/VL3/VL4 (a layer hop under the
  vertical bundle of pins 20 to 24 is likely). VR3 probably feeds R4/T5. VR4 and VR5 feed IC3.
- Vias are easier to probe than the 0.5 mm feet.

## 4. Limits

- One face only. VR3, VR4, VR5, the via south of T3, the vias at the bottom-strip entry and the
  left-area traces cannot be followed.
- IC3's type is not readable. It could be:
  - an LM339 comparator: supply on pin 3, GND on 12, outputs on 1, 2, 13, 14;
  - an LM324 op-amp: supply on 4, GND on 11, outputs on 1, 7, 8, 14;
  - a 74HC14-class Schmitt inverter: VCC on 14, GND on 7, outputs on 2, 4, 6, 8, 10, 12. That one
    inverts, which matters for `BOARD_SENSOR_EDGE_FALLING`.

  One beep to GND settles it (step 2 of the bip sheet).
- Socket contact order on the 2×3 pads is unknown. The bip sheet uses the Pico cable colours.
- The "2-lead part = start lamp LED" reading is structural, not seen from the front.
- Pin polarity (rail high = powered, lamps active high, IC3 inverting or not) needs the logic
  analyser on the stock firmware. Continuity cannot give it.

## 5. Feuille de bips (FR, ~30 min)

**Préparation (2 min).**
- CU débranchée de l'alim et de la piste, aucune manette branchée.
- **Repérage des contacts (inclus dans les étapes 8 et 10)** : brancher le câble Pico dans la
  prise, un bip par couleur (blanc 1, noir 2, rouge 3, vert 4, jaune 5, bleu 6) sur les 2×3
  pastilles côté carte, noter, puis **débrancher le câble**. Ensuite, mesurer sans rien de branché :
  le pont 3 × 1,8 kΩ + 1 kΩ du fil bleu et le BC337 du fil blanc fausseraient les lectures.
- Multimètre en continuité, aiguille fine côté MCU.
- Repère des broches : logo ST lisible, point en bas à gauche. Rangée du bas 1→12 de gauche à
  droite ; colonne droite 13→24 de bas en haut ; rangée du haut 25→36 de droite à gauche ; colonne
  gauche 37→48 de haut en bas (photo `pins/01`).
- **Balayer**, c'est glisser l'aiguille le long d'un groupe de pattes, puis revenir sur celle qui
  bipe.
- Le bip ne passe pas à travers 1 kΩ, 3,3 kΩ, 10 kΩ ou 100 kΩ. Pour une résistance, on touche ses
  deux pastilles l'une après l'autre : celle qui bipe avec le MCU est le côté MCU. Pour une prise,
  on passe en ohmmètre, calibre 20 kΩ.

| # | Min | Point carte (photo) | Côté MCU | Attendu → à noter |
|---|---|---|---|---|
| 0 | 2 | Pastille NRST ; pastille PA11 ; pastille PB15 ; JP1 trou d'extrémité côté IC1 / trou d'extrémité opposé (`02`) | 10 ; 33 ; 27 ; 35 / 36 | Les 5 bipent. Sinon le comptage est décalé : recompter avant de continuer |
| 1 | 1 | R16, pastille côté opposé à T7 (`04`) | 18 | Haut-parleur = PA7 (confirmation) |
| 2 | 1 | IC3 : pattes 12, 11, puis 7 ↔ JP1 milieu (GND). Repère : le point marque la patte 1 (en bas de la colonne droite) ; colonne droite 1→7 de bas en haut, colonne gauche 8→14 de haut en bas | — | 12 = GND → LM339 (sorties 1, 2, 13, 14) ; 11 = GND → LM324 (sorties 1, 7, 8, 14) ; 7 = GND → logique type 74HC14 (sorties 2, 4, 6, 8, 10, 12, **inverseuse**). Un bip bref qui s'éteint = condensateur de découplage qui se charge, pas la masse |
| 3 | 2 | Chaque sortie d'IC3 de l'étape 2 | 19, puis balayer 11-48 sauf 18, 27, 33, 35, 36 (37-39 compris) | Capteur A = 19 (attendu) ; capteur B = l'autre broche qui bipe. Noter quelle paire bleu/jaune va sur quelle sortie |
| 4 | 1 | Via VR3, puis R4 (base T5) (`03`, `06`) | Tout balayer (1-48) | Feu n°? (celui que R18 alimente) |
| 5 | 1 | R5 (base T3, sous le NRST) | Tout balayer | Feu n°? |
| 6 | 2 | R30 (100 Ω à côté de TRACK-), les deux pastilles (`07`) | 20-24, sinon 11-17 | Shunt = canal ADC |
| 7 | 2 | R40, puis R41 (3,3 kΩ près de T12/T16) (`08`) | 25-32, puis 20-24 | Données rails / alimentation piste (broche timer attendue : 28-32 ou 25-26) |
| 8 | 3 | Prise T-A puis T-B, pastilles 2×3 repérées à l'étape « repérage » : contact 5 (jaune), 4 (vert), 1 (blanc), en ohmmètre, rien de branché | 5 : 20-24 ; 4 et 1 : 25-32, puis 20-24, puis 11-17 | Manette + bouton + data des prises du haut. Noter la valeur lue (série) |
| 9 | 1 | Résistance 3,3 kΩ de base de T6 (à côté de C25) ; R25 (base T8) (`07`, `08`) | 25-32, sinon tout | Feux n°? |
| 10 | 3 | Prise B-A puis B-B, mêmes pastilles repérées : contacts 5, 4, 1 en ohmmètre ; contact 6 ↔ R51 puis R52 | 11-17 | Manette + bouton + data des prises du bas ; quelle R 330 Ω sert quelle prise |
| 11 | 2 | R32, puis R37 (3,3 kΩ, rangée R10…R37) (`09`) | 11-17 | Salve 38 kHz (broche timer) |
| 12 | 1 | Résistance de base de T9 (3,3 kΩ au-dessus de T9 ou de T10) (`09`) | Tout balayer | Feu n°? |
| 13 | 2 | Prise 8 pastilles (PC UNIT) : chaque pastille ; puis R56, R17, R12 (4,7 kΩ), côté MCU (`10`) | 13, 14, puis 45, 46, puis 29, 32, puis 11-17 | TX/RX (USART2 attendu), détection compte-tours, impulsion de départ |
| 14 | 2 | Chaque touche et l'inverseur essence : une patte ↔ (`11`) | 34, 37-48, puis 1-3 | Une broche par touche ; une broche commune à plusieurs touches = ligne de sélection (matrice) |
| | | *Si le temps reste :* | | |
| 15 | 1 | R34 (3,9 kΩ), R35 (2,7 kΩ), R28 (1 kΩ), chaque pastille (`08`) | 20-24 | Mesures tension rail / alim, si elles existent |
| 16 | 1 | R2 (base T2, près d'IC2) ; R38 / R47 (T18) (`06`) | Tout balayer | Maintien d'alim ? |

**Total : 26 min pour les étapes 0 à 14, plus 2 min de préparation.** Les étapes 4, 5, 12 et 16
s'arrêtent au premier bip. Ensuite il ne reste que les polarités, à l'analyseur logique sur le
firmware Carrera : niveau des rails sous tension, feux, sortie d'IC3 au repos, niveau des boutons.

**Résultats à remplir** (puis à reporter dans `include/board.h`) :

| Signal | Broche | Signal | Broche |
|---|---|---|---|
| Rails (données / alim) | | Capteur A / B | 19 / |
| ADC shunt | | Salve 38 kHz | |
| Mesure rail / mesure alim | / | UART TX / RX | / |
| Manettes T-A, T-B, B-A, B-B | | Détection compte-tours / impulsion départ | / |
| Boutons T-A, T-B, B-A, B-B | | Feux L1…L5 | |
| Data T-A, T-B, B-A, B-B | | Touches 1, 2, 5, 6, 7, 8 / essence / réel | |
