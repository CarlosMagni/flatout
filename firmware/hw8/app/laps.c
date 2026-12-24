/* laps.c - crossings (own lap sensor §7.1, accessory replies §4.6), the lap task (§7.2: laps, best
 * lap, best sectors, ranks, position tower, leader lap counter) and the `?` timer events. */
#include "cu.h"

void car_table_reset(void)           /* timestamps count from here (power-up, arming without host, `=`) */
{
    cu.clock0 = hal_millis();
    cu.used = 0;
    for (uint8_t i = 0; i < 8; i++) {
        car_t *c = &cu.car[i];
        c->laps = 0;
        c->last_time = c->prev_time = 0;
        c->best = 86400000u;
        c->min_gap[0] = c->min_gap[1] = c->min_gap[2] = 0xFFFF;
        c->pending = c->last_sector = c->seen = 0;
        c->rank = c->rank_sent = 8;
    }
}

/* ---- timer events, oldest first ---- */

void events_clear(void) { cu.ev_n = 0; }

static void event_push(uint8_t car, uint32_t time, uint8_t sector)
{
    if (cu.ev_n == NUM_EVENTS) {     /* full: the oldest goes (V339 overwrites it too) */
        cu.ev_rd = (uint8_t)((cu.ev_rd + 1u) % NUM_EVENTS);
        cu.ev_n--;
    }
    event_t *e = &cu.events[(cu.ev_rd + cu.ev_n++) % NUM_EVENTS];
    e->time = time;
    e->car = car;
    e->sector = sector;
}

bool event_pop(event_t *e)
{
    if (!cu.ev_n)
        return false;
    *e = cu.events[cu.ev_rd];
    cu.ev_rd = (uint8_t)((cu.ev_rd + 1u) % NUM_EVENTS);
    cu.ev_n--;
    return true;
}

/* ---- crossing sources ---- */

void lap_sensor(const sensor_event_t *e)
{
    uint32_t t = e->ms - cu.clock0;
    if (EIGHT && t >= 0xFFFFFF00u)   /* seen just before the clock went back to 0, named just after */
        return;
    if (cu.state == 2) {             /* sector setting: the sensor takes the sector being set */
        if (cu.timed_replies) {
            cu.cfg.sensor_sector = cu.seq_step;
            beep(4, 6);
        }
    } else if (cu.lane_timing) {     /* J word 21/7: lane A = car 0, lane B = car 1 */
        car_t *c = &cu.car[e->input & 1u];
        c->time = t;
        c->pending = 1;
    } else {
        car_t *c = &cu.car[e->address & 7u];
        c->time = t;
        c->input = e->input & 1u;
        c->pending = cu.timed_replies && !lap_counter() ? (cu.cfg.sensor_sector & 3u) : 1u;
    }
}

/* an accessory reply after word `id` (bits 0-1 sector, 2-4 type, 5-12 age in ms, 13 valid) */
void rail_reply(uint8_t id, uint16_t bits)
{
    if (id == 6 || id == 7 || id > 9 || !(bits & 0x2000u) || !(bits & 0x1Fu))
        return;
    uint8_t a = id > 7 ? (uint8_t)(id - 2u) : id, bit = (uint8_t)(1u << a);
    cu.ack |= bit;
    if (cu.detect_window) {          /* power-up detection: only the reply after word 0 counts */
        if (a == 0) {
            if (bits & 1u)
                cu.pit_adapter = 1;
            if (bits & 2u)
                cu.timed_replies = 1;
        }
        return;
    }
    if (cu.state == 2) {             /* an accessory confirms the sector setting */
        if ((bits & 0x1Fu) == 10)
            beep(4, 6);
        return;
    }
    if (EIGHT && a > 3) {            /* a light our four cars share: the time is that of the one driven, if it is alone,
                                      * else nobody's (a guess costs laps). No pit stop, no penalty. 6, 7: a ghost */
        uint8_t u = cu.used >> 4;
        if (a > 5 || !u || (u & (u - 1u)))
            return;
        for (a = 4; !(u & 1u); u >>= 1)
            a++;
        bits &= (uint16_t)~(7u << 2);
    }
    /* car 7 while the app drives it: only the fuel model ends a pit stop or lifts a penalty, and it has none (its laps
     * would not count until the next start) */
    switch (a == 6 && cu.left[0] ? 0u : bits >> 2 & 7u) {
    case 1:                          /* pit lane entry */
        cu.slot[a].pit = 1;
        if ((cu.fuel_on || cu.fuel_real) && !(cu.penalty & bit))
            prog(5, a, 1, 1);
        break;
    case 3:                          /* penalty if fast (V339 also sets a flag nobody reads) */
        if (cu.slot[a].throttle < 11)
            break;
        /* fall through */
    case 4:
        cu.penalty |= bit;
        break;
    }
    if ((bits & 3u) && (!lap_counter() || cu.host_seen)) {
        car_t *c = &cu.car[a];
        c->time = cu.word_end[id] - cu.clock0 - (uint32_t)((bits & 0x1FFFu) >> 5);
        c->pending = bits & 3u;
    }
}

/* ---- the lap task, one step per word ---- */

static void rank(uint8_t n)          /* rank = n - cars behind; unseen cars stay at n */
{
    for (uint8_t i = 0; i < n; i++) {
        car_t *t = &cu.car[i];
        t->rank = n;
        if (!t->seen)
            continue;
        for (uint8_t j = 0; j < n; j++) {
            const car_t *u = &cu.car[j];
            bool behind;
            if (i == j)
                continue;
            if (!u->seen)
                behind = true;
            else if (cu.rank_mode)   /* best-lap ranking */
                behind = t->laps == 0 ? u->laps == 0 && t->prev_time < u->prev_time
                                      : u->laps == 0 || t->best < u->best;
            else if (t->laps != u->laps)
                behind = u->laps < t->laps;
            else if (t->last_sector != u->last_sector)
                behind = u->last_sector < t->last_sector;
            else
                behind = t->last_time <= u->last_time;
            t->rank = (uint8_t)(t->rank - behind);
        }
    }
}

static void lap(uint8_t i, uint32_t a, uint32_t d)   /* a finish-line crossing that counts */
{
    car_t *c = &cu.car[i];
    uint32_t e = a - c->prev_time;
    bool best = e < c->best;
    c->laps++;
    c->prev_time = a;
    if (best)
        c->best = e;
    if (d < c->min_gap[0] && c->last_sector != 0) {   /* best last sector */
        c->min_gap[0] = (uint16_t)d;
        if (!best) {
            beep(4, 6); beep(0, 6); beep(4, 6); beep(0, 15);
            return;
        }
    } else if (!best) {
        beep(4, 6); beep(0, 15);
        prog(9, i, 1, 1);
        return;
    }
    beep(4, 30); beep(0, 15);
    prog(8, i, 1, 1);
}

static void crossing(uint8_t i)
{
    car_t *c = &cu.car[i];
    uint8_t s = c->pending;
    c->pending = 0;
    if (!s || (cu.exclusion >> i & 1u))
        return;
    if (!lap_counter() && (cu.slot[i].fuel == 0 || (cu.penalty >> i & 1u)))
        return;                      /* empty or penalised car: dropped, not even logged */
    s--;
    uint32_t a = c->time;
    if (!cu.lane_timing) {
        if (!c->seen) {
            if (s == 0) {            /* first finish-line crossing: lap 0 starts */
                c->prev_time = a;
                c->seen = 1;
                beep(4, 6); beep(0, 15);
                cu.lap_phase = 1;
            }
        } else {
            uint32_t d = a - c->last_time;
            if (d >= LAP_GAP_MS && d < 0xFFFF0000u) {
                if (s == 0)
                    lap(i, a, d);
                else if (s != c->last_sector && d < c->min_gap[s]) {
                    c->min_gap[s] = (uint16_t)d;  /* best sector */
                    beep(4, 6); beep(0, 6); beep(4, 6); beep(0, 15);
                }
                cu.lap_phase = 1;
            }
        }
    }
    c->last_time = a;
    c->last_sector = s;
    if (s == 0 && !cu.lane_timing)   /* which lane, for the host (status nibbles 6-7) */
        cu.lane_bits = (uint8_t)((cu.lane_bits & ~(1u << i)) | (c->input << i));
    event_push(i, a, s);             /* every accepted crossing, also inside the 501 ms */
}

void lap_step(void)
{
    uint8_t n = cu.cfg.car_count > 8 ? 8 : cu.cfg.car_count;
    if (cu.lap_phase == 0) {         /* one car per word, round robin */
        crossing(cu.lap_rr++ & 7u);
        return;
    }
    if (cu.lap_phase == 1) {
        rank(n);
        cu.lap_phase = 2;
        return;
    }
    for (uint8_t i = 0; i < n; i++) {   /* position tower */
        car_t *c = &cu.car[i];
        if (c->rank != c->rank_sent && c->seen) {
            prog(6, i, c->rank, 1);
            c->rank_sent = c->rank;
        }
    }
    if (!cu.host_seen) {             /* lap counter: the leader's laps (V339 searches unbounded) */
        uint8_t k = 0;
        while (k < 8 && cu.car[k].rank != 1)
            k++;
        if (k < 8 && !lap_counter() && cu.leader_sent != cu.car[k].laps) {
            cu.leader_sent = cu.car[k].laps;
            if (cu.leader_sent <= 0xFF) {
                prog(17, 7, (uint8_t)(cu.leader_sent >> 4), 1);
                prog(18, 7, (uint8_t)cu.leader_sent, 1);
            }
        }
    }
    cu.lap_phase = 0;
}
