/* Host test of the IMU packets with redundancy (lib/imu_link/imu_link.h): make -C firmware/esp32 test */
#include <assert.h>
#include <stdio.h>
#include "imu_link.h"

static iml_sample_t sample(int i)
{
    iml_sample_t s = {1000000u + 10000u * (uint32_t)i, {(int16_t)i, (int16_t)-i, 3, 4, 5, (int16_t)(-32768 + i)}};
    return s;
}

int main(void)
{
    iml_tx_t tx = {0};
    iml_rx_t rx[9] = {{0}};
    iml_out_t out[IML_MAX_K + 1];
    uint8_t pkt[100][IML_MAX];
    int len[100], lost;

    for (int i = 0; i < 100; i++) {
        iml_sample_t s = sample(i);
        len[i] = iml_pack(&tx, pkt[i], 3, (uint16_t)(65530 + i), &s, 2); /* the seq wraps on the way */
    }
    /* the first packets carry what exists; k = 0 is the packet of before, byte for byte */
    assert(len[0] == 20 && pkt[0][1] == 3 && len[1] == 34 && pkt[1][1] == 0x13 && len[2] == 48 && pkt[2][1] == 0x23);
    const uint8_t first[20] = {0xA5, 3, 0xFA, 0xFF, 0x40, 0x42, 0x0F, 0, 0, 0, 0, 0, 3, 0, 4, 0, 5, 0, 0, 0x80};
    assert(!memcmp(pkt[0], first, 20));

    /* all received: one sample each, nothing lost */
    for (int i = 0; i < 5; i++)
        assert(iml_unpack(rx, pkt[i], len[i], out, &lost) == 1 && lost == 0 && out[0].seq == (uint16_t)(65530 + i));
    assert(iml_unpack(rx, pkt[4], len[4], out, &lost) == 0); /* a repeat */
    /* 5 and 6 lost: 7 brings them, in order, with their own times and values */
    assert(iml_unpack(rx, pkt[7], len[7], out, &lost) == 3 && lost == 0);
    for (int i = 0; i < 3; i++) {
        iml_sample_t s = sample(5 + i);
        assert(out[i].node == 3 && out[i].seq == (uint16_t)(65535 + i) && out[i].s.t_us == s.t_us);
        assert(!memcmp(out[i].s.v, s.v, sizeof s.v));
    }
    /* 8..11 lost: 12 brings 10 and 11, two are lost for good */
    assert(iml_unpack(rx, pkt[12], len[12], out, &lost) == 3 && lost == 2 && out[0].seq == 4 && out[2].seq == 6);
    /* an old hub's rule still holds: a jump of 1000 or more is a restart, nothing lost, nothing from before */
    iml_tx_t tx2 = {0};
    iml_sample_t s = sample(0);
    uint8_t p[IML_MAX];
    int n = iml_pack(&tx2, p, 3, 30000, &s, 2);
    assert(iml_unpack(rx, p, n, out, &lost) == 1 && lost == 0 && out[0].seq == 30000);
    /* not ours: a wrong length for its k, a node number out of range, another magic */
    assert(iml_unpack(rx, pkt[20], len[20] - 1, out, &lost) == -1);
    pkt[20][1] = 0x29;
    assert(iml_unpack(rx, pkt[20], len[20], out, &lost) == -1);
    pkt[21][0] = 0xC7;
    assert(iml_unpack(rx, pkt[21], len[21], out, &lost) == -1);
    /* a pause of the node (no packet for 100 ms): the samples from before it are not repeated */
    s = sample(1);
    s.t_us += 100000;
    assert(iml_pack(&tx2, p, 3, 30001, &s, 2) == 20);
    /* the sensor stops answering for two packets: 22 and 23 say so, 24 is a sample again and brings nothing back */
    iml_tx_t tx3 = {0};
    iml_rx_t rx3[9] = {{0}};
    s = sample(1);
    n = iml_pack(&tx3, p, 3, 21, &s, 2);
    assert(iml_unpack(rx3, p, n, out, &lost) == 1);
    n = iml_blank(&tx3, p, 3, 22, 0x89ABCDEF);
    const uint8_t blank[8] = {0xA5, 0xF3, 22, 0, 0xEF, 0xCD, 0xAB, 0x89};
    assert(n == 8 && !memcmp(p, blank, 8));
    assert(iml_unpack(rx3, p, n, out, &lost) == -1); /* a hub from before: nothing, and its count goes on */
    assert(iml_unblank(rx3, p, n, out, &lost) && lost == 0 && out[0].node == 3 && out[0].seq == 22 && out[0].s.t_us == 0x89ABCDEF);
    assert(!iml_unblank(rx3, p, n, out, &lost)); /* a repeat */
    s = sample(4);
    n = iml_pack(&tx3, p, 3, 24, &s, 2); /* (23 was sent and lost on the radio) */
    assert(n == 20 && !iml_unblank(rx3, p, n, out, &lost));
    assert(iml_unpack(rx3, p, n, out, &lost) == 1 && lost == 1 && out[0].seq == 24);
    /* the vitals: nobody takes them for a sample, and they change no count */
    iml_rx_t before = rx3[3];
    n = iml_vitals(p, 3, 0x01020304, -57, 65535);
    assert(n == 12 && iml_unpack(rx3, p, n, out, &lost) == -1 && !iml_unblank(rx3, p, n, out, &lost));
    assert(iml_unvitals(p, n, out) && out[0].node == 3 && out[0].s.t_us == 0x01020304 && out[0].s.v[0] == -57);
    assert((uint16_t)out[0].s.v[1] == 65535 && !memcmp(&before, &rx3[3], sizeof before));
    n = iml_blank(&tx3, p, 3, 25, 0);
    assert(!iml_unvitals(p, n, out) && !iml_unvitals(p, 12, out));
    s = sample(1);
    for (int k = 0; k <= 3; k++) { /* an IMU packet, whatever it carries, is neither */
        n = iml_pack(&tx3, p, 3, (uint16_t)(30 + k), &s, k);
        assert(!iml_unvitals(p, n, out) && !iml_unblank(rx3, p, n, out, &lost));
    }
    puts("ok: imu_link");
    return 0;
}
