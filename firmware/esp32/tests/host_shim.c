/* The header-only radio libraries as plain functions, for the Python radio simulation
 * (racelab/tests/radiosim.py builds this into a shared library and drives the firmware's own code). */
#include "cu_journal.h"
#include "imu_link.h"

int shim_cuj_size(void) { return (int)sizeof(cuj_t); }
void shim_cuj_init(cuj_t *j, int session) { cuj_init(j, (uint16_t)session); }
int shim_cuj_sniff(cuj_t *j, int c, uint32_t now) { return cuj_sniff(j, (uint8_t)c, now); }
void shim_cuj_to_cu(cuj_t *j, const uint8_t *d, int n) { cuj_to_cu(j, d, n); }
void shim_cuj_hub_heard(cuj_t *j) { cuj_hub_heard(j); }
int shim_cuj_on_ack(cuj_t *j, const uint8_t *p, int len, uint32_t now) { return cuj_on_ack(j, p, len, now); }
int shim_cuj_send_due(const cuj_t *j, uint32_t now) { return cuj_send_due(j, now); }
int shim_cuj_pack(cuj_t *j, uint8_t *out, uint32_t now) { return cuj_pack(j, out, now); }
int shim_cuj_poll_due(cuj_t *j, uint32_t now, uint32_t hub_ms) { return cuj_poll_due(j, now, hub_ms); }
void shim_cuj_polled(cuj_t *j, uint32_t now) { j->poll_ms = now; }
int shim_cuj_dropped(const cuj_t *j) { return (int)j->dropped; }

int shim_iml_tx_size(void) { return (int)sizeof(iml_tx_t); }
int shim_iml_pack(iml_tx_t *tx, uint8_t *out, int node, int seq, uint32_t t_us, const int16_t *v, int k)
{
    iml_sample_t s = {t_us, {v[0], v[1], v[2], v[3], v[4], v[5]}};
    return iml_pack(tx, out, (uint8_t)node, (uint16_t)seq, &s, k);
}
/* out: per sample seq, t_us (two ints); returns the count like iml_unpack. rx: 9 iml_rx_t, zeroed by the caller. */
int shim_iml_rx_size(void) { return (int)(9 * sizeof(iml_rx_t)); }
int shim_iml_unpack(iml_rx_t *rx, const uint8_t *p, int len, uint32_t *out, int *lost)
{
    iml_out_t o[IML_MAX_K + 1];
    int n = iml_unpack(rx, p, len, o, lost);
    for (int i = 0; i < n; i++) {
        out[2 * i] = o[i].seq;
        out[2 * i + 1] = o[i].s.t_us;
    }
    return n;
}
