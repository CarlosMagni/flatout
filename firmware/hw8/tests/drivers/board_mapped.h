/* board_mapped.h - include/board.h with every pin mapped (a made-up board), for tests/drivers/host_check.c
 * and `make BOARD_MAPPED=1` checks. Keep the knobs in step with include/board.h.
 *
 * board.h - the CU hardware 8 board (STM32G031C6/C8, LQFP48): every pin in one place.
 *
 * Known from the board (photos 2026-12-05, continuity): crystal X1 16 MHz on PF0/PF1, SWD on
 * JP1 (PA13 SWDIO top, GND middle, PA14 SWCLK bottom), NRST pad, test pads PA11 and PB15.
 * Everything marked BOARD_TODO is still to be measured (multimeter + logic analyzer on the
 * stock firmware, see ~/Desktop/cu-hw8/firmware_maison.md). The drivers refuse to build for the
 * board while one is left: `make BOARD_MAPPED=1` once they are all filled.
 * The drivers reproduce the physical layer of the stock V339 firmware (hardware 5):
 * docs/v339-physical.md, "V339 xx" below = the hw5 pin doing that job.
 */
#ifndef BOARD_H
#define BOARD_H

#define SYSCLK_HZ 64000000u              /* PLL from HSE */

/* A pin is a port letter and a number: BOARD_PIN(A, 9) = PA9. */
#define BOARD_PIN(port, num) ((((port##_PORT) & 0xF) << 4) | ((num) & 0xF))
#define A_PORT 0
#define B_PORT 1
#define C_PORT 2
#define D_PORT 3
#define F_PORT 5
#define BOARD_TODO 0xFF                  /* not mapped yet */

/* serial link to the PC UNIT socket (USART + its TX/RX pins and alternate function) */
#define BOARD_UART_INDEX 2
#define BOARD_UART_TX BOARD_PIN(A, 2)
#define BOARD_UART_AF 1
#define BOARD_UART_TX_OPEN_DRAIN 1
#define BOARD_UART_RX BOARD_PIN(A, 6)
#define BOARD_UART_RX_TIMER 1            /* receive decoded from TIM3 captures (drivers/softrx.h) */
#define BOARD_UART_RX_AF 1
#define BOARD_UART_RX_IDLE_HIGH 1

/* track: power switch and rail data (V339: one pin, PD4, does both), shunt and rail sense on the ADC */
#define BOARD_TRACK_POWER BOARD_PIN(B, 3)     /* gate of the rails' power switch */
#define BOARD_TRACK_POWER_ACTIVE_HIGH 1
#define BOARD_RAIL_DATA BOARD_PIN(B, 3)       /* pin that cuts the rails for the data bits (may be BOARD_TRACK_POWER) */
#define BOARD_RAIL_IDLE_HIGH 1           /* BOARD_RAIL_DATA level while the rails are powered (V339 PD4 high). TODO measure */
#define BOARD_SHUNT_ADC_CH 0    /* ADC channel on R49 (through its amplifier, if any) */
#define BOARD_SHUNT_MA_PER_LSB 1.6         /* calibration: mA per ADC count (measure with a load) */
#define BOARD_TRACK_LIMIT_MA 8000        /* overcurrent cut, tune on the bench */
#define BOARD_RAIL_SENSE_ADC_CH 10   /* rail voltage (V339 ADC7), back channel; TODO = no probes, no replies */

/* controllers: throttle (ADC) and lane button per socket, receiver data lines A/B, sync burst */
#define BOARD_CTRL_ADC_CH { 1, 4, 5, 6, 7, 8 }
#define BOARD_CTRL_BUTTON { BOARD_PIN(B, 4), BOARD_PIN(B, 5), BOARD_PIN(B, 6), BOARD_PIN(B, 7), BOARD_PIN(B, 8), BOARD_PIN(B, 9) }
#define BOARD_CTRL_DATA_A BOARD_PIN(B, 2)     /* receiver data line A, contact 1 (V339 PD2/INT0) */
#define BOARD_CTRL_DATA_B BOARD_PIN(B, 0)     /* receiver data line B, contact 1 (V339 PB2/INT2) */
#define BOARD_CTRL_SYNC BOARD_PIN(A, 1)       /* 38 kHz sync burst to contact 6 of the sockets (V339 PB3/OC0) */

/* lap sensor: one input per lane of the finish line sensor, after IC3 */
#define BOARD_SENSOR_A BOARD_PIN(C, 6)        /* V339 PD6/ICP1 */
#define BOARD_SENSOR_B BOARD_PIN(A, 15)        /* V339 PD3/INT1 */

/* front panel */
#define BOARD_LAMP { BOARD_PIN(B, 10), BOARD_PIN(B, 11), BOARD_PIN(B, 12), BOARD_PIN(B, 13), BOARD_PIN(B, 14) }  /* L1..L5 (V339 PA4 PA5 PC7 PC2 PC3) */
#define BOARD_KEYS_MATRIX 1              /* 1: V339 2x4 matrix (select + 4 returns), 0: one pin per key/contact. TODO measure */
#define BOARD_KEY_SELECT BOARD_PIN(C, 7)      /* matrix: group select output (V339 PC0) */
#define BOARD_KEY_RET { BOARD_PIN(D, 0), BOARD_PIN(D, 1), BOARD_PIN(D, 2), BOARD_PIN(D, 3) }  /* matrix returns (V339 PC4 PC5 PC6 PB0):
                                          * group A keys 5 6 7 8, group B keys 1 2 + fuel contact + real fuel contact */
#define BOARD_BTN_PACE BOARD_PIN(D, 0)        /* direct mode only (BOARD_KEYS_MATRIX 0): key 1 */
#define BOARD_BTN_START BOARD_PIN(D, 1)       /* key 2 */
#define BOARD_BTN_SPEED BOARD_PIN(D, 2)       /* key 5 */
#define BOARD_BTN_BRAKE BOARD_PIN(D, 3)       /* key 6 */
#define BOARD_BTN_FUEL BOARD_PIN(F, 0)        /* key 7 */
#define BOARD_BTN_CODE BOARD_PIN(F, 1)        /* key 8 */
#define BOARD_SW_FUEL BOARD_PIN(C, 14)         /* direct mode only: fuel switch "fuel" contact */
#define BOARD_SW_FUEL_REAL BOARD_PIN(C, 15)    /* direct mode only: fuel switch "real" contact */
#define BOARD_PANEL_POWER BOARD_PIN(C, 13)   /* lamps and speaker supply */
#define BOARD_PANEL_POWER_ACTIVE_HIGH 1
#define BOARD_MUTE 0
#define BOARD_SPEAKER BOARD_PIN(A, 8)         /* output to the speaker transistor (V339 PD7/OC2) */
#define BOARD_LAP_COUNTER BOARD_PIN(A, 12)     /* lap counter / position tower detect (V339 PB1) */
#define BOARD_START_PULSE BOARD_PIN(A, 11)     /* 150 ms pulse at lights out to the lap counter (V339 PD5) */

/* ---- added by the drivers -------------------------------------------------------------------- */

/* track current (shunt R49); V339 judges a voltage drop once per word instead (physical 6.2) */
#define BOARD_TRACK_INRUSH_MS 8          /* after power-on only the hard limit applies (V339: one word). TODO measure */
#define BOARD_TRACK_HARD_LIMIT_MA (2 * BOARD_TRACK_LIMIT_MA)  /* instant cut, even during inrush. TODO measure */
#define BOARD_TRACK_TRIP_SAMPLES 1       /* samples over the limit within 1 ms before the cut; raise if rail edges trip it. TODO measure */
#define BOARD_TRACK_TRIP_MS 5            /* ticks over the limit in a row before the cut */
#define BOARD_TRACK_HARD_MS 3            /* ticks over the hard limit in a row before the cut */
#define BOARD_TRACK_COLLAPSE_MS 10       /* rail sense under half its average this many ms in a row = short circuit */
#define BOARD_RAIL_SENSE_MIN_RAW 1000    /* or under this */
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
#define BOARD_CTRL_DATA_PULL 1

/* lap sensor */
#define BOARD_SENSOR_EDGE_FALLING 0      /* 0: rising edges, idle low (V339); 1: inverted front end. TODO measure IC3 */
#define BOARD_SENSOR_PULL 1

/* front panel */
#define BOARD_LAMP_ACTIVE_HIGH 1         /* lamps lit by a high output. TODO measure */
#define BOARD_KEY_ACTIVE_LOW 1           /* keys and fuel contacts read low when active (V339 pull-ups). TODO measure */
#define BOARD_KEY_SELECT_A_HIGH 1        /* matrix: select level that reads group A (V339 PC0 high). TODO measure */
#define BOARD_BTN_DEBOUNCE_MS 20         /* keys and contacts must be stable this long */
#define BOARD_LAP_COUNTER_ACTIVE_HIGH 1  /* SW_LAP_COUNTER = pin high (V339 status bit = PB1 level, pull-up). TODO measure */
#define BOARD_START_PULSE_ACTIVE_HIGH 1  /* TODO measure */

#endif
