/* car.c - see car.h. "The contract" below is ../hw8/docs/eight-cars.md.
 *
 * On the rails (../hw8/docs/v339-physical.md 3.2-3.4): powered between words; a word = a start bit 1 and 7 to 12 data
 * bits of 101 us, 1 = powered then cut at mid-bit, 0 = the reverse. So every bit has an edge at its middle, 101 us
 * after the one before, whose direction is the bit. */
#include "car.h"

#define MID_MIN 75u                  /* us, half way: the edge between two equal bits comes 50 us after a mid-bit */
#define MID_MAX 128u                 /* the word is over */
#define CHECK 400                    /* and good if the rail is up this long after its last bit */
#define DIP 60u                      /* a shorter cut is the CU listening to accessories */
#define QUIET 8                      /* ticks: more than 1.5 ms of power before a start bit, or it may be mid-word */
#define DEAD 2                       /* ticks: more than 250 us without power is no word (101 us) and no pit lane (150) */

#define WORD 7510u                   /* us from start edge to start edge */
#define SIX 451u                     /* 6 % of it */
#define OTHER 8                      /* car.before */
#define NONE 9

#define LATE 166                     /* 340 ms: four orders missed, between two cycles */
#define ROUNDS 14                    /* two rounds of the CU's idle programming words */
#define BOTH_OFF 3                   /* ticks, so 0.5 ms at least. On a sister board the motor transistor let go 29 us
                                      * after its pin, and stm8.c may wait 64 us for the end of a PWM period: 5 times
                                      * that, and nothing next to an order every 75 ms */
enum { COAST, DRIVE, BRAKE };

/* Throttle 0-15 to on-time. Straight for now: Carrera's own curve is not published, and T1 lets go late, so the motor
 * gets more than this says at the low end. To be drawn again from a measured car. */
static const uint16_t duty[16] = { 0, 68, 137, 205, 273, 341, 410, 478, 546, 614, 683, 751, 819, 887, 956, 1024 };

struct car car;

/* ---- interrupts: edges to words ---- */

static void word_end(uint16_t us)     /* signed: a tick served after an edge that followed it is older than car.last */
{
    if (car.n && (int16_t)(us - car.last) >= CHECK) {
        if (!car.cut) {              /* down here: torn by a cut */
            car.got_bits = car.bits;
            car.got_start = car.start;
            car.got = (uint8_t)(car.n - 1);     /* 0, a listening dip: nothing has happened */
        }
        car.n = 0;
    }
}

void rail_edge(uint8_t cut, uint16_t us)
{
    uint16_t dt;
    word_end(us);
    if (cut == car.cut)              /* a pulse shorter than the interrupt */
        return;
    car.cut = cut;
    if (car.n) {
        dt = us - car.last;
        if (dt >= MID_MIN && dt <= MID_MAX && car.n < 16) {
            car.bits = car.bits << 1 | cut;
            car.n++;
            car.last = us;
        }                            /* later edges: the word is over, word_end has the last say */
    } else if (cut && car.up >= QUIET) {
        car.n = 1;
        car.bits = 0;
        car.start = car.last = us;
    }
    if (cut) {
        car.fell = us;
    } else {
        if (car.low >= DEAD || (uint16_t)(us - car.fell) >= DIP)
            car.up = 0;
        car.low = 0;
    }
}

void rail_tick(void)
{
    car.ticks++;
    word_end((uint16_t)car.ticks << 8);
    if (!car.cut) {
        if (car.up < QUIET)
            car.up++;
    } else if (car.low < DEAD) {
        car.low++;
    }
}

/* ---- main loop: words to orders ---- */

/* This chip's clock (5 % off at worst) against the CU's: the middle of the last three intervals, so that one word sent
 * late does not count. Kept as (us - 6998) / 4: 0.05 % a step in one byte. */
static void measure(uint16_t c)
{
    uint16_t a = car.gap[0], b = car.gap[1];
    if ((uint16_t)(c - (WORD - SIX)) > 2 * SIX)
        return;
    car.gap[0] = b;
    car.gap[1] = c;
    if (!a)
        return;
    if (a > b ? c < b : c > b)       /* c on the far side of b: b is the middle, else c or a */
        c = b;
    else if (a > b ? c > a : c < a)
        c = a;
    car.trim = (uint8_t)((c - 6996u) >> 2);
    if ((uint8_t)(car.trim - car.keep.trim + 3) > 6)    /* 0.2 % is worth one of the EEPROM's 100 000 writes */
        car.keep.trim = car.trim;
}

/* A programming word, one every 75 ms: V0 V1 V2 V3 C0-C4 A0 A1 A2, V0 = bit 11; 0x27 = command 4, address 7.
 * The two rounds without a beacon must be heard whole: when a word went by unheard it may have been that one, and two
 * beacons lost on the changers would stop cars 7 and 8 in the middle of a race. */
static void programming(uint16_t w)
{
    uint8_t who = (uint8_t)(5 + (w >> 11 & 1) + (w >> 9 & 2));
    if (car.prog > 50)
        car.idle = 0;
    car.prog = 0;
    if (w == 0x127) {                /* value 8, the beacon */
        car.keep.eight = 1;
        car.idle = 0;
    } else if ((w & 0x3FF) == 0x227) {          /* 4-7: you are car 5-8 */
        if (!car.keep.number) {
            car.keep.number = who;
            car.tell = (uint8_t)(2 * who + 4);
        }
    } else if ((w & 0x3FF) == 0x327) {          /* 12-15: car 5-8, forget it */
        if (car.keep.number == who)
            car.keep.number = car.throttle = 0;     /* and stands still, now */
    } else if ((w & 0xF8) == 0x20 && (w & 7) != 7 && ++car.idle >= ROUNDS) {
        car.keep.eight = 0;          /* an ordinary CU */
    }
}

static void word(void)
{
    uint16_t w = car.got_bits, start = car.got_start, dt = start - car.before_start;
    uint8_t n = car.got, a = OTHER, before = OTHER, number = car.keep.number;
    car.got = 0;
    if ((n == 10 && (w & 1)) || (n == 11 && (w & 3) == 2)) {
        w >>= n - 9;                 /* the pit lane's cut, some 70 us after the last bit, heard as one bit more, or two */
        n = 9;
    }
    if (n != 12 && (uint8_t)(n - 7) > 2)        /* no word has that many bits */
        return;
    if (car.before != NONE) {
        measure(dt);
        if (dt >= 7000 && dt <= 8000)
            before = car.before;
    }
    if (n == 12)
        programming(w);
    if (n == 9) {                    /* A2 A1 A0 SW G3 G2 G1 G0 TA, A2 = bit 8 */
        a = (uint8_t)(w >> 6);
        /* cars 7 and 8 share address 6: which one, the word before tells. An ordinary CU does not drive them */
        if (number < 7 ? a == (uint8_t)(number - 1) : a == 6 && car.keep.eight && before == (number == 7 ? 2 : 7)) {
            car.throttle = w >> 1 & 15;
            car.button = w & 1;
            car.age = car.quiet = 0;
        }
    }
    car.before = a;
    car.before_start = start;
}

static uint8_t blink(void)           /* of the infrared LED, steps of 8 us; the contract's table */
{
    uint8_t number = car.keep.number;
    if (!number)
        return 0;
    if (car.keep.eight)
        return (uint8_t)((car.button && car.age < LATE ? 48 : 40) + 5 - number);
    return number == 5 ? 40 : number == 6 ? 48 : 0;     /* a stock car 5 or 6. 7 and 8 would be read as car 5 */
}

void car_boot(void)
{
    if ((uint8_t)(car.keep.number - 5) > 3)
        car.keep.number = 0;
    if ((uint8_t)(car.keep.trim - 15) > 226)
        car.keep.trim = 0;
    car.trim = car.keep.trim;
    car.before = NONE;
    car.age = 255;                   /* no order yet: coasts, does not brake behind a changer that reset the chip */
}

void car_step(void)
{
    uint8_t dead = car.low >= DEAD, want, k;
    if (car.got)
        word();
    while (car.seen != car.ticks) {
        car.seen++;
        if (car.off < 255)
            car.off++;
        if ((uint8_t)(car.seen - (uint8_t)(car.before_start >> 8)) > 100)
            car.before = NONE;       /* 25 ms: before the 16-bit clock comes round */
        if (!(car.seen & 7)) {
            if (car.age < 255)
                car.age++;
            if (!dead && car.quiet < 255)
                car.quiet++;
            if (car.prog < 255)
                car.prog++;
        }
        if (!car.seen) {
            car.beat++;
            if (car.still < 255)
                car.still++;
            if (car.tell && !(car.beat & 3))
                car.tell--;
        }
    }

    want = dead ? COAST
         : car.age < LATE ? (car.throttle ? DRIVE : BRAKE)
         : car.quiet < LATE ? COAST : BRAKE;     /* just powered up, or back from a long cut: no brake yet */
    if (want != car.on) {
        if (car.on) {                /* both transistors on would short the rails: first none */
            car.on = COAST;
            car.off = 0;
        } else if (car.off >= BOTH_OFF) {
            car.on = want;
        }
    }
    car.motor = car.on == DRIVE ? duty[car.throttle] : 0;
    car.brake = car.on == BRAKE;
    if (!car.brake)
        car.still = 0;

    k = want == COAST || !car.trim ? 0 : blink();
    /* k x 8 us x 16, less or more by the trim: 140/256 = 1024 x 4 / 7510 */
    car.light = (uint16_t)(k * (uint16_t)(1024 + (((int16_t)(car.trim - 128) * 140 + 128) >> 8))) >> 3;

    k = car.keep.number;
    car.lamp = k ? car.tell >= 2 * k || !(car.tell & 1) : (car.beat & 4) != 0;
}
