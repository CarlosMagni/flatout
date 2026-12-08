# V339 behaviour above the physical layer — specification for the hw8 port

What the stock Control Unit firmware V339 (hardware 5, ATmega16) does, read from its byte-exact C
reconstruction, written so that `firmware/hw8/app` can be made to behave the same way on the
STM32G031 board.

- References are `file:line` in `firmware/reconstruction/src/` unless another path is given.
- Confidence: **H** = read directly in the byte-exact C; **M** = the code fact is certain, its meaning
  is inferred (context, public docs, naming); **L** = plausible guess.
- Where `docs/firmware-notes.md`, `docs/glossary.md` or a source comment disagree with the C, the C
  wins; every such case is listed in §0.2.
- "hw8 dependent" marks a behaviour that needs a part of the hw8 board that is not identified yet.
- A statement of what the code does, without a mark, is H. Meanings and names are marked M or L.

**Key findings**

1. The Timer2 tick is 1 ms (8 MHz CPU); the ~7.5 ms is the rail word slot (7.51 ms). The state machine
   runs once per 75.1 ms cycle and its delays tick every 15.0 ms (§0.1).
2. No random delay before lights out: five lamps 1.05 s apart, lights out 1.05 s after the fifth (§3.3).
3. False start = phase 8 (0.98 s blink) then phase 9 until START; one offender, no time penalty (§3.5).
4. State 5 is the idle / race-running state; `G` forces it from anywhere; `GB` writes EEPROM[1] = 0x55
   and resets through the watchdog (§2.3, §6.6).
5. Fuel is computed by the CU only with the pit lane adapter (detected by an accessory reply at
   power-up); otherwise the TA bit hands it to the cars. Burn = throttle per cycle, capacity =
   tank value × 1988, refuel 150 per cycle stopped with the button held, empty → throttle 10 (§4).
6. CU-key programming broadcasts to addresses 0..5 with three different value maps; the Code key
   toggles the target controller's lane bit around a 0.53 s track power cut (§5.2, §5.3).
7. `J` words 0-3 to cars 0..5 force the save state (they abort a start); `J` repeat 0 stalls the
   queue; `J6091` enables the CU fuel reset at the start when a host is connected (§5.4).
8. Status frame = 19 bytes: 6 tank levels 0..14, `00`, phase 0..9, flags, pit, display 8, and two
   extra bytes that are always `00` (§6.4).
9. Echo: parameter commands echo their letter on reception and `$` after execution; nothing is
   checksum-checked; `I` answers `II9$` (§6.1-6.2).
10. The CU counts laps, ranks cars and feeds the tower and the lap counter itself; the event ring logs
    every accepted crossing without debounce, the source of duplicate events (§6.3, §7).

---

## 0. Conventions, time base, corrections

### 0.1 Time base — the ~7.5 ms is the rail word slot, not the Timer2 tick

**CPU clock = 8 MHz** (H, three independent facts):

- the USART divisor is UBRR = 25 (`setup.c:42-44`): 8 MHz / (16 × 26) = 19 231 baud, the 19200 baud
  every host uses (`docs/protocol.md` §1). The comment "16 MHz, 38400" at `setup.c:34` is wrong;
- Timer1 runs at clk/8 with OCR1A = 100 (`main_loop.c:212-221`): 1 µs per count, 101 µs per rail
  bit, i.e. the 2 × 50 µs Manchester bit of the public protocol notes (`include/board.h`
  `BOARD_RAIL_HALF_BIT_US 50`);
- the `?` timer events are milliseconds (`docs/protocol.md` §3.3) and they are `tick_clock32`.

**Timer2 tick = 1.000 ms** (H): `TCCR2 = 3` = clk/32 (`main_exit.c:87`), and `timer2_tick_poll`
adds 6 to TCNT2 at each overflow (`parser_base.c:31-38`): 250 counts × 4 µs. The buzzer modes keep
the same prescaler (`setup.c:14-32`), so the tick stays 1 ms while a tone plays. The header comment
"Timer2 tick (~7.6 ms)" (`timer2_tick.c:3`) is wrong.

**The rail word slot = 7.51 ms** (H for the arithmetic): a word with n data bits is n Timer1 periods
of 101 µs plus one gap period of (period + 1) µs (`main_loop.c:152-173`). When the last bit's
interrupt reloads the gap (`OCR1A = period`, `OCR1B = OCR1A − 50`, line 159-160), `rail_cycle_service`
loads the next word's bit count during the gap (line 139), so the compare-B interrupt 50 µs before the
end of the gap already shifts data bit 0; bits 1..n−1 follow in the short periods. The periods are
chosen so that every slot lasts the same:

| Slot | bits n | gap (Timer1 counts) | slot length | source |
|---|---|---|---|---|
| 0-5, 7 (controllers, pace car) | 9 | 6600 | 9 × 101 + 6601 = 7510 µs | `main_loop.c:184`, `cmd_dispatcher_word_composer.c:113` |
| 6 (programming word) | 12 | 6300 (0x189C) | 12 × 101 + 6301 = 7513 µs | `main_loop.c:194-195` |
| 8, 9 (active-controllers word) | 7 | 6800 (0x1A90) | 7 × 101 + 6801 = 7508 µs | `word_cycle.c:317-318` |
| 9 when it carries the reply acknowledge | 8 | 6700 (0x1A2C) | 8 × 101 + 6701 = 7509 µs | `word_cycle.c:304-305` |

One rail cycle = 10 slots ≈ **75.1 ms**. Three independent checks agree: `docs/protocol.md` §6 ("about
75 ms"), the `C` expiry of 10 cycles ≈ 750 ms (`docs/bot-protocol.md`), and the beep unit, which comes
out at exactly 10 ms (below). The ms values in the rest of this document use 7.51 / 15.02 / 75.1 ms.

Every software period in the firmware derives from these:

| Clock | Period | Runs | Source |
|---|---|---|---|
| ms tick | 1.000 ms | `tick_clock32`++, serial timeout, lap-sensor re-arm | `timer2_tick.c:63-157` |
| word step | 7.51 ms | one pass of the main loop | `main_exit.c:92-109` |
| **timer tick** | **15.02 ms** = every 2nd word (5 per cycle) | `delay_ticks`, beep notes, detection window, PD5 pulse, fault lamps | `main_loop.c:92-110`: `timers_update()` after words 0, 1, 2, 3, 7, which sit at every other position of the cycle order 0,4,1,5,2,8,3,6,7,9 |
| **state-machine step** | **75.1 ms** = once per cycle | `state_machine_run()` | tail call while word 7 is built, `word_cycle.c:271` |
| controller / fuel step | 75.1 ms per address 0..5 | input, fuel, word compose | `word_cycle.c:116-256` |
| idle step | 75.1 ms | power-off countdown | `main_loop.c:97-107` (after word 3) |

Conversions used below: `delay_ticks` N → N × 15.02 ms. The state machine sees it lose exactly 5
per step, so a delay of N ticks really lasts ceil(N / 5) steps of 75.1 ms (§3). 0x05 = 75 ms (one SM
step), 0x07 = 105 ms, 0x0F = 225 ms, 0x21 = 496 ms, 0x3F = 946 ms, 0x42 = 991 ms, 0x14D = 5.0 s,
0x29A = 10.0 s. A beep `beep_queue_push(tone, d)` lasts d × 10 / 15 timer ticks (integer division)
≈ **d × 10.0 ms** (`batch_15xx_1axx.c:201`, `controllers_misc.c:63`).

Notation used in the rest of the document:

- **Lamps L1..L5** = PA4, PA5, PC7, PC2, PC3. This is the order of the chase light
  (`batch_15xx_1axx.c:329-354`) and of the level bars (`state_machine.c:359-382`). Whether a lamp is
  red or green on hw5 is not visible in the code (M).
- **Tones**: `H` = tone 4, Timer2 fast PWM, ≈ 1 kHz; `L` = tone 2, Timer2 CTC toggle, ≈ 500 Hz;
  `-` = tone 0, silence (`setup.c:14-32`; M for the frequencies, which depend on the +6 reload).
  "H60" means tone H for about 60 ms.
- A **programming word** is written `word/address = value ×repeat`. The inject queue stores
  `(address << 9) | (word << 4) | value` (`batch_15xx_1axx.c:125-133`); `inject_queue_push(a, v, r)`
  takes `a = word | address << 5`, so 0xF0..0xF5 are words 16..21 for address 7.

### 0.2 Where the notes and comments are wrong (the C wins)

| Claim (where) | What the C does |
|---|---|
| Timer2 tick ~7.6 ms (`timer2_tick.c:3`) | 1 ms; ~7.5 ms is the word slot (§0.1) |
| 16 MHz, 38400 baud (`setup.c:34`) | 8 MHz, 19200 baud |
| States 4/5 = "DFU firmware update" (`firmware-notes.md:323`, `state_machine.c:236,251`) | 4 = wait for ESC and START released then idle lamps; 5 = **the idle / race-running state**. It also executes `G`, because the dispatcher forces state 5 on `G` (`cmd_dispatcher_word_composer.c:57`) |
| 6/7 = light sequences T3/T4/T5 (`firmware-notes.md:324`) | 6 = light show when a controller receiver line comes alive; 7 = Speed/Brake/Fuel level setting |
| 11 = slot choice, 12-23 = race cycle per slot, 24-32 = grid/locks (`firmware-notes.md:326`) | 11-22 = **Code key** (car address coding); 23 = **pace car**; 24-32 = **start sequence and false start** |
| word 6 = pace car, word 7 = programming (`firmware-notes.md:66-72`) | word 6 = programming word (12 bits), word 7 = pace car word (`data.c:14-17`, `word_cycle.c:259-298`) |
| 0x0094 = "telegram queue / display telegrams / screen telegrams" (`firmware-notes.md:90-92`, `rails_emitter.c:23,73`); 0x019C = "telemetry queue enable" (`state_machine.c:33`) | 0x0094 is the **buzzer note queue** {tone, duration} (`controllers_misc.c:52-66` → `buzzer_set_mode` → TCCR2). 0x019C = sound on/off. The position tower is fed by programming words (§7) |
| `frame_quote_flag` = "a `"` frame in progress" (`glossary.md:142`, `ready_check.c:7`, `rails_emitter.c:66`) | sticky "**a host has sent a frame since power-up**": the only writer sets 0xFF on every `"` (`isr_batch2.c:75`), nothing clears it |
| car +0x20 called `laps` (`rails_emitter.c:92`) | it is the **rank** (1..8) written by `rank_compute_*`; the lap counter is car +0 |
| slot +2/+3 "free, used by the bot" (`glossary.md:199`) | +2 = fuel status nibble, +3 = lane-button press edge (`word_cycle.c:64-65`) |
| `tx_bits_left` = "mode selector, 0xFF = race" (`main_exit.c:29`) | bits left in the current rail word; 0xFF = word finished |
| 0x0219 "two nibbles" (`glossary.md:194`) | no writer anywhere in the C: always 0 (§6.4) |

### 0.3 Names used in this document

The reconstruction keeps several address-based names. This document uses the right-hand column
(the reconstruction name is given once so the code can be found).

| RAM | Reconstruction name | Name here, meaning | Conf. |
|---|---|---|---|
| 0x0218 | `sm_state` | state machine state 0..32 | H |
| 0x0092 | `delay_ticks` | u16 countdown in timer ticks (15.02 ms) | H |
| 0x0400 | `seq_step` | per-state step counter / selected level | H |
| 0x0071 | `start_light_level` | step counter of state 6, blink phase of state 7 | H |
| 0x0073 | `slot_target` | address / word chosen by a key | H |
| 0x0217 | `unk_217`, `b_217` | **cars_held**: controller words use the alternate pair (throttle_alt, sw_alt) and the fuel logic is suspended | H (code), M (name) |
| 0x0212 | `exclusion_mask` | addresses ignored by timing (`:` and the start sequence) | H |
| 0x0213 | `flag_213`, `unk_213` | **host_fuel_ok**: set by J word 6 value 9 at address 0, cleared at lights out | H |
| 0x011C | `frame_quote_flag` | **host_seen** (sticky) | H |
| 0x020F | `ta_off_flag` | **pit_adapter**: answered bit 0 in the power-up detection window; status flag bit 2 | H (code), M (pit lane adapter) |
| 0x01BC | `unk_1bc`, `g1bc` | **timed_replies**: answered bit 1 in the window; enables the 8 time bits of replies and sector numbers 0..3 | H (code), L (meaning) |
| 0x01B5 | `btn_c6_held` | **fuel_on**: PINC6 low with PORTC0 low, forced 0 if `cfg_prog_enable` = 0; status bit 0 | H (code), M (fuel switch "on") |
| 0x01B4 | `btn_b0_held` | **fuel_real**: PINB0 low, same gating; status bit 1 | H (code), M (fuel switch "real") |
| 0x01B7 | `car_arm_mask` | **penalty_mask**, bit per address | H (code), L (name) |
| 0x020E | `unk_20e` | written by reply types 2 and 3, **never read** | H |
| 0x01B8 | `start_window_ticks` | **detect_window**, timer ticks | H |
| 0x0200 | `slot_active[6]` | **false_starter[6]** | H |
| 0x0211 | `unk_211` | **fuel_off_announced** (one global flag) | H |
| 0x00E8 | `prog_mode_param` | **lane_timing_mode** (J word 21 at address 7) | H (code), L (name) |
| 0x01B6 | `rank_mode` | 0 = race ranking, 1 = best-lap ranking (`=` bit 1) | H |
| 0x019C..0x01A3 | `prog_buf[12..19]` | the persisted settings (§5.5) | H |
| 0x0210 | `op_mode` | 2 = rail update stream mode (`G` other than `GB`) | H |
| 0x03DB | `adc_fault_flag` | **rail_off**: rail output disconnected (power cut) | H |
| 0x02BC | `idle_timeout` | power-off countdown, SM-independent, in cycles | H |
| 0x01B0 | `tick_clock32` | ms clock, timestamps; reset by `car_table_reset` | H |
| 0x021C | `slot_tab[10]` | 16-byte record per rail slot (fields below) | H |
| 0x02BE | `car[8]` | 35-byte timing record per address (fields below) | H |

`slot_tab[i]` (`word_cycle.c:61-75`): +0 `throttle` (0..15 sent), +1 `sw` (lane button, **0 = pressed**),
+2 `status` (bits 0-2 fuel gauge 0..7, bit 3 empty/penalty), +3 `press_edge`, +4 `throttle_alt`,
+5 `sw_alt` (used while cars_held), +6 `bit_count`, +7 `period`, +9 `fuel` (u16, remaining fuel units),
+11 `tank` (gauge 0..14, the status-frame fuel), +12 `pit` (in the pit lane), +13 `pit_acc`,
+14 `word` (the bits to send). Slot 6 = programming word, slot 7 = pace car, slots 8-9 = active words.

`car[i]` (`rails_emitter.c:83-95`, `rank_tracker.c:23-37`): +0 `laps` (u16), +2 `time` (pending
crossing time), +6 `last_time`, +0x0A `best` (best lap, init 86 400 000), +0x0E `prev_time` (last
finish-line time), +0x12 `min_gap[3]` (best sector times, init 0xFFFF), +0x1E `pending` (sector
1..3 of a pending crossing, 0 = none), +0x1F `last_chan` (0-based sector of the last event),
+0x20 `rank`, +0x21 `rank_sent`, +0x22 `seen`.

---

## 1. Main loop and scheduler

### 1.1 Power-up (`main_exit.c:62-90`)

1. Ports: DDRA 0x30 (L1, L2 out), DDRB 0x08, PORTB 0xF7 (pull-ups), DDRC 0x8F, PORTC 0x70, DDRD 0xB0,
   PORTD 0x07, then PORTC |= 0x02 and the analog comparator off.
2. `car_table_reset()`: `tick_clock32` = 0 and every car record reset (rank 8, best 86 400 000,
   min_gap 0xFFFF, laps/times/flags 0) (`rank_tracker.c:46-64`).
3. Settings: 20 bytes read from EEPROM address 8 into `prog_buf`; if `prog_buf[19]` ≠ 8-bit sum of
   bytes 0..18, the defaults are written to RAM **and** EEPROM (§5.5).
4. `idle_timeout` = 0x3CF0; serial init (state 0, `button_cmd` 0, event ring emptied); rails init
   (`slots_init`: every slot period 6600, `sw_alt` 1, `throttle_alt` 0, `fuel` = capacity for
   slots 0-5 and 0xFFFF for 6-9, words composed; slot 6 = 12 bits/6300, slots 8-9 = 7 bits/6800,
   `main_loop.c:176-200`); Timer1 started; lap sensor capture armed; Timer2 = clk/32; interrupts on.
5. `exclusion_mask` = 0, `delay_ticks` = 0x21 (496 ms): the state machine starts in state 0 and
   waits for it.

### 1.2 The loop — one pass per rail word (7.51 ms) (`main_exit.c:92-109`)

| Order | What | Detail |
|---|---|---|
| 1 | wait for the end of the current word's bits | loops on `ctl_pulse_decode()` (receiver byte decode) + ms tick poll while `tx_bits_left` ≠ 0xFF |
| 2 | `rail_cycle_service()` | §1.3 |
| 3 | ms tick poll, `cmd_dispatch()`, ms tick poll | serial commands execute here, at most one per word (§6.1) |
| 4 | if `op_mode` = 2: back to 1 | update stream mode skips 5-6 |
| 5 | `while (reply_phase) rail_reply_rx_step()` | busy-samples the accessory reply windows during the gap (§4.6) |
| 6 | `rail_events_process()`, ms tick poll | one step of the lap task (§7) |

### 1.3 `rail_cycle_service()` (`main_loop.c:83-149`) — called right after a word's last bit

With `cycle_idx` = the word that just ended:

1. `op_mode` = 2 → `update_stream_step()` + ADC, and nothing else (§6.6).
2. Words 0, 1, 2, 7 → `timers_update()`. Word 3 → `ctl_window_start()` (receiver sampling window),
   then, if `cfg_no_auto_off` = 0, `idle_timeout`-- or, at 0, `power_down_or_blink()` (§2.7);
   then `timers_update()`.
3. Words 0-5, 8, 9 and the rail output on → arm the reply sampling for address = word (8 → 6, 9 → 7)
   (`main_loop.c:112-119`).
4. `word_cycle_step()`: advance `cycle_idx` with `cycle_next_table` (0→4→1→5→2→8→3→6→7→9→0,
   `data.c:17`) and build the next word (`word_cycle.c:106-322`):
   - 0..5: controller input, fuel, compose (§4.2-§4.3, §4.7);
   - 6: programming word from the inject queue, or the idle status word (§5.1);
   - 7: pace car word, then **`state_machine_run()`** (§2);
   - 8, 9: active-controllers word, or on 9 the reply acknowledge (§4.6).
5. ADC: the throttle channel of the next controller, then channels 6 and 7 with the overcurrent test
   (`batch_15xx_1axx.c:153-171`, §2.7).
6. Load the new slot's `word`, `bit_count` and `period` into the shifter; OCR1A = 100, OCR1B = 50.

### 1.4 `timers_update()` — every timer tick, 15.02 ms (`batch_15xx_1axx.c:189-255`)

1. `delay_ticks`-- if non-zero.
2. Buzzer: if the current note has ticks left, count down; else take the next {tone, duration} from
   the 32-entry queue (tone via `buzzer_set_mode`, ticks = duration × 10 / 15), or silence.
3. `detect_window`-- if non-zero.
4. PD5 pulse countdown: at 0, PD5 low (the pulse started at lights out, §3.3).
5. Overcurrent lamp sequence (§2.7).

### 1.5 RAM map of the main state (ATmega16, 0x0060-0x045F)

| Address | Size | Content | Conf. |
|---|---|---|---|
| 0x0060 | 2 | EEPROM save source pointer (.data, starts at `prog_buf+20`) | H |
| 0x0062 | 10 | `cycle_next_table` (.data) | H |
| 0x006C / 0x006D | 1 / 1 | lap task round-robin index / phase 0-1-2 | H |
| 0x006E | 1 | key latch (one event per press) | H |
| 0x006F | 2 | EEPROM save address | H |
| 0x0071-0x0073 | 3 | step counter, last key event, `slot_target` | H |
| 0x0074-0x008F | | update-stream decoder state (op_mode 2), `fnptr` 0x008E (never written: 0 = restart) | H |
| 0x0090 | 2 | PD5 pulse ticks | H |
| 0x0092 | 2 | `delay_ticks` | H |
| 0x0094 | 64 | buzzer queue 32 × {tone, duration} | H |
| 0x00D4 / 0x00D5 / 0x00D7 | 1/1/2 | buzzer read, write, ticks left | H |
| 0x00D9 | 1 | `button_cmd` (pending `T`) | H |
| 0x00DA | 1 | `E` pending | H |
| 0x00DB | 2 | event ring write pointer | H |
| 0x00DD | 8 | `C` table (6 used; the expiry clears 8 bytes) | H |
| 0x00E5 / 0x00E6 | 1/1 | serial state, serial timeout (ms) | H |
| 0x00E7 / 0x00E8 | 1/1 | `G` parameter, lane_timing_mode | H |
| 0x00E9 | 48 | event ring 8 × {car, time u32, sector-1} | H |
| 0x0119-0x011C | 4 | command letter, serial pointer, host_seen | H |
| 0x011D | ~99 | serial buffer, RX parameters and TX reply (RX is unbounded) | H |
| 0x017D / 0x017E | 1 / 2 | `C` expiry counter, event ring read pointer | H |
| 0x0180 | 8 | receiver bytes per address (0x80 \| sw<<4 \| throttle) | H |
| 0x0188-0x018F | 8 | receiver pulse decoder state | H |
| 0x0190 | 20 | `prog_buf`: persisted settings (§5.5) | H |
| 0x01A4 | 2 | leader lap count last sent | H |
| 0x01A6-0x01AF | 10 | lap sensor A/B capture state | H |
| 0x01B0 | 4 | `tick_clock32` | H |
| 0x01B4-0x01B8 | 5 | fuel_real, fuel_on, rank_mode, penalty_mask, detect_window | H |
| 0x01BA / 0x01BB | 1/1 | `cycle_idx`, inject queue head | H |
| 0x01BC | 1 | timed_replies | H |
| 0x01BD | 64 | inject queue 32 × u16 | H |
| 0x01FD / 0x01FE / 0x01FF | | reply phase, stream flag, stream key | H |
| 0x0200 | 6 | false_starter[6] | H |
| 0x020E-0x0217 | | reply flags (write-only), pit_adapter, op_mode, fuel_off_announced, exclusion_mask, host_fuel_ok, 0x0214 receiver flags image, 0x0215 reply bits, cars_held | H |
| 0x0218 / 0x0219 | 1/1 | `sm_state`, unused status byte (always 0) | H |
| 0x021A | 2 | next gap period | H |
| 0x021C | 160 | `slot_tab[10]` | H |
| 0x02BC | 2 | `idle_timeout` | H |
| 0x02BE | 280 | `car[8]` | H |
| 0x03D6-0x03DF | | shifter, stream checksum, fault lamp timer, adc fault, pace index 0x03DC, reply address, inject read index 0x03DE, bits left | H |
| 0x03E0 | 32 | inject queue repeat counts | H |
| 0x0401 | 1 | reply acknowledge mask | H |
| 0x0402 | 16 | ADC raw values per channel | H |
| 0x0412 | 4 | `tick_clock32` snapshot at the end of the last word | H |
| 0x0416 | 1 | fault lamp pattern | H |
| 0x0417-0x045F | | stack | H |

---

## 2. The state machine (`state_machine.c:71-938`)

`state_machine_run()` runs **once per rail cycle (75.1 ms)**, while word 7 is being built
(`word_cycle.c:271`). One "step" below = one call. Key events come from `button_event_get()`
(`button_event.c:37-61`): one event per physical press (edge, no auto-repeat), else a pending serial
`T` value (consumed only by the states that call it). Key codes: 1 PACE/ESC, 2 START, 5 SPEED,
6 BRAKE, 7 FUEL, 8 CODE (`rank_tracker.c:128-157`; the matrix gives no codes 3, 4).

Transitions that come from outside the state machine:

| Cause | Effect | Source |
|---|---|---|
| serial `G<p>` | `sm_state` = 5 from any state | `cmd_dispatcher_word_composer.c:57` |
| serial `J`, word 0-3, address 0-5 (not word 2 at address 4-5) | `sm_state` = 8 from any state (aborts a start or a race) | `cmd_prog_car.c:38-39`, §5.4 |
| overcurrent (rail on and ADC6 > ADC7 + 70 or ADC7 < 100) | `sm_state` = 4, rail off, fault sequence | `batch_15xx_1axx.c:158-166` |
| any value ≥ 33, and 10 | default: `sm_state` = 4 | `state_machine.c:934-936` |

### 2.1 Status-frame phase (`cmd_status_frame.c:52-58`)

`phase = sm_state >= 24 ? sm_state - 23 : 0` (H):

| State | 0-23 | 24 | 25 | 26 | 27 | 28 | 29 | 30 | 31 | 32 |
|---|---|---|---|---|---|---|---|---|---|---|
| Phase | 0 | 1 armed | 2 (1 light) | 3 | 4 | 5 | 6 (5 lights) | 7 lights out | 8 false start (blink) | 9 false start (wait) |

### 2.2 Power-up states

| State | What it does | Exit | Source |
|---|---|---|---|
| **0** boot wait | nothing until `delay_ticks` (0x21 from main, 7 steps, 0.53 s) = 0; then detect_window = 0x21 (496 ms), queue **F3: word 19/7 = 0 ×1** and **F4: word 20/7 = 15 ×1** | → 1 | `state_machine.c:81-88` |
| **1** power-up key | one step: reads the key held at power-up (or a pending `T`) | see below | `state_machine.c:91-164` |

State 1, per key (each one beeps L195 = `beep(2,20)` unless noted):

| Key held at power-up | Effect | Next |
|---|---|---|
| 1 PACE/ESC | **factory reset**: L1 on; `prog_buf` = defaults; for addresses 0..5 queue word 0 = 15 ×2, word 1 = 15 ×2, word 2 = 8 ×2 (18 words, ≈ 2.7 s); slot fuel = default capacity | 8 (save) |
| 2 START | L2 on; toggle sound (`cfg_sound_enable`); the beep is played before switching off / after switching on | 8 |
| 5 SPEED | L1 on; `seq_step` = 0; `slot_target` = `sensor_sector`; queue **F4: word 20/7 = 1 ×2** | 2 |
| 6 BRAKE | beep only | 3 |
| 7 FUEL | L4 on; toggle `cfg_no_auto_off` (byte 17); switching it off adds `-195 L195` (double beep) | 8 |
| 8 CODE | L5 on; toggle `cfg_prog_enable` (byte 18); switching off: double beep | 8 |
| none, 3, 4 | — | 4 |

| State | What it does | Exit | Source |
|---|---|---|---|
| **2** sector setting (SPEED at power-up) | SPEED: click `H45` (`beep(4,5)`), `seq_step` = (`seq_step`+1) & 3 if timed_replies else & 1; lamps = bar of `seq_step` (0: L1; 1: L1-L2; 2: L1-L3; 3: L1-L4); queue F4: word 20/7 = `seq_step`+1 ×2. Meanwhile: a car identified by the CU's own lap sensor sets `sensor_sector` = `seq_step` + `H60` if timed_replies (`timer2_tick.c:79-83, 101-105`); a reply whose bits 0-4 equal 10, after any address, beeps `H60` and does nothing else (`main_loop.c:302-307`) | START: detect_window = 0x21, queue F4 = 15 ×1, click; → 4 if `sensor_sector` unchanged, else → 8 | `state_machine.c:188-234` |
| **3** display 6/8 (BRAKE at power-up) | every step: L2 on if 8 cars, off if 6; L1 on. BRAKE: click, toggle `cfg_car_count` 6 ↔ 8 | START: → 8, click | `state_machine.c:167-185` |

State 2 meaning (L): configure which sector number the track accessories report (the value is
broadcast on word 20 of address 7, accessories confirm with a reply whose bits 0-4 are 10), and the number the CU's
own sensor reports (`sensor_sector`, used only when timed_replies and PINB.1 low, §7.1).

### 2.3 Idle

| State | What it does | Exit | Source |
|---|---|---|---|
| **4** back to idle | waits until PINC4 **and** PINC5 are high (ESC and START released with the matrix strobe low); then lamps = **only L3 on**; cars_held = 0 | → 5 | `state_machine.c:237-249` |
| **5** idle / race running | see below | | `state_machine.c:252-400` |

State 5, in this order each step:

1. **`G` pending** (`cmd_g_param` ≠ 0): §6.6 (bootloader or rail update stream).
2. **Receiver line came alive** (a bit of the receiver-present flags rises, `ctl_edge_flags`, set by
   the INT0/INT2 window filter, `isr_batch2.c:144-198`): beeps `L180 -90 L180 -90`, step counter 0,
   `delay_ticks` 0 → **6**.
3. Key event (any non-zero event clicks `H45` first):

| Key | Effect | Next |
|---|---|---|
| 1 PACE/ESC | `delay_ticks` = 0x29A (10.0 s, never read afterwards); L2 on | **23** pace car |
| 2 START | §3.1 arming | **24** |
| 5/6/7 SPEED/BRAKE/FUEL | only if `cfg_prog_enable`; §5.2 | **7** |
| 8 CODE | only if `cfg_prog_enable`; §5.3 | **11** |
| other | — | stay |

| State | What it does | Exit | Source |
|---|---|---|---|
| **6** receiver light show | waits `delay_ticks`, then `delay_ticks` = 5 (one step) and shows pattern by step counter mod 3: 0 → L2+L4, 1 → L1+L5, 2 → L3 | after 9 patterns (≈ 0.7 s) → 4 | `state_machine.c:403-441` |
| **23** pace car | pace car word released (§3.6); only waits for PACE/ESC | PACE/ESC: click, → 4 | `state_machine.c:560-565`, `word_cycle.c:265-268` |

### 2.4 Car setting and EEPROM states

| State | What it does | Exit | Source |
|---|---|---|---|
| **7** Speed / Brake / Fuel level | §5.2 | START → 8; ESC → 4 | `state_machine.c:568-703` |
| **8** save, prepare | waits ESC and START released; source = `prog_buf`, EEPROM address 8, `prog_buf[19]` = sum of bytes 0..18 | → 9 | `state_machine.c:706-715` |
| **9** save, write | one byte per step + one chase-light step (`lights_chase_step`): 20 steps ≈ 1.50 s | after byte 19 → 4 | `state_machine.c:718-726`, `batch_15xx_1axx.c:329-354` |
| **10** | no case | default → 4 | |
| **11** Code: wait for a controller | §5.3 | → 12, or ESC → 4 | `state_machine.c:444-492` |
| **12-22** Code sequence | §5.3 | → 4 | `state_machine.c:495-557` |

### 2.5 Start-sequence states

Summarised here, exact behaviour in §3.

| State | Phase | Lamps | What it does | Exit |
|---|---|---|---|---|
| **24** armed | 1 | L1-L5 on (set on entry) | cars held; lane button = choose starting fuel (§4.4) | START → 25; ESC → 4 |
| **25..29** countdown | 2..6 | 25: L1; each next state adds L2, L3, L4, L5 | false-start check every step; every 0x42 ticks (14 steps, 1.05 s) next state | 29 + 1.05 s → 30; throttle → 31 |
| **30** lights out | 7 | only L3 on | cars released at the transition; lamps change one step later; waits 0x42 ticks (1.05 s) | → 4 |
| **31** false start | 8 | all five blink (on while `delay_ticks` is odd) | cars held at 0 | after 0x3F ticks (13 steps, 0.98 s) → 32 |
| **32** false start, wait | 9 | lamp of the false starter blinks | penalty marks | START → 24 |

### 2.6 Lamp and sound summary

| Situation | Lamps | Sound |
|---|---|---|
| idle (4/5) | only L3 | — |
| key click | — | `H45` (`beep(4,5)`) |
| confirmation | — | `L195` (`beep(2,20)`) |
| countdown light | +1 lamp every 1.05 s | `L240` (`beep(2,25)`) per light, including the first |
| lights out | only L3 | `H120` (`beep(4,12)`) |
| false start | all blink, then the offender's lamp | `L120 -120 H120` |
| counted lap | — | `H60 -150` (§7) |
| best lap | — | `H300 -150` |
| best sector | — | `H60 -60 H60 -150` |
| first crossing of a car | — | `H60 -150` |
| EEPROM save | chase L1→L5, one step per byte | — |
| overcurrent | binary countdown 31→0 on L1..L5 (§2.7) | `H90` every 240 ms |

All sounds go through the queue and are dropped entirely when sound is off
(`controllers_misc.c:54-55`).

### 2.7 Overcurrent, idle power-off (outside the switch)

**Overcurrent** (`batch_15xx_1axx.c:153-171, 214-254`; detection hw8 dependent): while the rail output
is on, if ADC6 > ADC7 + 0x46 or ADC7 < 100: rail_off = 1 (output disconnected = track power cut),
`sm_state` = 4, lamp pattern = 0x20, lamp timer = 1. Then every 16 timer ticks (240 ms): pattern--,
`H90`, lamps L5..L1 = pattern bits 0..4 (L5 = bit 0, L4 = bit 1, L3 = bit 2, L2 = bit 3, L1 = bit 4).
When the pattern drops below 4 (step 29, ≈ 6.7 s) and `cfg_no_auto_off` = 0: cars_held = 1 and
rail_off = 0 (power back, cars at throttle 0). At 0 (step 32, ≈ 7.5 s after the cut, no beep):
cars_held = 0, timer stopped, and if `cfg_no_auto_off` = 0, L5 off and L3 on. With `cfg_no_auto_off` = 1 the rail is
**not** powered again (until a power cycle or a Code sequence, which clears rail_off in state 17). H.
If the fault is still there when power returns, the sequence restarts.

**Idle power-off** (`main_loop.c:97-107`, `batch_15xx_1axx.c:68-122`): when `cfg_no_auto_off` = 0,
`idle_timeout` counts cycles down from 0x3CF0 = 15 600 (≈ **19.5 min**). It is reloaded by any key
event (`button_event.c:49,56`) and any controller activity (throttle ≠ 0 or lane button,
`word_cycle.c:155-156`). At 0: if the rail is on, everything is switched off and the MCU sleeps in
power-down with all interrupts disabled (only a power cycle wakes it; L1 is set after the sleep
instruction). If rail_off is set instead, L3 flashes for one cycle every 53 cycles (≈ 4 s), and the next key
or controller activity restarts the firmware (`idle_timeout_service` calls `fnptr`, never written,
= address 0). H.

---

## 3. Start sequence, false start, pace car, ghost car

All of it is state-machine logic, so it advances in steps of one rail cycle (75.1 ms). A key press is
sampled once per cycle. `delay_ticks` loses exactly 5 per step (5 timer ticks per cycle), so a delay
of N ticks lasts ceil(N / 5) steps: **0x42 → 14 steps = 1.051 s**, 0x3F → 13 steps = 0.976 s,
0x21 → 7 steps = 0.526 s. H.

`ready_check()` (`ready_check.c:27-42`) = **pit_adapter AND (fuel_on OR fuel_real) AND (NOT host_seen
OR host_fuel_ok)**. It decides whether the CU manages the fuel at the start. H.

### 3.1 Arming — START in state 5 (`state_machine.c:296-321`)

In this order:

1. `sm_state` = 24; `delay_ticks` = 0x14D (never read by state 24: dead store); **exclusion_mask =
   0xFF** (every crossing ignored, the host's `:` mask is lost); **cars_held = 1** (every controller
   word sends throttle_alt = 0 and sw_alt = 1: cars stopped, lane buttons released; fuel suspended).
2. Lamps L1..L5 on. Queue **F0: word 16/7 = 5 ×1** (start light, 5 lamps).
3. If no host has spoken since power-up: `car_table_reset()` (**ms clock back to 0**, laps, best
   laps, ranks cleared) and queue **word 6/0 = 9 ×1** (clear the position tower).
4. If `ready_check()`: for each address 0..5: queue **word 10/i = 7 ×1** (fuel gauge full) and
   **word 5/i = 1 ×1**; slot `fuel` = capacity (`prog_ticks[i]`), `tank` = 14, `status` = 7.

Note: a host that wants the CU to refuel the cars at arming must send `J6091` (word 6, address 0,
value 9) before START (`cmd_prog_car.c:41-43`). With a host and no such frame, the cars start with the
fuel they have.

### 3.2 Armed — state 24, phase 1 (`state_machine.c:729-776`)

Every step:

- **START**: `L240`; false_starter[] = 0; queue **F0 = 1 ×1** and **word 5/i = 0 ×1** for i = 0..5;
  lamps: L1 only; `delay_ticks` = 0x42 → **25**.
- **ESC**: `L240`; exclusion_mask = 0; queue **F0 = 0 ×1** and **word 5/i = 0 ×1** for i = 0..5 →
  **4** (abort; cars released by state 4).
- If `ready_check()`, for each address 0..5: `pit` = 0, and if the lane button was newly pressed this
  cycle (`press_edge`): **starting fuel choice** — `tank` = 14 if `tank` is 0 or 2, else `tank` − 2
  (14 → 12 → … → 2 → 14); gauge = tank / 2; queue **word 10/i = gauge ×1**; `fuel` =
  tank × (capacity / 14) − 1; `status` = gauge. H.
  V339 bug: an odd `tank` (only reachable if `ready_check()` turns true while already armed) steps
  1 → 255 and wraps; the port should treat any tank ≤ 2 as 2.
- Throttle is **not** checked in state 24: holding the throttle with 5 lamps on is allowed.

### 3.3 Countdown — states 25..29, phases 2..6 (`state_machine.c:779-830`)

Every step, in this order:

1. **False-start check**: the lowest address 0..5 whose current controller throttle
   (`slot.throttle`, from the `C` table, a receiver or the wired controller; still updated while cars
   are held) is non-zero → queue **F0 = 0 ×1**, false_starter[i] = 1, `delay_ticks` = 0x3F,
   `L120 -120 H120` → **31**. Only one car is flagged (the loop breaks). H.
2. If `delay_ticks` ≠ 0: wait.
3. Next state, `delay_ticks` = 0x42:
   - 26, 27, 28, 29: `L240`; lamp L2, L3, L4, L5 added; queue **F0 = 2, 3, 4, 5 ×1**.
   - **30 = lights out**: exclusion_mask = 0 (timing on); penalty_mask = 0; **cars_held = 0** (cars
     released, fuel logic back); host_fuel_ok = 0; `H120`; queue **F0 = 0 ×1**; if PINB.1 is high,
     PD5 high for 10 timer ticks (150 ms) (hw8 dependent, §8.4). The lamps are **not** changed in
     this step: they switch to L3 only at the next step (75 ms later), while the controller words
     built in between already carry the real throttles. H.

**There is no random delay before lights out.** Every writer of `delay_ticks` stores a constant; the
five lights and the lights out are 14 steps apart each. From the START that leaves state 24: L1 at
once, L2 at 1.05 s, L3 2.10 s, L4 3.15 s, L5 4.21 s, lights out at **5.26 s**, all quantized to the
75 ms cycle. H. (RaceLab's simulator draws a random 0.2-1.2 s, `racelab/src/racelab/sim/virtual_cu.py:29`,
and hw8's `race.c:39` copies it: both are inventions.)

### 3.4 Lights out — state 30, phase 7 (`state_machine.c:833-841`)

Lamps: only L3 on (the idle pattern). After 0x42 ticks (14 steps, 1.05 s) → **4** → **5** (phase 0).
Nothing else: the race is simply state 5. Timestamps keep running from the last `car_table_reset`
(arming without a host, or `=`). The first crossing of each car after the reset only marks it "seen";
laps count from the second (§7.2).

### 3.5 False start — states 31 and 32, phases 8 and 9

**State 31** (`state_machine.c:844-879`), phase 8, 13 steps (0.98 s):

- every step: `throttle_alt` = 0 for slots 0..5; all five lamps on when `delay_ticks` is odd, off when
  even (toggles every step, ≈ 6.7 Hz); on each off→on edge queue **F0 = 5 ×1**, on each on→off edge
  **F0 = 0 ×1**.
- at the end: `delay_ticks` = 7; for the false starter: `throttle_alt` = **3**, `status` |= 8
  (bit 3), queue **word 11/i = 1 ×1** → **32**.

**State 32** (`state_machine.c:882-932`), phase 9, until START:

- every step, for the false starter: when `delay_ticks` is odd its lamp is on, else `throttle_alt` = 0
  and all lamps off. Lamp per address: 0 → L1, 1 → L2, 2 → L4, 3 → L5, 4 and 5 → L3 (H, as coded).
  `delay_ticks` is reloaded with 0x0F when it reaches 0: the lamp is on one step in three
  (75 ms every 225 ms).
- the `throttle_alt` = 3 set on entry is cleared at the first step of state 32 (delay 7 − 5 = 2, even):
  the false starter's car receives **throttle 3 in exactly one controller word** (75 ms). H (code);
  purpose unknown (L).
- **START**: lamps L1..L5 on; queue **F0 = 5 ×1**; for i = 0..5: clear `status` bit 3 of the false
  starter, and if `ready_check()` queue **word 5/i = 1 ×1** (every car, not only the false starter)
  → **24** (armed again; exclusion_mask still 0xFF, cars still held).
- ESC is not read in 31/32; it works again in 24.

Summary of the penalty: who = the lowest address with throttle during the countdown; what = the
start is cancelled and must be re-armed by START (no time or lap penalty, no automatic return);
the car gets word 11 = 1 and status bit 3, its lamp blinks.

### 3.6 Pace car — address 7 (`state_machine.c:291-295, 560-565`; `word_cycle.c:259-272`)

- **PACE/ESC in state 5** → state 23 (L2 on); **PACE/ESC in state 23** → state 4 → 5. Not available
  during the start sequence, the Code sequence or the key setting. Lap timing, fuel and controllers
  keep running in state 23 (the status phase stays 0).
- **The pace car word** (slot 7, address 7, 9 bits, every cycle): throttle field = v, where bit 3 of v
  toggles every cycle and bits 0-2 = 4 (binary 100) normally, 7 (111) in state 23. So the field
  alternates **4 / 12 normally, 7 / 15 when the pace car is out**. SW field = slot 7 `sw`, which is
  never written: **0**. TA bit as for controllers (§4.1). While cars_held: throttle 0, SW 1 (the
  alternate pair of slot 7, set in `slots_init` and on CODE). H (code); M (bits 0-1 = "pace car
  released", bit 3 = heartbeat).
- The pace car's speed is not in the CU (programmed in the car, word 0 at address 7 through `J`).

### 3.7 Ghost car — address 6

V339 has no ghost-car logic: no controller word carries address 6 (slot 6 is the programming word).
What address 6 gets: the active-controllers words 8 and 9 (§4.7, bitmap of moving controllers,
probably what an autonomous car reads, L), programming words a host sends, and lap timing like any
car (the lap sensor decodes addresses 0..7; accessory replies after word 8 are attributed to address 6
and after word 9 to address 7, `main_loop.c:112-119`). With the 6-driver display (`cfg_car_count` = 6)
addresses 6 and 7 are counted (laps, events) but never ranked. H.

### 3.8 Pause, chequered flag, end of race

None in V339. There is no pause state, no lap target, no race end: after lights out the CU stays in
state 5 until something re-arms or interrupts it (START → new start; PACE → pace car; `J` word 0-3 →
state 8; `G`; overcurrent → state 4, the race then continues). Word 7 ("chequered flag" in
`docs/protocol.md`) is never emitted by the CU itself; it only passes through from a host `J`. H.

---

## 4. Controllers, fuel, pit lane, accessory replies

### 4.1 Fuel inputs and the TA bit

- **fuel_on / fuel_real** come from the matrix scan with the strobe PORTC0 low: PINC6 low → fuel_on,
  PINB0 low → fuel_real; both forced to 0 when `cfg_prog_enable` = 0 (`rank_tracker.c:142-155`). H for
  the code; M that they are the fuel switch positions "on" and "real" (they are status bits 0 and 1,
  which carreralib calls FUEL_MODE and REAL_MODE). They are refreshed only when the state machine reads
  the keys (states 1, 2, 3, 5, 7, 11, 23, 24, 32): during a countdown they keep their last value.
- **pit_adapter** is set once, by a reply in the power-up detection window (§4.6); never cleared.
- **"CU fuel mode"** below = (fuel_on OR fuel_real) AND pit_adapter. Without the pit lane adapter the
  CU computes no fuel at all, and instead sets the **TA bit** of every controller word and of the pace
  car word: **TA = (fuel_on OR fuel_real) AND NOT pit_adapter** (`cmd_dispatcher_word_composer.c:87`).
  H (code); M that the cars then run their own fuel simulation.

### 4.2 Controller input, once per cycle per address 0..5 (`word_cycle.c:116-172`)

1. **Source**, first match wins (H):
   - `C` table entry ≠ 0 → throttle = entry & 0x0F, lane button pressed if entry bit 4 is set;
   - else the receiver byte for that address ≠ 0 (WIRELESS+ style digital receiver, decoded by the
     INT0/INT2 pulse ISRs into `0x80 | pressed << 4 | throttle`, `controllers_misc.c:120-154`) → same
     fields; the byte is cleared once used;
   - else the wired socket: addresses 0-1 = ADC channel i and PINB bit i+4; addresses 2-3 the same when
     no receiver line is active, else absent; addresses 4-5 = ADC channel i−2 and PINB bit i+2 when a
     receiver line is active, else absent; absent = throttle 0, button released. hw8 dependent.
   - wired throttle = 0 if ADC < 31, else min(ADC − 30, 255) >> 4 (10-bit ADC, 16 counts per step,
     `batch_15xx_1axx.c:174-186`); the lane button is the raw pin (1 = released).
2. **Activity** (throttle ≠ 0 or button pressed) reloads the idle power-off timer. `press_edge` = button
   pressed now and released in the previous cycle.
3. **`C` expiry**: the counter (0x3C from each `C`) loses 1 per controller word, 6 per cycle; at 0 the
   whole table is cleared → **10 cycles = 751 ms** after the last `C`.
4. Fuel logic (§4.3) unless cars_held.
5. `slot.sw` and `slot.throttle` are stored and the word is composed (§4.7). The throttle stored is the
   one after the fuel and penalty caps; it is also what the false-start check and the active words read.

### 4.3 The fuel model (`word_cycle.c:175-251`), per address i, once per cycle, skipped while cars_held

Let C = capacity of car i (`prog_ticks[i]` = word-2 value × 1988), t = remaining fuel (`slot.fuel`),
thr = throttle from §4.2.

**a. Pit bookkeeping** (only when `slot.pit` = 1, any fuel mode):
- penalty bit of i set and thr = 0 → clear the penalty bit and `pit`;
- otherwise if thr > 5: `pit_acc` += thr;
- then if `pit_acc` ≥ 151 (0x97) or thr > 12: `pit_acc` = 0, `pit` = 0, queue **word 5/i = 0 ×1**
  (the car is leaving the pit lane; the CU detects the exit from the throttle, not from a sensor).

**b. CU fuel mode** ((fuel_on OR fuel_real) AND pit_adapter):
1. fuel_off_announced = 0.
2. **Consumption**: t = max(t − thr, 0). One unit per throttle step per cycle.
3. **Empty**: if t = 0, thr is capped at **10**.
4. **In the pit** (`pit` = 1):
   - if t = 0: t = (C / 14) × 2 − 1 at once (a 2/14 reserve);
   - if thr = 0: if the lane button is pressed and t < C: **t += 150** per cycle; when t passes C:
     t = C − 1 and queue **word 5/i = 0 ×1** (refuel complete). And while thr = 0 the lane button is
     hidden from the car (`sw` forced to released).
5. **Gauge**:
   - t ≠ 0: level = t / (C / 14), +1 if below 14 → **1..14** = `slot.tank` (the status-frame fuel);
     gauge = (level + 1) / 2 → 1..7; if gauge ≠ `status` & 7 queue **word 10/i = gauge ×1**;
     `status` = gauge (bit 3 cleared).
   - t = 0: `tank` = 0; if `status` & 7 ≠ 0 queue **word 10/i = 0 ×1**; `status` = 8 (bit 3 = empty).

**c. Not CU fuel mode**: if fuel_off_announced = 0: set it and queue **word 10/i = 15 ×1** — one global
flag, so only the first address processed after the switch gets it (H; probably a V339 slip, keep it
or send it to all six, §8); `status` = 0; t = C − 1 (always full). `tank` is not touched.

**d.** `slot.fuel` = t. If the penalty bit of i is set: thr capped at 10, `status` |= 8.

Real durations (H for the arithmetic): full throttle empties a tank of word-2 value V in
V × 1988 / 15 cycles = **V × 9.95 s**; refuelling from empty takes V × 1988 / 150 cycles =
**V × 0.995 s** of button-held standstill. Default V = 8: 80 s of full throttle, 8 s to refuel.

**Real fuel mode**: same consumption, same refuel (H). The only difference is the idle status word
(§5.1): with fuel_real and pit_adapter the cars receive the full status nibble (gauge + bit 3),
otherwise only bit 3 (M: the car uses the gauge itself in real mode, e.g. weight).

**Empty tank consequences**: throttle capped at 10; `status` bit 3 (sent to the car in the idle word);
word 10 = 0 once; **laps are not counted while `fuel` = 0** unless PINB.1 is high (§7.1).

**Penalty** (`penalty_mask`, bit per address; H for the code, L for the meaning "pit lane speeding /
drive-through"): set by reply type 4, or type 3 when the car's throttle is ≥ 11; effects: throttle cap
10, `status` bit 3, laps not counted, no word 5 = 1 at pit entry; cleared by stopping (thr 0) in the
pit lane, and for everyone at lights out.

### 4.4 Capacity, starting fuel, persistence

- J word 2, address 0..5, value V: C = (V < 2 ? 8 : V) × 1988 for that address, and `slot.fuel` = C
  (the CU-side tank is refilled at once); the car itself receives the raw V (`cmd_prog_car.c:27-37`).
- Fuel key level k (0..9): V = k + 2 for **all six** addresses (`state_machine.c:673-679`).
- Factory default: V = 8, C = 15 904 (0x3E20) (`parser_settings.c:70-81`).
- Capacities persist in EEPROM (§5.5); the remaining fuel does not (refilled at power-up by
  `slots_init` and at arming).
- At arming (`ready_check`): full tanks, `tank` 14, word 10 = 7 (§3.1). On the grid: lane button
  lowers the start fuel by 2/14 (§3.2).

### 4.5 Status frame fields related to fuel and pit

Fuel chars = `slot.tank` 0..14 for addresses 0..5, constant `0` for 6 and 7. It is 0 for every car
until the CU has run in CU fuel mode or armed a start with `ready_check` (the not-CU-fuel path never
writes `tank`). Flags bit 0 fuel_on, bit 1 fuel_real, bit 2 pit_adapter, bit 3 PINB.1 high. Pit mask =
`slot.pit` of addresses 0..5. Byte by byte in §6.4.

### 4.6 Accessory replies on the rails — pit lane adapter, Check Lanes (`main_loop.c:239-348`)

The pit lane and the Check Lanes are not CU inputs: the accessories answer on the rails after the
word of the car they saw. Sampling is hw8 dependent; the logic is:

- **When**: after each controller word 0..5 and after words 8 and 9 (attributed to addresses 6 and 7),
  if the rail output is on (`main_loop.c:112-119`).
- **Sampling** (hw5): the CU switches its rail output off during each sample and reads ADC7 nine times,
  bit = majority of (ADC ≥ 0x33) (`batch_15xx_1axx.c:49-65`). Start bit at ≥ 2369 µs after the word
  ended; reply bit b (0..13) in the 50 µs window (2368 + 256 (b+1), 2418 + 256 (b+1)] µs. Bits 5..12 are
  sampled only when timed_replies, else read as 0. A missed window or bits 0-4 all 0 abandon the reply.
- **Decoding** (end of the window, H):
  1. bit 13 must be 1, else nothing. Then the address's bit is set in the acknowledge mask.
  2. During the power-up **detection window** (`detect_window` ≠ 0, 0x21 ticks ≈ 0.5 s after state 0,
     and again after state 2): only a reply after word 0 counts: bit 0 → **pit_adapter** = 1,
     bit 1 → **timed_replies** = 1. Nothing else.
  3. In state 2: bits 0-4 = 10 → `H60` (accessory confirms its setting). Nothing else.
  4. **Type** = bits 2-4: 1 → `slot.pit` = 1 (car in the pit lane), and if fuel_on/fuel_real and no
     penalty queue **word 5/i = 1 ×1**; 2 → clears a flag nobody reads; 3 → penalty if `slot.throttle`
     ≥ 11, sets the unread flag; 4 → penalty.
  5. **Sector** = bits 0-1: if ≠ 0 and (PINB.1 low or host_seen): `car.time` = (ms clock latched at the
     end of the word) − bits 5..12 (0..255 ms); `car.pending` = sector 1..3. The lap task then treats it
     exactly like a CU-sensor crossing (§7).
- **Acknowledge**: word 9, when the mask is non-zero, carries it (8 bits, address 0 first) instead of
  the active word, then the mask is cleared (`word_cycle.c:302-306`).

### 4.7 The other words of the cycle

- **Controller words 0..5 and pace word 7** (`cmd_dispatcher_word_composer.c:81-115`): 9 bits, in wire
  order A2 A1 A0 SW G3 G2 G1 G0 TA (the stored word is shifted out least significant bit first,
  `main_loop.c:163-170`): A = address, SW = **1 when released, 0 when pressed**, G = throttle 0..15,
  TA as §4.1. While cars_held, (throttle_alt, sw_alt) replace (throttle, sw). H.
- **Active words 8 and 9** (`word_cycle.c:307-319`): 7 bits, wire order: "throttle ≠ 0" flag of address
  0, 1, … 5, then the count of those flags & 1 (a parity bit). Only the throttle counts, not the lane
  button. H.
- The **start bit** is not in the stored words: it is the tail of the gap. Each reload puts the output
  in the non-inverted mode (`main_loop.c:157-158`) with OCR1B = period − 50 (line 160), so the line is
  high through the gap and low for its last 50 µs — the shape of a 1 bit (a 1 data bit uses the same
  mode, a 0 the inverted one) — and data bit 0 follows at once (§0.1). Physical layer, M — compare on
  the analyzer.

---

## 5. Car programming

### 5.1 The programming slot (word 6) and the inject queue

- **Queue** (`batch_15xx_1axx.c:125-133`, `word_cycle.c:276-298`): 32 entries {u16 word, repeat}.
  Push stores `(word | address << 5) << 4 | (value & 15)` and the repeat as given, head = (head+1) & 31,
  **no full check** (a 33rd unsent push overwrites the oldest entry, even one being repeated). Pop, once
  per cycle at word 6: if the entry at the tail has repeat ≠ 0, send it, repeat−−, and advance the tail
  when it reaches 0. A word with repeat r therefore occupies r consecutive cycles (r × 75 ms).
- **Repeat 0 stalls the queue** (H): the tail never moves past an entry whose repeat is 0, so a `J`
  with repeat `0` blocks every later word until 32 more pushes wrap the head over it. V339 bug.
- **Idle slot**: with nothing queued, word 6 carries **word 4 for address n**, n = 0..5 round robin
  (each address every 6 cycles, 451 ms), value = `status` & 0x0F if pit_adapter and fuel_real,
  else `status` & 0x08. The slot is never empty. H.
- On the wire (12 bits, stored word shifted out LSB first): value bits 0..3, word bits 0..4, address
  bits 0..2 — the layout hw8 already uses in `prg_word()`. H for the order.

**Every programming word V339 emits by itself** (plus whatever a host sends with `J`). Meaning column:
M unless stated.

| Word / address | Value | ×Rep | Trigger | Source | Meaning |
|---|---|---|---|---|---|
| 0 / 0..5 | 15 | 2 | factory reset (ESC at power-up) | `state_machine.c:100` | max speed |
| 1 / 0..5 | 15 | 2 | factory reset | `:102` | brake |
| 2 / 0..5 | 8 | 2 | factory reset | `:103` | tank size |
| 0 / 0..5 | {1,2,3,5,6,7,9,11,13,15}[k] | 2 | SPEED level k, START | `:638-669, 682-687` | max speed |
| 1 / 0..5 | k + 6 | 2 | BRAKE level k, START | `:670-672` | brake |
| 2 / 0..5 | k + 2 | 2 | FUEL level k, START | `:673-679` | tank size |
| 4 / n | `status` nibble or bit 3 | 1 | idle word-6 slot, round robin | `word_cycle.c:283-296` | fuel gauge 0..7 + bit 3 empty/penalty |
| 5 / 0..5 | 1 | 1 | arming with `ready_check` | `state_machine.c:315` | pit / refuel indicator on (L) |
| 5 / 0..5 | 0 | 1 | START in 24 (countdown starts); ESC in 24 | `:740, :752-753` | off |
| 5 / 0..5 | 1 | 1 | START in 32 with `ready_check` | `:927-928` | on |
| 5 / i | 1 | 1 | pit entry (reply type 1), fuel switch on, no penalty | `main_loop.c:316-317` | on |
| 5 / i | 0 | 1 | pit exit detected; refuel complete | `word_cycle.c:187, 211` | off |
| 6 / 0 | 9 | 1 | arming, no host seen | `state_machine.c:309` | clear the position tower |
| 6 / i | rank 1..8 | 1 | rank of a seen car changed, i < car count | `rails_emitter.c:210-214` | tower: car i in position |
| 8 / j | 1 | 1 | counted lap that is a best lap, j = 0..7 | `rails_emitter.c:165` | best lap (L) |
| 9 / j | 1 | 1 | counted lap, not a best lap | `rails_emitter.c:160` | lap (L) |
| 10 / 0..5 | 7 | 1 | arming with `ready_check` | `state_machine.c:314` | fuel gauge full |
| 10 / i | gauge 0..7 | 1 | gauge changed (CU fuel mode) | `word_cycle.c:228, 233` | fuel gauge |
| 10 / i | 15 | 1 | first car processed outside CU fuel mode (also at power-up) | `word_cycle.c:238-241` | gauge off (L) |
| 10 / i | tank / 2 | 1 | grid fuel choice | `state_machine.c:767` | fuel gauge |
| 11 / i | 1 | 1 | false starter, 31 → 32 | `:876` | false start (L) |
| 16 / 7 (F0) | 5 | 1 | arming; 32 → 24; each blink-on in 31 | `:306, :923, :853` | start light: 5 lamps |
| 16 / 7 | 1, 2..5 | 1 | countdown lamps | `:738, :828` | start light: n lamps |
| 16 / 7 | 0 | 1 | false start detected; lights out; ESC in 24; blink-off in 31 | `:786, :806, :751, :861` | start light off |
| 17 / 7 (F1) | leader laps >> 4 | 1 | leader lap count changed, no host seen, PINB.1 low | `rails_emitter.c:223` | lap counter high nibble |
| 18 / 7 (F2) | leader laps & 15 | 1 | same | `rails_emitter.c:224` | lap counter low nibble |
| 19 / 7 (F3) | 0 | 1 | power-up (state 0) | `state_machine.c:85` | unknown (L: accessory reset) |
| 20 / 7 (F4) | 15 | 1 | power-up; end of state 2 | `:86, :231` | unknown (L: accessory query / normal mode) |
| 20 / 7 | 1 | 2 | entering state 2 | `:128` | accessory setting mode, value 1 (L) |
| 20 / 7 | `seq_step` + 1 (1..4) | 2 | SPEED in state 2 | `:224` | accessory setting value (L) |

### 5.2 CU keys: Speed / Brake / Fuel (states 5 → 7 → 8)

**Opening** (state 5, key 5/6/7, only if `cfg_prog_enable`; `state_machine.c:332-383`): click `H45`;
`slot_target` = key − 5 (0 speed, 1 brake, 2 fuel); level k = byte 13 (speed), byte 14 (brake) or
`prog_ticks[0]` / 1988 − 2 (fuel, from car 0's capacity); lamps = bar L1..L(k/2+1) steady
(k > 9: L1 only); → **7**. The opening press does not step the level.

**State 7, every step** (`state_machine.c:568-703`):
- Display: step counter +1; the lamp (k/2)+1 **blinks** (toggles every step, ≈ 6.7 Hz) when k is even,
  is **steady** when k is odd; lower lamps stay steady. In user levels L = k + 1 (1..10): L even →
  lamps 1..L/2 steady; L odd → lamps 1..(L−1)/2 steady and lamp (L+1)/2 blinking. k > 9 → k = 0 and
  all lamps off (this is the wrap 10 → 1).
- **Same key again** (event = 5 + `slot_target`): k + 1, click. The two other level keys are ignored.
- **ESC**: click → 4 (nothing sent, nothing saved).
- **START**: speed: byte 13 = k, value = {1,2,3,5,6,7,9,11,13,15}[k]; brake: byte 14 = k, value =
  k + 6 (6..15); fuel: value = k + 2 (2..11), `prog_ticks[0..5]` and every slot `fuel` = value × 1988.
  `L195`; queue **word `slot_target` / address a = value ×2 for a = 0, 1, 2, 3, 4, 5** (12 cycles,
  0.90 s); L1 on → **8** (save, 1.50 s).
- **No timeout**: state 7 waits for ESC or START forever. H.

RaceLab's `live_walk_steps` model (`racelab/src/racelab/app.py:63-75`: open, step 1..10 upward with
wrap, START validates) matches V339. Its "current" level is V339's stored k + 1 (bytes 13/14, or car 0's
capacity for fuel), not what the car on the track holds.

### 5.3 Code key — car address coding (states 5 → 11 → 12..22 → 4)

**Opening** (state 5, CODE, only if `cfg_prog_enable`; `state_machine.c:385-399`): L1 on, L3 off;
**cars_held = 1**; repetitions `seq_step` = 1; for addresses 0..5 and 7: throttle_alt = 0, sw_alt = 1
→ **11**.

**State 11** (`state_machine.c:444-492`), every step:
- ESC: click → 4 (cancel).
- CODE: click; repetitions 1 → 2 → 3 → 1; lamps 1: L1, 2: L1-L2, 3: L1-L3.
- Selection, exactly as coded: `found = none; for i in 0..5 { if button[i] pressed: found = (found ==
  none) ? i : none; if throttle[i] != 0: found = none }` (controller values, still read while held).
  If found: target = i, `L195`, L2 and L3 off → 12. So: press the lane button of the controller whose
  address the car must take, throttle released.

**States 12..22** (`state_machine.c:495-557`). One line = one step (75 ms). "Press"/"release" = the SW
bit of address i's controller word (sw_alt 0/1); every other controller word sends throttle 0,
released.

| State | Lamps added | Rail |
|---|---|---|
| 12 | L1 | press |
| 13 | | release |
| 14 | L1, L2 | press |
| 15 | | release |
| 16 | | **track power off** (rail_off = 1), wait 0x21 (7 steps, 0.53 s) |
| 17 | L3 (at the end) | **track power on**, wait 0x21 (0.53 s) |
| 18 | L3 | press (after the wait) |
| 19 | | release |
| 20 | L4, L3 | press |
| 21 | | release, wait 0x21 (0.53 s) |
| 22 | L5 (if repeating) | after the wait: repetitions − 1; 0 → **4** (done, cars released); else → 18 |

Sequence: press-release twice, 0.53 s power cut, 0.53 s, then (press-release twice, 0.53 s) ×
repetitions. ESC is not read after state 11. rail_off also stops accessory reply sampling and the
overcurrent test. H (code); M that rail_off = power cut (the output pin is disconnected and left low,
and the line is high between words). The hw8 README's "rail procedure unknown" is answered here, to
confirm on the analyzer.

### 5.4 The `J` command (`cmd_prog_car.c:18-47`)

Parse, no validation: a = (char1 × 16 + char0 − '0') & 0xFF (the `B` byte word | address << 5),
b = char2 − '0' (value), c = char3 − '0' (repeat). The checksum character is never checked.

1. **Always**: queue (a, b, c) → the word goes on the rails c times (c = 0 stalls the queue, §5.1).
2. **Word 2 at address 0..5**: V = b < 2 ? 8 : b; capacity[address] = V × 1988 and slot `fuel` =
   the same (refilled). The variable a is then overwritten by the address (the original mutates it).
3. **State 8**: if (a & 0x0F) < 4 and !(a & 0x10) and a < 0xC0 → `sm_state` = 8, from any state.
   With the mutation: words 0, 1, 3 at addresses 0..5, and word 2 at addresses 0..3; **not** word 2 at
   addresses 4 and 5 (their new capacity is saved only by a later save). Consequence: a speed, brake or
   tank `J` **aborts a start sequence, a false start, a key setting or a Code sequence** and saves the
   settings (1.50 s of chase light), then idle. Words 0, 1, 3 change nothing in the record, the save
   rewrites it anyway (20 EEPROM writes per `J`).
4. **a = 6** (word 6, address 0) and b = 9 → host_fuel_ok = 1 (the tower-clear word went out in step 1).
5. else **a = 0xF5** (word 21, address 7) → lane_timing_mode = b. When ≠ 0, the CU's own lap sensors
   report sensor A as car 0 and sensor B as car 1 (sector 1) without decoding the car, and the lap
   task only logs ring events (no laps, ranks, beeps) (`timer2_tick.c:84-86, 106-108`,
   `rails_emitter.c:124`). H (code), L (purpose: per-lane timing).

### 5.5 Settings in EEPROM

20-byte record at EEPROM addresses 8..27 (`main_exit.c:77-81`, `state_machine.c:706-726`,
defaults `parser_settings.c:70-81`):

| Byte | Content | Default | Changed by |
|---|---|---|---|
| 0-11 | capacity of addresses 0..5, u16 little-endian, V × 1988 | 0x3E20 (V = 8) | `J` word 2; FUEL level; factory reset |
| 12 | sound on (1) / off (0) | 1 | START held at power-up |
| 13 | last SPEED level k (0..9) | 9 | SPEED level + START |
| 14 | last BRAKE level k (0..9) | 9 | BRAKE level + START |
| 15 | `sensor_sector`: sector the CU's own lap sensor reports when timed_replies and PINB.1 low (0 = sensor ignored) | 1 | state 2 |
| 16 | display / ranking size: 6 or 8 | 8 | state 3 (BRAKE at power-up) |
| 17 | `cfg_no_auto_off`: 1 = no idle power-off and no automatic power-on after an overcurrent | 0 | FUEL held at power-up |
| 18 | `cfg_prog_enable`: 0 = fuel switch read as off, Speed/Brake/Fuel and Code keys disabled | 1 | CODE held at power-up |
| 19 | 8-bit sum of bytes 0..18 | | every save |

- Loaded at power-up; bad checksum → defaults written to RAM and EEPROM.
- Saved by states 8-9 only: all 20 bytes, one per cycle (1.50 s), lamps chasing. Triggers: power-up
  keys ESC, START, FUEL, CODE; end of state 2 (if `sensor_sector` changed) and of state 3; START in
  state 7; `J` word 0-3 (§5.4). State 8 first waits for ESC and START to be released.
- EEPROM byte 1 = 0x55: bootloader request written by `GB` (§6.6). Bytes 0, 2..7 unused by the app.
- Not persisted: remaining fuel, laps and times, ranks, the `:` mask, rank_mode, host flags, pace car.

---

## 6. Serial protocol, CU side

### 6.1 Receiving and answering (`isr_batch2.c:68-133`, `cmd_dispatcher_word_composer.c:32-64`, `isr_batch1.c:45-58`)

`serial_state`:

| State | Byte received | Action |
|---|---|---|
| 0 idle | `"` | → 1; host_seen = 0xFF (sticky); serial timeout = 255 ms |
| | other | ignored |
| 1 letter | `0` `?` `I` | → 6 (no echo yet) |
| | `:` `=` `C` `E` `G` `J` `T` | parameter pointer = buffer start; → 3; **the letter is echoed at once** |
| | anything else | **`#` at once**; → 0 (the rest of the frame is ignored up to the next `"`) |
| 3 parameters | any | stored at pointer++ (no bound, the checksum char and `$` included; a `"` is stored as data, no resync); `$` → 7 |
| 6, 7 | any | ignored: the frame waits for the main loop |
| 2 | any | ignored: a reply is being sent |

- **Timeout**: decremented every ms; at 0 → state 0 (`timer2_tick.c:69-76`). It is stopped when a
  parameter frame executes and when a reply ends. A frame must be complete and executed within 255 ms
  of its `"`. H.
- **Execution** (main loop, once per word, so up to 7.5 ms after the frame ends):
  - state 6: `?` builds the status or event reply, `I` the `I` reply, `0` the version; then state 2,
    **the letter is sent**, then the TX interrupt sends the buffer up to and including the first `$`
    (or `#`). Any other letter in state 6 is impossible.
  - state 7: timeout stopped; handler by letter; then **`$`** unless the letter is `E`; state 0.
- So a parameter command is answered `X` (at reception of the letter) + `$` (after execution): `"J…$`
  → `J$`, and the same for `T`, `:`, `=`, `C`, `G`. `E` (outside update mode) → `E` only. Unknown
  letter (`B`, `F`, …) → `#`.
- **Checksums**: incoming checksums and lengths are **never checked** (every handler reads fixed
  positions). Outgoing: `reply_append_checksum` stores `'0' | (sum of the buffer bytes before it) & 15`
  (`controllers_misc.c:74-82`); the echoed letter is not part of the sum, the `:` of the status frame is.
- One frame at a time: bytes arriving while a frame waits (≤ 7.5 ms) or a reply is sent (19 bytes ≈
  10 ms at 19200 baud) are lost, including a new `"`.

### 6.2 Commands

| Letter | Parameters read | Effect | Reply on the wire | Source |
|---|---|---|---|---|
| `0` | — | version | `0` `5339` `4` `$` (`053394$`) | `cmd_i_version_exclusion.c:24-32` |
| `?` | — | oldest timer event, else status (§6.3, §6.4) | `?` + 12 or 18 bytes | `cmd_status_frame.c:36-119` |
| `I` | — | constant | `I` `I9$` (`II9$`) | `cmd_i_version_exclusion.c:12-20` |
| `J` | 4 chars | §5.4 | `J$` | `cmd_prog_car.c:18-47` |
| `T` | char 0 | pending key = char − '0' (one deep, a later `T` overwrites it); consumed by the next state that reads keys (§2), so a `T` sent while the state machine ignores keys (countdown, save, Code sequence…) acts later, in another state | `T$` | `parser_base.c:15-18`, `button_event.c:52-58` |
| `:` | 2 chars | exclusion_mask = (c0 − '0') + c1 × 16 (a `B` byte). Overwritten by the start sequence: 0xFF at arming, 0 at lights out and at ESC from the grid | `:$` | `cmd_i_version_exclusion.c:67-73` |
| `=` | char 0 | v = c0 − '0': bit 0 or bit 3 → `car_table_reset()` (ms clock 0, laps, best, ranks) + event ring emptied; rank_mode = bit 1 (0 race, 1 best lap). c1 is parsed, unused. `=10` = reset + race ranking, `=2x` = best-lap ranking without reset | `=$` | `parser_settings.c:14-32` |
| `C` | 12 chars | table[i] = (c[2i] − '0') \| (c[2i+1] == '1' ? 0x10 : 0), i = 0..5; expiry counter 0x3C (§4.2) | `C$` | `cmd_ctl_table.c:15-27` |
| `G` | char 0 | g_param = c0 − '0'; **`sm_state` = 5 at once** (aborts any state); §6.6 | `G$` | `cmd_dispatcher_word_composer.c:57` |
| `E` | line | E pending (used only in update mode, §6.6) | `E` (no `$`) | `cmd_dispatcher_word_composer.c:52, 60` |

`C` table entries: 0 = no host value (the controller drives); `P` (0x20) = host throttle 0 (bit 5 is
ignored, the entry stays non-zero); lane char `1` = button pressed. H.

### 6.3 Event ring and timer-event reply

- **Ring** (`event_ring_reset.c:6-13`, `rails_emitter.c:185-194`, `cmd_status_frame.c:93-117`):
  8 records × 6 bytes {car 0..7 (8 = empty), time u32 ms, sector − 1}. Written by the lap task for
  every accepted crossing (§7.2). **No full check**: with 8 unread records the 9th overwrites the
  oldest unread one; the reader then returns that newest record first and the older ones after it.
  Emptied at power-up and by `=` bit 0/3.
- **Reply**: `?`, then `'0' + ((car + 1) & 15)`, then the time as 4 bytes most significant first, each
  as low nibble then high nibble (`'0'` + n, so 10..15 are `:`..`?`), then `'0' + sector` (1..3),
  checksum, `$` — 13 bytes on the wire. The record is then marked empty.
- **Time** = `tick_clock32` = ms since the last `car_table_reset` (power-up, arming without a host,
  `=` bit 0/3); wraps after 49.7 days.
- **Where duplicates come from** (H for each code path, M for which ones RaceLab sees,
  `racelab/src/racelab/sim/virtual_cu.py:288` simulates them):
  1. logging is not debounced: every accepted crossing is written, also inside the 501 ms window the
     lap counter ignores (§7.2). A car re-identified by the CU sensor after its 5 ms quiet re-arm, a
     car seen by both lane receivers at different moments, or a Check Lane set to sector 1 plus the CU
     sensor each give two records with close times;
  2. accessories answer until acknowledged by word 9 (§4.6): a repeated reply gives a second record
     with (nearly) the same time (L);
  3. not a duplicate but a loss: one pending crossing per car until the lap task visits that car
     (every 8 words, 60 ms); a second crossing in between overwrites the first.

### 6.4 Status frame, byte by byte (`cmd_status_frame.c:43-92`)

| Wire | Buffer | Content | Source of the value |
|---|---|---|---|
| 0 | (echo) | `?` | dispatcher |
| 1 | [0] | `:` | |
| 2..7 | [1..6] | `'0'` + fuel of addresses 0..5 | `slot.tank`, 0..14 (§4.3) |
| 8, 9 | [7, 8] | `0`, `0` | constant: no fuel for addresses 6, 7 |
| 10 | [9] | `'0'` + phase 0..9 | `sm_state` (§2.1) |
| 11 | [10] | `'0'` + flags | 1 fuel_on, 2 fuel_real, 4 pit_adapter, 8 PINB.1 high |
| 12 | [11] | `'0'` + pit bits of addresses 3..0 | `slot.pit` (bit n = address n) |
| 13 | [12] | `'0'` + pit bits of addresses 5, 4 | bit 1 = address 5, bit 0 = address 4 |
| 14 | [13] | `'0'` + display size | byte 16 of the settings: 6 or **8 (default)** |
| 15 | [14] | `'0'` + (RAM 0x0219 & 15) | always `0` |
| 16 | [15] | `'0'` + (RAM 0x0219 >> 4) | always `0` |
| 17 | [16] | checksum of wire bytes 1..16 | |
| 18 | [17] | `$` | |

RAM 0x0219 has no writer in the whole reconstruction (only an RX overflow of more than 250 parameter
characters could reach it): **the "two extra bytes" are always `00`**. H. carreralib reads wire bytes
2..9 as 8 fuel nibbles, then phase, mode, pit (`B`), display, and skips the two extra bytes
(`carreralib/src/carreralib/cu.py:140-149`). Flag bit 3 is carreralib's LAP_COUNTER_MODE; in V339 the
same pin, high, also bypasses the lap filter, enables the PD5 pulse at lights out, blocks the leader
lap words and blocks accessory crossing times when no host is seen (M: "lap counter connected" is
carreralib's reading; L: polarity).

### 6.5 Version and `I`

- `0`: `'5'` + `"339"` from flash 0x37FB + checksum + `$`. Flash 0x37F0 also holds the identification
  string `#BBLACKB_NF339#` (`data.c:24`), read by update tools, not sent by the app.
- `I`: the buffer is `I`, checksum of `I` (`9`), `$`; with the echoed letter the wire shows `II9$`.
  Purpose unknown (M: presence test).

### 6.6 `G` and `E` — bootloader and update stream (`state_machine.c:253-273`, `batch_15xx_1axx.c:282-451`)

The dispatcher sets g_param and forces state 5 (whatever was running: a start, a save in progress —
which then leaves a half-written record, detected by its checksum at the next power-up). At the next
state-machine step (≤ 75 ms), in state 5:

- **g_param = 0x12 (`GB`)**: interrupts off, **EEPROM byte 1 = 0x55**, watchdog 15 ms, wait → reset →
  the bootloader (not reconstructed) finds 0x55 and stays in update mode (M). `GB` is therefore
  answered `G$` before the restart.
- **other non-zero g_param**: rail update stream mode: idle timer reloaded, rail_off = 1, `L240 H250`,
  `op_mode` = 2, slot 0 reprogrammed (gap 0x0834, 14 bits, word 0xFF | g_param << 9), cycle restarted,
  `delay_ticks` 0x42. From then on the main loop only runs `update_stream_step`: each `E` line (groups
  of 4 hex digits, minus a running key that starts at 0x38, divided by 0xC5, with a checksum; a bad
  checksum hangs the CU, `batch_15xx_1axx.c:317-323`) is decoded, answered `$`, and its bytes are
  clocked onto the rails as 14-bit words (0x200 | ~byte), then a checksum word, then a restart
  (`fnptr` = 0). The state machine, timing and serial queries other than the dispatcher no longer run.
  L: firmware update of a device on the track. Out of scope for hw8 (§8).
- g_param = 0 (`G0`): nothing, except that the state machine was forced to 5.
- `E` outside update mode only sets the pending flag (answered `E`, no `$`); a stale pending `E` is
  consumed if update mode starts later.

---

## 7. Lap counting, ranking, position tower

### 7.1 Crossing sources

- **CU lap sensors** (hw8 dependent; `isr_batch1.c:64-101`, `timer2_tick.c:78-157`): two inputs,
  A (ICP1, PD6) and B (INT1, PD3), M: the two lane receivers of the start/finish track. Each edge
  measures the infrared blink period with Timer2 (4 µs counts): d = (Δ + 8) >> 4 in units of 64 µs.
  **Two consecutive equal non-zero d** identify the car: address = (d − 1) & 7, i.e. **period =
  64 µs × (address + 1)** (the placeholders of `include/board.h` `BOARD_SENSOR_PERIOD_US` are right;
  V339 confirms with 2 periods, not 3). The input is then disabled; at the next 1 ms tick
  `car.time` = ms clock and `car.pending` = 1 (or `sensor_sector` when timed_replies and PINB.1 low).
  Re-arm: every ms, an edge or a high pin reloads a 5 ms counter; the input comes back after 5 quiet
  ms. In state 2 a sensor hit sets `sensor_sector` instead; in lane_timing_mode sensor A → car 0 and
  sensor B → car 1 without decoding.
- **Accessory replies** (§4.6): `car.time` = end-of-word ms − offset, `car.pending` = sector 1..3.

### 7.2 The lap task (`rails_emitter.c:108-232`), one step per word (7.51 ms)

**Phase 0** — one car per call, round robin over addresses 0..7 (each car every 60 ms):

1. Nothing pending → next call.
2. **Filter**: accepted only if the address is not in exclusion_mask **and** ((`slot.fuel` ≠ 0 and the
   penalty bit is clear) **or** PINB.1 high). Addresses 6 and 7 always have fuel (0xFFFF). A rejected
   crossing is dropped (no ring record). H.
3. s = pending − 1 (sector index 0..2), a = `car.time`. Unless lane_timing_mode:
   - **car not seen yet**: if s = 0: `prev_time` = a, seen = 1, `H60 -150`, phase → 1. (A first
     crossing at a Check Lane is only logged.)
   - **car seen**: d = a − `last_time` (previous event of this car, any sector). Only if
     **501 ms ≤ d** (0x1F5) and d < 0xFFFF0000:
     - s ≠ 0 (Check Lane): if s ≠ last sector and d < `min_gap[s]`: `min_gap[s]` = d, `H60 -60 H60
       -150` (best sector). Phase → 1.
     - s = 0 (finish line): **laps + 1**; lap time = a − `prev_time`; `prev_time` = a; best lap if
       lap time < `best` (then `best` = lap time; the first lap always is, `best` starts at 24 h).
       - if d < `min_gap[0]` and the last sector was a Check Lane: `min_gap[0]` = d; best lap →
         `H300 -150` + **word 8/car = 1**; otherwise `H60 -60 H60 -150` and **no word**;
       - else best lap → `H300 -150` + **word 8/car = 1**; otherwise `H60 -150` + **word 9/car = 1**.
       - Phase → 1.
4. Always (accepted): `last_time` = a, last sector = s, **ring record {car, a, s}**, then pending = 0.

**Phase 1** — ranking of addresses 0..n−1, n = display size (6 or 8) (`rank_tracker.c:75-122`):
rank = n − (number of other cars behind). Unseen cars keep rank n.
- rank_mode 0 (race): j is behind i if j is unseen, or i has more laps, or same laps and i's last
  sector is further, or same sector and i's `last_time` ≤ j's.
- rank_mode 1 (best lap, `=` bit 1): j is behind i if j is unseen; else if i has 0 laps: j has 0 laps
  and i's `prev_time` < j's; else j has 0 laps or i's best < j's best.

**Phase 2** — tower and lap counter:
- for each car i < n, seen, rank ≠ `rank_sent`: queue **word 6/i = rank ×1**, `rank_sent` = rank.
- if **no host has spoken since power-up**: find the first car with rank 1 (V339 searches without a
  bound: if no car below n has rank 1 — e.g. only addresses 6/7 crossed with n = 6 — it reads past the
  table; the port must bound it); if PINB.1 is low and its laps differ from the last sent: remember
  them and, if ≤ 255, queue **F1 = laps >> 4** and **F2 = laps & 15** (words 17/18 of address 7,
  the leader's lap number on the lap counter).
- Phase → 0.

### 7.3 Per-car state

`car_table_reset()` (`rank_tracker.c:46-64`) at power-up, at arming without a host, and on `=` bit 0
or 3: ms clock 0; per car laps 0, times 0, best 86 400 000 ms, `min_gap[]` 0xFFFF, pending 0, last
sector 0, rank 8, rank_sent 8, seen 0. The CU computes laps, best lap, best sectors and ranks itself,
but only reports events (`?`) and positions (tower words); lap times are not readable over the serial
link.

---

## 8. Porting plan for `firmware/hw8/app`

### 8.1 What the current hw8 app does differently from V339

| # | hw8 today | V339 | Where in hw8 |
|---|---|---|---|
| 1 | phases advance on ms deadlines, steps of 1000 ms | state machine stepped once per rail cycle; countdown lamps 14 steps = 1.05 s apart | `cu.h:15`, `race.c:32-48` |
| 2 | **random 200-1200 ms before lights out** | none: lights out 1.05 s after the 5th lamp, like every other step | `cu.h:16-17`, `race.c:39` |
| 3 | lights out shown 500 ms, green lamp | 1.05 s, lamps = only L3 (the idle pattern), no green | `cu.h:18`, `race.c:198-200` |
| 4 | armed: 5 lamps blinking | 5 lamps steady | `race.c:194-195` |
| 5 | false start: 3 s, then back to armed by itself | 0.98 s all lamps blinking (phase 8), then phase 9 until START, then armed; only the lowest offending address is flagged, gets word 11 = 1, status bit 3, a one-word throttle 3, its own lamp blinking | `cu.h:19`, `race.c:120, 130-131` |
| 6 | no phase 9 | phases 0..9 from `sm_state` (§2.1) | `cu.h:12` |
| 7 | START arms from phase 7 too; PACE toggles the pace car in any phase; no ESC abort | START arms only from state 5; ESC aborts from 24; PACE only from 5 (and back from 23); START ignored while the pace car is out | `race.c:87-95` |
| 8 | the `:` mask is never touched by the race | 0xFF at arming, 0 at lights out and at ESC | `protocol.c:105-107` |
| 9 | `=` always resets, no rank mode; clock never reset at arming | `=` bits 0/3 reset, bit 1 = rank mode; arming without a host resets the clock and the timing | `protocol.c:108-111` |
| 10 | fuel in 8.24 fixed point per ms, burn scaled by 1/(tank+1), ×2 in real mode, refill whenever the pit flag is set, empty → throttle 4 | §4.3: units per cycle, capacity V × 1988, burn = throttle, same in real mode, refill 150/cycle only stopped with the button held, empty → throttle 10, no fuel at all without the pit lane adapter (TA bit instead) | `race.c:8-12, 133-148` |
| 11 | status frame: 8 fuel nibbles (15 for 6/7, 15 when fuel is off), display `6`, no extra bytes, 17 bytes | §6.4: 6 tank levels 0..14 + `00`, phase 0..9, flags, pit, display `8` by default, `00`, 19 bytes | `protocol.c:49-58` |
| 12 | controller word SW = 1 when the lane button is **pressed** | SW = 0 when pressed | `rails_words.c:32` |
| 13 | TA = fuel switch on | TA = (on or real) and no pit lane adapter | `rails_words.c:77` |
| 14 | pace word = car word (7, throttle 8 or 0, lane = !pace) | throttle field alternating 4/12, or 7/15 with the pace car out; SW 0; held → 0 / released | `race.c:13, 150`, `rails_words.c:87-88` |
| 15 | active word: start, mask bits 5..0 (throttle **or lane**), "any" bit | throttle ≠ 0 flags of addresses 0..5 (address 0 first), then the parity of their count | `rails_words.c:46-54` |
| 16 | programming slot empty when idle | idle slot = word 4 status of one address per cycle (§5.1); the CU also emits words 5, 6, 8, 9, 10, 11, 16-20 by itself (table §5.1) | `rails_words.c:12-13, 78-80` |
| 17 | programming queue of 8, `#` when full, repeat 0 → 1 | 32 entries, never refused, repeat 0 stalls | `rails_words.c:15-18, 62-71`, `protocol.c:96-99` |
| 18 | CU keys: address 0 only, one value table {0,1,3,5,6,8,10,11,13,15} for all three, 20 s timeout, levels not stored, 1..5 steady / 6..10 blinking display, another level key switches the setting | addresses 0..5, three maps (speed table, brake k+6, fuel k+2 + CU capacity for all six), no timeout, levels stored in EEPROM, bar + blinking top lamp, other level keys ignored | `race.c:15-18, 66-86, 191-193` |
| 19 | `T` acts at once | `T` is a pending key consumed by the state machine at its next step, only in states that read keys | `protocol.c:102-104` |
| 20 | frames validated (length, nibble chars, checksum) → `#`; reply letter + `$` sent together after `$` | no validation; param commands echo the letter on reception and `$` after execution; unknown letter → `#` on reception | `protocol.c:63-128` |
| 21 | `I`, `E` → `#` | `II9$`; `E` → `E` | `protocol.c:63-90` |
| 22 | `J` word 2 stores the raw value | value < 2 → 8; CU capacity and tank refilled; words 0-3 at 0..5 force the save state (aborting a start); `J6091` sets host_fuel_ok; word 21/7 sets lane timing mode | `protocol.c:92-101` |
| 23 | no Code key | §5.3 | `race.c:96` |
| 24 | no power-up key options, no persistent settings | §2.2, §5.5 | — |
| 25 | overcurrent: retry after 1 s, give up after 5 cuts until armed | 7.5 s lamp countdown with beeps, power back with cars held for the last 0.7 s; no automatic power-on with `cfg_no_auto_off`; state machine sent to 4 | `main.c:34-51` |
| 26 | no idle power-off | 19.5 min without key or controller activity → power down (unless `cfg_no_auto_off`) | — |
| 27 | crossings only logged | lap task: laps, best lap, best sectors, 501 ms gap, ranks, tower words, leader lap words, beeps, words 8/9 to the car; crossings dropped for excluded, empty or penalised cars (§7) | `race.c:154-165` |
| 28 | pit flag set from a pin (`race_pit`) | pit entry from an accessory reply (type 1), pit exit from the throttle sum | `race.c:167-171` |

Version: hw8 answers `9001` on purpose (RaceLab tells the images apart by it); keep it (§8.6).

### 8.2 Ordered changes

1. **Hal requests first** (§8.4): word-done notification and slot period, lamp mask, track power
   from the app, accessory reply receiver, sensor identity per input, settings storage, standby.
   Steps 2-9 can be written and tested on the PC before the board answers them.
2. **`cu.h`**: replace `cu_t` with the V339 state of §0.3: `sm_state`, `delay_ticks`, `seq_step`,
   step counter, `slot_target`, `cars_held`, exclusion mask, host_seen, host_fuel_ok, pit_adapter,
   timed_replies, fuel_on, fuel_real, penalty_mask, detect_window, false_starter[6],
   fuel_off_announced, lane_timing_mode, rank_mode, pending key, idle counter, `C` table + expiry,
   `slot[10]` (§0.3 fields), `car[8]`, settings record (20 bytes, §5.5), inject queue (32 ×
   {u16, repeat}), buzzer queue (32 × {tone, duration}), event ring (8), lamp mask. Constants with
   their V339 values: capacity unit 1988, refuel 150, empty and penalty cap 10, pit exit sum 151 and
   throttle 12, lap gap 501 ms, delays 0x05/0x07/0x0F/0x21/0x3F/0x42/0x14D/0x29A timer ticks, idle
   0x3CF0 cycles, `C` expiry 60 controller words, detect window 0x21, defaults of §5.5.
3. **Word scheduler** (`main.c` + `rails_words.c`): one `cu_word_step()` per rail word, in V339
   order (§1.2-1.3): timer tick after words 0, 1, 2, 3, 7; idle step after word 3; arm reply sampling
   after 0-5, 8, 9; advance the cycle 0,4,1,5,2,8,3,6,7,9 (hw8's table is the same order rotated: keep
   it, but run the state machine while building word 7); build the next word; serial dispatch once per
   word; lap-task step once per word. The ISR only hands out the prebuilt word.
4. **`rails_words.c`**: controller word with SW = 0 pressed, TA = (on or real) and not pit_adapter,
   alternate pair while cars_held (§4.7); pace word (§3.6); active words with parity and the word-9
   acknowledge (§4.7, §4.6); programming slot from the 32-entry queue with V339 repeat semantics, idle
   word 4 round robin (§5.1).
5. **`race.c` → the state machine**: the 33 states of §2-§3 almost literally (same order of tests,
   same delays in timer ticks, same lamp patterns as a 5-bit mask, same beeps as {tone, duration}
   notes); `timers_update` (§1.4); power-up keys (§2.2); key setting (§5.2); Code (§5.3); pace car
   (§3.6); overcurrent sequence and idle power-off (§2.7). Delete `set_phase`, `rnd`, the ms
   deadlines, `race_lights`.
6. **Fuel and controller input** (per controller word, §4.2-4.3): `C` table, receiver byte, wired
   socket precedence; activity → idle reload; press edge; fuel model with the pit bookkeeping and the
   words 5 and 10. `race_pit()` goes away (pit = reply type 1).
7. **Lap task** (new section of `race.c`, or `laps.c` if `race.c` gets too long): §7.2 phases 0-2,
   ranks a/b, tower words, leader lap words with a bounded search, event ring (§6.3). Timestamps =
   ms since the last `car_table_reset` (power-up, arming without a host, `=` bit 0/3).
8. **`protocol.c`**: RX state machine of §6.1 (echo on the letter, `$` after execution, `#` on an
   unknown letter, 255 ms timeout, bytes ignored while a frame or a reply is pending; keep a bounded
   buffer and drop longer frames silently); handlers of §6.2 (`J` §5.4, `T` pending key, `=` bits,
   `:` mask, `C`, `G` → force state 5 then bootloader on `B`, `E` → `E`, `I` → `II9$`); status frame
   of §6.4; event reply of §6.3.
9. **Settings persistence**: the 20-byte record of §5.5 in a flash page, loaded at power-up with the
   checksum test and the defaults; save through states 8-9 (keep the 1.50 s chase as user feedback),
   but write the flash only if the record changed (V339 rewrites the EEPROM on every `J` word 0-3).
10. **Tests** (`tests/test_app.c`), driven per rail word and per state-machine step instead of per ms:
    - `0` → `053394$`-shaped answer with `9001`; `I` → `II9$`; `J…` → `J$`; `Z` → `#`; `E…` → `E`;
    - default status frame `?:000000000000800` + `2$` (19 bytes; flags 0, display 8);
    - start: START → phase 1, lamps 0x1F; START → phase 2, lamp L1; +14 steps per phase; phase 7,
      exclusion 0 and cars released at step 70, lamps = L3 only from step 71; phase 0 at step 84; no randomness (two runs equal);
    - false start in each of phases 2..6: phase 8 for 13 steps, then 9 until START, then 1; word
      11/i = 1 queued for the lowest offending address only; that car's word carries throttle 3 once;
    - `:` mask 0xFF from arming to lights out, then 0;
    - key setting: SPEED (opens at stored k = 9, bar L1-L5), three SPEED → k = 2, START → words 0/0..5
      = 3 ×2 in address order, byte 13 = 2, save state; BRAKE k → value k+6; FUEL k → k+2 and
      capacities (k+2) × 1988; ESC cancels; no timeout after 10 000 steps;
    - Code: CODE, lane button of address 3 → SW of address 3 = 0,1,0,1, power off 7 steps, power on,
      7 steps, 0,1,0,1, 7 steps, back to state 4; the other controller words throttle 0;
    - fuel (pit_adapter and fuel_on set): capacity 8, throttle 15 → empty after 1061 cycles, then
      throttle capped at 10, word 10 = 0, status bit 3; in the pit, stopped, button held → +150 per
      cycle, word 5 = 0 at full; without pit_adapter: TA bit set and fuel stays full;
    - grid fuel choice: lane-button edges in state 24 → tank 12, 10, …, 2, 14;
    - `J` word 0 address 2 during a countdown → state 8, then 4 after 20 save steps;
    - `J` with repeat 0: chosen behaviour (§8.6);
    - laps: first crossing → seen, no lap; second at +400 ms → logged, no lap; at +600 ms → lap 1, best,
      word 8 = 1, tower word 6/car = 1 after the ranking step; crossing of an excluded or empty car →
      no ring record;
    - pace word: field 4/12 alternating, 7/15 in state 23;
    - active word: bits for throttle only, parity bit; ack mask on word 9 after a reply;
    - `T2` sent during the countdown is executed after lights out (V339 quirk, keep or document).

### 8.3 Do not port (V339 bugs or hw5-only paths)

- unbounded RX buffer (§6.1), unbounded leader search (§7.2), odd-tank wrap on the grid (§3.2);
- the `J` word 2 at addresses 4-5 not triggering the save (port: save for 0..5; it changes no
  visible behaviour except persistence);
- the rail update stream (`G` other than `GB`, `E` lines, `op_mode` 2): answer `G$`, force state 5,
  ignore the parameter (§6.6);
- the write-only reply flag 0x020E;
- the hw5 socket remap of addresses 2-5 when a receiver line is active (`word_cycle.c:132-151`) and
  the ADC throttle curve: the hw8 controller driver delivers 0..15 and the lane button directly.

### 8.4 Behaviour that depends on hw8 hardware not identified yet

| V339 behaviour | What hw8 must provide (request to the drivers / board work) | Without it |
|---|---|---|
| word slot 7.51 ms, cycle 75.1 ms, app step per word | keep `RAIL_SLOT_US` = 7500 (V339: 7510 µs average, 0.13 % apart) and add a per-word "sent" counter or callback | — |
| Code key and overcurrent recovery cut the track power | `hal_track_power()` from the app (exists); overcurrent threshold on shunt R49 (V339: ADC6 > ADC7 + 70 or ADC7 < 100) | — |
| **accessory replies** (pit lane adapter, Check Lanes, pit flag, sectors 2-3, penalties, detection window) | sample the rail after words 0-5, 8, 9 with the drive off: start bit ≥ 2369 µs after the word, 14 bits at 256 µs spacing, 50 µs windows; deliver (address, 14 bits) to the app. Find the sense path on hw8 (shunt amplifier or a rail-voltage divider) | no pit_adapter → no CU fuel mode (cars run their own fuel through TA), empty pit mask, no Check Lane times, no penalties |
| start lamps L1..L5 individually (idle = L3 alone, bars, blinks, binary countdown) | `hal_lamps(uint8_t mask)` instead of `hal_start_lights(red_count, green)`; map L1..L5 to the hw8 lamps | patterns cannot be shown |
| buzzer: ≈ 500 Hz, ≈ 1 kHz, silence, notes queued by the app | `hal_beep(hz, ms)` non-blocking per note (the app keeps the 32-note queue) | — |
| fuel switch on / real | two inputs (`SW_FUEL_ON`, `SW_FUEL_REAL`), read by the app only when the state machine reads keys, forced off when `cfg_prog_enable` = 0 | fuel modes unusable |
| pit lane adapter present | **not a pin in V339**: a reply bit in the power-up window. `SW_PIT_ADAPTER` should come from the reply receiver unless hw8 has a detect pin | — |
| PINB.1 (status flag 8, lap filter bypass, leader lap words, PD5 pulse) | identify the equivalent input (`SW_LAP_COUNTER`?) and its polarity, and the PD5 output (150 ms pulse at lights out when the input is high) | treat as low: lap filter active, leader words sent, no pulse |
| CU lap sensors A/B, period 64 µs × (address + 1) | `hal_sensor_event` already gives (address, ms); V339 also needs **which input** fired (state 2, lane timing mode), accepts **2** equal periods (board.h: 3) and re-arms after **5 quiet ms** with no per-car lockout (board.h: 1000 ms): the 501 ms gap is the lap task's job and the ring logs everything | sector config and lane timing mode impossible; fewer duplicate events than V339 |
| receivers (digital controllers) and "receiver line present" (light show of state 6) | receiver byte per address and a present flag per receiver line | no light show; receivers read as wired |
| idle power-off | `hal_standby()`: everything off until the next power cycle | CU stays on |
| settings | `hal_settings_read/write(20 bytes)` on a flash page | defaults at every power-up |
| bootloader request | exists (`hal_enter_bootloader`) | — |

### 8.5 RaceLab's simulator against V339 (for comparison, not part of the port)

`racelab/src/racelab/sim/virtual_cu.py`: random 0.2-1.2 s before lights out (line 29) and false start
→ armed after 3 s (line 229) are not V339; phase 9 is missing; fuel of addresses 6/7 reported 15 and
display 6 (line 296) where V339 sends `00` and 8 by default; `J` words 0-3 do not abort a start; `=`
always clears the events. It does model the `C` table and its 10-cycle expiry like V339.

### 8.6 Decisions for Charles

1. Version answer: keep `9001` (RaceLab policy) — assumed above.
2. Incoming checksums: V339 never checks them; hw8 currently answers `#`. RaceLab always sends good
   ones, so only malformed frames would differ. Proposed: V339 (no check).
3. Event ring: V339 has 8 records and overwrites the oldest unread one out of order; hw8 has 16 in
   order. Proposed: keep hw8's ordered queue (RaceLab handles both).
4. `J` with repeat 0: V339 stalls the queue (bug). Proposed: send once.
5. Fuel-off gauge word: V339 sends word 10 = 15 to one car only. Proposed: keep V339 (one car), as
   nothing shows that the others need it.
6. Slot period: the hal's 7500 µs is within 0.13 % of V339's 7510 µs; proposed: keep it.
