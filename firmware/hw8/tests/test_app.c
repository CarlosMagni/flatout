/* Host test of the CU logic (app/ without main.c) with a fake board, driven per rail word and per
 * state-machine step (docs/v339-logic.md §8.2 item 10).   make test
 * `test_app frames` prints real frames, checked against RaceLab by tests/racelab_check.py. */
#include <stdio.h>
#include <string.h>
#include "cu.h"

/* ---- fake board ---- */
static uint32_t now_ms;
static bool stall, sent, power, fault, reply_ready, flash_ok;
static rail_word_t loaded;
static uint8_t lamps, buttons, switches, reply_id;
static uint16_t reply_bits;
static controller_input_t ctl[6];
static int boots, standbys, flash_writes;
static uint8_t flash[SETTINGS_SIZE];
static const char *rx;
static char tx[256];
static size_t tx_n;
static sensor_event_t sensor;
static bool sensor_ready;

void hal_init(void) {}
uint32_t hal_millis(void) { return now_ms; }
void hal_watchdog_kick(void) {}
void hal_enter_bootloader(void) { boots++; }
void hal_standby(void) { standbys++; }
bool hal_settings_read(uint8_t b[SETTINGS_SIZE])
{
    if (flash_ok)
        memcpy(b, flash, SETTINGS_SIZE);
    return flash_ok;
}
void hal_settings_write(const uint8_t b[SETTINGS_SIZE])
{
    memcpy(flash, b, SETTINGS_SIZE);
    flash_ok = true;
    flash_writes++;
    now_ms += 25;                       /* a full flash page: ~25 ms stall */
}
int hal_uart_getc(void) { return rx && *rx ? (uint8_t)*rx++ : -1; }
void hal_uart_write(const uint8_t *b, size_t n)
{
    if (tx_n + n < sizeof tx) {
        memcpy(tx + tx_n, b, n);
        tx_n += n;
        tx[tx_n] = 0;
    }
}
void hal_rail_load(const rail_word_t *w) { loaded = *w; }
bool hal_rail_sent(uint8_t *id, uint32_t *end)
{
    if (!sent)
        return false;
    sent = false;
    *id = loaded.id;
    *end = now_ms;
    return true;
}
bool hal_rail_reply(uint8_t *id, uint16_t *bits)
{
    if (!reply_ready)
        return false;
    reply_ready = false;
    *id = reply_id;
    *bits = reply_bits;
    return true;
}
void hal_track_power(bool on) { power = on; }
static bool unarmed;
static uint16_t senses[2];
bool hal_track_armed(void) { return !unarmed; }
void hal_track_senses(uint16_t raw[2]) { raw[0] = senses[0], raw[1] = senses[1]; }
bool hal_track_fault(void) { return fault; }
void hal_track_fault_clear(void) { fault = false; }
void hal_controllers_read(controller_input_t out[6]) { memcpy(out, ctl, sizeof ctl); }
static uint8_t rcv[8];                  /* 0x80 | lane << 4 | throttle: a receiver sends it every cycle; 0 = nothing */
bool hal_receiver_take(uint8_t a, uint8_t *t, bool *l)
{
    *t = rcv[a] & 15u;
    *l = rcv[a] & 0x10u;
    return rcv[a] & 0x80u;
}
uint8_t hal_receivers_present(void) { return 0; }
bool hal_sensor_event(sensor_event_t *e)
{
    if (!sensor_ready)
        return false;
    sensor_ready = false;
    *e = sensor;
    return true;
}
uint8_t hal_buttons(void) { return buttons; }
void hal_lamps(uint8_t m) { lamps = m; }
void hal_beep(uint16_t hz, uint16_t ms) { (void)hz, (void)ms; }
uint8_t hal_switches(void) { return switches; }
void hal_start_pulse(bool on) { (void)on; }

/* ---- what went out on the rails ---- */
typedef struct { uint8_t word, addr, value; } pw_t;
static pw_t pw[8192];                   /* programming words other than the idle word 4 */
static int pw_n;
static uint8_t w_thr[8], w_sw[8], w_ta[8];   /* last controller / pace word per address */
static uint16_t last_act, last_ack;
static rail_word_t last8;               /* the second ACT word, or car 7's in its place */
static int watch = -1, thr3;            /* trace of one address's SW, '-' = track power off */
static char trace[256];
static int trace_n, other_thr;

static void record(const rail_word_t *w)
{
    uint16_t b = w->bits;
    if (w->id == 8)
        last8 = *w;
    if (w->id < 6 || w->id == 7 || (w->id == 8 && w->nbits == 9)) {
        uint8_t a = (uint8_t)((b >> 2 & 1) | (b >> 1 & 1) << 1 | (b & 1) << 2);
        uint8_t t = (uint8_t)((b >> 7 & 1) | (b >> 6 & 1) << 1 | (b >> 5 & 1) << 2 | (b >> 4 & 1) << 3);
        w_thr[a] = t, w_sw[a] = b >> 3 & 1, w_ta[a] = b >> 8 & 1;
        if (a == watch) {
            thr3 += t == 3;
            if (trace_n < 255)
                trace[trace_n++] = power ? (char)('0' + w_sw[a]) : '-';
        } else if (watch >= 0 && a < 6 && t) {
            other_thr++;
        }
    } else if (w->id == 6) {
        if ((b >> 4 & 31) != 4 && pw_n < 8192)
            pw[pw_n++] = (pw_t){ (uint8_t)(b >> 4 & 31), (uint8_t)(b >> 9), (uint8_t)(b & 15) };
    } else if (w->nbits == 8) {
        last_ack = b;
    } else {
        last_act = b;
    }
}

static int count_pw(int from, uint8_t word, int addr, int value)   /* -1 = any */
{
    int n = 0;
    for (int i = from; i < pw_n; i++)
        n += pw[i].word == word && (addr < 0 || pw[i].addr == addr) && (value < 0 || pw[i].value == value);
    return n;
}

/* ---- drive ---- */
static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)

static void word(void)                  /* the driver reports the loaded word sent */
{
    static bool odd;
    record(&loaded);
    now_ms += (odd = !odd) ? 7 : 8;
    sent = !stall;
    cu_poll(now_ms);
}
static void step(void) { do word(); while (loaded.id != 7); }   /* one state-machine step */
static void steps(int n) { while (n-- > 0) step(); }
static void press(uint8_t b) { buttons = b; step(); buttons = 0; step(); }   /* press, release */
static int phase(void) { return cu.state >= 24 ? cu.state - 23 : 0; }

static const char *ask(const char *frame)   /* "frame" without quote / checksum / $ */
{
    static char f[40];
    size_t n = strlen(frame);
    f[0] = '"';
    memcpy(f + 1, frame, n);
    n++;
    if (!strchr("0?I", frame[0])) {
        unsigned s = 0;
        for (size_t i = 2; i < n; i++)
            s += (uint8_t)f[i];
        f[n++] = (char)('0' + (s & 15));
    }
    f[n++] = '$';
    f[n] = 0;
    rx = f;
    tx_n = 0;
    tx[0] = 0;
    word();
    return tx;
}

static void boot(bool fresh_flash)      /* power up and run to the idle state 5 */
{
    if (fresh_flash)
        flash_ok = false;
    stall = fault = reply_ready = sensor_ready = false;
    buttons = switches = 0;
    memset(ctl, 0, sizeof ctl);
    rx = NULL;
    watch = -1;
    now_ms += 1000;
    cu_init();
    for (int i = 0; i < 20 && cu.state != 5; i++)
        step();
}

static void boot_pit_adapter(void)      /* power-up with the pit lane adapter and the fuel switch on */
{
    flash_ok = false;
    stall = fault = reply_ready = sensor_ready = false;
    buttons = 0;
    switches = SW_FUEL_ON;
    memset(ctl, 0, sizeof ctl);
    rx = NULL;
    watch = -1;
    cu_init();
    while (cu.state == 0)
        step();
    reply_id = 0, reply_bits = 0x2001, reply_ready = true;   /* answer after word 0, bit 0 */
    for (int i = 0; i < 5 && cu.state != 5; i++)
        step();
}

/* ---- tests ---- */

#define VERSION_REPLY (TEST_REMAP7 ? "08400<$" : "08401=$")
#define ADDR(slot) (TEST_REMAP7 && (slot) == 5 ? 6 : (slot))   /* the address a slot's word carries */

static void test_words(void)            /* worked examples of docs/v339-physical.md §3.4 */
{
    boot(true);
    ctl[2].throttle = 8;                /* address 2, throttle 8, released, TA 0 */
    while (loaded.id != 2)
        word();
    CHECK(loaded.bits == 0x01A && loaded.nbits == 9 && loaded.gap_us == 6600 && loaded.listen == 1);
    ctl[2].throttle = 0;

    int mark = pw_n;
    CHECK(strcmp(ask("J0492"), "J$") == 0);   /* speed 9 for address 2, twice */
    steps(3);
    CHECK(count_pw(mark, 0, 2, 9) == 2);
    for (int i = 0; i < 20 && cu.state != 5; i++)
        step();
    while (loaded.id != 6)              /* idle word 6: word 4, round robin */
        word();
    CHECK(loaded.nbits == 12 && loaded.gap_us == 6300 && (loaded.bits & 0x1F0) == 0x40);
    while (!(loaded.id == 6 && loaded.bits >> 9 == 3))
        word();
    CHECK(loaded.bits == 0x640);

    step();                             /* back on the cycle boundary (word 7 loaded) */
    ctl[0].throttle = 3, ctl[3].throttle = 1, ctl[1].lane = true;   /* lane alone does not count */
    steps(2);
    CHECK(last_act == 0x09);
    ctl[4].throttle = 2;
    steps(2);
    CHECK(last_act == (0x19 | 1 << 6));
    memset(ctl, 0, sizeof ctl);

    reply_id = 4, reply_bits = 0x2008, reply_ready = true;   /* a reply after word 4 -> ACK on word 9 */
    steps(2);
    CHECK(last_ack == 0x10);
}

static void test_serial(void)
{
    boot(true);
    CHECK(strcmp(ask("0"), VERSION_REPLY) == 0);
    CHECK(strcmp(ask("I"), "II9$") == 0);
    CHECK(strcmp(ask("Z"), "#") == 0);
    CHECK(strcmp(ask("E123"), "E") == 0);
    CHECK(strcmp(ask("?"), "?:000000000000800" "2$") == 0 && strlen(tx) == 19);
    CHECK(strcmp(ask("T0"), "T$") == 0);
    CHECK(strcmp(ask(":50"), ":$") == 0 && cu.exclusion == 5);
    CHECK(strcmp(ask("=10"), "=$") == 0 && cu.rank_mode == 0);
    CHECK(strcmp(ask("=20"), "=$") == 0 && cu.rank_mode == 1);
    rx = "\"J04";                       /* incomplete frame: dropped after 255 ms */
    tx_n = 0;
    word();
    for (int i = 0; i < 40; i++)
        word();
    CHECK(strcmp(ask("0"), VERSION_REPLY) == 0);
}

static void countdown(int *ph, int n)   /* START (armed), START: phases per step from the second */
{
    press(BTN_START);
    CHECK(cu.state == 24 && lamps == ALL_LAMPS && cu.exclusion == 0xFF && cu.cars_held);
    buttons = BTN_START;
    step();
    buttons = 0;
    CHECK(cu.state == 25 && lamps == LAMP(1));
    ph[0] = phase();
    for (int k = 1; k < n; k++) {
        step();
        ph[k] = phase();
        if (k < 70)
            CHECK(cu.exclusion == 0xFF && cu.cars_held);
        if (k == 70)
            CHECK(cu.exclusion == 0 && !cu.cars_held && lamps == ALL_LAMPS);
        if (k == 71)
            CHECK(lamps == LAMP(3));
    }
}

static void test_start(void)
{
    int a[90], b[90];
    boot(true);
    countdown(a, 90);
    CHECK(a[0] == 2 && a[13] == 2 && a[14] == 3 && a[27] == 3 && a[28] == 4 && a[42] == 5);
    CHECK(a[56] == 6 && a[69] == 6 && a[70] == 7 && a[83] == 7 && a[84] == 0);
    boot(true);
    countdown(b, 90);
    CHECK(memcmp(a, b, sizeof a) == 0);   /* no random delay */

    boot(true);                         /* the host's `:` mask is lost at arming */
    ask(":50");
    countdown(b, 72);
    CHECK(cu.exclusion == 0);
}

static void test_false_start(void)
{
    for (int p = 2; p <= 6; p++) {
        boot(true);
        press(BTN_START);
        buttons = BTN_START;
        step();
        buttons = 0;
        while (phase() != p)
            step();
        int mark = pw_n;
        watch = 2, thr3 = 0;
        ctl[2].throttle = 6, ctl[4].throttle = 9;
        step();
        CHECK(phase() == 8);
        ctl[2].throttle = ctl[4].throttle = 0;
        for (int k = 1; k < 13; k++) {
            step();
            CHECK(phase() == 8);
        }
        step();
        CHECK(phase() == 9);
        for (int k = 0; k < 30; k++) {
            step();
            CHECK(phase() == 9 && (lamps == 0 || lamps == LAMP(4)));
        }
        CHECK(count_pw(mark, 11, 2, 1) == 1 && count_pw(mark, 11, -1, -1) == 1);
        CHECK(thr3 == 1);
        press(BTN_START);
        CHECK(phase() == 1);
        watch = -1;
    }
}

static void test_key_setting(void)
{
    boot(true);
    press(BTN_SPEED);
    CHECK(cu.state == 7 && cu.seq_step == 9 && lamps == ALL_LAMPS);
    press(BTN_SPEED), press(BTN_SPEED), press(BTN_SPEED);   /* 10 wraps to 0, 1, 2 */
    CHECK(cu.seq_step == 2);
    int mark = pw_n, writes = flash_writes;
    press(BTN_START);
    for (int k = 0; k < 30 && flash_writes == writes; k++)
        step();
    cu_poll(now_ms);                    /* the 25 ms save is not taken for a stalled rail clock */
    CHECK(loaded.id == 7);
    steps(3);
    CHECK(cu.state == 5 && flash[13] == 2 && flash_writes == writes + 1);
    CHECK(count_pw(mark, 0, -1, 3) == 12);
    bool order = pw_n - mark >= 12;
    for (int i = 0; i < 12 && order; i++)
        order = pw[mark + i].word == 0 && pw[mark + i].addr == i / 2 && pw[mark + i].value == 3;
    CHECK(order);

    press(BTN_BRAKE), press(BTN_BRAKE);   /* 9 -> 10 -> 0: brake value 6 */
    mark = pw_n;
    press(BTN_START);
    steps(25);
    CHECK(count_pw(mark, 1, -1, 6) == 12 && flash[14] == 0);

    press(BTN_FUEL);                    /* opens at 8 - 2 = 6 */
    CHECK(cu.seq_step == 6);
    press(BTN_FUEL);
    mark = pw_n;
    press(BTN_START);
    steps(25);
    CHECK(count_pw(mark, 2, -1, 9) == 12 && cu.cfg.capacity[5] == 9 * FUEL_UNIT);

    writes = flash_writes;              /* ESC cancels, nothing saved */
    press(BTN_SPEED);
    press(BTN_PACE);
    steps(2);
    CHECK(cu.state == 5 && flash_writes == writes);

    press(BTN_SPEED);                   /* no timeout */
    steps(10000);
    CHECK(cu.state == 7);
}

static void test_code(void)
{
    boot(true);
    ctl[1].throttle = 0;
    press(BTN_CODE);
    CHECK(cu.state == 11 && cu.cars_held);
    ctl[3].lane = true;
    step();
    CHECK(cu.state == 12 && cu.target == 3);
    ctl[3].lane = false;
    ctl[1].throttle = 9;                /* held at 0 on the rails */
    watch = 3, trace_n = 0, other_thr = 0;
    steps(30);
    CHECK(other_thr == 0);
    step();                             /* released: address 3's own (released) button again */
    trace[trace_n] = 0;
    CHECK(strcmp(trace, "10101" "-------" "1111111" "0101" "1111111" "1") == 0);
    CHECK(cu.state == 5 && power);
    watch = -1;
}

static void test_fuel(void)
{
    boot_pit_adapter();
    CHECK(cu.pit_adapter && cu.fuel_on && cu.state == 5);
    steps(2);
    CHECK(w_ta[0] == 0);                /* the CU counts fuel: no TA */
    int full = 0, mark = pw_n;
    ctl[0].throttle = 15;
    for (int k = 0; k < 1200 && w_thr[0] != 10; k++) {
        step();
        full += w_thr[0] == 15;
    }
    CHECK(full == 1060 && w_thr[0] == 10);   /* empty at the 1061st cycle, then capped */
    step();
    CHECK(cu.slot[0].fuel == 0 && cu.slot[0].status == 8 && cu.slot[0].tank == 0);
    CHECK(count_pw(mark, 10, 0, 0) == 1);

    sensor = (sensor_event_t){ 0, 0, now_ms }, sensor_ready = true;   /* empty: crossing dropped */
    steps(2);
    CHECK(cu.ev_n == 0);

    ctl[0].throttle = 0, ctl[0].lane = true;   /* pit lane, stopped, button held */
    mark = pw_n;
    reply_id = 0, reply_bits = 0x2004, reply_ready = true;
    steps(2);
    CHECK(cu.slot[0].pit && count_pw(mark, 5, 0, 1) == 1);
    uint16_t f = cu.slot[0].fuel;
    step();
    CHECK(cu.slot[0].fuel == f + REFUEL && w_sw[0] == 1);   /* button hidden while refuelling */
    for (int k = 0; k < 100 && cu.slot[0].fuel != 8 * FUEL_UNIT - 1; k++)
        step();
    ctl[0].lane = false;                /* V339 repeats word 5 = 0 while the button stays held */
    steps(3);
    CHECK(cu.slot[0].fuel == 8 * FUEL_UNIT - 1 && count_pw(mark, 5, 0, 0) == 1);

    boot(true);                         /* no pit lane adapter: TA set, fuel stays full */
    switches = SW_FUEL_ON;
    ctl[0].throttle = 15;
    steps(100);
    CHECK(w_ta[0] == 1 && cu.slot[0].fuel == 8 * FUEL_UNIT - 1);
}

static void test_grid_fuel(void)
{
    static const uint8_t want[7] = { 12, 10, 8, 6, 4, 2, 14 };
    boot_pit_adapter();
    press(BTN_START);
    CHECK(cu.state == 24 && cu.slot[1].tank == 14);
    for (int i = 0; i < 7; i++) {
        ctl[1].lane = true;
        step();
        ctl[1].lane = false;
        step();
        CHECK(cu.slot[1].tank == want[i]);
    }
}

static void test_j(void)
{
    boot(true);
    press(BTN_START);
    buttons = BTN_START;
    step();
    buttons = 0;
    steps(3);
    CHECK(strcmp(ask("J0451"), "J$") == 0 && cu.state == 8);   /* word 0, address 2 */
    steps(21);
    CHECK(cu.state == 9);
    step();
    CHECK(cu.state == 4);

    int mark = pw_n, writes = flash_writes;
    ask("J0450");                       /* repeat 0: sent once */
    ask("J1451");
    steps(30);
    CHECK(count_pw(mark, 0, 2, 5) == 1 && count_pw(mark, 1, 2, 5) == 1);
    CHECK(flash_writes == writes);      /* nothing changed: no flash write */
}

static void test_laps(void)
{
    boot(true);
    uint32_t t0 = now_ms;
    int mark = pw_n;
    sensor = (sensor_event_t){ 1, 0, t0 }, sensor_ready = true;
    steps(6);
    CHECK(cu.car[1].seen && cu.car[1].laps == 0);
    sensor = (sensor_event_t){ 1, 0, t0 + 400 }, sensor_ready = true;
    steps(8);
    CHECK(cu.car[1].laps == 0);
    CHECK(!(cu.lane_bits & 2));
    sensor = (sensor_event_t){ 1, 1, t0 + 1000 }, sensor_ready = true;   /* this lap on lane B */
    steps(2);
    CHECK(cu.car[1].laps == 1 && cu.car[1].best == 1000);
    CHECK(cu.lane_bits == 2);           /* car 1's lane at its last crossing, for the host */
    CHECK(count_pw(mark, 8, 1, 1) == 1 && count_pw(mark, 6, 1, 1) == 1);

    char want[20];
    uint32_t t = t0 - cu.clock0;
    for (int k = 0; k < 3; k++, t += k == 1 ? 400 : 600) {
        uint8_t b[11] = { '?', '2' };
        for (int i = 0; i < 4; i++)
            b[2 + 2 * i] = (uint8_t)('0' + (t >> (24 - 8 * i) & 15)), b[3 + 2 * i] = (uint8_t)('0' + (t >> (28 - 8 * i) & 15));
        b[10] = '1';
        unsigned s = 0;
        for (int i = 1; i < 11; i++)
            s += b[i];
        snprintf(want, sizeof want, "%.11s%c$", (char *)b, '0' + (s & 15));
        CHECK(strcmp(ask("?"), want) == 0);
    }
    CHECK(strncmp(ask("?"), "?:", 2) == 0);

    ask(":40");                         /* address 2 excluded: not logged */
    sensor = (sensor_event_t){ 2, 0, now_ms }, sensor_ready = true;
    steps(2);
    CHECK(cu.ev_n == 0);
}

static void test_pace(void)
{
    boot(true);
    uint8_t a = w_thr[7];
    step();
    CHECK((a == 4 && w_thr[7] == 12) || (a == 12 && w_thr[7] == 4));
    press(BTN_PACE);
    CHECK(cu.state == 23);
    step();                             /* the word built before the press went out */
    a = w_thr[7];
    step();
    CHECK((a == 7 && w_thr[7] == 15) || (a == 15 && w_thr[7] == 7));
    press(BTN_PACE);
    CHECK(cu.state == 5);
}

static void test_t_quirk(void)          /* `T2` during the countdown re-arms after lights out */
{
    boot(true);
    press(BTN_START);
    buttons = BTN_START;
    step();
    buttons = 0;
    ask("T2");
    while (cu.state != 5)
        step();
    steps(2);
    CHECK(cu.state == 24);
}

static void test_ctl_table(void)        /* docs/bot-protocol.md example and its expiry */
{
    static const uint8_t thr[6] = { 7, 8, 5, 12, 0, 15 };
    boot(true);
    for (int i = 0; i < 6; i++)
        ctl[i].throttle = 7;
    steps(2);
    CHECK(w_thr[1] == 7);
    const char *r = ask("C008150<0P0?0");
    CHECK(strcmp(r, "C$") == 0 && rx[-2] == '9');   /* the doc's checksum */
    int n[6] = { 0 };
    for (int k = 0; k < 15; k++) {
        step();
        for (int i = 0; i < 6; i++)
            n[i] += w_thr[ADDR(i)] == thr[i] && (i != 1 || w_sw[1] == 0);
    }
    for (int i = 1; i < 6; i++)
        CHECK(n[i] == 10);              /* 60 controller words = 10 cycles */
    CHECK(n[0] == 15 && w_thr[1] == 7 && w_sw[1] == 1);
}

static void test_host_keeps_awake(void)   /* ours: any frame from the app reloads the idle timeout */
{
    boot(true);
    cu.idle = 5;
    ask("?");
    CHECK(cu.idle == IDLE_CYCLES);
    cu.idle = 5;
    ask("X");                           /* unknown letter: `#`, no reload */
    CHECK(cu.idle <= 5);
}

static void test_ctl_stream(void)       /* the same table as "EA" + one char per address (BLE module) */
{
    static const uint8_t thr[6] = { 7, 8, 5, 12, 0, 15 };
    boot(true);
    for (int i = 0; i < 6; i++)
        ctl[i].throttle = 7;
    steps(2);
    /* C008150<0P0?0 as chars: none, 8 + lane (16), 5, 12, held 0 (32), 15; then a pad */
    const char *r = ask("EA0H5<P?0");
    CHECK(strcmp(r, "E$") == 0);        /* echo + `$`: the module frees itself at `$` */
    int n[6] = { 0 };
    for (int k = 0; k < 15; k++) {
        step();
        for (int i = 0; i < 6; i++)
            n[i] += w_thr[ADDR(i)] == thr[i] && (i != 1 || w_sw[1] == 0);
    }
    for (int i = 1; i < 6; i++)
        CHECK(n[i] == 10);
    CHECK(n[0] == 15 && w_thr[1] == 7 && w_sw[1] == 1);
}

/* ---- car 7: the 7th `C` entry, address 6 in the place of the second ACT word ---- */

static const char *word8(int cycles)    /* what stood there, one char per cycle: '-' ACT, else car 7's throttle */
{
    static char s[64];
    int n = 0;
    for (; n < cycles; n++) {
        do word(); while (loaded.id != 3);
        CHECK(last8.nbits == 7 ? last8.gap_us == 6800 : last8.nbits == 9 && last8.gap_us == 6600 && (last8.bits & 7) == 3);
        CHECK(last8.listen == 1);
        s[n] = last8.nbits == 7 ? '-' : "0123456789abcdef"[w_thr[6]];
    }
    s[n] = 0;
    return s;
}

static void test_car7(void)
{
    boot(true);
    ctl[3].throttle = 9;
    CHECK(strcmp(word8(4), "----") == 0 && last8.bits == (8 | 1 << 6));
    ask("C008150<0P0?0");               /* six entries: the checksum and `$` in the 7th's place are not one */
    CHECK(strcmp(word8(12), "------------") == 0);

    CHECK(strcmp(ask("C00000000000081"), "C$") == 0);   /* 8 + lane button: the word of docs/ghost-car-research.md */
    CHECK(strcmp(word8(1), "8") == 0 && last8.bits == 0x013);
    CHECK(strcmp(word8(21), "888888888" "0000000000" "--") == 0 && w_sw[6] == 1);   /* 10 cycles like the others, stop */

    ask("C000000000000P0");             /* held at 0: a word as long as the host drives it */
    CHECK(strcmp(word8(3), "000") == 0);
    ask("C000000000000?0");
    ctl[1].throttle = 2;
    CHECK(strcmp(word8(3), "fff") == 0 && last_act == 0x0A);   /* the first ACT word: cars 1-6 and their parity only */
    ask("C000000000000");               /* six entries hand it back */
    CHECK(strcmp(word8(12), "0000000000--") == 0 && w_thr[3] == 9);
    CHECK(strcmp(ask("C000000000000?000"), "C") == 0 && cu.ctl[6] == 0);   /* eight entries: dropped */
    rx = "\"C0080000000008\"?$";        /* six entries whose `$` was lost, then a poll: as long as seven */
    word();
    CHECK(cu.rx_len == 16 && cu.ctl[1] == 8 && cu.ctl[6] == 0);

    ask("EA0000007");                   /* through the BLE module */
    CHECK(strcmp(word8(2), "77") == 0);
    ask("EA0000000"), word8(12);
    ask("EA000000");                    /* no 7th char: not the checksum either */
    CHECK(cu.ctl[6] == 0 && strcmp(word8(1), "-") == 0);
}

static void test_car7_start(void)       /* the lights hold it, its throttle is no false start, off with the others */
{
    boot(true);
    press(BTN_START);
    buttons = BTN_START;
    step();
    buttons = 0;
    for (int k = 0; k < 90 && phase() != 7; k++) {
        ask("C000000000000?0");
        step();
        CHECK(phase() == 7 || (phase() >= 2 && phase() <= 6 && w_thr[6] == 0 && w_sw[6] == 1));
    }
    CHECK(phase() == 7);
    step();
    CHECK(w_thr[6] == 15);
}

/* CODE x n, then the lane button of `slot`, told by a single frame: the rails' power cut takes a host on the radio
 * with it, so its table has expired before the last clicks. SW of the slot's address on the rails, until released */
static void code_trace(int slot, int n, char out[256])
{
    char f[] = "C00000000000000";
    f[1 + 2 * slot] = 'P', f[2 + 2 * slot] = '1';
    boot(true);
    while (n--)
        press(BTN_CODE);
    CHECK(cu.state == 11);
    watch = ADDR(slot), trace_n = 0, other_thr = 0;
    ask(f);
    steps(60);
    CHECK(cu.state == 5 && power && !other_thr);
    watch = -1;
    while (trace_n && trace[trace_n - 1] == '1')
        trace_n--;
    memcpy(out, trace, (size_t)trace_n);
    out[trace_n] = 0;
}

static void test_code_to_6(int slot)    /* the clicks on address 6's word, as on address 3's: normal car, ghost, pace */
{
    char a[256], b[256];
    for (int n = 1; n <= 3; n++) {
        code_trace(3, n, a);
        code_trace(slot, n, b);
        CHECK(strcmp(a, b) == 0 && strlen(a) == 12 + 11u * (unsigned)n);
    }
    if (slot != 6)
        return;
    CHECK(strcmp(word8(40), "0000000000000000000000000000000000000000") == 0);   /* 3 s, until the radio is back */
    steps(255);
    CHECK(strcmp(word8(1), "-") == 0);
}

static void test_car7_pit(void)         /* accessory replies after its word: address 6, as after the ACT word */
{
    static const uint8_t type[] = { 1, 3, 4 };   /* pit entry, penalty from throttle 11 on, penalty: at the finish line */
    for (int n = 0; n < 3; n++) {
        boot_pit_adapter();
        steps(12);                      /* the detection window is over */
        cu.fuel_on = 1;
        int mark = pw_n;
        for (int k = 0; k < 3; k++) {
            ask("C000000000000?0");
            if (k == 1)
                reply_id = 8, reply_bits = (uint16_t)(0x2000 | type[n] << 2 | 1), reply_ready = true;
            step();
        }
        CHECK(w_thr[6] == 15 && last_ack == 0x40 && cu.car[6].seen);
        CHECK(cu.penalty == 0 && cu.slot[6].pit == 0);   /* nothing could end them */
        CHECK(count_pw(mark, 10, 6, -1) == 0 && count_pw(mark, 5, 6, -1) == 0);
    }
}

static void test_car7_short(void)       /* a short circuit takes the host's radio with it: car 7 has a word all along */
{
    boot(true);
    ask("C000000000000?0");
    step();
    fault = true;
    word();
    CHECK(!power);
    int k = 0;
    for (; k < 200 && !power; k++)
        step();
    CHECK(k > 60 && power);             /* ~7 s without the host */
    CHECK(strcmp(word8(40), "0000000000000000000000000000000000000000") == 0);
    steps(255);
    CHECK(strcmp(word8(1), "-") == 0);
    fault = true;                       /* nothing drives it: a short gives it no word */
    word();
    for (k = 0; k < 200 && !power; k++)
        step();
    CHECK(strcmp(word8(3), "---") == 0);
}

static void test_remap7(void)           /* TEST_REMAP7: slot 5 speaks as address 6, both ACT words stay */
{
    boot(true);
    ctl[5].throttle = 9, ctl[5].lane = true;
    w_thr[5] = 0xFF;                    /* no word carries address 5 any more */
    CHECK(strcmp(word8(4), "----") == 0 && last8.bits == (0x20 | 1 << 6) && last_act == last8.bits);
    CHECK(w_thr[6] == 9 && w_sw[6] == 0 && w_thr[5] == 0xFF);
    w_thr[5] = 0;
    test_code_to_6(5);
    boot(true);                         /* a 7th entry changes nothing here */
    ask("C000000000000?0");
    CHECK(strcmp(word8(2), "--") == 0 && w_thr[6] == 0);
}

static void test_stall(void)            /* the rails never report a word: serial, GB, SM still run */
{
    boot(true);
    stall = true;
    rx = "\"0$";
    tx_n = 0;
    for (int i = 0; i < 12; i++)
        cu_poll(++now_ms);
    CHECK(strcmp(tx, VERSION_REPLY) == 0);
    rx = "\"?$";
    tx_n = 0;
    for (int i = 0; i < 12; i++)
        cu_poll(++now_ms);
    CHECK(strncmp(tx, "?:", 2) == 0 && strlen(tx) == 19);

    cu_init();
    for (int i = 0; i < 3000; i++)
        cu_poll(++now_ms);
    CHECK(cu.state == 5);

    int b = boots;
    rx = "\"GB2$";
    tx_n = 0;
    for (int i = 0; i < 12; i++)
        cu_poll(++now_ms);
    CHECK(strcmp(tx, "G$") == 0 && boots == b + 1 && !power);
    stall = false;
}

static void test_fault(void)            /* overcurrent: 7.5 s countdown, power back cars held */
{
    boot(true);
    fault = true;
    step();
    CHECK(!power && cu.state <= 5);
    steps(5);
    CHECK(!power && lamps == 0x0F);     /* pattern 30 = L1..L4 */
    CHECK(ask("?")[10] == ':');         /* phase 10: RaceLab's short-circuit event */
    steps(83);                          /* ~445 ticks: pattern 3 not reached */
    CHECK(!power);
    steps(5);
    CHECK(power && cu.cars_held);
    CHECK(ask("?")[10] == ';');         /* phase 11 while the cars are held */
    steps(10);
    CHECK(power && !cu.cars_held && (lamps & LAMP(3)));
    CHECK(ask("?")[10] == '0');
}

static void test_senses(void)           /* `?` bytes 15-16: raw senses, one nibble each; unprotected: phase 10 */
{
    boot(true);
    senses[0] = 0x123, senses[1] = 0xABC;
    static const char want[6][3] = { "03", "12", "21", "3<", "4;", "5:" };
    for (int k = 0; k < 6; k++) {
        const char *f = ask("?");
        CHECK(strlen(f) == 19 && f[15] == want[k][0] && f[16] == want[k][1]);
    }
    cu.lane_bits = 0x25;                /* k 6-7: cars 0, 2 and 5 last crossed on sensor B */
    CHECK(ask("?")[16] == '5' && ask("?")[16] == '2');
    senses[0] = 0x456;                  /* latched at k = 0 only */
    CHECK(ask("?")[16] == '6');
    senses[0] = senses[1] = 0;
    unarmed = true;
    CHECK(ask("?")[10] == ':');         /* rails kept off by the driver: phase 10, as a short circuit */
    unarmed = false;
    CHECK(ask("?")[10] == '0');
}

static void test_idle(void)
{
    boot(true);
    int s = standbys;
    steps(15590);
    CHECK(standbys == s);
    steps(20);
    CHECK(standbys > s);
}

static void frames(void)                /* for tests/racelab_check.py */
{
    boot(true);
    printf("%s\n", ask("0"));
    printf("%s\n", ask("?"));
    press(BTN_START);
    buttons = BTN_START;
    step();
    buttons = 0;
    printf("%s\n", ask("?"));
    boot(true);
    sensor = (sensor_event_t){ 2, 0, cu.clock0 + 226287 }, sensor_ready = true;
    steps(2);
    printf("%s\n", ask("?"));
}

static void test_receiver_hold(void)    /* ours: a missed receiver word is the last one again, RX_HOLD cycles at most */
{
    boot(true);
    rcv[3] = 0x80 | 9;                  /* never a throttle 0 yet: going quiet may be how it says "released" */
    steps(3);
    rcv[3] = 0;
    steps(2);
    CHECK(w_thr[3] == 0);
    rcv[3] = 0x80;
    steps(2);
    for (int missed = 1; missed <= (int)RX_HOLD; missed++) {
        rcv[3] = 0x80 | 0x10 | 9;       /* throttle 9, lane button down */
        steps(2);
        rcv[3] = 0;
        for (int i = 0; i < missed; i++) {
            step();
            CHECK(w_thr[3] == 9 && w_sw[3] == 0);   /* neither a brake nor a lost lane change */
        }
    }
    steps(2);
    CHECK(w_thr[3] == 0 && w_sw[3] == 1);   /* a controller that is gone */
    rcv[3] = 0x80 | 4;
    steps(2);
    CHECK(w_thr[3] == 4);
    rcv[3] = 0x80;                      /* a released trigger is taken at once */
    steps(2);
    CHECK(w_thr[3] == 0);
    rcv[3] = 0;
}

int main(int argc, char **argv)
{
    if (argc > 1 && strcmp(argv[1], "frames") == 0) {
        frames();
        return 0;
    }
    test_words();
    test_serial();
    test_start();
    test_false_start();
    test_key_setting();
    test_code();
    test_fuel();
    test_grid_fuel();
    test_j();
    test_laps();
    test_pace();
    test_t_quirk();
    test_ctl_table();
    test_ctl_stream();
    test_receiver_hold();
    test_host_keeps_awake();
    if (TEST_REMAP7) {
        test_remap7();
    } else {
        test_car7();
        test_car7_start();
        test_code_to_6(6);
        test_car7_pit();
        test_car7_short();
    }
    test_stall();
    test_fault();
    test_senses();
    test_idle();
    printf(failures ? "%d FAILED\n" : "all app tests passed\n", failures);
    return failures != 0;
}
