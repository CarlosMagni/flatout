# hw8 system, flash, bootloader and startup code vs RM0444 / DS12992 / ES0487 (review, 2026-12-06)

This is a read-only review of `drivers/system.c`, `drivers/settings.c`, `boot/boot.c`, `boot/hexline.c/.h`,
`startup/startup.c`, `link/*.ld`, `include/image.h`, `tools/make_image.py` and the `Makefile` flags. I
checked them register by register for bugs that would show on the first boot of a board that has never
run this code. Every register value was also checked in the disassembly of the built ELF, not only
in the C source.

Sources (read as text):
- **RM0444 Rev 6** (Dec 2024, 1384 pages), "RM" below. The ST PDF is larger than the 10 MB WebFetch limit,
  so the text came from the pdftotext copy of that PDF already in this session's scratchpad
  (`scratchpad/rm/rm.txt`). Spot checks against the docs.dirba.io HTML mirror of RM0444 agreed.
- **DS12992 Rev 4** (Jun 2025), STM32G031x4/x6/x8 datasheet, "DS" below. Fetched with WebFetch from
  st.com and converted with pdftotext.
- **ES0487 Rev 7**, STM32G031/G041 errata, "ES" below. Fetched the same way. Two entries (2.2.3 and
  2.2.11) apply to this code.
- **PM0223 Rev 10**, STM32 Cortex-M0+ programming manual, "PM" below, for VTOR, WFI and SysTick.
- CMSIS `third_party/cmsis_device_g0/stm32g031xx.h`, `core_cm0plus.h`.

Board facts used: STM32G031C6 (32 KB flash, 8 KB SRAM), HSI16 only, X1 on PC14/PC15. `docs/hw8-pins.md`
(a guess, not measured) puts the UART on USART2 PA2/PA3, track power on PB1, the burst on PF0 and SWD
on PA13/PA14. `board.h` still has every pin as `BOARD_TODO`.

---

## 0. Build and tests

I built into a scratch directory (`make B=<scratch> ...`) so that `build/` stays as it was.

| Target | Result |
|---|---|
| `make all` | OK, no warning. boot.bin 2360 B (max 8192); app.bin 15076 B (max 22528), .bss 1500 B, `_ebss` 0x200005DC, `_estack` 0x20001FF8; app.HMF 944 lines, CRC 30727d76 |
| `make boot-test` | OK, all 14 cases passed (range refusals, settings page refused on 32 and 64 KB parts, anti-brick window, restart from line 1) |
| `make test` | OK, "all app tests passed", RaceLab check OK |
| `make drivers-test` | OK, "drivers host check: ok" |

These host tests check the logic only. None of them touches a real register, so they cannot catch any
of the findings below.

---

## 1. Blocking, or possibly blocking, the first boot

The code has **no unconditional boot blocker**. Clocks, flash latency, the vector tables, the
bootloader-to-app jump, the image header and CRC, and the IWDG are all correct (section 4). Three
conditions outside the code can still stop the first boot. All three depend on the chip's state, not
on the source.

| # | Kind | One line |
|---|---|---|
| B1 | Procedure | After the first SWD flash, a reset that is not a power-on boots ST's ROM bootloader (EMPTY flag), not ours |
| B2 | Option bytes from the stock firmware | WWDG_SW=0, nBOOT_SEL/nBOOT0, RDP1 with PA14-BOOT0 (ES 2.2.3), WRP/PCROP, or BOOT_LOCK can each stop or brick the boot. The firmware never checks them |
| B3 | Option byte + code (`boot.c:160`) | If RAM_PARITY_CHECK=0, the bootloader reads the uninitialised `BOOT_MAGIC` at power-on. The parity NMI then keeps the bootloader resident at every power-up |

### B1. EMPTY flag: the first SWD-flashed boot can land in system memory
- **Where:** the first-flash procedure (README "make combined ... for the first SWD flash"). This is not
  in the code: the ROM runs before our bootloader does.
- **What the RM says:** RM 2.5.4. The EMPTY flag "is updated by hardware only during the loading of option
  bytes". It is set when 0x0800 0000 reads as all ones, and "a power on reset or setting of OBL_LAUNCH bit
  ... is required to clear the EMPTY flag (the system reset has no impact on this flag)". Table 8,
  note 1: "Boot forced to system memory when EMPTY bit ... is set". The RM 2.5.4 note says the same.
- **Effect:** this hits any path where flash is blank at an option-byte load. For example: the RDP
  regression that erases the stock firmware reloads the option bytes, or the board is power-cycled
  between the erase and the program. In that case, after `full.bin` is programmed, the debugger's reset
  (a system reset) starts ST's ROM bootloader. Our code looks dead even though it is fine.
- **Severity:** blocks boot (procedure only).
- **Fix:** after the first SWD programming, **power-cycle the board** before judging the boot.
  Alternatively, over SWD, clear `FLASH_ACR.EMPTY` (bit 16, RM 3.7.1: "The bit can be set and reset by
  software") or set `FLASH_CR.OBL_LAUNCH`. Add one line to README §first flash. The firmware itself
  never writes page 0 after that, so EMPTY stays 0 from then on.

### B2. Option bytes are inherited from the stock firmware and never checked
- **Where:** nothing in boot/ or drivers/ reads `FLASH->OPTR`, `WRP1xR`, `PCROP1xxR` or `SECR`. The CU
  arrives with the stock firmware's option bytes, not the factory ones.
- **What the RM says:** the factory values come from RM 3.4, Table 17 ("Factory value" row of
  FLASH_OPTR). The table below lists what this firmware needs and why.

  | Field | Needed | Factory (Table 17) | What happens otherwise |
  |---|---|---|---|
  | RDP | 0xAA | 0xAA | Level 1 + BOOT0 pin selection does not boot from flash (ES 2.2.3, silicon Rev Z only). Level 1 + BOOT_LOCK = debug lost for good (RM 3.7.21 Caution: "there is no way to recover") |
  | nBOOT_SEL / nBOOT0 / nBOOT1 | 1 / 1 / 1 | 1 / 1 / 1 | nBOOT_SEL=1 + nBOOT0=0: boots system memory or SRAM (Table 8). nBOOT_SEL=0: PA14-BOOT0, which is also SWCLK, decides (Table 8, ES 2.2.10) |
  | WWDG_SW | 1 | 1 | 0 = hardware WWDG "always enabled after a reset, it cannot be disabled" (RM 29.3.2). Nothing ever refreshes it, so it resets every ~16 ms and the bootloader never gets past its window. The 16 ms comes from WWDG_CR and WWDG_CFR resetting to 0x7F (RM 29.5.1/29.5.2: T=0x7F, WDGTB=0). The reset fires on T 0x40→0x3F (RM 29.5.1), which takes 64 × 4096 PCLK cycles at 16 MHz |
  | RAM_PARITY_CHECK | 1 (disabled) | 1 | See B3 |
  | nRST_SHDW | 1 | 1 | 0 = "Reset generated when entering the Shutdown mode" (RM 3.7.8). `hal_standby` then reboots the CU instead of turning it off |
  | IWDG_SW | 1 (0 works too) | 1 | 0 = hardware IWDG, about 512 ms at reset values (DS Table 67). The bootloader kicks it (`boot.c:162,170,187`), so it is harmless |
  | NRST_MODE | 11 (or 01) | 11 | 10 = GPIO: no external reset (RM 5.1.2), so there is no connect-under-reset and no NRST wake from Shutdown |
  | WRP1A/WRP1B | none (STRT > END) | STRT=0x3F, END=0 | Erase or program in a protected page sets WRPERR and is aborted (RM 3.3.7). That breaks the bootloader update and the settings |
  | PCROP1A/1B | none | STRT=0xFF, END=0 | Same, plus reads return stale data (ES 2.2.7, Rev Z only) |
  | SECR.BOOT_LOCK / SEC_SIZE | 0 / 0 | (reset 0) | See RDP row |

- **Severity:** blocks boot if the stock values differ (WWDG_SW, nBOOT*, RDP/BOOT0, WRP/PCROP). Otherwise
  it breaks a feature (nRST_SHDW, NRST_MODE).
- **Fix:** before the first flash, read the option bytes over SWD and write them down
  (FLASH_OPTR @0x1FFF7800 and the following words). Also read `DBGMCU_IDCODE.REV_ID`: ES 2.2.3, 2.2.7
  and 2.2.9 apply to Rev Z only, while ES 2.2.5, 2.2.10 and 2.2.11 apply to every revision. Then program
  the factory values above. Do this from a stable supply: ES 2.2.9 says an option-byte mismatch sets RDP
  Level 1, and on Rev Z also sets BOOT_LOCK. No firmware change is needed.

### B3. `boot.c:160` reads `BOOT_MAGIC` from SRAM that was never written
- **Code:** `bool stay = BOOT_MAGIC == BOOT_STAY_MAGIC;` at 0x20001FFC, at every reset, including power-on.
- **What the RM says:** RM 2.3, "Parity check": "If one bit fails, an NMI is generated ... a bus error is
  generated (triggering a HardFault exception) together with the NMI". Its note adds: "it is advised to
  initialize by software the whole SRAM ... to avoid getting parity errors when reading non-initialized
  locations". The check is active when OPTR.RAM_PARITY_CHECK = 0 (RM 3.7.8, bit 22).
- **Effect when parity is enabled:** the power-on read fails. The bootloader's `NMI_Handler`
  (`boot.c:118`) writes `BOOT_STAY_MAGIC` and resets. On the next boot the bootloader reads STAY and
  stays waiting for an update. The app never starts after a power-on. The app may trip too. For example,
  `rails.c:182` (`rail_word_t c = *w;`) copies a struct with a trailing padding byte, built on the stack
  at `words.c:268/343`, and nothing guarantees that byte was ever written.
- **Severity:** blocks boot, only if the stock option bytes enabled parity. The factory value is 1 (disabled).
- **Fix:** keep RAM_PARITY_CHECK = 1, as part of the B2 checklist. Moving the flag out of SRAM is not
  enough on its own, because of the app side. If a code guard is wanted anyway, keep the stay flag in
  `TAMP->BKP1R` instead of SRAM. Backup registers have no parity and are "not reset by system reset"
  (RM 31.3.4). This needs PWREN and RTCAPBEN plus DBP for the write.

---

## 2. Breaks a feature

| # | One line |
|---|---|
| F1 | `hal_standby` calls WFI with SysTick and peripheral IRQs pending, so Shutdown is usually refused. It is reached only through an IWDG reset and the 1.2 s bootloader window |
| F2 | `system.c:88-89` reads TAMP on the instruction right after enabling its clock. RM 5.2.17 gives a 2-cycle delay, so the standby marker can be missed |
| F3 | ES 2.2.11: the RTC domain may survive a power-off with garbage. A stray LSCOEN then drives the clock on PA2, which is the UART TX |

### F1. Shutdown entry with interrupts pending (`system.c:63-82`)
- **Code:** `shutdown()` does `__disable_irq()` (PRIMASK=1), writes PUCR/PDCR, APC, BKP0R, CWUF, LPMS=1xx and
  SLEEPDEEP, then `for (;;) __WFI();`. Called from `hal_standby` (`:137-144`), SysTick is still
  running with TICKINT=1 (`SysTick_Config`, `:105`). TIM3, TIM2, ADC/DMA and USART IRQs are still enabled
  in the NVIC.
- **What the RM and PM say:**
  - RM 4.3.9, Table 34 (Shutdown mode entry): "No interrupt (for WFI) or event (for WFE) is pending".
  - PM 3.7.12: WFI ends on "An interrupt becomes pending which would preempt if PRIMASK.PM was clear".
    Its note adds: "it is assumed that WFI might behave as a NOP".
- **Effect:**
  - SysTick pends within 1 ms. With PRIMASK set it stays pending, so every WFI returns at once and the
    loop spins.
  - The IWDG is not kicked any more, so it resets the chip after 235–271 ms (DS Tables 42/67: LSI 29.5–34
    kHz, /8, RLR 999).
  - The bootloader then runs its 1.2 s window, with every pin back to reset state, so the track power
    gate is left to its external pull. After that, `hal_init` sees `BKP0R == STANDBY_MAGIC &&
    IWDGRSTF` and calls `shutdown()` from a clean state, which works.

  So standby works, but by detour: about 1.5 s late, with the pins floating, and only if F2 does not
  hit. The comment at `:86-87` gives the wrong reason. RM 4.3.9 says the LSI is switched off in
  Shutdown ("The PLL, the HSI16, the LSI and the HSE oscillators are also switched off"), so the IWDG
  cannot run there.
- **Severity:** breaks feature (standby is late and nondeterministic). It is not a boot blocker.
- **Fix** (`system.c`, in `shutdown()` right after `__disable_irq();`, and a DSB before the WFI loop):
  ```c
  SysTick->CTRL = 0;                          /* RM0444 Table 34: no interrupt pending at WFI */
  SCB->ICSR = SCB_ICSR_PENDSTCLR_Msk;
  NVIC->ICER[0] = 0xFFFFFFFFu;                /* disabled IRQs cannot end WFI (PM0223 3.7.12) */
  NVIC->ICPR[0] = 0xFFFFFFFFu;
  ...
  __DSB();
  for (;;)
      __WFI();
  ```
  Keep the IWDG path in `hal_init` as a fallback, and rewrite its comment: the fallback is for a refused
  WFI, not for an IWDG running in Shutdown.

### F2. TAMP is read before its clock is active (`system.c:88-89`)
- **Code:** `RCC->APBENR1 |= RCC_APBENR1_PWREN | RCC_APBENR1_RTCAPBEN; if (TAMP->BKP0R == STANDBY_MAGIC)`.
  In the binary, `str` to RCC_APBENR1 at 0x08004fe8 is followed directly by `ldr` from TAMP_BKP0R at
  0x08004fea.
- **What the RM says:** RM 5.2.17: "When the clock to a peripheral or I/O port is not active, the read and
  write accesses to its registers are not effective." The Caution adds: "After the enable bit is set,
  there is a 2-clock-cycle delay before the clock be active, which the software must take into account."
- **Effect:** the TAMP read can return 0. The F1 fallback then boots the CU normally instead of going back
  to Shutdown, and the marker stays set. TIM2 (`:98-99`) is safe as compiled, with 5 instructions
  between the enable and the PSC write. It would break silently if the code moved: PSC=0 makes TIM2 run
  at 64 MHz, and all the µs and ms timing goes with it.
- **Severity:** breaks feature (standby fallback). Latent for TIM2.
- **Fix:** read the enable register back after each enable, which is ST's LL pattern:
  `RCC->APBENR1 |= ...; (void)RCC->APBENR1;` at `:88` and `:98`. `boot.c` (`UART_CLOCK_ON`, `gpio.h`
  `RCC->IOPENR |=`) is fine: the first access there is an AFR read whose reset value is 0 anyway.

### F3. ES 2.2.11: the RTC domain may not be reset at power-on
- **Where:** nothing handles it. This design uses Shutdown plus a backup register, which is exactly the
  case the erratum describes.
- **What ES 2.2.11 says:** "The RTC domain reset may be missed upon a power-on following a power-off, if its
  supply voltage drops during the power-off phase hitting a window" (100–700 mV). "This missed reset
  results in unpredictable values of the RTC domain registers ... (such as driving the LSCO output pin on
  PA2 ...)".
- **Effect here:** if RCC_BDCR.LSCOEN is set, PA2 outputs LSI or LSE ("When this additional function is
  activated on a GPIO, its input buffer is disabled by hardware", RM 5.2.15). PA2 is the USART2 TX in
  `hw8-pins.md`. Both the bootloader replies and the app's link go dead until the next RTC-domain reset,
  and only SWD can recover. Other possible garbage: LSEON on the PC14/PC15 crystal, or a TAMP enable whose
  flag keeps BKPxR "forced to reset value" (RM 31.6.8), which breaks F1. The probability per power cycle
  is low; the consequence is a CU with no PC link.
- **Severity:** breaks feature (rare).
- **Fix:** add the ES workaround at the top of `boot.c` `main()`, before `uart_init()`, because PA2 is
  used there first. Move `STANDBY_MAGIC` to `include/image.h`. ES suggests a value with 16 bits set and
  16 clear, for example `0x5AA5A55Au`; the current `0x57A1DB1E` has 18. `RCC_CSR.PWRRSTF` is the RM name
  of the erratum's "BORRSTF".
  ```c
  RCC->APBENR1 |= RCC_APBENR1_PWREN | RCC_APBENR1_RTCAPBEN;
  (void)RCC->APBENR1;
  if ((RCC->CSR & RCC_CSR_PWRRSTF) && TAMP->BKP0R != STANDBY_MAGIC) {   /* ES0487 2.2.11 */
      PWR->CR1 |= PWR_CR1_DBP;
      RCC->BDCR = RCC_BDCR_BDRST;
      (void)RCC->BDCR;
      RCC->BDCR = 0;
      RCC->CSR |= RCC_CSR_RMVF;                 /* ES step d: else the next system reset wipes BKPxR again */
  }
  ```
  The RMVF inside the branch is required. PWRRSTF otherwise stays set across every system reset of the
  power-on session (bootloader NMI/HardFault, post-update reset, `hal_enter_bootloader`), and each of
  those resets would wipe the backup registers again. That breaks F1, and the B3 option of moving the
  stay flag to BKP1R would become a reset loop on a torn image. The app is unaffected: after that branch
  BKP0R = 0, so `hal_init` (`system.c:89-95`) never looks at IWDGRSTF.

---

## 3. Minor

- **M1. SysTick is started before the drivers exist (`system.c:105-106` vs `:116`).** `board_tick_1ms`
  (`track_tick`, `sensors_tick`, `panel_tick`) can fire in the middle of `board_init()`. For example,
  `track_tick` can call `adc_start()` while `track_init` is still configuring the ADC. Nothing in
  `board_init` waits on `hal_millis`. **Fix:** move the two SysTick lines after `board_init();`. TIM2 is
  already running, and `SysTick_Handler`'s catch-up loop (`:150-153`) absorbs the gap.
- **M2. The NMI handler swallows any ECC double error (`system.c:157-163`).** ECCD from a code fetch,
  or from a read outside `flash_read`, sets the flag and returns, so execution carries on with
  corrupted data. RM 3.3.3 says: "When two errors are detected, a flag ECCD ... In this case, a NMI is
  generated". It is not limited to data reads. The RM 3.7.6 ADDR_ECC wording ("double-word offset
  (multiple of 64 bits)") versus the 14-bit CMSIS mask is too ambiguous to filter on. **Fix:** set
  `static volatile bool flash_reading` around the `memcpy` in `flash_read` (`:175-180`). Take the
  ECCD/return path only `if (flash_reading)`, and reset otherwise.
- **M3. `settings.c:98,106` ignore the result of erase and program.** On WRPERR (B2) or PROGERR the record is
  silently lost. The defaults are kept, which is the intended V339 behaviour, so there is no data
  hazard. RM 3.3.3 adds that after an ECC error, "a new read at the failing address may not generate an
  ECC error if the data is still present in the current buffer". A torn slot can then read back without
  the NMI flag. The Fletcher-16 check still rejects it, and a valid record is never all-0xFF (the
  checksum of all-0xFF is 0x0000), so the scan stays correct. No change needed. Optionally count
  failures for the debugger.
- **M4. The bootloader leaves every pin floating for 1.2 s at each reset.** That covers power-on, IWDG,
  HardFault and F1. Track power (PB1 through D6 to T12, per `hw8-pins.md`) then depends on its external
  pull until `board_init`. This is not an RM issue. **Check on the board:** the T12 gate must be held
  off with MCU pins in reset state (input floating). If it is not, drive it off first thing in
  `boot.c` `main()`:
  `gpio_write(BOARD_TRACK_POWER, !BOARD_TRACK_POWER_ACTIVE_HIGH); gpio_setup(BOARD_TRACK_POWER, GPIO_OUT, GPIO_NOPULL, 0);`.
- **M5. Busy-waits without a timeout** (`system.c:41,44,48,51,112`; `boot.c` UART). Each wait has a
  hardware-guaranteed end: LATENCY read-back (RM 3.7.1, "becomes effective when it returns the same value
  upon read"), HSIRDY, PLL lock (≤ 40 µs, DS Table 43), SWS, and IWDG_SR (LSI starts in ≤ 130 µs, DS
  Table 42). No change needed. The only realistic hang is a dead LSI, which no watchdog could cover
  anyway.
- **M6. Debugging:** RM 28.3.5 says the IWDG freezes while the core is halted only through DBGMCU, and the
  firmware does not set it. A halted debug session therefore resets after 250 ms. This is expected; set
  DBG_IWDG_STOP from the debugger if it gets in the way.

---

## 4. Checked and correct

### Clock (`system.c:38-53`, `boot.c:143,165`)
- **Flash latency:** FLASH_ACR is written as `(ACR & 0xFFFFFCF8) | 0x302`: LATENCY=010, PRFTEN, ICEN. The
  reserved bit 10 (reset 1) is preserved. RM 3.3.4 Table 13 allows "2 WS ... ≤ 64" MHz in Range 1. The
  RM 3.3.4 "Increasing the CPU frequency" order (LATENCY, read back, then SW) is followed.
- **Voltage range:** Range 1 is the reset state (PWR_CR1 reset 0x0000 0208, VOS=01, RM 4.4.1) and is never
  changed.
- **PLL:** RCC_PLLCFGR is written as 0x30000802 (checked in the binary).
  - PLLSRC=10 (HSI16), M=000 (/1), so the PLL input is 16 MHz. RM 5.4.4 requires 2.66–16 MHz, and DS
    Table 43 gives the same range.
  - N=8, a valid value (RM: "0001000: 8"). VCO = 128 MHz (RM: "between 96 and 344 MHz").
  - R=001 (/2), so PLLRCLK = 64 MHz (RM: "must ... not ... exceed 64 MHz").
  - PLLREN is set. P=00000 and Q=000 are "Reserved", but the outputs are disabled and these values match
    the reset value 0x0000 1000.
  - The register is written while the PLL is off, which RM 5.4.4 requires ("can be written only when the
    PLL is disabled").
- **System clock switch:** SW=010 selects PLLRCLK and SWS is polled (RM 5.4.3). HPRE and PPRE stay at
  reset (/1), so HCLK = PCLK = 64 MHz.
- **Timers and UART clocks:** TIM2 gets 64 MHz, so PSC=63 gives 1 µs. TIM2 is 32-bit (DS §3.16).
  USART1SEL and USART2SEL reset to 00 = PCLK (RM 5.4.21), so BRR 3333 in the app and 833 in the
  bootloader (HSISYS 16 MHz: RCC_CR power-on reset 0x0000 0500, HSIDIV 000 = /1).
- **HSE:** HSEON is never set, so PF0 and PF1 stay GPIO.
- **SysTick:** `SysTick_Config(64000)` fits in 24 bits with the clock source = HCLK. The bootloader uses
  LOAD 15999 with COUNTFLAG polling (PM 4.4).

### Flash program and erase (`system.c:182-227`, `boot.c:55-108`)
- **Unlock:** KEY1 0x45670123 then KEY2 0xCDEF89AB, only while LOCK is set (RM 3.3.6). The register is
  locked again after each operation.
- **Erase:** follows RM 3.3.7 steps 1–6: wait for BSY1, clear the errors, wait for CFGBSY, write PER+PNB,
  then STRT in a second write, then wait for CFGBSY (the code waits for BSY1|CFGBSY). PER and PNB are
  cleared afterwards. PNB = 15 for 0x08007800 (2 KB pages, RM 3.3.1 and DS Table 44).
- **CFGBSY rule:** FLASH_CR is never written while CFGBSY=1. RM 3.7.4 says it "must not be written (this
  causes HardFault)". I confirmed the write order in the disassembly of `flash_begin`, `flash_end` and
  `flash_page_erase`.
- **Programming:** follows RM 3.3.8 standard programming. PG is set, then two 32-bit stores to an
  8-aligned address (avoids SIZERR and PGAERR), then a wait. The bootloader keeps PG set across double
  words, which is allowed ("Clear the PG bit ... if there no more programming request"). EOP is not
  polled, which is correct because "This bit is set only if ... EOPIE=1" (RM 3.7.4).
- **Error mask:** `FLASH_ERRORS` = 0x3FA (OPERR, PROGERR, WRPERR, PGAERR, SIZERR, PGSERR, MISERR,
  FASTERR). It is cleared before each operation (RM: "If not, PGSERR is set") and checked after.
  OPTVERR and RDERR are rightly left out: they are not among the PGSERR causes listed in RM 3.7.4.
- **PROGERR:** no non-erased double word is ever re-programmed. The settings log only appends after the
  last non-erased slot, and the bootloader erases before it programs. ES 2.2.5 (zeros over ones) is
  never triggered.
- **Erase stall:** a flash read during an operation "stalls the bus" (RM 3.3.6), and the design accounts
  for it. `ms` follows TIM2. tERASE ≤ 40 ms (DS Table 44) is well under the 235 ms minimum IWDG
  period. A full bootloader page takes at most about 72 ms (40 ms erase plus 256 × 125 µs).
- **ECC:** ECCD raises the NMI (RM 3.3.3). The handler clears it with write-1 (RM 3.7.6), and the RM
  says it must be cleared before ECCR updates again. On virgin double words, "two errors detection is
  not supported" (RM 3.3.3), so a torn slot may read back wrong without an NMI. The Fletcher check in
  the last double word catches that.
- **Settings layout:** slot 24 B = 3 double words, 85 × 24 = 2040 ≤ 2048. Every double word is 8-aligned.
- **`flash_read` ordering:** `memcpy` is an out-of-line call (`-ffreestanding` implies `-fno-builtin`;
  confirmed in the disassembly at 0x08005242). The volatile flag accesses therefore cannot be reordered
  around the flash loads. After the first failing byte of a double word, at least 7 more byte reads
  follow before the flag is tested, which leaves time for the NMI.
- **`settings_base()`:** computed from `FLASH_SIZE` ((*(0x1FFF75E0) & 0x7F) << 10), the same way in the
  bootloader and the app.

### Bootloader, startup, link, image
- **Vector tables:** 16 core + 32 IRQ entries (0xC0 B). I checked the index of each handler in both
  binaries:
  - app: NMI=2, HardFault→Default=3, SysTick=15, EXTI0_1=21, ADC1=28, TIM2=31, TIM3=32, TIM14=35,
    TIM16=37, USART1=43.
  - The reserved IRQs 8, 20, 30 and 31 are 0.
  - In the bootloader, SysTick points to Default_Handler, which is fine because TICKINT is never set.
- **VTOR:** PM 4.3.4 gives "Bits 31:7 TBLOFF". 0x08000000 and 0x08002000 are 8 KB-aligned, more than the
  256 B a 48-entry table needs. `__VTOR_PRESENT 1`. VTOR is set before the MSP and branch in
  `jump_to_app`, and again in `Reset_Handler`.
- **Jump to the app:** MSP = vt[0] = 0x20001FF8, which is 8-byte aligned. The branch target is vt[1] =
  0x080058B9, with the Thumb bit set. Before the jump no IRQ is enabled, SysTick CTRL = 0 (TICKINT was
  never set, so nothing is pending), and USART is pulsed through APBRSTR and its clock gated off.
- **`Reset_Handler`:** copies .data (empty in the app) and zeroes .bss. `BOOT_MAGIC` (0x20001FFC) is outside
  both images' RAM regions (`LENGTH = 8K - 8`) and above the initial stack. SRAM is kept across system
  reset (the design relies on it; see section 5).
- **Image header:** asserted at 0x080020C0. The CRC layout (skip the 4 bytes at 0xC8) and the length are
  identical in `make_image.py:42-43` and `hexline.c:46-55`, and boot-test passes against the real
  app.bin. APP_MAX = 0x5800 matches `app.ld` LENGTH 22K, which ends at the settings page 0x08007800.
- **Protected pages:** the bootloader can never erase or write pages 0–3 or the settings page
  (`in_app`, `app_end`). It never touches 0x08000000, so EMPTY stays 0 once set right.
- **Bootloader UART:** CR3.OVRDIS is written while UE=0, as RM 33.8.4 requires ("This bit can only be
  written when the USART is disabled (UE = 0)"). Polling with OVRDIS keeps RXNE alive through overruns.
- **Recovery path:** an app HardFault resets through `Default_Handler`, and the 1.2 s window comes before
  the app at every reset. The firmware never clears `FLASH_ACR.DBG_SWEN` and never sets SEC_PROT, so SWD
  stays usable.
- **Makefile:**
  - `-mcpu=cortex-m0plus -mthumb` is set at both compile and link, so the right libgcc multilib is used.
  - `-nostdlib ... -lgcc` provides `__aeabi_uidivmod` for the `% 255`.
  - `-fno-tree-loop-distribute-patterns` stops GCC from turning `memcpy` and `memset` into calls to
    themselves.
  - `--gc-sections` is used with `KEEP(.isr_vector)` and `KEEP(.image_header)`.

### Low power, backup domain, reset flags (`system.c:55-95`)
- **Shutdown setup:** LPMS = 100 selects Shutdown (RM 4.4.1, "1xx"). SLEEPDEEP is set, and CWUF = 0x2B
  clears the WUFx flags, as Table 34 asks.
- **Pull registers:** the PUCRx/PDCRx address arithmetic `(&PWR->PUCRA)[2*port + (pd)]` lands on A 0x20, B
  0x28, C 0x30, D 0x38 and F 0x48, which matches the CMSIS struct. Port E (0x40/0x44, reserved) is never
  used. APC is set (RM 4.4.3: "determines whether the ... PWR_PUCRx and PWR_PDCRx ... are applied").
- **Backup register:** DBP is set before the BKP0R write (RM 31.3.3: "DBP bit must be set in order to
  enable TAMP registers write access"). BKP0R survives a system reset (RM 31.3.4) and Shutdown (RM 4.3.9:
  contents lost "except for registers in the RTC domain").
- **No lock-up after Shutdown:** waking from Shutdown is a power-on reset (RM 4.3.9: "A power-on reset
  occurs when exiting from Shutdown mode"), and the RCC_CSR reset flags "are only reset upon power reset"
  (RM 5.4.24). After an NRST wake, IWDGRSTF is therefore 0, and `hal_init` cannot loop back into
  Shutdown.

### IWDG (`system.c:108-114`, `boot.c`)
- **Start sequence:** CCCC → 5555 → PR → RLR → wait `IWDG_SR == 0` → AAAA. This is exactly RM 28.3.2,
  "window option is disabled", steps 1–6. WINR stays at 0xFFF.
- **Timeout:** PR=001 gives /8 (RM 28.4.2) and RLR=999 gives 250 ms at 32 kHz. Over the full LSI range
  (29.5–34 kHz, DS Table 42) that is 235–271 ms.
- **Worst blocking paths:** the settings erase (≤ 40 ms) and `hal_enter_bootloader` (≤ 133 ms TX drain,
  kicked first) both fit.
- **Bootloader kicks:** they cover a hardware IWDG (RM 28.3.3) and the case the RM leaves open (section
  5), an IWDG still running after a system reset.

---

## 5. Not verified, or verified only partly

- **IWDG across a system reset:** the RM only says "Once running, the IWDG cannot be stopped" (RM 28.3.1).
  It does not say whether a system reset stops it. The code is safe either way, because the bootloader
  kicks it continuously.
- **SRAM across a system reset:** no RM sentence found either way. Standard STM32 behaviour keeps it, and
  `BOOT_MAGIC` depends on that. Check it on the bench with the first `G` command (`hal_enter_bootloader`
  then "G$").
- **TAMP register access:** inferred, not stated. RM 31.3.2 puts the register interface in the
  `tamp_pclk` domain ("connected to rtc_pclk"), so it needs only RTCAPBEN and not RCC_BDCR.RTCEN. The
  RM never states this outright.
- **APC pulls:** the RM does not say whether PWR_PUCRx/PDCRx with APC=1 also apply in Run mode. It does
  not matter here, because WFI follows immediately.
- **Track power pin state:** not read from a schematic (M4, F1). `docs/hw8-pins.md` is a photo reading,
  not a measurement.
- **Option-byte factory values (B2):** read from RM Table 17. The actual values on this CU are unknown
  until they are read over SWD.
