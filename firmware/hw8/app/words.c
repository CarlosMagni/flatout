/* words.c - the word-paced main loop of V339 (§1.2-1.4): one step per rail word sent, the words of
 * the 10-word cycle (§4.7, §5.1), controller input and the fuel model (§4.2-4.3), timers, beeps. */
#include "cu.h"

cu_t cu;

/* next word, indexed by the word just sent: the cycle is 0,4,1,5,2,8,3,6,7,9 (V339 data.c:17) */
static const uint8_t cycle_next[10] = { 4, 5, 8, 6, 1, 2, 7, 9, 3, 0 };

void zero(void *p, size_t n)
{
    for (uint8_t *b = p; n--;)
        *b++ = 0;
}

bool lap_counter(void) { return (hal_switches() & SW_LAP_COUNTER) != 0; }

uint16_t fuel_unit(uint8_t i)
{
    uint16_t u = cu.cfg.capacity[i] / 14u;
    return u ? u : 1u;               /* a corrupt record must not divide by 0 */
}

void track(bool on)
{
    if (cu.rail_off == !on)
        return;
    cu.rail_off = !on;
    hal_track_power(on);
}

void idle_reload(void)
{
    if (cu.rail_off && cu.idle == 0)
        cu.restart = 1;              /* idle timeout during a power cut: V339 restarts the firmware */
    cu.idle = IDLE_CYCLES;
}

/* ---- programming words: 32-entry queue, each word sent `repeat` cycles in a row (§5.1) ---- */

void prog(uint8_t word, uint8_t address, uint8_t value, uint8_t repeat)
{
    uint8_t i = cu.prog_head;
    cu.prog_head = (uint8_t)((i + 1u) & 31u);   /* no full check, as V339: a 33rd overwrites */
    cu.prog_word[i] = (uint16_t)((address & 7u) << 9 | (word & 31u) << 4 | (value & 15u));
    cu.prog_rep[i] = repeat;
}

static uint16_t prog_slot(void)
{
    uint8_t t = cu.prog_tail;
    if (cu.prog_rep[t]) {
        uint16_t w = cu.prog_word[t];
        if (--cu.prog_rep[t] == 0)
            cu.prog_tail = (uint8_t)((t + 1u) & 31u);
        return w;
    }
    /* nothing queued: word 4 = status nibble of one address per cycle, round robin 0..5, then with eight driven cars
     * the word that tells ours so: on a CU without it they are ordinary cars */
    uint8_t n = cu.idle_addr;
    if (n > (EIGHT ? 6 : 5))
        n = 0;
    cu.idle_addr = (uint8_t)(n + 1u);
    if (n == 6)
        return 7u << 9 | 4u << 4 | 8u;
    uint8_t v = cu.slot[n].status & (cu.pit_adapter && cu.fuel_real ? 0x0Fu : 0x08u);
    return (uint16_t)(n << 9 | 4u << 4 | v);
}

/* ---- beeps: 32-note queue played on the timer tick (§1.4) ---- */

static void play(uint8_t tone, uint8_t d)
{
    hal_beep(tone == 4 ? 1000 : tone == 2 ? 500 : 0, (uint16_t)(d * 10u));
    cu.beep_ticks = (uint8_t)(d * 10u / 15u);
}

void beep(uint8_t tone, uint8_t d)
{
    if (!cu.cfg.sound)
        return;
    if (cu.beep_ticks) {
        uint8_t *n = cu.beeps[cu.beep_wr++ & 31u];
        n[0] = tone;
        n[1] = d;
    } else {
        play(tone, d);               /* V339: an idle buzzer plays at once, even ahead of the queue */
    }
}

/* ---- timers, every second word = 15.02 ms (V339 timers_update) ---- */

static void fault_step(void)         /* overcurrent recovery (§2.7), every 16 ticks = 240 ms */
{
    cu.fault_timer = 16;
    if (--cu.fault_pattern == 0) {
        cu.cars_held = 0;
        cu.fault_timer = 0;
        if (!cu.cfg.no_auto_off)
            cu.lamps = (uint8_t)((cu.lamps & ~LAMP(5)) | LAMP(3));
        return;
    }
    if (cu.fault_pattern < 4 && !cu.cfg.no_auto_off) {
        cu.cars_held = 1;            /* power back for the last 0.7 s, cars still held */
        track(true);
    }
    beep(4, 9);
    uint8_t m = 0;                   /* binary countdown, pattern bit 0 on L5 ... bit 4 on L1 */
    for (uint8_t i = 0; i < 5; i++)
        if (cu.fault_pattern >> i & 1u)
            m |= (uint8_t)LAMP(5 - i);
    cu.lamps = m;
}

static void timers(void)
{
    if (cu.delay)
        cu.delay--;
    if (cu.beep_ticks) {
        cu.beep_ticks--;
    } else if (cu.beep_rd != cu.beep_wr) {
        const uint8_t *n = cu.beeps[cu.beep_rd++ & 31u];
        play(n[0], n[1]);
    }
    if (cu.detect_window)
        cu.detect_window--;
    if (cu.pulse_ticks && --cu.pulse_ticks == 0)
        hal_start_pulse(false);
    if (cu.fault_timer && --cu.fault_timer == 0)
        fault_step();
}

static void idle_step(void)          /* once per cycle, after word 3 (§2.7) */
{
    if (cu.cfg.no_auto_off)
        return;
    if (cu.idle) {
        cu.idle--;
    } else if (!cu.rail_off) {
        hal_standby();
    } else if (cu.standby_blink) {   /* power cut: L3 flashes one cycle in 53 (~4 s) */
        cu.lamps &= (uint8_t)~LAMP(3);
        cu.standby_blink--;
    } else {
        cu.lamps |= LAMP(3);
        cu.standby_blink = 0x34;
    }
}

/* ---- controller and pace words ---- */

static uint16_t word9(uint8_t a, uint8_t sw, uint8_t thr, uint8_t ta)   /* wire order A2 A1 A0 SW G3 G2 G1 G0 TA (§4.7) */
{
    uint16_t w = ta;
    for (uint8_t i = 0; i < 4; i++)
        w = (uint16_t)(w << 1 | (thr >> i & 1u));
    w = (uint16_t)(w << 1 | (sw & 1u));
    for (uint8_t i = 0; i < 3; i++)
        w = (uint16_t)(w << 1 | (a >> i & 1u));
    return w;
}

/* A car with our program: its driver's button goes in TA. SW is for the changers, that read it under the light the car
 * shows, and never moves, held or not (stock cars take clicks at any address for a coding): address 4, the light of a
 * button up, goes straight on, address 5 changes lane. Made here: in the slot, the CODE key would pick address 5. */
static uint16_t ours(uint8_t a, uint8_t sw, uint8_t thr)
{
    if (cu.cars_held)
        sw = 1, thr = 0;
    return word9(a, a != 5 || cu.calm, thr, !sw);
}

static uint16_t compose(uint8_t a)
{
    const slot_t *s = &cu.slot[a];
    if (EIGHT && a >= 4 && a <= 6)
        return ours(a, s->sw, s->throttle);
    return word9(TEST_REMAP7 && a == 5 ? 6 : a, cu.cars_held ? s->sw_alt : s->sw, cu.cars_held ? s->throttle_alt : s->throttle,
                 (cu.fuel_on || cu.fuel_real) && !cu.pit_adapter);   /* TA: the cars count fuel */
}

/* the fuel model, once per cycle per address, skipped while cars_held (§4.3) */
static void fuel(uint8_t i, uint8_t *thr, uint8_t *sw)
{
    slot_t *s = &cu.slot[i];
    uint8_t bit = (uint8_t)(1u << i);
    uint16_t t = s->fuel, cap = cu.cfg.capacity[i];

    if (i >= STOCK) {                /* cars 5-8 run without: full, no pit stop, no penalty, whatever the slot had before */
        s->fuel = (uint16_t)(cap - 1u);
        s->pit = s->status = 0;
        cu.penalty &= 0x0Fu;
        return;
    }
    if (s->pit == 1) {               /* pit lane: the exit is seen from the throttle */
        if ((cu.penalty & bit) && *thr == 0) {
            cu.penalty &= (uint8_t)~bit;
            s->pit = 0;
        } else if (*thr > 5) {
            s->pit_acc = (uint8_t)(s->pit_acc + *thr);
        }
        if (s->pit_acc >= 151 || *thr > 12) {
            s->pit_acc = 0;
            s->pit = 0;
            prog(5, i, 0, 1);
        }
    }
    if ((cu.fuel_on || cu.fuel_real) && cu.pit_adapter) {
        cu.fuel_off_announced = 0;
        t = t >= *thr ? (uint16_t)(t - *thr) : 0;
        if (t == 0 && *thr > EMPTY_CAP)
            *thr = EMPTY_CAP;
        if (s->pit == 1) {
            if (t == 0)
                t = (uint16_t)(fuel_unit(i) * 2u - 1u);   /* a 2/14 reserve at once */
            if (*thr == 0) {
                if (*sw == 0 && t < cap) {
                    t = (uint16_t)(t + REFUEL);
                    if (t > cap) {
                        t = (uint16_t)(cap - 1u);
                        prog(5, i, 0, 1);
                    }
                }
                *sw = 1;             /* the button is hidden from the car while it refuels */
            }
        }
        if (t) {
            uint8_t lvl = (uint8_t)(t / fuel_unit(i));
            if (lvl < 14)
                lvl++;
            s->tank = lvl;
            uint8_t g = (uint8_t)((uint8_t)(lvl + 1u) >> 1);
            if (g != (s->status & 7u))
                prog(10, i, g, 1);
            s->status = g;
        } else {
            s->tank = 0;
            if (s->status & 7u)
                prog(10, i, 0, 1);
            s->status = 8;
        }
    } else {
        if (!cu.fuel_off_announced) {   /* one global flag: only the first car gets it (§8.6) */
            cu.fuel_off_announced = 1;
            prog(10, i, 15, 1);
        }
        s->status = 0;
        t = (uint16_t)(cap - 1u);
    }
    s->fuel = t;
    if (cu.penalty & bit) {
        if (*thr > EMPTY_CAP)
            *thr = EMPTY_CAP;
        s->status |= 8;
    }
}

static uint16_t controller(uint8_t i)   /* §4.2 */
{
    slot_t *s = &cu.slot[i];
    uint8_t thr, sw, rt;
    bool rl;
    bool rx = hal_receiver_take(i, &rt, &rl);   /* consumed every cycle, as V339 clears its byte */
    if (rx) {
        s->rx_last = (uint8_t)((rt & 15u) | (rl ? 0x10u : 0));
        s->rx_zero |= !(rt & 15u);
        s->rx_hold = s->rx_zero ? RX_HOLD : 0;
    } else if (s->rx_hold) {            /* ours: V339 takes throttle 0 at once and the car brakes for a whole cycle */
        s->rx_hold--;
        rx = true;
        rt = s->rx_last & 15u;
        rl = s->rx_last & 0x10u;
    }
    if (cu.ctl[i]) {                    /* `C` table > receiver > wired socket */
        thr = cu.ctl[i] & 15u;
        sw = !(cu.ctl[i] & 0x10u);
    } else if (rx) {
        thr = rt & 15u;
        sw = !rl;
    } else {
        controller_input_t in[6];
        hal_controllers_read(in);
        thr = in[i].throttle & 15u;
        sw = !in[i].lane;
    }
    uint8_t edge = 0;
    if (sw == 0 || thr) {
        idle_reload();
        edge = sw == 0 && s->sw;
    }
    if (sw == 0 || thr || cu.ctl[i])
        cu.used |= (uint8_t)(1u << i);
    s->press_edge = edge;
    if (cu.ctl_words && --cu.ctl_words == 0)
        zero(cu.ctl, sizeof cu.ctl);
    if (!cu.cars_held)
        fuel(i, &thr, &sw);
    s->sw = sw;
    s->throttle = thr;
    return compose(i);
}

/* Cars 7 and 8 (i = 6, 7), once per cycle: true = its word goes out in the place of an ACT word, which only repeats
 * what the cars' own words have said. Its `C` entry alone drives it: no controller, no fuel model, no false start.
 * It has a word while its entry is set, then CAR7_STOP more at throttle 0: no controller takes over after the host, and
 * a car whose words just stop could keep its last throttle. Also while it is being coded or the rails are off (a short
 * circuit), and 19 s more: a host on the rails' radio node loses power with them and needs a few seconds to come back,
 * while cars 1-6 have their word as soon as the power is. */
static bool extra(uint8_t i)
{
    uint8_t c = cu.ctl[i], *left = &cu.left[i - 6u];
    if (i == 6) {                       /* not car 8: slot 7 is the pace word's */
        cu.slot[6].throttle = c & 15u;
        cu.slot[6].sw = !(c & 0x10u);   /* also without an entry: 0 is "pressed", Code would pick car 7 */
    }
    if (c) {
        *left = CAR7_STOP;
        cu.used |= (uint8_t)(1u << i);
    } else if ((i == 6 && cu.target == 6 && cu.state >= 12 && cu.state <= 22) || (*left && cu.rail_off)) {
        *left = 0xFF;
    } else if (*left) {
        --*left;
    } else {
        return false;
    }
    return !TEST_REMAP7;
}

/* ---- the word step ---- */

static rail_word_t build(uint8_t id)
{
    rail_word_t w = { 0, 9, id, 6600, 0 };
    bool car8 = id == 9 && EIGHT && extra(7);
    if (id < 6) {
        w.bits = controller(id);
    } else if (id == 7) {               /* pace car: bit 3 toggles, 4 normally, 7 while out */
        slot_t *p = &cu.slot[7];
        p->throttle = (uint8_t)((p->throttle & 8u ? 0u : 8u) | (cu.state == 23 ? 7u : 4u));
        w.bits = compose(7);
        sm_step();                      /* the state machine runs once per cycle, here */
        if (cu.state >= 11 && cu.state <= 21)   /* CODE: a stock car that counts its clicks must not see address 5 go down */
            cu.calm = CALM;
        else if (cu.calm)
            cu.calm--;
    } else if (id == 6) {
        w.bits = prog_slot();
        w.nbits = 12;
        w.gap_us = 6300;
    } else if (id == 8 && extra(6)) {
        w.bits = compose(6);
    } else if (id == 9 && cu.ack && !(car8 && cu.acked)) {   /* acknowledge of the accessory replies (§4.6), never twice */
        w.bits = cu.ack;                                     /* in a row over car 8: it would stop */
        w.nbits = 8;
        w.gap_us = 6700;
        cu.ack = 0;
    } else if (car8) {                  /* address 6 as car 7: its place, right after the pace word, tells them apart */
        w.bits = ours(6, !(cu.ctl[7] & 0x10u), cu.ctl[7] & 15u);
    } else {                            /* active controllers 0..5 (throttle only) + parity */
        uint8_t acc = 0, cnt = 0;
        for (int n = 5; n >= 0; n--) {
            uint8_t b = cu.slot[n].throttle != 0;
            acc = (uint8_t)(acc << 1 | b);
            cnt = (uint8_t)(cnt + b);
        }
        w.bits = (uint16_t)((cnt & 1u) << 6 | acc);
        w.nbits = 7;
        w.gap_us = 6800;
    }
    if (id == 9)
        cu.acked = w.nbits == 8;
    if ((id < 6 || id > 7) && !cu.rail_off)
        w.listen = cu.timed_replies ? 2 : 1;
    return w;
}

static void word_step(uint32_t end_ms, uint32_t now)
{
    uint8_t id = cu.loaded;             /* the app's own index: a late or missing report cannot skip */
    cu.word_end[id] = end_ms;
    if (id == 3)
        idle_step();
    if (id <= 3 || id == 7)
        timers();
    uint8_t next = cycle_next[id];
    rail_word_t w = build(next);
    cu.loaded = next;
    hal_rail_load(&w);
    settings_flush();                   /* the flash write fits best at the start of a gap */
    hal_sensor_eight(EIGHT);            /* told at every word: nothing to forget where the setting changes */
    if (hal_track_fault()) {            /* the driver cut the rails: lamp countdown, then power */
        hal_track_fault_clear();
        track(false);
        cu.fault_timer = 1;
        cu.fault_pattern = 0x20;
        cu.state = 4;
    }
    hal_lamps(cu.lamps);
    serial_exec(now);
    lap_step();
    if (cu.restart && !hal_buttons())
        cu_init();
    cu.last_step = cu.last_exec = hal_millis();   /* after the step: a slow flash save is no stall */
}

void cu_init(void)                      /* power-up (§1.1) */
{
    zero(&cu, sizeof cu);
    car_table_reset();
    settings_load();
    cu.idle = IDLE_CYCLES;
    for (uint8_t i = 0; i < 8; i++) {
        cu.slot[i].sw_alt = 1;
        cu.slot[i].fuel = i < 6 ? cu.cfg.capacity[i] : 0xFFFFu;
    }
    cu.delay = D_BOOT;
    cu.last_step = cu.last_exec = hal_millis();
    hal_track_power(true);
    hal_lamps(0);
    rail_word_t w = { compose(0), 9, 0, 6600, 1 };   /* V339 starts the cycle with word 0 */
    hal_rail_load(&w);
}

void cu_poll(uint32_t now)
{
    serial_rx(now);
    sensor_event_t e;
    while (hal_sensor_event(&e))
        lap_sensor(&e);
    uint8_t id;
    uint16_t bits;
    while (hal_rail_reply(&id, &bits))  /* before the next word step: its time is word_end[id] */
        rail_reply(id, bits);
    uint32_t end;
    if (hal_rail_sent(&id, &end))
        word_step(end, now);
    else if (now - cu.last_step >= STALL_MS)
        word_step(now, now);            /* rail clock stalled: keep the CU running */
    else if (now - cu.last_exec >= SERIAL_SLOW_MS)
        serial_exec(now);
}
