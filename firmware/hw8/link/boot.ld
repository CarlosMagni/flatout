/* boot.ld - bootloader, flash pages 0..3. RAM ends 8 bytes early: boot magic word
 * (include/image.h BOOT_MAGIC_ADDR) + keeps the initial MSP 8-byte aligned. */
MEMORY
{
    FLASH (rx) : ORIGIN = 0x08000000, LENGTH = 8K
    RAM (rwx)  : ORIGIN = 0x20000000, LENGTH = 8K - 8
}
INCLUDE sections.ld
