/* car.h - what a flashed car does, without a register: rail edges in, orders out. The contract is
 * ../hw8/docs/eight-cars.md. Built by sdcc for the decoder's STM8S003F3 (stm8.c), and on a PC by tests/. */
#ifndef CAR_H
#define CAR_H

#include <stdint.h>

extern struct car {
    /* orders, carried out by stm8.c */
    uint16_t motor;                  /* on-time of the motor transistor, 0..1024 of 1024 */
    uint8_t brake;                   /* 1 = brake transistor on; never together with the motor's */
    uint16_t light;                  /* one blink of the infrared LED, 1/16 us of this chip's clock; 0 = dark */
    uint8_t lamp;                    /* headlights */

    struct { uint8_t number, eight, trim; } keep;   /* what the EEPROM must hold: number 5-8 (0 = none), 1 = the CU
                                      * drives eight cars, clock trim (128 = exact, 0 = never measured) */
    uint8_t still;                   /* steps of 65.5 ms spent braking; from STILL on, the EEPROM may be written */

    /* rail reader: these are the interrupts' */
    volatile uint8_t ticks;          /* the chip's microseconds, bits 8-15 */
    uint8_t cut;                     /* the rail has no power */
    volatile uint8_t low;            /* ticks without power, stops at DEAD */
    uint8_t up;                      /* ticks with power, stops at QUIET */
    uint8_t n;                       /* bits of the word coming in, start bit included; 0 = between words */
    uint16_t bits, start, last, fell;    /* its bits, first one highest; its start edge; its last bit; last cut */
    volatile uint8_t got;            /* data bits of a whole word for car_step, 0 = taken */
    volatile uint16_t got_bits, got_start;

    /* the rest is car_step's */
    uint8_t seen;                    /* ticks already counted below */
    uint8_t before;                  /* the clean word before: 0-7 = address of a 9-bit one, OTHER, NONE */
    uint16_t before_start;
    uint16_t gap[2];                 /* the two last start to start times */
    uint8_t trim;                    /* as keep.trim, but the last measure */
    uint8_t throttle, button;        /* the last order */
    uint8_t age, quiet;              /* since then, steps of 2 ms: in all, with the rails alive */
    uint8_t prog, idle;              /* steps of 2 ms since a programming word; idle ones in a row without a beacon */
    uint8_t on, off;                 /* COAST, DRIVE or BRAKE; ticks since both transistors went off */
    uint8_t beat, tell;              /* 65.5 ms steps; half blinks of the headlights left, to tell a new number */
} car;

#define STILL 16                     /* 1 s: from 5 m/s these cars brake to a stop in 0.8 s */

void rail_edge(uint8_t cut, uint16_t us);   /* interrupt: the rail has just lost (1) or got (0) its power */
void rail_tick(void);                /* interrupt, every 256 us */
void car_boot(void);                 /* car.keep has just been read from the EEPROM */
void car_step(void);                 /* main loop, any time */

#endif
