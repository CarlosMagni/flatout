# V339 physical layer — specification for the hw8 (STM32G031) port

What the Carrera Control Unit **hardware 5, firmware V339** (ATmega16) does at the pins: clock and
peripherals, every port bit, the rail words bit by bit, the controller inputs, the lap sensors, the
track power cut, the panel. Extracted from the byte-exact C reconstruction for Charles's own port.

- **Sources.** `src/x.c:N` = `firmware/reconstruction/src/x.c`, line N. Every function cited is
  byte-exact at link (`functions.tsv`), so the C *is* the firmware's behaviour; the comments and
  `docs/*.md` of the reconstruction are older in places. Where they disagree, the C wins
  (corrections listed in Appendix A).
- **Confidence tags.** **[C]** certain from the code (plus the ATmega16 datasheet); **[I]** inferred:
  needs one assumption about the board or an outside source (named); **[G]** guess; **[M]** cannot be
  known from the code, must be measured.
- **Register addresses.** The C uses avr-libc names (TCCR1A, GIFR…) or, in four places, raw
  *data-space* addresses (`*(uint8_t *)0x5A` = GIFR, 0x5B = GICR, 0x59 = TIMSK, 0x58 = TIFR; data
  address = I/O address + 0x20). Bit layouts used below (ATmega16): TIMSK/TIFR = OCIE2/OCF2(7)
  TOIE2/TOV2(6) TICIE1/ICF1(5) OCIE1A(4) OCIE1B(3) TOIE1(2) OCIE0(1) TOIE0(0); GICR/GIFR = INT1(7)
  INT0(6) INT2(5); MCUCR = SM2 SE SM1 SM0 ISC11 ISC10 ISC01 ISC00; MCUCSR bit 6 = ISC2.

## 0. Key numbers

| Item | Value | Tag |
|---|---|---|
| CPU clock | **8 MHz** | C (three independent timings, §1.1) |
| Rail line code | Manchester, **101 µs bit** (51 + 50 µs halves), bit 1 = powered→cut at mid-bit, bit 0 = cut→powered | C timing, I polarity |
| Rail idle | powered (high) between words; start bit = 1, its first half merged into the idle | C / I |
| Word period | (gap P + 1) + N × 101 µs = **7508–7513 µs**; 10-word cycle **75.1 ms** | C (simavr measured 75.1 ms) |
| Cycle on the wire | PRG, PACE(7), ACT/ACK, CAR0, CAR4, CAR1, CAR5, CAR2, ACT, CAR3 | C |
| Field order | everything shifted **LSB first** from a 16-bit register; controller word = `1 R2 R1 R0 SW G3 G2 G1 G0 TA` | C |
| ms clock | Timer2 overflow, 250 × 4 µs = **1.000 ms** (not 7.6 ms) | C |
| Lap sensor code | IR period = **64 µs × (address + 1)**, measured with 4 µs resolution, 2 equal periods in a row | C |
| Controllers | 4 analog sockets (ADC0-3 + PB4-7) + 2 receiver data lines (INT0/PD2, INT2/PB2), 38.1 kHz sync burst on PB3 | C / I |
| Receiver word | start low ≤ 1 ms, then 8 Manchester bits of 500 µs: `a1 a0 G3 G2 G1 G0 SW a2` | C |
| Track fault | ADC6 − ADC7 > 70 LSB or ADC7 < 100 LSB, one sample per word; off 6.7 s then auto retry | C |
| Rail back channel | after words 0-5, 8, 9: rail released ~40 µs at +2369 µs and every 256 µs, ADC7 sampled | C |

## 1. CPU clock and peripherals

### 1.1 F_CPU = 8 MHz

| Evidence | Code | At 8 MHz | At 16 MHz |
|---|---|---|---|
| USART divisor UBRR = 25 (UBRRH 0, UBRRL 0x19), U2X not set (UCSRA = 0) | `setup.c:40-44` | 8e6 / (16 × 26) = **19 231 baud** = the host's 19200 8N1 (`docs/protocol.md` §1), +0.16 % | 38 462 baud: no host speaks it |
| Timer1 clk/8, bit period OCR1A = 100 | `main_loop.c:212-221, 147` | 1 µs per count, 101 µs per bit, 7.51 ms per word, 75.1 ms per cycle — the community's ~7.5 ms / 75 ms (`docs/protocol.md` §6) and the 75.1 ms the simavr emulator measured on the stock image (`controller_interfaces/pico/test_pulse.py:26`) | 3.75 ms words |
| Timer2 clk/32 with 6 added at each overflow | `main_exit.c:87`, `parser_base.c:31-38` | 250 × 4 µs = **1.000 ms**: the `?` timestamps are milliseconds (`docs/protocol.md` §3.3); 0x1F5 = 501 ms minimum lap | 0.5 ms |
| Timer0 CTC clk/1, OCR0 = 104, OC0 toggle | `parser_settings.c:44-52` | 8e6 / 105 / 2 = **38.10 kHz**: the standard IR carrier, and the HPI measurement of contact 6 (`controller_interfaces/pico/README.md`, socket table) | 76 kHz |

Tag: **C** (all four agree; the resonator/crystal type and its tolerance are **M**).
The comments "USART at 38400 baud (16 MHz)" (`setup.c:34`) and "Timer2 tick (~7.6 ms)"
(`timer2_tick.c:3`, `docs/firmware-notes.md:286`) are wrong.

### 1.2 Timer1 — rail transmitter (and reply window clock) [C]

- Init `rail_tx_init` (`main_loop.c:203-222`): `TCCR1A |= 0x20 | 3`, `TCCR1B |= 0x18`, then `|= 2`:
  COM1B1:0 = 10, WGM13:10 = 1111 = **mode 15, fast PWM, TOP = OCR1A**, CS1 = 010 = **clk/8 →
  1 µs/count**. OCR1A = 100, OCR1B = 50 (`0x32`). `TIFR = 8; TIMSK |= 8` = OCF1B cleared,
  **OCIE1B** enabled → `rail_tx_shift_isr` (TIMER1_COMPB, `main_loop.c:152-173`). COM1A = 00 (PD5 is
  a plain GPIO). OCR1A/OCR1B are double-buffered in this mode: a write takes effect at the next period.
- Input capture (lap sensor A): `TCCR1B |= 0x40` = **ICES1 = 1, rising edge**, ICNC1 = 0 (no noise
  canceller); `TIFR = 0x20; TIMSK |= 0x20` = TICIE1 (`parser_base.c:53-55`). The capture ISR never
  reads ICR1: it times the edges with TCNT2 (§5).
- TCNT1 is also the clock of the rail back channel windows (`main_loop.c:243-261`, §3.7).
- TCCR1A bits 5:4 (COM1B) double as the **track power switch** (§6): `&= 0xCF` disconnects OC1B
  (pin falls to PORTD4 = 0 = rails off), `|= 0x20` reconnects it.

### 1.3 Timer0 — controller sync burst, then receiver bit timer [C]

- `ctl_window_start` (`parser_settings.c:35-53`), once per rail cycle (§4.3): INT0/INT2 off, ISC00 = 1
  (INT0 any change), ISC2 = 0 (INT2 falling), GIFR = 0x60 (INTF0/INTF2 cleared), TCCR0 = 0, TCNT0 =
  0, OCR0 = 0x68 = 104, `ctl_window_ticks = 0xA0` (160), OCIE0 on, `TCCR0 = 0x19` = **CTC, clk/1,
  COM00 = 1 (toggle OC0/PB3 on match)**: one match every 105 clocks = 13.125 µs → 38.10 kHz on PB3.
- `ctl_pulse_window_isr` (TIMER0_COMP, `isr_batch2.c:144-198`) counts the 160 matches down:
  toggling stops at count 0x64 and restarts at 0x28 (`:182-187`); at 0 it forces OC0 low
  (`TCCR0 = 0x20` then `0xA0` = FOC0 with COM = clear) and sets `TCCR0 = 0x03` = **normal mode,
  clk/64 → 8 µs/count**, OC0 disconnected (`:153-156`). From then on Timer0 times the receiver bits
  (§4.3) and OCR0 is the receiver timeout.

### 1.4 Timer2 — 1 ms clock, buzzer, lap-sensor period timer [C]

- `TCCR2 = 3` (`main_exit.c:87`): normal mode, **clk/32 → 4 µs/count**. No Timer2 interrupt: the
  main loop polls TOV2 after every function (`timer2_tick_poll`, `parser_base.c:31-38`): clear TOV2,
  `TCNT2 += 6`, run `timer2_tick_service` (`timer2_tick.c:63-158`) which increments the 32-bit
  `tick_clock32` (0x01B0..0x01B3) under cli/sei. Period 250 × 4 µs = 1 ms. A poll later than one
  overflow loses ticks (TOV2 is one bit) [C]; the loop polls every few hundred µs [I].
- The buzzer reuses Timer2 without changing the prescaler (`buzzer_set_mode`, `setup.c:14-32`):
  - tone 4: OCR2 = 0x7F, TCCR2 = 0x7B = **fast PWM, inverting COM2 = 11**, clk/32 → one period per
    250-count overflow = **1000 Hz**, ≈ 51 % duty on OC2/PD7;
  - tone 2: OCR2 = 0xFF, TCCR2 = 0x1B = **CTC, toggle OC2 on match**, clk/32 → one toggle per
    overflow = **500 Hz** square wave;
  - anything else: TCCR2 = 3 (OC2 disconnected, silence; PD7 = PORTD7 = 0).
  Both tones keep TOV2 at 1 ms, so the clock is undisturbed [C]. Exact pitch depends on the software
  +6 landing at the same point each period (±1 count jitter) [I].
- TCNT2 is the stopwatch of both lap sensor ISRs (§5.2).

### 1.5 ADC [C]

- `ADMUX = channel` (0..7) everywhere: **REFS = 00 = external AREF pin**, ADLAR = 0, single-ended
  (`batch_15xx_1axx.c:145`, `main_loop.c:244`). AREF voltage: **[M]**.
- Normal reads (`adc_sample_channels`, `batch_15xx_1axx.c:142-171`): `ADCSRA = 0xD4` = ADEN | ADSC |
  ADIF-clear, **prescaler /16 → 500 kHz ADC clock, 26 µs per conversion**, busy-wait on ADIF, result
  stored at `0x0402 + 2·channel` (ch0 0x0402 … ch6 **0x040E**, ch7 **0x0410**). Each call converts
  the requested channel, then ch6, then ch7 (≈ 80 µs), once per rail word (§3.3).
- Reply reads (`rail_reply_bit_read`, `batch_15xx_1axx.c:49-65`): `ADCSRA = 0xD1` = **/2 → 4 MHz ADC
  clock**, 9 back-to-back conversions of ch7 (3.25 µs each + loop, ≈ 40–55 µs in all [I]).
- Channel use: ch0..3 controller throttles, ch6 supply-side sense, ch7 rail-side sense + back
  channel (§2, §6). ch4/ch5 get converted (they are the next "channel" after ids 6/7, §3.3) but are
  never read: PA4/PA5 are lamp outputs [C].

### 1.6 External interrupts [C]

| Source | Pin | Sense | Set by | ISR | Use |
|---|---|---|---|---|---|
| INT0 | PD2 | any change (ISC01:00 = 01) | `parser_settings.c:41` | `ctl_pulse0_isr`, `isr_batch2.c:211-250` | receiver data line A |
| INT1 | PD3 | rising (ISC11:10 = 11) | `parser_base.c:56` | `lapsense_b_isr`, `isr_batch1.c:85-101` | lap sensor B |
| INT2 | PB2 | falling at window start, then toggled by the ISR at every edge (emulates any change) | `parser_settings.c:42`, `isr_batch2.c:260-263` | `ctl_pulse2_isr`, `isr_batch2.c:257-302` | receiver data line B |
| ICP1 | PD6 | rising (ICES1) | `parser_base.c:53` | `lapsense_a_isr`, `isr_batch1.c:64-80` | lap sensor A |

ISC01 is never set anywhere (only `MCUCR |= 0x0C`, `|= 0x01`, and `= 0x60` before sleep), so INT0 stays
"any change" [C]. AVR interrupts do not nest (no `sei` inside an ISR) [C].

### 1.7 USART, EEPROM, watchdog, sleep, comparator [C]

- USART (`setup.c:36-46`): `UCSRB = 0x98` = RXCIE | RXEN | TXEN, `UCSRC = 0x86` = 8N1 async,
  19 231 baud. RX by interrupt (`serial_rx_isr`, `isr_batch2.c:68-133`), TX by UDRE interrupt
  (`serial_tx_isr`, `isr_batch1.c:45-58`), UDRIE enabled per reply.
- EEPROM: avr-libc block read/write; map in §7.5.
- Watchdog: only to reboot into the bootloader (`wdt_enable(WDTO_15MS)` after `EEPROM[1] = 0x55`,
  `state_machine.c:254-260`). No `wdr` anywhere: the watchdog is off in normal running [C].
- Sleep (`power_down_or_blink`, `batch_15xx_1axx.c:68-105`): all ports 0, timers/USART/ADC off,
  `MCUCR = 0x60` = SE + SM = 010 **power-down**, GICR = TIMSK = 0, flags cleared, `sei; sleep`:
  nothing but a reset wakes it.
- `ACSR = 0x80` (`main_exit.c:73`) = ACD: **analog comparator disabled** (the comment "race LED?" is
  wrong).

### 1.8 Interrupt vectors and main-loop scheduling [C]

ISRs: INT0, INT1, INT2, TIMER0_COMP, TIMER1_CAPT, TIMER1_COMPB, USART_RXC, USART_UDRE. Everything
else runs in `main` (`main_exit.c:92-109`):

```
for (;;) {
    while (tx_bits_left != 0xFF) { ctl_pulse_decode(); timer2_tick_poll(); }  // until a word ends
    rail_cycle_service();  timer2_tick_poll();     // prepare the NEXT word (§3.3)
    cmd_dispatch();        timer2_tick_poll();     // serial command, if one is complete
    if (op_mode == 2) continue;                    // firmware-stream mode (§3.6)
    while (reply_phase) { rail_reply_rx_step(); timer2_tick_poll(); }   // back channel (§3.7)
    rail_events_process(); timer2_tick_poll();     // lap events, ranking (§5.5)
}
```

So the main loop runs **one pass per rail word** (7.51 ms), triggered by the end-of-word interrupt.

## 2. ATmega16 pin usage

Init: `DDRA = 0x30, PORTA = 0; DDRB = 0x08, PORTB = 0xF7; DDRC = 0x8F, PORTC = 0x70 then |= 0x02;
DDRD = 0xB0, PORTD = 0x07` (`main_exit.c:64-72`). "Pull-up" = internal (PORTx = 1 on an input).
Directions and pull-ups are **[C]**; the external function is tagged per row.

| Pin | Dir | Pull-up | Function | Evidence | Tag |
|---|---|---|---|---|---|
| PA0 ADC0 | in | no | throttle, controller socket 1 (id 0) | `word_cycle.c:138-140` | C (id), I (socket no.) |
| PA1 ADC1 | in | no | throttle, socket 2 (id 1) | idem | C / I |
| PA2 ADC2 | in | no | throttle, socket 3: id 2, or id 4 when a receiver is present | `word_cycle.c:135-147` | C / I |
| PA3 ADC3 | in | no | throttle, socket 4: id 3, or id 5 when a receiver is present | idem | C / I |
| PA4 | out | — | start lamp L1 (high = on) | `batch_15xx_1axx.c:329-354` | C order, I polarity |
| PA5 | out | — | start lamp L2 | idem | C / I |
| PA6 ADC6 | in | no | supply-side voltage sense (overcurrent reference) | `batch_15xx_1axx.c:158-166` | C use, I meaning |
| PA7 ADC7 | in | no | rail-side voltage sense: overcurrent + back-channel receiver | `batch_15xx_1axx.c:49-65, 158-166` | C use, I meaning |
| PB0 | in | yes | key matrix return: key 8 (CODE) in group A; "real fuel" switch contact in group B | `rank_tracker.c:137, 149-155` | C |
| PB1 | in | yes | accessory detect, "lap counter connected" (status bit 8 = PB1 level; with the pull-up an empty jack reads high unless the board pulls it down: polarity M) | `cmd_status_frame.c:67`, `rails_emitter.c:121, 220`, `state_machine.c:807` | C use, I meaning |
| PB2 INT2 | in | yes | receiver data line B (contact 1 of socket 1 or 2) | `isr_batch2.c:257-302` | C / I |
| PB3 OC0 | out | — (0 idle) | 38.10 kHz sync burst to the sockets' contact 6, once per cycle | `parser_settings.c:52`, `isr_batch2.c:144-198` | C waveform, I destination (HPI, Pico README) |
| PB4..PB7 | in | yes | lane buttons of sockets 1..4 (low = pressed); PB6/PB7 also ids 4/5 | `word_cycle.c:140, 146` | C |
| PC0 | out | — | key matrix group select (1 = group A keys 5-8, 0 = group B keys 1-2 + fuel switch) | `rank_tracker.c:131-138` | C |
| PC1 | out | — (1) | set high at boot, never touched again, 0 in power-down | `main_exit.c:72` | C; function M |
| PC2 | out | — | start lamp L4 | chase / countdown | C / I |
| PC3 | out | — | start lamp L5 | idem | C / I |
| PC4 | in | yes | key return: key 5 (SPEED) group A, key 1 (PACE/ESC) group B | `rank_tracker.c:134, 140` | C |
| PC5 | in | yes | key return: key 6 (BRAKE) group A, key 2 (START) group B | `rank_tracker.c:135, 141` | C |
| PC6 | in | yes | key return: key 7 (FUEL) group A; "fuel" switch contact group B | `rank_tracker.c:136, 142-148` | C |
| PC7 | out | — | start lamp L3; also the lamp lit in idle/race and blinked in fault sleep | `state_machine.c:237-250`, `batch_15xx_1axx.c:95-104` | C / M (why) |
| PD0 RXD | in | yes | serial from the PC UNIT socket | `setup.c` | C |
| PD1 TXD | out (USART) | — | serial to the PC UNIT socket | idem | C |
| PD2 INT0 | in | yes | receiver data line A (contact 1 of socket 1 or 2) | `isr_batch2.c:211-250` | C / I |
| PD3 INT1 | in | no | lap sensor B, rising edges, idle low | `isr_batch1.c:85-101`, `timer2_tick.c:142` | C |
| PD4 OC1B | out | — (0) | **rail data + track power switch**: high = rails powered | `main_loop.c:152-173` | C waveform, I polarity |
| PD5 | out | — | 150 ms pulse at race start when PB1 is high (external lap counter start?) | `state_machine.c:807-809`, `batch_15xx_1axx.c:209-213` | C / G |
| PD6 ICP1 | in | no | lap sensor A, rising edges, idle low | `isr_batch1.c:64-80`, `timer2_tick.c:123` | C |
| PD7 OC2 | out | — | speaker (1000 / 500 Hz) | `setup.c:14-32` | C |

Notes:
- PC2..PC5 are the JTAG pins and PB5..PB7 the ISP pins: used as GPIO, so JTAGEN must be off [I].
- No pin for the pit lane adapter and none for the Check Lanes: both talk over the rails (§3.7) [C].
- Socket contacts (HPI/Pico README, consistent with the code): 1 data (receiver → CU, 1 kΩ pull-up),
  2 ground, 3 supply ~4.4 V, 4 lane button, 5 throttle wiper, 6 sync burst [I].

## 3. Rail transmission

### 3.1 The transmitter [C]

State (`main_loop.c:39-67`): `tx_shift_reg` 16-bit at **0x03D6/0x03D7** (sent LSB first),
`tx_bits_left` at **0x03DF** (data bits still to send; **0xFF = word finished**, polled by `main`),
`tx_period` at **0x021A** (OCR1A of the gap after the current word).

`rail_tx_shift_isr` (TIMER1_COMPB, `main_loop.c:152-173`) runs once per Timer1 period at
TCNT1 = OCR1B, i.e. **50 µs before the next period starts**, and only chooses the output mode of the
next period; the hardware makes the edges (no jitter from interrupt latency):

```c
c = tx_bits_left;
if (c == 0) {                                  // the last data bit is on the wire
    if (TCCR1A & 0x20) TCCR1A = 0x23;          // next period non-inverting
    OCR1A = tx_period;  OCR1B = OCR1A - 50;    // next period = the gap
    tx_clock_snap = tick_clock32;              // ms clock at the end of this word
} else {
    if (TCCR1A & 0x20) TCCR1A = (v & 1) ? 0x23 : 0x33;   // COM1B 10 = bit 1, 11 = bit 0
    tx_shift_reg = v >> 1;
}
tx_bits_left = c - 1;                          // 0 -> 0xFF tells main the word is done
```

`if (TCCR1A & 0x20)`: when the output is disconnected (track off, §6) the ISR keeps shifting and
timing but leaves the pin alone.

**0x01B0..0x01B3 and 0x0412..0x0415 are not TX buffers** (the notes at `firmware-notes.md:36-40`
say "copies the next 2 words"): 0x01B0 is `tick_clock32`, the 1 ms clock; 0x0412 is
`tx_clock_snap`, its copy taken at the end of every word, used to timestamp back-channel sensor
reports (§3.7) [C].

### 3.2 Line coding [C timing, I polarity]

Fast PWM mode 15, 1 µs per count. In a bit period (TOP = OCR1A = 100, OCR1B = 50):

| Period | COM1B | PD4 (OC1B) |
|---|---|---|
| data bit = 1 | 10 (`0x23`) | high counts 0-50 (51 µs), low 51-100 (50 µs): **falling edge mid-bit** |
| data bit = 0 | 11 (`0x33`) | low 51 µs, high 50 µs: **rising edge mid-bit** |
| gap (TOP = P, OCR1B = P − 50) | 10 | high P − 49 µs, then low the last 50 µs |

- **Bit period 101 µs**, half bits 51/50 µs, mid-bit edges exactly 101 µs apart. Boundary edges
  appear only between two equal bits (standard Manchester) [C].
- **Start bit = 1**: its first half is the end of the high gap, its mid-bit edge is the gap's
  compare match (P − 50 µs into the gap), its second half the last 50 µs of the gap. The data bits
  follow: first data mid-edge 101 µs after the start edge [C].
- After the last data bit the next period is the gap (COM 10: high from its first count) [C].
- **Polarity on the rails [I, high confidence]**: PD4 high = rails powered. The gap (6.3–6.8 ms of
  every 7.5) is PD4 high and must be powered for the cars to run; the fault state disconnects OC1B
  and leaves PD4 = PORTD4 = 0, which must be "off". Hence: **idle = powered; bit 1 = powered first
  half, cut second half; bit 0 = cut, then powered.** The level of the hw5 gate driver output is [M].

Word timing (`main_loop.c:176-200`, `word_cycle.c:301-319`, `cmd_dispatcher_word_composer.c:113`):

| Word | Data bits N | Gap after it, OCR1A = P | Period = P + 1 + 101·N (start edge to start edge) |
|---|---|---|---|
| controllers 0-5, pace 7 | 9 | 6600 (0x19C8) | **7510 µs** |
| programming word (id 6) | 12 | 6300 (0x189C) | **7513 µs** |
| active word (ids 8, 9) | 7 | 6800 (0x1A90) | **7508 µs** |
| acknowledge word (id 9 variant) | 8 | 6700 (0x1A2C) | **7509 µs** |
| firmware stream (op_mode 2, §3.6) | 14 | 2100 (0x0834) | 3515 µs |

Cycle = 6 × 7510 + 7510 + 7513 + 2 × 7508 = **75 099 µs**, matching the 75.1 ms measured in the
emulator (`controller_interfaces/pico/test_pulse.py:26`). The sibling `hw8/docs/v339-logic.md` §0.1
counts the start bit as a full 101 µs period (7611 µs, 76.1 ms): the ISR trace above gives N bit
periods + 1 gap period, with the start bit inside the gap [C].

Each word's P was chosen so all words last ≈ 7.51 ms: the designers kept a fixed word grid [I].
Ordering detail: the end-of-word ISR loads OCR1A = P into the buffer; `rail_cycle_service` writes
OCR1A = 100 back at its end (`main_loop.c:147`), which must land after the last bit's TOP latched P.
It does, since that function runs three ADC conversions (≥ 78 µs) first [C/I].

### 3.3 The 10-word cycle [C]

`cycle_next_table` at SRAM **0x0062** = `{4, 5, 8, 6, 1, 2, 7, 9, 3, 0}` (`data.c:17`) is a
*next-id* table, not a sequence: `cycle_idx = table[cycle_idx]` (`word_cycle.c:110-112`). From 0 it
gives **0, 4, 1, 5, 2, 8, 3, 6, 7, 9**.

| id | Word | Bits (with start) | Built by |
|---|---|---|---|
| 0..5 | controller (CAR0..CAR5) | 10 | `slot_word_compose(id, unk_217)` |
| 6 | programming word **PRG** | 13 | inject queue, or idle status word |
| 7 | pace-car word **PG** (address 7) | 10 | `slot_word_compose(7, unk_217)`, then the state machine runs |
| 8 | **ACT** (active controllers) | 8 | bitmap |
| 9 | **ACT**, or **ACK** (reply acknowledge) | 8 or 9 | bitmap or `reply_seen_mask` |

Starting at id 6 the wire order is **PRG(6), PG(7), ACT(9), CAR0, CAR4, CAR1, CAR5, CAR2, ACT(8),
CAR3** — exactly the community order "PRG, PG, ACT, CAR0, CAR4, CAR1, CAR5, CAR2, ACT, CAR3". The
notes' "word 6 pace / 7 programming / 8-9 controllers 6-7" (`firmware-notes.md:67-72`) is wrong.
The ghost car (address 6) has **no word of its own**: only address 7 gets a PG word.

What happens in the gap after each word (`main_loop.c:83-149`; positions counted from PRG = 0):

| Pos | Word just sent | timers_update | Back-channel probe (§3.7) | Word composed | ADC channels |
|---|---|---|---|---|---|
| 0 | PRG (6) | – | – | PG (7) + **state machine** | 7, 6, 7 |
| 1 | PG (7) | yes | – | ACT (9) | 0, 6, 7 |
| 2 | ACT (9) | – | yes (addr 7) | CAR0 | 2, 6, 7 |
| 3 | CAR0 | yes | yes (0) | CAR4 | 1, 6, 7 |
| 4 | CAR4 | – | yes (4) | CAR1 | 3, 6, 7 |
| 5 | CAR1 | yes | yes (1) | CAR5 | 2, 6, 7 |
| 6 | CAR5 | – | yes (5) | CAR2 | 6, 6, 7 |
| 7 | CAR2 | yes | yes (2) | ACT (8) | 3, 6, 7 |
| 8 | ACT (8) | – | yes (addr 6) | CAR3 | 4, 6, 7 |
| 9 | CAR3 | yes + **sync burst** + idle countdown | yes (3) | PRG (6) | 5, 6, 7 |

- The first ADC channel is the one of the controller composed **one word later**
  (`table[next]`, ids ≥ 4 minus 2: `main_loop.c:123-131`), so a throttle is ~7.5 ms old when
  composed and goes out ~6.6 ms after that [C].
- `timers_update` runs every second word: **15.02 ms tick** (beep durations, `delay_ticks`, fault
  countdown, PD5 pulse) [C].
- The overcurrent check runs in every gap (§6) [C].

### 3.4 Word formats, wire order [C]

All words: `tx_shift_reg` shifted **LSB first** after a start bit 1. Tables list the bits after the
start bit, first on the wire first.

**Controller word, ids 0-5** (`cmd_dispatcher_word_composer.c:81-115`):

| Wire bit | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 |
|---|---|---|---|---|---|---|---|---|---|
| Field | R2 | R1 | R0 | SW | G3 | G2 | G1 | G0 | TA |

- R2..R0 = id (address, **MSB first**). G3..G0 = throttle 0..15, MSB first.
- **SW = 1 when the lane button is released, 0 when pressed** (the slot stores the raw PINB level,
  `word_cycle.c:140`, and the C/receiver paths invert to match, `:126, :129`).
- **TA = 1 iff the fuel switch is on (fuel or real contact) AND no pit-lane adapter has announced
  itself** (`:87`: `w = (!(btn_c6_held || btn_b0_held) || ta_off_flag) ? 0 : 1`; `ta_off_flag` =
  0x020F, set by the adapter's back-channel reply at power-up, §3.7). Its meaning for the car: [M].
- When `unk_217` (0x0217) ≠ 0 the **alternate pair** `{throttle_alt (+4), sw_alt (+5)}` replaces
  `{throttle, sw}` (`:89-97`). It is set during the start countdown, false-start penalty, car-code
  programming and the first 0.7 s after an overcurrent retry; values 0/1, or throttle 3 for a false
  starter (`state_machine.c:390-398, 300, 870-878, 906`; `batch_15xx_1axx.c:227-230`) [C].
- Worked example: address 2, throttle 8, button released, TA 0 → `1 | 0 1 0 | 1 | 1 0 0 0 | 0`.

**Pace-car word, id 7** (same composer, `word_cycle.c:259-272`): R2..R0 = **1 1 1**, then:
- G3 **toggles every cycle** (0x8 ↔ 0x0: `if (v & 8) v = 0; else v = 8;`), G2 = 1,
  **G1 G0 = 1 1 while the state machine is in state 23** (PACE/ESC pressed from idle) **else 0 0**;
- SW = slot 7's `sw` byte, never written, cleared by crt (`.bss` 0x006C-0x0416) → **0**;
- TA as above; in alternate mode G = 0000, SW = 1 (`state_machine.c:397-398`).
- What the pace car does with these bits: [M]. hw8's "lane bit = go back to the pits" is not V339.

**Programming word PRG, id 6** (`batch_15xx_1axx.c:125-133`, `word_cycle.c:276-298`): 12 bits
`(address << 9) | (command << 4) | value`, sent

| Wire bit | 1-4 | 5-9 | 10-12 |
|---|---|---|---|
| Field | V0 V1 V2 V3 | C0 C1 C2 C3 C4 | A0 A1 A2 |

(every field LSB first). Example `J0492?` (speed 9 for address 2, repeat 2): `1 | 1 0 0 1 | 0 0 0 0 0
| 0 1 0` on two consecutive cycles.

**Idle PRG** (inject queue empty, `word_cycle.c:283-296`): never silent. Command **4**, address =
`pace_idx` round robin 0, 1, 2, 3, 4, 5, value = that slot's status nibble `& 0x0F` if
(`ta_off_flag` and the real-fuel contact) else `& 0x08`. Status: bit 3 = tank empty or car held at
the pit speed limit, bits 0-2 = tank gauge 0..7 (`word_cycle.c:218-250`). Example, address 3, status
0: `1 | 0 0 0 0 | 0 0 1 0 0 | 1 1 0`.

**ACT, ids 8 and 9** (`word_cycle.c:307-319`): 7 bits

| Wire bit | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|
| Field | A0 | A1 | A2 | A3 | A4 | A5 | P |

An = 1 if slot n's **throttle ≠ 0** (the real one, even in alternate mode; the lane button alone does
not count). **P = (number of active slots) & 1** (`w = (cnt << 6) | acc`, only 7 bits sent).
Example: slots 0 and 3 active → `1 | 1 0 0 1 0 0 | 0`.

**ACK, id 9 only** (`word_cycle.c:302-306`): when `reply_seen_mask` (0x0401) ≠ 0, word 9 becomes 8
bits = the mask, LSB first: bit k = a valid back-channel frame followed word k (k = 0..5), bit 6 =
after ACT 8, bit 7 = after ACT/ACK 9; gap 6700. The mask is then cleared. Word 8 is always ACT.

**Firmware stream words (op_mode 2)**: 14 bits, see §3.6.

### 3.5 What feeds each word [C]

Slot records, 16 bytes at **0x021C + 16·id** (`word_cycle.c:61-75`):

| Off | Field | Off | Field |
|---|---|---|---|
| +0 | throttle (0..15; slot 7: pace bits) | +7..8 | period P of the gap after the word |
| +1 | sw (1 released) | +9..10 | fuel left (controllers), 0xFFFF for ids ≥ 6 |
| +2 | status nibble (§3.4 idle PRG) | +11 | tank level 0..14 (`?` fuel) |
| +3 | press edge | +12 | in-pit flag (back channel code 1) |
| +4/+5 | alternate throttle / sw | +13 | pit accumulator |
| +6 | bit count N | +14..15 | **the composed word** |

`rail_cycle_service` (`main_loop.c:133-144`) copies `word`, `bit_count`, `period` of the id just
composed into the shifter. `slots_init` (`main_loop.c:176-200`) sets period 6600 and the alternate
pair 0/1 for all ten, then slot 6 = 12 bits / 6300, slots 8-9 = 7 bits / 6800.

1. **`slot_word_compose`, FUN_code_03aa, 0x0754** — the only 9-bit composer: controllers 0-5 and the
   pace word, into `+14`, with `+6 = 9` (`cmd_dispatcher_word_composer.c:81-115`).
2. **`word_cycle_step`, 0x2A4E** — picks the inputs (§4.1), applies the fuel/pit limits (throttle
   capped at 10 when the tank is empty or the car is flagged in `car_arm_mask`), stores
   throttle/sw, calls the composer; fills PRG, ACT and ACK directly (`word_cycle.c:106-322`).
3. **Inject queue** (PRG source), `inject_queue_push(a, value, repeat)` (`batch_15xx_1axx.c:125-133`):
   32 words at **0x01BD + 2·i** = `(a << 4) | (value & 0xF)` with `a = command | address << 5`,
   repeat counts at **0x03E0 + i**, write index 0x01BB, read index `inject_tail` 0x03DE. One PRG slot
   sends the head word; after `repeat` consecutive cycles it moves on (`word_cycle.c:278-282`). No
   overflow check: a 33rd pending word overwrites the oldest.
   Pushed by: `J` (`cmd_prog_car.c:25`), the state machine (start lights 0xF0, 0xF3, 0xF4, levels,
   code), fuel/pit logic (command 5, 10), lap logic (command 8, 9, positions 6, lap count 0xF1/0xF2).
4. **`update_stream_step`, FUN_code_0d2e, 0x1A5C** — **not a controller composer**. It runs only in
   `op_mode == 2` (firmware stream, §3.6) and writes `tx_shift_reg` directly with 14-bit words; the
   "`~throttle`" of the notes is `~byte` of the update data buffer at 0x007B
   (`batch_15xx_1axx.c:415-417`), filled by `update_frame_decode` from the serial `E` frames.
5. The second queue, **0x0094** (32 × 2 bytes, indices 0x00D4/0x00D5), is the **beep queue**
   (tone, duration), not display telegrams (`controllers_misc.c:52-66`).

### 3.6 Firmware stream mode (op_mode 2) [C]

`G` with a parameter other than 0x12 in state 5 (`state_machine.c:262-272`): rails off
(`adc_fault_flag = 1`), slot 0 reprogrammed to 14 bits / P = 2100 / word `(g << 9) | 0xFF`,
`op_mode = 2` (never cleared but by reset). Then each main-loop pass calls `update_stream_step` +
`adc_sample_channels(0)` only: no controller words, no burst, no back channel. After `delay_ticks`
0x42 (66 × 14 ms ≈ 0.9 s) rails on and a stream of 14-bit words every **3515 µs**: header
`(g << 9) | 0xFF`, data `0x0200 | ~byte`, fillers `0x0200`, idle `0x1E00`, checksum
`~sum` (`batch_15xx_1axx.c:357-451`). It power-cycles the track, then broadcasts a data image to
something on the rails; which device: [M]. Out of scope for a race port.

### 3.7 Rail back channel (pit lane adapter, Check Lanes) [C mechanism, I meaning]

After words **0-5, 8, 9** (not after PRG and PG), if the rail output is on, `reply_phase = 1` and
`reply_addr` = the word id (8 → 6, 9 → 7) (`main_loop.c:112-119`). `rail_reply_rx_step`
(`main_loop.c:239-348`), with TCNT1 counting µs from the start of the gap (= end of the word's
last bit):

- **Probe** (`rail_reply_bit_read`, `batch_15xx_1axx.c:49-65`): `TCCR1A &= 0xCF` → OC1B
  disconnected → PD4 = 0 → **rails released/unpowered** for the 9 fast conversions of ADC7
  (≈ 40–55 µs), then COM1B reconnected (PD4 high again). Bit = 1 if **≥ 5 of 9 samples ≥ 0x33**
  (51/1024 of AREF): a device holds the rail up while the CU lets go.
- **Start**: one probe at TCNT1 ≥ **2369 µs** (no upper bound). 0 → done (so **every** such gap has
  one ~40 µs dip at ≈ 2.37 ms even with no accessory). 1 → frame follows.
- **Bits 0..13**: bit k is sampled once TCNT1 > 2368 + 256·(k+1) µs and aborted if past
  2418 + 256·(k+1) (50 µs lateness allowed): nominal **t0 + 256·(k+1)**, last window ends at 6003 µs,
  before the next start edge (≥ 6551 µs). Bits 0-4 and 13 are always probed; **bits 5-12 only if
  `unk_1bc` (0x01BC) ≠ 0** (else no probe, value 0). If bits 0-4 are all 0 the frame is dropped.
- **Frame** (16-bit `reply_bits` 0x0215): bit 13 must be 1 (else dropped). Bits 0-1 = sensor
  channel c (0 = none); bits 2-4 = code; bits 5-12 = age t in ms. On a valid frame:
  `reply_seen_mask |= 1 << reply_addr` (→ ACK word); in the 0.5 s power-up window
  (`start_window_ticks` 0x21 ticks) and only after word 0: bit 0 → **`ta_off_flag = 1`** (status
  "pit lane adapter connected"), bit 1 → **`unk_1bc = 1`** (extended frames); in state 2: code 10
  beeps; otherwise code 1 → slot +12 = 1 ("in pit", refuel; `?` pit mask), 2 → clear bit in 0x020E,
  3 → set 0x020E bit and, if throttle ≥ 11, `car_arm_mask` bit, 4 → `car_arm_mask` bit (pit speed
  limit 10); and if c ≠ 0 (and PB1 low or a host has connected) a **sensor event**:
  `cars[addr].time = tx_clock_snap − t`, channel c (`main_loop.c:337-344`) → reported to the host as
  sector c (§5.5). Sectors 2/3 come from here, or from the CU's own sensor when EEPROM byte 23
  reassigns it (§5.4).
- Device identity: the protocol docs call status bit 4 "pit lane adapter connected" and it is
  `ta_off_flag` (`cmd_status_frame.c:65-66`) [I]. How the device drives the rail: [M].

### 3.8 Car address coding ("Code" key) on the rails [C]

`hw8/README.md` lists it as unknown. V339 (`state_machine.c:385-399, 444-557`), one step per
75.1 ms cycle, all controller words in alternate mode (throttle 0, SW 1) except the target:
1. CODE in idle: lamps choose 1..3 (`seq_step`, more CODE presses), ESC aborts.
2. Target = the only controller with its lane button pressed and no throttle anywhere.
3. Target word SW = 0, 1, 0, 1 (four cycles), lamps L1, L1+L2.
4. **Rails off 33 ticks (≈ 0.5 s)**, then on (`adc_fault_flag` 1 then 0, states 16-17).
5. `seq_step` times: wait ≈ 0.5 s, target SW = 0, 1, 0, 1; lamps L3, L4, L5; then back to idle.

## 4. Controller input acquisition

### 4.1 Sources and priority, per id 0..5, once per cycle (`word_cycle.c:121-152`) [C]

1. **`C` table** (0x00DD + id, `cmd_ctl_table.c:15-27`): value = `char − '0'` | 0x10 if lane '1';
   non-zero = driven: throttle = low nibble, SW = !(bit 4). `'P'` gives 0x20 (driven, throttle 0).
   Expires 60 controller words = **10 cycles = 751 ms** after the last `C` (`ctl_table_stamp` 0x3C,
   `word_cycle.c:168-172`).
2. **Receiver table** (0x0180 + id): `0x80 | SW << 4 | throttle` from the decoder (§4.3), SW = 1
   pressed; **consumed** (cleared) at each composition (`:166`), so a receiver must send each
   address once per cycle.
3. **Analog socket** (§4.2), or "absent" = throttle 0, SW 1.

Then: any throttle or pressed button reloads the 19.5-min idle timer (§7.4); press edge stored.

### 4.2 Analog sockets [C, volts M]

- ids 0, 1: always ADC0/ADC1 + PB4/PB5. ids 2, 3: ADC2/ADC3 + PB6/PB7 **only while no receiver is
  present**, else absent. ids 4, 5: ADC2/ADC3 + PB6/PB7 **only while a receiver is present**, else
  absent (`word_cycle.c:132-151`). So hw5 has **4 wired sockets**; sockets 3-4 become addresses 5-6
  (ids 4-5) when a receiver is detected — what the CU manual says (Pico README).
- Scaling (`adc_to_throttle_level`, `batch_15xx_1axx.c:174-186`, 10-bit ADC):
  `level = ADC ≤ 30 ? 0 : min(ADC − 30, 255) >> 4` → level 0 for ADC ≤ 45, level k (1..14) for
  ADC ∈ [30 + 16k, 45 + 16k], **level 15 for ADC ≥ 270**. Monotonic increasing; no dead band beyond
  that, no filtering, no "unplugged" detection. If AREF = 5.0 V [G]: 0.22 V → level 1, 78 mV per
  step, 1.32 V → 15. AREF and the socket front end: [M].
- Sampled once per word, ~7.5 ms before its use (§3.3); button = raw PINB bit (pull-up, 0 =
  pressed) read at composition, no debounce (one sample per 75 ms).

### 4.3 Receivers (WIRELESS+, legacy IR): sync burst, presence, word decoder [C]

**Sync burst** (`parser_settings.c:35-53`, `isr_batch2.c:144-198`), once per cycle at the start of
the gap after **CAR3** (just before PRG): PB3 toggles at 38.10 kHz for 60 matches (30 periods,
787.5 µs), is off for 60 (787.5 µs), toggles 40 (20 periods, 525 µs): **2100 µs**, then forced low.
The receiver interrupts are off during it (CU deaf); a word in progress is lost.

**Presence**: at the end of the burst (`isr_batch2.c:157-174`) INTF0 (any edge on PD2 during the
burst) steps an up/down counter 0..3 at 0x018F, INTF2 (falling edge on PB2) one at 0x018A. Reaching 3
sets `ctl_edge_flags` (0x018E) bit 1 (PD2) / bit 0 (PB2); falling back to 0 clears it. A receiver
signals itself with a short low pulse (≈ 250 µs, Pico README) during the burst. Any bit set =
"receiver present" (§4.2 remap; state 5 beeps + lamp show on a new flag, `state_machine.c:275-283`).

**Word decoder** (`isr_batch2.c:211-302`, Timer0 at 8 µs per count; both lines identical):

| Phase | Event accepted | Action | Timeout (OCR0) |
|---|---|---|---|
| 0 | edge with line **low** | t = 0; **other line's interrupt off**; OCIE0 on | 125 → 1000 µs |
| 1 | edge with line **high** (end of start pulse) | t = 0 | 157 → 1256 µs |
| 2 | any edge **≥ 912 µs** after the rise | shift in the level after the edge; t = 0 | 97 → 776 µs |
| ≥ 3 | any edge **≥ 392 µs** after the last accepted one | shift in level; phase++ | 776 µs |
| timeout | OCR0 match | publish `phase` and the shift register, re-arm both lines | — |

Earlier edges are ignored (Manchester boundary edges at 250 µs). The bit is **the level after the
mid-bit edge** (rising = 1). Phase 10 = 8 bits, 9 = 7 bits; anything else is dropped
(`ctl_pulse_decode`, `controllers_misc.c:120-154`, polled by `main`):

| Bit (arrival order) | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| Field | a1 | a0 | G3 | G2 | G1 | G0 | SW (1 = pressed) | a2 |

7-bit words: same without a2 (= 0). Stored `ctl_rx_table[a] = 0x80 | SW << 4 | G` for a = 0..7
(6, 7 never read). Nominal sender timing (slotbaer, Pico): start low 500 µs, first mid-edge 1000 µs
after the rise, then 500 µs per bit, ≈ 5.8 ms until published. A receiver must deliver address a
before its composition, ≈ pos(a) × 7.51 ms after the burst start with pos = 3, 5, 7, 9, 4, 6 for
a = 0..5 (§3.3); the Pico sends 13 ms ahead.

## 5. Lap sensors

### 5.1 Inputs [C]

Two inputs, **A = ICP1/PD6** (`lapsense_a_isr`, `isr_batch1.c:64-80`) and **B = INT1/PD3**
(`lapsense_b_isr`, `:85-101`), both **rising edge**, no pull-up, **idle low** (a high level counts as
"car still there", `timer2_tick.c:123, 142`). Both report **sector 1**: they are the two lanes of
the start/finish sensor, not finish + Check Lane [C for the sector, I for "two lanes"].

### 5.2 Decoding the car's IR code [C]

```c
t = TCNT2;                                   // 4 µs per count
d = (uint8_t)(t + 8 - last) >> 4;            // period in 64 µs units, rounded
if (seen && d == prev && d != 0) { disable this input's interrupt; car_id = d; }
else prev = d;   seen = 1;   last = t;   rearm = 5;
```

- **Address = (d − 1) & 7**: period **64 µs × (address + 1)**: 0 → 64 µs (15.6 kHz), 1 → 128,
  2 → 192, 3 → 256, 4 → 320, 5 → 384, 6 (ghost) → 448, 7 (pace) → 512 µs. d = 9..15 (576-960 µs)
  alias to 0..6; d = 0 rejected.
- Accepted interval for d: **64d − 32 … 64d + 28 µs** (4 µs steps). When the polled `TCNT2 += 6`
  falls between the two edges the measure is 24 µs long, i.e. true period 64d − 56 … 64d + 4.
- Detection = **two consecutive equal periods** (3 rising edges, ≈ 2–3 periods after arrival).

### 5.3 Lock and re-arm [C]

After a detection the input's interrupt stays off. Every 1 ms tick (`timer2_tick.c:121-157`): if an
edge flag (ICF1 / INTF1) is set or the pin is high, clear the flag, `rearm = 5`; else `rearm--`; at
0: interrupt back on, the 5-byte state (0x01A6.. / 0x01AB..) cleared. So **one detection per
passage**, re-armed after **≈ 5 ms without IR**. The same countdown also resets a half-done
measurement after 5 quiet ms.

### 5.4 Detection to event [C]

On the next 1 ms tick (`timer2_tick.c:78-119`): `cars[addr].time = tick_clock32` (ms),
`armed_chan = 1` (sector 1). Variants: in state 2 with `unk_1bc`: the pass sets
`cfg_slot_default` (EEPROM, the CU sensor's sector number 0..3) and beeps; with `unk_1bc` and PB1
low the CU sensor reports sector `cfg_slot_default` instead of 1; **lane mode** (`J` word 0xF5 value
≠ 0, `prog_mode_param` 0x00E8): input A → car 0, input B → car 1 whatever the code.

### 5.5 Event processing (`rail_events_process`, `rails_emitter.c:108-232`) [C]

One car per main-loop pass, round robin over 8 (up to ~60 ms latency; a second detection of the same
car before its turn overwrites the first). Kept if `armed_chan ≠ 0`, not excluded by `:`, and
(fuel ≠ 0 and not pit-flagged, or PB1 high). Lap logic (laps, best lap, beeps, PRG words 8/9)
only if ≥ **501 ms** (0x1F5) since that car's previous event; **every kept event goes to the
host ring** anyway: 8 records × 6 bytes at 0x00E9 `{car 0..7, ms (u32 LE), sector − 1}`, free
marker car = 8; `?` sends car + 1, the time, sector = byte + 1 (`cmd_status_frame.c:95-104`).

## 6. Track power and overcurrent

### 6.1 The switch [C / I]

Track power is **the rail data pin itself**: COM1B connected = rails follow the Manchester
waveform (powered in the gaps); COM1B disconnected (`TCCR1A &= 0xCF`) = PD4 held low = off.
`adc_sample_channels` sets it every word from `adc_fault_flag` (0x03DB): set → off, clear → on
(`batch_15xx_1axx.c:167-170`). Powered from `rail_tx_init` at boot (no soft start).

### 6.2 Detection (`batch_15xx_1axx.c:158-166`) [C, volts M]

Once per word (every 7.5 ms), right after the word, while powered, on the ADC6/ADC7 samples just
taken:

```c
if (TCCR1A & 0x20)                                   // rails on
    if (ADC6 > ADC7 + 70 || ADC7 < 100) {            // 10-bit counts, AREF
        adc_fault_flag = 1; lights_pattern = 0x20; countdown = 1; sm_state = 4;
    }
```

ADC6 − ADC7 = drop across the switch/shunt (overcurrent); ADC7 < 100 = rail collapsed (short) [I].
**0x0410/0x0411 is the ADC7 result, not a threshold** (notes `firmware-notes.md:113`). One sample over
→ cut (no filter, no count). Effective blanking: the first check comes one word (~7.5 ms) after a
power-on. Reaction ≤ 7.5 ms + one ADC round; any faster limit is analog hardware [M].

### 6.3 Cut and retry (`timers_update`, `batch_15xx_1axx.c:214-254`) [C]

- Rails off at once; state machine back to idle (state 4): a running start sequence is abandoned.
- Every 16 timer ticks (16 × 15.02 = **240 ms**) `lights_pattern` steps down from 0x1F with a 1 kHz
  beep (≈ 90 ms) and its 5 bits on the lamps (bit 4 → L1 … bit 0 → L5): a binary countdown.
- At 3 (**tick 449, ≈ 6.74 s** after the cut): `adc_fault_flag = 0` → rails back on (next word),
  `unk_217 = 1` → every controller word sends throttle 0 / SW 1 (cars powered but held).
- At 0 (**≈ 7.46 s**): normal words again, lamps L5 off, L3 on.
- Still shorted → tripped again one word later → same cycle, **no retry limit**.
- EEPROM byte 25 (`cfg_keep_awake`, `prog_buf[17]`) ≠ 0 disables this automatic restore (rails stay
  off until the code procedure or a reset) and the idle power-off (§7.4).

### 6.4 Other deliberate cuts [C]

Manchester half bits (data = power dips); back-channel probes (~40 µs, ≥ 8 per cycle); car code
procedure (≈ 0.5 s, §3.8); firmware stream (≈ 0.9 s, §3.6); power-down sleep.

### 6.5 The "6 cars" limit [C]

The overcurrent logic does not count cars: its threshold is a voltage drop of 70 counts. The limit
of six driven cars is the word cycle: six controller words (ids 0-5), one pace word (address 7), none
for the ghost car (address 6); lap timing covers 8 addresses (`cfg_car_count` 6/8). How many cars
fit under the 70-count drop on hw5 hardware: [M].

## 7. Lights, keys, speaker, switches, EEPROM

### 7.1 Lamps [C order, I polarity]

L1..L5 = **PA4, PA5, PC7, PC2, PC3**: chase order (`batch_15xx_1axx.c:329-354`), countdown order
(`state_machine.c:799-830`), level bars (`:359-382`). Driven individually: counts, binary countdown
(§6.3), chase during EEPROM writes, blinking per false starter (L1, L2, L4, L5, L3 for slots 0, 1,
2, 3, 4-5: `state_machine.c:884-911`), odd/even blink. Idle and race: only **PC7 on**
(`state_machine.c:237-250`, state 30); fault sleep blinks PC7 75 ms every 4 s
(`batch_15xx_1axx.c:95-104`). High = lit assumed [I]; why PC7 is the idle lamp [M].

### 7.2 Keys and switches (`buttons_scan`, `rank_tracker.c:128-157`) [C]

2 × 4 matrix: PC0 high (group A), 2 µs settle (16 NOPs), read PC4/PC5/PC6/PB0 → keys **5 SPEED,
6 BRAKE, 7 FUEL, 8 CODE**; PC0 low (group B) → PC4 **1 PACE/ESC**, PC5 **2 START**, PC6 = **fuel**
contact (`btn_c6_held`, 0x01B5), PB0 = **real fuel** contact (`btn_b0_held`, 0x01B4). Low = active.
Priority 2 > 1 > 8 > 7 > 6 > 5. The two contacts read 0 when EEPROM byte 26 (`cfg_btn_enable`) is 0.
Group A is seen while PC0 is high, so its common is driven low by PC0 high (an inverter) [I, M].

Scanned once per state-machine step (75.1 ms) in the states that read keys (1, 2, 3, 5, 7, 11, 23,
24, 32). No time debounce: `button_event_get` (`button_event.c:37-61`) fires on the first scan
with a key, then nothing until one scan with no key; the serial `T` command injects a code when no
key is held. Fuel/real contacts are read on the same scans (status bits 1 and 2: fuel = 1, real = 2).

### 7.3 Speaker [C]

PD7 = OC2, tone 4 = 1000 Hz (~51 % PWM), tone 2 = 500 Hz square, 0 = silence. Queue of 32
(tone, d) at 0x0094 (`controllers_misc.c:52-66`), only if EEPROM byte 20 (`cfg_sound_enable`) ≠ 0.
Duration = d × 10 / 15 timer ticks (integer) of 15.02 ms ≈ **d × 10 ms** (d = 6 → 60 ms,
0x0F → 150 ms, 0x14 → 195 ms, 0x1E → 300 ms) (`batch_15xx_1axx.c:194-206`).

### 7.4 Idle power-off [C]

`idle_timeout` (0x02BC) = 0x3CF0 = 15600, decremented once per cycle (after CAR3) unless EEPROM
byte 25 ≠ 0: **15600 × 75.1 ms ≈ 19.5 min** without key/controller activity → power-down sleep
(§1.7). If the fault flag is set at that moment, PC7 blinks instead; activity then waits for 256
key-free scans and jumps to address 0 (soft reset) (`batch_15xx_1axx.c:111-122`; `fnptr` 0x008E is
`.bss`, so 0).

### 7.5 EEPROM [C]

| Address | Content |
|---|---|
| 1 | 0x55 written before the watchdog reboot into the bootloader (`G` 0x12) |
| 8..19 | tank capacity per address 0..5, u16 LE = level × 1988 (default 0x3E20 = 8 × 1988) |
| 20 | sound enable (default 1) |
| 21, 22 | last speed / brake level index 0..9 (default 9, 9) |
| 23 | sector of the CU's own lap sensor (`cfg_slot_default`, default 1) |
| 24 | car count shown, 6 or 8 (default 8) |
| 25 | auto-restore/auto-off disable flag (default 0) |
| 26 | fuel switch + setting keys enable (default 1) |
| 27 | checksum = sum of bytes 8..26 mod 256 |

Loaded at boot (`main_exit.c:77-81`), defaults rewritten on a bad checksum
(`parser_settings.c:70-81`); saved one byte per cycle in states 8/9 with the chase light
(`state_machine.c:706-726`).

## 8. Porting to the STM32G031 (`firmware/hw8`)

Read: `include/board.h`, `include/hal.h`, `drivers/{rails,controllers,sensors,track,panel}.c`,
`app/rails_words.c`, `app/cu.h` as of 2026-12-05. The cars, receivers and accessories are the same
for both boards: everything **on the rails and on the socket contacts** below is a requirement;
only the MCU-side pin polarity of hw8 is left to measure.

### 8.1 `board.h` knobs, V339 values

| Knob | V339 (hw5) | Change? |
|---|---|---|
| `BOARD_RAIL_HALF_BIT_US 50` | bit 101 µs (51 + 50); 50 gives 100 µs, 1 % short | fine; 50.5 if the timer allows |
| `BOARD_RAIL_IDLE_HIGH 1` | rails **powered** between words | keep, in rail terms |
| `BOARD_RAIL_ONE_RISING 1` | bit 1 = **powered → cut** mid-bit, start bit 1 | **0** (if the pin is high = powered) |
| `RAIL_SLOT_US 7500` (hal.h) | 7510 / 7513 / 7508 / 7509 µs, cycle 75.1 ms | 7510; or per-word gap |
| `BOARD_SENSOR_PERIOD_US {64..512}` | 64 µs × (address + 1) | **confirmed** |
| `BOARD_SENSOR_TOL_US 16` | −32 / +28 µs (half the spacing) | **±30** |
| `BOARD_SENSOR_CONFIRM 3` | 2 equal periods in a row (3 edges) | **2** |
| `BOARD_SENSOR_LOCKOUT_MS 1000` | input locked until 5 ms without IR; no per-car time lock at the sensor (501 ms only gates the lap logic, events still reported) | replace (§8.5) |
| `BOARD_SENSOR_EDGE_FALLING 1` | rising at the MCU pin, idle low | **0**, unless IC3 inverts on hw8 [M] |
| `BOARD_TRACK_LIMIT_MA 8000` | no current reading: drop ADC6−ADC7 > 70 LSB or ADC7 < 100 LSB | calibrate [M] |
| `BOARD_TRACK_INRUSH_MS 100` | ≈ 7.5 ms (first check one word after power-on) | shorter |
| `BOARD_TRACK_TRIP_SAMPLES 1` | 1 sample per 7.5 ms, in the gap | keep 1, sample in the gap |
| `BOARD_TRACK_HARD_LIMIT_MA` | none in firmware | hw8 extra, fine |
| `BOARD_CTRL_RAW_RELEASED/FULL/DEAD_BAND` | `level = min(ADC10 − 30, 255) >> 4`, 0 up to ADC10 45, 15 from 270 | replace by this law on the same volts [M] |
| `BOARD_CTRL_RAW_MIN/MAX` (unplugged) | no such detection | drop, or keep as hw8 extra |
| `BOARD_CTRL_BUTTON_ACTIVE_LOW 1` | pull-up, 0 = pressed | keep |
| `BOARD_CTRL_DATA` (one line) | **two** lines (sockets 1 and 2), one burst output | split |
| `BOARD_PIT_ADAPTER` (pin) | **no pin**: rail back channel | remove |
| `BOARD_SENSOR_CHECKLANE` (pin) | **no pin**: back channel; second pin = lane B of the finish sensor | rename |
| `BOARD_LAP_COUNTER` | PB1, internal pull-up; status bit 8 = PB1 level, so "connected" when **high** — yet an empty jack also reads high unless the board pulls it down | polarity **[M]**; keep: lap words F1/F2 only when PB1 low, PD5 pulse only when high |
| `BOARD_SW_FUEL/_REAL` | two contacts, low = active | keep; don't OR real into fuel for the status |
| `BOARD_BTN_DEBOUNCE_MS 20` | none (one scan / 75 ms, press latch) | fine |
| `BOARD_LIGHT_*` | 5 individual lamps, PC7 lit at idle | see §8.7 |
| speaker | 1000 Hz and 500 Hz only | `hal_beep(1000/500, ms)` |
| `CTL_EXPIRE_MS 750` (cu.h) | 10 cycles = 751 ms | keep |
| `TRACK_RETRY_MS 1000`, `TRACK_MAX_TRIES 5`, `TRACK_OK_MS` | 6.74 s off, 0.72 s throttle 0, unlimited | match or document |

### 8.2 `drivers/rails.c`

1. **Polarity**: start bit and bit 1 = powered first half, cut second half; with idle high this
   is `BOARD_RAIL_ONE_RISING 0`. The default 1 sends a low first half on every start bit.
2. **Edges from a timer output**, as V339 does (ISR only picks the next period's mode, 50 µs
   ahead), if the hw8 rail pin sits on a timer channel [M]; otherwise DMA to BSRR. E.g. TIM1/TIM3 PWM, ARR = 101 µs, CCR = 50.5 µs, the CC ISR flips PWM mode 1/2 or
   CCxP for the next period; or DMA to BSRR. GPIO writes from TIM17 at priority 0 jitter with
   other priority-0 ISRs (the ADC watchdog).
3. **Word period**: V339 has no fixed slot timer; the next word starts P + 1 µs after the
   previous one ends (P per word, §3.2). A 7510 µs grid is close enough for cars [I]; receivers
   time their words from the burst, so keep the period stable (the stock hw8 runs 73.5 ms cycles,
   Pico README).
4. **Back channel** (needed for pit lane adapter, refuelling, Check Lanes, `?` pit mask): after words
   0-5, 8, 9: release the rail at end + 2369 µs, sample the rail voltage ~40 µs (9 samples,
   majority over 51/1024 of hw5 AREF on its divider [M]), then every 256 µs, 15 windows max, rules
   of §3.7. Needs a rail-voltage ADC input on hw8 (board.h has only the shunt) [M]. Without it the
   adapter is never detected: `TA` = fuel switch, no pit, no sectors 2/3.
5. **Burst hook**: the 38 kHz contact-6 burst starts in the gap after CAR3 (§4.3): expose "gap after
   word 3 started" to `controllers.c`.
6. **Off = pin at the off level, timing kept** (V339 keeps shifting): the current
   "ask the app, then return" while off matches.

### 8.3 `app/rails_words.c`

| Item | hw8 now | V339 |
|---|---|---|
| cycle | PRG, PG, ACT, 0, 4, 1, 5, 2, ACT, 3 | same; the first ACT (after PG) may become ACK |
| controller SW | 1 = pressed | **1 = released** (send `!lane`) |
| controller TA | fuel switch on | fuel switch on **and no pit-lane adapter detected** |
| controller during countdown / false start / code / post-fault | `cu.throttle` | alternate pair (0/1, or 3 for a false starter) |
| PG word | `car_word(7, throttle[7], !pace, fuel)` | start, then `1 1 1 0 T 1 P P TA`: T toggles each cycle, P P = 1 1 while pace is out (V339 state 23) else 0 0 |
| ACT | `1, A5..A0, any` with throttle **or lane** | `1, A0..A5, count & 1`, throttle ≠ 0 only |
| ACK | none | first ACT = 8-bit `reply_seen_mask` after valid back-channel frames |
| PRG idle | nothing sent (`PRG_IDLE_LEN 0`) | command 4, address round robin 0..5, value = status nibble (§3.4) |
| PRG format | `1, V0-3, C0-4, A0-2` | **identical** |
| PRG queue | 8 entries + repeat | 32 + repeat (consecutive cycles), same behaviour |

Also V339 caps the throttle at 10 for an empty tank or a pit-flagged car before composing.

### 8.4 `drivers/controllers.c`

1. Socket count: V339 reads **4** analog sockets (ADC0-3, PB4-7); ids 4-5 are sockets 3-4 only when
   a receiver is present (and ids 2-3 then have no analog source). If hw8 has six physical sockets
   [M], it differs from hw5.
2. Throttle law of §4.2 instead of RELEASED/FULL/DEAD_BAND; no "present" for analog sockets
   (`present` in V339 terms = receiver flag only).
3. **Receivers**: emit the 38.10 kHz burst (30 on / 30 off / 20 on periods, 2.1 ms) on contact 6
   once per cycle; ignore the data lines during it but count any edge on each (3-step up/down
   presence filter); then decode both lines with the §4.3 timing and exclusion, store per address
   with a valid flag, consume at composition. Without this a WIRELESS+ receiver cannot drive cars
   (it does not drive the analog contact) [I].
4. Priority `C` table > receiver word > analog; the `C` expiry is 751 ms.

### 8.5 `drivers/sensors.c`

1. Both inputs are **sector 1** (lanes of the finish sensor); sectors 2-3 come from the back
   channel, or from the CU's own sensor when EEPROM byte 23 reassigns it (§5.4).
2. Rising edge at the hw5 pin, idle low; check IC3's polarity on hw8 [M].
3. Bins ±30 µs on 64 µs × (a + 1); detect on 2 equal consecutive periods; aliases d = 9..15 → a = d − 9
   are a V339 quirk, drop them.
4. Lockout: after a detection ignore that input until it has been idle (no edge, input low) for 5 ms;
   no per-car 1000 ms lock (V339 reports every passage; its 501 ms check is lap logic, app side).
5. Timestamp = ms clock at detection (V339 resolution 1 ms, ≤ 1 ms late). Lane mode (`J` 0xF5):
   input A → car 0, B → car 1.

### 8.6 `drivers/track.c` (+ `app/cu.h`)

1. V339 judges a voltage drop and a rail undervoltage, not a current: the mA limit is a hw8 choice
   to calibrate [M]. If a rail-voltage sense exists, add the V339 undervoltage test.
2. Evaluate outside the Manchester low halves and the back-channel probes (V339 samples right after
   each word, rails powered); a continuous analog watchdog on the shunt is fine (no current flows
   while cut), a rail-voltage watchdog would trip on every half bit.
3. Single sample trips; first check ~7.5 ms after power-on.
4. Recovery: off 6.74 s with a beep every 240 ms and the binary lamp countdown, on with throttle 0
   for 0.72 s, unlimited retries, race state back to idle (cu.h's 1 s × 5 tries differs). EEPROM
   byte 25 disables it.
5. Deliberate cuts: car code (0.5 s), stream mode, back-channel probes.

### 8.7 `drivers/panel.c` / `hal.h`

- `hal_start_lights(red_count, green)` cannot show V339's patterns (binary countdown, chase,
  per-slot blink, PC7 idle lamp): a 5-bit lamp mask would.
- Keys: codes 1, 2, 5, 6, 7, 8 = hal.h bits ✓. Fuel status: fuel = 1, real = 2 as read, both gated by
  EEPROM byte 26.
- Lap-counter detect: status bit 8 = the pin level, polarity [M] (§8.1); PD5-like 150 ms start
  pulse to it if hw8 has that output [M].
- Idle power-off after 19.5 min (if hw8 can switch itself off) [M].

### 8.8 Not knowable from the code (measure)

1. AREF and the analog front ends: throttle volts per level, ADC6/ADC7 dividers → trip current and
   undervoltage in volts/amps, back-channel threshold (51 counts) in rail volts.
2. Rail driver: PD4 → gate polarity, rail level and impedance while "cut" (pulled down or floating),
   which the back channel depends on; on hw8 the equivalent pin and polarity.
3. How the pit lane adapter / Check Lane drives the rail in a reply window, and its timing margin.
4. Which receiver socket is PD2 and which PB2; socket ↔ ADC order; hw8 socket count.
5. PC1, PB1 and PD5 destinations; the key matrix wiring; lamp hardware (pairs, colours, PC7).
6. Clock source accuracy; car decoder tolerance on bit time and word period (hw5 7.51 ms vs hw8
   7.35 ms both work).
7. Meaning for the cars of TA, the PG bits and the command-4 status; the target of the stream mode.
8. hw8's own lap sensor front end (IC3) polarity and whether it has one input per lane.

## Appendix A. Corrections to the notes and comments (the C wins)

| Where | Says | Byte-exact C says |
|---|---|---|
| `setup.c:34` | 38400 baud, 16 MHz | 19 231 baud, 8 MHz |
| `timer2_tick.c:3`, `firmware-notes.md:286` | Timer2 tick ≈ 7.6 ms | 1.000 ms; 7.51 ms is the word period |
| `hw8/docs/v339-logic.md` §0.1 | word = (N + 1) × 101 + P + 1 = 7611 µs, cycle 76.1 ms, tick 15.22 ms | N × 101 + P + 1 = 7510 µs, 75.1 ms (emulator: 75.1), tick 15.02 ms |
| `firmware-notes.md:36-40` | ISR copies the next 2 words 0x01B0 → 0x0412 | 32-bit ms clock snapshot |
| `firmware-notes.md:67-72` | 6 pace, 7 programming, 8-9 controllers 6-7 | 6 PRG, 7 pace word, 8-9 ACT/ACK |
| `firmware-notes.md:80, 98` | 0x007B+adr = TX throttle, 0d2e composes controller words | update data buffer; 0d2e = stream mode only |
| `firmware-notes.md:89-92` | 0x0094 = display telegrams | beep queue (tone, duration) |
| `firmware-notes.md:113` | 0x0410/0x0411 thresholds | ADC7 result |
| `firmware-notes.md:30` | pots read "ADC? to be confirmed" | ADC0-3 (§4.2) |
| `main_exit.c:35, 73` | rail_tx_init = ADC/mux; ACSR = race LED | Timer1 rail init; comparator off |
| `isr_batch1.c:61` | rail edge captured by ICR1 | IR lap sensor, timed with TCNT2 |
| `isr_batch2.c:139, 255` | INTF1 filter; INT2 ISR disables INT1 | INTF0 / INTF2; disables INT0 (0x40) |
| `glossary.md:84` | adc_to_throttle_level has no caller | called by `word_cycle_step` |
| `state_machine.c:236` | state 4 = enter firmware update | waits for keys released, then idle (state 5) |

## Appendix B. Physical-layer RAM (ATmega16 data addresses)

| Address | Name | Role |
|---|---|---|
| 0x0062 | `cycle_next_table[10]` | next word id |
| 0x0094 / 0x00D4-D5 / 0x00D7 | beep queue / indices / ticks left | speaker |
| 0x00DD | `ctl_cmd_table[8]` | `C` table |
| 0x00E9 | `event_ring[8×6]` | lap events for `?` |
| 0x0180 | `ctl_rx_table[8]` | receiver words |
| 0x0188-0x018F | receiver ISR state, `ctl_edge_flags` 0x018E | §4.3 |
| 0x01A6-0x01AA / 0x01AB-0x01AF | lap sensor A / B state | §5 |
| 0x01B0 | `tick_clock32` | ms clock |
| 0x01BA | `cycle_idx` | current word id |
| 0x01BB / 0x01BD / 0x03DE / 0x03E0 | inject head / queue / tail / repeats | PRG |
| 0x01FD / 0x0215 / 0x03DD / 0x0401 | reply phase / bits / address / seen mask | back channel |
| 0x020F / 0x01BC | adapter present / extended frames | back channel |
| 0x021A | `tx_period` | gap of the current word |
| 0x021C + 16·i | slot records | words |
| 0x02BE + 35·i | car records | timing |
| 0x03D6 / 0x03DF | `tx_shift_reg` / `tx_bits_left` | shifter |
| 0x03DB | `adc_fault_flag` | track off |
| 0x0402 + 2·ch | ADC results (ch6 0x040E, ch7 0x0410) | |
| 0x0412 | `tx_clock_snap` | clock at word end |
| 0x0416 | `lights_pattern` | fault countdown |
