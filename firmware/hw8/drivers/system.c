/* system.c - clocks, time base, watchdog, bootloader entry, standby, flash access for the settings
 * (include/hal.h "system" part).
 *
 * Timers and IRQs, all drivers (priority 0 highest):
 *   TIM1  rail words and back channel, CC1 events          0  (rails.c; pin PA8 driven as a GPIO)
 *   TIM14 38 kHz sync burst, update                        0  (controllers.c; never during a word)
 *   TIM2  32-bit 1 us clock (sensors, receivers, ms); CC1 receiver timeout   1
 *   EXTI  lap sensor A/B, receiver data A/B                1  (sensors.c dispatches)
 *   ADC1  analog watchdogs on the shunt (DMA1 ch1 scan)    1  (track.c)
 *   USART (TX), TIM3 (PC UNIT receive, CH1 capture), SysTick   2  (uart.c)
 *   TIM16 speaker                                          3
 * Pins with a timer function used another way: PD0/PD1 (lap sensors, TIM16_CH1/TIM17_CH1) and
 * PC6 (receiver data A, TIM3_CH1) are EXTI inputs; PB0 (speaker, TIM3_CH3) and PF0 (burst,
 * TIM14_CH1) are toggled as GPIOs. TIM17 is free. Only BOARD_UART_RX may be in TIM3_CH1's AF.
 * HardFault and unhandled IRQs reset the MCU (startup.c Default_Handler); the drivers switch
 * track power off at init. NMI: flash ECC double error (torn settings record) is noted, not fatal.
 */
#include <string.h>
#include "periph.h"
#include "drivers.h"
#include "image.h"

#define FLASH_KEY1 0x45670123u
#define FLASH_KEY2 0xCDEF89ABu
#define FLASH_ERRORS (FLASH_SR_OPERR | FLASH_SR_PROGERR | FLASH_SR_WRPERR | FLASH_SR_PGAERR | \
                      FLASH_SR_SIZERR | FLASH_SR_PGSERR | FLASH_SR_MISERR | FLASH_SR_FASTERR)
#define PAGE 2048u

/* Patched by tools/make_image.py; checked by the bootloader before it jumps here. */
__attribute__((section(".image_header"), used))
const image_header_t image_header = { IMAGE_MAGIC, 0, 0, CU_VERSION };

static volatile uint32_t ms;
static uint32_t ms_us;                    /* TIM2 time of the last ms counted */
static volatile bool flash_ecc_error;

/* SYSCLK = PLLRCLK = HSI16 / 1 * 8 / 2 = 64 MHz. HSI16 only (factory trimmed, ~1 %): on this board
 * X1 sits on PC14/PC15 (LSE pins) and PF0 is the sync burst output, so the HSE oscillator must never
 * be switched on (it would take PF0/PF1 over). docs/hw8-pins.md 4.7 */
static void clock_init(void)
{
    FLASH->ACR = (FLASH->ACR & ~FLASH_ACR_LATENCY) | FLASH_ACR_LATENCY_1 | FLASH_ACR_PRFTEN | FLASH_ACR_ICEN;
    while ((FLASH->ACR & FLASH_ACR_LATENCY) != FLASH_ACR_LATENCY_1)
        ;
    RCC->CR |= RCC_CR_HSION;
    while (!(RCC->CR & RCC_CR_HSIRDY))
        ;
    RCC->PLLCFGR = RCC_PLLCFGR_PLLSRC_HSI | (8u << RCC_PLLCFGR_PLLN_Pos) | RCC_PLLCFGR_PLLR_0 | RCC_PLLCFGR_PLLREN;
    RCC->CR |= RCC_CR_PLLON;
    while (!(RCC->CR & RCC_CR_PLLRDY))
        ;
    RCC->CFGR = (RCC->CFGR & ~RCC_CFGR_SW) | RCC_CFGR_SW_1;
    while ((RCC->CFGR & RCC_CFGR_SWS) != RCC_CFGR_SWS_1)
        ;
}

/* Shutdown: only NRST, a power cycle or the Speed key (WKUP6, below) leaves it. Pins float there, so the PWR pulls hold the
 * safe levels (rails off, lamps off). */
static void hold_pin(uint8_t pin, bool high)
{
    if (gpio_valid(pin))
        (&PWR->PUCRA)[2u * (pin >> 4) + (high ? 0u : 1u)] |= 1u << (pin & 0xFu);   /* PUCRx, PDCRx */
}

__attribute__((noreturn)) static void shutdown(void)
{
    static const uint8_t lamps[5] = BOARD_LAMP;
    __disable_irq();
    SysTick->CTRL = 0;                          /* RM0444 Table 34: no interrupt pending at WFI */
    SCB->ICSR = SCB_ICSR_PENDSTCLR_Msk;
    NVIC->ICER[0] = 0xFFFFFFFFu;                /* disabled IRQs cannot end WFI (PM0223 3.7.12) */
    NVIC->ICPR[0] = 0xFFFFFFFFu;
    hold_pin(BOARD_TRACK_POWER, !BOARD_TRACK_POWER_ACTIVE_HIGH);
    hold_pin(BOARD_RAIL_DATA, !BOARD_RAIL_IDLE_HIGH);
    for (int i = 0; i < 5; i++)
        hold_pin(lamps[i], !BOARD_LAMP_ACTIVE_HIGH);
    hold_pin(BOARD_SPEAKER, false);
    hold_pin(BOARD_PANEL_POWER, !BOARD_PANEL_POWER_ACTIVE_HIGH);
    hold_pin(BOARD_CTRL_SYNC, BOARD_CTRL_SYNC_IDLE_HIGH);
    hold_pin(BOARD_START_PULSE, !BOARD_START_PULSE_ACTIVE_HIGH);
#if BOARD_BTN_SPEED == BOARD_PIN(B, 5)
    /* the Speed key is on WKUP6, the only key on a wake-up pin: pressing it restarts the CU */
    hold_pin(BOARD_BTN_SPEED, true);            /* its pull-up, the key pulls it low */
    PWR->CR4 |= PWR_CR4_WP6;                    /* wake on low */
    PWR->CR3 |= PWR_CR3_EWUP6;
#endif
    PWR->CR3 |= PWR_CR3_APC;
    PWR->CR1 |= PWR_CR1_DBP;
    TAMP->BKP0R = STANDBY_MAGIC;
    PWR->SCR = PWR_SCR_CWUF;
    PWR->CR1 = (PWR->CR1 & ~PWR_CR1_LPMS) | PWR_CR1_LPMS_2;   /* 1xx = Shutdown */
    SCB->SCR |= SCB_SCR_SLEEPDEEP_Msk;
    __DSB();
    for (;;)
        __WFI();
}

void hal_init(void)
{
    /* Fallback: if WFI was refused in shutdown() (an interrupt still pending), the IWDG resets us:
     * go straight back to Shutdown. The IWDG does not run in Shutdown itself (LSI off, RM0444 4.3.9). */
    RCC->APBENR1 |= RCC_APBENR1_PWREN | RCC_APBENR1_RTCAPBEN;
    (void)RCC->APBENR1;                   /* clock active 2 cycles after the enable (RM0444 5.2.17) */
    if (TAMP->BKP0R == STANDBY_MAGIC) {
        if (RCC->CSR & RCC_CSR_IWDGRSTF)
            shutdown();
        PWR->CR1 |= PWR_CR1_DBP;
        TAMP->BKP0R = 0;
    }
    RCC->CSR |= RCC_CSR_RMVF;

    clock_init();
    RCC->APBENR1 |= RCC_APBENR1_TIM2EN;   /* 1 us clock for everyone */
    (void)RCC->APBENR1;
    TIM2->PSC = TICKS_PER_US - 1u;
    TIM2->ARR = 0xFFFFFFFFu;
    TIM2->EGR = TIM_EGR_UG;
    TIM2->SR = 0;
    TIM2->CR1 = TIM_CR1_CEN;
    ms_us = TIM2->CNT;

    IWDG->KR = 0xCCCCu;                   /* start (LSI on) */
    IWDG->KR = 0x5555u;                   /* unlock PR/RLR */
    IWDG->PR = 1;                         /* LSI 32 kHz / 8 */
    IWDG->RLR = 1000u - 1u;               /* 250 ms */
    while (IWDG->SR)
        ;
    IWDG->KR = 0xAAAAu;

    board_init();
    SysTick_Config(SYSCLK_HZ / 1000u);    /* after board_init: board_tick_1ms needs the drivers */
    NVIC_SetPriority(SysTick_IRQn, PRIO_TICK);
}

uint32_t hal_millis(void)
{
    return ms;
}

void hal_watchdog_kick(void)
{
    IWDG->KR = 0xAAAAu;
}

void hal_enter_bootloader(void)
{
    hal_watchdog_kick();                        /* a full TX queue takes ~133 ms to drain */
    uart_flush();                               /* the "$" of "G$" leaves before the reset */
    BOOT_MAGIC = BOOT_STAY_MAGIC;
    NVIC_SystemReset();
}

void hal_standby(void)
{
    hal_track_power(false);
    hal_lamps(0);
    hal_beep(0, 0);
    hal_start_pulse(false);
    shutdown();
}

/* 1 ms; ms follows TIM2, so a flash stall (settings page erase, ~25 ms) loses no time. */
void SysTick_Handler(void)
{
    uint32_t now = TIM2->CNT;
    while (now - ms_us >= 1000u) {
        ms_us += 1000u;
        ms++;
    }
    board_tick_1ms();
}

void NMI_Handler(void)
{
    if (FLASH->ECCR & FLASH_ECCR_ECCD) {        /* double ECC error: a torn double word was read */
        FLASH->ECCR = FLASH_ECCR_ECCD;
        flash_ecc_error = true;
        return;
    }
    NVIC_SystemReset();
}

/* ---- flash, for settings.c (RM0444 3.3.6-3.3.8) ---- */

uint32_t settings_base(void)
{
    uint32_t size = FLASH_SIZE;                 /* FLASHSIZE_BASE, KB -> bytes: 32 or 64 KB */
    return FLASH_BASE + (size > 0x10000u ? 0x10000u : size) - PAGE;
}

bool flash_read(uint32_t addr, void *dst, uint32_t n)
{
    flash_ecc_error = false;
    memcpy(dst, (const void *)addr, n);
    return !flash_ecc_error;
}

static void flash_begin(uint32_t cr_bits)
{
    while (FLASH->SR & FLASH_SR_BSY1)
        ;
    FLASH->SR = FLASH_ERRORS;                   /* write 1 to clear */
    if (FLASH->CR & FLASH_CR_LOCK) {
        FLASH->KEYR = FLASH_KEY1;
        FLASH->KEYR = FLASH_KEY2;
    }
    while (FLASH->SR & FLASH_SR_CFGBSY)
        ;
    FLASH->CR |= cr_bits;
}

static bool flash_end(uint32_t cr_bits)         /* the CPU has stalled on flash until here */
{
    while (FLASH->SR & (FLASH_SR_BSY1 | FLASH_SR_CFGBSY))
        ;
    bool ok = !(FLASH->SR & FLASH_ERRORS);
    FLASH->CR &= ~cr_bits;
    FLASH->CR |= FLASH_CR_LOCK;
    return ok;
}

bool flash_page_erase(uint32_t addr)
{
    if (addr != settings_base())
        return false;                           /* the app erases nothing else */
    flash_begin(0);
    FLASH->CR = (FLASH->CR & ~FLASH_CR_PNB) | FLASH_CR_PER | ((addr - FLASH_BASE) / PAGE) << FLASH_CR_PNB_Pos;
    FLASH->CR |= FLASH_CR_STRT;
    return flash_end(FLASH_CR_PER | FLASH_CR_PNB);
}

bool flash_dword_program(uint32_t addr, uint32_t lo, uint32_t hi)
{
    if (addr < settings_base() || addr % 8u)
        return false;
    flash_begin(FLASH_CR_PG);
    uint32_t pm = __get_PRIMASK();
    __disable_irq();                            /* the two words back to back */
    *(volatile uint32_t *)addr = lo;
    *(volatile uint32_t *)(addr + 4u) = hi;
    __set_PRIMASK(pm);
    return flash_end(FLASH_CR_PG);
}
