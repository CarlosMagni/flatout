/* protocol.c - the serial protocol, CU side (§6). Frames are `"<letter><params>$`. As V339:
 * parameter commands echo their letter on reception and `$` once executed, an unknown letter gets
 * `#` at once, nothing is checksum-checked, a frame must be executed within 255 ms of its `"`.
 * Frames execute once per word step (or every 10 ms if the rails stall). */
#include "cu.h"

enum { RX_IDLE, RX_LETTER, RX_PARAMS, RX_QUERY, RX_EXEC };

static void put(const void *p, size_t n) { hal_uart_write((const uint8_t *)p, n); }

static bool has(const char *s, int c)
{
    while (*s && *s != c)
        s++;
    return *s != 0;
}

static uint8_t nib(uint32_t v) { return (uint8_t)('0' + (v & 15u)); }

/* b[0] = the letter, b[1..n-1] the reply: checksum of b[1..n-1] and `$` appended, all sent */
static void reply(uint8_t *b, uint8_t n)
{
    uint8_t s = 0;
    for (uint8_t i = 1; i < n; i++)
        s = (uint8_t)(s + b[i]);
    b[n] = nib(s);
    b[n + 1] = '$';
    put(b, n + 2u);
}

void serial_rx(uint32_t now)
{
    if (cu.rx_timing && now - cu.rx_t0 >= 255u) {
        cu.rx_timing = 0;
        cu.rx_state = RX_IDLE;
    }
    for (int c; (c = hal_uart_getc()) >= 0;) {
        switch (cu.rx_state) {
        case RX_IDLE:
            if (c == '"') {
                cu.rx_state = RX_LETTER;
                cu.host_seen = 1;    /* sticky until power-down */
                cu.rx_t0 = now;
                cu.rx_timing = 1;
            }
            break;
        case RX_LETTER:
            cu.rx_letter = (uint8_t)c;
            if (c == '0' || c == '?' || c == 'I') {
                cu.rx_state = RX_QUERY;
            } else if (has(":=CEGJT", c)) {
                cu.rx_len = 0;
                cu.rx_state = RX_PARAMS;
                put(&cu.rx_letter, 1);
            } else {
                put("#", 1);
                cu.rx_state = RX_IDLE;
                break;
            }
            idle_reload();           /* ours, not V339: a connected app (RaceLab polls) keeps the CU awake */
            break;
        case RX_PARAMS:
            if (cu.rx_len == sizeof cu.rx_buf) {
                cu.rx_state = RX_IDLE;   /* longer than any command: dropped */
                break;
            }
            cu.rx_buf[cu.rx_len++] = (uint8_t)c;
            if (c == '$')
                cu.rx_state = RX_EXEC;
            break;
        default:                     /* a frame waits for execution: bytes are lost, as V339 */
            break;
        }
    }
}

static void status(uint8_t *b)       /* `?` without event: 19 bytes on the wire (§6.4) */
{
    uint8_t pit = 0;
    for (uint8_t i = 0; i < 6; i++)
        pit |= (uint8_t)((cu.slot[i].pit != 0) << i);
    b[1] = ':';
    for (uint8_t i = 0; i < 6; i++)
        b[2 + i] = (uint8_t)('0' + cu.slot[i].tank);
    b[8] = b[9] = '0';               /* no fuel for addresses 6, 7 */
    /* V339 reports 0 during an overcurrent; the stock hw8 firmware reports 10..11, which is what
     * RaceLab's short-circuit event waits for: 10 while the rails are off, 11 while cars are held */
    uint8_t phase = cu.fault_pattern ? (cu.fault_pattern >= 4 ? 10 : 11)
                  : !hal_track_armed() ? 10                    /* no overcurrent protection: rails kept off */
                  : cu.state >= 24 ? cu.state - 23 : 0;
    b[10] = (uint8_t)('0' + phase);
    b[11] = nib((uint32_t)(cu.fuel_on | cu.fuel_real << 1 | cu.pit_adapter << 2 | lap_counter() << 3));
    b[12] = nib(pit);
    b[13] = nib(pit >> 4);
    b[14] = (uint8_t)('0' + cu.cfg.car_count);
    /* V339 RAM 0x0219, never written ('0' '0'): here one nibble per status, b[15] = k, b[16] = nibble k:
     * k 0..5 the raw track senses (nibble k % 3, low first, of the shunt sample for k < 3, the rail sense for
     * k >= 3, both latched at k = 0); k 6..7 the lane of each car at its last finish-line crossing, bit i of
     * lane_bits >> 4 (k - 6): 1 = sensor B. Stock apps ignore these two bytes (they were '0' '0'). */
    if (cu.sense_k == 0)
        hal_track_senses(cu.sense);
    b[15] = nib(cu.sense_k);
    b[16] = nib(cu.sense_k >= 6 ? (uint32_t)cu.lane_bits >> (4u * (cu.sense_k - 6u))
                                : (uint32_t)cu.sense[cu.sense_k / 3u] >> (4u * (cu.sense_k % 3u)));
    cu.sense_k = cu.sense_k == 7 ? 0 : (uint8_t)(cu.sense_k + 1u);
    reply(b, 17);
}

static void timer_event(uint8_t *b, const event_t *e)   /* `?` with event: 13 bytes (§6.3) */
{
    b[1] = nib(e->car + 1u);
    for (uint8_t i = 0; i < 4; i++) {   /* most significant byte first, low nibble first */
        uint8_t v = (uint8_t)(e->time >> (24 - 8 * i));
        b[2 + 2 * i] = nib(v);
        b[3 + 2 * i] = nib(v >> 4);
    }
    b[10] = (uint8_t)('1' + e->sector);
    reply(b, 11);
}

static void cmd_j(const uint8_t *p)  /* programming word (§5.4); a = word | address << 5 */
{
    uint8_t a = (uint8_t)(p[1] * 16u + (uint8_t)(p[0] - '0'));
    uint8_t word = a & 31u, address = a >> 5, v = (uint8_t)(p[2] - '0'), r = (uint8_t)(p[3] - '0');
    prog(word, address, v, r ? r : 1);   /* V339: repeat 0 stalls the queue; here sent once */
    if (address < 6 && word < 4) {   /* speed, brake, tank, word 3: abort and save (V339 skips tank 4, 5) */
        if (word == 2)
            cu.cfg.capacity[address] = cu.slot[address].fuel = (uint16_t)((v < 2 ? 8 : v) * FUEL_UNIT);
        cu.state = 8;
    }
    if (a == 6 && v == 9)
        cu.host_fuel_ok = 1;         /* J6091: the CU refuels the cars at the next arming */
    else if (a == 0xF5)
        cu.lane_timing = v;
}

/* n parameters, their checksum and `$`. Asked for the 7th entry of the throttle table only, V339 checks nothing:
 * after six entries comes their checksum, and one that lost its `$` runs into the next frame. Neither is a throttle. */
static bool whole(uint8_t n)
{
    uint8_t s = 0;
    for (uint8_t i = 0; i < n; i++)
        s = (uint8_t)(s + cu.rx_buf[i]);
    return cu.rx_len == n + 2u && cu.rx_buf[n] == nib(s);
}

void serial_exec(uint32_t now)
{
    uint8_t b[20], *p = cu.rx_buf, letter = cu.rx_letter;
    bool boot = false;
    cu.last_exec = now;
    if (cu.rx_state == RX_QUERY) {
        event_t e;
        b[0] = letter;
        if (letter == '0') {
            for (uint8_t i = 0; i < 4; i++)
                b[1 + i] = (uint8_t)CU_VERSION[i];
            reply(b, 5);
        } else if (letter == 'I') {
            b[1] = 'I';
            reply(b, 2);
        } else if (event_pop(&e)) {
            timer_event(b, &e);
        } else {
            status(b);
        }
    } else if (cu.rx_state == RX_EXEC) {
        switch (letter) {
        case '=': {
            uint8_t v = (uint8_t)(p[0] - '0');
            if (v & 9u) {            /* bit 0 or 3: clock, laps and events reset */
                car_table_reset();
                events_clear();
            }
            cu.rank_mode = (v & 2u) != 0;
            break;
        }
        case ':':
            cu.exclusion = (uint8_t)(p[0] - '0' + p[1] * 16u);
            break;
        case 'T':                    /* a key, consumed by the next state that reads keys */
            cu.pending_key = (uint8_t)(p[0] - '0');
            break;
        case 'C':                    /* host throttle table, docs/bot-protocol.md */
            for (uint8_t i = 0; i < 7; i++)
                cu.ctl[i] = i == 6 && !whole(14) ? 0
                          : (uint8_t)((p[2 * i] - '0') | (p[2 * i + 1] == '1' ? 0x10 : 0));
            cu.ctl_words = CTL_WORDS;
            break;
        case 'G':                    /* forces idle; GB: firmware update (V339's stream mode not ported) */
            if (p[0] == 0 || p[0] == '0')   /* the Carrera BLE module's bare G ("G" + 0x00 or '0'):
                                      * it only opens the module's F/E stream (the bot channel), the
                                      * race must not stop */
                break;
            cu.state = 5;
            boot = p[0] == 'B';
            break;
        case 'J':
            cmd_j(p);
            break;
        case 'E':                    /* "EA" + 7 chars (the last, car 7's, used to be a pad, '0'): the C table
                                      * through the Carrera BLE module, which
                                      * relays only stock letters (E arrives as F blocks + E). It accepts F
                                      * blocks only once a bare G has opened its update stream, and hangs
                                      * (until a power cycle) on an F before that (bench 2026-12-14). One
                                      * char per address,
                                      * '0' + the C table's value: throttle 0..15, + 16 lane button down,
                                      * + 32 host-held throttle 0 (C's 'P'); '0' = no host value. The
                                      * module relays only the E echo back: no reply (a status or a lap
                                      * event sent here would be lost) */
            if (p[0] == 'A') {
                for (uint8_t i = 0; i < 7; i++)
                    cu.ctl[i] = i == 6 && !whole(8) ? 0 : (uint8_t)((p[1 + i] - '0') & 0x3Fu);
                cu.ctl_words = CTL_WORDS;
            }
            break;
        }
        if (letter != 'E' || p[0] == 'A')   /* `E`: only meaningful in V339's update stream, except our
                                      * bot table, which the BLE module waits on until `$` like an
                                      * update line: without it, the module stays busy and drops
                                      * the next frames (bench 2026-12-14) */
            put("$", 1);
        if (boot) {                  /* never waits for the rails: the way back to an update */
            hal_track_power(false);
            hal_enter_bootloader();
        }
    } else {
        return;
    }
    cu.rx_state = RX_IDLE;
    cu.rx_timing = 0;
}
