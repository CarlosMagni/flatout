/* rails.c - V339 rail words and back channel (docs/v339-physical.md 3.1-3.2, 3.7).
 *
 * Line code: rails powered between words; a word = start bit 1 + nbits data bits, LSB first,
 * 101 us per bit (halves 51 + 50 us), 1 = powered then cut at mid-bit, 0 = cut then powered.
 * From T0, the end of the last data bit (gap start, hal_rail_sent):
 *   T0 + gap_us - 149   the next word must be loaded (else: powered, look again every 100 us)
 *   T0 + gap_us - 49    start bit mid edge (cut): its first half is the end of the powered gap
 *   T0 + gap_us + 1     first data bit; its mid edge 51 us later, then every 101 us
 * so a word lasts gap_us + 1 + 101 * nbits from start edge to start edge, as V339's Timer1
 * (7510 us for 9 bits after 6600, cycle 75.1 ms).
 *
 * Edges: G0 GPIOs sit on the CPU's IOPORT bus, which the DMA cannot reach, and BOARD_RAIL_DATA is
 * driven as a GPIO (hw8: PA8, which is TIM1_CH1, but its output stage is not known yet), so TIM1
 * (free-running, 1 us) compare 1 interrupts at each event and writes the pin first thing: a constant
 * ~0.4 us late. TIM3 is the PC UNIT receiver's (uart.c). Priority 0 is shared only with the sync
 * burst (TIM14), which never runs during a word or a probe. Flash programming stalls the CPU, so
 * settings.c programs only in a quiet stretch (rails_quiet) and erases with the timing held.
 *
 * Back channel (3.7): after a word with listen != 0 and the rails on, the rails are released for
 * PROBE_US at T0 + 2369 + 256 j (j = 0 start bit, j = k + 1 bit k) while track.c samples the rail
 * sense. Bits 0-4 and 13 always, 5-12 with listen 2; dropped if bits 0-4 are 0 or bit 13 is 0.
 *
 * Track off or faulted: the pin stays at the unpowered level, timing and reports go on. The timer
 * runs whatever the pins: the app is paced by hal_rail_sent.
 */
#include "periph.h"

#if defined(BOARD_MAPPED) && BOARD_RAIL_DATA == BOARD_TODO
#error "BOARD_RAIL_DATA is BOARD_TODO"
#endif
#if BOARD_RAIL_DATA == BOARD_TRACK_POWER && BOARD_RAIL_DATA != BOARD_TODO \
    && BOARD_RAIL_IDLE_HIGH != BOARD_TRACK_POWER_ACTIVE_HIGH
#error "BOARD_RAIL_DATA is the power pin: its idle level must be the power-on level"
#endif

#define HALF1_US 51u                 /* first half of a data bit (V339 OCR1B + 1) */
#define HALF2_US 50u
#define CHECK_US 100u                /* word loaded? this long before its start edge, then every 100 us */
#define GAP_MIN 150u
#define GAP_MAX 30000u               /* keeps every interval below 2^15 us */
#ifdef RAIL_PROBE_AB                 /* test build (make EXTRA_CFLAGS=-DRAIL_PROBE_AB): app/main.c switches it */
static volatile uint16_t probe_t0 = 2369u;
static volatile bool probe_off;
void rails_probe_ab(uint16_t t0_us, bool off) { probe_t0 = t0_us; probe_off = off; }
#define PROBE_T0 probe_t0
#define PROBE_OFF probe_off
#else
#define PROBE_T0 2369u
#define PROBE_OFF false
#endif
#define PROBE_STEP 256u
#define PROBE_US 40u                 /* V339: 9 conversions of ADC7, ~40-55 us */
#define PROBE_LAST 14u               /* j of bit 13 */
#define SENSE (BOARD_RAIL_SENSE_ADC_CH != BOARD_TODO)

enum { EV_HALF, EV_GAP, EV_PROBE, EV_PROBE_END, EV_CHECK };

static rail_word_t cur, pend;        /* word on the wire, word loaded for the next start */
static volatile bool pend_ok;
static volatile uint8_t ev;          /* the next compare event */
static uint8_t half;                 /* EV_HALF: half bit starting, 0 = start bit's second half */
static bool next_on, now_on;         /* rail level of the next event / now, before track_on */
static uint16_t t0;                  /* TIM1 at the gap start */
static uint8_t probe_j;              /* next probe, > PROBE_LAST = none */
static uint16_t probe_bits;

#define SENT_Q 4u
#define REPLY_Q 4u
static struct { uint8_t id; uint32_t ms; } sent_q[SENT_Q];
static struct { uint8_t id; uint16_t bits; } reply_q[REPLY_Q];
static volatile uint8_t sent_head, sent_tail, reply_head, reply_tail;
volatile uint32_t rail_sent_overflow;    /* events merged: the newest slot holds the latest word */
volatile uint32_t rail_reply_dropped;

static void sent_push(uint8_t id, uint32_t ms)
{
    uint8_t h = sent_head, n = (uint8_t)((h + 1u) % SENT_Q);
    if (n == sent_tail) {            /* full: overwrite the newest, the app still gets the latest id */
        rail_sent_overflow++;
        n = h;
        h = (uint8_t)((h + SENT_Q - 1u) % SENT_Q);
    }
    sent_q[h].id = id;
    sent_q[h].ms = ms;
    __COMPILER_BARRIER();
    sent_head = n;
}

static void reply_push(uint8_t id, uint16_t bits)
{
    uint8_t h = reply_head, n = (uint8_t)((h + 1u) % REPLY_Q);
    if (n == reply_tail) {
        rail_reply_dropped++;
        return;
    }
    reply_q[h].id = id;
    reply_q[h].bits = bits;
    __COMPILER_BARRIER();
    reply_head = n;
}

/* After the gap start or a probe: the next probe if it fits before the load check, else the check. */
static uint16_t gap_next(void)
{
    uint16_t check = (uint16_t)(cur.gap_us - (CHECK_US + 49u));
    uint16_t p = (uint16_t)(PROBE_T0 + PROBE_STEP * probe_j);
    if (probe_j <= PROBE_LAST && p + PROBE_US <= check) {
        ev = EV_PROBE;
        next_on = false;
        return (uint16_t)(t0 + p);
    }
    ev = EV_CHECK;
    next_on = true;
    return (uint16_t)(t0 + check);
}

void TIM1_CC_IRQHandler(void)
{
    gpio_write(BOARD_RAIL_DATA, (next_on && track_on) == BOARD_RAIL_IDLE_HIGH);   /* the edge */
    TIM1->SR = ~(uint32_t)TIM_SR_CC1IF;
    now_on = next_on;
    uint16_t at = (uint16_t)TIM1->CCR1;              /* this event's time */
    switch (ev) {
    case EV_HALF:                                    /* half bit `half` has just started */
        at = (uint16_t)(at + ((half & 1u) ? HALF1_US : HALF2_US));
        if (half == 2u * cur.nbits) {
            ev = EV_GAP;
            next_on = true;
        } else {
            half++;
            bool b = (cur.bits >> ((half - 1u) / 2u)) & 1u;
            next_on = (half & 1u) ? b : !b;          /* odd = first half */
        }
        break;
    case EV_GAP:                                     /* the word is off the rails */
        t0 = at;
        sent_push(cur.id, hal_millis());
        if (cur.id == 3u)
            ctrl_sync_start();
        probe_bits = 0;
        probe_j = (cur.listen && track_on && SENSE && !PROBE_OFF) ? 0u : PROBE_LAST + 1u;
        at = gap_next();
        break;
    case EV_PROBE:                                   /* rail just released */
        adc_probe_start();
        ev = EV_PROBE_END;
        next_on = true;
        at = (uint16_t)(at + PROBE_US);
        break;
    case EV_PROBE_END: {                             /* rail reconnected */
        bool bit = adc_probe_end() && track_on;
        uint8_t j = probe_j++;
        if (j == 0) {
            if (!bit)
                probe_j = PROBE_LAST + 1u;           /* no start bit: no accessory */
        } else {
            if (bit)
                probe_bits |= (uint16_t)(1u << (j - 1u));
            if (j == 5 && !(probe_bits & 0x1Fu))
                probe_j = PROBE_LAST + 1u;
            else if (j == 5 && cur.listen == 1)
                probe_j = PROBE_LAST;                /* bits 5-12 not probed (read 0) */
            else if (j == PROBE_LAST && bit)
                reply_push(cur.id, probe_bits);
        }
        if (!track_on)
            probe_j = PROBE_LAST + 1u;
        at = gap_next();
        break;
    }
    default:                                         /* EV_CHECK */
        if (pend_ok) {
            cur = pend;
            pend_ok = false;
            ev = EV_HALF;
            half = 0;
            next_on = false;                         /* start bit mid edge */
        }
        at = (uint16_t)(at + CHECK_US);
        break;
    }
    uint16_t cnt = (uint16_t)TIM1->CNT;
    if ((int16_t)(at - cnt) < 2)                      /* late (stalled): as soon as possible */
        at = (uint16_t)(cnt + 2u);
    TIM1->CCR1 = at;
}

void hal_rail_load(const rail_word_t *w)
{
    if (!w->nbits || w->nbits > 16u)
        return;
    rail_word_t c = *w;
    if (c.gap_us < GAP_MIN)
        c.gap_us = GAP_MIN;
    if (c.gap_us > GAP_MAX)
        c.gap_us = GAP_MAX;
    uint32_t pm = __get_PRIMASK();
    __disable_irq();                                 /* 8 bytes: the ISR must not take half a word */
    pend = c;
    pend_ok = true;
    __set_PRIMASK(pm);
}

bool hal_rail_sent(uint8_t *id, uint32_t *end_ms)
{
    uint8_t t = sent_tail;
    if (t == sent_head)
        return false;
    *id = sent_q[t].id;
    *end_ms = sent_q[t].ms;
    __COMPILER_BARRIER();
    sent_tail = (uint8_t)((t + 1u) % SENT_Q);
    return true;
}

bool hal_rail_reply(uint8_t *id, uint16_t *bits)
{
    uint8_t t = reply_tail;
    if (t == reply_head)
        return false;
    *id = reply_q[t].id;
    *bits = reply_q[t].bits;
    __COMPILER_BARRIER();
    reply_tail = (uint8_t)((t + 1u) % REPLY_Q);
    return true;
}

void rails_regate(void)
{
    gpio_write(BOARD_RAIL_DATA, (now_on && track_on) == BOARD_RAIL_IDLE_HIGH);
}

/* No level change before `us` from now (and no burst): a flash stall cannot shift an edge. */
static bool quiet(uint16_t us)
{
    uint32_t pm = __get_PRIMASK();
    __disable_irq();
    uint8_t e = ev;
    bool loaded = pend_ok;
    uint16_t dt = (uint16_t)(TIM1->CCR1 - TIM1->CNT);
    __set_PRIMASK(pm);
    if (!(TIM1->DIER & TIM_DIER_CC1IE))
        return true;                                 /* held */
    if (dt > 0xF000u || ctrl_sync_busy())
        return false;                                /* the event is being served, or the burst runs */
    if (e == EV_CHECK)
        return !loaded || dt + CHECK_US >= us;
    return e == EV_PROBE && dt >= us;
}

void rails_quiet(uint16_t us)
{
    for (uint32_t n = 0; n < 30000u && !quiet(us); n++) {}    /* bounded (~25 ms, IWDG 250): never hang */
}

void rails_hold(void)
{
    TIM1->DIER = 0;
}

void rails_resume(void)
{
    uint32_t pm = __get_PRIMASK();
    __disable_irq();
    ev = EV_CHECK;
    next_on = true;
    probe_j = PROBE_LAST + 1u;
    TIM1->CCR1 = (uint16_t)(TIM1->CNT + CHECK_US);
    TIM1->SR = 0;
    TIM1->DIER = TIM_DIER_CC1IE;
    __set_PRIMASK(pm);
}

void railtx_init(void)
{
#if BOARD_RAIL_DATA != BOARD_TRACK_POWER        /* a shared pin is set up (off) by track.c */
    gpio_write(BOARD_RAIL_DATA, !BOARD_RAIL_IDLE_HIGH);
    gpio_setup(BOARD_RAIL_DATA, GPIO_OUT, GPIO_NOPULL, 0);
#endif
    now_on = true;
    probe_j = PROBE_LAST + 1u;
    RCC->APBENR2 |= RCC_APBENR2_TIM1EN;
    TIM1->PSC = TICKS_PER_US - 1u;                  /* 1 MHz, free-running 16 bits */
    TIM1->ARR = 0xFFFFu;
    TIM1->EGR = TIM_EGR_UG;
    ev = EV_CHECK;                                  /* nothing loaded yet: look every 100 us */
    next_on = true;
    TIM1->CCR1 = CHECK_US;
    TIM1->SR = 0;
    TIM1->DIER = TIM_DIER_CC1IE;
    NVIC_SetPriority(TIM1_CC_IRQn, PRIO_EDGE);
    NVIC_EnableIRQ(TIM1_CC_IRQn);
    TIM1->CR1 = TIM_CR1_CEN;
}
