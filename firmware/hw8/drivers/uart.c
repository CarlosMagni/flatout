/* uart.c - serial link to the PC UNIT socket: 19200 8N1, interrupt driven ring buffers.
 * Nothing here blocks the main loop: a full RX ring drops the byte, a full TX ring truncates
 * the write; both are counted.
 * Receive: the USART, or with BOARD_UART_RX_TIMER (hw8: PA6 is no USART RX pin) TIM3 capturing both
 * edges of the line (1 MHz) and softrx.h decoding them, into the same ring. TIM3 is the receiver's
 * alone (the rails run on TIM1). Its ISR and the 1 ms tick share PRIO_UART: never interleaved. */
#include "periph.h"
#include "drivers.h"

#if defined(BOARD_MAPPED) && (BOARD_UART_TX == BOARD_TODO || BOARD_UART_RX == BOARD_TODO)
#error "BOARD_UART_TX / BOARD_UART_RX is BOARD_TODO"
#endif
#if defined(BOARD_MAPPED) && (BOARD_UART_AF == BOARD_TODO || BOARD_UART_RX_AF == BOARD_TODO)
#error "BOARD_UART_AF / BOARD_UART_RX_AF is BOARD_TODO"
#endif

#if BOARD_UART_INDEX == 1
#define UART USART1
#define UART_IRQn USART1_IRQn
#define UART_IRQHandler USART1_IRQHandler
#define UART_CLOCK_ON() (RCC->APBENR2 |= RCC_APBENR2_USART1EN)
#elif BOARD_UART_INDEX == 2
#define UART USART2
#define UART_IRQn USART2_IRQn
#define UART_IRQHandler USART2_IRQHandler
#define UART_CLOCK_ON() (RCC->APBENR1 |= RCC_APBENR1_USART2EN)
#else
#error "BOARD_UART_INDEX must be 1 or 2"
#endif

#define UART_BAUD 19200u
#define RX_SIZE 128u                 /* power of two */
#define TX_SIZE 256u                 /* uint8_t indices wrap by themselves */

static uint8_t rx_buf[RX_SIZE], tx_buf[TX_SIZE];
static volatile uint8_t rx_head, rx_tail, tx_head, tx_tail;
volatile uint32_t uart_rx_dropped, uart_tx_dropped;    /* for the debugger */

static void rx_put(int c)                        /* a received byte (c < 0: none), from PRIO_UART only */
{
    uint8_t h = rx_head, next = (uint8_t)((h + 1u) & (RX_SIZE - 1u));
    if (c < 0)
        return;
    if (next == rx_tail) {
        uart_rx_dropped++;
    } else {
        rx_buf[h] = (uint8_t)c;
        __COMPILER_BARRIER();
        rx_head = next;
    }
}

void UART_IRQHandler(void)
{
    uint32_t isr = UART->ISR;
    UART->ICR = USART_ICR_ORECF | USART_ICR_FECF | USART_ICR_NECF | USART_ICR_PECF;  /* else ORE storms */
    if (isr & USART_ISR_RXNE_RXFNE)
        rx_put((uint8_t)UART->RDR);
    if ((isr & USART_ISR_TXE_TXFNF) && (UART->CR1 & USART_CR1_TXEIE_TXFNFIE)) {
        uint8_t t = tx_tail;
        if (t == tx_head) {
            UART->CR1 &= ~USART_CR1_TXEIE_TXFNFIE;
        } else {
            UART->TDR = tx_buf[t];
            tx_tail = (uint8_t)(t + 1u);
        }
    }
}

#if BOARD_UART_RX_TIMER
#include "softrx.h"
static softrx_t rxt;

/* ponytail: one capture register; a CPU stall over two edges (a settings flash write, ~85 us) loses
 * that byte (the USART's RDR held one), the host retries. DMA the captures into a ring if it shows. */

void TIM3_IRQHandler(void)
{
    uint32_t sr = TIM3->SR;
    uint16_t t = (uint16_t)TIM3->CCR1;              /* the read clears CC1IF */
    if (sr & TIM_SR_CC1OF) {                        /* an edge was overwritten unread */
        TIM3->SR = ~(uint32_t)TIM_SR_CC1OF;
        softrx_lost(&rxt);
    }
    rx_put(softrx_edge(&rxt, t, gpio_read(BOARD_UART_RX) == BOARD_UART_RX_IDLE_HIGH));
}
#endif

void uart_tick(void)
{
#if BOARD_UART_RX_TIMER
    uint16_t now = (uint16_t)TIM3->CNT;
    if (!(TIM3->SR & TIM_SR_CC1IF))                 /* an edge waiting for its ISR goes first */
        rx_put(softrx_idle(&rxt, now));
#endif
}

int hal_uart_getc(void)
{
    uint8_t t = rx_tail;
    if (t == rx_head)
        return -1;
    int c = rx_buf[t];
    __COMPILER_BARRIER();
    rx_tail = (uint8_t)((t + 1u) & (RX_SIZE - 1u));
    return c;
}

void hal_uart_write(const uint8_t *buf, size_t len)
{
    for (size_t i = 0; i < len; i++) {
        uint8_t h = tx_head;
        if ((uint8_t)(h + 1u) == tx_tail) {
            uart_tx_dropped += len - i;
            break;
        }
        tx_buf[h] = buf[i];
        __COMPILER_BARRIER();
        tx_head = (uint8_t)(h + 1u);
    }
    NVIC_DisableIRQ(UART_IRQn);                 /* the ISR also writes CR1 */
    UART->CR1 |= USART_CR1_TXEIE_TXFNFIE;
    NVIC_EnableIRQ(UART_IRQn);
}

/* Drain the TX ring by polling (interrupts may be off before a reboot), then wait for the
 * last stop bit. Gives up after ~10 ms without progress. */
void uart_flush(void)
{
    NVIC_DisableIRQ(UART_IRQn);
    for (uint32_t spin = 0; tx_tail != tx_head && spin < 100000u; spin++) {
        if (UART->ISR & USART_ISR_TXE_TXFNF) {
            UART->TDR = tx_buf[tx_tail];
            tx_tail = (uint8_t)(tx_tail + 1u);
            spin = 0;
        }
    }
    for (uint32_t spin = 0; !(UART->ISR & USART_ISR_TC) && spin < 100000u; spin++) {}
    NVIC_EnableIRQ(UART_IRQn);
}

void uart_init(void)
{
    UART_CLOCK_ON();
    if (BOARD_UART_TX_OPEN_DRAIN)
        gpio_open_drain(BOARD_UART_TX);
    gpio_setup(BOARD_UART_TX, GPIO_AF, GPIO_NOPULL, BOARD_UART_AF);
    gpio_setup(BOARD_UART_RX, GPIO_AF, BOARD_UART_RX_IDLE_HIGH ? GPIO_PULLUP : GPIO_PULLDOWN, BOARD_UART_RX_AF);
    UART->BRR = (SYSCLK_HZ + UART_BAUD / 2u) / UART_BAUD;     /* PCLK = SYSCLK, oversampling 16 */
#if BOARD_UART_RX_TIMER
    UART->CR1 = USART_CR1_UE | USART_CR1_TE;
    RCC->APBENR1 |= RCC_APBENR1_TIM3EN;
    TIM3->PSC = TICKS_PER_US - 1u;                  /* 1 MHz, free-running 16 bits */
    TIM3->ARR = 0xFFFFu;
    TIM3->CCMR1 = TIM_CCMR1_CC1S_0 | 3u << TIM_CCMR1_IC1F_Pos;      /* CC1 = TI1 input, 8-sample filter (125 ns) */
    TIM3->CCER = TIM_CCER_CC1P | TIM_CCER_CC1NP | TIM_CCER_CC1E;     /* capture both edges */
    TIM3->EGR = TIM_EGR_UG;
    TIM3->SR = 0;
    TIM3->DIER = TIM_DIER_CC1IE;
    NVIC_SetPriority(TIM3_IRQn, PRIO_UART);
    NVIC_EnableIRQ(TIM3_IRQn);
    TIM3->CR1 = TIM_CR1_CEN;
#else
    UART->CR1 = USART_CR1_UE | USART_CR1_TE | USART_CR1_RE | USART_CR1_RXNEIE_RXFNEIE;
#endif
    NVIC_SetPriority(UART_IRQn, PRIO_UART);
    NVIC_EnableIRQ(UART_IRQn);
}
