/* cu.h - the Control Unit logic: a port of the stock firmware V339 (docs/v339-logic.md, "§" below)
 * onto hal.h. Board-free: tested on a PC (tests/). The app is paced by the rail words, as V339:
 * one word step per word sent (7.5 ms), timers every second word (15.02 ms "tick"), the state
 * machine once per 10-word cycle (75.1 ms "step"). */
#ifndef CU_H
#define CU_H

#include "hal.h"
#include "image.h"                   /* CU_VERSION, TEST_REMAP7 */

/* V339 constants (§8.2 item 2); delays are timer ticks of 15.02 ms, 5 per state-machine step */
#define FUEL_UNIT 1988u              /* capacity = tank value x 1988 */
#define REFUEL 150u                  /* fuel units per cycle, stopped in the pit, button held */
#define EMPTY_CAP 10u                /* throttle cap: empty tank or penalty */
#define LAP_GAP_MS 501u              /* crossings closer than this are logged, not counted */
#define IDLE_CYCLES 0x3CF0u          /* 19.5 min without activity -> standby */
#define CTL_WORDS 60u                /* `C` table lifetime in controller words (10 cycles) */
#define CAR7_STOP 10u                /* cars 7 and 8: words at throttle 0 once nothing drives them, before ACT is back */
#define CALM 68u                     /* 5 s in cycles: address 5 stays released after the CODE key's last click */
#define RX_HOLD 2u                   /* a receiver's word that does not come: the last one stands in, this many cycles (75 ms) */
#define D_BOOT 0x21u                 /* 0.53 s */
#define D_LIGHT 0x42u                /* 1.05 s between start lights */
#define D_FALSE 0x3Fu                /* 0.98 s false-start blink */

#define ALL_LAMPS 0x1Fu
#define NUM_EVENTS 16u               /* `?` timer events kept, oldest first (V339: ring of 8) */
#define STALL_MS 20u                 /* no word sent for this long: step anyway */
#define SERIAL_SLOW_MS 10u           /* serial frames run at least this often without word steps */

/* persisted record (§5.5), byte-compatible with V339's EEPROM bytes 8..27 */
typedef struct {
    uint16_t capacity[6];            /* fuel units of a full tank, per address 0..5 */
    uint8_t sound;                   /* 1 = beeps on */
    uint8_t speed_level, brake_level; /* last level k 0..9 of the SPEED / BRAKE keys */
    uint8_t sensor_sector;           /* sector the CU's own sensor reports when timed_replies */
    uint8_t car_count;               /* 6 or 8: ranking size and status-frame display; 9: eight driven cars (EIGHT) */
    uint8_t no_auto_off;             /* 1 = no idle power-off, no power back after a fault */
    uint8_t prog_enable;             /* 0 = fuel switch read off, key setting and Code disabled */
    uint8_t sum;                     /* 8-bit sum of the 19 bytes before */
} settings_t;
_Static_assert(sizeof(settings_t) == SETTINGS_SIZE, "settings record = 20 bytes");

typedef struct {                     /* per address 0..7 (V339 slot_tab, §0.3) */
    uint8_t throttle;                /* sent (after caps); address 7: pace-car bits */
    uint8_t sw;                      /* lane button, 0 = pressed */
    uint8_t status;                  /* bits 0-2 fuel gauge 0..7, bit 3 empty/penalty */
    uint8_t press_edge;              /* lane button newly pressed this cycle */
    uint8_t throttle_alt, sw_alt;    /* sent instead while cars_held */
    uint16_t fuel;                   /* units left; 0xFFFF for 6, 7 */
    uint8_t tank;                    /* 0..14, the status-frame fuel */
    uint8_t pit;                     /* in the pit lane (reply type 1) */
    uint8_t pit_acc;                 /* throttle sum since the pit entry (exit at 151) */
    uint8_t rx_last, rx_hold;        /* receiver: last word (throttle | lane button << 4), cycles it may still stand in */
    bool rx_zero;                    /* it has sent a throttle 0: its silence is a missed word, not a released trigger */
} slot_t;

typedef struct {                     /* lap timing per address 0..7 (§0.3 car[]) */
    uint32_t time;                   /* pending crossing, ms */
    uint32_t last_time;              /* last accepted crossing, any sector */
    uint32_t best;                   /* best lap */
    uint32_t prev_time;              /* last finish-line crossing */
    uint16_t min_gap[3];             /* best sector times (V339 u32, only ever below 0xFFFF) */
    uint16_t laps;
    uint8_t pending;                 /* sector 1..3 of the pending crossing, 0 = none */
    uint8_t input;                   /* which sensor saw it (0 = A, 1 = B: one per lane on the finish-line track) */
    uint8_t last_sector;             /* 0-based sector of the last crossing */
    uint8_t rank, rank_sent, seen;
} car_t;

typedef struct { uint32_t time; uint8_t car, sector; } event_t;   /* sector 0-based */

typedef struct {
    settings_t cfg;
    slot_t slot[8];
    car_t car[8];

    /* state machine (§2) */
    uint8_t state;                   /* 0..32 */
    uint16_t delay;                  /* timer ticks */
    uint8_t seq_step, light_step, target, save_idx, settings_dirty;
    uint8_t lamps;                   /* LAMP() mask, shown every word */
    uint8_t key_latch, pending_key;  /* one event per press; `T` value */
    uint8_t cars_held;               /* controller words send the alternate pair, fuel suspended */
    uint8_t exclusion;               /* `:` mask, addresses ignored by timing */
    uint8_t penalty;                 /* bit per address */
    uint8_t false_starter[6];
    uint8_t rx_present;              /* last hal_receivers_present() */
    uint8_t fuel_on, fuel_real;      /* fuel switch, read with the keys */
    uint8_t pit_adapter, timed_replies, detect_window;
    uint8_t host_seen, host_fuel_ok, fuel_off_announced, lane_timing, rank_mode;

    /* timers (§1.4, §2.7) */
    uint8_t beep_ticks, beep_rd, beep_wr;
    uint8_t beeps[32][2];            /* {tone, duration} */
    uint8_t pulse_ticks;
    uint8_t fault_timer, fault_pattern;
    uint8_t rail_off, standby_blink, restart;
    uint16_t sense[2];               /* hal_track_senses, latched for the `?` status bytes 15-16 */
    uint8_t sense_k;                 /* next of their 8 status nibbles (protocol.c) */
    uint8_t lane_bits;               /* bit i: sensor B saw car i at its last finish-line crossing (else A) */
    uint16_t idle;

    /* rails (§5.1) */
    uint16_t prog_word[32];
    uint8_t prog_rep[32];
    uint8_t prog_head, prog_tail, idle_addr;
    uint8_t ctl[8], ctl_words;       /* `C` table (7th and 8th entry: cars 7 and 8) and its countdown */
    uint8_t left[2];                 /* cycles cars 7 and 8 still have a word for (words.c) */
    uint8_t used;                    /* bit i: car i was driven since the clock's last reset */
    uint8_t calm;                    /* cycles address 5 stays released (CALM) */
    uint8_t ack, acked;              /* reply acknowledge mask, word 9; the last word 9 was one */
    uint8_t loaded;                  /* id of the word given to the driver */
    uint32_t word_end[10];           /* clock at the end of each word, for reply times */
    uint32_t last_step;              /* hal_millis() of the last word step */

    /* serial (§6.1) */
    uint8_t rx_state, rx_letter, rx_len, rx_timing;
    uint8_t rx_buf[20];              /* parameters up to `$` (V339: unbounded) */
    uint32_t rx_t0, last_exec;

    /* laps (§7) */
    uint32_t clock0;                 /* hal_millis() at the last car_table_reset */
    uint8_t lap_phase, lap_rr;
    uint16_t leader_sent;
    event_t events[NUM_EVENTS];
    uint8_t ev_rd, ev_n;
} cu_t;

extern cu_t cu;

/* Eight driven cars (docs/eight-cars.md): cars 5-8 run our program and share the lights of addresses 4 and 5 */
#define EIGHT (!TEST_REMAP7 && cu.cfg.car_count == 9)
#define STOCK (EIGHT ? 4u : 6u)      /* addresses below: Carrera's cars, the only ones with a tank and levels */

/* words.c: scheduler, rail words, timers, beeps */
void cu_init(void);
void cu_poll(uint32_t now);          /* the main loop body */
void prog(uint8_t word, uint8_t address, uint8_t value, uint8_t repeat);
void beep(uint8_t tone, uint8_t d);  /* tone 4 ~ 1 kHz, 2 ~ 500 Hz, 0 silence; d x 10 ms */
void track(bool on);                 /* rail power from the app (Code key, fault recovery) */
void idle_reload(void);
void zero(void *p, size_t n);        /* memset 0: the app builds without a libc */
bool lap_counter(void);              /* V339 PINB.1 high */
uint16_t fuel_unit(uint8_t i);       /* capacity / 14, at least 1 */

/* state.c */
void sm_step(void);
bool ready_check(void);
void settings_load(void);
void settings_flush(void);           /* pending save, called just after hal_rail_load */

/* laps.c */
void car_table_reset(void);
void lap_step(void);
void lap_sensor(const sensor_event_t *e);
void rail_reply(uint8_t id, uint16_t bits);
void events_clear(void);
bool event_pop(event_t *e);

/* protocol.c */
void serial_rx(uint32_t now);
void serial_exec(uint32_t now);

#endif
