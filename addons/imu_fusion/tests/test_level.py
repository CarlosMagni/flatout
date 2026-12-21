"""A tilted IMU mount (here 20 degrees) is levelled by the car standing still: gravity becomes the vertical."""
import math

from imu_fusion.inputs import G, Node
from imu_fusion.params import Params
from imu_fusion.sources import RawSample


def _sample(seq, a, g):
    return RawSample(node=1, seq=seq, t_us=seq * 10_000, a=tuple(round(x) for x in a), g=tuple(round(x) for x in g))


def test_a_tilted_mount_is_levelled_while_standing():
    p, node = Params(), Node(1)
    tilt = math.radians(20)  # chip pitched about its y axis
    up = (-math.sin(tilt), 0.0, math.cos(tilt))
    acc = [x * p.accel_lsb for x in up]
    bias = (40, -30, 25)  # gyro offsets, counts
    seq = 0
    for _ in range(300):  # 3 s standing
        seq += 1
        node.convert(_sample(seq, acc, bias), p, None)
    _, a, g = node.convert(_sample(seq + 1, acc, bias), p, None)
    assert abs(a[0]) < 0.05 and abs(a[1]) < 0.05 and abs(a[2] - G) < 0.05
    assert node.info(0.0, 0)["tilt_deg"] == 20.0
    w = math.radians(100)  # 100 deg/s about the true vertical, as in a turn
    gyro = [bias[i] + up[i] * math.degrees(w) * p.gyro_lsb for i in range(3)]
    _, _, g = node.convert(_sample(seq + 2, acc, gyro), p, None)
    assert abs(g[2] - w) < 0.01 * w and abs(g[0]) < 0.02 and abs(g[1]) < 0.02
    fwd = [up[2] * 2.0 * p.accel_lsb / G, 0.0, -up[0] * 2.0 * p.accel_lsb / G]  # +2 m/s2 along the car's forward
    _, a, _ = node.convert(_sample(seq + 3, [acc[i] + fwd[i] for i in range(3)], gyro), p, None)
    assert abs(a[0] - 2.0) < 0.05 and abs(a[1]) < 0.05 and abs(a[2] - G) < 0.05


def test_a_flat_mount_is_untouched():
    p, node = Params(), Node(1)
    for seq in range(1, 120):
        _, a, _ = node.convert(_sample(seq, (0, 0, p.accel_lsb), (0, 0, 0)), p, None)
    assert abs(a[0]) < 1e-9 and abs(a[1]) < 1e-9 and abs(a[2] - G) < 0.01


def test_a_chip_far_off_1g_on_z_alone_is_seen_standing_and_corrected():
    """The BMW's chip reads 14.5 m/s² at rest on z (its curve radii match the other cars': x / y are right). Its z
    offset is learnt while it is quiet, then it stands, learns its gyro bias, and reads 1 g."""
    p, node = Params(), Node(1)
    bias = (40, -30, 25)
    raw_z = 14.5 / G * p.accel_lsb
    for seq in range(1, 400):  # 4 s standing
        _, a, g = node.convert(_sample(seq, (0, 0, raw_z), bias), p, None)
    assert node.still and abs(a[2] - G) < 0.05 and abs(node.zoff - (14.5 - G)) < 0.05
    assert max(abs(x) for x in g) < 0.01  # the gyro bias was learnt


def test_a_chip_near_1g_learns_no_offset():
    p, node = Params(), Node(1)
    for seq in range(1, 300):
        node.convert(_sample(seq, (0, 0, 1.1 * p.accel_lsb), (0, 0, 0)), p, None)
    assert node.zoff == 0.0 and node.still
