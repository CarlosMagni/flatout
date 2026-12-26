/* stm8.c - the program of car.c on Carrera's decoder: STM8S003F3, 20 pins, its own 16 MHz oscillator (5 % off at worst).
 * Tables and sections: DS = ST's datasheet DS7147 rev 10, RM = reference manual RM0016 rev 14.
 *
 *   pin  3  PA2             rails, inverted: high = no power
 *   pin 18  PD4  TIM2_CH1   motor, high = on
 *   pin  7  PA3  TIM2_CH3   brake, high = on. Both on short the rails: car.c never asks for it
 *   pin 17  PD3  TIM2_CH2   rear lights
 *   pin 14  PC7             headlights
 *   pin 10  PC3  TIM1_CH3   infrared LED
 *
 * These timer outputs are the default ones (DS table 6): option byte OPT2 must read 0x00 (AFR0 would move the motor's,
 * AFR1 the brake's, AFR3 and AFR7 the LED's; DS table 15).
 *
 * The table was read on photos: beep it before the first flash. From reset to the first lines below (2 ms at power-up,
 * DS table 20) every pin floats (RM 11.4), and resistors on the board should hold both big transistors off. If the
 * program hangs, the timers go on with the last order: the watchdog resets the chip within 0.26 s, and the pins float
 * again. */
#include "car.h"

#define REG(a) (*(volatile uint8_t *)(a))
#define PA_IDR REG(0x5001)           /* DS table 8 */
#define PA_DDR REG(0x5002)
#define PA_CR1 REG(0x5003)
#define PA_CR2 REG(0x5004)
#define PC_ODR REG(0x500A)
#define PC_DDR REG(0x500C)
#define PC_CR1 REG(0x500D)
#define PD_DDR REG(0x5011)
#define PD_CR1 REG(0x5012)
#define FLASH_CR2 REG(0x505B)        /* DS table 9, down to TIM4 */
#define FLASH_NCR2 REG(0x505C)
#define FLASH_IAPSR REG(0x505F)
#define FLASH_DUKR REG(0x5064)
#define EXTI_CR1 REG(0x50A0)
#define CLK_CKDIVR REG(0x50C6)
#define IWDG_KR REG(0x50E0)
#define IWDG_PR REG(0x50E1)
#define TIM1_CR1 REG(0x5250)
#define TIM1_CCMR3 REG(0x525A)
#define TIM1_CCER2 REG(0x525D)
#define TIM1_ARR 0x5262
#define TIM1_CCR3 0x5269
#define TIM1_BKR REG(0x526D)
#define TIM2_CR1 REG(0x5300)
#define TIM2_CCMR1 REG(0x5307)
#define TIM2_CCMR2 REG(0x5308)
#define TIM2_CCMR3 REG(0x5309)
#define TIM2_CCER1 REG(0x530A)
#define TIM2_CCER2 REG(0x530B)
#define TIM2_ARR 0x530F
#define TIM2_CCR1 0x5311
#define TIM2_CCR2 0x5313
#define TIM2_CCR3 0x5315
#define TIM4_CR1 REG(0x5340)
#define TIM4_IER REG(0x5343)
#define TIM4_SR REG(0x5344)
#define TIM4_EGR REG(0x5345)
#define TIM4_CNTR REG(0x5346)
#define TIM4_PSCR REG(0x5347)
#define EEPROM ((volatile uint8_t *)0x4000)      /* DS table 7 */

#define PWM 1024u                    /* 16 MHz / 1024 = 15.6 kHz, the documented frequency of Carrera's decoders */

/* High byte first: the pair takes effect with the low one (RM 17.3.2, 17.5.3) */
static void set16(uint16_t reg, uint16_t v)
{
    REG(reg) = (uint8_t)(v >> 8);
    REG(reg + 1) = (uint8_t)v;
}

/* Called by sdcc's startup before anything else, RAM not yet cleared. */
unsigned char __sdcc_external_startup(void)
{
    IWDG_KR = 0xCC;                  /* watchdog on, on its own oscillator */
    IWDG_KR = 0x55;
    IWDG_PR = 4;                     /* 255 ms (RM table 28), the reload register stays at 0xFF */
    IWDG_KR = 0xAA;
    PA_DDR = 0x08;                   /* outputs, all low (ODR is 0 after reset): PA3, PC3 PC7, PD3 PD4 */
    PC_DDR = 0x88;
    PD_DDR = 0x18;
    PA_CR1 = 0x0E;                   /* outputs push-pull; pull-ups on the inputs: on PA2 it helps the board's 100 k, */
    PC_CR1 = 0xF8;                   /* on the pins that go nowhere it keeps them from floating (RM 11.5) */
    PD_CR1 = 0x7E;
    CLK_CKDIVR = 0;                  /* 16 MHz (2 MHz after reset) */
    return 0;
}

static uint16_t now(void)            /* us; in an interrupt */
{
    uint8_t us = TIM4_CNTR, ticks = car.ticks;
    if (TIM4_SR & 1) {               /* it has just come round, on_tick has not run yet */
        us = TIM4_CNTR;
        ticks++;
    }
    return (uint16_t)ticks << 8 | us;
}

void on_rail(void) __interrupt(3)    /* port A, DS table 11 */
{
    uint16_t us = now();
    rail_edge(PA_IDR >> 2 & 1, us);
}

void on_tick(void) __interrupt(23)   /* TIM4 */
{
    TIM4_SR = 0;
    rail_tick();
}

/* EEPROM: a value and its complement, another program's bytes are not ours. Each in its own 4-byte word, for a write
 * erases the whole word first (RM 4.6.2): writing the trim cannot cost the number. */
static uint8_t kept(uint8_t i)
{
    return (EEPROM[4 * i] ^ EEPROM[4 * i + 1]) == 0xFF ? EEPROM[4 * i] : 0;
}

static void keep(uint8_t i, uint8_t v)
{
    uint16_t n = 0;
    FLASH_DUKR = 0xAE;               /* unlocks it (RM 4.5.2) */
    FLASH_DUKR = 0x56;
    FLASH_CR2 = 0x40;                /* WPRG: the four bytes in one go, in this order (RM 4.6.3) */
    FLASH_NCR2 = 0xBF;
    EEPROM[4 * i] = v;
    EEPROM[4 * i + 1] = (uint8_t)~v;
    EEPROM[4 * i + 2] = 0;
    EEPROM[4 * i + 3] = 0;           /* 6 ms (DS table 37) in which the core stands still (DS table 1, note 1) */
    while (!(FLASH_IAPSR & 5) && ++n) {}        /* EOP, or refused. It ends: a worn EEPROM must not stop a car */
    FLASH_IAPSR = 0;                 /* locked again */
}

void main(void)
{
    uint8_t i, ticks = 0, *k = &car.keep.number;

    for (i = 0; i < 3; i++)
        k[i] = kept(i);
    car_boot();

    set16(TIM2_ARR, PWM - 1);
    TIM2_CCMR1 = TIM2_CCMR2 = TIM2_CCMR3 = 0x68;     /* PWM mode 1, preloaded: high while the counter is below CCR */
    TIM2_CCER1 = 0x11;               /* outputs on, still at 0 */
    TIM2_CCER2 = 0x01;
    TIM2_CR1 = 0x81;                 /* ARR preloaded, go */

    TIM1_CCMR3 = 0x68;               /* the same: a new blink starts when the last one is over */
    TIM1_BKR = 0x80;                 /* MOE: TIM1 needs it to drive any pin */
    TIM1_CR1 = 0x81;

    TIM4_PSCR = 4;                   /* 16 MHz / 16 = 1 us, round every 256 */
    TIM4_EGR = 1;                    /* takes the prescaler now (RM 19.6.8), */
    TIM4_SR = 0;                     /* which raises the flag */
    TIM4_IER = 1;
    TIM4_CR1 = 1;

    EXTI_CR1 = 0x03;                 /* port A: both edges; only while interrupts are off (RM 6.9.3) */
    PA_CR2 = 0x04;
    rail_edge(PA_IDR >> 2 & 1, 0);   /* the rail may be down already, with no edge to tell */
    __asm__("rim");

    for (;;) {
        car_step();
        set16(TIM2_CCR1, car.motor);
        set16(TIM2_CCR3, car.brake ? PWM : 0);       /* all of it: a shorted motor brakes less and less as it slows */
        set16(TIM2_CCR2, car.brake ? PWM : PWM / 5);
        if (car.light) {
            set16(TIM1_ARR, car.light - 1);
            set16(TIM1_CCR3, car.light >> 1);
        }
        TIM1_CCER2 = car.light != 0; /* 0: the pin is PC3 again, low */
        PC_ODR = car.lamp ? 0x80 : 0;

        if (ticks != car.ticks) {    /* only while time goes on: without it an order would never grow old */
            ticks = car.ticks;
            IWDG_KR = 0xAA;
        }
        if (car.still >= STILL)
            for (i = 0; i < 3; i++)
                if (kept(i) != k[i]) {
                    keep(i, k[i]);
                    car.still = 0;   /* one a second at most: words are lost meanwhile */
                    break;
                }
        __asm__("wfi");              /* until the next edge or tick: 0.9 mA instead of 3.7 (DS tables 21, 23), so the
                                      * board's capacitor carries the chip over most changers */
    }
}
