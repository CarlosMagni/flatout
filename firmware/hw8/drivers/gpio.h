/* gpio.h - pins from board.h (BOARD_PIN / BOARD_TODO) to the GPIO registers.
 * A BOARD_TODO pin means "not connected": every helper ignores it, so the firmware builds and
 * runs before the pin mapping is known. */
#ifndef GPIO_H
#define GPIO_H

#include <stdbool.h>
#include <stdint.h>
#include "stm32g0xx.h"
#include "board.h"

enum { GPIO_IN = 0, GPIO_OUT = 1, GPIO_AF = 2, GPIO_ANALOG = 3 };
enum { GPIO_NOPULL = 0, GPIO_PULLUP = 1, GPIO_PULLDOWN = 2 };

static inline bool gpio_valid(uint8_t pin) { return (pin >> 4) <= 5; }   /* ports A..F; not BOARD_TODO / _NONE */

static inline GPIO_TypeDef *gpio_port(uint8_t pin)
{
    return (GPIO_TypeDef *)(IOPORT_BASE + 0x400u * (pin >> 4));   /* A=0 ... F=5 */
}

static inline void gpio_setup(uint8_t pin, uint32_t mode, uint32_t pull, uint32_t af)
{
    if (!gpio_valid(pin))
        return;
    GPIO_TypeDef *g = gpio_port(pin);
    uint32_t n = pin & 0xFu, s = 4u * (n & 7u);
    RCC->IOPENR |= 1u << (pin >> 4);
    g->AFR[n >> 3] = (g->AFR[n >> 3] & ~(0xFu << s)) | ((af & 0xFu) << s);
    g->PUPDR = (g->PUPDR & ~(3u << (2u * n))) | (pull << (2u * n));
    g->MODER = (g->MODER & ~(3u << (2u * n))) | (mode << (2u * n));
}

static inline void gpio_open_drain(uint8_t pin)   /* before gpio_setup: no push-pull glitch */
{
    if (gpio_valid(pin))
        gpio_port(pin)->OTYPER |= 1u << (pin & 0xFu);
}

static inline void gpio_write(uint8_t pin, bool high)
{
    if (gpio_valid(pin))
        gpio_port(pin)->BSRR = (high ? 1u : 0x10000u) << (pin & 0xFu);
}

static inline bool gpio_read(uint8_t pin)
{
    return gpio_valid(pin) && ((gpio_port(pin)->IDR >> (pin & 0xFu)) & 1u);
}

#endif
