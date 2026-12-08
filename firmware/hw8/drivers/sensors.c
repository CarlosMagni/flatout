/* sensors.c - lap sensor inputs A and B, the two lanes of the finish line sensor (V339 5.1-5.3),
 * and the EXTI handlers (shared with the receiver data lines of controllers.c).
 *
 * Each car's IR LED blinks every 64 us x (address + 1). EXTI timestamps one edge type with TIM2
 * (1 us): d = (period + 32) / 64, V339's bins (64d - 32 .. 64d + 28 in 4 us steps) at 1 us; d = 1..8
 * is address d - 1, anything longer is no car (V339's d = 9..15 aliases dropped). Two equal d in a
 * row (3 edges) make a detection, then that input is locked until it has been quiet (no edge, line
 * at idle) for 5 ms: one event per passage, no per-car time lock (V339's 501 ms is lap logic).
 *
 * ponytail: two cars over the same input at once mix their pulses and are missed; same as V339.
 */
#include "periph.h"

#if defined(BOARD_MAPPED) && (BOARD_SENSOR_A == BOARD_TODO || BOARD_SENSOR_B == BOARD_TODO)
#error "BOARD_SENSOR_A / BOARD_SENSOR_B is BOARD_TODO"
#endif
#define EXTI_CLASH(a, b) ((a) != BOARD_TODO && (b) != BOARD_TODO && ((a) & 0xF) == ((b) & 0xF))
#if EXTI_CLASH(BOARD_SENSOR_A, BOARD_SENSOR_B) || EXTI_CLASH(BOARD_SENSOR_A, BOARD_CTRL_DATA_A) \
    || EXTI_CLASH(BOARD_SENSOR_A, BOARD_CTRL_DATA_B) || EXTI_CLASH(BOARD_SENSOR_B, BOARD_CTRL_DATA_A) \
    || EXTI_CLASH(BOARD_SENSOR_B, BOARD_CTRL_DATA_B) || EXTI_CLASH(BOARD_CTRL_DATA_A, BOARD_CTRL_DATA_B)
#error "sensor and receiver inputs need different pin numbers (one EXTI line per number)"
#endif

#define QUEUE 8u
#define QUIET_MS 5u

static const uint8_t sens_pin[2] = { BOARD_SENSOR_A, BOARD_SENSOR_B };

static struct {
    uint32_t last;                   /* previous edge, TIM2 */
    uint8_t prev;                    /* previous d, 0 = none */
    volatile bool locked;
    volatile uint8_t edges;          /* edges while locked (ISR), compared by the tick */
    uint8_t edges_seen, quiet;
} sens[2];

static sensor_event_t queue[QUEUE];
static volatile uint8_t q_head, q_tail;
volatile uint32_t sensor_dropped;    /* queue full, for the debugger */

static void sensor_edge(uint8_t s, uint32_t now)
{
    if (sens[s].locked) {
        sens[s].edges++;
        return;
    }
    uint32_t dt = now - sens[s].last;
    uint8_t d = dt < 9u * 64u - 32u ? (uint8_t)((dt + 32u) >> 6) : 0u;
    sens[s].last = now;
    if (!d || d != sens[s].prev) {
        sens[s].prev = d;
        return;
    }
    sens[s].locked = true;
    sens[s].quiet = 0;
    sens[s].edges_seen = sens[s].edges;
    uint8_t h = q_head, next = (uint8_t)((h + 1u) % QUEUE);
    if (next == q_tail) {
        sensor_dropped++;
        return;
    }
    queue[h].address = (uint8_t)(d - 1u);           /* field by field: a compound literal pulls in memset */
    queue[h].input = s;
    queue[h].ms = hal_millis();
    __COMPILER_BARRIER();
    q_head = next;
}

void sensors_edges(uint32_t lines, uint32_t now)
{
    for (uint8_t s = 0; s < 2; s++)
        if (gpio_valid(sens_pin[s]) && (lines >> (sens_pin[s] & 0xFu) & 1u))
            sensor_edge(s, now);
}

static void exti_irq(void)
{
    uint32_t now = TIM2->CNT, r = EXTI->RPR1, f = EXTI->FPR1;
    EXTI->RPR1 = r;
    EXTI->FPR1 = f;
    sensors_edges(r | f, now);
    ctrl_edges(r | f, now);
}

void EXTI0_1_IRQHandler(void) { exti_irq(); }
void EXTI2_3_IRQHandler(void) { exti_irq(); }
void EXTI4_15_IRQHandler(void) { exti_irq(); }

void sensors_tick(void)
{
    for (uint8_t s = 0; s < 2; s++) {
        if (!sens[s].locked)
            continue;
        uint8_t e = sens[s].edges;
        if (e != sens[s].edges_seen || gpio_read(sens_pin[s]) != BOARD_SENSOR_EDGE_FALLING) {
            sens[s].edges_seen = e;                  /* car still there */
            sens[s].quiet = 0;
        } else if (++sens[s].quiet >= QUIET_MS) {
            sens[s].prev = 0;
            __COMPILER_BARRIER();
            sens[s].locked = false;
        }
    }
}

bool hal_sensor_event(sensor_event_t *e)
{
    uint8_t t = q_tail;
    if (t == q_head)
        return false;
    *e = queue[t];
    __COMPILER_BARRIER();
    q_tail = (uint8_t)((t + 1u) % QUEUE);
    return true;
}

void sensors_init(void)
{
    for (uint8_t s = 0; s < 2; s++) {
        sens[s].last = TIM2->CNT - 0x80000000u;      /* first edge: no period */
        gpio_setup(sens_pin[s], GPIO_IN, BOARD_SENSOR_PULL ? GPIO_PULLUP : GPIO_NOPULL, 0);
        exti_setup(sens_pin[s], !BOARD_SENSOR_EDGE_FALLING, BOARD_SENSOR_EDGE_FALLING);
    }
}
