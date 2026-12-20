/* Host test of the CU journal (lib/cu_link/cu_journal.h): make -C firmware/esp32 test */
#include <assert.h>
#include <stdio.h>
#include "cu_journal.h"

/* A timer event as firmware/hw8/app/protocol.c sends it: "?", car 1..8, the time's 4 bytes (most significant
 * first, low nibble first), sector, checksum, "$". */
static int event(uint8_t *b, int car, uint32_t t, int sector)
{
    uint8_t s = 0;
    b[0] = '?';
    b[1] = (uint8_t)('0' + car);
    for (int i = 0; i < 4; i++) {
        uint8_t v = (uint8_t)(t >> (24 - 8 * i));
        b[2 + 2 * i] = (uint8_t)('0' + (v & 15));
        b[3 + 2 * i] = (uint8_t)('0' + (v >> 4));
    }
    b[10] = (uint8_t)('0' + sector);
    for (int i = 1; i < 11; i++)
        s = (uint8_t)(s + b[i]);
    b[11] = (uint8_t)('0' + (s & 15));
    b[12] = '$';
    return 13;
}

static int feed(cuj_t *j, const uint8_t *b, int n, uint32_t now)
{
    int last = CUJ_NONE;
    for (int i = 0; i < n; i++)
        last = cuj_sniff(j, b[i], now);
    return last;
}

static void ack(cuj_t *j, uint16_t session, uint16_t acked, uint8_t flags, uint32_t now)
{
    uint8_t a[CUJ_ACK_LEN] = {CUJ_MAGIC, CUJ_ACK, CUJ_VERSION, flags, (uint8_t)session, (uint8_t)(session >> 8),
                              (uint8_t)acked, (uint8_t)(acked >> 8)};
    assert(cuj_on_ack(j, a, sizeof a, now));
}

int main(void)
{
    static cuj_t j;
    uint8_t b[32], pkt[CUJ_PACKET_MAX];
    const uint8_t status[] = "?:00000000100000001$";

    /* what the sniffer keeps: timer events with a good checksum; a status is the last status; the rest passes */
    cuj_init(&j, 0x1234);
    assert(feed(&j, (const uint8_t *)"C", 1, 0) == CUJ_NONE && feed(&j, (const uint8_t *)"$", 1, 0) == CUJ_OTHER);
    assert(!j.poll_ok);
    assert(feed(&j, status, 20, 0) == CUJ_STATUS && j.status_n == 19 && j.poll_ok && j.next == 0);
    assert(feed(&j, b, event(b, 3, 123456, 1), 1000) == CUJ_TIMER && j.next == 1 && j.kick);
    event(b, 3, 123456, 1);
    b[5] ^= 1; /* a damaged byte: the checksum refuses it */
    assert(feed(&j, b, 13, 1000) == CUJ_OTHER && j.next == 1);
    assert(feed(&j, (const uint8_t *)"#", 1, 0) == CUJ_OTHER);
    assert(feed(&j, (const uint8_t *)"0123456789012345678901234567890$", 32, 0) == CUJ_OTHER); /* too long */
    event(b, 5, 7, 2); /* split over two reads */
    assert(feed(&j, b, 6, 1500) == CUJ_NONE && feed(&j, b + 6, 7, 1500) == CUJ_TIMER && j.next == 2);

    /* nothing is sent before a host acknowledges (an old RaceLab: the node behaves as before) */
    assert(!cuj_send_due(&j, 2000) && !cuj_poll_due(&j, 2000, 0));
    ack(&j, 0, 0, CUJ_F_REPLY, 2000); /* the host's hello: it does not know our session */
    assert(j.acked == 0 && cuj_send_due(&j, 2000));
    int n = cuj_pack(&j, pkt, 2000);
    assert(n == CUJ_HDR + 2 * CUJ_REC && pkt[0] == CUJ_MAGIC && pkt[1] == CUJ_JOURNAL && pkt[4] == 0x34 && pkt[5] == 0x12);
    assert(pkt[6] == 0 && pkt[8] == 0 && pkt[10] == 2 && pkt[11] == 0);
    assert(pkt[CUJ_HDR + 1] == '3' && pkt[CUJ_HDR + CUJ_EVENT] == 100 /* seen 1 s ago, in 10 ms */);
    assert(pkt[CUJ_HDR + CUJ_REC + 1] == '5' && pkt[CUJ_HDR + CUJ_REC + CUJ_EVENT] == 50);
    /* unacknowledged: again after CUJ_RESEND_MS, or at once when the hub is heard (20 ms apart at least) */
    assert(!cuj_send_due(&j, 2100) && cuj_send_due(&j, 2500));
    cuj_hub_heard(&j);
    assert(!cuj_send_due(&j, 2010) && cuj_send_due(&j, 2020));
    ack(&j, 0x1234, 1, 0, 2030); /* one of the two is in: the other goes at once */
    assert(j.acked == 1 && cuj_send_due(&j, 2030));
    assert(cuj_pack(&j, pkt, 2030) == CUJ_HDR + CUJ_REC && pkt[6] == 1 && pkt[8] == 1 && pkt[CUJ_HDR + 1] == '5');
    ack(&j, 0x1234, 2, 0, 2040);
    assert(j.acked == 2 && !cuj_send_due(&j, 2040) && !cuj_send_due(&j, 9000)); /* all in: silence */
    ack(&j, 0x1234, 7, 0, 2050); /* an ack for what was never sent: ignored */
    ack(&j, 0x4321, 1, 0, 2050); /* another session's (before our restart): ignored, and answered */
    assert(j.acked == 2 && cuj_send_due(&j, 2050));
    cuj_pack(&j, pkt, 2050);

    /* more than a packet holds: 15 at a time, the packets taking turns through all that wait (a host that hears
     * without being able to answer gets them all); an ack starts again from the first not acknowledged; the oldest
     * go when 64 are kept */
    for (int i = 0; i < 70; i++)
        feed(&j, b, event(b, 1 + i % 6, 1000u * (uint32_t)i, 1), 3000);
    assert((uint16_t)(j.next - j.acked) == CUJ_SLOTS && j.dropped == 6 && j.acked == 8);
    const int firsts[] = {8, 23, 38, 53, 68, 8}, counts[] = {15, 15, 15, 15, 4, 15};
    for (int i = 0; i < 6; i++) {
        n = cuj_pack(&j, pkt, 3000);
        assert(n == CUJ_HDR + counts[i] * CUJ_REC && pkt[10] == counts[i] && pkt[6] == 8 && pkt[8] == firsts[i]);
    }
    ack(&j, 0x1234, 30, 0, 3005);
    assert(cuj_pack(&j, pkt, 3005) == CUJ_HDR + 15 * CUJ_REC && pkt[6] == 30 && pkt[8] == 30);
    ack(&j, 0x1234, 72, 0, 3010);
    assert(j.next == j.acked);

    /* polls of our own: only with a live host, a CU that answers polls, and the hub silent for CUJ_QUIET_MS */
    assert(!cuj_poll_due(&j, 3100, 3010) && !j.polling);
    assert(cuj_poll_due(&j, 3310, 3010) && j.polling);
    j.poll_ms = 3310;
    assert(!cuj_poll_due(&j, 3400, 3010) && cuj_poll_due(&j, 3410, 3010));
    feed(&j, b, event(b, 2, 5, 1), 3420); /* a crossing in the reply: the CU may hold more, the next poll at once */
    assert(cuj_poll_due(&j, 3420, 3010));
    j.poll_ms = 3420;
    assert(!cuj_poll_due(&j, 3500, 3010));
    ack(&j, 0x1234, 73, 0, 3010); /* (as if acknowledged, the hub still counted silent since 3010) */
    cuj_pack(&j, pkt, 3100);
    assert(cuj_send_due(&j, 3600)); /* while polling: the status goes with the journal, twice a second */
    n = cuj_pack(&j, pkt, 3600);
    assert(n == CUJ_HDR + 19 && pkt[3] == CUJ_F_POLLING && pkt[11] == 19 && !memcmp(pkt + CUJ_HDR, status, 19));
    assert(!cuj_poll_due(&j, 3700, 3650) && !j.polling); /* the hub is back */
    cuj_to_cu(&j, (const uint8_t *)"\"GB3$", 5); /* a firmware update: the bootloader must not get our polls */
    assert(!cuj_poll_due(&j, 9000, 3650));
    feed(&j, status, 20, 9000);
    assert(cuj_poll_due(&j, 9400, 9000));
    assert(!cuj_poll_due(&j, 3010 + CUJ_HOST_LIVE_MS, 9000) && !cuj_send_due(&j, 3010 + CUJ_HOST_LIVE_MS)); /* host gone */

    /* the numbering wraps */
    cuj_init(&j, 9);
    j.next = j.acked = 0xFFFE;
    for (int i = 0; i < 4; i++)
        feed(&j, b, event(b, 1, (uint32_t)i, 1), 0);
    ack(&j, 0, 0, CUJ_F_REPLY, 10);
    assert(j.acked == 0xFFFE && cuj_pack(&j, pkt, 10) == CUJ_HDR + 4 * CUJ_REC && pkt[8] == 0xFE && pkt[9] == 0xFF);
    ack(&j, 9, 2, 0, 20);
    assert(j.acked == 2 && j.next == 2);
    puts("ok: cu_journal");
    return 0;
}
