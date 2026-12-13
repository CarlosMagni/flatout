/* softrx.h - 8N1 receive decoded from the edges of the line, for a board whose PC UNIT receive pin is no
 * USART RX pin (hw8: PA6, BOARD_UART_RX_TIMER). No registers here: drivers/uart.c feeds it from the TIM3
 * capture interrupt, boot/boot.c by polling the same capture, tests/drivers/host_check.c on the PC.
 *
 * Times are 16-bit counts of a 1 MHz timer that captures both edges. Frame bit 0 = start (low), 1-8 =
 * data LSB first, 9 = stop (high), 19200 baud as drivers/uart.c. The level the line holds between two
 * edges fills the bit positions between them, counted from the start edge and rounded (half a bit of
 * slack: about +-5 % baud error over a frame). A start bit shorter than half a bit is a glitch. A frame
 * ends at the first edge past its stop bit, or 10 bits after its start (softrx_idle): a byte that ends
 * in 1 bits has no edge of its own.
 */
#ifndef SOFTRX_H
#define SOFTRX_H

#include <stdbool.h>
#include <stdint.h>

#define SOFTRX_BAUD 19200u
#define SOFTRX_TICK_HZ 1000000u
#define SOFTRX_FRAME_TICKS (10u * SOFTRX_TICK_HZ / SOFTRX_BAUD)   /* 520: start edge to end of stop bit */

typedef struct {
    bool busy, level;                    /* inside a frame; line level since the last edge (true = idle) */
    uint8_t pos;                         /* next bit position to fill */
    uint16_t t0, bits;                   /* start edge; bits filled so far */
    uint16_t errors;                     /* framing errors, glitches, lost edges: for the debugger */
} softrx_t;

/* the line held r->level up to bit position `to` (excluded): the byte once the stop bit is in, else -1 */
static inline int softrx_fill(softrx_t *r, uint32_t to)
{
    if (to > 10u)
        to = 10u;
    for (; r->pos < to; r->pos++)
        if (r->level)
            r->bits |= (uint16_t)(1u << r->pos);
    if (r->pos < 10u)
        return -1;
    r->busy = false;
    if ((r->bits & 0x201u) == 0x200u)    /* start low, stop high */
        return (r->bits >> 1) & 0xFF;
    r->errors++;
    return -1;
}

/* an edge at t, after which the line is at `level`: the byte it completes, or -1 */
static inline int softrx_edge(softrx_t *r, uint16_t t, bool level)
{
    int c = -1;
    if (r->busy) {
        uint32_t pos = ((uint32_t)(uint16_t)(t - r->t0) * (2u * SOFTRX_BAUD) / SOFTRX_TICK_HZ + 1u) / 2u;
        if (pos == 0u) {
            r->busy = false;             /* back to idle within half a bit: a glitch, not a start bit */
            r->errors++;
        } else {
            c = softrx_fill(r, pos);
        }
    }
    if (!r->busy && !level) {            /* falling edge out of idle: start bit */
        r->busy = true;
        r->t0 = t;
        r->pos = 0;
        r->bits = 0;
    }
    r->level = level;
    return c;
}

/* no edge waiting at `now`: the byte whose stop bit is over, or -1. Call at least every 65 ms. */
static inline int softrx_idle(softrx_t *r, uint16_t now)
{
    return r->busy && (uint16_t)(now - r->t0) >= SOFTRX_FRAME_TICKS ? softrx_fill(r, 10u) : -1;
}

/* an edge was overwritten before it was read (capture overrun): its frame is dropped */
static inline void softrx_lost(softrx_t *r)
{
    r->busy = false;
    r->errors++;
}

#endif
