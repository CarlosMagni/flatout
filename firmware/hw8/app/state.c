/* state.c - the V339 state machine (§2, §3, §5.2-5.3), one step per rail cycle (75.1 ms), keys,
 * settings. States: 0-1 power-up, 2 sector setting, 3 number of cars, 4-5 idle / race, 6 receiver light
 * show, 7 Speed/Brake/Fuel level, 8-9 save, 11-22 Code key, 23 pace car, 24-32 start and false start.
 * Lamps are one mask changed bit by bit as V339 drives its five pins: several displays rely on the
 * lamps a previous state left on. */
#include "cu.h"

#define L1 LAMP(1)
#define L2 LAMP(2)
#define L3 LAMP(3)
#define L4 LAMP(4)
#define L5 LAMP(5)

static const uint8_t speed_value[10] = { 1, 2, 3, 5, 6, 7, 9, 11, 13, 15 };
static const uint8_t starter_lamp[6] = { L1, L2, L4, L5, L3, L3 };
static const uint8_t show_lamps[3] = { L2 | L4, L1 | L5, L3 };

/* ---- settings (§5.5) ---- */

static uint8_t sum19(const uint8_t *p)
{
    uint8_t s = 0;
    for (uint8_t i = 0; i < SETTINGS_SIZE - 1; i++)
        s = (uint8_t)(s + p[i]);
    return s;
}

static void settings_defaults(void)
{
    for (uint8_t i = 0; i < 6; i++)
        cu.cfg.capacity[i] = 8 * FUEL_UNIT;
    cu.cfg.sound = 1;
    cu.cfg.speed_level = 9;
    cu.cfg.brake_level = 9;
    cu.cfg.sensor_sector = 1;
    cu.cfg.car_count = 8;
    cu.cfg.no_auto_off = 0;
    cu.cfg.prog_enable = 1;
    cu.cfg.sum = sum19((const uint8_t *)&cu.cfg);
}

void settings_load(void)
{
    uint8_t *p = (uint8_t *)&cu.cfg;
    if (!hal_settings_read(p) || p[19] != sum19(p)) {
        settings_defaults();
        hal_settings_write(p);
    }
}

void settings_flush(void)           /* V339 rewrites its EEPROM every time: here only if changed */
{
    if (!cu.settings_dirty)
        return;
    cu.settings_dirty = 0;
    uint8_t old[SETTINGS_SIZE];
    const uint8_t *p = (const uint8_t *)&cu.cfg;
    bool same = hal_settings_read(old);
    cu.cfg.sum = sum19(p);
    for (uint8_t i = 0; i < SETTINGS_SIZE; i++)
        same = same && old[i] == p[i];
    if (!same)
        hal_settings_write(p);
}

/* ---- keys: one event per press, else a pending `T` (V339 button_event_get) ---- */

static uint8_t key_scan(void)
{
    static const uint8_t order[6] = { 5, 6, 7, 8, 1, 2 };   /* priority 2 > 1 > 8 > 7 > 6 > 5 */
    uint8_t b = hal_buttons(), sw = hal_switches(), k = 0;
    for (uint8_t i = 0; i < 6; i++)
        if (b & (1u << (order[i] - 1u)))
            k = order[i];
    cu.fuel_on = (sw & SW_FUEL_ON) && cu.cfg.prog_enable;      /* read only with the keys */
    cu.fuel_real = (sw & SW_FUEL_REAL) && cu.cfg.prog_enable;
    return k;
}

static uint8_t key_event(void)
{
    uint8_t k = key_scan();
    if (cu.key_latch) {              /* one scan without a key re-arms */
        cu.key_latch = k != 0;
        return 0;
    }
    if (k) {
        cu.key_latch = 1;
        idle_reload();
        return k;
    }
    k = cu.pending_key;
    cu.pending_key = 0;
    if (k)
        idle_reload();
    return k;
}

static bool esc_or_start_held(void) { return (hal_buttons() & (BTN_PACE | BTN_START)) != 0; }

bool ready_check(void)               /* the CU refuels the cars at the start (§3) */
{
    return cu.pit_adapter && (cu.fuel_on || cu.fuel_real) && (!cu.host_seen || cu.host_fuel_ok);
}

static uint8_t bar(uint8_t n) { return (uint8_t)((1u << n) - 1u); }   /* L1..Ln */

static uint8_t chase(uint8_t m)      /* save display: the first lit lamp moves one place */
{
    for (uint8_t i = 0; i < 4; i++)
        if (m & (1u << i))
            return (uint8_t)((m & ~(1u << i)) | (2u << i));
    return (uint8_t)((m & ~L5) | L1);
}

static void toggle(uint8_t *v)       /* power-up option: switching off beeps twice more */
{
    if (!*v) {
        *v = 1;
    } else {
        *v = 0;
        beep(0, 20);
        beep(2, 20);
    }
}

/* ---- transitions out of state 5 ---- */

static void arm(void)                /* START: armed, cars held (§3.1) */
{
    cu.state = 24;
    cu.exclusion = 0xFF;
    cu.cars_held = 1;
    cu.lamps |= ALL_LAMPS;
    prog(16, 7, 5, 1);
    if (!cu.host_seen) {             /* no host: the CU times the race from 0 */
        car_table_reset();
        prog(6, 0, 9, 1);
    }
    if (!ready_check())
        return;
    for (uint8_t i = 0; i < STOCK; i++) {
        prog(10, i, 7, 1);
        prog(5, i, 1, 1);
        cu.slot[i].fuel = cu.cfg.capacity[i];
        cu.slot[i].tank = 14;
        cu.slot[i].status = 7;
    }
}

static void open_level(uint8_t target)   /* SPEED / BRAKE / FUEL (§5.2) */
{
    cu.target = target;
    cu.state = 7;
    if (target == 0)
        cu.seq_step = cu.cfg.speed_level;
    else if (target == 1)
        cu.seq_step = cu.cfg.brake_level;
    else
        cu.seq_step = (uint8_t)(cu.cfg.capacity[0] / FUEL_UNIT - 2u);
    cu.lamps = bar(cu.seq_step <= 9 ? (uint8_t)(cu.seq_step / 2u + 1u) : 1u);
}

static void set_level(void)          /* START in state 7: all six cars (not ours), twice each */
{
    uint8_t k = cu.seq_step, v;
    if (cu.target == 0) {
        cu.cfg.speed_level = k;
        v = speed_value[k];
    } else if (cu.target == 1) {
        cu.cfg.brake_level = k;
        v = (uint8_t)(k + 6u);
    } else {
        v = (uint8_t)(k + 2u);
        for (uint8_t i = 0; i < 6; i++)
            cu.cfg.capacity[i] = cu.slot[i].fuel = (uint16_t)(v * FUEL_UNIT);
    }
    beep(2, 20);
    for (uint8_t a = 0; a < STOCK; a++)
        prog(cu.target, a, v, 2);
    cu.state = 8;
    cu.lamps |= L1;
}

static void open_code(void)          /* CODE (§5.3): every controller word held at 0 / released */
{
    cu.lamps = (uint8_t)((cu.lamps | L1) & ~L3);
    cu.cars_held = 1;
    cu.state = 11;
    cu.seq_step = 1;
    for (uint8_t i = 0; i < 8; i++) {
        cu.slot[i].throttle_alt = 0;
        cu.slot[i].sw_alt = 1;
    }
}

/* ---- the state machine ---- */

void sm_step(void)
{
    uint8_t ev, i;
    switch (cu.state) {
    case 0:                          /* boot: 0.53 s, then the accessory detection window */
        if (cu.delay)
            return;
        cu.detect_window = D_BOOT;
        prog(19, 7, 0, 1);
        prog(20, 7, 15, 1);
        cu.state = 1;
        break;

    case 1:                          /* key held at power-up (§2.2) */
        switch (key_event()) {
        case 1:                      /* PACE: factory reset */
            cu.lamps |= L1;
            beep(2, 20);
            settings_defaults();
            for (i = 0; i < 6; i++) {
                prog(0, i, 15, 2);
                prog(1, i, 15, 2);
                prog(2, i, 8, 2);
                cu.slot[i].fuel = cu.cfg.capacity[i];
            }
            cu.state = 8;
            break;
        case 2:                      /* START: sound on/off, the beep sounds either way */
            cu.lamps |= L2;
            if (!cu.cfg.sound) {
                cu.cfg.sound = 1;
                beep(2, 20);
            } else {
                beep(2, 20);
                cu.cfg.sound = 0;
            }
            cu.state = 8;
            break;
        case 5:                      /* SPEED: sector setting */
            cu.lamps |= L1;
            beep(2, 20);
            cu.seq_step = 0;
            cu.target = cu.cfg.sensor_sector;
            prog(20, 7, 1, 2);
            cu.state = 2;
            break;
        case 6:                      /* BRAKE: number of cars */
            beep(2, 20);
            cu.state = 3;
            break;
        case 7:                      /* FUEL: idle power-off on / off */
            beep(2, 20);
            cu.lamps |= L4;
            toggle(&cu.cfg.no_auto_off);
            cu.state = 8;
            break;
        case 8:                      /* CODE: key setting and fuel switch enabled / disabled */
            beep(2, 20);
            cu.lamps |= L5;
            toggle(&cu.cfg.prog_enable);
            cu.state = 8;
            break;
        default:
            cu.state = 4;
        }
        break;

    case 3:                          /* display 6 (L1) or 8 cars (L1-L2), 9 = eight driven (L1-L3): BRAKE steps, START saves */
        ev = key_event();
        cu.lamps = (uint8_t)((cu.lamps & ~(L2 | L3)) | bar(cu.cfg.car_count == 6 ? 1 : cu.cfg.car_count == 8 ? 2 : 3));
        if (ev == 6) {
            beep(4, 5);
            cu.cfg.car_count = cu.cfg.car_count == 6 ? 8 : cu.cfg.car_count == 8 ? 9 : 6;
        } else if (ev == 2) {
            cu.state = 8;
            beep(4, 5);
        }
        break;

    case 2:                          /* sector of the accessories / own sensor, broadcast on word 20 */
        ev = key_event();
        if (ev == 5) {
            beep(4, 5);
            cu.seq_step = (uint8_t)((cu.seq_step + 1u) & (cu.timed_replies ? 3u : 1u));
            cu.lamps = (uint8_t)((cu.lamps & ~(L1 | L2 | L3 | L4)) | bar((uint8_t)(cu.seq_step + 1u)));
            prog(20, 7, (uint8_t)(cu.seq_step + 1u), 2);
        } else if (ev == 2) {
            cu.state = cu.cfg.sensor_sector == cu.target ? 4 : 8;
            cu.detect_window = D_BOOT;
            prog(20, 7, 15, 1);
            beep(4, 5);
        }
        break;

    case 4:                          /* back to idle once ESC and START are released */
        if (esc_or_start_held())
            return;
        cu.lamps = L3;
        cu.cars_held = 0;
        cu.state = 5;
        break;

    case 5: {                        /* idle / race running */
        uint8_t rx = hal_receivers_present();
        if ((cu.rx_present ^ rx) & rx) {   /* a receiver line came alive: light show */
            beep(2, 18);
            beep(0, 9);
            beep(2, 18);
            beep(0, 9);
            cu.state = 6;
            cu.light_step = 0;
            cu.delay = 0;
        }
        cu.rx_present = rx;
        ev = key_event();
        if (ev)
            beep(4, 5);
        if (ev == 1) {
            cu.state = 23;           /* pace car out */
            cu.lamps |= L2;
        } else if (ev == 2) {
            arm();
        } else if (ev >= 5 && ev <= 7 && cu.cfg.prog_enable) {
            open_level((uint8_t)(ev - 5u));
        } else if (ev == 8 && cu.cfg.prog_enable) {
            open_code();
        }
        break;
    }

    case 6:                          /* 9 patterns, one per step */
        if (cu.delay)
            return;
        cu.delay = 5;
        cu.lamps = show_lamps[cu.light_step % 3u];
        if (++cu.light_step == 9)
            cu.state = 4;
        break;

    case 11: {                       /* Code: wait for the target controller */
        ev = key_event();
        if (ev == 1) {
            cu.state = 4;            /* (a selection below still wins, as in V339) */
            beep(4, 5);
        } else if (ev == 8) {        /* repetitions 1 -> 2 -> 3 -> 1 */
            if (cu.seq_step < 3) {
                if (++cu.seq_step == 2)
                    cu.lamps |= L2;
                if (cu.seq_step == 3)
                    cu.lamps |= L3;
            } else {
                cu.seq_step = 1;
                cu.lamps = (uint8_t)((cu.lamps & ~(L2 | L3)) | L1);
            }
            beep(4, 5);
        }
        /* the controller with its lane button pressed, no throttle anywhere (as coded: a third
         * pressed button selects again); 6 = car 7. With eight driven cars 1-4 only: a stock car
         * coded further would follow a trigger of ours */
        uint8_t found = 0xFF;
        for (i = 0; i < (EIGHT ? 4 : 7); i++) {
            if (cu.slot[i].sw == 0)
                found = found != 0xFF ? 0xFF : i;
            if (cu.slot[i].throttle)
                found = 0xFF;
        }
        cu.target = found;
        if (found == 0xFF)
            return;
        beep(2, 20);
        cu.state = 12;
        cu.lamps &= (uint8_t)~(L2 | L3);
        break;
    }

    /* Code sequence: press-release twice, 0.53 s power cut, 0.53 s, then (press-release twice,
     * 0.53 s) x repetitions; "press" = SW 0 in the target's controller word */
    case 14:
        cu.lamps |= L2;
        /* fall through */
    case 12:
        cu.lamps |= L1;
        cu.slot[cu.target].sw_alt = 0;
        cu.state++;
        break;
    case 13:
    case 15:
        cu.slot[cu.target].sw_alt = 1;
        cu.state++;
        break;
    case 16:
        track(false);
        cu.delay = D_BOOT;
        cu.state++;
        break;
    case 17:
        if (cu.delay)
            return;
        cu.lamps |= L3;
        track(true);
        cu.delay = D_BOOT;
        cu.state++;
        break;
    case 20:
        cu.lamps |= L4;
        /* fall through */
    case 18:
        cu.lamps |= L3;
        if (cu.delay)
            return;
        cu.slot[cu.target].sw_alt = 0;
        cu.state++;
        break;
    case 21:
        cu.delay = D_BOOT;
        /* fall through */
    case 19:
        cu.slot[cu.target].sw_alt = 1;
        cu.state++;
        break;
    case 22:
        if (cu.delay)
            return;
        if (--cu.seq_step == 0) {
            cu.state = 4;
            break;
        }
        cu.lamps |= L5;
        cu.state = 18;
        break;

    case 23:                         /* pace car out until PACE again */
        if (key_event() == 1) {
            beep(4, 5);
            cu.state = 4;
        }
        break;

    case 7: {                        /* level k: bar, top lamp blinks when k is even; no timeout */
        uint8_t k = cu.seq_step;
        cu.light_step++;
        if (k <= 9) {
            uint8_t m = LAMP(k / 2u + 1u);
            if ((k & 1u) || (cu.light_step & 1u))
                cu.lamps |= m;
            else
                cu.lamps &= (uint8_t)~m;
        } else {                     /* 10 wraps to level 1 */
            cu.seq_step = 0;
            cu.lamps = 0;
        }
        ev = key_event();
        if (ev == 1) {
            cu.state = 4;
            beep(4, 5);
        } else if (ev == 2) {
            set_level();
        } else if (ev == cu.target + 5u) {   /* the other two level keys are ignored */
            cu.seq_step++;
            beep(4, 5);
        }
        break;
    }

    case 8:                          /* save, once ESC and START are released */
        if (esc_or_start_held())
            return;
        cu.save_idx = 0;
        cu.state = 9;
        break;

    case 9:                          /* V339 writes one EEPROM byte per step: keep the 1.5 s chase */
        if (cu.save_idx < SETTINGS_SIZE) {
            cu.save_idx++;
            cu.lamps = chase(cu.lamps);
        } else {
            cu.settings_dirty = 1;          /* written right after the next word load */
            cu.state = 4;
        }
        break;

    case 24:                         /* armed (§3.2) */
        ev = key_event();
        if (ev == 2) {               /* countdown: first lamp */
            cu.state = 25;
            cu.delay = D_LIGHT;
            beep(2, 25);
            zero(cu.false_starter, sizeof cu.false_starter);
            prog(16, 7, 1, 1);
            for (i = 0; i < STOCK; i++)
                prog(5, i, 0, 1);
            cu.lamps = L1;
        } else if (ev == 1) {        /* ESC: abort */
            beep(2, 25);
            cu.exclusion = 0;
            cu.state = 4;
            prog(16, 7, 0, 1);
            for (i = 0; i < STOCK; i++)
                prog(5, i, 0, 1);
        }
        if (!ready_check())
            break;
        for (i = 0; i < STOCK; i++) {    /* lane button: starting fuel 14, 12, ..., 2, 14 */
            slot_t *s = &cu.slot[i];
            s->pit = 0;
            if (!s->press_edge)
                continue;
            uint8_t tank = s->tank <= 2 ? 14 : (uint8_t)(s->tank - 2u);   /* V339: odd tanks wrap */
            prog(10, i, (uint8_t)(tank / 2u), 1);
            s->fuel = (uint16_t)(tank * fuel_unit(i) - 1u);
            s->tank = tank;
            s->press_edge = 0;
            s->status = (uint8_t)(tank / 2u);
        }
        break;

    case 25: case 26: case 27: case 28: case 29:   /* countdown, lamp n = phase n + 1 (§3.3) */
        for (i = 0; i < 6; i++)
            if (cu.slot[i].throttle) {   /* false start: the lowest address only */
                prog(16, 7, 0, 1);
                cu.false_starter[i] = 1;
                cu.state = 31;
                cu.delay = D_FALSE;
                beep(2, 12);
                beep(0, 12);
                beep(4, 12);
                break;
            }
        if (cu.delay)
            return;
        cu.delay = D_LIGHT;
        if (++cu.state == 30) {      /* lights out; the lamps change at the next step */
            cu.exclusion = 0;
            cu.penalty = 0;
            cu.cars_held = 0;
            cu.host_fuel_ok = 0;
            beep(4, 12);
            prog(16, 7, 0, 1);
            if (lap_counter())
                hal_start_pulse(true);
            cu.pulse_ticks = 10;
        } else {
            beep(2, 25);
            cu.lamps |= LAMP(cu.state - 24u);
            prog(16, 7, (uint8_t)(cu.state - 24u), 1);
        }
        break;

    case 30:                         /* lights out, 1.05 s */
        cu.lamps = L3;
        if (!cu.delay)
            cu.state = 4;
        break;

    case 31:                         /* false start: all lamps blink 0.98 s */
        for (i = 0; i < 6; i++)
            cu.slot[i].throttle_alt = 0;
        if (cu.delay & 1u) {
            if (!(cu.lamps & L1))
                prog(16, 7, 5, 1);
            cu.lamps = ALL_LAMPS;
        } else {
            if (cu.lamps & L1)
                prog(16, 7, 0, 1);
            cu.lamps = 0;
        }
        if (cu.delay)
            return;
        cu.state = 32;
        cu.delay = 7;
        for (i = 0; i < 6; i++)
            if (cu.false_starter[i]) {
                cu.slot[i].throttle_alt = 3;   /* throttle 3 in exactly one word (§3.5) */
                cu.slot[i].status |= 8;
                prog(11, i, 1, 1);
            }
        break;

    case 32:                         /* the false starter's lamp blinks until START */
        for (i = 0; i < 6; i++) {
            if (!cu.false_starter[i])
                continue;
            if (cu.delay & 1u) {
                cu.lamps |= starter_lamp[i];
            } else {
                cu.slot[i].throttle_alt = 0;
                cu.lamps = 0;
            }
        }
        if (!cu.delay)
            cu.delay = 0x0F;
        if (key_event() == 2) {
            cu.state = 24;
            cu.lamps = ALL_LAMPS;
            prog(16, 7, 5, 1);
            for (i = 0; i < 6; i++) {
                if (cu.false_starter[i])
                    cu.slot[i].status &= (uint8_t)~8u;
                if (ready_check() && i < STOCK)
                    prog(5, i, 1, 1);
            }
        }
        break;

    default:                         /* 10 and anything else */
        cu.state = 4;
        break;
    }
}
