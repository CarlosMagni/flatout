/* hexline.h - bootloader logic without registers: serial frames, HMF lines, Intel HEX records,
 * page buffering, image check. boot.c (target) and boot/test_host.c (PC) supply the flash. */
#ifndef HEXLINE_H
#define HEXLINE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "image.h"

#define PAGE_SIZE 2048u
#define FRAME_MAX 260u                    /* 'E' + 256-char line + checksum */
#define LINE_MAX 256u                     /* racelab parse_hmf MAX_LINE_CHARS */
#define BLOCK_MAX 18u                     /* BLE 'F' block */
#define WINDOW_MS 1200u                   /* anti-brick window before a valid app is started: longer
                                             than one RaceLab recovery try (1 s reply timeout) */

/* The last flash page holds the app's settings (drivers/settings.c): never written here. */
static inline uint32_t app_end(uint32_t flash_end) { return flash_end - PAGE_SIZE; }

/* flash interface (addresses absolute, page aligned, len multiple of 8, erased before program) */
bool flash_erase_page(uint32_t addr);
bool flash_program(uint32_t addr, const uint8_t *src, uint32_t len);
const uint8_t *flash_read(uint32_t addr);

typedef struct {
    uint32_t flash_end;                   /* first address past the flash */
    uint32_t n;                           /* HMF bytes decoded so far in this update */
    uint32_t next;                        /* end of the last data record, 0 = app untouched */
    uint32_t page;                        /* page held in buf, 0 = none */
    uint16_t len;                         /* bytes in frame */
    uint16_t line_len;                    /* bytes in line (BLE blocks) */
    bool overflow;
    bool open;                            /* inside a frame whose letter was accepted (echoed) */
    bool reset;                           /* EOF accepted: send the reply, then reset into the app */
    bool stay;                            /* window: a valid update frame came, do not start the app */
    uint8_t frame[FRAME_MAX];
    char line[LINE_MAX];
    uint8_t buf[PAGE_SIZE];
} loader_t;

void loader_init(loader_t *l, uint32_t flash_end);
/* One received byte. Returns what to send now, else NULL: the echo of an update letter (G, E, F) at
 * once, then "$" (done) or "!$" (refused) at the frame's end; "#" at once for any other letter.
 * All flash work is done before it returns. */
const char *loader_byte(loader_t *l, uint8_t c);
void loader_idle(loader_t *l);            /* link silent for a while: drop partial frame and line */
/* Same, during the window before a valid app is started: a valid update frame (GB, an E line, an
 * F block) sets l->stay; no "#" (the app's host gets no answer to its other commands). */
const char *loader_window_byte(loader_t *l, uint8_t c);

uint32_t crc32(uint32_t crc, const uint8_t *p, size_t n);      /* zlib.crc32 */
bool image_valid(uint32_t flash_end);     /* header magic, length and CRC of the app, below app_end() */

#endif
