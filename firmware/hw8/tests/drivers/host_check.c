/* Host check of the drivers' logic: the real driver sources and the real CMSIS register layouts,
 * peripheral instances moved to RAM, NVIC/PRIMASK and the GPIO helpers mocked, the TIM1 compare
 * events fired by hand at their scheduled times (run_to). Checks the V339 line code (start bit,
 * halves, per-word gaps, 75 099 us cycle), nothing loaded, track off, back-channel windows and
 * frames, sync burst and presence filter, receiver words, lap sensor bins / 2 periods / 5 ms
 * re-arm / names of cars 5-8, settings log on a fake flash, overcurrent latch and its record, no power
 * unprotected, rail voltage collapse, throttle law, PC UNIT receive from TIM3 edge captures (softrx.h).
 * make drivers-test (board: tests/drivers/board_mapped.h) */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define __disable_irq cmsis_disable_irq     /* the real ones are inline asm: renamed away */
#define __enable_irq cmsis_enable_irq
#define __get_PRIMASK cmsis_get_PRIMASK
#define __set_PRIMASK cmsis_set_PRIMASK
#include "stm32g0xx.h"
#undef __disable_irq
#undef __enable_irq
#undef __get_PRIMASK
#undef __set_PRIMASK
static uint32_t primask;
static void (*irq)(void);                   /* an interrupt that comes at the irq_at-th barrier, or once unmasked */
static int irq_at;
static void barrier(void)
{
    void (*f)(void) = irq;
    if (f && --irq_at < 0 && !primask) {
        irq = NULL;
        f();
    }
}
#undef __COMPILER_BARRIER
#define __COMPILER_BARRIER() barrier()
static void __disable_irq(void) { primask = 1; }
static uint32_t __get_PRIMASK(void) { return primask; }
static void __set_PRIMASK(uint32_t v) { primask = v; barrier(); }

static TIM_TypeDef tim1, tim2, tim3, tim14;
static USART_TypeDef usart2;
static EXTI_TypeDef exti;
static RCC_TypeDef rcc;
static ADC_TypeDef adc1;
static DMA_Channel_TypeDef dma1;
static DMAMUX_Channel_TypeDef dmamux0;
#undef TIM1
#undef TIM2
#undef TIM3
#undef TIM14
#undef USART2
#undef EXTI
#undef RCC
#undef ADC1
#undef DMA1_Channel1
#undef DMAMUX1_Channel0
#define TIM1 (&tim1)
#define TIM2 (&tim2)
#define TIM3 (&tim3)
#define TIM14 (&tim14)
#define USART2 (&usart2)
#define EXTI (&exti)
#define RCC (&rcc)
#define ADC1 (&adc1)
#define DMA1_Channel1 (&dma1)
#define DMAMUX1_Channel0 (&dmamux0)

static bool irq_on[32], irq_pend[32];
#undef NVIC_EnableIRQ
#undef NVIC_DisableIRQ
#undef NVIC_SetPriority
#undef NVIC_ClearPendingIRQ
#undef NVIC_SetPendingIRQ
#define NVIC_EnableIRQ(i) (irq_on[i] = true)
#define NVIC_DisableIRQ(i) (irq_on[i] = false)
#define NVIC_SetPriority(i, p) ((void)(i), (void)(p))
#define NVIC_ClearPendingIRQ(i) (irq_pend[i] = false)
#define NVIC_SetPendingIRQ(i) (irq_pend[i] = true)

/* gpio.h replaced: levels in RAM, rail pin edges logged with the harness time */
#define GPIO_H
enum { GPIO_IN = 0, GPIO_OUT = 1, GPIO_AF = 2, GPIO_ANALOG = 3 };
enum { GPIO_NOPULL = 0, GPIO_PULLUP = 1, GPIO_PULLDOWN = 2 };
static uint32_t now_us;
static uint8_t pin_level[256];
static uint32_t edge_t[4096];
static uint8_t edge_lv[4096];
static int n_edges;
static bool gpio_valid(uint8_t pin) { return pin != BOARD_TODO; }
static void gpio_open_drain(uint8_t pin) { (void)pin; }
static bool gpio_read(uint8_t pin) { return pin_level[pin]; }
static void gpio_setup(uint8_t pin, uint32_t m, uint32_t p, uint32_t af) { (void)pin; (void)m; (void)p; (void)af; }
static void gpio_write(uint8_t pin, bool high)
{
    if (pin == BOARD_RAIL_DATA && pin_level[pin] != high && n_edges < 4096) {
        edge_t[n_edges] = now_us;
        edge_lv[n_edges++] = high;
    }
    pin_level[pin] = high;
}

#include "periph.h"

uint32_t hal_millis(void) { return now_us / 1000u; }

/* back-channel samples: scripted bits, probe times logged */
static uint8_t probe_script[16], n_script, i_script;
static uint32_t probe_at[16];
static uint8_t probe_lv[16], n_probes;
#define adc_probe_start adc_probe_start_real
#define adc_probe_end adc_probe_end_real
#include "../../drivers/track.c"
#undef adc_probe_start
#undef adc_probe_end
void adc_probe_start(void)
{
    if (n_probes < 16) {
        probe_at[n_probes] = now_us;
        probe_lv[n_probes++] = pin_level[BOARD_RAIL_DATA];
    }
}
bool adc_probe_end(void) { return i_script < n_script && probe_script[i_script++]; }

#include "../../drivers/rails.c"
#include "../../drivers/controllers.c"
#include "../../drivers/sensors.c"
#include "../../drivers/uart.c"

/* fake settings flash */
#define FBASE 0x0800F800u
static uint8_t fpage[2048];
static bool fpoison[256];                  /* per double word: ECC error on read */
static int f_erases, f_programs;
uint32_t settings_base(void) { return FBASE; }
bool flash_read(uint32_t addr, void *dst, uint32_t n)
{
    memcpy(dst, fpage + (addr - FBASE), n);
    for (uint32_t d = (addr - FBASE) / 8u; d <= (addr - FBASE + n - 1u) / 8u; d++)
        if (fpoison[d])
            return false;
    return true;
}
bool flash_page_erase(uint32_t addr)
{
    assert(addr == FBASE && !(tim1.DIER & TIM_DIER_CC1IE));       /* rail timing held */
    memset(fpage, 0xFF, sizeof fpage);
    memset(fpoison, 0, sizeof fpoison);
    f_erases++;
    return true;
}
bool flash_dword_program(uint32_t addr, uint32_t lo, uint32_t hi)
{
    uint8_t *p = fpage + (addr - FBASE);
    for (int i = 0; i < 8; i++)
        if (p[i] != 0xFF)
            return false;                  /* real flash: erased double words only */
    memcpy(p, &lo, 4);
    memcpy(p + 4, &hi, 4);
    f_programs++;
    return true;
}
#include "../../drivers/settings.c"

/* ---- helpers ---- */

static void run_to(uint32_t t)             /* fire every TIM1 event up to t */
{
    for (;;) {
        uint16_t dt = (uint16_t)(tim1.CCR1 - (uint16_t)now_us);
        if (!(tim1.DIER & TIM_DIER_CC1IE) || now_us + dt > t)
            break;
        now_us += dt;
        tim1.CNT = (uint16_t)now_us;
        TIM1_CC_IRQHandler();
    }
    now_us = t;
    tim1.CNT = (uint16_t)t;
}

static uint32_t run_to_sent(uint8_t *id)   /* until a word is reported: its T0 */
{
    uint32_t ms;
    while (!hal_rail_sent(id, &ms))
        run_to(now_us + 1u);
    assert(ms == now_us / 1000u);
    return now_us;
}

static void load(uint16_t bits, uint8_t n, uint8_t id, uint16_t gap, uint8_t listen)
{
    rail_word_t w = { bits, n, id, gap, listen };
    hal_rail_load(&w);
}

/* reference line code: pin level at t for a word whose start edge is S */
static int ref_level(uint32_t S, uint16_t bits, uint8_t n, uint32_t t)
{
    if (t < S || t >= S + 50u + 101u * n)
        return 1;
    if (t < S + 50u)
        return 0;
    uint32_t k = (t - S - 50u) / 101u, r = (t - S - 50u) % 101u, b = bits >> k & 1u;
    return r < 51u ? (int)b : (int)!b;
}

/* the logged edges in (from, to] equal the reference edges of that word */
static void check_word(int first_edge, uint32_t S, uint16_t bits, uint8_t n)
{
    int e = first_edge;
    for (uint32_t t = S; t <= S + 50u + 101u * n; t++) {
        int lv = ref_level(S, bits, n, t);
        if (lv != ref_level(S, bits, n, t - 1u)) {
            assert(e < n_edges && edge_t[e] == t && edge_lv[e] == lv);
            e++;
        }
    }
    assert(e == n_edges);
}

static int first_edge_after(uint32_t t)
{
    for (int i = 0; i < n_edges; i++)
        if (edge_t[i] > t)
            return i;
    return n_edges;
}

static void burst_run(bool edge_a)         /* one complete burst, optional edge on line A during it */
{
    ctrl_sync_start();
    uint8_t lv[161];
    for (int n = 1; n <= 160; n++) {
        if (n == 80 && edge_a)
            ctrl_edges(1u << (BOARD_CTRL_DATA_A & 15), now_us);
        TIM14_IRQHandler();
        lv[n] = pin_level[BOARD_CTRL_SYNC];
    }
    for (int n = 1; n <= 160; n++)
        assert(lv[n] == ((n & 1) && (n <= 60 || n > 120)));       /* 30 on, 30 off, 20 on */
    assert(!(tim14.CR1 & TIM_CR1_CEN) && burst_on && irq_pend[TIM2_IRQn]);
    irq_pend[TIM2_IRQn] = false;
    TIM2_IRQHandler();
    assert(!burst_on);
}

static void rx_at(uint8_t l, bool level, uint32_t t)   /* data line l goes to `level` at t */
{
    if ((tim2.DIER & TIM_DIER_CC1IE) && (int32_t)(tim2.CCR1 - t) <= 0) {
        tim2.SR |= TIM_SR_CC1IF;
        TIM2_IRQHandler();
    }
    pin_level[data_pin[l]] = level;
    ctrl_edges(1u << (data_pin[l] & 15), t);
}

/* receiver word at slotbaer/Pico timing: start low 500 us, first mid edge 1000 us after the
 * rise, 500 us per bit, boundary edges 250 us before a mid edge when needed */
static uint32_t rx_send(uint8_t l, const uint8_t *b, int n, uint32_t t)
{
    rx_at(l, 0, t);
    uint32_t rise = t + 500u;
    rx_at(l, 1, rise);
    bool cur = 1;
    uint32_t mid = 0;
    for (int i = 0; i < n; i++) {
        mid = rise + 1000u + 500u * (uint32_t)i;
        if (cur == b[i])
            rx_at(l, !b[i], mid - 250u);
        rx_at(l, b[i], mid);
        cur = b[i];
    }
    if (!cur)
        rx_at(l, 1, mid + 250u);
    rx_at(l, 1, mid + 800u);                /* timeout passed (no edge: level unchanged) */
    return mid + 800u;
}

/* a car over sensor input s from t: its first edge, then one after each of the n periods, the 1 ms ticks in between */
static uint32_t lap_tick(uint32_t t)
{
    for (; now_us / 1000u < t / 1000u; sensors_tick())
        now_us = (now_us / 1000u + 1u) * 1000u;
    return now_us = t;
}
static uint32_t lap_pass(uint8_t s, uint32_t t, const uint16_t *p, int n)
{
    for (int i = 0; i <= n; t += p[i++]) {
        lap_tick(t);
        sensors_edges(1u << (sens_pin[s] & 15), t);
        if (i == n)
            break;
    }
    return t;
}
static bool lap_is(int address, uint8_t s, uint32_t ms)      /* one event, this one (address < 0: none) */
{
    sensor_event_t e;
    if (address < 0)
        return !hal_sensor_event(&e);
    return hal_sensor_event(&e) && e.address == address && e.input == s && e.ms == ms && !hal_sensor_event(&e);
}
static uint32_t lap_b;
static void lap_edge_b(void) { sensors_edges(1u << (BOARD_SENSOR_B & 15), lap_b); }

static bool cut_is(uint16_t rule, uint16_t raw, uint16_t cs)
{
    uint16_t v[3];
    hal_track_cut(v);
    return v[0] == rule && v[1] == raw && v[2] == cs;
}

/* ---- PC UNIT receive: the line's edges captured by TIM3 (1 us), decoded into the RX ring ---- */
static void pc_edge(uint32_t t, bool high)  /* the line goes to `high` at t */
{
    pin_level[BOARD_UART_RX] = high;
    tim3.CCR1 = (uint16_t)t;
    tim3.SR |= TIM_SR_CC1IF;
    TIM3_IRQHandler();
    tim3.SR = 0;                           /* the CCR1 read cleared CC1IF */
}

static void pc_tick(uint32_t t)            /* the 1 ms tick at t */
{
    tim3.CNT = (uint16_t)t;
    uart_tick();
}

/* 8N1 frame `c` (bit 9 = stop given by `stop`) from t, bit time bt_ns: returns the end of its stop bit */
static uint32_t pc_frame(uint8_t c, bool stop, uint32_t t, uint32_t bt_ns)
{
    uint16_t f = (uint16_t)(c << 1 | stop << 9);
    bool lv = pin_level[BOARD_UART_RX];
    for (uint32_t k = 0; k < 10; k++, lv = f >> (k - 1) & 1)
        if ((f >> k & 1) != lv)
            pc_edge(t + k * bt_ns / 1000u, f >> k & 1);
    if (!(f >> 9 & 1))
        pc_edge(t + 10u * bt_ns / 1000u, 1);   /* line back to idle after a bad stop bit */
    return t + 10u * bt_ns / 1000u;
}

static uint32_t pc_send(const char *str, uint32_t t, uint32_t bt_ns, uint32_t idle_us)
{
    for (; *str; str++)
        t = pc_frame((uint8_t)*str, 1, t, bt_ns) + idle_us;
    return t;
}

static int pc_read(char *buf)
{
    int n = 0;
    for (int c; (c = hal_uart_getc()) >= 0;)
        buf[n++] = (char)c;
    buf[n] = 0;
    return n;
}

int main(void)
{
    /* ---- track: off at init, ADC slots in ascending channel order (0 1 4 5 6 7 8, sense 10) ---- */
    pin_level[BOARD_TRACK_POWER] = 1;
    track_init();
    assert(pin_level[BOARD_TRACK_POWER] == !BOARD_TRACK_POWER_ACTIVE_HIGH && !track_on);
    assert(adc_n == 8 && adc1.CHSELR == 0x5F3 && hal_track_armed());
    adc_buf[0] = 1000;
    adc_buf[2] = 42;
    assert(adc_raw(4) == 42 && adc_raw(2) == 0xFFFF && adc_raw(BOARD_TODO) == 0xFFFF);
    assert(ma_to_raw(1600) == 1000 && ma_to_raw(100000) == 0xFFE);
    assert(adc1.SMPR >> ADC_SMPR_SMPSEL0_Pos == 1u << BOARD_RAIL_SENSE_ADC_CH);

    /* back-channel samples, real code: 9 conversions of the sense channel, majority of 5 */
    adc_probe_start_real();
    assert(adc1.CHSELR == 1u << BOARD_RAIL_SENSE_ADC_CH && dma1.CNDTR == 9 && dma1.CMAR == (uint32_t)(uintptr_t)probe_buf);
    assert((adc1.CFGR1 & ADC_CFGR1_DMACFG) && !(dma1.CCR & DMA_CCR_CIRC));   /* CFGR1 never rewritten */
    for (int i = 0; i < 9; i++)
        probe_buf[i] = i < 5 ? BOARD_RAIL_REPLY_THRESHOLD : BOARD_RAIL_REPLY_THRESHOLD - 1;
    assert(adc_probe_end_real());
    assert(adc1.CHSELR == 0x5F3 && (adc1.CFGR1 & ADC_CFGR1_DMACFG) && (dma1.CCR & DMA_CCR_CIRC) && dma1.CNDTR == 8);
    adc_probe_start_real();
    for (int i = 0; i < 9; i++)
        probe_buf[i] = i < 4 ? 4095 : 0;
    assert(!adc_probe_end_real());

    railtx_init();
    tim2.CNT = 0;
    sensors_init();
    ctrl_init();
    assert(tim14.ARR == 839 && tim1.PSC == 63 && irq_on[TIM1_CC_IRQn]);

    /* ---- overcurrent ---- */
    volatile uint16_t *vs = &adc_buf[adc_slot[BOARD_RAIL_SENSE_ADC_CH] - 1u];
    *vs = 3000;
    assert(cut_is(0, 0, 0));
    hal_track_power(true);
    assert(track_on && pin_level[BOARD_TRACK_POWER] && irq_on[ADC1_IRQn] && !primask);
    adc1.ISR = ADC_ISR_AWD3; ADC1_IRQHandler(); track_tick();      /* over the limit during inrush: kept */
    assert(track_on && !hal_track_fault());
    adc1.ISR = ADC_ISR_AWD2; ADC1_IRQHandler(); track_tick();      /* a capacitor's recharge spike over the hard */
    adc1.ISR = ADC_ISR_AWD2; ADC1_IRQHandler(); track_tick();      /* limit, straddling two 1 ms ticks, then */
    track_tick();                                                  /* normal: kept */
    assert(track_on && !hal_track_fault());
    for (int i = 0; i < BOARD_TRACK_HARD_MS; i++) {                /* hard limit held: cut even during inrush */
        assert(track_on);
        adc_buf[0] = (uint16_t)(3500 - i);                         /* the record keeps the highest sample... */
        adc1.ISR = ADC_ISR_AWD2; ADC1_IRQHandler(); track_tick();
    }
    assert(!track_on && hal_track_fault() && !irq_on[ADC1_IRQn] && !pin_level[BOARD_RAIL_DATA]);
    hal_track_power(true);                                         /* refused while latched */
    assert(!track_on && !pin_level[BOARD_TRACK_POWER]);
    hal_track_fault_clear();                                       /* clearing does not re-power */
    assert(!hal_track_fault() && !track_on && cut_is(2, 3500, 0));
    adc_buf[0] = 1000;
    for (int i = 0; i < 6740; i++) track_tick();
    assert(cut_is(2, 3500, 674));                                  /* ...and the time until the power is back */
    hal_track_power(true);
    for (int i = 0; i < BOARD_TRACK_INRUSH_MS; i++) track_tick();
    adc_buf[0] = 4000;
    for (int i = 0; i < BOARD_TRACK_TRIP_MS - 1; i++) {            /* after the blanking: a spike shorter than */
        adc1.ISR = ADC_ISR_AWD3; ADC1_IRQHandler(); track_tick();  /* BOARD_TRACK_TRIP_MS is kept... */
    }
    adc_buf[0] = 1000;
    track_tick();
    assert(track_on && !hal_track_fault() && cut_is(2, 3500, 674));
    for (int i = 0; i < BOARD_TRACK_TRIP_MS; i++) {                /* ...held that long, the normal limit cuts */
        assert(track_on);
        adc_buf[0] = i == 2 ? 2700 : 2600;
        adc1.ISR = ADC_ISR_AWD3; ADC1_IRQHandler();
        adc_buf[0] = 1000;
        track_tick();
    }
    assert(!track_on && hal_track_fault() && cut_is(1, 2700, 0));  /* the spike before is not the load */
    hal_track_fault_clear();
    track_armed = false;                                           /* shunt not mapped / not calibrated */
    hal_track_power(true);
    assert(!track_on && !hal_track_fault() && !pin_level[BOARD_TRACK_POWER] && !pin_level[BOARD_RAIL_DATA]);
    track_armed = true;

    /* rail voltage collapse: under half its average 10 ms in a row (not during the inrush) */
    uint16_t raw[2];
    for (int i = 0; i < 200; i++) track_tick();                     /* average settles while off */
    hal_track_senses(raw);
    assert(raw[0] == adc_buf[0] && raw[1] == 3000);
    hal_track_power(true);
    *vs = 100;
    for (int i = 0; i < BOARD_TRACK_INRUSH_MS; i++) track_tick();  /* blanked */
    *vs = 3000;
    for (int i = 0; i < 50; i++) track_tick();
    for (int n = 0; n < 200; n++) {                                /* deliberate cuts: 3 low ms in 8 */
        *vs = n % 8 < 3 ? 100 : 3000;
        track_tick();
    }
    for (int i = 0; i < BOARD_TRACK_COLLAPSE_MS - 1; i++) {        /* longest low run, then powered */
        *vs = 100;
        track_tick();
    }
    *vs = 3000;
    track_tick();
    assert(track_on && !hal_track_fault());
    for (int i = 0; i < 200; i++) track_tick();
    *vs = 1400;                                                    /* just under half */
    for (int i = 0; i < BOARD_TRACK_COLLAPSE_MS - 1; i++) track_tick();
    assert(track_on);
    adc_buf[0] = 1900;
    track_tick();
    assert(!track_on && hal_track_fault() && !pin_level[BOARD_TRACK_POWER] && cut_is(3, 1900, 0));
    for (int i = 0; i < 50000; i++) track_tick();
    assert(cut_is(3, 1900, 0xFFF));                                /* 41 s and more */
    adc_buf[0] = 1000;
    hal_track_fault_clear();
    *vs = 0;                                                       /* sense after the switch: ~0 while off */
    for (int i = 0; i < 200; i++) track_tick();
    for (int round = 0; round < 2; round++) {                      /* power into a short, twice */
        hal_track_power(true);
        *vs = 50;
        for (int i = 0; i < BOARD_TRACK_INRUSH_MS + BOARD_TRACK_COLLAPSE_MS - 1; i++) track_tick();
        assert(track_on);
        track_tick();
        assert(!track_on && hal_track_fault());                    /* under the floor: no average needed */
        hal_track_fault_clear();
    }
    *vs = 3000;
    for (int i = 0; i < 200; i++) track_tick();
    hal_track_power(true);
    assert(track_on && pin_level[BOARD_RAIL_DATA] == BOARD_RAIL_IDLE_HIGH);

    /* ---- rails: nothing loaded at boot -> powered, looking every 100 us; then a 9-bit word ---- */
    uint8_t id;
    uint32_t ms;
    n_edges = 0;
    run_to(5000);
    assert(n_edges == 0 && !hal_rail_sent(&id, &ms));
    load(0x165, 9, 0, 6600, 0);                                    /* looked at 5100: start edge 5200 */
    uint32_t T0 = run_to_sent(&id);
    assert(id == 0 && T0 == 5200 + 50 + 101 * 9);
    check_word(0, 5200, 0x165, 9);

    /* V339 cycle PRG PG ACT CAR0 CAR4 CAR1 CAR5 CAR2 ACT CAR3: per-word gaps, 75 099 us */
    static const uint8_t cyc_id[11] = { 6, 7, 9, 0, 4, 1, 5, 2, 8, 3, 6 };
    static const uint8_t cyc_n[11] = { 12, 9, 7, 9, 9, 9, 9, 9, 7, 9, 12 };
    static const uint16_t cyc_gap[11] = { 6300, 6600, 6800, 6600, 6600, 6600, 6600, 6600, 6800, 6600, 6300 };
    static const uint16_t cyc_bits[11] = { 0x0F0F, 0x1AB, 0x55, 0x1FF, 0x000, 0x0AA, 0x155, 0x101, 0x7F, 0x0F0, 0x0123 };
    uint32_t start[11];
    uint16_t prev_gap = 6600;
    for (int i = 0; i < 11; i++) {
        load(cyc_bits[i], cyc_n[i], cyc_id[i], cyc_gap[i], 0);
        start[i] = T0 + prev_gap - 49u;
        int e = n_edges;
        T0 = run_to_sent(&id);
        assert(id == cyc_id[i] && T0 == start[i] + 50u + 101u * cyc_n[i]);
        check_word(e, start[i], cyc_bits[i], cyc_n[i]);
        if (i)
            assert(start[i] - start[i - 1] == prev_gap + 1u + 101u * cyc_n[i - 1]);
        prev_gap = cyc_gap[i];
    }
    assert(start[1] - start[0] == 7513 && start[2] - start[1] == 7510 && start[3] - start[2] == 7508);
    assert(start[10] - start[0] == 75099);
    assert(burst_on);                                              /* gap after CAR3 */
    burst_run(false);

    /* nothing loaded at the gap end (6300 after PRG): powered, looked at again every 100 us */
    int e0 = n_edges;
    uint32_t Tp = T0;
    run_to(Tp + 6300 + 400);
    assert(n_edges == e0);
    load(0x0F, 9, 1, 6600, 0);                                     /* looks at Tp+6151, 6251 ... 6751 */
    T0 = run_to_sent(&id);
    assert(id == 1 && edge_t[e0] == Tp + 6851);
    check_word(e0, Tp + 6851, 0x0F, 9);

    /* track off: pin unpowered, no edges, words still reported */
    hal_track_power(false);
    assert(pin_level[BOARD_RAIL_DATA] == !BOARD_RAIL_IDLE_HIGH);
    e0 = n_edges;
    load(0x1FF, 9, 2, 6600, 1);
    T0 = run_to_sent(&id);
    assert(id == 2 && n_edges == e0 && n_probes == 0);
    run_to(T0 + 3000);
    assert(n_probes == 0);                                         /* no back channel while off */
    hal_track_power(true);
    assert(pin_level[BOARD_RAIL_DATA] == BOARD_RAIL_IDLE_HIGH);

    /* ---- back channel ---- */
    struct { uint8_t listen, n; uint8_t script[16]; uint8_t probes; uint8_t js[16]; bool reply; uint16_t bits; } bc[] = {
        { 1, 1, { 0 }, 1, { 0 }, false, 0 },                                         /* no start bit */
        { 1, 7, { 1, 1, 0, 1, 0, 0, 1 }, 7, { 0, 1, 2, 3, 4, 5, 14 }, true, 0x2005 }, /* short frame */
        { 1, 6, { 1, 0, 0, 0, 0, 0 }, 6, { 0, 1, 2, 3, 4, 5 }, false, 0 },           /* bits 0-4 zero */
        { 2, 15, { 1, 1, 0, 1, 0, 1, 1, 0, 0, 1, 0, 1, 0, 1, 1 }, 15,
          { 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14 }, true, 0x3535 },      /* timed frame */
        { 2, 15, { 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0 }, 15,
          { 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14 }, false, 0 },          /* bit 13 = 0 */
    };
    for (unsigned c = 0; c < sizeof bc / sizeof bc[0]; c++) {
        load(0x2A, 9, 4, 6600, bc[c].listen);
        T0 = run_to_sent(&id);
        memcpy(probe_script, bc[c].script, 16);
        n_script = bc[c].n;
        i_script = 0;
        n_probes = 0;
        e0 = n_edges;
        run_to(T0 + 6400);
        assert(n_probes == bc[c].probes);
        for (int j = 0; j < n_probes; j++) {
            uint32_t at = T0 + 2369u + 256u * bc[c].js[j];
            assert(probe_at[j] == at && probe_lv[j] == !BOARD_RAIL_IDLE_HIGH);   /* rail released */
            assert(edge_t[e0 + 2 * j] == at && edge_t[e0 + 2 * j + 1] == at + 40);
        }
        assert(n_edges == e0 + 2 * n_probes);
        uint16_t bits;
        if (bc[c].reply)
            assert(hal_rail_reply(&id, &bits) && id == 4 && bits == bc[c].bits);
        assert(!hal_rail_reply(&id, &bits));
    }

    /* hal_rail_sent never drops silently: full queue -> newest slot = latest word, counted */
    for (int i = 0; i < 5; i++) {
        load(0x1, 9, (uint8_t)(10 + i), 6600, 0);
        run_to(now_us + 7600);
    }
    uint8_t ids[4], k = 0;
    while (hal_rail_sent(&id, &ms))
        ids[k++] = id;
    assert(k == 3 && ids[0] == 10 && ids[1] == 11 && ids[2] == 14 && rail_sent_overflow == 2);

    /* ---- sync burst presence filter: 3 bursts with an edge to set, 3 without to clear ---- */
    for (int i = 0; i < 3; i++) {
        assert(hal_receivers_present() == 0);
        burst_run(true);
    }
    assert(hal_receivers_present() == 1);
    for (int i = 0; i < 2; i++) {
        burst_run(false);
        assert(hal_receivers_present() == 1);
    }
    burst_run(false);
    assert(hal_receivers_present() == 0);

    /* ---- receiver words: 8 bits a1 a0 G3 G2 G1 G0 SW a2, 7 bits without a2 ---- */
    uint8_t thr;
    bool lane;
    static const uint8_t w8[8] = { 0, 1, 1, 0, 0, 1, 1, 1 };       /* address 5, throttle 9, pressed */
    uint32_t t = rx_send(0, w8, 8, 100000);
    assert(hal_receiver_take(5, &thr, &lane) && thr == 9 && lane && !hal_receiver_take(5, &thr, &lane));
    static const uint8_t w7[7] = { 1, 0, 0, 0, 1, 1, 0 };          /* address 2, throttle 3, released */
    t = rx_send(1, w7, 7, t + 2000);
    assert(hal_receiver_take(2, &thr, &lane) && thr == 3 && !lane);
    /* the other line is ignored while a word comes in */
    rx_at(0, 0, t + 1000);
    rx_at(1, 0, t + 1100);
    rx_at(1, 1, t + 1300);
    rx_at(0, 1, t + 1500);
    for (int i = 0; i < 8; i++) {
        uint32_t mid = t + 2500 + 500u * (uint32_t)i;
        if (pin_level[BOARD_CTRL_DATA_A] == w8[i])
            rx_at(0, !w8[i], mid - 250);
        rx_at(0, w8[i], mid);
        rx_at(1, i & 1, mid + 100);
    }
    rx_at(0, 1, t + 7000);
    rx_at(0, 1, t + 8000);
    assert(hal_receiver_take(5, &thr, &lane) && thr == 9 && !hal_receiver_take(2, &thr, &lane));
    /* start low longer than 1000 us: dropped */
    rx_at(0, 0, t + 10000);
    rx_at(0, 1, t + 11100);
    rx_at(0, 1, t + 14000);
    for (uint8_t a = 0; a < 8; a++)
        assert(!hal_receiver_take(a, &thr, &lane));

    /* ---- lap sensor ---- */
    sensor_event_t ev_;
    uint32_t sa = 1u << (BOARD_SENSOR_A & 15), sb = 1u << (BOARD_SENSOR_B & 15);
    now_us = 2000000;
    sensors_edges(sa, 2000000);
    sensors_edges(sa, 2000192);
    assert(!hal_sensor_event(&ev_));
    sensors_edges(sa, 2000384);                                    /* 2 equal periods of 192 us */
    assert(hal_sensor_event(&ev_) && ev_.address == 2 && ev_.input == 0 && ev_.ms == 2000);
    for (uint32_t i = 1; i <= 20; i++)
        sensors_edges(sa, 2000384 + 192 * i);                      /* parked over the sensor: locked */
    pin_level[BOARD_SENSOR_A] = 1;                                 /* line not at idle: stays locked */
    for (int i = 0; i < 10; i++) sensors_tick();
    pin_level[BOARD_SENSOR_A] = 0;
    for (int i = 0; i < 4; i++) sensors_tick();
    sensors_edges(sa, 2100000);                                    /* an edge: 5 more quiet ms needed */
    for (int i = 0; i < 5; i++) sensors_tick();
    assert(sens[0].locked);
    sensors_tick();
    assert(!sens[0].locked && !hal_sensor_event(&ev_));
    /* bins: 64d - 32 .. 64d + 31 -> address d - 1; d = 9 and d = 0 are no car */
    static const struct { uint32_t p; int a; } bins[] = {
        { 160, 2 }, { 223, 2 }, { 224, 3 }, { 32, 0 }, { 31, -1 }, { 543, 7 }, { 544, -1 }, { 576, -1 }, { 287, 3 }, { 288, 4 } };
    uint32_t tb = 3000000;
    for (unsigned i = 0; i < sizeof bins / sizeof bins[0]; i++) {
        tb += 100000;
        for (int j = 0; j < 3; j++)
            sensors_edges(sb, tb += bins[i].p);
        if (bins[i].a < 0) {
            assert(!hal_sensor_event(&ev_));
        } else {
            assert(hal_sensor_event(&ev_) && ev_.address == bins[i].a && ev_.input == 1);
            for (int j = 0; j < 5; j++) sensors_tick();
        }
    }
    /* unequal periods: no detection until two in a row agree */
    sensors_edges(sb, tb += 100000);
    sensors_edges(sb, tb += 128);
    sensors_edges(sb, tb += 192);
    sensors_edges(sb, tb += 128);
    assert(!hal_sensor_event(&ev_));
    sensors_edges(sb, tb += 128);
    assert(hal_sensor_event(&ev_) && ev_.address == 1);

    /* ---- the light of the last passage (hal_sensor_light), any car: the first period is not measured ---- */
    pin_level[BOARD_SENSOR_A] = pin_level[BOARD_SENSOR_B] = BOARD_SENSOR_EDGE_FALLING;
    static const uint16_t slow[13] = { 230, 256, 255, 262, 256, 512, 250, 257, 256, 270, 240, 256, 256 };
    uint16_t lit[5];
    uint32_t tl = lap_tick(now_us + 5000000);
    tl = lap_pass(0, tl, slow, 13);
    lap_tick(tl + 7000);
    hal_sensor_light(lit);                                         /* measured: 256 255 262 256 (512) 250 257 256 */
    assert(lit[0] == 3 && lit[1] == 13 && lit[2] == 256 && lit[3] == 262 && lit[4] == 250);
    while (hal_sensor_event(&ev_)) {}

    /* ---- eight driven cars: addresses 4 and 5 named by the middle period ---- */
    hal_sensor_eight(true);
    for (int c = 0; c < 4; c++)
        for (int down = 0; down < 2; down++)
            for (int n = 2; n < 14; n++) {                         /* 2 periods: the second one alone decides */
                uint16_t p[14];
                for (int i = 0; i < n; i++)
                    p[i] = (uint16_t)((down ? 384 : 320) - 8 * c);
                p[0] = (uint16_t)(p[0] - (n & 1 ? 150 : c < 3 ? 6 : 0));      /* came into view lit: cut short */
                if (n > 4)
                    p[3] += 7, p[4] -= 7;                          /* an edge timed late */
                tl = lap_tick(tl + 20000 + 377u * (uint32_t)n);
                uint32_t seen = tl + p[0] + p[1] + (n & 1 ? p[2] : 0);
                uint32_t gone = lap_pass(1, tl, p, n);
                sensors_tick();
                assert(n > 8 ? lap_is(4 + c, 1, seen / 1000) : lap_is(-1, 1, 0));     /* named while still there */
                lap_tick(gone + 7000);
                assert(n > 8 ? lap_is(-1, 1, 0) : lap_is(4 + c, 1, seen / 1000));     /* or once the light is gone */
                hal_sensor_light(lit);
                assert(lit[0] == 12 + down && lit[1] == n);
            }
    static const uint16_t grows[2][9] = {                          /* car 8's light, short while it grows: not car 4's, */
        { 90, 285, 287, 291, 294, 296, 296, 296, 296 }, { 120, 349, 351, 355, 358, 360, 360, 360, 360 } };   /* nor car 5's */
    for (int i = 0; i < 2; i++) {
        tl = lap_pass(0, lap_tick(tl + 20000), grows[i], 9);
        lap_tick(tl + 7000);
        assert(hal_sensor_event(&ev_) && ev_.address == 7 && lap_is(-1, 0, 0));
    }
    static const uint16_t others[5][3] = { { 448, 448, 448 }, { 512, 512, 512 }, { 64, 64, 64 }, { 256, 256, 256 },
                                           { 269, 279, 269 } };    /* car 4 with a slow clock */
    for (int i = 0; i < 5; i++) {                                  /* a ghost and a pace car: nobody; cars 1-4: at once */
        tl = lap_pass(0, lap_tick(tl + 20000), others[i], 3);
        assert(i < 2 ? lap_is(-1, 0, 0) : lap_is(i == 2 ? 0 : 3, 0, (tl - others[i][2]) / 1000));
        lap_tick(tl + 7000);
        assert(lap_is(-1, 0, 0));
    }
    /* the tick names a car of input A while the edge that detects one on B comes, at any place: both events */
    for (int at = 0; at < 6; at++) {
        static const uint16_t ours[3] = { 304, 304, 304 };
        tl = lap_pass(0, lap_tick(tl + 20000), ours, 3);
        uint32_t end = (tl / 1000 + 6) * 1000;
        lap_tick(end - 300);
        sensors_edges(sb, end - 256);
        sensors_edges(sb, end - 128);
        irq = lap_edge_b, irq_at = at, lap_b = end;
        lap_tick(end);
        if (irq)                                                   /* fewer places than that: right after the tick */
            irq = NULL, lap_edge_b();
        int got = 0;
        while (hal_sensor_event(&ev_))
            got |= ev_.input == 0 && ev_.address == 6 ? 1 : ev_.input == 1 && ev_.address == 1 ? 2 : 4;
        assert(got == 3);
        tl = lap_tick(end + 7000);
    }
    hal_sensor_eight(false);
    static const uint16_t ghost[2] = { 448, 448 };
    tl = lap_pass(0, lap_tick(tl + 20000), ghost, 2);
    assert(lap_is(6, 0, tl / 1000));
    lap_tick(tl + 7000);

    /* ---- settings log ---- */
    uint8_t sbuf[SETTINGS_SIZE], rbuf[SETTINGS_SIZE];
    memset(fpage, 0xFF, sizeof fpage);
    assert(!hal_settings_read(rbuf));
    for (unsigned i = 0; i < SETTINGS_SIZE; i++) sbuf[i] = (uint8_t)i;
    hal_settings_write(sbuf);
    assert(hal_settings_read(rbuf) && !memcmp(rbuf, sbuf, SETTINGS_SIZE) && f_programs == 3);
    hal_settings_write(sbuf);                                      /* unchanged: nothing written */
    assert(f_programs == 3);
    sbuf[0] = 99;
    hal_settings_write(sbuf);
    assert(hal_settings_read(rbuf) && rbuf[0] == 99 && f_programs == 6);
    fpage[24 + 3] ^= 1;                                            /* latest slot corrupt: previous one */
    assert(hal_settings_read(rbuf) && rbuf[0] == 0);
    sbuf[0] = 7;
    hal_settings_write(sbuf);                                      /* appended after the bad slot */
    assert(hal_settings_read(rbuf) && rbuf[0] == 7 && fpage[48] == 7);
    fpoison[48 / 8] = true;                                        /* ECC error on the latest */
    assert(hal_settings_read(rbuf) && rbuf[0] == 0);
    fpoison[48 / 8] = false;
    for (int i = 0; f_erases == 0; i++) {                          /* fill the page: erased once */
        sbuf[1] = (uint8_t)i;
        hal_settings_write(sbuf);
        assert(hal_settings_read(rbuf) && rbuf[1] == (uint8_t)i);
    }
    assert(f_erases == 1 && fpage[24] == 0xFF && (tim1.DIER & TIM_DIER_CC1IE) && ev == EV_CHECK);
    run_to(now_us + 1000);                                         /* rail timing resumed */

    /* ---- throttle law (V339 on 12 bits) and wired sockets ---- */
    assert(ctrl_throttle(0) == 0 && ctrl_throttle(120) == 0 && ctrl_throttle(183) == 0);
    assert(ctrl_throttle(184) == 1 && ctrl_throttle(120 + 64 * 15) == 15 && ctrl_throttle(4095) == 15);
    controller_input_t c[6];
    adc_buf[1] = 184 + 64 * 7;                                     /* channel 1 = socket 0 */
    pin_level[BOARD_PIN(B, 4)] = 0;
    pin_level[BOARD_PIN(B, 5)] = 1;
    hal_controllers_read(c);
    assert(c[0].throttle == 8 && c[0].lane && !c[0].present && !c[1].lane);

    /* ---- PC UNIT receive (BOARD_UART_RX_TIMER): USART2 sends, TIM3 captures both edges ---- */
    pin_level[BOARD_UART_RX] = 1;                                  /* idle */
    uart_init();
    assert((usart2.CR1 & USART_CR1_TE) && !(usart2.CR1 & USART_CR1_RE) && irq_on[TIM3_IRQn] && tim3.PSC == 63);
    assert((tim3.CCER & (TIM_CCER_CC1P | TIM_CCER_CC1NP | TIM_CCER_CC1E)) == (TIM_CCER_CC1P | TIM_CCER_CC1NP | TIM_CCER_CC1E));
    char got[64];
    const uint32_t BT = 52083;                                     /* ns per bit at 19200 */
    static const uint8_t pattern[6] = { 0x00, 0xFF, 0x55, 0xAA, 0x01, 0x80 };
    uint32_t tr = 1000;
    for (int i = 0; i < 6; i++) {                                  /* bit timing, one byte at a time */
        tr = pc_frame(pattern[i], 1, tr, BT);
        pc_tick(tr - 1);
        assert(pc_read(got) == 0);                                 /* stop bit not over yet */
        pc_tick(tr + 1);
        assert(pc_read(got) == 1 && (uint8_t)got[0] == pattern[i]);
        tr += 3000;
    }
    /* a full RaceLab command ("GB" + checksum, framed as SerialConnection.send writes it), back to back
     * (no idle between frames) at -3 %, nominal and +3 % baud; its last byte needs the tick */
    static const uint32_t bts[3] = { BT * 97 / 100, BT, BT * 103 / 100 };
    for (int i = 0; i < 3; i++) {
        tr = pc_send("\"GB2$", tr, bts[i], 0);
        assert(pc_read(got) == 4 && !strcmp(got, "\"GB2"));
        pc_tick(tr + 200);
        assert(pc_read(got) == 1 && got[0] == '$');
        tr += 5000;
    }
    tr = pc_send("?x", 65500, BT, 50);                             /* across the 16-bit wrap of TIM3 */
    pc_tick(tr + 600);
    assert(pc_read(got) == 2 && !strcmp(got, "?x"));
    uint16_t errs = rxt.errors;
    tr = pc_frame(0x00, 0, tr + 2000, BT);                         /* stop bit low: dropped */
    tr = pc_frame('A', 1, tr + 1000, BT);
    pc_tick(tr + 600);
    assert(pc_read(got) == 1 && got[0] == 'A' && rxt.errors == errs + 1);
    pc_edge(tr + 2000, 0);                                         /* 10 us glitch: no start bit */
    pc_edge(tr + 2010, 1);
    tr = pc_frame('B', 1, tr + 2100, BT);
    pc_tick(tr + 600);
    assert(pc_read(got) == 1 && got[0] == 'B' && rxt.errors == errs + 2);
    pc_edge(tr + 2000, 0);                                         /* start bit, then an overrun */
    tim3.SR = TIM_SR_CC1OF;
    pc_edge(tr + 2000 + 3 * 52, 1);
    tr = pc_frame('C', 1, tr + 3000, BT);
    tim3.SR = TIM_SR_CC1IF;                                        /* an edge waits for its ISR: no timeout */
    pc_tick(tr + 600);
    tim3.SR = 0;
    assert(pc_read(got) == 0);
    pc_tick(tr + 601);
    assert(pc_read(got) == 1 && got[0] == 'C' && rxt.errors == errs + 3);

    puts("drivers host check: ok");
    return 0;
}
