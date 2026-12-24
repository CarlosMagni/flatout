/* hal.h - the only interface between the CU logic (app/) and the STM32G031 board (drivers/).
 *
 * The app is a port of the V339 firmware (docs/v339-logic.md); the drivers reproduce its physical
 * layer (docs/v339-physical.md). The app never touches a register or a pin, so it builds and is
 * tested on a PC (tests/), and the board side only has to fill include/board.h.
 *
 * Time base, as on V339: the app is paced by the rail words. Every time a word has left the rails
 * the driver reports it (hal_rail_sent); the app then builds the next word and loads it during the
 * gap (hal_rail_load), runs its timers every second word and its state machine once per cycle.
 *
 * Context: every function is called from the main loop only, except hal_millis (anywhere).
 */
#ifndef HAL_H
#define HAL_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* ---- system ---------------------------------------------------------------------------- */

void hal_init(void);                     /* clocks, SysTick (1 ms), every peripheral below */
uint32_t hal_millis(void);               /* ms since boot, wraps after ~49 days */
void hal_watchdog_kick(void);            /* independent watchdog, ~250 ms timeout */
void hal_enter_bootloader(void);         /* never returns: reboots into boot/ (firmware update) */
void hal_standby(void);                  /* never returns: everything off until the next power cycle
                                          * (V339 idle power-off after 19.5 min) */

/* ---- settings: the V339 EEPROM record (20 bytes), kept in a flash page ------------------- */

#define SETTINGS_SIZE 20u
bool hal_settings_read(uint8_t buf[SETTINGS_SIZE]);         /* false: nothing stored yet */
void hal_settings_write(const uint8_t buf[SETTINGS_SIZE]);  /* call right after hal_rail_load: three
                                                               ~85 us flash writes timed between rail
                                                               edges; once every 85 writes the page is
                                                               erased (25-40 ms, rails held powered) */

/* ---- serial link: PC UNIT socket (AppConnect BLE bridge or USB-serial), 19200 8N1 -------- */

int hal_uart_getc(void);                 /* next received byte, or -1 if none */
void hal_uart_write(const uint8_t *buf, size_t len);   /* queued, never blocks the main loop */

/* ---- rails ------------------------------------------------------------------------------
 * Line code (V339): rails powered between words; each word = a start bit 1 + `nbits` data bits sent
 * least significant bit first, Manchester, 101 us per bit, 1 = powered then cut at mid-bit, 0 = cut
 * then powered; then the rails stay powered `gap_us` before the next start bit. If no word has been
 * loaded when a gap ends, the driver keeps the rails powered until one is. */

typedef struct {
    uint16_t bits;
    uint8_t nbits;                       /* 7..12 data bits (start bit not included) */
    uint8_t id;                          /* the app's slot id 0..9, given back by hal_rail_sent */
    uint16_t gap_us;                     /* powered gap after the word: 6300..6800 on V339 */
    uint8_t listen;                      /* accessory reply after this word: 0 none, 1 short, 2 timed */
} rail_word_t;

void hal_rail_load(const rail_word_t *w);            /* the word to send after the current gap */
bool hal_rail_sent(uint8_t *id, uint32_t *end_ms);   /* a word has left the rails: its id and the
                                                        hal_millis() at its last bit */

/* Accessory replies (pit lane adapter, Check Lanes), V339 back channel: after a word loaded with
 * `listen`, the driver lets go of the rails at +2369 us and every 256 us and samples them; a reply
 * whose start bit and bit 13 are 1 comes back here with its 14 bits (bit 0 first). `listen` 1 samples
 * bits 0-4 and 13 only (5-12 read 0), 2 all of them. Boards without a rail sense never reply. */
bool hal_rail_reply(uint8_t *id, uint16_t *bits);

void hal_track_power(bool on);           /* off = rails unpowered, word timing kept; on is refused
                                          * (rails stay off) while hal_track_armed() is false */
bool hal_track_armed(void);              /* overcurrent protection running (shunt mapped and calibrated) */
bool hal_track_fault(void);              /* latched: the driver cut the rails itself (overcurrent or
                                          * rail voltage collapse) */
void hal_track_fault_clear(void);        /* does not power the rails: hal_track_power(true) does */
void hal_track_senses(uint16_t raw[2]);  /* latest 12-bit samples, [0] shunt, [1] rail sense; 0xFFFF = none */
void hal_track_cut(uint16_t v[3]);       /* the last cut of the protection: [0] rule (0 none yet, 1 limit, 2 hard limit,
                                          * 3 voltage collapse), [1] highest shunt sample on the way to it, [2] time
                                          * without power, x 10 ms. 12 bits each */

/* ---- controllers ---------------------------------------------------------------------------
 * Wired sockets: throttle 0..15 and lane button, already scaled and mapped to addresses 0..5 by the
 * driver (board wiring). Receivers (WIRELESS+, legacy IR) send digital words on the data lines; the
 * driver decodes them (and makes the 38 kHz sync burst in the gap after word id 3). */

typedef struct {
    uint8_t throttle;                    /* 0..15 */
    bool lane;                           /* lane-change button held */
    bool present;                        /* a wired controller is plugged in (if the board can tell) */
} controller_input_t;
void hal_controllers_read(controller_input_t out[6]);
bool hal_receiver_take(uint8_t address, uint8_t *throttle, bool *lane);  /* word received for this
                                                        address since the last call (consumed) */
uint8_t hal_receivers_present(void);     /* bit per receiver data line that answers the burst */

/* ---- lap sensor: the CU's own finish-line sensor, one input per lane ---------------------- */

typedef struct {
    uint8_t address;                     /* car 0..7 from its infrared code (64 us x (address + 1)) */
    uint8_t input;                       /* 0 = lane A, 1 = lane B */
    uint32_t ms;                         /* hal_millis() at the detection */
} sensor_event_t;
bool hal_sensor_event(sensor_event_t *e);    /* oldest detection, false if none */
void hal_sensor_eight(bool on);              /* eight driven cars (docs/eight-cars.md): the lights of addresses 4 and 5
                                              * come as 4..7, named by their period and a few ms later; 6 and 7 never */
void hal_sensor_light(uint16_t v[5]);        /* the last passage: [0] address read + 8 x input, [1] periods seen, [2] the
                                              * middle, [3] highest, [4] lowest of the 8 after the first, us. 12 bits */

/* ---- front panel, sound, switches --------------------------------------------------------- */

enum { BTN_PACE = 1u << 0, BTN_START = 1u << 1, BTN_SPEED = 1u << 4,
       BTN_BRAKE = 1u << 5, BTN_FUEL = 1u << 6, BTN_CODE = 1u << 7 };  /* key n = bit n-1 */
uint8_t hal_buttons(void);               /* keys held now */

#define LAMP(n) (1u << ((n) - 1))        /* start lamps L1..L5 (V339 order) */
void hal_lamps(uint8_t mask);

void hal_beep(uint16_t hz, uint16_t ms); /* one note, non-blocking; hz 0 = silence; V339 uses 1000 / 500 Hz */

enum { SW_FUEL_ON = 1u << 0, SW_FUEL_REAL = 1u << 1, SW_LAP_COUNTER = 1u << 3 };
uint8_t hal_switches(void);              /* fuel switch contacts, lap counter detect (V339 PINB.1 level) */
void hal_start_pulse(bool on);           /* V339 PD5: 150 ms pulse at lights out when a lap counter is detected */

#endif
