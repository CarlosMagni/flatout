/* uart.c - serial link to the PC UNIT socket: 19200 8N1, interrupt driven ring buffers.
 * Nothing here blocks the main loop: a full RX ring drops the byte, a full TX ring truncates
 * the write; both are counted. */
#include "periph.h"
#include "drivers.h"

#if defined(BOARD_MAPPED) && (BOARD_UART_TX == BOARD_TODO || BOARD_UART_RX == BOARD_TODO)
#error "BOARD_UART_TX / BOARD_UART_RX is BOARD_TODO"
#endif
#if defined(BOARD_MAPPED) && BOARD_UART_AF == BOARD_TODO
#error "BOARD_UART_AF is BOARD_TODO"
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

void UART_IRQHandler(void)
{
    uint32_t isr = UART->ISR;
    UART->ICR = USART_ICR_ORECF | USART_ICR_FECF | USART_ICR_NECF | USART_ICR_PECF;  /* else ORE storms */
    if (isr & USART_ISR_RXNE_RXFNE) {
        uint8_t c = (uint8_t)UART->RDR, h = rx_head, next = (uint8_t)((h + 1u) & (RX_SIZE - 1u));
        if (next == rx_tail) {
            uart_rx_dropped++;
        } else {
            rx_buf[h] = c;
            __COMPILER_BARRIER();
            rx_head = next;
        }
    }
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
    gpio_setup(BOARD_UART_TX, GPIO_AF, GPIO_NOPULL, BOARD_UART_AF);
    gpio_setup(BOARD_UART_RX, GPIO_AF, GPIO_PULLUP, BOARD_UART_AF);
    UART->BRR = (SYSCLK_HZ + UART_BAUD / 2u) / UART_BAUD;     /* PCLK = SYSCLK, oversampling 16 */
    UART->CR1 = USART_CR1_UE | USART_CR1_TE | USART_CR1_RE | USART_CR1_RXNEIE_RXFNEIE;
    NVIC_SetPriority(UART_IRQn, PRIO_UART);
    NVIC_EnableIRQ(UART_IRQn);
}
