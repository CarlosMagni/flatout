/* periph.h - internals shared by the peripheral drivers (not part of hal.h). */
#ifndef PERIPH_H
#define PERIPH_H

#include <stdbool.h>
#include <stdint.h>
#include "gpio.h"
#include "hal.h"

/* NVIC priorities (M0+: 0 highest .. 3). 0 = edges only: rail words (TIM1) and the sync burst
 * (TIM14), which never overlap; every other ISR is lower and every __disable_irq section in the
 * drivers is a few cycles, so a rail edge is never late by more than ~0.5 us. */
enum { PRIO_EDGE = 0, PRIO_INPUT = 1, PRIO_UART = 2, PRIO_TICK = 2, PRIO_SOUND = 3 };

#define TICKS_PER_US (SYSCLK_HZ / 1000000u)

/* track.c */
void track_init(void);       /* power OFF, ADC scan + overcurrent watch */
void track_tick(void);       /* 1 ms: inrush blanking, ADC overrun */
extern volatile bool track_on;            /* rails powered (false after an overcurrent cut) */
uint16_t adc_raw(uint8_t ch);             /* latest 12-bit sample of an ADC channel, 0xFFFF if not scanned */
void adc_probe_start(void);  /* back channel, rail just released: rail sense converted 9 times */
bool adc_probe_end(void);    /* rail reconnected: >= 5 of the 9 over the threshold; scan restarted */

/* rails.c (TIM1) */
void railtx_init(void);
void rails_regate(void);     /* track_on changed: rail pin to its level now (caller masks irqs) */
void rails_quiet(uint16_t us);            /* wait until no rail edge nor burst is due for `us` */
void rails_hold(void);       /* rail timing stopped where it is (a quiet stretch: rails powered) */
void rails_resume(void);     /* restart with a fresh gap (next word 100-200 us later) */
extern volatile uint32_t rail_sent_overflow;   /* hal_rail_sent events merged (app too slow) */

/* controllers.c (TIM14 burst, TIM2 CC1 receiver timeout) */
void ctrl_init(void);
void ctrl_sync_start(void);  /* from the rail ISR: gap after word id 3 */
bool ctrl_sync_busy(void);
void ctrl_edges(uint32_t lines, uint32_t now_us);   /* EXTI lines pending, TIM2 time */

/* sensors.c (EXTI handlers) */
void sensors_init(void);
void sensors_tick(void);     /* 1 ms: re-arm after 5 quiet ms */
void sensors_edges(uint32_t lines, uint32_t now_us);

/* panel.c */
void panel_init(void);
void panel_tick(void);       /* 1 ms: key scan and debounce */

/* uart.c (USART, TIM3 capture when BOARD_UART_RX_TIMER) */
void uart_init(void);
void uart_tick(void);        /* 1 ms: ends a received frame whose last bits had no edge */

/* system.c: flash for settings.c (the settings page = last 2 KB page of the part) */
uint32_t settings_base(void);
bool flash_read(uint32_t addr, void *dst, uint32_t n);   /* false: ECC error (torn double word) */
bool flash_page_erase(uint32_t addr);
bool flash_dword_program(uint32_t addr, uint32_t lo, uint32_t hi);

/* Input at its active level; an unmapped pin is never active. */
static inline bool gpio_active(uint8_t pin, bool active_low)
{
    return gpio_valid(pin) && gpio_read(pin) != active_low;
}

/* EXTI line of a pin (one line per pin number, whatever the port), its vector at PRIO_INPUT. */
static inline void exti_setup(uint8_t pin, bool rise, bool fall)
{
    if (!gpio_valid(pin))
        return;
    uint32_t line = pin & 0xFu, sh = 8u * (line & 3u), bit = 1u << line;
    EXTI->EXTICR[line >> 2] = (EXTI->EXTICR[line >> 2] & ~(0xFFu << sh)) | ((uint32_t)(pin >> 4) << sh);
    if (rise)
        EXTI->RTSR1 |= bit;
    if (fall)
        EXTI->FTSR1 |= bit;
    EXTI->RPR1 = bit;
    EXTI->FPR1 = bit;
    EXTI->IMR1 |= bit;
    IRQn_Type irq = line <= 1 ? EXTI0_1_IRQn : line <= 3 ? EXTI2_3_IRQn : EXTI4_15_IRQn;
    NVIC_SetPriority(irq, PRIO_INPUT);
    NVIC_EnableIRQ(irq);
}

/* BOARD_MAPPED check for brace lists, which #if cannot read: a 7-bit field cannot hold
 * BOARD_TODO (0xFF), and that overflow warning is turned into an error. */
#define BOARD_LIST_MAPPED(name, list)                                                              \
    _Pragma("GCC diagnostic push")                                                                 \
    _Pragma("GCC diagnostic error \"-Woverflow\"")                                                 \
    _Pragma("GCC diagnostic ignored \"-Wmissing-braces\"")                                         \
    static const struct { unsigned pin : 7; } name##_has_a_BOARD_TODO[] __attribute__((unused)) = list; \
    _Pragma("GCC diagnostic pop")

#endif
