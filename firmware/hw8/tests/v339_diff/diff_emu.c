/* diff_emu.c — firmware/emu/cu_emu.c plus the raw recorders the differential harness needs.
 *
 *   diff_emu IMAGE.bin      commands on stdin, one JSON object per line on stdout (run.py drives it)
 *
 * cu_emu.c is included whole (its serial pump, ADC model, pin setter and run loop are reused);
 * its decoded-word output is not used: this file records the pins themselves.
 *
 * Pins as the hardware drives them, not as simavr shows them. simavr makes a compare output
 * by writing the PORT bit, and leaves it at its last level when the firmware disconnects the
 * output (COM = 00). On the ATmega16 the pin then falls back to the PORT latch, which the V339
 * firmware never sets for PD4 or PD7 (PORTD = 0x07 at init, 0 before sleep, |=/&= 0x20 for PD5:
 * reconstruction main_exit.c:71, batch_15xx_1axx.c:75/212, state_machine.c:808). So:
 *   PD4 = COM1B (TCCR1A bits 5:4) ? OC1B latch : 0    (rail back-channel probes, track power cut)
 *   PD7 = COM2  (TCCR2 bits 5:4)  ? OC2 latch  : 0    (speaker)
 * OC1B edges are stamped on the Timer1 clock (8-cycle grid from its last overflow), not at the
 * instruction boundary where simavr gets round to them (up to 0.5 us late).
 * ADC conversion time: simavr takes 24 ADC clocks (2 to the sample, then 11 x its doubled
 * prescale); the ATmega16 takes 13 (25 for the first). Fixed below: the rail is released during
 * the 9 back-to-back conversions of a back-channel probe, so this sets the width of those dips.
 *
 * Commands (on top of cu_emu's "run", "adc", "pin", "mem", "quit"):
 *   send <hex>                bytes for the CU's serial input, 19200 baud; each is reported as
 *                             {"t":..,"rx":b} when the CU's receiver gets it (end of its stop bit)
 *   keys <mask>               keys held, hal.h bits: 0 PACE, 1 START, 4 SPEED, 5 BRAKE, 6 FUEL, 7 CODE,
 *                             and 2 fuel contact, 3 real-fuel contact; the 2x4 matrix follows PC0
 *   lap <D6|D3> <period_us> <high_us> <pulses>   lap sensor A (ICP1) or B (INT1) pulse train
 * Output, t = emulated us since reset (exact: 3 decimals = 1/8 us):
 *   {"t":..,"rail":l}  PD4   {"t":..,"pin":"A4","v":l}  lamps and PD5   {"t":..,"spk":l}  PD7
 *   {"t":..,"tccr2":v} speaker mode   {"t":..,"tx":b} CU serial out (UDR write)   {"sync":t}
 */
#define main cu_emu_main
#include "cu_emu.c"
#undef main

#include "avr_timer.h"

#define TCCR2 0x45
#define ADCSRA 0x26
#define DUMP_PINS { {'A', 4}, {'A', 5}, {'C', 7}, {'C', 2}, {'C', 3}, {'D', 5} }

static int rail_level, spk_level, oc1b, oc2, pc0;
static unsigned keys;
static uint8_t last_tccr2;
static avr_timer_t *timer1;
static avr_adc_t *adc;

static void emit_at(uint64_t cycle, const char *key, unsigned v)
{
    printf("{\"t\":%.3f,\"%s\":%u}\n", us(cycle), key, v);
}

static void emit(const char *key, unsigned v)
{
    emit_at(avr->cycle, key, v);
}

static void rail_update(uint8_t tccr1a, uint64_t cycle)
{
    int l = (tccr1a & 0x30) ? oc1b : 0;
    if (l != rail_level)
        emit_at(cycle, "rail", rail_level = l);
}

static void spk_update(uint8_t tccr2)
{
    int l = (tccr2 & 0x30) ? oc2 : 0;
    if (l != spk_level)
        emit("spk", spk_level = l);
}

static void oc1b_irq(struct avr_irq_t *irq, uint32_t value, void *param)
{
    oc1b = (value & 0xFF) != 0;
    rail_update(avr->data[TCCR1A], timer1->tov_base + ((avr->cycle - timer1->tov_base) & ~7ull));
}

static void oc2_irq(struct avr_irq_t *irq, uint32_t value, void *param)
{
    oc2 = (value & 0xFF) != 0;
    spk_update(avr->data[TCCR2]);
}

static void tccr1a_write(avr_t *a, avr_io_addr_t addr, uint8_t v, void *param)
{
    rail_update(v, avr->cycle);
}

static void adcsra_write(avr_t *a, avr_io_addr_t addr, uint8_t v, void *param)
{
    if (v & 0x40)   /* a conversion runs: its result 11 ADC clocks after the sample */
        adc->current_prescale = 1 << ((v & 7) ? (v & 7) : 1);
}

static void tccr2_write(avr_t *a, avr_io_addr_t addr, uint8_t v, void *param)
{
    if (v != last_tccr2)
        emit("tccr2", last_tccr2 = v);
    spk_update(v);
}

static void dump_pin(struct avr_irq_t *irq, uint32_t value, void *param)
{
    static int level[6] = { -1, -1, -1, -1, -1, -1 };
    static const struct { char port; int bit; } pins[] = DUMP_PINS;
    int i = (int)(intptr_t)param, l = (value & 0xFF) != 0;
    if (l != level[i]) {
        level[i] = l;
        printf("{\"t\":%.3f,\"pin\":\"%c%d\",\"v\":%d}\n", us(avr->cycle), pins[i].port, pins[i].bit, l);
    }
}

/* ---- key matrix: PC0 high = group A (SPEED BRAKE FUEL CODE), low = group B (PACE START, fuel and
 * real-fuel contacts), returns PC4 PC5 PC6 PB0, low = active (v339-physical.md §7.2) ---- */

static void level_pin(char port, int bit, int level)
{
    if ((ext_value[port - 'A'] >> bit & 1) != level)
        set_pin(port, bit, level);
}

static void matrix_update(void)
{
    unsigned k = pc0 ? keys >> 4 : keys;
    level_pin('C', 4, !(k & 1));
    level_pin('C', 5, !(k & 2));
    level_pin('C', 6, !(k & 4));
    level_pin('B', 0, !(k & 8));
}

static void pc0_irq(struct avr_irq_t *irq, uint32_t value, void *param)
{
    int l = (value & 0xFF) != 0;
    if (l != pc0) {
        pc0 = l;
        matrix_update();
    }
}

/* ---- serial input, reported when the receiver completes the byte ---- */

static avr_cycle_count_t rx_pump(avr_t *a, avr_cycle_count_t when, void *param)
{
    if (inq_rd != inq_wr)   /* simavr raises RXC one byte time after the byte is handed over */
        printf("{\"t\":%.3f,\"rx\":%u}\n", us(when + CYCLES_PER_BYTE), inq[inq_rd % sizeof inq]);
    return uart_pump(a, when, param);
}

/* ---- lap sensor pulse train ---- */

static struct { char port; int bit, level, left; avr_cycle_count_t high, low; } lap;

static avr_cycle_count_t lap_step(avr_t *a, avr_cycle_count_t when, void *param)
{
    if (!lap.level && !lap.left)
        return 0;
    lap.level ^= 1;
    set_pin(lap.port, lap.bit, lap.level);
    if (lap.level)
        lap.left--;
    return when + (lap.level ? lap.high : lap.low);
}

int main(int argc, char **argv)
{
    static uint8_t flash[16384];
    static const struct { char port; int bit; } pins[] = DUMP_PINS;
    char line[8192];
    FILE *f;
    size_t size;

    if (argc != 2 || !(f = fopen(argv[1], "rb")))
        return fprintf(stderr, "usage: diff_emu IMAGE.bin\n"), 2;
    size = fread(flash, 1, sizeof flash, f);
    fclose(f);

    /* as cu_emu.c main() */
    avr_global_logger_set(logger);
    avr = avr_make_mcu_by_name("atmega16");
    avr_init(avr);
    avr->log = LOG_WARNING;
    avr->frequency = F_CPU;
    avr->vcc = avr->avcc = avr->aref = 5000;
    avr_loadcode(avr, flash, size, 0);
    uint32_t flags = 0;
    avr_ioctl(avr, AVR_IOCTL_UART_SET_FLAGS('0'), &flags);
    for (avr_io_t *io = avr->io_port; io; io = io->next)
        if (!strcmp(io->kind, "uart"))
            uart = (avr_uart_t *)io;
        else if (!strcmp(io->kind, "timer") && ((avr_timer_t *)io)->name == '1')
            timer1 = (avr_timer_t *)io;
        else if (!strcmp(io->kind, "adc"))
            adc = (avr_adc_t *)io;
    uart_in = avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_INPUT);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_OUTPUT),
                            uart_out, NULL);
    adc_in = avr_io_getirq(avr, AVR_IOCTL_ADC_GETIRQ, ADC_IRQ_ADC0);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_ADC_GETIRQ, ADC_IRQ_OUT_TRIGGER),
                            adc_trigger, NULL);
    for (int i = 1; i < 4; i++)
        for (int bit = 0; bit < 8; bit++)
            if (ext_mask[i] >> bit & 1)
                set_pin('A' + i, bit, ext_value[i] >> bit & 1);

    /* the recorders */
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_TIMER_GETIRQ('1'), TIMER_IRQ_OUT_COMP + AVR_TIMER_COMPB),
                            oc1b_irq, NULL);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_TIMER_GETIRQ('2'), TIMER_IRQ_OUT_COMP + AVR_TIMER_COMPA),
                            oc2_irq, NULL);
    avr_register_io_write(avr, TCCR1A, tccr1a_write, NULL);
    avr_register_io_write(avr, TCCR2, tccr2_write, NULL);
    avr_register_io_write(avr, ADCSRA, adcsra_write, NULL);
    for (int i = 0; i < 6; i++)
        avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ(pins[i].port), pins[i].bit),
                                dump_pin, (void *)(intptr_t)i);
    avr_irq_register_notify(avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('C'), 0), pc0_irq, NULL);

    while (fgets(line, sizeof line, stdin)) {
        char a[8192], port;
        unsigned x, y, z, n;
        double t;
        if (sscanf(line, "run %lf", &t) == 1) {
            run((uint64_t)(t * (F_CPU / 1e6) + 0.5), 0);
        } else if (sscanf(line, "send %8191s", a) == 1) {
            int idle = inq_rd == inq_wr;
            for (char *p = a; p[0] && p[1]; p += 2) {
                sscanf(p, "%2x", &x);
                inq[inq_wr++ % sizeof inq] = x;
            }
            if (idle)
                avr_cycle_timer_register(avr, 1, rx_pump, NULL);
        } else if (sscanf(line, "keys %u", &x) == 1) {
            keys = x;
            matrix_update();
        } else if (sscanf(line, "lap %c%u %u %u %u", &port, &x, &y, &z, &n) == 5 && (port == 'D') && y > z) {
            lap.port = port;
            lap.bit = x;
            lap.high = z * (F_CPU / 1000000);
            lap.low = (y - z) * (F_CPU / 1000000);
            lap.left = n;
            lap.level = 0;
            avr_cycle_timer_register(avr, 1, lap_step, NULL);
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
        } else if (!strncmp(line, "quit", 4)) {
            break;
        } else {
            printf("{\"error\":\"bad command\"}\n");
            fflush(stdout);
        }
    }
    return 0;
}
