/* test_host.c - boot/hexline.c on the PC with a RAM flash, driven by boot/test_e2e.py.
 *
 * Usage: boot_host FLASH_FILE [FLASH_BYTES [window]]
 *   FLASH_FILE: 64 KB image of the flash from 0x08000000, loaded then saved back
 *   FLASH_BYTES: flash size of the part (default 65536; 32768 = G031C6)
 *   window: model a reset (boot.c): with a valid app, listen first (loader_window_byte); a 0x00
 *     byte or EOF = the window expired, the app is started ('J' on stdout); after a valid update
 *     frame, go on as the bootloader
 *   stdin: serial bytes, a 0x00 byte = link idle (loader_idle); stdout: replies, '!' = reset
 * Exit: 0 valid app in flash at the end, 1 no valid app, 2 error.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "hexline.h"

static uint8_t flash[0x10000];
static uint32_t flash_end;
static loader_t loader;

static bool in_app(uint32_t addr, uint32_t len)
{
    return len && addr >= APP_START && addr + len <= app_end(flash_end);
}

bool flash_erase_page(uint32_t addr)
{
    if (!in_app(addr, PAGE_SIZE) || addr % PAGE_SIZE)
        return false;
    memset(flash + (addr - BOOT_START), 0xFF, PAGE_SIZE);
    return true;
}

bool flash_program(uint32_t addr, const uint8_t *src, uint32_t len)
{
    if (!in_app(addr, len) || addr % 8 || len % 8)
        return false;
    for (uint32_t i = 0; i < len; i++)
        if (flash[addr - BOOT_START + i] != 0xFF)   /* real flash: program erased cells only */
            return false;
    memcpy(flash + (addr - BOOT_START), src, len);
    return true;
}

const uint8_t *flash_read(uint32_t addr)
{
    return flash + (addr - BOOT_START);
}

int main(int argc, char **argv)
{
    if (argc < 2 || crc32(0, (const uint8_t *)"123456789", 9) != 0xCBF43926u)
        return 2;
    flash_end = BOOT_START + (argc > 2 ? (uint32_t)strtoul(argv[2], NULL, 0) : sizeof flash);
    FILE *f = fopen(argv[1], "rb");
    if (!f || fread(flash, 1, sizeof flash, f) != sizeof flash || fclose(f))
        return 2;
    loader_init(&loader, flash_end);
    bool jumped = false;
    if (argc > 3 && !strcmp(argv[3], "window") && image_valid(flash_end)) {
        for (int c; !loader.stay && (c = getchar()) != EOF && c;) {
            const char *reply = loader_window_byte(&loader, (uint8_t)c);
            if (reply)
                fputs(reply, stdout);
        }
        jumped = !loader.stay;
        if (jumped)
            putchar('J');
    }
    for (int c; !jumped && !loader.reset && (c = getchar()) != EOF;) {
        const char *reply = NULL;
        if (c)
            reply = loader_byte(&loader, (uint8_t)c);
        else
            loader_idle(&loader);
        if (reply)
            fputs(reply, stdout);
    }
    if (loader.reset)
        putchar('!');
    f = fopen(argv[1], "wb");
    if (!f || fwrite(flash, 1, sizeof flash, f) != sizeof flash || fclose(f))
        return 2;
    return image_valid(flash_end) ? 0 : 1;
}
