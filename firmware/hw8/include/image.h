/* image.h - flash/RAM map shared by the bootloader (boot/), the app and tools/make_image.py.
 *
 * Flash: 0x08000000 bootloader (8 KB, pages 0..3), 0x08002000 app up to the end of flash
 * (32 or 64 KB part, the bootloader reads FLASH_SIZE at runtime).
 * The app image starts with its vector table (48 words), then image_header_t at APP_HEADER.
 * make_image.py fills length and crc after linking:
 *   length = size of the app binary in bytes, counted from APP_START
 *   crc    = CRC-32 (zlib / IEEE 802.3) of bytes [APP_START, APP_START + length),
 *            the 4 bytes of the crc field itself skipped.
 * tools/make_image.py parses the "#define NAME 0x...u" lines below: keep that form.
 */
#ifndef IMAGE_H
#define IMAGE_H

#include <stdint.h>

#define BOOT_START 0x08000000u
#define APP_START 0x08002000u
#define APP_HEADER_OFFSET 0xC0u           /* 16 core + 32 IRQ vectors */
#define APP_HEADER (APP_START + APP_HEADER_OFFSET)
#define IMAGE_MAGIC 0x9001C0DEu

/* Last word of RAM, outside every linker section: survives a reset (not a power cycle).
 * BOOT_STAY_MAGIC there = the bootloader stays in update mode. */
#define BOOT_MAGIC_ADDR 0x20001FFCu
#define BOOT_STAY_MAGIC 0xB007B007u
/* TAMP backup register 0 = STANDBY_MAGIC: hal_standby went to Shutdown (16 bits set, ES0487 2.2.11) */
#define STANDBY_MAGIC 0x5AA5A55Au
#define BOOT_MAGIC (*(volatile uint32_t *)BOOT_MAGIC_ADDR)

typedef struct {
    uint32_t magic;                       /* IMAGE_MAGIC */
    uint32_t length;                      /* patched by make_image.py */
    uint32_t crc;                         /* patched by make_image.py */
    char version[8];                      /* "8400", NUL padded */
} image_header_t;

#define IMAGE_CRC_OFFSET (APP_HEADER_OFFSET + 8u)   /* offset of .crc from APP_START */

#endif
