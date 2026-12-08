/* cu_emu.c — the stock V339 Control Unit firmware in simavr (ATmega16 at 8 MHz).
 *
 *   cu_emu IMAGE.bin        commands on stdin, one JSON object per line on stdout
 *
 * The clock is 8 MHz: UBRR 25 gives the 19200 baud of the serial port, Timer2 at clk/32
 * reloaded +6 ticks the 1 ms CU clock, Timer1 at clk/8 gives the 101 µs rail bit
 * (OCR1A = 100) and the ~6.6 ms gap between words (slot period 6600).
 *
 * Neutral inputs (nothing the firmware waits on is missing):
 *   buttons released: PC4-6, PB0 high; controller lane buttons released: PB4-7 high;
 *   controllers at rest: ADC0-3 = 0 V; no Wireless/pulse controller: INT0 (PD2) and INT2
 *   (PB2) idle high; no lap sensor: ICP1 (PD6) and INT1 (PD3) low; PB1 low (no lap counter
 *   adapter: the '?' mode bit 8 stays clear);
 *   track power OK: adc_sample_channels() wants ADC7 >= 100 and ADC6 <= ADC7 + 70 while
 *   the rail output drives (2.5 V both), and rail_reply_bit_read() samples ADC7 with the
 *   output off (COM1B = 00): 0 V there, so no accessory answers.
 *
 * Commands:
 *   run <us> [reply]   run <us> µs of emulated time; with "reply", stop as soon as the CU
 *                      has sent a '$' or '#' (end of an answer). Then {"sync":t}
 *   send <hex>         queue bytes for the CU's serial input, paced at 19200 baud 8N1
 *   adc <ch> <mV>      voltage on ADC channel 0..5 (0..3: the wired controllers)
 *   pin <port><bit> <0|1>   drive an input pin, e.g. "pin B4 0" (lane button of slot 0)
 *   mem <addr> <n>     n bytes of SRAM at data address addr (hex): {"mem":"<hex>"}
 *   edges <0|1>        also print every edge of the rail output
 *   quit
 * Output, t = emulated µs since reset:
 *   {"t":..,"bits":n,"raw":w}  a rail word: n data bits after the start bit, w = the bits in
 *                              wire order (first bit = bit 0), i.e. the firmware's word
 *                              (slot +14) as rail_tx_shift_isr shifts it out LSB first;
 *                              9-bit words also give "addr","thr","sw","ta"
 *   {"t":..,"tx":b}            a byte the CU writes to its serial port
 *   {"t":..,"edge":l}          a rail pin edge (after "edges 1")
 *   {"crash":pc}               the CPU stopped
 */
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sim_avr.h"
#include "sim_io.h"
#include "sim_cycle_timers.h"
#include "avr_adc.h"
#include "avr_ioport.h"
#include "avr_uart.h"

#define F_CPU 8000000
#define CYCLES_PER_BYTE 4160 /* 19231 baud (UBRR 25), 10 bits: start, 8 data, stop */
#define HALF 404             /* half a rail bit: Timer1 TOP 100 at clk/8 = 808 cycles */
#define TCCR1A 0x4F          /* data address (I/O 0x2F): COM1B = bits 5:4 */

static avr_t *avr;
static avr_irq_t *uart_in, *adc_in;
static avr_uart_t *uart;
static uint32_t adc_mv[6];
static int show_edges, reply_seen;

static double us(uint64_t cycle) { return cycle / (F_CPU / 1e6); }

static void logger(avr_t *a, const int level, const char *fmt, va_list ap)
{
    if (level <= LOG_WARNING)
        vfprintf(stderr, fmt, ap);
}

/* ---- rail decoder: Manchester, 1 = high then low, a mid-bit edge every 808 cycles ---- */

static struct {
    int level, active, n;
    uint64_t last, t0;      /* last edge; mid-bit edge of the start bit */
    uint32_t raw;
} rx;

static void word_done(void)
{
    if (rx.n >= 7) {
        printf("{\"t\":%.3f,\"bits\":%d,\"raw\":%u", us(rx.t0), rx.n, rx.raw);
        if (rx.n == 9) {    /* R2 R1 R0 SW G3 G2 G1 G0 TA (slot_word_compose) */
            uint32_t w = rx.raw;
            int addr = ((w >> 2) & 1) | ((w >> 1) & 1) << 1 | (w & 1) << 2;
            int thr = ((w >> 7) & 1) | ((w >> 6) & 1) << 1 | ((w >> 5) & 1) << 2 | ((w >> 4) & 1) << 3;
            printf(",\"addr\":%d,\"thr\":%d,\"sw\":%u,\"ta\":%u", addr, thr, (w >> 3) & 1, (w >> 8) & 1);
        }
        printf("}\n");
    }
    rx.active = 0;
}

static void rail_edge(uint64_t c, int level)
{
    if (show_edges)
        printf("{\"t\":%.3f,\"edge\":%d}\n", us(c), level);
    if (rx.active) {
        uint64_t m = (c - rx.t0 + HALF / 2) / HALF;    /* half bits since the start bit */
        if (m == 2u * (rx.n + 1)) {                     /* mid-bit edge of data bit n */
            if (level == 0)
                rx.raw |= 1u << rx.n;
            if (++rx.n == 16)
                word_done();
        } else if (m != 2u * rx.n + 1)                  /* not a bit boundary either */
            word_done();
    }
    /* a falling edge after a long high (the gap) is the middle of the start bit */
    if (!rx.active && level == 0 && rx.level == 1 && c - rx.last > 8 * HALF) {
        rx.active = 1;
        rx.t0 = c;
        rx.n = 0;
        rx.raw = 0;
    }
    rx.level = level;
    rx.last = c;
}

static void rail_poll(void)
{
    if (rx.active && avr->cycle > rx.t0 + (2u * (rx.n + 1) + 1) * HALF)
        word_done();    /* the next mid-bit edge is overdue: the gap started */
}

static void rail_irq(struct avr_irq_t *irq, uint32_t value, void *param)
{
    int level = (value & 0xFF) != 0;
    if (level != rx.level)
        rail_edge(avr->cycle, level);
}

/* ---- serial port ---- */

static uint8_t inq[4096];
static unsigned inq_rd, inq_wr;

static avr_cycle_count_t uart_pump(avr_t *a, avr_cycle_count_t when, void *param)
{
    if (inq_rd == inq_wr)
        return 0;
    uart->cycles_per_byte = CYCLES_PER_BYTE;   /* simavr reads UCSRC as UBRRH (URSEL): 5 bits */
    avr_raise_irq(uart_in, inq[inq_rd++ % sizeof inq]);
    return when + CYCLES_PER_BYTE;
}

static void uart_out(struct avr_irq_t *irq, uint32_t value, void *param)
{
    printf("{\"t\":%.3f,\"tx\":%u}\n", us(avr->cycle), value & 0xFF);
    if (value == '$' || value == '#')
        reply_seen = 1;
}

/* ---- analog inputs: controllers, track power, accessory replies ---- */

static void adc_trigger(struct avr_irq_t *irq, uint32_t value, void *param)
{
    union { avr_adc_mux_t mux; uint32_t v; } e = { .v = value };
    int ch = e.mux.src;
    uint32_t mv;
    if (e.mux.kind != ADC_MUX_SINGLE)
        return;
    if (ch < 6)
        mv = adc_mv[ch];
    else if (ch == 6)
        mv = 2500;
    else
        mv = (avr->data[TCCR1A] & 0x30) ? 2500 : 0;
    avr_raise_irq(adc_in + ch, mv);
}

/* ---- digital inputs ---- */

static uint8_t ext_mask[4] = { 0, 0xF7, 0x70, 0x4C };   /* B: inputs, C: buttons, D: PD2/3/6 */
static uint8_t ext_value[4] = { 0, 0xF5, 0x70, 0x04 };

static void set_pin(char port, int bit, int level)
{
    int i = port - 'A';
    uint8_t m = 1 << bit;
    ext_mask[i] |= m;
    ext_value[i] = level ? ext_value[i] | m : ext_value[i] & ~m;
    avr_ioport_external_t ext = { .name = port, .mask = ext_mask[i], .value = ext_value[i] };
    avr_ioctl(avr, AVR_IOCTL_IOPORT_SET_EXTERNAL(port), &ext);
    avr_raise_irq(avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ(port), bit), level);
}

static void run(uint64_t cycles, int stop_on_reply)
{
    uint64_t end = avr->cycle + cycles;
    reply_seen = 0;
    while (avr->cycle < end && !(stop_on_reply && reply_seen)) {
        int state = avr_run(avr);
        if (state == cpu_Done || state == cpu_Crashed) {
            printf("{\"crash\":%u}\n", avr->pc);
            break;
        }
    }
    rail_poll();
    printf("{\"sync\":%.3f}\n", us(avr->cycle));
    fflush(stdout);
}

int main(int argc, char **argv)
{
    static uint8_t flash[16384];
    char line[8192];
    FILE *f;
    size_t size;

    if (argc != 2 || !(f = fopen(argv[1], "rb")))
        return fprintf(stderr, "usage: cu_emu IMAGE.bin\n"), 2;
    size = fread(flash, 1, sizeof flash, f);
    fclose(f);

    avr_global_logger_set(logger);
    avr = avr_make_mcu_by_name("atmega16");
    avr_init(avr);
    avr->log = LOG_WARNING;
    avr->frequency = F_CPU;
    avr->vcc = avr->avcc = avr->aref = 5000;
    avr_loadcode(avr, flash, size, 0);

    uint32_t flags = 0;     /* no stdio echo of the serial output, no poll sleep */
    avr_ioctl(avr, AVR_IOCTL_UART_SET_FLAGS('0'), &flags);
    for (avr_io_t *io = avr->io_port; io; io = io->next)
        if (!strcmp(io->kind, "uart"))
            uart = (avr_uart_t *)io;
    uart_in = avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_INPUT);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_OUTPUT),
                            uart_out, NULL);
    adc_in = avr_io_getirq(avr, AVR_IOCTL_ADC_GETIRQ, ADC_IRQ_ADC0);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_ADC_GETIRQ, ADC_IRQ_OUT_TRIGGER),
                            adc_trigger, NULL);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('D'), 4), rail_irq, NULL);
    for (int i = 1; i < 4; i++)
        for (int bit = 0; bit < 8; bit++)
            if (ext_mask[i] >> bit & 1)
                set_pin('A' + i, bit, ext_value[i] >> bit & 1);

    while (fgets(line, sizeof line, stdin)) {
        char a[8192], port;
        unsigned x, y;
        double t;
        if (sscanf(line, "run %lf %7s", &t, a) >= 1) {
            run((uint64_t)(t * (F_CPU / 1e6)), strstr(line, "reply") != NULL);
        } else if (sscanf(line, "send %8191s", a) == 1) {
            int idle = inq_rd == inq_wr;
            for (char *p = a; p[0] && p[1]; p += 2) {
                sscanf(p, "%2x", &x);
                inq[inq_wr++ % sizeof inq] = x;
            }
            if (idle)
                avr_cycle_timer_register(avr, 1, uart_pump, NULL);
        } else if (sscanf(line, "adc %u %u", &x, &y) == 2 && x < 6) {
            adc_mv[x] = y;
        } else if (sscanf(line, "pin %c%u %u", &port, &x, &y) == 3 && port >= 'B' && port <= 'D' && x < 8) {
            set_pin(port, x, y);
        } else if (sscanf(line, "mem %x %u", &x, &y) == 2 && x + y <= 0x460) {
            printf("{\"mem\":\"");
            for (unsigned i = 0; i < y; i++)
                printf("%02x", avr->data[x + i]);
            printf("\"}\n");
            fflush(stdout);
        } else if (sscanf(line, "edges %u", &x) == 1) {
            show_edges = x;
        } else if (!strncmp(line, "quit", 4)) {
            break;
        } else {
            printf("{\"error\":\"bad command\"}\n");
            fflush(stdout);
        }
    }
    return 0;
}
