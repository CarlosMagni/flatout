"""A tilted IMU mount (here 20 degrees) is levelled by the car standing still: gravity becomes the vertical."""
import math

import numpy as np
import pytest

from imu_fusion.inputs import G, Node
from imu_fusion.params import Params
from imu_fusion.sources import RawSample

from .synth import raw_sample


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


def test_neither_braking_nor_the_first_sample_after_a_hole_becomes_the_vertical():
    """Live 2026-12-22: a bot's throttle at 0 on a straight, or a silence counted as time spent standing, and the car's
    braking was learnt as its vertical (29 degrees for a chip at 10). A standing car was then told at 4.6 m/s."""
    p, node, rng = Params(), Node(1), np.random.default_rng(1)
    rest = np.array([-0.17, -0.03, 0.985]) * G
    seq, t = 0, 0.0

    def feed(seconds, extra=0.0, noise=0.02, hole=0.0):
        nonlocal seq, t
        t += hole
        seq = 0 if hole else seq  # the node restarted
        for _ in range(round(seconds * 100)):
            seq, t = seq + 1, t + 0.01
            a = rest + [extra, 0, 0] + rng.normal(0, noise, 3)
            node.convert(raw_sample(1, seq, t + (1000.0 if hole else 0.0), tuple(a), (0, 0, 0), t, p), p, True)

    tilt = lambda: math.degrees(math.acos(node.up[2]))  # noqa: E731
    feed(4.0)
    assert tilt() == pytest.approx(10.0, abs=0.7)
    feed(1.0, extra=-4.0, noise=1.0)  # brakes, throttle 0, no turn
    assert tilt() == pytest.approx(10.0, abs=0.7)
    feed(0.02, extra=-4.0, noise=1.0, hole=3.0)  # back after a power cut, braking
    assert tilt() == pytest.approx(10.0, abs=0.7)


SHEET = {"schema": 1, "sensor": {"node": 1, "signs": [1] * 6, "up": [-0.1836, -0.0166, 0.9829], "z_offset": 1.16,
                                 "radius_offset": 0.0, "stands": 46, "spread_deg": 1.2, "date": "2026-12-22"}}


def test_a_car_with_a_sheet_is_level_from_the_first_sample_and_for_good():
    """Live 2026-12-22: RaceLab restarted, the car was driven off at once and never stood. Its chip, tilted 10 degrees,
    read 2 m/s2 of braking all the time: told at 0, its bot kept the throttle open into turn 1."""
    from imu_fusion.hub import Hub

    p, rest = Params(), np.array(SHEET["sensor"]["up"]) * G + [0, 0, 1.16]
    hub = Hub(p)
    hub.ingest(raw_sample(1, 1, 0.01, tuple(rest), (0, 0, 0), 0.01, p))  # heard before the garage is read
    hub.use_sheets({"Audi": SHEET})
    node = hub.nodes[1]
    assert node.info(0.0, 0)["tilt_deg"] == pytest.approx(10.6, abs=0.2) and node.off_sheet_deg is None
    _, a, _ = node.convert(raw_sample(1, 2, 0.02, tuple(rest), (0, 0, 0), 0.02, p), p, True)
    assert a == pytest.approx((0, 0, G), abs=0.02)
    for i in range(3, 900):  # it stands askew for 9 s (in a hand, against a kerb): the sheet stays, and says so
        node.convert(raw_sample(1, i, i * 0.01, (2.0, 0.0, 9.6 + 1.16), (0, 0, 0), i * 0.01, p), p, True)
    assert node.info(0.0, 0)["tilt_deg"] == pytest.approx(10.6, abs=0.2) and node.off_sheet_deg > 15
    hub.use_sheets({})  # taken away: learnt as it stands, as without one
    assert node.sheet is None and node.up == (0.0, 0.0, 1.0)


@pytest.mark.parametrize("off", [(4.0, -11.1, -3.0), (-18.5, 0.0, 0.0), (0.8, -1.0, -9.7)])
def test_a_chip_that_wakes_with_its_zero_off_has_it_put_back_until_it_starts_again(off):
    """Two of the Porsche's, one of the BMW's, 2026-12-21 to 26: 1 to 2 g too much after some starts, for 2 to 42 s. In the race of the 26th, 17:25, the
    Porsche was told over 0.5 m wrong 10 % of its time, 4 with its zero put back (replayed)."""
    p, node, rng, rest = Params(), Node(1), np.random.default_rng(1), np.array(SHEET["sensor"]["up"]) * G + [0, 0, 1.16]
    node.use_sheet(SHEET["sensor"])
    seq = t = born = 0

    def wakes(off=(0, 0, 0), feels=(0, 0, 0), reads=rest, alone=False):
        """It is silent for 1.1 s, starts again (`alone`: the sensor, not its node) and drives for 3 s. What it says: before 1.4 s, after 1.6 s."""
        nonlocal seq, t, born
        t, said = t + 1.1, []
        if not alone:
            seq, born = 0, born + 777
        for _ in range(300):
            seq, t = seq + 1, t + 0.01
            a = reads + np.array(off) + feels + rng.normal(0, 1.0, 3)
            said.append(node.convert(raw_sample(1, seq, born + t, tuple(a), (0, 0, 0), t, p), p, False)[1])
        return np.mean(said[:140], 0), np.mean(said[160:], 0)

    right = pytest.approx((0, 0, G), abs=0.4)
    assert wakes()[1] == right and node.zero is None
    wrong = wakes(off)
    assert np.linalg.norm(wrong[0] - (0, 0, G)) > 8 and wrong[1] == right  # not before it is known: a car restarts 180 times in a race
    first, then = wakes()
    assert first == right and then == right and node.zero is None  # it woke well this time
    assert wakes(off, alone=True)[1] == right and wakes(alone=True)[0] == right
    for feels, reads in (((5.0, 0, 0), rest), ((2.0, 14.0, 0), rest), ((0, 0, 0), np.array([0, G, 1.16]))):  # a launch, a turn, a car on its side
        first, then = wakes(feels=feels, reads=reads)
        assert then == pytest.approx(first, abs=0.4) and node.zero is None
    p.acc_zero_s = 0.0  # as it was
    first, then = wakes(off)
    assert then == pytest.approx(first, abs=0.4) and np.linalg.norm(then - (0, 0, G)) > 8


def test_a_long_corner_is_no_zero_that_is_off_for_a_chip_that_leans_sideways():
    """15 to 20 degrees to the side, the corner's own acceleration reads as upward along the chip: its node starting again in a long one, half of the
    starts to all of them were taken for a bad zero (a made-up oval)."""
    p, q, rng = Params(), math.radians(20), np.random.default_rng(1)
    chip = np.array([[1, 0, 0], [0, math.cos(q), math.sin(q)], [0, -math.sin(q), math.cos(q)]])  # car -> chip
    for turn, off, found in (((0, 14.0, G), (0, 0, 0), False), ((0, -14.0, G), (0, 0, 0), False), ((0, 14.0, G), (-18.0, 0, 0), True)):
        node = Node(1)
        node.use_sheet({**SHEET["sensor"], "up": list(chip @ (0, 0, 1.0)), "z_offset": 0.0})
        for i in range(1, 200):
            node.convert(raw_sample(1, i, 0.01 * i, tuple(chip @ turn + off + rng.normal(0, 1.0, 3)), (0, 0, 3.0), 0.01 * i, p), p, False)
        assert (node.zero is not None) == found


def test_the_sheet_says_which_car_a_node_is_in():
    from imu_fusion.hub import Hub

    hub = Hub(Params())
    assert hub.slot_of(1) == 0  # no sheet: the setting
    hub.use_sheets({"Audi": SHEET, "Broken": {"schema": 1, "sensor": {"node": 2}}})
    hub.physics.set_state({"cars": [{"slot": 0, "car": "BMW"}, {"slot": 3, "car": "audi"}]})
    assert hub.slot_of(1) == 3 and hub.slot_of(2) == 1 and hub.sheet_of(2) is None
    hub.use_sheets({"Audi": SHEET, "BMW": {"schema": 1, "sensor": {**SHEET["sensor"], "node": 4}}})
    hub.p.node_slots = {"1": 0, "4": 3}
    assert hub.slot_of(1) == 3 and hub.slot_of(4) == 0
    hub.physics.car_of = {0: "Audi"}  # the Audi took the BMW's slot; the BMW stays on the rails, its sensor speaks, nobody drives it
    assert hub.slot_of(1) == 0
    hub.p.node_slots["4"] = 0
    assert hub.slot_of(4) is None and hub.physics.car_of.pop(0) and hub.slot_of(4) == 0  # (not known who drives: the setting)
