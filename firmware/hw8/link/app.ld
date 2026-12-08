/* app.ld - application from 0x08002000 (include/image.h) up to 0x08007800: one image for both
 * parts. The last flash page holds the settings (drivers/settings.c): 0x08007800 on a G031C6
 * (32 KB), 0x0800F800 on a G031C8 (64 KB, 0x08007800..0x0800F800 unused). The bootloader and
 * tools/make_image.py refuse anything that reaches the settings page. */
MEMORY
{
    FLASH (rx) : ORIGIN = 0x08002000, LENGTH = 22K
    RAM (rwx)  : ORIGIN = 0x20000000, LENGTH = 8K - 8
}
INCLUDE sections.ld
ASSERT(image_header == 0x080020C0, "image_header must follow the 48-word vector table (include/image.h)")
