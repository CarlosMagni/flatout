/* Host test of the pin finder (make pinfinder-test): the real core.c on fake GPIO ports at their
 * RM0444 reset values. Expectations are written as pin names, not taken from pinfinder.h's masks.
 * Built twice: default, then -DPF_UART -DPF_PANEL_PULLUPS -DPF_SENSOR_PULLUPS. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "pinfinder.h"

static GPIO_TypeDef port[PF_PORTS];
static GPIO_TypeDef *const gpio[PF_PORTS] = { &port[0], &port[1], &port[2], &port[3], &port[4] };

/* " B13 " in " B0 B9 B13 " */
static int in(const char *list, int p, int n)
{
    char name[8], padded[512];
    snprintf(name, sizeof name, " %c%d ", PF_PORT_NAMES[p], n);
    snprintf(padded, sizeof padded, " %s ", list);
    return strstr(padded, name) != NULL;
}

#define OUTPUTS "B0 B9 B13 B14"
#define ANALOG "B2 B10 B11 B12"
#define NOT_BONDED "C0 C1 C2 C3 C4 C5 C8 C9 C10 C11 C12 D4 D5 D6 D7 D8 D9 D10 D11 D12 D13 D14 D15 " \
    "F3 F4 F5 F6 F7 F8 F9 F10 F11 F12 F13 F14 F15"
#ifdef PF_UART
#define UART "A2"
#else
#define UART ""
#endif
#ifdef PF_PANEL_PULLUPS
#define PANEL "A12 A15 B3 B4 B5 B6 D2 D3"
#else
#define PANEL ""
#endif
#ifdef PF_SENSOR_PULLUPS
#define SENSOR "D0 D1"
#else
#define SENSOR ""
#endif

static void check_pins(void)
{
    for (int p = 0; p < PF_PORTS; p++) {
        port[p].MODER = p == 0 ? 0xEBFFFFFFu : 0xFFFFFFFFu;   /* reset: analog, PA13/PA14 AF */
        port[p].PUPDR = p == 0 ? 0x24000000u : 0;             /* reset: PA13 pull-up, PA14 pull-down */
    }
    pf_pins_init(gpio);

    int outputs = 0;
    for (int p = 0; p < PF_PORTS; p++)
        for (int n = 0; n < 16; n++) {
            uint32_t mode = port[p].MODER >> 2 * n & 3u, pull = port[p].PUPDR >> 2 * n & 3u;
            uint32_t want_mode = 0, want_pull = 0;
            if (in("A13", p, n))
                want_mode = 2, want_pull = 1;                 /* untouched */
            else if (in("A14", p, n))
                want_mode = 2, want_pull = 2;
            else if (in("F2 " NOT_BONDED " " ANALOG, p, n))
                want_mode = 3;
            else if (in(OUTPUTS, p, n))
                want_mode = 1;
            else if (in(UART, p, n))
                want_mode = 2;
            else if (in(PANEL " " SENSOR, p, n))
                want_pull = 1;
            if (mode != want_mode || pull != want_pull) {
                printf("P%c%d: mode %u pull %u, want %u %u\n", PF_PORT_NAMES[p], n, mode, pull, want_mode, want_pull);
                assert(0);
            }
            outputs += mode == 1;
        }
    assert(outputs == 4);
    assert(port[1].BSRR == 0x4000u && (port[1].OTYPER & 0x4000u) == 0);  /* PB14 panel supply driven high */
    assert(port[1].BRR == 0x2201u && (port[1].OTYPER & 0x2201u) == 0);   /* driven low, push-pull */
#ifdef PF_UART
    assert((port[0].AFR[0] >> 8 & 0xFu) == 1);                       /* PA2 AF1 = USART2_TX */
#else
    assert(port[0].AFR[0] == 0 && port[0].AFR[1] == 0);
#endif
    for (int p = 2; p < PF_PORTS; p++)
        assert(port[p].AFR[0] == 0 && port[p].AFR[1] == 0 && port[p].BRR == 0 && port[p].BSRR == 0);
}

#define EV(port, pin, level) ((uint32_t)(port) | (pin) << 8 | (level) << 16)

static void check_ring(void)
{
    static pf_shared_t s;
    uint32_t idr[PF_PORTS] = { 0, 1u << 4, 0, 0, 0 };          /* PB4 high at rest */
    memset(&s, 0xA5, sizeof s);
    uint32_t chselr = pf_init(&s, idr);
    assert(s.magic == PF_MAGIC && s.version == PF_VERSION && s.size == sizeof s && s.ring_len == PF_RING);
    assert(s.write_index == 0 && s.heartbeat == 0);
#ifdef PF_UART
    assert(s.flags == 1);
#else
    assert(s.flags == 0);
#endif
    for (int p = 0; p < PF_PORTS; p++)
        for (int n = 0; n < 16; n++)
            assert((s.mon[p] >> n & 1u) == !in("A13 A14 F2 " OUTPUTS " " NOT_BONDED " " ANALOG " " UART, p, n));
    /* ADC: channel order, value "none" until the first scan */
    assert(chselr == (1u << 10 | 1u << 11 | 1u << 15 | 1u << 16));
    static const char order[][2] = { {'B', 2}, {'B', 10}, {'B', 11}, {'B', 12} };
    assert(s.adc_count == 4);
    for (int i = 0; i < 4; i++)
        assert(s.adc[i] == (PF_ADC_NONE | (uint32_t)order[i][0] << 16 | (uint32_t)order[i][1] << 24));

    idr[1] = 0;                                                     /* PB4 pressed at 12.345 s */
    pf_sample(&s, idr, 12345);
    assert(s.write_index == 1 && s.ring[0][0] == 12345 && s.ring[0][1] == EV('B', 4, 0));

    idr[0] = 1u << 13;                                              /* SWD */
    idr[1] = 1u << 0 | 1u << 13 | 1u << 2;                          /* outputs, analog PB2 */
    idr[2] = 1u << 0;                                               /* PC0 not bonded */
    idr[4] = 1u << 2;                                               /* PF2 = NRST */
    pf_sample(&s, idr, 12347);
    assert(s.write_index == 1);                                     /* none of them is watched */

    idr[0] |= 1u << 0;                                              /* PA0 and PD1 in the same sample */
    idr[3] = 1u << 1;
    pf_sample(&s, idr, 12349);
    assert(s.write_index == 3 && s.ring[1][1] == EV('A', 0, 1) && s.ring[2][1] == EV('D', 1, 1));
    assert(s.heartbeat == 3 && s.ms == 12349);

    for (uint32_t i = 0; i < 300; i++) {                            /* ring wraps: PB4 toggles */
        idr[1] ^= 1u << 4;
        pf_sample(&s, idr, 20000 + 2 * i);
    }
    assert(s.write_index == 303);
    assert(s.ring[302 % PF_RING][0] == 20598 && s.ring[302 % PF_RING][1] == EV('B', 4, 0));   /* toggle 299 */
    assert(s.ring[175 % PF_RING][0] == 20344 && s.ring[175 % PF_RING][1] == EV('B', 4, 1));   /* oldest kept: 172 */
}

static void check_text(void)
{
    char buf[24];
    uint32_t n = pf_format_event(buf, 12345, EV('B', 4, 0));
    assert(n == 13 && !memcmp(buf, "PB4 0 12345\r\n", n));
    n = pf_format_event(buf, 0, EV('A', 15, 1));
    assert(n == 10 && !memcmp(buf, "PA15 1 0\r\n", n));
    n = pf_format_event(buf, 4294967295u, EV('F', 1, 1));
    assert(n == 18 && !memcmp(buf, "PF1 1 4294967295\r\n", n));
}

int main(void)
{
    check_pins();
    check_ring();
    check_text();
    printf("pinfinder host test OK%s%s%s\n", *UART ? " (UART)" : "", *PANEL ? " (panel pull-ups)" : "",
           *SENSOR ? " (sensor pull-ups)" : "");
    return 0;
}
