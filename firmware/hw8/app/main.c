/* main.c - superloop, no RTOS: the rail driver paces the CU (one word step per word sent, cu_poll),
 * the hard real-time parts (bits, reply sampling, overcurrent cut) live in the drivers' interrupts. */
#include "cu.h"

int main(void)
{
    hal_init();
    cu_init();
    for (;;) {
        cu_poll(hal_millis());
        hal_watchdog_kick();
    }
}
