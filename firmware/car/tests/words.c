/* words.c - for test_car.c: the words of the real CU code, driven by its own test harness (a file apart, the harness
 * has names of its own). */
#define main cu_tests
#include "../../hw8/tests/test_app.c"
#undef main
#include <stdlib.h>

int thr[9], btn[9];                     /* what the drivers of cars 5-8 hold */
static bool eight;                      /* eight-car mode */
static int idles;

static bool new_cu(void) { return atoi(CU_VERSION) >= 8402; }

static uint16_t order(int a, int sw, int g, int ta)     /* A2 A1 A0 SW G3 G2 G1 G0 TA, first one lowest */
{
    return (uint16_t)((a >> 2 & 1) | (a & 2) | (a & 1) << 2 | sw << 3 | (g & 8) << 1 | (g & 4) << 3 | (g & 2) << 5
                      | (g & 1) << 7 | ta << 8);
}

static rail_word_t on_rails(void)       /* the word now on the rails */
{
    rail_word_t w = loaded;
    if (!eight || new_cu())
        return w;
    /* a CU before 8402 has no eight-car mode: the contract's table, in the places of the real cycle */
    int car = w.id == 4 ? 5 : w.id == 5 ? 6 : w.id == 8 ? 7 : w.id == 9 && w.nbits != 8 ? 8 : 0;
    if (car) {
        bool go = !cu.cars_held;
        w.bits = order(car < 7 ? car - 1 : 6, car != 6, go * thr[car], go * btn[car]);
        w.nbits = 9, w.gap_us = 6600;
    } else if (w.id == 6 && (w.bits >> 4 & 31) == 4 && w.bits >> 9 < 6 && ++idles % 7 == 0) {
        w.bits = 7 << 9 | 4 << 4 | 8;
    }
    return w;
}

static rail_word_t said[4];             /* words that went by while the CU read a frame */
static int n_said;
static char table[16];                  /* the app's last orders, sent again every 0.3 s: the CU forgets them after 0.75 */
static int since;

static const char *frame(const char *f)
{
    if (n_said < 4)
        said[n_said++] = on_rails();
    return ask(f);
}

rail_word_t words_next(void)
{
    if (*table && ++since % 40 == 0)
        frame(table);
    rail_word_t w = said[0];
    if (n_said) {
        memmove(said, said + 1, sizeof said - sizeof *said);
        n_said--;
    } else {
        w = on_rails();
        word();
    }
    return w;
}

void words_start(bool on)               /* the CU's power-up, in or out of eight-car mode */
{
    boot(true);
    eight = on, idles = n_said = since = *table = 0;
    if (on && new_cu())
        frame("J6?11");                 /* word 22, address 7, value 1 */
}

void words_drive(void)                  /* thr and btn, as the app sends them */
{
    strcpy(table, "EA12345678");
    for (int i = 1; i <= 8; i++)
        table[1 + i] = (char)('0' + (thr[i] ? thr[i] : 32) + 16 * btn[i]);
    if (!eight)
        table[9] = 0;                   /* seven cars */
    frame(table);
}

bool words_say(int value)               /* the app's J frame: command 4, address 7, sent twice */
{
    char f[8] = { 'J', '4', '>', (char)('0' + value), '2', 0 };
    return strcmp(frame(f), "J$") == 0;
}

void words_controllers(bool fuel)       /* wired ones: throttles 3 to 8, every other button; and the fuel switch */
{
    switches = fuel ? SW_FUEL_ON : 0;
    for (int i = 0; i < 6; i++)
        ctl[i].throttle = (uint8_t)(3 + i), ctl[i].lane = i & 1;
}

void words_accessory(void)              /* has answered: the CU acknowledges in car 8's place */
{
    reply_id = 4, reply_bits = 0x2008, reply_ready = true;
}
