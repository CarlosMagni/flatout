/* board.h - the CU hardware 8 board (STM32G031C6/C8, LQFP48): every pin in one place.
 *
 * Known from the board (photos + videos, docs/hw8-pins.md): X1 16 MHz is on PC14/PC15 (not the HSE
 * pins: the firmware runs from HSI16 and PF0 is a signal), SWD on
 * JP1 (PA13 SWDIO top, GND middle, PA14 SWCLK bottom), NRST pad, test pads PA11 and PB15.
 * "Measured 2026-12-12, continuity" = meter on the unpowered board, ~/Desktop/cu-hw8/bipbip/RESULTATS.md
 * (pads = LQFP48 numbers, functions from docs/ds12992-g031-lqfp48.md).
 * Read over SWD (read-only, 2026-12-05, ~/Desktop/cu-hw8/dumps/20261205-202311/openocd.log):
 * DBGMCU_IDCODE = 0x10016466 (DEV_ID 0x466, REV_ID 0x1001); FLASH_OPTR = 0xFFFFFFBB: RDP 0xBB = level 1,
 * every other bit 1 (nBOOT_SEL/nBOOT0/nBOOT1 = 1: boot from flash; software IWDG/WWDG; RAM parity check
 * off; nRST_SHDW = 1; NRST_MODE = 11). RDP 1: the first SWD flash erases the stock 8339 for good.
 * "Stock 8339 (SWD 2026-12-13)" = how the running stock firmware set the chip up, read over SWD ~2 s after a
 * power-on (~/Desktop/cu-hw8/REGISTRES-8339.md): HSI16 without PLL; analog mode is the reset state, so an
 * analog pin there proves nothing; ADC, USART, DMA and EXTI registers could not be read.
 * Everything marked BOARD_TODO is still to be measured (multimeter + logic analyzer on the
 * stock firmware, see ~/Desktop/cu-hw8/firmware_maison.md). The drivers refuse to build for the
 * board while one is left: `make BOARD_MAPPED=1` once they are all filled.
 * The drivers reproduce the physical layer of the stock V339 firmware (hardware 5):
 * docs/v339-physical.md, "V339 xx" below = the hw5 pin doing that job.
 */
#ifndef BOARD_H
#define BOARD_H

#define SYSCLK_HZ 64000000u              /* PLL from HSI16 (drivers/system.c) */

/* A pin is a port letter and a number: BOARD_PIN(A, 9) = PA9. */
#define BOARD_PIN(port, num) ((((port##_PORT) & 0xF) << 4) | ((num) & 0xF))
#define A_PORT 0
#define B_PORT 1
#define C_PORT 2
#define D_PORT 3
#define F_PORT 5
#define BOARD_TODO 0xFF                  /* not mapped yet */
#define BOARD_NONE 0x7F                  /* nothing there (e.g. no wired socket): ignored like BOARD_TODO, but mapped */

/* serial link to the PC UNIT socket. Measured 2026-12-12, continuity: pad 13 PA2 -> R56 = TX. Stock 8339 (SWD
 * 2026-12-13): PA2 = USART2_TX open-drain, PA3 = USART2_RX with pull-up. Pad 14 PA3 has no outer trace, but
 * two traces (T1, T2) come out from under the chip into the PC UNIT bundle and pads 14 and 11 are the only
 * candidates (docs/hw8-pins.md): PA3 is the receive line. Also on the PC UNIT side, roles unknown: pad 12 PA1
 * via R9 (stock: input, pull-up) and pad 11 PA0 via R17 + R12 (stock: output, low); left in their reset state.
 * Pad 17 PA6 (R15 1 k + zener D3) and pad 18 PA7: stock TIM3_CH1/CH2 capturing both edges at 1 us, role unknown */
#define BOARD_UART_INDEX 2               /* USART2 (TX only while BOARD_UART_RX_TIMER) */
#define BOARD_UART_TX BOARD_PIN(A, 2)    /* pad 13, USART2_TX. Measured 2026-12-12, continuity */
#define BOARD_UART_AF 1                  /* AF of BOARD_UART_TX: USART2_TX on PA2 = AF1 */
#define BOARD_UART_TX_OPEN_DRAIN 1       /* stock 8339: open-drain. The line is pulled up on the PC UNIT side (4.99 V
                                          * measured at R56's socket end, 2026-12-14): never push-pull against it */
#define BOARD_UART_RX BOARD_PIN(A, 3)    /* pad 14, USART2_RX: stock 8339 (SWD 2026-12-13) */
#define BOARD_UART_RX_TIMER 0            /* 1: BOARD_UART_RX is a TIM3_CH1 pin (PA6, PB4, PC6: AF1) whose edges TIM3
                                          * timestamps, decoded by drivers/softrx.h; 0: a USART RX pin */
#define BOARD_UART_RX_AF 1               /* AF of BOARD_UART_RX: USART2_RX on PA3 = AF1 */
#define BOARD_UART_RX_IDLE_HIGH 1        /* pull-up on the receive line, as the stock 8339 */

/* track: power switch and rail data (V339: one pin, PD4, does both), shunt and rail sense on the ADC */
#define BOARD_TRACK_POWER BOARD_RAIL_DATA /* one pin does both, as V339 PD4: held low = rails off. Stock 8339 (SWD
                                          * 2026-12-13): no other output is left for it (5 lamps, test pads PA11/PB15,
                                          * PA0 on the PC UNIT side; pad 26 PB14 is the front-panel supply,
                                          * BOARD_PANEL_POWER). Bench 2026-12-14 (pin finder + SWD, 12 V lab supply,
                                          * no car): PA8 input/low = 0 V on the rails, PA8 high = rails powered */
#define BOARD_TRACK_POWER_ACTIVE_HIGH 1
#define BOARD_RAIL_DATA BOARD_PIN(A, 8)  /* pad 28 -> R41 -> T12 (TIM1_CH1 = AF2; driven here as a GPIO by TIM1 events).
                                          * Measured 2026-12-12, continuity */
#define BOARD_RAIL_IDLE_HIGH 1           /* BOARD_RAIL_DATA level while the rails are powered. Stock 8339 (SWD 2026-12-13):
                                          * TIM1 PWM at 1 us, period and width reloaded by DMA (ARR, RCR, CCR1), caught
                                          * high 6550 us then low ~50 us: high = powered, low = the data cuts.
                                          * Rails captured on the stock 8339 (2026-12-13, ESP32 on a divider,
                                          * ~/Desktop/cu-hw8/dumps/rails-20261213-005337.jsonl, tests/v339_diff/decode.py):
                                          * the V339 line code: same 10-word cycle, word formats and order, 50/100 us
                                          * bits, gaps; cycle 75.18 ms (V339 75.10: HSI clock); back-channel dips 38 us
                                          * at +2408 us after the word (V339: 47 us at +2372). This firmware on the board,
                                          * same capture (2026-12-14, rails-ourfw-20261213-114424.jsonl): same cycle
                                          * (75.13 ms), words and gaps; differences: TA bit (fuel switch position), pace-car
                                          * lane bit (a setting), dips at +2371 us, 38 us wide on the rail like the 8339 */
/* The two analog senses (measured 2026-12-12, continuity/ohms): pad 21 PB2 (ADC_IN10) sits on one end of R30
 * (100 ohm) whose other end is on the hot side of the shunt R49 (R025), R28 (1 k) on the same node, no amplifier;
 * pad 22 PB10 (ADC_IN11) goes through R34 to a voltage. The readings around the shunt are ambiguous, so which
 * one is the current is an assumption, to verify (powered voltage test): both are scanned, both reach the host
 * (`?` status, bytes 15-16), and either signature cuts the rails (drivers/track.c). */
#define BOARD_SHUNT_ADC_CH 10            /* PB2: current. Assumption, to verify (powered voltage test) */
#define BOARD_SHUNT_MA_PER_LSB 35.45     /* computed, not measured: (3300 mV / 4096) / (0.025 ohm x 1000 / 1100);
                                          * verify with a known load before racing */
#define BOARD_TRACK_LIMIT_MA 8000        /* overcurrent cut, tune on the bench */
#define BOARD_RAIL_SENSE_ADC_CH 11       /* PB10: voltage (V339 ADC7), back channel + collapse trip; TODO = neither.
                                          * Stock 8339 (SWD 2026-12-13): TIM2_CH3 capture of rising edges (TIM2 stopped
                                          * then). Bench 2026-12-14: 1 count rails off, 2902 counts (2.34 V) rails on from a
                                          * 12 V supply; 11.77 V on a basic meter = 2904 counts: ~4.05 mV of rail per count (+-3 %)
                                          * (divider 0.199), so the ADC reads the rail voltage */

/* controllers: throttle (ADC) and lane button per socket, receiver data lines A/B, sync burst */
#define BOARD_CTRL_ADC_CH { 4, 5, 16, 15, BOARD_NONE, BOARD_NONE }
        /* entry = car address (0 = car 1). Measured 2026-12-12, continuity: socket T-A throttle R6 -> pad 23 PB11
         * (ADC_IN15), socket T-B throttle R7 (100 k) -> pad 24 PB12 (ADC_IN16), socket B-A throttle R10 -> pad 16 PA5
         * (ADC_IN5), socket B-B throttle R11 -> pad 15 PA4 (ADC_IN4). Case and board labels (owner, 2026-12-13):
         * R6's socket is "4", R7's is "3", R10's "2" and R11's "1" (left, by the PC / lap counter socket; R10/R11
         * hard to read: check at the first start). Cars 5 and 6: wireless only. What an empty socket reads: TODO */
#define BOARD_CTRL_BUTTON { BOARD_NONE, BOARD_NONE, BOARD_NONE, BOARD_NONE, BOARD_NONE, BOARD_NONE }
        /* TODO: lane buttons of the wired sockets not found yet (no wired controller at hand, 2026-12-14);
         * BOARD_NONE = not read, so a first full image can run. Fill with the pin finder */
#define BOARD_CTRL_DATA_A BOARD_PIN(A, 6) /* receiver data line A, contact 1 (V339 PD2/INT0): pad 17 PA6 (R15 1 k + zener D3).
                                          * Bench 2026-12-14: PA6 toggles with a WIRELESS+ receiver in socket 1 and stops
                                          * when it is unplugged; the stock 8339 timed PA6 and PA7 on both edges (TIM3).
                                          * Then decoded here: words for cars 3 and 4 (2 controllers), throttle 0 released,
                                          * 15 held, as the CU's slot throttles; SW bit 1 = lane button down (checked)
                                          * PC6/PC7 (sockets 4/3, R13/R14) were inputs with pull-up there: lane buttons? */
#define BOARD_CTRL_DATA_B BOARD_PIN(A, 7) /* receiver data line B (V339 PB2/INT2): pad 18 PA7, the stock 8339's TIM3_CH2.
                                          * Bench 2026-12-14: the WIRELESS+ receiver in socket 2 shows on this line and
                                          * its words decode (cars 3 and 4) */
#define BOARD_CTRL_SYNC BOARD_PIN(F, 0)  /* 38 kHz sync burst to contact 6 of the sockets (V339 PB3/OC0): pad 8 -> R37
                                          * (TIM14_CH1 = AF2; toggled here as a GPIO by TIM14). Measured 2026-12-12, continuity.
                                          * Stock 8339 (SWD 2026-12-13): TIM14 PWM 1 MHz / 27 = 37.04 kHz, 50 %, output low
                                          * between bursts; here 38.10 kHz as V339 (the same receivers take both) */

/* lap sensor: one input per lane of the finish line sensor, after IC3 (LM339). Measured 2026-12-12, continuity:
 * OUT2 (IC3 pin 1) -> pad 38 PD0, OUT1 (pin 2) -> pad 39 PD1; OUT3/OUT4 reach no MCU pad. Which lane is
 * which is not known: A/B below is an assumption, to verify. It only labels the lane of a detection. */
/* stock 8339 (SWD 2026-12-13): TIM16_CH1 / TIM17_CH1 capturing rising edges by DMA, pull-ups */
#define BOARD_SENSOR_A BOARD_PIN(D, 0)   /* pad 38 (EXTI 0 here; TIM16_CH1 = AF2). V339 PD6/ICP1 */
#define BOARD_SENSOR_B BOARD_PIN(D, 1)   /* pad 39 (EXTI 1 here; TIM17_CH1 = AF2). V339 PD3/INT1 */

/* front panel */
#define BOARD_LAMP { BOARD_PIN(C, 13), BOARD_PIN(B, 9), BOARD_PIN(B, 13), BOARD_PIN(A, 10), BOARD_PIN(A, 9) }
        /* L1..L5 (V339 PA4 PA5 PC7 PC2 PC3) by board position LED1..LED5: T9 <- PC13 (R32), T3 <- PB9, T5 <- PB13,
         * T8 <- PA10 (R25), T6 <- PA9 (332): traced, then measured 2026-12-12 (continuity); all five are outputs in
         * the stock 8339 (SWD 2026-12-13). Left-to-right order of the lights: TODO watch at the first start */
#define BOARD_KEYS_MATRIX 0              /* 1: V339 2x4 matrix (select + 4 returns), 0: one pin per key/contact (hw8, both readings) */
#define BOARD_KEY_SELECT BOARD_TODO      /* matrix: group select output (V339 PC0) */
#define BOARD_KEY_RET { BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO }  /* matrix returns (V339 PC4 PC5 PC6 PB0):
                                          * group A keys 5 6 7 8, group B keys 1 2 + fuel contact + real fuel contact */
/* keys and fuel contacts: all inputs with pull-up in the stock 8339 (SWD 2026-12-13); which is which: TODO */
#define BOARD_BTN_PACE BOARD_PIN(B, 6)   /* direct mode only (BOARD_KEYS_MATRIX 0): key 1, pin 45 */
#define BOARD_BTN_START BOARD_PIN(B, 3)  /* key 2, pin 42 */
#define BOARD_BTN_SPEED BOARD_PIN(B, 5)  /* key 5, pin 44 (bus order) */
#define BOARD_BTN_BRAKE BOARD_PIN(B, 4)  /* key 6, pin 43 (bus order) */
#define BOARD_BTN_FUEL BOARD_PIN(D, 3)   /* key 7, pin 41 */
#define BOARD_BTN_CODE BOARD_PIN(A, 12)  /* key 8, pin 34 (bus order) */
#define BOARD_SW_FUEL BOARD_PIN(D, 2)    /* direct mode only: fuel switch "on" contact, pin 40. Pin finder 2026-12-14:
                                          * 3-way switch, off in the middle (no contact), "on" closes PD2 alone */
#define BOARD_SW_FUEL_REAL BOARD_PIN(A, 15) /* direct mode only: the other end closes PA15 alone, pin 37 ("real",
                                          * confirmed); panel.c reports real as fuel + real, as the protocol expects */
#define BOARD_PANEL_POWER BOARD_PIN(B, 14) /* pad 26 -> R2 -> T2 by IC2: supply of the lamps and the speaker. The stock
                                          * 8339 holds it high; pin finder over SWD (2026-12-13): lamp PB13 and speaker
                                          * work only with it high. It also feeds the Carrera BLE module (2026-12-14:
                                          * low = BLE link lost in ~4 s), so the bootloader holds it high too */
#define BOARD_PANEL_POWER_ACTIVE_HIGH 1
#define BOARD_MUTE 0                     /* 1: hal_beep stays silent (bench at night, owner's request 2026-12-14; back on 2026-12-14).
                                          * TODO: a user setting instead */
#define BOARD_SPEAKER BOARD_PIN(B, 0)    /* output to the speaker transistor T7 (V339 PD7/OC2), pin 19, both readings.
                                          * Stock 8339 (SWD 2026-12-13): LPTIM1_OUT, 1 kHz 50 % beep */
#define BOARD_LAP_COUNTER BOARD_NONE     /* lap counter / position tower detect (V339 PB1). TODO: not found; BOARD_NONE = never "connected" */
#define BOARD_PC_UNIT_AUX BOARD_PIN(A, 0) /* pad 11 -> R17 + R12, PC UNIT side, role unknown: the stock 8339 holds it
                                          * as an output at 0 (SWD 2026-12-13), so does this firmware (never floating) */
#define BOARD_START_PULSE BOARD_NONE     /* 150 ms pulse at lights out to the lap counter (V339 PD5). TODO: not found; BOARD_NONE = not sent */

/* ---- added by the drivers -------------------------------------------------------------------- */

/* track current (shunt R49); V339 judges a voltage drop once per word instead (physical 6.2) */
/* Bench 2026-12-14: with 1 sample / 8 ms / 10 ms the CU cut in a loop on every recharge spike (a car
 * with a 100 uF capacitor, a controller charger plugged on the track, the cars after each re-power,
 * a lab supply in current limit): a short now has to last. The shunt is still not calibrated. */
#define BOARD_TRACK_INRUSH_MS 50         /* after power-on only the hard limit applies (V339: one word). TODO measure */
#define BOARD_TRACK_HARD_LIMIT_MA (2 * BOARD_TRACK_LIMIT_MA)  /* cut even during inrush... TODO measure */
#define BOARD_TRACK_HARD_MS 3            /* ...when exceeded in this many 1 ms ticks in a row (a spike < 1 ms can straddle two) */
#define BOARD_TRACK_TRIP_SAMPLES 1       /* samples over the limit for a 1 ms tick to count as over */
#define BOARD_TRACK_TRIP_MS 5            /* ticks over the limit in a row before the cut */
#define BOARD_TRACK_COLLAPSE_MS 30       /* rail sense under half its average this many ms in a row = short circuit
                                          * (> the 7.6 ms word cycle: deliberate cuts never last that long). TODO measure */
#define BOARD_RAIL_SENSE_MIN_RAW 1000    /* rail sense below this (12-bit) counts as collapsed too, whatever its average:
                                          * powering into a short with the sense after the switch. Too high fails closed
                                          * (rails cut ~18 ms after each power-on). TODO measure (powered voltage test) */
#define BOARD_ADC_SAMPLE_TIME 6          /* ADC SMPR code 0..7 = 1.5..160.5 cycles at 16 MHz (6 = 79.5, for pots). TODO measure */

/* rail back channel: rail sense sample (12-bit) that reads as "held up by an accessory" */
#define BOARD_RAIL_REPLY_THRESHOLD 204   /* V339: 51/1024 of its AREF (= 204/4096 at the same volts). TODO measure */

/* controllers: V339 law level = raw <= OFFSET ? 0 : min((raw - OFFSET) / STEP, 15), 12-bit counts */
#define BOARD_CTRL_RAW_OFFSET 120        /* V339: 30 of 1024 (0.15 V if both read 5 V full scale). TODO measure volts */
#define BOARD_CTRL_RAW_STEP 64           /* counts per level, negative if full throttle reads lower. TODO measure */
#define BOARD_CTRL_BUTTON_ACTIVE_LOW 1   /* lane button pulls its input low (V339 pull-up). TODO measure */
#define BOARD_CTRL_V339_SOCKETS 0        /* 1: 4 sockets as hw5, entries 2-3 drive addresses 4-5 while a receiver
                                          * answers the burst, else 2-3; 0: entry n = address n. TODO measure */
#define BOARD_CTRL_SYNC_IDLE_HIGH 0      /* BOARD_CTRL_SYNC level between bursts (V339 low). TODO measure */
#define BOARD_CTRL_DATA_PULL 0           /* 1: internal pull-ups on the data lines (V339); 0: none. hw8: contact 1 has a 1 k
                                          * pull-up to contact 3 (~4.4 V, measured 2026-12-12): above 4 V the internal pulls
                                          * must be off (DS12992 Table 18 note 2) */

/* lap sensor */
#define BOARD_SENSOR_EDGE_FALLING 0      /* 0: rising edges, idle low (V339); 1: inverted front end. TODO measure IC3 */
#define BOARD_SENSOR_PULL 1              /* 1: internal pull-up (LM339 open collector, no resistor seen); 0: none
                                          * (an external pull-up to 5 V needs the internal pulls off, DS12992) */

/* front panel */
#define BOARD_LAMP_ACTIVE_HIGH 1         /* lamps lit by a high output. TODO measure */
#define BOARD_KEY_ACTIVE_LOW 1           /* keys and fuel contacts read low when active (V339 pull-ups). TODO measure */
#define BOARD_KEY_SELECT_A_HIGH 1        /* matrix: select level that reads group A (V339 PC0 high). TODO measure */
#define BOARD_BTN_DEBOUNCE_MS 20         /* keys and contacts must be stable this long */
#define BOARD_LAP_COUNTER_ACTIVE_HIGH 1  /* SW_LAP_COUNTER = pin high (V339 status bit = PB1 level, pull-up). TODO measure */
#define BOARD_START_PULSE_ACTIVE_HIGH 1  /* TODO measure */

#endif
