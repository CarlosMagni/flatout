/* test_car.c - car.c on a PC (make test). The words are the real CU's (../../hw8/app, in its own test harness), put on
 * the rails with the times of ../../hw8/drivers/rails.c, cut by bad contacts, and heard by a chip whose clock is off,
 * whose interrupts are late and whose EEPROM writes stop it.
 * `test_car play <number> <clock %> <words>` (number 0: it is told to be car 7) prints a run for tests/sim.py, which plays it to the real binary. */
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "car.h"
#include "hal.h"

/* words.c */
extern int thr[9], btn[9];
void words_start(bool on);
void words_drive(void);
bool words_say(int value);
void words_controllers(bool fuel);
void words_accessory(void);
rail_word_t words_next(void);

static long failures;
#define CHECK(c) do { if (!(c) && failures++ < 20) printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c); } while (0)

static double U(void)                   /* 0 to 1 */
{
    static uint64_t s = 88172645463325252ull;
    s ^= s << 13, s ^= s >> 7, s ^= s << 17;
    return (double)(s >> 11) / 9007199254740992.0;
}

static void drive(void)                 /* new orders for everybody */
{
    for (int i = 1; i <= 8; i++)
        thr[i] = U() < .3 ? 0 : (int)(U() * 16), btn[i] = U() < .4;
    words_drive();
}

static int whose(const rail_word_t *w)  /* the flashed car this word drives, by its place */
{
    return w->nbits != 9 ? 0 : w->id == 4 ? 5 : w->id == 5 ? 6 : w->id == 8 ? 7 : w->id == 9 ? 8 : 0;
}

static int throttle(const rail_word_t *w)
{
    return (w->bits >> 4 & 1) << 3 | (w->bits >> 5 & 1) << 2 | (w->bits >> 6 & 1) << 1 | (w->bits >> 7 & 1);
}

/* ---- one car on the rails ---- */
#define NEVER 1e18
static struct { double clk, cut_late, irq_late, hold; int lazy; } sim;  /* its clock (1.05 = 5 % fast); us; ms it lives
                                         * without power; % of the passes its main loop misses */
static double t;                        /* us, the CU's clock */
static bool cu_up, pin, alive, irq;     /* rails powered by the CU, at the car; the chip runs; interrupt waiting */
static double down_at, up_at, irq_at, busy, tick_at, t0, boot_at;
static double flip[80];                 /* when the pickups lose contact, find it again, ... */
static int flips, flipped;
static uint8_t ee[3];
static int writes;
static struct { int g, ta; double end; } own;   /* the last word for this car */
static int sent, taken, misread, wrong;  /* orders: for this car; taken; ... with a bit wrong; from no word of its own */
static double motor_on, brake_on, taken_at;
static long passes;

static void main_loop(void)             /* one pass of stm8.c's, and what must hold at every one of them */
{
    struct car was = car;
    car_step();
    passes++;
    if (was.got && car.age <= 1 && (was.age > 1 || car.throttle != was.throttle || car.button != was.button)) {
        /* an order was taken: this car's last word? */
        if (t - own.end > 3000)
            wrong++;
        else if (car.throttle != own.g || (car.keep.eight && car.button != own.ta))
            misread++;
        else
            taken++;
        taken_at = t;
    }
    CHECK(!(car.motor && car.brake));
    if (car.motor)
        motor_on = t;
    if (car.brake)
        brake_on = t;
    CHECK(!car.motor || t - brake_on > 450);    /* dead time: 0.5 ms of a clock 5 % off */
    CHECK(!car.brake || t - motor_on > 450);
    if (!pin && t - down_at > 900)
        CHECK(!car.motor && !car.brake && !car.light);
    CHECK(!car.light || car.trim);
    if (car.still >= STILL)
        for (int i = 0; i < 3; i++)
            if (ee[i] != (&car.keep.number)[i]) {
                CHECK(car.brake && t - motor_on > .9e6);
                ee[i] = (&car.keep.number)[i];
                car.still = 0;
                writes++;
                busy = t + 6300;        /* the chip stands still: one tick and one edge wait, the rest is lost */
                break;
            }
}

static void power_up(void)
{
    memset(&car, 0, sizeof car);
    memcpy(&car.keep, ee, 3);
    car_boot();
    alive = true, irq = false;
    t0 = busy = t;
    tick_at = t + 256 / sim.clk;
    motor_on = brake_on = taken_at = -NEVER;
    rail_edge(!pin, 0);
}

static void line(void)                  /* the pin may have changed */
{
    if (pin == (cu_up && flipped % 2 == 0))
        return;
    pin = !pin;
    *(pin ? &up_at : &down_at) = t;
    if (!alive)
        boot_at = pin ? t + 2000 : NEVER;
    else if (!irq)
        irq = true, irq_at = t + (pin ? 0 : sim.cut_late) + U() * sim.irq_late;
}

static void until(double end)
{
    for (;;) {
        double at = end;
        int what = 0;
#define SOONER(when, n) do { double w_ = (when); if (w_ <= at) at = w_, what = n; } while (0)
        if (flipped < flips)
            SOONER(flip[flipped], 1);
        if (alive) {
            SOONER(fmax(tick_at, busy), 2);
            if (irq)                    /* the edge goes first when both wait */
                SOONER(what == 2 && irq_at > tick_at ? at : fmax(irq_at, busy), 3);
            if (!pin)
                SOONER(down_at + sim.hold * 1000, 4);
        } else {
            SOONER(boot_at, 5);
        }
        t = fmax(t, at);
        if (!what)
            return;
        if (what == 1) {
            flipped++;
            line();
            continue;
        }
        if (what == 2) {
            rail_tick();
            while (tick_at <= t)
                tick_at += 256 / sim.clk;
        } else if (what == 3) {
            t = fmax(t, irq_at);
            irq = false;
            rail_edge(!pin, (uint16_t)((uint8_t)(car.ticks + (t >= tick_at)) << 8 | ((uint64_t)((t - t0) * sim.clk) & 255)));
        } else if (what == 4) {
            alive = false, boot_at = NEVER;
            continue;
        } else {
            boot_at = NEVER;
            power_up();
        }
        busy = fmax(busy, t + 6);
        if (U() * 100 >= sim.lazy)
            main_loop();
    }
}

static void rails(double when, bool on)
{
    until(when);
    cu_up = on;
    line();
}

static double end;                      /* of the last word, us */
static int gap, dips;                   /* of the last word: us, what follows it */
static double dip_us = 40, tail_at, tail_us;    /* a listening dip; the pit lane's cut, after the last bit */
static uint32_t lost;                   /* words (bit = id) that do not reach this car */

static void send(const rail_word_t *w)
{
    for (int j = 0; j < 15; j++)
        if (dips >> j & 1) {            /* the CU lets go of the rails, and nobody holds them */
            rails(end + 2369 + 256 * j, false);
            rails(end + 2369 + 256 * j + dip_us, true);
        }
    double p = end + gap + 1;
    bool hear = !(lost >> w->id & 1);
    if (hear) {
        rails(p - 50, false);
        for (int i = 0; i < w->nbits; i++) {
            rails(p + 101 * i, w->bits >> i & 1);
            rails(p + 101 * i + 51, !(w->bits >> i & 1));
        }
    }
    end = p + 101 * w->nbits;
    rails(end, true);
    if (hear && whose(w) == car.keep.number && car.keep.number) {
        own.g = throttle(w);
        own.ta = w->bits >> 8 & 1;
        own.end = end;
        sent++;
    }
    if (hear && tail_us > 0 && w->nbits == 9) {
        rails(end - 50 + tail_at, false);
        rails(end - 50 + tail_at + tail_us, true);
    }
    gap = w->gap_us;
    dips = w->listen != 0;
    until(end + 2300);
}

static void words(int n)
{
    while (n--) {
        rail_word_t w = words_next();
        send(&w);
    }
}
static void cycles(int n) { words(10 * n); }
static void ms(double d) { cycles((int)(d / 75.1 + 1)); }

static void put_down(int number, bool mode, int trim)   /* a car with this in its EEPROM */
{
    ee[0] = (uint8_t)number, ee[1] = mode, ee[2] = (uint8_t)trim;
    sent = taken = misread = wrong = writes = 0;
    flips = flipped = 0;
    cu_up = pin = true;
    t = end = 1e6;
    up_at = down_at = -1e6;
    gap = 6600, dips = 0;
    own.end = -1e6;
    power_up();
}

static double blink_us(void) { return car.light / 16. / sim.clk; }      /* as a clock without error sees it */
static double period(int number, bool down) { return (down ? 384 : 320) - 8 * (number - 5); }
static bool near(double a, double b, double by) { return fabs(a - b) <= by; }
#define STRAIGHT(g) near(car.motor, 1024 * (g) / 15., 1)

/* ---- tests ---- */

static void test_orders(void)           /* every word of the car is taken, on any clock, and carried out */
{
    for (int number = 5; number <= 8; number++)
        for (sim.clk = .95; sim.clk < 1.06; sim.clk += .025) {
            words_start(true);
            put_down(number, true, 0);
            cycles(4);
            CHECK(sent >= 3 && car.trim);
            for (int k = 0; k < 300; k++) {
                if (k % 7 == 0)
                    drive();
                words(1);
                if (t - own.end > 5000) {
                    CHECK(own.g ? STRAIGHT(own.g) && !car.brake : !car.motor && car.brake);
                    CHECK(near(blink_us(), period(number, own.ta), .002 * 384));
                }
            }
            CHECK(taken == sent && car.lamp);
        }
    sim.clk = 1;
}

static void hear(int bits, int w, double us)    /* a whole word handed to the main loop, `us` after the one before */
{
    car.got_start = (uint16_t)(car.got_start + us);
    car.got_bits = (uint16_t)w;
    car.got = (uint8_t)bits;
    car_step();
}

static void test_trim(void)             /* every clock up to 6 % off, by the arithmetic alone; 0.2 % is asked for */
{
    double worst = 0;
    for (int us = 7510 - 451; us <= 7510 + 451; us++)
        for (int k = 0; k < 8; k++) {
            int late = abs(us - 7510) < 361 ? 90 : 0;           /* the last word, by the CU: not to be believed */
            memset(&car, 0, sizeof car);
            car.keep.number = (uint8_t)(5 + k / 2), car.keep.eight = 1;
            car_boot();
            for (int i = 0; i < 4; i++) {
                CHECK(!car.trim);       /* two words make an interval, three intervals a trim */
                hear(7, 0, i == 3 ? us + late : us);
            }
            car.age = 0, car.button = k & 1;
            car_step();
            worst = fmax(worst, fabs(car.light / 16. * 7510 / us / period(5 + k / 2, k & 1) - 1));
        }
    CHECK(worst < .0011);
    for (int out = -452; out <= 452; out += 904) {              /* 6 % off: not a neighbour */
        memset(&car, 0, sizeof car);
        car_boot();
        for (int i = 0; i < 9; i++)
            hear(7, 0, 7510 + out);
        CHECK(!car.trim);
    }
}

static void test_power_up(void)         /* coasts, dark, until its first word, some 90 ms at most; dark until its first trim */
{
    double worst = 0;
    for (int k = 0; k < 400; k++) {
        int number = 5 + k % 4;
        words_start(true);
        drive();
        words(k % 10);
        put_down(number, true, k & 4 ? 128 : 0);
        for (int i = 0; i < 20 && !taken; i++) {
            CHECK(!car.motor && !car.brake && !car.light);
            words(1);
        }
        worst = fmax(worst, taken_at - 1e6);
        CHECK(car.motor || car.brake);
        words(3);
        CHECK(car.light);
        cycles(2);
        CHECK(!wrong && !writes);
    }
    CHECK(worst > 80e3 && worst < 92e3);
}

static void test_silence(void)          /* rails alive, no word for this car: 340 ms, then motor off and brake */
{
    for (int number = 5; number <= 8; number++)
        for (sim.clk = .95; sim.clk < 1.06; sim.clk += .05) {
            words_start(true);
            put_down(number, true, 0);
            for (int i = 0; i < 100 && (!car.motor || !car.button); i++)
                drive(), cycles(4);
            lost = 1u << (number == 5 ? 4 : number == 6 ? 5 : number == 7 ? 8 : 9);
            while (t - own.end < 310e3) {
                CHECK(car.motor && near(blink_us(), period(number, true), 1));
                words(1);
            }
            while (t - own.end < 362e3)
                words(1);
            CHECK(!car.motor && car.brake && near(blink_us(), period(number, false), 1));    /* its button too */
            lost = 0;
            cycles(1);
            CHECK(car.motor);
        }
    sim.clk = 1;
}

/* Contact lost for `len` ms, clean or with 2 ms of bounce on each side, as in the attack on the protocol. */
static void cut(double from, double len, bool bounce)
{
    flips = flipped = 0;
    double at = from;
    if (bounce)
        while (at < from + 2000 && flips < 30)
            flip[flips++] = at += -log(U() + 1e-12) * 120, flip[flips++] = at += -log(U() + 1e-12) * 120;
    flip[flips++] = at += 1;
    flip[flips++] = at = at + len * 1000;
    if (bounce)
        while (at < from + 4000 + len * 1000 && flips < 78)
            flip[flips++] = at += -log(U() + 1e-12) * 120, flip[flips++] = at += -log(U() + 1e-12) * 120;
}

static void test_cuts(bool print)
{
    static const double len[] = { .06, .3, 1, 5, 20, 60, 150, 300, 330, 400, 1000 };
    int misreads = 0, wrongs[9] = { 0 };
    for (int bounce = 0; bounce < 2; bounce++)
        for (unsigned i = 0; i < sizeof len / sizeof *len; i++)
            for (int number = 5; number <= 8; number++) {
                int N = 300, reboots = 0;
                double wait = 0;
                words_start(true);
                put_down(number, true, 128);
                cycles(3);
                for (int k = 0; k < N; k++) {
                    drive();
                    cycles(2);
                    int g = own.g, odd = misread + wrong;
                    double from = t + U() * 75100, back;
                    cut(from, len[i], bounce);
                    back = flip[flips - 1];
                    double was = t0;
                    sim.hold = k & 1 ? 150 : 2000;      /* the chip outlives the longest cuts, or not */
                    words((int)((from - t) / 7510));
                    while (t < back)
                        words(1);
                    /* the order goes on after the cut if it is young enough and the chip has lived; else the car
                     * coasts, dark, until its next word */
                    if (taken_at < back && t > back + 2000 && t - taken_at < 320e3 && misread + wrong == odd)
                        CHECK(car.throttle == g && (g ? car.motor != 0 : car.brake) && car.light);
                    if (taken_at < back && t > back + 2000 && t - taken_at > 360e3)
                        CHECK(!car.motor && !car.brake && !car.light);
                    reboots += t0 != was;
                    while (taken_at < back && t < back + 200e3)
                        words(1);
                    wait = fmax(wait, taken_at - back);
                    CHECK(taken_at >= back);
                }
                misreads += misread, wrongs[number] += wrong;
                CHECK(wait < 93e3 + 2000);
                CHECK(ee[0] == number && ee[1] == 1);
                if (print)
                    printf("%d %s cuts of %.2f ms, car %d: %d false orders, %d misread, the next one after %.0f ms at "
                           "most, chip restarted %d times\n", N, bounce ? "bouncing" : "clean", len[i], number, wrong,
                           misread, wait / 1000, reboots);
            }
    /* 26 400 cuts. A bounce can turn a bit over in the middle of a word (0.008 % of 1.6 million bouncing cuts), and make up
     * a word with the address of car 5 or 6 (0.002 %); the two in a row of cars 7 and 8, once in those */
    CHECK(misreads <= 12 && wrongs[5] + wrongs[6] <= 4 && wrongs[7] + wrongs[8] == 0);
    flips = flipped = 0;
    sim.hold = 150;
}

static void test_torn_words(void)
{
    /* the rail goes down x us after the end of a word: not good unless it is still up 400 us after the last mid-bit */
    for (int x = -30; x < 600; x += 10) {
        words_start(true);
        put_down(6, true, 128);
        cycles(3);
        thr[6] = 11 - own.g / 2;
        words_drive();
        rail_word_t w = words_next();
        for (; w.id != 5; w = words_next())
            send(&w);
        flip[0] = end + gap + 1 + 909 + x, flip[1] = flip[0] + 3000, flips = 2, flipped = 0;
        int before = taken;
        send(&w);
        CHECK(x > 340 && x < 380 ? true : taken - before == (x > 360));
    }
    /* the rail comes back in the middle of a word: from its third bit on, "car 8, forget your number" is an order for
     * car 5, throttle 3. A start bit needs 1.5 ms of power before it */
    words_start(true);
    put_down(5, true, 128);
    thr[5] = 0;
    words_drive();
    cycles(3);
    CHECK(words_say(15));
    for (int k = 0; k < 40; k++) {
        rail_word_t w = words_next();
        double first = end + gap + 1;
        if (w.id == 6 && w.bits == (7 << 9 | 4 << 4 | 15))
            flip[0] = first - 3000, flip[1] = first + 2 * 101 + 10, flips = 2, flipped = 0;
        send(&w);
        CHECK(car.throttle == 0);
    }
    CHECK(flipped == 2);
    flips = flipped = 0;
}

static void test_pit_lane(void)         /* its 150 us cut: 68 to 71 us after the last mid-bit on a photo, so try wider */
{
    for (sim.clk = .95; sim.clk < 1.06; sim.clk += .025)
        for (tail_at = 52; tail_at <= 140; tail_at += 4)
            for (tail_us = 130; tail_us <= 180; tail_us += 25) {
                words_start(true);
                put_down(5 + (int)(U() * 4), true, 0);
                for (int k = 0; k < 6; k++)
                    drive(), cycles(1);
                CHECK(sent >= 5 && taken == sent);
            }
    tail_us = 0;
    sim.clk = 1;
}

static void test_listening(void)        /* the CU's dips, 40 us, 55 on a stock CU, and an accessory's whole answer */
{
    for (int k = 0; k < 200; k++) {
        sim.clk = .95 + .1 * U();
        dip_us = k & 1 ? 40 : 55;
        words_start(true);
        put_down(5 + k % 4, true, 0);
        for (int i = 0; i < 40; i++) {
            if (dips && k & 2)
                dips = 1 | (int)(U() * 0x8000);
            words(1);
        }
        CHECK(sent >= 3 && taken == sent);
    }
    dip_us = 40;
    sim.clk = 1;
}

static void test_ack(void)              /* an acknowledge in car 8's place is not its word */
{
    words_start(true);
    put_down(8, true, 0);
    cycles(2);
    double gap_max = 0;
    int acks = 0;
    for (int k = 0; k < 200; k++) {
        drive();
        if (k % 2)
            words_accessory();
        for (int i = 0; i < 10; i++) {
            rail_word_t w = words_next();
            acks += w.nbits == 8;
            send(&w);
            gap_max = fmax(gap_max, t - taken_at);
        }
    }
    CHECK(acks > 80 && taken == sent && gap_max < 156e3);
}

static void test_neighbour(void)        /* cars 7 and 8: only right after CAR2 and PG */
{
    for (int us = 6000; us < 90000; us += us < 9000 ? 10 : 500)
        for (int number = 7; number <= 8; number++) {
            memset(&car, 0, sizeof car);
            car.keep.number = (uint8_t)number, car.keep.eight = 1;
            car_boot();
            hear(9, (number == 7 ? 2 : 7) << 6, 0);
            for (int i = 0; i < us / 256; i++)
                rail_tick(), car_step();
            hear(9, 6 << 6 | 9 << 1, us);
            CHECK((car.throttle == 9) == (us >= 7000 && us <= 8000));
        }
    for (int number = 7; number <= 8; number++) {
        words_start(true);
        put_down(number, true, 0);
        cycles(3);
        int before = taken;
        lost = 1u << (number == 7 ? 2 : 7);
        drive();
        cycles(4);
        CHECK(taken == before && sent > before + 2 && !wrong);
        lost = 0;
        cycles(2);
        CHECK(taken > before);
    }
    CHECK(!wrong);
}

static void say(int value)
{
    CHECK(words_say(value));
    cycles(3);
}

static int blinks(void)                 /* of the headlights, in 6 s */
{
    int n = 0;
    for (int k = 0, was = car.lamp; k < 800; k++, was = car.lamp) {
        words(1);
        n += was && !car.lamp;
    }
    return n;
}

static void test_numbers(void)
{
    /* no number: stands still, dark, headlights blinking; only 4-7 give one */
    for (int mode = 0; mode < 2; mode++)
        for (int v = 0; v < 16; v++) {
            words_start(true);
            put_down(0, mode, 128);
            drive();
            ms(400);
            CHECK(!car.motor && car.brake && !car.light && blinks() >= 8);
            say(v);
            int number = v >= 4 && v <= 7 ? v + 1 : 0;
            CHECK(car.keep.number == number);
            int n = blinks();
            CHECK(number ? n == number && car.lamp : n >= 8);
            CHECK(ee[0] == number);
            drive();
            ms(300);
            CHECK(!number == !car.light);
        }
    /* a car that has one: 12-15 make the one it names forget it, nothing else does anything */
    for (int number = 5; number <= 8; number++)
        for (int v = 0; v < 16; v++) {
            words_start(true);
            put_down(number, true, 128);
            thr[number] = 9;
            words_drive();
            ms(300);
            CHECK(words_say(v));
            for (int i = 0; i < 25 && car.keep.number; i++)
                words(1);
            bool gone = v == number + 7;
            CHECK(car.keep.number == (gone ? 0 : number) && !car.motor == gone);
            if (gone) {
                for (int i = 0; i < 25 && ee[0]; i++)
                    cycles(1);
                CHECK(!car.motor && car.brake && !car.light && ee[0] == 0);
                thr[5] = 0;
                words_drive();
                say(4);                 /* and takes the next one */
                ms(2500);
                CHECK(car.keep.number == 5 && ee[0] == 5);
            }
        }
    /* the EEPROM may hold another program's bytes */
    for (int v = 0; v < 256; v++) {
        put_down(v, true, v);
        CHECK(car.keep.number == (v >= 5 && v <= 8 ? v : 0) && car.trim == (v >= 15 && v <= 241 ? v : 0));
    }
}

static void test_ordinary_cu(void)
{
    for (int number = 5; number <= 8; number++) {
        words_start(false);
        put_down(number, true, 0);
        words_controllers(true);        /* TA is the fuel bit here, 1 in every word */
        cycles(12);
        CHECK(car.keep.eight);          /* not yet two rounds */
        cycles(3);
        CHECK(!car.keep.eight);
        ms(400);
        if (number < 7) {
            CHECK(STRAIGHT(number + 2) && !wrong && near(blink_us(), 64 * number, .8));
        } else {
            for (int i = 0; i < 6; i++) {               /* not even for a CU of 8401, which has a word for a car 7 */
                CHECK(!car.motor && car.brake && !car.light);
                thr[7] = 9, btn[7] = i & 1;
                words_drive();
                cycles(1);
            }
        }
        words_start(false);             /* the controllers put down */
        ms(4000);
        CHECK(ee[1] == 0);              /* kept, once it stands */
        words_start(true);
        drive();
        ms(700);                        /* seven idle words, then one of its own */
        CHECK(car.keep.eight && near(blink_us(), period(number, own.ta), .8));
    }
    /* a beacon that never reaches the car (a changer in the wrong place) is no ordinary CU */
    words_start(true);
    put_down(7, true, 0);
    for (int k = 0; k < 3000; k++) {
        rail_word_t w = words_next();
        lost = w.id == 6 && w.bits == (7 << 9 | 4 << 4 | 8) ? 1u << 6 : 0;
        send(&w);
        CHECK(car.keep.eight);
    }
    lost = 0;
}

static void test_eeprom(void)           /* ten minutes of driving and stopping on a clock that drifts by 1 % */
{
    words_start(true);
    put_down(6, false, 0);
    for (int k = 0; k < 8000; k++) {
        if (k % 100 == 0)
            drive();
        if (k % 1000 < 60)
            thr[6] = 0;                 /* a stop of 4.5 s a minute */
        sim.clk = 1 + .01 * k / 8000;
        cycles(1);
    }
    CHECK(ee[1] == 1 && ee[2] && writes >= 4 && writes <= 20);  /* the mode once, the trim every 0.2 % */
    CHECK(near(ee[2], 128 + 18, 5));
    sim.clk = 1;
}

static void test_noise(void)            /* orders that change at every pass, edges at any time: the two transistors */
{
    put_down(5, true, 128);
    for (long k = 0; k < 3000000; k++) {
        if (U() < .5) {
            car.got_bits = (uint16_t)(4 << 6 | (U() < .5) << 5 | (U() < .5 ? 0 : (int)(U() * 16)) << 1 | (U() < .5));
            car.got_start += 7510;
            own.g = car.got_bits >> 1 & 15, own.ta = car.got_bits & 1, own.end = t;
            car.got = 9;
        }
        if (U() < .2)
            cu_up = U() < .7, line();
        until(t + 700 * U() * U() * U());
        main_loop();
    }
    CHECK(!wrong);
}

/* ---- a run for the real binary (tests/sim.py) ---- */

static double printed;
static void trace_edges(const rail_word_t *w)   /* as send(), without a chip: us of the car's clock, 1 = power cut */
{
    double p = end + gap + 1;
#define EDGE(when, on) do { if (cu_up != (on)) { cu_up = (on); printf("%.2f %d\n", ((when) - printed) * sim.clk, !(on)); } } while (0)
    if (dips) {
        EDGE(end + 2369, false);
        EDGE(end + 2369 + dip_us, true);
    }
    EDGE(p - 50, false);
    for (int i = 0; i < w->nbits; i++) {
        EDGE(p + 101 * i, w->bits >> i & 1);
        EDGE(p + 101 * i + 51, !(w->bits >> i & 1));
    }
    end = p + 101 * w->nbits;
    EDGE(end, true);
    if (tail_us > 0 && w->nbits == 9) {
        EDGE(end - 50 + tail_at, false);
        EDGE(end - 50 + tail_at + tail_us, true);
    }
    gap = w->gap_us, dips = w->listen != 0;
}

static void play(int number, double off, int n)
{
    sim.clk = 1 + off / 100;
    words_start(true);
    cu_up = true, gap = 6600, dips = 0, end = printed = 0;
    for (int k = 0; k < n; k++) {
        if (k == 20 && !number)
            words_say(6);
        if (k % 10 == 0 && number) {
            thr[number] = k / 10 & 1 ? 16 - k / 10 : 0, btn[number] = k / 20 & 1;
            words_drive();
        }
        tail_us = k % 40 > 30 ? 150 : 0, tail_at = 70;
        rail_word_t w = words_next();
        trace_edges(&w);
        if (whose(&w) == number && k >= 3) {     /* before, no light: it takes four words to trim it */
            printf("%.2f = %d %d %.3f\n", (end + 2200) * sim.clk, throttle(&w), w.bits >> 8 & 1, period(number, w.bits >> 8 & 1));
        }
    }
}

int main(int argc, char **argv)
{
    sim.clk = 1, sim.cut_late = 4, sim.irq_late = 5, sim.hold = 150, sim.lazy = 10;
    if (argc == 5 && strcmp(argv[1], "play") == 0) {
        play(atoi(argv[2]), atof(argv[3]), atoi(argv[4]));
        return 0;
    }
    test_trim();
    test_orders();
    test_power_up();
    test_silence();
    test_torn_words();
    test_cuts(argc > 1);
    test_pit_lane();
    test_listening();
    test_ack();
    test_neighbour();
    test_numbers();
    test_ordinary_cu();
    test_eeprom();
    test_noise();
    printf(failures ? "%ld FAILED\n" : "all car tests passed (%ld passes of the main loop)\n", failures ? failures : passes);
    return failures != 0;
}
