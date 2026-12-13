/* controllers.c - wired sockets and WIRELESS+/IR receivers (docs/v339-physical.md 4.2, 4.3).
 *
 * Wired: throttle from the ADC scan (track.c) with V339's law, lane button on a GPIO. hw5 cannot
 * tell a plugged controller, so `present` is always false.
 * Receivers: in the gap after word id 3 the rail ISR starts the sync burst on BOARD_CTRL_SYNC:
 * 38.095 kHz (TIM14, 840 clocks per half period; V339 38.10), 30 periods, 30 off, 20 on = 2100 us,
 * then idle. During it the data lines are ignored but any edge counts for the presence filter
 * (up/down 0..3 per line). Then the V339 decoder (TIM2 time, CC1 timeout), both lines alike, the
 * other line ignored while a word comes in:
 *   phase 0  edge with the line low: start            timeout 1000 us
 *   phase 1  edge with the line high: end of start    timeout 1256 us
 *   phase 2  first edge >= 912 us after the rise      timeout 776 us after each accepted edge
 *   then     edges >= 392 us after the previous accepted one (earlier = Manchester boundaries)
 * bit = level after the accepted edge; at the timeout 8 bits (a1 a0 G3 G2 G1 G0 SW a2) or 7 (no a2)
 * are stored for hal_receiver_take, anything else dropped.
 * The EXTI and TIM2 handlers share PRIO_INPUT, so they never interleave; the burst end (TIM14,
 * priority 0) hands over to TIM2 by pending it.
 */
#include "periph.h"

#ifdef BOARD_MAPPED
BOARD_LIST_MAPPED(BOARD_CTRL_ADC_CH, BOARD_CTRL_ADC_CH)
BOARD_LIST_MAPPED(BOARD_CTRL_BUTTON, BOARD_CTRL_BUTTON)
#if BOARD_CTRL_DATA_A == BOARD_TODO || BOARD_CTRL_DATA_B == BOARD_TODO || BOARD_CTRL_SYNC == BOARD_TODO
#error "BOARD_CTRL_DATA_A / _B / BOARD_CTRL_SYNC is BOARD_TODO"
#endif
#endif

#define BURST_HALVES 160u            /* V339 ctl_window_ticks 0xA0 */

static const uint8_t ctrl_ch[6] = BOARD_CTRL_ADC_CH;
static const uint8_t ctrl_btn[6] = BOARD_CTRL_BUTTON;
static const uint8_t data_pin[2] = { BOARD_CTRL_DATA_A, BOARD_CTRL_DATA_B };

static volatile uint8_t burst_n;     /* half periods done */
static volatile bool burst_on;       /* burst running or its end not handled yet: lines ignored */
static volatile bool burst_end;
static uint8_t burst_edges, filt[2];
static volatile uint8_t rx_present;  /* bit 0 line A, bit 1 line B */
static uint8_t ph, rx_line, rx_shift;
static uint32_t rx_last;
static volatile uint8_t rx_word[8];  /* 0x80 | SW << 4 | throttle, 0 = nothing new */

/* V339 adc_to_throttle_level on 12-bit counts */
static uint8_t ctrl_throttle(uint16_t raw)
{
    int32_t d = ((int32_t)raw - BOARD_CTRL_RAW_OFFSET) / BOARD_CTRL_RAW_STEP;
    return d <= 0 ? 0 : d >= 15 ? 15 : (uint8_t)d;
}

/* address -> entry of BOARD_CTRL_ADC_CH / _BUTTON, -1 = no socket */
static int socket_of(uint8_t a)
{
#if BOARD_CTRL_V339_SOCKETS
    if (a >= 2 && (a >= 4) != (rx_present != 0))
        return -1;
    return a >= 4 ? a - 2 : a;
#else
    return a;
#endif
}

void hal_controllers_read(controller_input_t out[6])
{
    for (uint8_t a = 0; a < 6; a++) {
        int s = socket_of(a);
        uint16_t raw = s < 0 ? 0xFFFFu : adc_raw(ctrl_ch[s]);
        out[a].throttle = raw <= 0xFFFu ? ctrl_throttle(raw) : 0;    /* unmapped: absent */
        out[a].lane = s >= 0 && gpio_active(ctrl_btn[s], BOARD_CTRL_BUTTON_ACTIVE_LOW);
        out[a].present = false;
    }
}

/* ---- receivers ---- */

bool hal_receiver_take(uint8_t address, uint8_t *throttle, bool *lane)
{
    if (address > 7u)
        return false;
    uint32_t pm = __get_PRIMASK();
    __disable_irq();
    uint8_t v = rx_word[address];
    rx_word[address] = 0;
    __set_PRIMASK(pm);
    if (!(v & 0x80u))
        return false;
    *throttle = v & 0x0Fu;
    *lane = v & 0x10u;
    return true;
}

uint8_t hal_receivers_present(void) { return rx_present; }

bool ctrl_sync_busy(void) { return burst_on; }

void ctrl_sync_start(void)
{
    burst_on = true;
    burst_n = 0;
    TIM14->CNT = 0;
    TIM14->SR = 0;
    TIM14->CR1 = TIM_CR1_CEN;
}

void TIM14_IRQHandler(void)
{
    uint8_t n = ++burst_n;
    gpio_write(BOARD_CTRL_SYNC, ((n & 1u) && (n <= 60u || n > 120u)) != BOARD_CTRL_SYNC_IDLE_HIGH);
    TIM14->SR = 0;
    if (n >= BURST_HALVES) {
        TIM14->CR1 = 0;
        burst_end = true;
        NVIC_SetPendingIRQ(TIM2_IRQn);
    }
}

static void rx_timeout(uint32_t at)
{
    TIM2->CCR1 = at;
    TIM2->SR = ~(uint32_t)TIM_SR_CC1IF;
    TIM2->DIER |= TIM_DIER_CC1IE;
}

static void rx_edge(uint8_t l, bool high, uint32_t now)
{
    uint32_t dt = now - rx_last;
    if (ph && l != rx_line)
        return;                                    /* the other line is off during a word */
    switch (ph) {
    case 0:
        if (high)
            return;
        rx_line = l;
        rx_timeout(now + 1000u);
        break;
    case 1:
        if (!high)
            return;
        rx_timeout(now + 1256u);
        break;
    default:
        if (dt < (ph == 2 ? 912u : 392u))
            return;
        rx_shift = (uint8_t)(rx_shift << 1 | high);
        rx_timeout(now + 776u);
        break;
    }
    rx_last = now;
    ph++;
}

void ctrl_edges(uint32_t lines, uint32_t now)
{
    for (uint8_t l = 0; l < 2; l++) {
        if (!gpio_valid(data_pin[l]) || !(lines >> (data_pin[l] & 0xFu) & 1u))
            continue;
        if (burst_on)
            burst_edges |= (uint8_t)(1u << l);
        else
            rx_edge(l, gpio_read(data_pin[l]), now);
    }
}

void TIM2_IRQHandler(void)
{
    if ((TIM2->DIER & TIM_DIER_CC1IE) && (TIM2->SR & TIM_SR_CC1IF)) {   /* receiver timeout */
        TIM2->SR = ~(uint32_t)TIM_SR_CC1IF;
        TIM2->DIER &= ~TIM_DIER_CC1IE;
        uint8_t n = ph, w = rx_shift;
        ph = 0;
        if (!burst_on && (n == 9u || n == 10u)) {
            uint8_t a2 = n == 10u ? (uint8_t)((w & 1u) << 2) : 0u;
            if (n == 9u)
                w = (uint8_t)(w << 1);                /* 7 bits: a1 a0 G3..G0 SW, no a2 */
            rx_word[(w >> 6 & 3u) | a2] =(uint8_t)(0x80u | (w << 3 & 0x10u) | (w >> 2 & 0x0Fu));
        }
    }
    if (burst_end) {                                /* presence filter, decoder re-armed */
        for (uint8_t l = 0; l < 2; l++) {
            uint8_t bit = (uint8_t)(1u << l);
            if (burst_edges & bit) {
                if (filt[l] < 3u && ++filt[l] == 3u)
                    rx_present |= bit;
            } else if (filt[l] && --filt[l] == 0u) {
                rx_present &= (uint8_t)~bit;
            }
        }
        burst_edges = 0;
        ph = 0;
        TIM2->DIER &= ~TIM_DIER_CC1IE;
        burst_end = false;
        burst_on = false;
    }
}

void ctrl_init(void)
{
    for (int i = 0; i < 6; i++)
        gpio_setup(ctrl_btn[i], GPIO_IN, BOARD_CTRL_BUTTON_ACTIVE_LOW ? GPIO_PULLUP : GPIO_PULLDOWN, 0);
    gpio_write(BOARD_CTRL_SYNC, BOARD_CTRL_SYNC_IDLE_HIGH);
    gpio_setup(BOARD_CTRL_SYNC, GPIO_OUT, GPIO_NOPULL, 0);
    for (int l = 0; l < 2; l++) {
        gpio_setup(data_pin[l], GPIO_IN, BOARD_CTRL_DATA_PULL ? GPIO_PULLUP : GPIO_NOPULL, 0);
        exti_setup(data_pin[l], true, true);
    }
    RCC->APBENR2 |= RCC_APBENR2_TIM14EN;
    TIM14->PSC = 0;
    TIM14->ARR = SYSCLK_HZ / 76190u - 1u;           /* 840 clocks = 13.125 us */
    TIM14->EGR = TIM_EGR_UG;
    TIM14->SR = 0;
    TIM14->DIER = TIM_DIER_UIE;
    NVIC_SetPriority(TIM14_IRQn, PRIO_EDGE);
    NVIC_EnableIRQ(TIM14_IRQn);
    NVIC_SetPriority(TIM2_IRQn, PRIO_INPUT);        /* TIM2 runs from hal_init (system.c) */
    NVIC_EnableIRQ(TIM2_IRQn);
}
