/* main.c - pin finder firmware (pinfinder/README.md). Clock: HSI16, the reset clock, never changed
 * (no HSE: X1 is on PC14/PC15 and PF0 is a signal). Every 2 ms: the five IDRs and the ADC pins into
 * the structure at 0x20000000 (pinfinder.ld), read over SWD by tools/pinfinder.py. Beep and both
 * lamps once at boot. No flash write, no option byte, no watchdog, no low-power mode (the SWD reads
 * must keep working while it runs). */
#include "pinfinder.h"

#define HSI_HZ 16000000u                 /* SYSCLK after reset: HSI16, HSIDIV = 1 */
#define TICK_HZ 4000u                    /* SysTick: 250 us */

__attribute__((section(".pf_shared"), used)) pf_shared_t pf;

static GPIO_TypeDef *const gpio[PF_PORTS] = { GPIOA, GPIOB, GPIOC, GPIOD, GPIOF };
static volatile uint32_t ticks;

void SysTick_Handler(void)
{
    ticks++;
}

static void wait_ticks(uint32_t n)
{
    uint32_t t0 = ticks;
    while (ticks - t0 < n) {}
}

static void wait_reg(volatile uint32_t *reg, uint32_t mask, uint32_t want)
{
    for (uint32_t n = 100000; n && (*reg & mask) != want; n--) {}   /* bounded: never hang */
}

static void read_idr(uint32_t idr[PF_PORTS])
{
    for (uint32_t p = 0; p < PF_PORTS; p++)
        idr[p] = gpio[p]->IDR;
}

/* Same sequence as drivers/track.c, polled instead of DMA. */
static void adc_init(uint32_t chselr)
{
    if (!chselr)
        return;
    RCC->APBENR2 |= RCC_APBENR2_ADCEN;
    ADC1->CFGR2 = ADC_CFGR2_CKMODE_0;                   /* PCLK/2 = 8 MHz */
    ADC1->CR = ADC_CR_ADVREGEN;
    wait_ticks(2);                                      /* regulator start-up, > 20 us */
    ADC1->CR = ADC_CR_ADVREGEN | ADC_CR_ADCAL;
    wait_reg(&ADC1->CR, ADC_CR_ADCAL, 0);
    ADC1->CFGR1 = 0;                                    /* 12 bits, one ascending scan per start */
    ADC1->SMPR = 7u;                                    /* SMP1 160.5 cycles = 20 us: 100 k dividers */
    ADC1->ISR = ADC_ISR_CCRDY;
    ADC1->CHSELR = chselr;
    wait_reg(&ADC1->ISR, ADC_ISR_CCRDY, ADC_ISR_CCRDY);
    ADC1->ISR = ADC_ISR_ADRDY;
    ADC1->CR = ADC_CR_ADVREGEN | ADC_CR_ADEN;
    wait_reg(&ADC1->ISR, ADC_ISR_ADRDY, ADC_ISR_ADRDY);
}

static void adc_scan(void)                              /* ~0.2 ms for 8 channels */
{
    if (!pf.adc_count)
        return;
    ADC1->ISR = ADC_ISR_EOC | ADC_ISR_EOS | ADC_ISR_OVR;
    ADC1->CR = ADC_CR_ADVREGEN | ADC_CR_ADSTART;        /* CR bits are set-only: ADEN stays */
    for (uint32_t i = 0; i < pf.adc_count; i++) {
        wait_reg(&ADC1->ISR, ADC_ISR_EOC, ADC_ISR_EOC);
        pf.adc[i] = (pf.adc[i] & 0xFFFF0000u) | (ADC1->DR & 0xFFFFu);   /* reading DR clears EOC */
    }
}

#ifdef PF_UART
/* Second channel: the events as text on PA2, 19200 8N1, one character per call, never waits. */
static uint32_t uart_next, line_len, line_pos;
static char line[24];

static void uart_init(void)
{
    RCC->APBENR1 |= RCC_APBENR1_USART2EN;
    USART2->BRR = HSI_HZ / 19200u;                      /* 833: 19 208 baud */
    USART2->CR1 = USART_CR1_TE | USART_CR1_UE;          /* before PA2 becomes AF: line idles high */
}

static void uart_pump(void)
{
    if (!(USART2->ISR & USART_ISR_TXE_TXFNF))
        return;
    if (line_pos == line_len) {
        uint32_t wi = pf.write_index;
        if (uart_next == wi)
            return;
        if (wi - uart_next > PF_RING)
            uart_next = wi - PF_RING;                   /* fell behind: skip to the oldest kept */
        line_len = pf_format_event(line, pf.ring[uart_next % PF_RING][0], pf.ring[uart_next % PF_RING][1]);
        line_pos = 0;
        uart_next++;
    }
    USART2->TDR = (uint8_t)line[line_pos++];
}
#else
static void uart_init(void) {}
static void uart_pump(void) {}
#endif

/* "It runs": lamp PB13, then lamp PB9, 300 ms each; with -DPF_BEEP first 300 ms of 2 kHz on the
 * speaker (PB0). Silent by default: every flash restarts the board. */
static void boot_feedback(void)
{
    wait_ticks(TICK_HZ / 10u);                          /* let the panel supply (PB14) come up */
#ifdef PF_BEEP
    for (uint32_t t = 0; t < TICK_HZ * 3u / 10u; t++) {
        GPIOB->BSRR = (t & 1u) ? 1u << 16 : 1u;         /* PB0 toggles every 250 us */
        wait_ticks(1);
    }
    GPIOB->BRR = 1u << 0;
#endif
    wait_ticks(TICK_HZ / 5u);
    GPIOB->BSRR = 1u << 13;
    wait_ticks(TICK_HZ * 3u / 10u);
    GPIOB->BRR = 1u << 13;
    wait_ticks(TICK_HZ / 5u);
    GPIOB->BSRR = 1u << 9;
    wait_ticks(TICK_HZ * 3u / 10u);
    GPIOB->BRR = 1u << 9;
}

int main(void)
{
    uint32_t idr[PF_PORTS];
    pf.magic = 0;                                       /* RAM survives a reset: no stale structure */
    RCC->IOPENR |= RCC_IOPENR_GPIOAEN | RCC_IOPENR_GPIOBEN | RCC_IOPENR_GPIOCEN | RCC_IOPENR_GPIODEN
                 | RCC_IOPENR_GPIOFEN;
    SysTick_Config(HSI_HZ / TICK_HZ);
    uart_init();
    pf_pins_init(gpio);
    boot_feedback();
    read_idr(idr);                                      /* levels at rest, after the lamps */
    adc_init(pf_init(&pf, idr));

    uint32_t next = ticks;
    for (;;) {
        next += TICK_HZ / 500u;                         /* 2 ms */
        while ((int32_t)(ticks - next) < 0)
            uart_pump();
        read_idr(idr);
        pf_sample(&pf, idr, ticks / (TICK_HZ / 1000u));
        adc_scan();
    }
}
