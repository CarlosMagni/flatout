/* The cars' IMU packets with redundancy (docs/superpowers/specs/2026-12-20-radio-transport-design.md): each packet
 * also carries the k samples before it, so a packet lost on the radio costs nothing as long as one of the next k
 * gets through. The node packs (iml_pack), the hub unpacks and prints every sample once, in order (iml_unpack): the
 * host's `I,` lines do not change. Plain C, header only; tests/test_imu_link.c (make -C firmware/esp32 test).
 *
 * Packet: the 20 bytes of SPEC.md §1 (0xA5, node, seq u16, t_us u32, accel 3 x i16, gyro 3 x i16, little-endian),
 * with k in the high half of the node byte (0: a packet as before, which every hub takes), then k x 14 bytes,
 * newest first: the sample of seq-1, seq-2...: dt u16 (how long before this packet's t_us, in us), its 6 values.
 *
 * "No measure" packet: the node runs and its sensor does not answer. Its first 8 bytes only, with 15 for k: the same
 * numbering, the same clock, no values. The hub still hears that the car is there, and how strongly (iml_unblank). To
 * a hub from before it is not an IMU packet at all: that number is a sample lost, never a car that stands still.
 *
 * "Vitals" packet, once a second: 14 for k, no number of its own (0), then how warm the node's chip is (i16, 0.1 degree C,
 * IML_NO_TEMP: not known) and how many reads of its sensor have failed since it booted (u16, wraps). A hub from before
 * ignores it. */
#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#define IML_MAGIC 0xA5
#define IML_BASE 20
#define IML_EXTRA 14
#define IML_MAX_K 3
#define IML_MAX (IML_BASE + IML_MAX_K * IML_EXTRA)
#define IML_BLANK 8
#define IML_BLANK_K 15
#define IML_VITALS 12
#define IML_VITALS_K 14
#define IML_NO_TEMP INT16_MIN

typedef struct { uint32_t t_us; int16_t v[6]; } iml_sample_t;     /* accel x y z, gyro x y z */
typedef struct { iml_sample_t h[IML_MAX_K]; uint8_t n; } iml_tx_t; /* a node: its last samples, newest first */
typedef struct { uint16_t seq; bool any; } iml_rx_t;               /* a hub, per node: the last seq printed */
typedef struct { uint8_t node; uint16_t seq; iml_sample_t s; } iml_out_t;

static inline void iml_values(uint8_t *p, const int16_t *v)
{
    for (int i = 0; i < 6; i++) {
        p[2 * i] = (uint8_t)v[i];
        p[2 * i + 1] = (uint8_t)((uint16_t)v[i] >> 8);
    }
}

static inline void iml_head(uint8_t *out, uint8_t node, int k, uint16_t seq, uint32_t t_us)
{
    out[0] = IML_MAGIC;
    out[1] = (uint8_t)(node | k << 4);
    out[2] = (uint8_t)seq;
    out[3] = (uint8_t)(seq >> 8);
    for (int i = 0; i < 4; i++)
        out[4 + i] = (uint8_t)(t_us >> (8 * i));
}

/* The packet of sample s (number seq) with up to k earlier ones, into out (IML_MAX bytes); returns its length. An
 * earlier sample more than 65 ms old (the node was not sending) is left out, with those before it. */
static inline int iml_pack(iml_tx_t *tx, uint8_t *out, uint8_t node, uint16_t seq, const iml_sample_t *s, int k)
{
    int n = 0;
    iml_values(out + IML_BLANK, s->v);
    for (; n < k && n < tx->n && n < IML_MAX_K; n++) {
        uint32_t dt = s->t_us - tx->h[n].t_us;
        uint8_t *p = out + IML_BASE + IML_EXTRA * n;
        if (dt > 0xFFFF)
            break;
        p[0] = (uint8_t)dt;
        p[1] = (uint8_t)(dt >> 8);
        iml_values(p + 2, tx->h[n].v);
    }
    iml_head(out, node, n, seq, s->t_us);
    memmove(tx->h + 1, tx->h, (IML_MAX_K - 1) * sizeof tx->h[0]);
    tx->h[0] = *s;
    if (tx->n < IML_MAX_K)
        tx->n++;
    return IML_BASE + IML_EXTRA * n;
}

/* The "no measure" packet number seq, into out; returns its length. The samples before it are forgotten: the next
 * packet would give them numbers that are not theirs. */
static inline int iml_blank(iml_tx_t *tx, uint8_t *out, uint8_t node, uint16_t seq, uint32_t t_us)
{
    iml_head(out, node, IML_BLANK_K, seq, t_us);
    tx->n = 0;
    return IML_BLANK;
}

/* The "vitals" packet into out; returns its length. */
static inline int iml_vitals(uint8_t *out, uint8_t node, uint32_t t_us, int16_t tenths, uint16_t failed)
{
    iml_head(out, node, IML_VITALS_K, 0, t_us);
    out[8] = (uint8_t)tenths;
    out[9] = (uint8_t)((uint16_t)tenths >> 8);
    out[10] = (uint8_t)failed;
    out[11] = (uint8_t)(failed >> 8);
    return IML_VITALS;
}

static inline void iml_read(const uint8_t *p, int16_t *v)
{
    for (int i = 0; i < 6; i++)
        v[i] = (int16_t)(p[2 * i] | p[2 * i + 1] << 8);
}

/* A received packet: the samples to print into out (IML_MAX_K + 1), oldest first: those missed since the last
 * packet that this one still carries, then its own. Returns their count; 0: a repeat; -1: not an IMU packet.
 * *lost: the samples missed for good before them. rx: one iml_rx_t per node number (9). A jump of 1000 or more is
 * a node that restarted: its packet alone, nothing counted lost. */
static inline int iml_unpack(iml_rx_t *rx, const uint8_t *p, int len, iml_out_t *out, int *lost)
{
    *lost = 0;
    if (len < IML_BASE || p[0] != IML_MAGIC)
        return -1;
    int node = p[1] & 15, k = p[1] >> 4, take = 0;
    if (node < 1 || node > 8 || k > IML_MAX_K || len != IML_BASE + IML_EXTRA * k)
        return -1;
    uint16_t seq = (uint16_t)(p[2] | p[3] << 8);
    uint32_t t_us = (uint32_t)p[4] | (uint32_t)p[5] << 8 | (uint32_t)p[6] << 16 | (uint32_t)p[7] << 24;
    iml_rx_t *r = &rx[node];
    if (r->any) {
        uint16_t d = (uint16_t)(seq - r->seq);
        if (d == 0)
            return 0;
        if (d < 1000) {
            take = d - 1 < k ? d - 1 : k;
            *lost = d - 1 - take;
        }
    }
    r->seq = seq;
    r->any = true;
    for (int i = 0; i < take; i++) {
        const uint8_t *e = p + IML_BASE + IML_EXTRA * (take - 1 - i);
        out[i].node = (uint8_t)node;
        out[i].seq = (uint16_t)(seq - (take - i));
        out[i].s.t_us = t_us - (uint32_t)(e[0] | e[1] << 8);
        iml_read(e + 2, out[i].s.v);
    }
    out[take].node = (uint8_t)node;
    out[take].seq = seq;
    out[take].s.t_us = t_us;
    iml_read(p + 8, out[take].s.v);
    return take + 1;
}

/* The node and the time of a packet without samples, of this kind and length, into *out. */
static inline bool iml_bare(const uint8_t *p, int len, int k, int want, iml_out_t *out)
{
    if (len != want || p[0] != IML_MAGIC || p[1] >> 4 != k || (p[1] & 15) < 1 || (p[1] & 15) > 8)
        return false;
    out->node = p[1] & 15;
    out->seq = (uint16_t)(p[2] | p[3] << 8);
    out->s.t_us = (uint32_t)p[4] | (uint32_t)p[5] << 8 | (uint32_t)p[6] << 16 | (uint32_t)p[7] << 24;
    return true;
}

/* Is it a "vitals" packet? Its node and time into *out, and in its first two values the temperature and the failed reads. */
static inline bool iml_unvitals(const uint8_t *p, int len, iml_out_t *out)
{
    if (!iml_bare(p, len, IML_VITALS_K, IML_VITALS, out))
        return false;
    out->s.v[0] = (int16_t)(p[8] | p[9] << 8);
    out->s.v[1] = (int16_t)(p[10] | p[11] << 8);
    return true;
}

/* Is it a "no measure" packet (not a repeat of one)? Its node, number and time into *out (no values); *lost and rx as in
 * iml_unpack, to be called first: it answers -1 to these. */
static inline bool iml_unblank(iml_rx_t *rx, const uint8_t *p, int len, iml_out_t *out, int *lost)
{
    *lost = 0;
    if (!iml_bare(p, len, IML_BLANK_K, IML_BLANK, out))
        return false;
    iml_rx_t *r = &rx[out->node];
    uint16_t d = (uint16_t)(out->seq - r->seq);
    if (r->any && d == 0)
        return false;
    if (r->any && d < 1000)
        *lost = d - 1;
    r->seq = out->seq;
    r->any = true;
    return true;
}
