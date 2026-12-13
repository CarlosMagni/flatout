/* main.c - superloop, no RTOS: the rail driver paces the CU (one word step per word sent, cu_poll),
 * the hard real-time parts (bits, reply sampling, overcurrent cut) live in the drivers' interrupts. */
#include "cu.h"

/* Startup sound, so every start (an update included) is heard: a rising arpeggio, then two short
 * high beeps. The stock 8339 plays one too; its notes are not known, these are ours. ~0.8 s, before
 * the CU starts (track power still off). {hz, ms}, hz 0 = silence. */
static const uint16_t startup_tune[][2] = {
    {1047, 90}, {1319, 90}, {1568, 90}, {2093, 160}, {0, 120}, {2637, 60}, {0, 60}, {2637, 60},
};

static void play_startup_tune(void)
{
    for (unsigned i = 0; i < sizeof startup_tune / sizeof startup_tune[0]; i++) {
        hal_beep(startup_tune[i][0], startup_tune[i][1]);
        for (uint32_t t0 = hal_millis(); hal_millis() - t0 < startup_tune[i][1];)
            hal_watchdog_kick();
    }
    hal_beep(0, 0);
}

int main(void)
{
    hal_init();
    play_startup_tune();
    cu_init();
    for (;;) {
        cu_poll(hal_millis());
        hal_watchdog_kick();
    }
}
