/* core.c - pin finder logic with no fixed register address: pin setup through the port pointers
 * it is given, change detection into the RAM ring, UART line text. Host-tested (test_host.c). */
#include <string.h>
#include "pinfinder.h"

static const uint16_t bonded[PF_PORTS] = PF_BONDED, analog[PF_PORTS] = PF_ANALOG,
                      pullup[PF_PORTS] = PF_PULLUP, taken[PF_PORTS] = PF_TAKEN;

/* ADC-capable pins in channel order, the order of a scan (DS12992 section 3.14) */
static const struct { char port; uint8_t pin, ch; } adc_pins[] = {
    {'A', 0, 0}, {'A', 1, 1}, {'A', 2, 2}, {'A', 3, 3}, {'A', 4, 4}, {'A', 5, 5}, {'A', 6, 6},
    {'A', 7, 7}, {'B', 1, 9}, {'B', 2, 10}, {'B', 10, 11}, {'B', 11, 15}, {'B', 12, 16},
};

static void set2(volatile uint32_t *reg, uint32_t n, uint32_t v)
{
    *reg = (*reg & ~(3u << 2u * n)) | v << 2u * n;
}

/* Pins not named here (PA13/PA14, PF2, unbonded) keep their reset configuration. */
void pf_pins_init(GPIO_TypeDef *const gpio[PF_PORTS])
{
    for (uint32_t p = 0; p < PF_PORTS; p++) {
        GPIO_TypeDef *g = gpio[p];
        uint32_t watch = bonded[p] & ~taken[p];
        for (uint32_t n = 0; n < 16; n++) {
            if (analog[p] >> n & 1u) {
                set2(&g->PUPDR, n, 0);
                set2(&g->MODER, n, 3);               /* analog */
            } else if (watch >> n & 1u) {
                set2(&g->PUPDR, n, pullup[p] >> n & 1u);  /* 01 = pull-up, 00 = none */
                set2(&g->MODER, n, 0);               /* input */
            }
        }
    }
    GPIO_TypeDef *b = gpio[1];
    b->BRR = PF_OUT_B;                               /* low = transistors off, before they drive */
    b->OTYPER &= ~PF_OUT_B;
    for (uint32_t n = 0; n < 16; n++)
        if (PF_OUT_B >> n & 1u) {
            set2(&b->PUPDR, n, 0);
            set2(&b->MODER, n, 1);                   /* output, push-pull, low speed */
        }
    b->BSRR = PF_PWR_B;                              /* front-panel supply on, before it drives */
    b->OTYPER &= ~PF_PWR_B;
    set2(&b->PUPDR, 14, 0);
    set2(&b->MODER, 14, 1);
#ifdef PF_UART
    GPIO_TypeDef *a = gpio[0];
    a->AFR[0] = (a->AFR[0] & ~(0xFu << 8)) | 1u << 8;   /* PA2 AF1 = USART2_TX */
    set2(&a->PUPDR, 2, 0);
    set2(&a->MODER, 2, 2);
#endif
}

uint32_t pf_init(pf_shared_t *s, const uint32_t idr[PF_PORTS])
{
    uint32_t chselr = 0, n = 0;
    s->magic = 0;
    memset((void *)s, 0, sizeof *s);
    s->version = PF_VERSION;
    s->size = sizeof *s;
    s->ring_len = PF_RING;
#ifdef PF_UART
    s->flags = 1;
#endif
    for (uint32_t p = 0; p < PF_PORTS; p++) {
        s->mon[p] = bonded[p] & ~taken[p];
        s->pullup[p] = pullup[p];
        s->idr[p] = idr[p] & 0xFFFFu;
    }
    for (uint32_t i = 0; i < sizeof adc_pins / sizeof adc_pins[0]; i++)
        if (analog[adc_pins[i].port - 'A'] >> adc_pins[i].pin & 1u) {
            s->adc[n++] = PF_ADC_NONE | (uint32_t)adc_pins[i].port << 16 | (uint32_t)adc_pins[i].pin << 24;
            chselr |= 1u << adc_pins[i].ch;
        }
    s->adc_count = n;
    s->magic = PF_MAGIC;                             /* last: the host trusts nothing before it */
    return chselr;
}

static void push(pf_shared_t *s, uint32_t ms, uint32_t what)
{
    uint32_t i = s->write_index;
    s->ring[i % PF_RING][0] = ms;
    s->ring[i % PF_RING][1] = what;
    s->write_index = i + 1;                          /* after the entry: never read half-written */
}

void pf_sample(pf_shared_t *s, const uint32_t idr[PF_PORTS], uint32_t ms)
{
    for (uint32_t p = 0; p < PF_PORTS; p++) {
        uint32_t now = idr[p] & 0xFFFFu, diff = (now ^ s->idr[p]) & s->mon[p];
        s->idr[p] = now;
        for (uint32_t n = 0; diff; n++, diff >>= 1)
            if (diff & 1u)
                push(s, ms, (uint32_t)PF_PORT_NAMES[p] | n << 8 | (now >> n & 1u) << 16);
    }
    s->ms = ms;
    s->heartbeat++;
}

uint32_t pf_format_event(char *buf, uint32_t ms, uint32_t what)
{
    char *b = buf, digits[10];
    uint32_t pin = what >> 8 & 0xFFu, k = 0;
    *b++ = 'P';
    *b++ = (char)(what & 0xFFu);
    if (pin >= 10)
        *b++ = '1';
    *b++ = (char)('0' + pin % 10);
    *b++ = ' ';
    *b++ = (char)('0' + (what >> 16 & 1u));
    *b++ = ' ';
    do
        digits[k++] = (char)('0' + ms % 10);
    while (ms /= 10);
    while (k)
        *b++ = digits[--k];
    *b++ = '\r';
    *b++ = '\n';
    return (uint32_t)(b - buf);
}
