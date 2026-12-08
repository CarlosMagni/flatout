/* pinfinder.ld - the pin finder, alone at 0x08000000 (no bootloader, no image header).
 * The first 2 KB of RAM hold pf_shared_t at a fixed address for tools/pinfinder.py. */
MEMORY
{
    FLASH (rx)  : ORIGIN = 0x08000000, LENGTH = 32K
    SHARED (rw) : ORIGIN = 0x20000000, LENGTH = 2K
    RAM (rwx)   : ORIGIN = 0x20000800, LENGTH = 6K
}
SECTIONS
{
    .pf_shared (NOLOAD) : { KEEP(*(.pf_shared)) } > SHARED
}
INCLUDE sections.ld
ASSERT(pf == 0x20000000, "pf must sit at 0x20000000 (tools/pinfinder.py)")
