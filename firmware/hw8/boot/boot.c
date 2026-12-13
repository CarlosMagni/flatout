/* boot.c - OTA bootloader (0x08000000, 8 KB): registers only, the logic is in hexline.c.
 *
 * Reset: stay here if BOOT_MAGIC asks for it (the app's hal_enter_bootloader) or if the app in
 * flash is not valid. Otherwise, anti-brick window: listen WINDOW_MS (1.2 s) on the UART; a valid
 * update frame (GB -> "G$", an E line, an F block) keeps the bootloader and is handled as usual,
 * anything else (a "?" poll...) is ignored without a reply. Silence: the UART and SysTick are put
 * back to their reset state and the app is started. So an app that passes its CRC but hangs before
 * it answers GB is recovered with RaceLab's recovery flash and a power cycle, without SWD.
 * Here: HSI16, polling UART 19200 8N1, no interrupts, IWDG kicked in case option bytes start it.
 * With BOARD_UART_RX_TIMER (hw8: receive on PA6, no USART RX pin) the receive line is TIM3_CH1:
 * its edge captures are polled and decoded by drivers/softrx.h, as the app does by interrupt.
 * The track power gate is driven off first thing: this loop may wait for an update for ever.
 * The last flash page holds the app's settings: never erased nor written here (app_end()).
 */
#include <string.h>
#include "gpio.h"
#include "hexline.h"

#if BOARD_UART_INDEX == 1
#define UART USART1
#define UART_CLOCK_ON() (RCC->APBENR2 |= RCC_APBENR2_USART1EN)
#define UART_RESET() (RCC->APBRSTR2 |= RCC_APBRSTR2_USART1RST, RCC->APBRSTR2 &= ~RCC_APBRSTR2_USART1RST, \
                      RCC->APBENR2 &= ~RCC_APBENR2_USART1EN)
#elif BOARD_UART_INDEX == 2
#define UART USART2
#define UART_CLOCK_ON() (RCC->APBENR1 |= RCC_APBENR1_USART2EN)
#define UART_RESET() (RCC->APBRSTR1 |= RCC_APBRSTR1_USART2RST, RCC->APBRSTR1 &= ~RCC_APBRSTR1_USART2RST, \
                      RCC->APBENR1 &= ~RCC_APBENR1_USART2EN)
#else
#error "BOARD_UART_INDEX must be 1 or 2"
#endif
#if defined(BOARD_MAPPED) && (BOARD_UART_TX == BOARD_TODO || BOARD_UART_RX == BOARD_TODO || BOARD_UART_AF == BOARD_TODO \
    || BOARD_UART_RX_AF == BOARD_TODO)
#error "board.h: map the UART pins (the bootloader could not be reached)"
#endif
#if defined(BOARD_MAPPED) && BOARD_TRACK_POWER == BOARD_TODO
#error "board.h: BOARD_TRACK_POWER is BOARD_TODO (the bootloader must hold the rails off)"
#endif

#if BOARD_UART_RX_TIMER
#include "softrx.h"
#define RX_TIMER_RESET() (RCC->APBRSTR1 |= RCC_APBRSTR1_TIM3RST, RCC->APBRSTR1 &= ~RCC_APBRSTR1_TIM3RST, \
                          RCC->APBENR1 &= ~RCC_APBENR1_TIM3EN)
static softrx_t softrx;

static int uart_getc(void)                /* next received byte, or -1 */
{
    uint16_t now = (uint16_t)TIM3->CNT;
    uint32_t sr = TIM3->SR;
    if (!(sr & TIM_SR_CC1IF))
        return softrx_idle(&softrx, now);
    uint16_t t = (uint16_t)TIM3->CCR1;    /* the read clears CC1IF */
    if (sr & TIM_SR_CC1OF) {
        TIM3->SR = ~(uint32_t)TIM_SR_CC1OF;
        softrx_lost(&softrx);
    }
    return softrx_edge(&softrx, t, gpio_read(BOARD_UART_RX) == BOARD_UART_RX_IDLE_HIGH);
}
#else
#define RX_TIMER_RESET() ((void)0)
static int uart_getc(void)
{
    return (UART->ISR & USART_ISR_RXNE_RXFNE) ? (int)(uint8_t)UART->RDR : -1;
}
#endif

#define HSI_HZ 16000000u
#define IDLE_MS 2000u                     /* silence that drops a half-received BLE line */
#define FLASH_KEY1 0x45670123u
#define FLASH_KEY2 0xCDEF89ABu
#define FLASH_ERRORS (FLASH_SR_OPERR | FLASH_SR_PROGERR | FLASH_SR_WRPERR | FLASH_SR_PGAERR | \
                      FLASH_SR_SIZERR | FLASH_SR_PGSERR | FLASH_SR_MISERR | FLASH_SR_FASTERR)

static loader_t loader;

static uint32_t flash_end(void)
{
    uint32_t size = FLASH_SIZE;           /* FLASHSIZE_BASE, KB -> bytes */
    return FLASH_BASE + (size > 0x10000u ? 0x10000u : size);
}

/* ---- flash (RM0444 3.3.6-3.3.7): the bootloader pages can never be erased or written ---- */

static bool in_app(uint32_t addr, uint32_t len)
{
    return len && addr >= APP_START && addr + len <= app_end(flash_end());
}

static void flash_begin(void)
{
    while (FLASH->SR & FLASH_SR_BSY1)
        ;
    FLASH->SR = FLASH_ERRORS;             /* write 1 to clear */
    if (FLASH->CR & FLASH_CR_LOCK) {
        FLASH->KEYR = FLASH_KEY1;
        FLASH->KEYR = FLASH_KEY2;
    }
    while (FLASH->SR & FLASH_SR_CFGBSY)
        ;
}

static bool flash_wait(void)
{
    while (FLASH->SR & (FLASH_SR_BSY1 | FLASH_SR_CFGBSY))
        ;
    return !(FLASH->SR & FLASH_ERRORS);
}

static bool flash_end_op(uint32_t cr_bits, bool ok)
{
    FLASH->CR &= ~cr_bits;
    FLASH->CR |= FLASH_CR_LOCK;
    return ok;
}

bool flash_erase_page(uint32_t addr)
{
    if (!in_app(addr, PAGE_SIZE) || addr % PAGE_SIZE)
        return false;
    flash_begin();
    FLASH->CR = (FLASH->CR & ~FLASH_CR_PNB) | FLASH_CR_PER |
                ((addr - FLASH_BASE) / PAGE_SIZE) << FLASH_CR_PNB_Pos;
    FLASH->CR |= FLASH_CR_STRT;
    return flash_end_op(FLASH_CR_PER | FLASH_CR_PNB, flash_wait());
}

bool flash_program(uint32_t addr, const uint8_t *src, uint32_t len)
{
    if (!in_app(addr, len) || addr % 8u || len % 8u)
        return false;
    flash_begin();
    FLASH->CR |= FLASH_CR_PG;
    bool ok = true;
    for (uint32_t i = 0; i < len && ok; i += 8) {   /* one double word: two word writes */
        uint32_t w[2];
        memcpy(w, src + i, 8);
        *(volatile uint32_t *)(addr + i) = w[0];
        *(volatile uint32_t *)(addr + i + 4) = w[1];
        ok = flash_wait();
    }
    return flash_end_op(FLASH_CR_PG, ok);
}

const uint8_t *flash_read(uint32_t addr)
{
    return (const uint8_t *)addr;
}

/* ---- entry ----------------------------------------------------------------------------- */

/* Stray fault (e.g. ECC error reading a half-programmed app): stay here on the next boot. */
void NMI_Handler(void)
{
    BOOT_MAGIC = BOOT_STAY_MAGIC;
    NVIC_SystemReset();
}

void HardFault_Handler(void)
{
    BOOT_MAGIC = BOOT_STAY_MAGIC;
    NVIC_SystemReset();
}

__attribute__((noreturn)) static void jump_to_app(void)
{
    const uint32_t *vt = (const uint32_t *)APP_START;
    SCB->VTOR = APP_START;
    __asm volatile("msr msp, %0\n\tbx %1" : : "r"(vt[0]), "r"(vt[1]) : "memory");
    __builtin_unreachable();
}

static void uart_init(void)
{
    UART_CLOCK_ON();
    if (BOARD_UART_TX_OPEN_DRAIN)
        gpio_open_drain(BOARD_UART_TX);
    gpio_setup(BOARD_UART_TX, GPIO_AF, GPIO_NOPULL, BOARD_UART_AF);
    gpio_setup(BOARD_UART_RX, GPIO_AF, BOARD_UART_RX_IDLE_HIGH ? GPIO_PULLUP : GPIO_PULLDOWN, BOARD_UART_RX_AF);
    UART->BRR = (HSI_HZ + 19200u / 2) / 19200u;
    UART->CR3 = USART_CR3_OVRDIS;
#if BOARD_UART_RX_TIMER
    UART->CR1 = USART_CR1_TE | USART_CR1_UE;
    RCC->APBENR1 |= RCC_APBENR1_TIM3EN;
    TIM3->PSC = HSI_HZ / SOFTRX_TICK_HZ - 1u;   /* 1 MHz, as the app */
    TIM3->CCMR1 = TIM_CCMR1_CC1S_0 | 3u << TIM_CCMR1_IC1F_Pos;
    TIM3->CCER = TIM_CCER_CC1P | TIM_CCER_CC1NP | TIM_CCER_CC1E;   /* both edges */
    TIM3->EGR = TIM_EGR_UG;
    TIM3->SR = 0;
    TIM3->CR1 = TIM_CR1_CEN;
#else
    UART->CR1 = USART_CR1_TE | USART_CR1_RE | USART_CR1_UE;
#endif
}

static void uart_puts(const char *s)
{
    while (*s) {
        while (!(UART->ISR & USART_ISR_TXE_TXFNF))
            ;
        UART->TDR = (uint8_t)*s++;
    }
}

int main(void)
{
#if BOARD_TRACK_POWER != BOARD_TODO
    RCC->IOPENR |= 1u << (BOARD_TRACK_POWER >> 4);    /* port clock first, so the off level is set before it drives */
    gpio_write(BOARD_TRACK_POWER, !BOARD_TRACK_POWER_ACTIVE_HIGH);
    gpio_setup(BOARD_TRACK_POWER, GPIO_OUT, GPIO_NOPULL, 0);
#endif
    /* The panel supply also feeds the Carrera BLE module (bench 2026-12-14: PB14 off = BLE link
     * lost in ~4 s): on here, else an update over AppConnect dies at GB. Speaker held off first. */
    gpio_setup(BOARD_SPEAKER, GPIO_OUT, GPIO_NOPULL, 0);          /* ODR resets to 0: low */
    gpio_write(BOARD_SPEAKER, false);
    gpio_setup(BOARD_PANEL_POWER, GPIO_OUT, GPIO_NOPULL, 0);
    gpio_write(BOARD_PANEL_POWER, BOARD_PANEL_POWER_ACTIVE_HIGH);
    /* ES0487 2.2.11: a power-on may miss the RTC-domain reset and leave garbage there (e.g. LSCO
     * driving PA2, the UART TX). Reset that domain at power-on unless standby left its marker. */
    RCC->APBENR1 |= RCC_APBENR1_PWREN | RCC_APBENR1_RTCAPBEN;
    (void)RCC->APBENR1;
    if ((RCC->CSR & RCC_CSR_PWRRSTF) && TAMP->BKP0R != STANDBY_MAGIC) {
        PWR->CR1 |= PWR_CR1_DBP;
        RCC->BDCR = RCC_BDCR_BDRST;
        (void)RCC->BDCR;
        RCC->BDCR = 0;
        RCC->CSR |= RCC_CSR_RMVF;         /* else every later system reset wipes the backup registers */
    }
    uint32_t end = flash_end();
    bool stay = BOOT_MAGIC == BOOT_STAY_MAGIC;
    BOOT_MAGIC = 0;
    IWDG->KR = 0xAAAAu;
    uart_init();
    loader_init(&loader, end);
    SysTick->LOAD = HSI_HZ / 1000u - 1u;  /* free-running 1 ms flag, no interrupt */
    SysTick->VAL = 0;
    SysTick->CTRL = SysTick_CTRL_CLKSOURCE_Msk | SysTick_CTRL_ENABLE_Msk;
    if (!stay && image_valid(end)) {
        for (uint32_t ms = 0; ms < WINDOW_MS && !loader.stay;) {
            IWDG->KR = 0xAAAAu;
            if (SysTick->CTRL & SysTick_CTRL_COUNTFLAG_Msk)
                ms++;
            int c = uart_getc();
            if (c >= 0) {
                const char *reply = loader_window_byte(&loader, (uint8_t)c);
                if (reply)
                    uart_puts(reply);
            }
        }
        if (!loader.stay) {
            SysTick->CTRL = 0;            /* the app expects reset state */
            UART_RESET();
            RX_TIMER_RESET();
            jump_to_app();
        }
    }
    uint32_t idle = 0;
    for (;;) {
        IWDG->KR = 0xAAAAu;
        if ((SysTick->CTRL & SysTick_CTRL_COUNTFLAG_Msk) && ++idle == IDLE_MS)
            loader_idle(&loader);
        int c = uart_getc();
        if (c < 0)
            continue;
        idle = 0;
        const char *reply = loader_byte(&loader, (uint8_t)c);   /* flash work done here */
        if (!reply)
            continue;
        uart_puts(reply);
        if (loader.reset) {               /* new app verified: let "E$" out, then boot it */
            while (!(UART->ISR & USART_ISR_TC))
                ;
            NVIC_SystemReset();
        }
    }
}
