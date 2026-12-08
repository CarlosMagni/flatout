/* startup.c - vector table, Reset_Handler and the few libc functions, for both images
 * (link/boot.ld at 0x08000000, link/app.ld at 0x08002000). */
#include <string.h>
#include "stm32g0xx.h"

extern uint32_t _estack, _sidata, _sdata, _edata, _sbss, _ebss;
int main(void);
void Reset_Handler(void);

/* Unhandled exception or IRQ: reset, so nothing (track power) stays stuck. */
void Default_Handler(void)
{
    NVIC_SystemReset();
}

#define IRQS X(WWDG) X(PVD) X(RTC_TAMP) X(FLASH) X(RCC) X(EXTI0_1) X(EXTI2_3) X(EXTI4_15) \
    X(DMA1_Channel1) X(DMA1_Channel2_3) X(DMA1_Ch4_5_DMAMUX1_OVR) X(ADC1) X(TIM1_BRK_UP_TRG_COM) \
    X(TIM1_CC) X(TIM2) X(TIM3) X(LPTIM1) X(LPTIM2) X(TIM14) X(TIM16) X(TIM17) X(I2C1) X(I2C2) \
    X(SPI1) X(SPI2) X(USART1) X(USART2) X(LPUART1)

#define WEAK __attribute__((weak, alias("Default_Handler")))
void NMI_Handler(void) WEAK;
void HardFault_Handler(void) WEAK;
void SVC_Handler(void) WEAK;
void PendSV_Handler(void) WEAK;
void SysTick_Handler(void) WEAK;
#define X(name) void name##_IRQHandler(void) WEAK;
IRQS
#undef X

/* 16 core + 32 IRQ slots = 0xC0 bytes: the app header follows (include/image.h) */
__attribute__((section(".isr_vector"), used))
void (*const vectors[48])(void) = {
    [0] = (void (*)(void))&_estack,
    [1] = Reset_Handler,
    [NonMaskableInt_IRQn + 16] = NMI_Handler,
    [HardFault_IRQn + 16] = HardFault_Handler,
    [SVCall_IRQn + 16] = SVC_Handler,
    [PendSV_IRQn + 16] = PendSV_Handler,
    [SysTick_IRQn + 16] = SysTick_Handler,
#define X(name) [name##_IRQn + 16] = name##_IRQHandler,
    IRQS
#undef X
};

void Reset_Handler(void)
{
    uint32_t *src = &_sidata, *dst = &_sdata;
    while (dst < &_edata)
        *dst++ = *src++;
    for (dst = &_sbss; dst < &_ebss;)
        *dst++ = 0;
    SCB->VTOR = (uint32_t)vectors;
    main();
    NVIC_SystemReset();
}

/* freestanding build: GCC may emit calls to these (see startup/string.h) */
void *memcpy(void *d, const void *s, size_t n)
{
    uint8_t *dp = d;
    const uint8_t *sp = s;
    while (n--)
        *dp++ = *sp++;
    return d;
}

void *memmove(void *d, const void *s, size_t n)
{
    uint8_t *dp = d;
    const uint8_t *sp = s;
    if (dp <= sp)
        return memcpy(d, s, n);
    while (n--)
        dp[n] = sp[n];
    return d;
}

void *memset(void *d, int c, size_t n)
{
    uint8_t *dp = d;
    while (n--)
        *dp++ = (uint8_t)c;
    return d;
}

int memcmp(const void *a, const void *b, size_t n)
{
    const uint8_t *x = a, *y = b;
    for (; n--; x++, y++)
        if (*x != *y)
            return *x - *y;
    return 0;
}
