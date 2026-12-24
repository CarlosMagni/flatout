/* track.c - rails power switch, ADC scan, overcurrent protection on the shunt R49, back-channel
 * samples of the rail sense.
 *
 * The one ADC scans the shunt, the rail sense and the controller channels continuously (bitmask
 * mode: ascending channel order) into adc_buf by circular DMA. Analog watchdog 1 watches the shunt
 * against BOARD_TRACK_LIMIT_MA (ignored for BOARD_TRACK_INRUSH_MS after power-on, V339: one word),
 * watchdog 2 against BOARD_TRACK_HARD_LIMIT_MA (always). The ADC interrupt cuts the rails itself and
 * latches the fault; recovery is the app's job. This is a hw8 extra: V339 judges a voltage drop
 * once per word (physical 6.2).
 * Deliberate cuts (Manchester halves, back-channel probes, the Code key cut, track off) stop the
 * current, so a current watchdog never trips on them; it may on the recharge spike after a cut
 * (cars' capacitors): BOARD_TRACK_TRIP_SAMPLES.
 * Second signature, independent of the shunt (owner's rule, 2026-12-12: which of ADC_IN10/IN11 is
 * the current is not settled): with the rails on and the inrush over, the rail sense under half its
 * level just before (average of the 1 ms samples, ~32 ms, low ones left out while on), or under
 * BOARD_RAIL_SENSE_MIN_RAW (powering into a short: no level before, if the sense is after the
 * switch), for BOARD_TRACK_COLLAPSE_MS in a row also cuts and latches. The deliberate cuts never last
 * that long: after every word the rails stay powered >= 2.3 ms (no probe before +2369 us), so any
 * 9 ms holds a powered sample. Swapped channels fail closed: the voltage then sits on the current
 * watchdog, which cuts at every power-on, and the current reads far under the floor (35 A for 1000).
 * No protection armed (shunt not mapped or not calibrated): hal_track_power(true) is refused and the
 * app reports the rails off (hal_track_armed).
 * hal_track_cut tells the last cut: its rule, the highest shunt sample since that rule began to count (not before: a
 * recharge spike would hide the load) and how long the rails stayed without power.
 * Back channel: rails.c calls adc_probe_start/end from its ISR around each 40 us release; the scan
 * stops, the rail sense is converted 9 times by DMA (SMP2 39.5 cycles: 3.25 us each), then the
 * scan restarts aligned. All ADC reconfiguration happens there or at init, except the overrun
 * recovery of track_tick, which a probe never interleaves with (adc_busy).
 * ADC inputs need no GPIO setup: G0 pins reset in analog mode.
 */
#include "periph.h"

#if defined(BOARD_MAPPED) && BOARD_TRACK_POWER == BOARD_TODO
#error "BOARD_TRACK_POWER is BOARD_TODO"
#endif
#if defined(BOARD_MAPPED) && BOARD_SHUNT_ADC_CH == BOARD_TODO
#error "BOARD_SHUNT_ADC_CH is BOARD_TODO"
#endif
#if defined(BOARD_MAPPED) && BOARD_RAIL_SENSE_ADC_CH == BOARD_TODO
#error "BOARD_RAIL_SENSE_ADC_CH is BOARD_TODO (no back channel: pit lane adapter, Check Lanes)"
#endif

/* calibration in uA per count, so a fractional BOARD_SHUNT_MA_PER_LSB (e.g. 1.6) works too */
#define SHUNT_UA_PER_LSB ((uint32_t)(BOARD_SHUNT_MA_PER_LSB * 1000))
#ifdef BOARD_MAPPED
_Static_assert(SHUNT_UA_PER_LSB > 0, "BOARD_SHUNT_MA_PER_LSB is 0: calibrate the shunt");
#endif

#define ADC_CHANNELS 19u
#define ADC_DMA_REQ 5u            /* DMAMUX request id of the ADC (RM0444 DMAMUX table, checked) */
#define PROBE_N 9u
#define SENSE_SMP 5u              /* SMP2 = 39.5 cycles (RM0444 15.12.6: 4 would be 19.5) */

volatile bool track_on;
static volatile bool track_fault;
static bool track_armed;             /* overcurrent watchdogs running: no power without */
static volatile uint16_t blank_ms;   /* inrush time left */
static volatile uint8_t trip_hits;   /* shunt samples over the limit in this ms */
static volatile bool hard_hit;       /* a sample over the hard limit in this ms */
static uint8_t over_ms, hard_ms;     /* ms in a row with such samples (track_tick) */
static uint32_t sense_avg;           /* rail sense average x32 */
static uint8_t collapse_ms;          /* ms in a row with the rail sense under half its average */
static volatile uint16_t peak;       /* highest shunt sample while a rule counts */
static uint8_t cut_rule;             /* the last cut (hal_track_cut) */
static uint16_t cut_peak;
static uint32_t cut_ms;
static bool cut_off;                 /* its power is not back yet */

static volatile uint16_t adc_buf[8];
static uint8_t adc_n;                /* channels scanned */
static uint32_t adc_mask;
static uint8_t adc_slot[ADC_CHANNELS];   /* channel -> 1 + index in adc_buf, 0 = not scanned */
static volatile uint16_t probe_buf[PROBE_N];
static volatile bool adc_busy, probe_skip, probing;

static uint32_t ch_bit(uint8_t ch) { return ch < ADC_CHANNELS ? 1u << ch : 0; }

static uint32_t ma_to_raw(uint32_t ma)   /* capped at 0xFFE: a saturated ADC (unknown current) trips */
{
    uint32_t raw = SHUNT_UA_PER_LSB ? ma * 1000u / SHUNT_UA_PER_LSB : 0xFFEu;
    return raw > 0xFFEu ? 0xFFEu : raw;
}

static void wait_reg(volatile uint32_t *reg, uint32_t mask, uint32_t want)
{
    for (uint32_t n = 100000; n && (*reg & mask) != want; n--) {}   /* bounded: never hang */
}

static void adc_stop(void)
{
    if (ADC1->CR & ADC_CR_ADSTART) {
        ADC1->CR = ADC_CR_ADVREGEN | ADC_CR_ADSTP;     /* CR bits are set-only: writing 0 keeps ADEN */
        wait_reg(&ADC1->CR, ADC_CR_ADSTART, 0);
    }
}

static void adc_channels(uint32_t mask)
{
    ADC1->ISR = ADC_ISR_CCRDY;
    ADC1->CHSELR = mask;
    wait_reg(&ADC1->ISR, ADC_ISR_CCRDY, ADC_ISR_CCRDY);
}

/* (Re)start the scan from the first channel, so adc_buf stays aligned. */
static void adc_start(void)
{
    adc_stop();
    if (!adc_n)
        return;
    (void)ADC1->DR;                                     /* clears EOC: no stale sample into adc_buf[0] */
    ADC1->ISR = ADC_ISR_OVR | ADC_ISR_EOC | ADC_ISR_EOS;
    DMA1_Channel1->CCR = 0;
    DMA1_Channel1->CMAR = (uint32_t)adc_buf;
    DMA1_Channel1->CNDTR = adc_n;
    DMA1_Channel1->CCR = DMA_CCR_MINC | DMA_CCR_CIRC | DMA_CCR_PSIZE_0 | DMA_CCR_MSIZE_0
                       | DMA_CCR_PL_1 | DMA_CCR_EN;
    ADC1->CR = ADC_CR_ADVREGEN | ADC_CR_ADSTART;
}

static void adc_init(void)
{
    static const uint8_t ctrl[6] = BOARD_CTRL_ADC_CH;
    adc_mask = ch_bit(BOARD_SHUNT_ADC_CH) | ch_bit(BOARD_RAIL_SENSE_ADC_CH);
    for (int i = 0; i < 6; i++)
        adc_mask |= ch_bit(ctrl[i]);
    if (!adc_mask)
        return;                                         /* nothing mapped: ADC stays off */
    for (uint8_t ch = 0; ch < ADC_CHANNELS; ch++)
        if (adc_mask >> ch & 1u)
            adc_slot[ch] = ++adc_n;

    RCC->APBENR2 |= RCC_APBENR2_ADCEN;
    RCC->AHBENR |= RCC_AHBENR_DMA1EN;
    ADC1->CFGR2 = ADC_CFGR2_CKMODE_1;                   /* PCLK/4 = 16 MHz (async default: 64 MHz, too fast) */
    ADC1->CR = ADC_CR_ADVREGEN;
    for (volatile uint32_t n = 0; n < 400; n++) {}      /* regulator start-up, > 20 us */
    ADC1->CR = ADC_CR_ADVREGEN | ADC_CR_ADCAL;          /* calibrate with ADEN = DMAEN = 0 */
    wait_reg(&ADC1->CR, ADC_CR_ADCAL, 0);

    bool awd = ch_bit(BOARD_SHUNT_ADC_CH) && SHUNT_UA_PER_LSB != 0;
    /* AWD1 unused: in single-channel mode it misses a channel that is not first in the scan
     * (ES0487 2.5.3); AWD3 (normal limit) and AWD2 (hard limit) take a channel mask instead */
    ADC1->CFGR1 = ADC_CFGR1_DMAEN | ADC_CFGR1_DMACFG | ADC_CFGR1_CONT;
    ADC1->SMPR = (BOARD_ADC_SAMPLE_TIME & 7u) | SENSE_SMP << ADC_SMPR_SMP2_Pos     /* SMP1: pots, shunt */
               | (ch_bit(BOARD_RAIL_SENSE_ADC_CH) << ADC_SMPR_SMPSEL0_Pos);       /* SMP2: rail sense */
    if (awd) {
        ADC1->AWD3TR = ma_to_raw(BOARD_TRACK_LIMIT_MA) << ADC_AWD3TR_HT3_Pos;       /* low threshold 0 */
        ADC1->AWD3CR = ch_bit(BOARD_SHUNT_ADC_CH);
        ADC1->AWD2TR = ma_to_raw(BOARD_TRACK_HARD_LIMIT_MA) << ADC_AWD2TR_HT2_Pos;
        ADC1->AWD2CR = ch_bit(BOARD_SHUNT_ADC_CH);
        ADC1->IER = ADC_IER_AWD3IE | ADC_IER_AWD2IE;
    }
    adc_channels(adc_mask);
    ADC1->ISR = ADC_ISR_ADRDY;
    ADC1->CR = ADC_CR_ADVREGEN | ADC_CR_ADEN;
    wait_reg(&ADC1->ISR, ADC_ISR_ADRDY, ADC_ISR_ADRDY);

    DMAMUX1_Channel0->CCR = ADC_DMA_REQ;                /* DMAMUX channel 0 feeds DMA1 channel 1 */
    DMA1_Channel1->CPAR = (uint32_t)&ADC1->DR;
    adc_start();
    track_armed = awd && (ADC1->CR & ADC_CR_ADSTART);   /* the scan runs: the watchdogs see the shunt */
    NVIC_SetPriority(ADC1_IRQn, PRIO_INPUT);            /* enabled while the rails are powered */
}

uint16_t adc_raw(uint8_t ch)
{
    return ch < ADC_CHANNELS && adc_slot[ch] ? adc_buf[adc_slot[ch] - 1u] : 0xFFFFu;
}

void adc_probe_start(void)
{
    probe_skip = adc_busy;                              /* track_tick is restarting the scan */
    if (probe_skip)
        return;
    adc_stop();
    for (uint8_t i = 0; i < PROBE_N; i++)
        probe_buf[i] = 0;
    probing = true;
    adc_channels(ch_bit(BOARD_RAIL_SENSE_ADC_CH));
    (void)ADC1->DR;                                     /* no stale sample into probe_buf[0] */
    ADC1->ISR = ADC_ISR_OVR | ADC_ISR_EOC | ADC_ISR_EOS;
    DMA1_Channel1->CCR = 0;
    DMA1_Channel1->CMAR = (uint32_t)probe_buf;
    DMA1_Channel1->CNDTR = PROBE_N;
    DMA1_Channel1->CCR = DMA_CCR_MINC | DMA_CCR_PSIZE_0 | DMA_CCR_MSIZE_0 | DMA_CCR_PL_1 | DMA_CCR_EN;
    ADC1->CR = ADC_CR_ADVREGEN | ADC_CR_ADSTART;        /* one-shot DMA: the ADC overruns after 9, harmless */
}

bool adc_probe_end(void)
{
    if (probe_skip)
        return false;
    uint8_t over = 0;
    for (uint8_t i = 0; i < PROBE_N; i++)
        over += probe_buf[i] >= BOARD_RAIL_REPLY_THRESHOLD;
    adc_stop();
    adc_channels(adc_mask);
    adc_start();
    probing = false;
    return over >= 5u;                                  /* V339 majority of 9 */
}

/* Rails off. Caller is the ADC ISR or runs with interrupts masked. */
static void track_cut(void)
{
    track_on = false;
    gpio_write(BOARD_TRACK_POWER, !BOARD_TRACK_POWER_ACTIVE_HIGH);
    rails_regate();                                     /* rail data pin to the unpowered level */
    NVIC_DisableIRQ(ADC1_IRQn);                         /* no AWD storm while off (IER is locked while converting) */
}

static void trip(uint8_t rule)          /* short circuit: rails off, fault latched (from an ISR) */
{
    uint32_t pm = __get_PRIMASK();
    __disable_irq();
    track_cut();
    track_fault = true;
    __set_PRIMASK(pm);
    cut_rule = rule;
    cut_peak = peak;
    cut_ms = 0;
    cut_off = true;
}

static void peak_sample(void)
{
    uint16_t v = adc_raw(BOARD_SHUNT_ADC_CH);
    if (v > peak && v != 0xFFFFu)
        peak = v;
}

void ADC1_IRQHandler(void)
{
    uint32_t f = ADC1->ISR & (ADC_ISR_AWD3 | ADC_ISR_AWD2);
    ADC1->ISR = f;
    peak_sample();
    if (f & ADC_ISR_AWD2)
        hard_hit = true;
    if ((f & ADC_ISR_AWD3) && !blank_ms && trip_hits < 255u)
        trip_hits++;                    /* judged in track_tick: a capacitor's recharge spike (a car, a
                                         * charger: 10-25 A for ~0.1 ms) must not cut, a short lasts */
}

static uint8_t inc(uint8_t n) { return n < 255u ? (uint8_t)(n + 1u) : n; }

static void overcurrent_check(void)    /* 1 ms: limits held for BOARD_TRACK_TRIP_MS / _HARD_MS in a row */
{
    over_ms = trip_hits >= BOARD_TRACK_TRIP_SAMPLES ? inc(over_ms) : 0;
    hard_ms = hard_hit ? inc(hard_ms) : 0;
    trip_hits = 0;
    hard_hit = false;
    if (track_on && (over_ms >= BOARD_TRACK_TRIP_MS || hard_ms >= BOARD_TRACK_HARD_MS))
        trip(hard_ms >= BOARD_TRACK_HARD_MS ? 2 : 1);
}

static void collapse_check(void)       /* 1 ms: the rail sense signature (top of file) */
{
    uint16_t v = adc_raw(BOARD_RAIL_SENSE_ADC_CH);
    if (v == 0xFFFFu)
        return;                                         /* not scanned */
    bool low = (uint32_t)v * 64u < sense_avg || v < BOARD_RAIL_SENSE_MIN_RAW;   /* v < average / 2 */
    if (!track_on || !low)                              /* rails on: a low sample never drags the reference */
        sense_avg = sense_avg - sense_avg / 32u + v;
    if (!track_on || blank_ms || !low)
        collapse_ms = 0;
    else if (++collapse_ms >= BOARD_TRACK_COLLAPSE_MS)
        trip(3);
}

void track_init(void)
{
    gpio_write(BOARD_TRACK_POWER, !BOARD_TRACK_POWER_ACTIVE_HIGH);   /* off level before it drives */
    gpio_setup(BOARD_TRACK_POWER, GPIO_OUT, GPIO_NOPULL, 0);
    adc_init();
}

void track_tick(void)
{
    cut_ms += cut_off;
    peak_sample();
    overcurrent_check();
    collapse_check();
    if (!over_ms && !hard_ms && !collapse_ms)
        peak = 0;
    if (blank_ms)
        blank_ms--;
    if (adc_n && !probing && (ADC1->ISR & ADC_ISR_OVR)) {
        adc_busy = true;                                /* DMA missed a sample: realign the buffer */
        __COMPILER_BARRIER();
        if (!probing)                                   /* a probe that started before adc_busy owns the ADC */
            adc_start();
        adc_busy = false;
    }
}

void hal_track_power(bool on)
{
    uint32_t primask = __get_PRIMASK();
    __disable_irq();                                    /* a few cycles: the AWD ISR must not interleave */
    if (!on) {
        track_cut();
    } else if (track_armed && !track_on && !track_fault) {   /* refused while a fault is latched or unprotected */
        blank_ms = BOARD_TRACK_INRUSH_MS;
        trip_hits = 0;
        hard_hit = false;
        over_ms = hard_ms = 0;
        ADC1->ISR = ADC_ISR_AWD3 | ADC_ISR_AWD2;
        NVIC_ClearPendingIRQ(ADC1_IRQn);
        NVIC_EnableIRQ(ADC1_IRQn);
        track_on = true;
        cut_off = false;
        gpio_write(BOARD_TRACK_POWER, BOARD_TRACK_POWER_ACTIVE_HIGH);
        rails_regate();
    }
    __set_PRIMASK(primask);
}

bool hal_track_armed(void) { return track_armed; }

bool hal_track_fault(void) { return track_fault; }

void hal_track_senses(uint16_t raw[2])
{
    raw[0] = adc_raw(BOARD_SHUNT_ADC_CH);
    raw[1] = adc_raw(BOARD_RAIL_SENSE_ADC_CH);
}

void hal_track_cut(uint16_t v[3])
{
    uint32_t pm = __get_PRIMASK();
    __disable_irq();                                    /* the tick writes them */
    uint32_t ms = cut_ms;
    v[0] = cut_rule;
    v[1] = cut_peak;
    __set_PRIMASK(pm);
    v[2] = (uint16_t)(ms < 40950u ? ms / 10u : 0xFFFu);
}

void hal_track_fault_clear(void) { track_fault = false; }   /* power stays off: the app turns it on */
