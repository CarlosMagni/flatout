/* panel.c - front panel (keys, fuel switch, start lamps, speaker), lap counter detect and start
 * pulse; board_init, board_tick_1ms (V339 7.1-7.3).
 *
 * Keys: V339 reads a 2 x 4 matrix (BOARD_KEYS_MATRIX 1): select at group A -> returns = keys 5 6 7 8,
 * group B -> keys 1 2, fuel contact, real fuel contact. The 1 ms tick reads the group selected one
 * tick earlier (1 ms settling instead of V339's 2 us) and flips the select: a full scan per 2 ms.
 * BOARD_KEYS_MATRIX 0 reads one pin per key and contact. Keys and contacts are debounced together.
 */
#include "periph.h"
#include "drivers.h"

#ifdef BOARD_MAPPED
#if BOARD_KEYS_MATRIX
#if BOARD_KEY_SELECT == BOARD_TODO
#error "BOARD_KEY_SELECT is BOARD_TODO"
#endif
BOARD_LIST_MAPPED(BOARD_KEY_RET, BOARD_KEY_RET)
#elif BOARD_BTN_START == BOARD_TODO || BOARD_BTN_PACE == BOARD_TODO || BOARD_BTN_SPEED == BOARD_TODO \
    || BOARD_BTN_BRAKE == BOARD_TODO || BOARD_BTN_FUEL == BOARD_TODO || BOARD_BTN_CODE == BOARD_TODO \
    || BOARD_SW_FUEL == BOARD_TODO || BOARD_SW_FUEL_REAL == BOARD_TODO
#error "a BOARD_BTN_* / BOARD_SW_FUEL* is BOARD_TODO"
#endif
#if BOARD_SPEAKER == BOARD_TODO || BOARD_LAP_COUNTER == BOARD_TODO || BOARD_START_PULSE == BOARD_TODO
#error "BOARD_SPEAKER / BOARD_LAP_COUNTER / BOARD_START_PULSE is BOARD_TODO"
#endif
BOARD_LIST_MAPPED(BOARD_LAMP, BOARD_LAMP)
#endif

static const uint8_t lamp_pin[5] = BOARD_LAMP;
#if BOARD_KEYS_MATRIX
static const uint8_t ret_pin[4] = BOARD_KEY_RET;
static uint8_t grp_a, grp_b, grp;   /* returns active per group, group being read (0 = A) */
#else
static const uint8_t key_pin[10] = {   /* bit n of the raw mask: keys 1..8, fuel, real fuel */
    BOARD_BTN_PACE, BOARD_BTN_START, BOARD_TODO, BOARD_TODO, BOARD_BTN_SPEED,
    BOARD_BTN_BRAKE, BOARD_BTN_FUEL, BOARD_BTN_CODE, BOARD_SW_FUEL, BOARD_SW_FUEL_REAL };
#endif

static volatile uint16_t key_state;  /* debounced: bits 0-7 keys, 8 fuel, 9 real fuel */
static uint16_t key_last;
static uint8_t key_stable_ms;

static volatile uint32_t beep_left;  /* speaker toggles left */
static bool spk;

/* ---- keys, switches, lamps ---- */

static uint16_t keys_raw(void)
{
#if BOARD_KEYS_MATRIX
    uint8_t r = 0;
    for (uint8_t i = 0; i < 4; i++)
        if (gpio_active(ret_pin[i], BOARD_KEY_ACTIVE_LOW))
            r |= (uint8_t)(1u << i);
    if (grp)
        grp_b = r;
    else
        grp_a = r;
    grp ^= 1u;
    gpio_write(BOARD_KEY_SELECT, grp ? !BOARD_KEY_SELECT_A_HIGH : BOARD_KEY_SELECT_A_HIGH);
    return (uint16_t)(grp_a << 4 | (grp_b & 3u) | (grp_b & 0xCu) << 6);
#else
    uint16_t r = 0;
    for (uint8_t i = 0; i < 10; i++)
        if (gpio_active(key_pin[i], BOARD_KEY_ACTIVE_LOW))
            r |= (uint16_t)(1u << i);
    return r;
#endif
}

void panel_tick(void)
{
    uint16_t raw = keys_raw();
    if (raw != key_last) {
        key_last = raw;
        key_stable_ms = 0;
    } else if (key_stable_ms < BOARD_BTN_DEBOUNCE_MS) {
        key_stable_ms++;
    } else {
        key_state = raw;
    }
}

uint8_t hal_buttons(void) { return (uint8_t)key_state; }

uint8_t hal_switches(void)
{
    uint16_t k = key_state;
    /* real mode is fuel mode too (status bits 0 and 1 both set): the hw8 switch closes only the real contact */
    return (uint8_t)(((k >> 8 | k >> 9) & 1u ? SW_FUEL_ON : 0u) | ((k >> 9) & 1u ? SW_FUEL_REAL : 0u)
                     | (gpio_active(BOARD_LAP_COUNTER, !BOARD_LAP_COUNTER_ACTIVE_HIGH) ? SW_LAP_COUNTER : 0u));
}

void hal_lamps(uint8_t mask)
{
    for (uint8_t i = 0; i < 5; i++)
        gpio_write(lamp_pin[i], ((mask >> i) & 1u) == BOARD_LAMP_ACTIVE_HIGH);
}

void hal_start_pulse(bool on) { gpio_write(BOARD_START_PULSE, on == BOARD_START_PULSE_ACTIVE_HIGH); }

/* ---- sound: TIM16 toggles the speaker pin at 2*hz, counting the toggles ---- */

void TIM16_IRQHandler(void)
{
    TIM16->SR = 0;
    if (beep_left == 0) {                   /* no beep running (a stray update): never leave the coil driven.
                                             * Bench 2026-12-14: one stray IRQ at init held PB0 high, ~100 mA DC */
        TIM16->CR1 = 0;
        spk = false;
        gpio_write(BOARD_SPEAKER, false);
        return;
    }
    spk = !spk;
    gpio_write(BOARD_SPEAKER, spk);         /* BSRR: an ODR read-modify-write could undo a rail edge */
    if (--beep_left == 0)
        TIM16->CR1 = 0;                     /* even count: ends low */
}

void hal_beep(uint16_t hz, uint16_t ms)
{
    TIM16->CR1 = 0;
    TIM16->SR = 0;
    NVIC_ClearPendingIRQ(TIM16_IRQn);
    spk = false;
    gpio_write(BOARD_SPEAKER, false);
    if (hz > 20000u)
        hz = 20000u;
    beep_left = ((uint32_t)hz * ms / 500u) & ~1u;   /* 2*hz toggles per second */
    if (BOARD_MUTE || hz < 8u || !beep_left || !gpio_valid(BOARD_SPEAKER))
        return;                             /* hz 0 = silence; below 8 Hz the period overflows */
    TIM16->ARR = 500000u / hz - 1u;
    TIM16->CNT = 0;
    TIM16->CR1 = TIM_CR1_CEN;
}

void panel_init(void)
{
    hal_lamps(0);
    for (int i = 0; i < 5; i++)
        gpio_setup(lamp_pin[i], GPIO_OUT, GPIO_NOPULL, 0);
#if BOARD_KEYS_MATRIX
    gpio_write(BOARD_KEY_SELECT, BOARD_KEY_SELECT_A_HIGH);
    gpio_setup(BOARD_KEY_SELECT, GPIO_OUT, GPIO_NOPULL, 0);
    for (int i = 0; i < 4; i++)
        gpio_setup(ret_pin[i], GPIO_IN, BOARD_KEY_ACTIVE_LOW ? GPIO_PULLUP : GPIO_PULLDOWN, 0);
#else
    for (int i = 0; i < 10; i++)
        gpio_setup(key_pin[i], GPIO_IN, BOARD_KEY_ACTIVE_LOW ? GPIO_PULLUP : GPIO_PULLDOWN, 0);
#endif
    gpio_setup(BOARD_LAP_COUNTER, GPIO_IN, GPIO_PULLUP, 0);           /* V339 PB1 pull-up */
    hal_start_pulse(false);
    gpio_setup(BOARD_START_PULSE, GPIO_OUT, GPIO_NOPULL, 0);
    gpio_write(BOARD_PC_UNIT_AUX, false);                             /* as the 8339 */
    gpio_setup(BOARD_PC_UNIT_AUX, GPIO_OUT, GPIO_NOPULL, 0);

    gpio_write(BOARD_SPEAKER, false);
    gpio_setup(BOARD_SPEAKER, GPIO_OUT, GPIO_NOPULL, 0);
    gpio_write(BOARD_PANEL_POWER, BOARD_PANEL_POWER_ACTIVE_HIGH);   /* lamps and speaker supply, once both are off */
    gpio_setup(BOARD_PANEL_POWER, GPIO_OUT, GPIO_NOPULL, 0);
    RCC->APBENR2 |= RCC_APBENR2_TIM16EN;
    TIM16->PSC = SYSCLK_HZ / 1000000u - 1u;     /* 1 MHz */
    TIM16->CR1 = TIM_CR1_URS;                   /* UG below loads PSC without setting UIF (hal_beep clears URS) */
    TIM16->EGR = TIM_EGR_UG;
    TIM16->SR = 0;
    TIM16->DIER = TIM_DIER_UIE;
    NVIC_SetPriority(TIM16_IRQn, PRIO_SOUND);
    NVIC_EnableIRQ(TIM16_IRQn);
}

/* ---- board ---- */

void board_init(void)
{
    RCC->IOPENR |= RCC_IOPENR_GPIOAEN | RCC_IOPENR_GPIOBEN | RCC_IOPENR_GPIOCEN
                 | RCC_IOPENR_GPIODEN | RCC_IOPENR_GPIOFEN;   /* so output levels can be set before the mode */
    track_init();                           /* rails OFF first */
    railtx_init();
    ctrl_init();
    sensors_init();
    panel_init();
    uart_init();
}

void board_tick_1ms(void)
{
    track_tick();
    sensors_tick();
    panel_tick();
    uart_tick();
}
