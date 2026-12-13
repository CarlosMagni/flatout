/* hexline.c - bootloader logic without registers (host-testable, see boot/test_e2e.py).
 *
 * Frames: '"' <letter> <payload> '$' (docs/protocol.md section 2; '"' restarts a frame). As V339,
 * the letter is echoed as soon as it arrives and "$" follows once the frame is done: the Carrera BLE
 * module sends the parameters only after that echo (bench 2026-12-14: with the reply at the end
 * only, it never sent them and no update reached the flash). A refused frame ends "!$" (after the
 * echo a "#" would read as "E" on a serial host, as "E$" does).
 *   GB<chk>          -> "G" "$"   (already in the bootloader)
 *   E<line><chk>     -> "E" "$"   one HMF line (serial; also what the BLE module sends)
 *   F<len><bytes>    -> "F" "$"   append 1..18 raw bytes to the line (a host sending raw BLE blocks)
 *   E<chk>           -> "E" "$"   commit the line
 *   G/E/F frame refused -> "G" "!$"...; any other letter -> "#" at once (no version answer: the host
 *   sees "stuck in bootloader"); bytes outside a frame are ignored
 * HMF line -> Intel HEX record as tools/hmf.py; 16-bit record address = offset from 0x08000000.
 * Records may land in [APP_START, app_end()): the last page (the app's settings) is refused.
 */
#include <string.h>
#include "hexline.h"

#define HMF_K0 0x38u
#define HMF_MUL_INV 0x7E0Du               /* 0xC5 * 0x7E0D = 1 mod 0x10000 */
#define REC_MAX (LINE_MAX / 4u)

void loader_init(loader_t *l, uint32_t flash_end)
{
    memset(l, 0, sizeof *l);
    l->flash_end = flash_end;
}

void loader_idle(loader_t *l)
{
    l->len = l->line_len = 0;
    l->overflow = l->open = false;
}

uint32_t crc32(uint32_t crc, const uint8_t *p, size_t n)
{
    static const uint32_t t[16] = {
        0x00000000u, 0x1DB71064u, 0x3B6E20C8u, 0x26D930ACu, 0x76DC4190u, 0x6B6B51F4u,
        0x4DB26158u, 0x5005713Cu, 0xEDB88320u, 0xF00F9344u, 0xD6D6A3E8u, 0xCB61B38Cu,
        0x9B64C2B0u, 0x86D3D2D4u, 0xA00AE278u, 0xBDBDF21Cu };
    crc = ~crc;
    while (n--) {
        crc ^= *p++;
        crc = crc >> 4 ^ t[crc & 15u];
        crc = crc >> 4 ^ t[crc & 15u];
    }
    return ~crc;
}

bool image_valid(uint32_t flash_end)
{
    image_header_t h;
    memcpy(&h, flash_read(APP_HEADER), sizeof h);
    if (h.magic != IMAGE_MAGIC || h.length < APP_HEADER_OFFSET + sizeof h || h.length > app_end(flash_end) - APP_START)
        return false;
    const uint8_t *app = flash_read(APP_START);
    uint32_t c = crc32(0, app, IMAGE_CRC_OFFSET);
    return crc32(c, app + IMAGE_CRC_OFFSET + 4u, h.length - IMAGE_CRC_OFFSET - 4u) == h.crc;
}

static int hexval(uint8_t c)
{
    if (c >= '0' && c <= '9')
        return c - '0';
    c |= 0x20;
    return c >= 'a' && c <= 'f' ? c - 'a' + 10 : -1;
}

/* HMF line -> Intel HEX record; n = HMF bytes before this line. Record length, or -1. */
static int decode(const char *s, unsigned len, uint32_t n, uint8_t *rec)
{
    unsigned cnt = len / 4u;
    uint8_t sum = 0;
    if (len % 4u || cnt < 5 || cnt > REC_MAX)
        return -1;
    for (unsigned i = 0; i < cnt; i++, n++) {
        uint32_t w = 0;
        for (unsigned j = 0; j < 4; j++) {
            int v = hexval((uint8_t)*s++);
            if (v < 0)
                return -1;
            w = w << 4 | (uint32_t)v;
        }
        w = ((w - ((HMF_K0 + n) & 0xFFu)) * HMF_MUL_INV) & 0xFFFFu;
        if (w > 0xFFu)
            return -1;
        rec[i] = (uint8_t)w;
        sum += (uint8_t)w;
    }
    return rec[0] == cnt - 5 && !sum ? (int)cnt : -1;
}

/* Erase + program the buffered page, read it back. */
static bool flush(loader_t *l)
{
    uint32_t p = l->page;
    l->page = 0;
    if (!p)
        return true;
    return flash_erase_page(p) && flash_program(p, l->buf, PAGE_SIZE) &&
           memcmp(flash_read(p), l->buf, PAGE_SIZE) == 0;
}

static const char *line(loader_t *l, const char *s, unsigned len)
{
    uint8_t rec[REC_MAX];
    int cnt = decode(s, len, l->n, rec);
    if (cnt < 0 && l->n && (cnt = decode(s, len, 0, rec)) >= 0) {
        l->n = l->next = l->page = 0;     /* host resent the image from line 1: new update */
    }
    if (cnt < 0)
        return "#";
    uint32_t addr = BOOT_START + ((uint32_t)rec[1] << 8 | rec[2]), size = rec[0];
    switch (rec[3]) {
    case 0:
        /* range first: a wrong image (e.g. AVR, from 0) is refused before the app is touched */
        if (addr < APP_START || addr < l->next || addr + size > app_end(l->flash_end))
            return "#";
        if (!l->next && !flash_erase_page(APP_START))   /* first data: invalidate the old app */
            return "#";
        l->next = addr + size;
        for (uint32_t i = 0; i < size; i++, addr++) {
            uint32_t page = addr & ~(PAGE_SIZE - 1u);
            if (page != l->page) {
                if (!flush(l))
                    return "#";
                l->page = page;
                memset(l->buf, 0xFF, PAGE_SIZE);
            }
            l->buf[addr - page] = rec[4 + i];
        }
        break;
    case 1:                               /* EOF */
        if (!l->next || !flush(l) || !image_valid(l->flash_end))
            return "#";
        l->reset = true;
        break;
    case 5:                               /* start address: ignored */
        break;
    default:
        return "#";
    }
    l->n += (uint32_t)cnt;
    return "E$";
}

static uint8_t checksum(const uint8_t *p, unsigned n)
{
    unsigned s = 0;
    while (n--)
        s += *p++;
    return (uint8_t)('0' + (s & 15u));
}

static const char *frame(loader_t *l, const uint8_t *f, unsigned n)
{
    switch (f[0]) {
    case 'G':
        return n == 3 && f[1] == 'B' && f[2] == checksum(f + 1, 1) ? "G$" : "#";
    case 'F':
        if (n < 3 || n != 2u + f[1] || f[1] > BLOCK_MAX || l->line_len + f[1] > LINE_MAX)
            return "#";
        memcpy(l->line + l->line_len, f + 2, f[1]);
        l->line_len += f[1];
        return "F$";
    case 'E':
        if (n == 2) {                     /* BLE commit */
            unsigned len = l->line_len;
            l->line_len = 0;
            return len && f[1] == checksum(f, 0) ? line(l, l->line, len) : "#";
        }
        return n > 2 && f[n - 1] == checksum(f + 1, n - 2) ? line(l, (const char *)f + 1, n - 2) : "#";
    }
    return "#";
}

const char *loader_window_byte(loader_t *l, uint8_t c)
{
    const char *r = loader_byte(l, c);
    if (!r || r[0] == '#')
        return NULL;
    if (r[0] == '$')
        l->stay = true;
    return r;
}

const char *loader_byte(loader_t *l, uint8_t c)
{
    if (c == '"') {
        l->len = 0;
        l->overflow = false;
        l->open = true;
        return NULL;
    }
    if (!l->open)                         /* outside a frame, or refused at its letter */
        return NULL;
    if (c != '$') {
        if (l->len < FRAME_MAX)
            l->frame[l->len++] = c;
        else
            l->overflow = true;
        if (l->len != 1)
            return NULL;
        if (c == 'G')
            return "G";
        if (c == 'E')
            return "E";
        if (c == 'F')
            return "F";
        l->open = false;
        return "#";
    }
    unsigned n = l->len;
    bool bad = l->overflow;
    l->len = 0;
    l->overflow = false;
    l->open = false;
    if (!n)
        return "#";                       /* `"$`: no letter, nothing echoed */
    return bad || frame(l, l->frame, n)[0] == '#' ? "!$" : "$";
}
