/* pinfinder.h - pin finder for the CU hardware 8 (STM32G031C6, LQFP48): which pins it touches and the
 * RAM structure tools/pinfinder.py reads over SWD (pinfinder/README.md).
 *
 * Safety: every bonded pin is an input, except PA13/PA14 (SWD, left at reset), PF2 (NRST, left
 * at reset) and three outputs whose copper was traced to an NPN base resistor: PB0 (R16 3.3 k,
 * speaker), PB9 (R5 3.3 k, lamp), PB13 (R4 3.3 k, lamp). PA2 becomes USART2 TX only with
 * -DPF_UART. No pull unless -DPF_PANEL_PULLUPS / -DPF_SENSOR_PULLUPS. Clock stays HSI16. */
#ifndef PINFINDER_H
#define PINFINDER_H

#include <stddef.h>
#include <stdint.h>
#include "stm32g0xx.h"

/* ports in this order everywhere: A B C D F */
#define PF_PORTS 5
#define PF_PORT_NAMES "ABCDF"

/* LQFP48 bonded pins (DS12992 table 12); PF2 is NRST and stays out */
#define PF_BONDED { 0xFFFFu, 0xFFFFu, 0xE0C0u, 0x000Fu, 0x0003u }
#define PF_SWD_A 0x6000u                 /* PA13 SWDIO, PA14 SWCLK */
#define PF_OUT_B 0x2201u                 /* PB0, PB9, PB13: driven low except in the boot signal */
#define PF_PWR_B 0x4000u                 /* PB14 -> R2 -> T2: front-panel supply (lamps, speaker), held HIGH as the
                                          * stock 8339 does; without it lamps and speaker are dead (SWD test 2026-12-13) */
#define PF_ADC_A 0x00FFu                 /* PA0..PA7 = ADC_IN0..7 */
#define PF_ADC_B 0x1C06u                 /* PB1 IN9, PB2 IN10, PB10 IN11, PB11 IN15, PB12 IN16 (PB0 IN8 is the speaker) */

#ifdef PF_UART
#define PF_UART_A 0x0004u                /* PA2 = USART2 TX, AF1 */
#else
#define PF_UART_A 0u
#endif

/* Analog (ADC) pins, scanned every 2 ms; every other pin is a digital input. FT_a pins are limited
 * to 4 V while the ADC samples them (DS12992 table 18 note 3), so only the firmest deductions of
 * docs/hw8-pins.md 2.2 are here by default: PB11/PB12 (the only ADC lines to the top sockets) and
 * PB2/PB10 (driver-area senses). PA0/PA1/PA4/PA5/PA7 each hold one throttle among other lines:
 * digital until a throttle is found. Override: PINFINDER_FLAGS='-DPF_ANALOG_A=0x0010' (PA4) */
#ifndef PF_ANALOG_A
#define PF_ANALOG_A 0x0000u
#endif
#ifndef PF_ANALOG_B
#define PF_ANALOG_B 0x1C04u              /* PB2 PB10 PB11 PB12 */
#endif

/* Internal pull-ups (~40 k to 3.3 V). Must stay off on a pin that can see more than 4 V
 * (DS12992 table 18 note 2). Panel: the 8 lines to the key pads; sensors: the LM339 outputs. */
#ifdef PF_PANEL_PULLUPS
#define PF_PANEL_A 0x9000u               /* PA12 PA15 */
#define PF_PANEL_B 0x0078u               /* PB3 PB4 PB5 PB6 */
#define PF_PANEL_D 0x000Cu               /* PD2 PD3 */
#else
#define PF_PANEL_A 0u
#define PF_PANEL_B 0u
#define PF_PANEL_D 0u
#endif
#ifdef PF_SENSOR_PULLUPS
#define PF_SENSOR_D 0x0003u              /* PD0 PD1 */
#else
#define PF_SENSOR_D 0u
#endif

#define PF_ANALOG { PF_ANALOG_A, PF_ANALOG_B, 0u, 0u, 0u }
#define PF_PULLUP { PF_PANEL_A, PF_PANEL_B, 0u, PF_PANEL_D | PF_SENSOR_D, 0u }
#define PF_TAKEN { PF_SWD_A | PF_UART_A | PF_ANALOG_A, PF_OUT_B | PF_PWR_B | PF_ANALOG_B, 0u, 0u, 0u }

_Static_assert((PF_ANALOG_A & ~PF_ADC_A) == 0 && (PF_ANALOG_B & ~PF_ADC_B) == 0, "PF_ANALOG_x: not an ADC pin");
_Static_assert((PF_ANALOG_A & PF_UART_A) == 0, "PA2 cannot be analog and UART TX");
_Static_assert(((PF_PANEL_A & PF_ANALOG_A) | (PF_PANEL_B & PF_ANALOG_B)) == 0, "a pull-up on an analog pin");

/* ---- the structure read over SWD, at 0x20000000 (pinfinder.ld) ---- */

#define PF_MAGIC 0x50494E46u             /* "PINF" */
#define PF_VERSION 1u
#define PF_RING 128u
#define PF_ADC_MAX 16u
#define PF_ADC_NONE 0xFFFFu              /* adc[] value before the first conversion */

typedef struct {
    volatile uint32_t magic;             /* written last at boot */
    uint32_t version, size, ring_len;
    volatile uint32_t heartbeat;         /* +1 per sample (2 ms) */
    volatile uint32_t ms;                /* time of the last sample */
    volatile uint32_t write_index;       /* events ever written; event i is in ring[i % PF_RING] */
    uint32_t flags;                      /* bit 0: UART on PA2 */
    uint32_t mon[PF_PORTS];              /* digital inputs watched */
    uint32_t pullup[PF_PORTS];           /* internal pull-ups on */
    volatile uint32_t idr[PF_PORTS];     /* last levels read */
    uint32_t adc_count;
    volatile uint32_t adc[PF_ADC_MAX];   /* value (bits 0-15) | port letter << 16 | pin << 24 */
    volatile uint32_t ring[PF_RING][2];  /* { ms, port letter | pin << 8 | level << 16 } */
} pf_shared_t;

/* tools/pinfinder.py hard-codes these word offsets */
_Static_assert(offsetof(pf_shared_t, heartbeat) == 4 * 4 && offsetof(pf_shared_t, write_index) == 6 * 4
               && offsetof(pf_shared_t, mon) == 8 * 4 && offsetof(pf_shared_t, pullup) == 13 * 4
               && offsetof(pf_shared_t, idr) == 18 * 4 && offsetof(pf_shared_t, adc_count) == 23 * 4
               && offsetof(pf_shared_t, adc) == 24 * 4 && offsetof(pf_shared_t, ring) == 40 * 4,
               "layout changed: update tools/pinfinder.py and PF_VERSION");

/* core.c: no register access except through the pointers given (host test: fake ports) */
void pf_pins_init(GPIO_TypeDef *const gpio[PF_PORTS]);
uint32_t pf_init(pf_shared_t *s, const uint32_t idr[PF_PORTS]);   /* returns the ADC CHSELR mask */
void pf_sample(pf_shared_t *s, const uint32_t idr[PF_PORTS], uint32_t ms);
uint32_t pf_format_event(char *buf, uint32_t ms, uint32_t what);  /* "PB4 0 12345\r\n", length */

#endif
