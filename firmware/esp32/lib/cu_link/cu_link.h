/* The CU link over ESP-NOW (firmware/esp32/README.md, "The CU node"): the CU node and the hub carry the CU's
 * serial bytes in CU packets. Plain C, header only: both firmwares include it, tests/test_cu_link.c runs it on
 * the computer (make -C firmware/esp32 test).
 *
 * Packet: 0xC7 (IMU samples start with 0xA5, updates with 0xB7), the sender's session (u16, random at each boot),
 * its sequence number (u16, +1 per packet), both little-endian, then 0..240 bytes of the serial stream as they
 * came: no framing, a CU frame is not reassembled. */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#define CUL_MAGIC 0xC7
#define CUL_HDR 5
#define CUL_MAX 240 /* serial bytes per packet: 245 of ESP-NOW's 250 */
#ifndef CUL_GAP_US
#define CUL_GAP_US 1000 /* a pause this long on the CU's line ends a packet (one byte = 0.52 ms at 19200 baud) */
#endif

typedef struct { uint16_t session, seq; } cul_tx_t;           /* a sender */
typedef struct { uint16_t session, seq; bool any; } cul_rx_t; /* a receiver: the last packet it took */

/* The packet carrying n bytes (n <= CUL_MAX) into out (CUL_HDR + n bytes); returns its length. */
static inline int cul_pack(cul_tx_t *tx, uint8_t *out, const uint8_t *data, int n)
{
    out[0] = CUL_MAGIC;
    out[1] = (uint8_t)tx->session;
    out[2] = (uint8_t)(tx->session >> 8);
    out[3] = (uint8_t)tx->seq;
    out[4] = (uint8_t)(tx->seq >> 8);
    tx->seq++;
    memcpy(out + CUL_HDR, data, (size_t)n);
    return CUL_HDR + n;
}

/* A received packet: how many serial bytes it carries (from pkt + CUL_HDR), or -1 to drop it: not a CU packet, or
 * the exact repeat (same session and seq) of the last one taken, i.e. a radio retry whose acknowledgement was lost.
 * Anything else is taken: a gap (lost packets), an older seq, a new session (the sender restarted). */
static inline int cul_take(cul_rx_t *rx, const uint8_t *pkt, int len)
{
    if (len < CUL_HDR || len > CUL_HDR + CUL_MAX || pkt[0] != CUL_MAGIC)
        return -1;
    uint16_t session = (uint16_t)(pkt[1] | pkt[2] << 8), seq = (uint16_t)(pkt[3] | pkt[4] << 8);
    if (rx->any && session == rx->session && seq == rx->seq)
        return -1;
    rx->session = session;
    rx->seq = seq;
    rx->any = true;
    return len - CUL_HDR;
}

/* True: send the n bytes gathered from the serial line now. The last of them was read at last_us (micros(), the
 * subtraction survives its wrap). One packet per burst: an echoed letter goes alone, a 19-byte status in one. */
static inline bool cul_flush_due(int n, uint32_t now_us, uint32_t last_us)
{
    return n >= CUL_MAX || (n > 0 && (uint32_t)(now_us - last_us) >= CUL_GAP_US);
}

/* Bytes to lowercase hex: 2n characters into out, no terminator (the hub's "C," lines). */
static inline void cul_hex(const uint8_t *b, int n, char *out)
{
    static const char d[] = "0123456789abcdef";
    for (int i = 0; i < n; i++) {
        out[2 * i] = d[b[i] >> 4];
        out[2 * i + 1] = d[b[i] & 15];
    }
}

/* Hex text (to its terminating 0) to bytes; returns their count, or -1: an odd length, a non-hex character, more
 * than max bytes. */
static inline int cul_unhex(const char *s, uint8_t *out, int max)
{
    int n = 0;
    for (; s[0]; s += 2, n++) {
        int v[2];
        for (int i = 0; i < 2; i++) {
            char c = s[i];
            v[i] = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10
                 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
            if (v[i] < 0) /* also an odd length: s[1] is the terminator */
                return -1;
        }
        if (n == max)
            return -1;
        out[n] = (uint8_t)(v[0] << 4 | v[1]);
    }
    return n;
}
