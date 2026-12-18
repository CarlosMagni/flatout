/* Host test of the CU link (lib/cu_link/cu_link.h): packet layout, duplicate filter, batching, hex.
 *   make -C firmware/esp32 test */
#include <stdio.h>
#include <stdlib.h>
#include "cu_link.h"

static int fails;
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); fails++; } } while (0)

static int take(cul_rx_t *rx, uint16_t session, uint16_t seq, int n)
{
    cul_tx_t tx = {session, seq};
    uint8_t d[CUL_MAX] = {0}, pkt[CUL_HDR + CUL_MAX];
    return cul_take(rx, pkt, cul_pack(&tx, pkt, d, n));
}

/* The CU sends `count` bytes, one every 520 us (19200 baud) from t0; the node polls every `poll` us (+ jitter)
 * and sends by cul_flush_due. Returns the packets sent; sizes in sz[]. */
static int stream(const uint32_t *arrive, int count, uint32_t start, uint32_t poll, int jitter, int *sz)
{
    int got = 0, n = 0, packets = 0;
    uint32_t last = 0;
    for (uint32_t t = start; got < count || n; t += poll + (jitter ? (uint32_t)(rand() % jitter) : 0)) {
        if (got < count && (int32_t)(t - arrive[got]) >= 0) {
            while (got < count && (int32_t)(t - arrive[got]) >= 0 && n < CUL_MAX)
                got++, n++;
            last = t;
        }
        if (cul_flush_due(n, t, last))
            sz[packets++] = n, n = 0;
    }
    return packets;
}

int main(void)
{
    /* layout: explicit bytes, little-endian */
    cul_tx_t tx = {0xBEEF, 0xFFFF};
    uint8_t pkt[CUL_HDR + CUL_MAX];
    const uint8_t frame[] = "\"?$";
    CHECK(cul_pack(&tx, pkt, frame, 3) == 8);
    CHECK(pkt[0] == 0xC7 && pkt[1] == 0xEF && pkt[2] == 0xBE && pkt[3] == 0xFF && pkt[4] == 0xFF);
    CHECK(!memcmp(pkt + CUL_HDR, "\"?$", 3));
    CHECK(tx.seq == 0); /* wraps */
    cul_pack(&tx, pkt, frame, 0);
    CHECK(pkt[3] == 0 && pkt[4] == 0 && tx.seq == 1);
    CHECK(CUL_HDR + CUL_MAX <= 250); /* ESP-NOW's limit */

    /* parse */
    cul_rx_t rx = {0};
    CHECK(cul_take(&rx, pkt, 4) == -1); /* shorter than the header */
    CHECK(cul_take(&rx, pkt, CUL_HDR + CUL_MAX + 1) == -1);
    pkt[0] = 0xA5;
    CHECK(cul_take(&rx, pkt, 20) == -1); /* an IMU sample */
    pkt[0] = 0xB7;
    CHECK(cul_take(&rx, pkt, 8) == -1); /* an update packet */
    CHECK(!rx.any);                     /* none of them touched the filter */

    /* duplicates: only an exact (session, seq) repeat of the last packet taken is dropped */
    cul_rx_t r = {0};
    CHECK(take(&r, 7, 0, 3) == 3);   /* the first ever, even seq 0 */
    CHECK(take(&r, 7, 0, 3) == -1);  /* a radio retry */
    CHECK(take(&r, 7, 1, 0) == 0);   /* the next one, empty */
    CHECK(take(&r, 7, 5, 2) == 2);   /* a gap: taken (lost packets) */
    CHECK(take(&r, 7, 3, 2) == 2);   /* older but different: taken */
    CHECK(take(&r, 7, 3, 2) == -1);
    CHECK(take(&r, 8, 3, 2) == 2);   /* the sender restarted: same seq, new session */
    CHECK(take(&r, 8, 65535, 1) == 1);
    CHECK(take(&r, 8, 0, 1) == 1);   /* seq wrap */
    CHECK(take(&r, 8, 0, 1) == -1);
    CHECK(take(&r, 8, 0, CUL_MAX) == -1);
    CHECK(take(&r, 9, 1, CUL_MAX) == CUL_MAX);

    /* batching rule */
    CHECK(!cul_flush_due(0, 5000, 0));
    CHECK(!cul_flush_due(1, 999, 0));
    CHECK(cul_flush_due(1, 1000, 0));
    CHECK(cul_flush_due(CUL_MAX, 0, 0));        /* full: at once */
    CHECK(!cul_flush_due(5, 300, 0xFFFFFF00u)); /* micros() wrapped: 556 us */
    CHECK(cul_flush_due(5, 800, 0xFFFFFF00u));  /* 1056 us */

    /* batching on a simulated line: bytes 520 us apart, polled every 1 ms or faster, with jitter */
    srand(1);
    for (int round = 0; round < 200; round++) {
        uint32_t arrive[400], t0 = 0xFFFFF000u + (uint32_t)(rand() % 4000); /* across the micros() wrap */
        int sz[400], i = 0;
        uint32_t poll = 100 + (uint32_t)(rand() % 900);
        /* an echoed letter alone, 20 ms later a 19-byte status reply, then 300 bytes in one run */
        arrive[i++] = t0;
        for (int k = 0; k < 19; k++)
            arrive[i++] = t0 + 20000 + 520u * (uint32_t)k;
        for (int k = 0; k < 300; k++)
            arrive[i++] = t0 + 60000 + 520u * (uint32_t)k;
        int p = stream(arrive, i, t0 - 50, poll, 100, sz);
        CHECK(p == 4 && sz[0] == 1 && sz[1] == 19 && sz[2] == CUL_MAX && sz[3] == 300 - CUL_MAX);
        if (p != 4) {
            printf("  poll %u us: %d packets\n", poll, p);
            break;
        }
    }

    /* hex */
    char h[2 * CUL_MAX + 1];
    const uint8_t b[] = {0x22, 0x3F, 0x24, 0x00, 0xFF, 0xA0};
    cul_hex(b, 6, h);
    h[12] = 0;
    CHECK(!strcmp(h, "223f2400ffa0"));
    uint8_t o[CUL_MAX];
    CHECK(cul_unhex(h, o, CUL_MAX) == 6 && !memcmp(o, b, 6));
    CHECK(cul_unhex("223F24", o, CUL_MAX) == 3 && o[1] == 0x3F); /* upper case too */
    CHECK(cul_unhex("", o, CUL_MAX) == 0);
    CHECK(cul_unhex("223", o, CUL_MAX) == -1);  /* odd */
    CHECK(cul_unhex("22g3", o, CUL_MAX) == -1); /* not hex */
    CHECK(cul_unhex("22 3", o, CUL_MAX) == -1);
    CHECK(cul_unhex("2233", o, 1) == -1);       /* too long */
    CHECK(cul_unhex("22", o, 1) == 1);
    for (int i = 0; i < CUL_MAX; i++)
        o[i] = (uint8_t)(i * 37);
    cul_hex(o, CUL_MAX, h);
    h[2 * CUL_MAX] = 0;
    uint8_t back[CUL_MAX];
    CHECK(cul_unhex(h, back, CUL_MAX) == CUL_MAX && !memcmp(back, o, CUL_MAX));

    printf(fails ? "cu_link: %d FAILED\n" : "cu_link: all checks passed\n", fails);
    return fails != 0;
}
