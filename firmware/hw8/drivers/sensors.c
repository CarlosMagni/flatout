/* sensors.c - lap sensor inputs A and B, the two lanes of the finish line sensor (V339 5.1-5.3),
 * and the EXTI handlers (shared with the receiver data lines of controllers.c).
 *
 * Each car's IR LED blinks every 64 us x (address + 1). EXTI timestamps one edge type with TIM2
 * (1 us): d = (period + 32) / 64, V339's bins (64d - 32 .. 64d + 28 in 4 us steps) at 1 us; d = 1..8
 * is address d - 1, anything longer is no car (V339's d = 9..15 aliases dropped). Two equal d in a
 * row (3 edges) make a detection, then that input is locked until it has been quiet (no edge, line
 * at idle) for 5 ms: one event per passage, no per-car time lock (V339's 501 ms is lap logic).
 *
 * Eight driven cars (docs/eight-cars.md): cars 5-8 share the lights of addresses 4 and 5, 8 us shorter from one car to
 * the next. The event keeps its time but waits for the name: the middle of the periods after the first of the passage,
 * which is cut short when the car comes into view lit. The next few read short too while the light grows: car 8's 296 us
 * would fall under the 288 of address 4 and give its lap to car 4, so there the limit is 280. Not lower: a car 4 whose
 * clock is 5 % slow shows 269, a few more as its light fades. The ISR only collects the periods; the 1 ms tick, that it
 * interrupts, closes. Every light is measured, for hal_sensor_light: how long the sensor sees a car is not known yet.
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
#define LIGHT_N 8u                   /* periods measured after the first of a passage */

static const uint8_t sens_pin[2] = { BOARD_SENSOR_A, BOARD_SENSOR_B };

static struct {
    uint32_t last;                   /* previous edge, TIM2 */
    uint8_t prev;                    /* previous d, 0 = none */
    volatile bool locked;
    volatile uint8_t edges;          /* edges while locked (ISR), compared by the tick */
    uint8_t edges_seen, quiet;
    uint16_t p[LIGHT_N];             /* the periods measured (us), those of another d left out */
    uint8_t np;                      /* how many */
    volatile uint8_t more;           /* how many to come: while 0 the ISR leaves p alone */
    volatile uint16_t seen;          /* periods of the whole passage */
    bool unnamed;                    /* its event waits for the name... */
    uint32_t ms;                     /* ...with the time of the detection */
} sens[2];
static volatile bool eight;          /* hal_sensor_eight */
static uint16_t light[5];            /* hal_sensor_light, written by the tick */

static sensor_event_t queue[QUEUE];
static volatile uint8_t q_head, q_tail;
volatile uint32_t sensor_dropped;    /* queue full, for the debugger */

static void post(uint8_t address, uint8_t s, uint32_t ms)      /* from the EXTI ISR, or with it masked */
{
    uint8_t h = q_head, next = (uint8_t)((h + 1u) % QUEUE);
    if (next == q_tail) {
        sensor_dropped++;
        return;
    }
    queue[h].address = address;                     /* field by field: a compound literal pulls in memset */
    queue[h].input = s;
    queue[h].ms = ms;
    __COMPILER_BARRIER();
    q_head = next;
}

static void sensor_edge(uint8_t s, uint32_t now)
{
    uint32_t dt = now - sens[s].last;
    uint8_t d = dt < 9u * 64u - 32u ? (uint8_t)((dt + 32u) >> 6) : 0u;
    if (eight && dt >= 280u && dt < 288u)
        d = 5;
    sens[s].last = now;
    if (d && sens[s].seen < 0xFFFu)
        sens[s].seen++;
    if (sens[s].locked) {
        sens[s].edges++;
        if (sens[s].more) {
            if (d == sens[s].prev)
                sens[s].p[sens[s].np++] = (uint16_t)dt;
            sens[s].more--;
        }
        return;
    }
    if (!d || d != sens[s].prev) {
        sens[s].np = d && sens[s].prev;             /* the first period of the passage is not measured */
        sens[s].p[0] = (uint16_t)dt;
        if (!d)
            sens[s].seen = 0;
        sens[s].prev = d;
        return;
    }
    sens[s].p[sens[s].np++] = (uint16_t)dt;
    sens[s].more = (uint8_t)(LIGHT_N - sens[s].np);
    sens[s].locked = true;
    sens[s].quiet = 0;
    sens[s].edges_seen = sens[s].edges;
    if (!eight || d < 5u) {
        post((uint8_t)(d - 1u), s, hal_millis());
    } else if (d < 7u) {                            /* 7, 8: a real ghost or pace car, nobody here */
        sens[s].unnamed = true;
        sens[s].ms = hal_millis();
    }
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

/* The tick, once the ISR leaves p alone: p sorted (8 at most), its middle. */
static uint16_t middle(uint8_t s)
{
    uint16_t *p = sens[s].p;
    uint8_t n = sens[s].np;
    __COMPILER_BARRIER();
    for (uint8_t i = 1; i < n; i++)
        for (uint8_t j = i; j && p[j - 1u] > p[j]; j--) {
            uint16_t t = p[j];
            p[j] = p[j - 1u];
            p[j - 1u] = t;
        }
    return (uint16_t)((p[(n - 1u) / 2u] + p[n / 2u]) / 2u);
}

static void name(uint8_t s)          /* the tick: the light of a car of ours is measured, its event leaves */
{
    int m = middle(s), k = ((m < 340 ? 320 : 384) + 4 - m) / 8;  /* the nearest of the eight: 0, 8, 16, 24 us short */
    uint32_t pm = __get_PRIMASK();
    sens[s].unnamed = false;
    __disable_irq();                                /* the other input's edge may post too */
    post((uint8_t)(4 + (k < 0 ? 0 : k > 3 ? 3 : k)), s, sens[s].ms);
    __set_PRIMASK(pm);
}

void sensors_tick(void)
{
    for (uint8_t s = 0; s < 2; s++) {
        if (!sens[s].locked)
            continue;
        if (sens[s].unnamed && !sens[s].more)
            name(s);
        uint8_t e = sens[s].edges;
        if (e != sens[s].edges_seen || gpio_read(sens_pin[s]) != BOARD_SENSOR_EDGE_FALLING) {
            sens[s].edges_seen = e;                  /* car still there */
            sens[s].quiet = 0;
        } else if (++sens[s].quiet >= QUIET_MS) {
            sens[s].more = 0;                        /* the light is gone: what came is all */
            light[2] = middle(s);
            light[0] = (uint16_t)(sens[s].prev - 1u + 8u * s);
            light[1] = sens[s].seen;
            light[3] = sens[s].p[sens[s].np - 1u];
            light[4] = sens[s].p[0];
            if (sens[s].unnamed)
                name(s);
            sens[s].seen = 0;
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

void hal_sensor_eight(bool on) { eight = on; }

void hal_sensor_light(uint16_t v[5])
{
    uint32_t pm = __get_PRIMASK();
    __disable_irq();                                 /* the tick writes it */
    for (uint8_t i = 0; i < 5; i++)
        v[i] = light[i];
    __set_PRIMASK(pm);
}

void sensors_init(void)
{
    for (uint8_t s = 0; s < 2; s++) {
        sens[s].last = TIM2->CNT - 0x80000000u;      /* first edge: no period */
        gpio_setup(sens_pin[s], GPIO_IN, BOARD_SENSOR_PULL ? GPIO_PULLUP : GPIO_NOPULL, 0);
        exti_setup(sens_pin[s], !BOARD_SENSOR_EDGE_FALLING, BOARD_SENSOR_EDGE_FALLING);
    }
}
