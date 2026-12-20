/* The CU link's journal (docs/superpowers/specs/2026-12-20-radio-transport-design.md): what makes a radio fade cost
 * no lap. The CU pops a crossing from its 16-deep queue when it answers a poll, so a reply lost on the radio is a
 * lap lost, and a fade longer than 16 crossings overflows the queue. The CU node therefore:
 *  - reads every reply of the CU that passes through it (cuj_sniff) and keeps the timer events (the crossings) in a
 *    journal, numbered, with the time it saw them;
 *  - sends the journal's unacknowledged events to the host in journal packets until the host acknowledges them
 *    (cuj_pack, cuj_on_ack, cuj_send_due): cumulative ack, resent as often as it takes, in order;
 *  - polls the CU itself while the hub is silent (cuj_poll_due), so the CU's queue never fills during a fade.
 * Packets start with 0xC8: a hub or a node without this ignores them (0xC7 = the serial bytes, cu_link.h, which
 * stay as they are). Plain C, header only; tests/test_cu_journal.c (make -C firmware/esp32 test).
 *
 * Journal packet, node -> host (all little-endian):
 *   0xC8, 1, version, flags (bit 0: the node is polling the CU itself), session u16 (random at each boot, never 0),
 *   base u16 (the number of the oldest event kept = the first one not acknowledged), first u16 (the number of the
 *   first event below: base, or further on when more wait than a packet holds: the packets then take turns, so a
 *   host that hears the node without being able to answer, through a listener hub, still gets them all), count u8,
 *   status length u8, then count x (12 bytes: the CU's event without its '$'; age u16: how long ago the node saw
 *   it, in 10 ms, 65535 = more), then the CU's last status (only while polling).
 * Ack packet, host -> node:
 *   0xC8, 2, version, flags (bit 0: answer with a journal packet, the host's once-a-second hello), session u16 (0:
 *   not known yet), acked u16 (every event before this number is in). */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#define CUJ_MAGIC 0xC8
#define CUJ_VERSION 1
#define CUJ_JOURNAL 1
#define CUJ_ACK 2
#define CUJ_HDR 12
#define CUJ_ACK_LEN 8
#define CUJ_EVENT 12       /* "?" address, 8 time nibbles, sector, checksum */
#define CUJ_REC (CUJ_EVENT + 2)
#define CUJ_SLOTS 64       /* events kept: 4x the CU's own queue; the oldest goes when full */
#define CUJ_PER_PACKET 15
#define CUJ_STATUS_MAX 24
#define CUJ_F_POLLING 1    /* journal packet */
#define CUJ_F_REPLY 1      /* ack packet */
#define CUJ_PACKET_MAX (CUJ_HDR + CUJ_PER_PACKET * CUJ_REC + CUJ_STATUS_MAX) /* 246 of ESP-NOW's 250 */

#ifndef CUJ_QUIET_MS
#define CUJ_QUIET_MS 300        /* nothing from the hub for this long: the node polls the CU itself */
#endif
#ifndef CUJ_POLL_MS
#define CUJ_POLL_MS 100         /* ... this often, and at once after a crossing (the CU may hold more) */
#endif
#define CUJ_POLL_WAIT_MS 50     /* the CU's reply to our own poll: given up after this */
#define CUJ_HOST_LIVE_MS 120000 /* no ack from a host for this long: no polls of our own, no journal packets (the CU
                                   is left to fall asleep; its own queue holds the crossings as before) */
#define CUJ_RESEND_MS 500       /* unacknowledged events are sent again this often (and at once when the hub is heard) */
#define CUJ_MIN_GAP_MS 20       /* never two journal packets closer than this */

enum { CUJ_NONE, CUJ_OTHER, CUJ_STATUS, CUJ_TIMER }; /* cuj_sniff: what the byte ended */

typedef struct {
    uint16_t session, next, acked; /* events acked..next-1 wait for the host */
    uint16_t turn;                 /* how far after acked the next packet starts */
    struct { uint8_t msg[CUJ_EVENT]; uint32_t at_ms; } e[CUJ_SLOTS];
    uint8_t line[CUJ_STATUS_MAX], n; /* the CU's message being read */
    bool skip;                       /* ... longer than anything we keep */
    uint8_t status[CUJ_STATUS_MAX], status_n;
    uint32_t dropped;                /* events pushed out before any ack */
    bool host, kick, poll_ok, polling;
    uint32_t host_ms, sent_ms, poll_ms;
} cuj_t;

static inline void cuj_init(cuj_t *j, uint16_t session)
{
    memset(j, 0, sizeof *j);
    j->session = session ? session : 1;
}

/* One byte from the CU, at now_ms. The CU's messages end with '$' (a refusal is a lone '#'). A timer event with a
 * good checksum goes into the journal; a status is kept as the last one. Both show a CU that answers polls: the node
 * may poll it itself (cuj_poll_due). */
static inline int cuj_sniff(cuj_t *j, uint8_t c, uint32_t now_ms)
{
    if (c != '$' && c != '#') {
        if (j->n < sizeof j->line)
            j->line[j->n++] = c;
        else
            j->skip = true;
        return CUJ_NONE;
    }
    uint8_t n = j->n, *m = j->line;
    bool bad = j->skip || c == '#' || n < 2 || m[0] != '?';
    j->n = 0;
    j->skip = false;
    if (bad)
        return CUJ_OTHER;
    if (m[1] == ':') {
        memcpy(j->status, m, n);
        j->status_n = n;
        j->poll_ok = true;
        return CUJ_STATUS;
    }
    if (n != CUJ_EVENT || m[1] < '1' || m[1] > '8')
        return CUJ_OTHER;
    uint8_t sum = 0;
    for (int i = 1; i < CUJ_EVENT - 1; i++) {
        if ((m[i] & 0xF0) != 0x30)
            return CUJ_OTHER;
        sum = (uint8_t)(sum + m[i]);
    }
    if (m[CUJ_EVENT - 1] != (uint8_t)('0' + (sum & 15)))
        return CUJ_OTHER;
    if ((uint16_t)(j->next - j->acked) == CUJ_SLOTS) { /* full: the oldest goes, as in the CU */
        j->acked++;
        j->dropped++;
        j->turn = 0;
    }
    memcpy(j->e[j->next % CUJ_SLOTS].msg, m, CUJ_EVENT);
    j->e[j->next % CUJ_SLOTS].at_ms = now_ms;
    j->next++;
    j->kick = j->poll_ok = true;
    j->poll_ms = now_ms - CUJ_POLL_MS; /* the CU may hold more: our next poll, if we are polling, at once */
    return CUJ_TIMER;
}

/* Bytes about to go from the hub to the CU: a firmware-update frame (G, E, F) means the CU's bootloader is, or is
 * about to be, on the line: no poll of our own until the CU answers a poll again. */
static inline void cuj_to_cu(cuj_t *j, const uint8_t *d, int n)
{
    if (n >= 2 && d[0] == '"' && (d[1] == 'G' || d[1] == 'E' || d[1] == 'F'))
        j->poll_ok = false;
}

/* A packet of any kind came from the hub: the path is back, what waits goes at once. */
static inline void cuj_hub_heard(cuj_t *j)
{
    if (j->next != j->acked)
        j->kick = true;
}

/* An ack packet from the host? (false: not one.) */
static inline bool cuj_on_ack(cuj_t *j, const uint8_t *p, int len, uint32_t now_ms)
{
    if (len != CUJ_ACK_LEN || p[0] != CUJ_MAGIC || p[1] != CUJ_ACK)
        return false;
    uint16_t session = (uint16_t)(p[4] | p[5] << 8), acked = (uint16_t)(p[6] | p[7] << 8);
    j->host = true;
    j->host_ms = now_ms;
    if (session == j->session && acked != j->acked && (uint16_t)(acked - j->acked) <= (uint16_t)(j->next - j->acked)) {
        j->acked = acked;
        j->turn = 0;
    }
    if ((p[3] & CUJ_F_REPLY) || session != j->session || j->next != j->acked)
        j->kick = true;
    return true;
}

static inline bool cuj_host_live(const cuj_t *j, uint32_t now_ms)
{
    return j->host && (uint32_t)(now_ms - j->host_ms) < CUJ_HOST_LIVE_MS;
}

/* True: send a journal packet now (cuj_pack). */
static inline bool cuj_send_due(const cuj_t *j, uint32_t now_ms)
{
    if (!cuj_host_live(j, now_ms))
        return false;
    uint32_t since = now_ms - j->sent_ms;
    if (j->kick)
        return since >= CUJ_MIN_GAP_MS;
    return (j->next != j->acked || j->polling) && since >= CUJ_RESEND_MS;
}

/* The journal packet with the next unacknowledged events into out (CUJ_PACKET_MAX bytes); returns its length. */
static inline int cuj_pack(cuj_t *j, uint8_t *out, uint32_t now_ms)
{
    uint16_t pending = (uint16_t)(j->next - j->acked);
    if (j->turn >= pending)
        j->turn = 0;
    uint16_t first = (uint16_t)(j->acked + j->turn);
    uint8_t count = pending - j->turn > CUJ_PER_PACKET ? CUJ_PER_PACKET : (uint8_t)(pending - j->turn);
    j->turn = (uint16_t)(j->turn + count);
    uint8_t sn = j->polling ? j->status_n : 0;
    uint8_t *p = out + CUJ_HDR;
    out[0] = CUJ_MAGIC;
    out[1] = CUJ_JOURNAL;
    out[2] = CUJ_VERSION;
    out[3] = j->polling ? CUJ_F_POLLING : 0;
    out[4] = (uint8_t)j->session;
    out[5] = (uint8_t)(j->session >> 8);
    out[6] = (uint8_t)j->acked;
    out[7] = (uint8_t)(j->acked >> 8);
    out[8] = (uint8_t)first;
    out[9] = (uint8_t)(first >> 8);
    out[10] = count;
    out[11] = sn;
    for (uint8_t i = 0; i < count; i++, p += CUJ_REC) {
        uint16_t k = (uint16_t)(first + i) % CUJ_SLOTS;
        uint32_t age = (uint32_t)(now_ms - j->e[k].at_ms) / 10;
        memcpy(p, j->e[k].msg, CUJ_EVENT);
        p[CUJ_EVENT] = (uint8_t)(age > 0xFFFF ? 0xFF : age);
        p[CUJ_EVENT + 1] = (uint8_t)(age > 0xFFFF ? 0xFF : age >> 8);
    }
    memcpy(p, j->status, sn);
    j->sent_ms = now_ms;
    j->kick = false;
    return (int)(p - out) + sn;
}

/* True: send the CU a poll of our own now (the caller then sets poll_ms and waits for cuj_sniff to end a message,
 * CUJ_POLL_WAIT_MS at most, before anything else goes to the CU). hub_ms: when the hub's last packet came. Only
 * while a host that acknowledges was heard lately and the CU was last seen answering polls. */
static inline bool cuj_poll_due(cuj_t *j, uint32_t now_ms, uint32_t hub_ms)
{
    j->polling = j->poll_ok && cuj_host_live(j, now_ms) && (uint32_t)(now_ms - hub_ms) >= CUJ_QUIET_MS;
    return j->polling && (uint32_t)(now_ms - j->poll_ms) >= CUJ_POLL_MS;
}
