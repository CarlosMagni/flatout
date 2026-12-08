/* board.h - the CU hardware 8 board (STM32G031C6/C8, LQFP48): every pin in one place.
 *
 * Known from the board (photos + videos, docs/hw8-pins.md): X1 16 MHz is on PC14/PC15 (not the HSE
 * pins: the firmware runs from HSI16 and PF0 is a signal), SWD on
 * JP1 (PA13 SWDIO top, GND middle, PA14 SWCLK bottom), NRST pad, test pads PA11 and PB15.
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

/* serial link to the PC UNIT socket (USART + its TX/RX pins and alternate function) */
#define BOARD_UART_INDEX 1               /* TODO confirm: USART1 or USART2 */
#define BOARD_UART_TX BOARD_TODO
#define BOARD_UART_RX BOARD_TODO
#define BOARD_UART_AF BOARD_TODO

/* track: power switch and rail data (V339: one pin, PD4, does both), shunt and rail sense on the ADC */
#define BOARD_TRACK_POWER BOARD_TODO     /* gate of the rails' power switch */
#define BOARD_TRACK_POWER_ACTIVE_HIGH 1
#define BOARD_RAIL_DATA BOARD_TODO       /* pin that cuts the rails for the data bits (may be BOARD_TRACK_POWER) */
#define BOARD_RAIL_IDLE_HIGH 1           /* BOARD_RAIL_DATA level while the rails are powered (V339 PD4 high). TODO measure */
#define BOARD_SHUNT_ADC_CH BOARD_TODO    /* ADC channel on R49 (through its amplifier, if any) */
#define BOARD_SHUNT_MA_PER_LSB 0         /* calibration: mA per ADC count (measure with a load) */
#define BOARD_TRACK_LIMIT_MA 8000        /* overcurrent cut, tune on the bench */
#define BOARD_RAIL_SENSE_ADC_CH BOARD_TODO   /* rail voltage (V339 ADC7), back channel; TODO = no probes, no replies */

/* controllers: throttle (ADC) and lane button per socket, receiver data lines A/B, sync burst */
#define BOARD_CTRL_ADC_CH { BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO }
#define BOARD_CTRL_BUTTON { BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO }
#define BOARD_CTRL_DATA_A BOARD_TODO     /* receiver data line A, contact 1 (V339 PD2/INT0) */
#define BOARD_CTRL_DATA_B BOARD_TODO     /* receiver data line B, contact 1 (V339 PB2/INT2) */
#define BOARD_CTRL_SYNC BOARD_TODO       /* 38 kHz sync burst to contact 6 of the sockets (V339 PB3/OC0) */

/* lap sensor: one input per lane of the finish line sensor, after IC3 */
#define BOARD_SENSOR_A BOARD_TODO        /* V339 PD6/ICP1 */
#define BOARD_SENSOR_B BOARD_TODO        /* V339 PD3/INT1 */

/* front panel */
#define BOARD_LAMP { BOARD_TODO, BOARD_PIN(B, 9), BOARD_PIN(B, 13), BOARD_TODO, BOARD_TODO }  /* L1..L5 (V339 PA4 PA5 PC7 PC2 PC3);
                                          * LED2 = PB9 (T3), LED3 = PB13 (T5): both readings, docs/hw8-pins-compare.md */
#define BOARD_KEYS_MATRIX 0              /* 1: V339 2x4 matrix (select + 4 returns), 0: one pin per key/contact (hw8, both readings) */
#define BOARD_KEY_SELECT BOARD_TODO      /* matrix: group select output (V339 PC0) */
#define BOARD_KEY_RET { BOARD_TODO, BOARD_TODO, BOARD_TODO, BOARD_TODO }  /* matrix returns (V339 PC4 PC5 PC6 PB0):
                                          * group A keys 5 6 7 8, group B keys 1 2 + fuel contact + real fuel contact */
#define BOARD_BTN_PACE BOARD_PIN(B, 6)   /* direct mode only (BOARD_KEYS_MATRIX 0): key 1, pin 45 */
#define BOARD_BTN_START BOARD_PIN(B, 3)  /* key 2, pin 42 */
#define BOARD_BTN_SPEED BOARD_PIN(B, 5)  /* key 5, pin 44 (bus order) */
#define BOARD_BTN_BRAKE BOARD_PIN(B, 4)  /* key 6, pin 43 (bus order) */
#define BOARD_BTN_FUEL BOARD_PIN(D, 3)   /* key 7, pin 41 */
#define BOARD_BTN_CODE BOARD_PIN(A, 12)  /* key 8, pin 34 (bus order) */
#define BOARD_SW_FUEL BOARD_PIN(A, 15)   /* direct mode only: fuel switch contact, pin 37 (fuel/real: swap if wrong) */
#define BOARD_SW_FUEL_REAL BOARD_PIN(D, 2) /* direct mode only: the other contact, pin 40 */
#define BOARD_SPEAKER BOARD_PIN(B, 0)    /* output to the speaker transistor T7 (V339 PD7/OC2), pin 19, both readings */
#define BOARD_LAP_COUNTER BOARD_TODO     /* lap counter / position tower detect (V339 PB1) */
#define BOARD_START_PULSE BOARD_TODO     /* 150 ms pulse at lights out to the lap counter (V339 PD5) */

/* ---- added by the drivers -------------------------------------------------------------------- */

/* track current (shunt R49); V339 judges a voltage drop once per word instead (physical 6.2) */
#define BOARD_TRACK_INRUSH_MS 8          /* after power-on only the hard limit applies (V339: one word). TODO measure */
#define BOARD_TRACK_HARD_LIMIT_MA (2 * BOARD_TRACK_LIMIT_MA)  /* instant cut, even during inrush. TODO measure */
#define BOARD_TRACK_TRIP_SAMPLES 1       /* samples over the limit within 1 ms before the cut; raise if rail edges trip it. TODO measure */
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
