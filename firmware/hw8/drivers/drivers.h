/* drivers.h - glue between the platform (drivers/system.c) and the peripheral drivers. */
#ifndef DRIVERS_H
#define DRIVERS_H

void board_init(void);       /* every peripheral driver; called by hal_init() after the clocks */
void board_tick_1ms(void);   /* called from SysTick_Handler: debouncing, beep timeout... */
void uart_flush(void);       /* wait until the TX queue is on the wire (before a reboot) */

#endif
