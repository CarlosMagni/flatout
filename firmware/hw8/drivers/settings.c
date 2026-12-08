/* settings.c - hal_settings_read/write: the V339 EEPROM record (20 bytes) in the last flash page
 * (settings_base(): 0x08007800 on a 32 KB part, 0x0800F800 on 64 KB; link/app.ld, the bootloader
 * and tools/make_image.py keep out of it).
 *
 * Append-only log of 85 slots of 24 bytes (record, sequence, Fletcher-16 check), each programmed as
 * three 64-bit double words, each in a quiet stretch of the rail timing: the CPU stalls on flash
 * for ~85 us per double word, so no rail edge may be due then (rails_quiet). Called right after
 * hal_rail_sent, the three fit before the first back-channel probe; later in a gap, or in the gap
 * after word 3 (sync burst), a double word may wait for the next quiet stretch (up to ~2 words).
 * The last valid slot wins; a torn or unreadable (ECC) slot is skipped and never reused. Only a
 * full page is erased: ~25 ms (40 max) with the rail timing held, rails powered, no words, then the
 * timing restarts with a fresh gap. During the erase the CPU is stalled: no overcurrent cut, UART
 * bytes may be lost. A power loss inside that erase loses the settings (the app then uses its
 * defaults, as V339 on a bad EEPROM checksum).
 */
#include <string.h>
#include "periph.h"

#define PAGE 2048u
#define SLOT 24u
#define SLOTS (PAGE / SLOT)           /* 85 */
#define QUIET_US 250u                 /* one double word: 85 us typical, margin for the ISRs */

typedef struct {
    uint8_t data[SETTINGS_SIZE];
    uint16_t seq, check;
} rec_t;
_Static_assert(sizeof(rec_t) == SLOT, "settings slot = 3 double words");

enum { SLOT_ERASED, SLOT_VALID, SLOT_BAD };

static uint16_t fletcher(const rec_t *r)        /* over data and seq */
{
    const uint8_t *p = (const uint8_t *)r;
    uint32_t a = 0, b = 0;                      /* 22 bytes: no overflow, one modulo at the end (no divider) */
    for (unsigned i = 0; i < SLOT - 2u; i++) {
        a += p[i];
        b += a;
    }
    return (uint16_t)((b % 255u) << 8 | a % 255u);
}

static int slot_read(uint32_t i, rec_t *r)
{
    if (!flash_read(settings_base() + i * SLOT, r, SLOT))
        return SLOT_BAD;
    const uint8_t *p = (const uint8_t *)r;
    bool erased = true;
    for (unsigned k = 0; k < SLOT; k++)
        erased &= p[k] == 0xFFu;
    if (erased)
        return SLOT_ERASED;
    return r->check == fletcher(r) ? SLOT_VALID : SLOT_BAD;
}

/* Latest valid record into *last (returns false if none); *next = first slot after the last used. */
static bool scan(rec_t *last, uint32_t *next)
{
    bool found = false;
    *next = 0;
    for (uint32_t i = 0; i < SLOTS; i++) {
        rec_t r;
        int s = slot_read(i, &r);
        if (s != SLOT_ERASED)
            *next = i + 1u;
        if (s == SLOT_VALID) {
            *last = r;
            found = true;
        }
    }
    return found;
}

bool hal_settings_read(uint8_t buf[SETTINGS_SIZE])
{
    rec_t r;
    uint32_t next;
    if (!scan(&r, &next))
        return false;
    memcpy(buf, r.data, SETTINGS_SIZE);
    return true;
}

void hal_settings_write(const uint8_t buf[SETTINGS_SIZE])
{
    rec_t r;
    uint32_t next;
    bool have = scan(&r, &next);
    if (have && memcmp(r.data, buf, SETTINGS_SIZE) == 0)
        return;                                 /* unchanged: no wear */
    r.seq = have ? (uint16_t)(r.seq + 1u) : 0u;
    memcpy(r.data, buf, SETTINGS_SIZE);
    r.check = fletcher(&r);
    uint32_t base = settings_base();
    if (next >= SLOTS) {
        rails_quiet(QUIET_US);
        rails_hold();
        flash_page_erase(base);
        rails_resume();
        next = 0;
    }
    uint32_t w[SLOT / 4u];
    memcpy(w, &r, SLOT);
    for (uint32_t k = 0; k < SLOT / 8u; k++) {
        rails_quiet(QUIET_US);
        flash_dword_program(base + next * SLOT + 8u * k, w[2u * k], w[2u * k + 1u]);
    }
}
