"""One clock, late data, learnt accuracy, and the calibration of a camera against the CU's crossings."""

import math
import random

import numpy as np
import pytest

from imu_fusion.clock import ClockMap
from imu_fusion.hub import Hub
from imu_fusion.inputs import Node
from imu_fusion.measure import Measurement
from imu_fusion.params import Params
from imu_fusion.sources import RawSample

from .synth import World


@pytest.fixture(scope="module")
def world():
    return World()


def hub_for(world, **kw):
    p = Params()
    for k, v in kw.items():
        setattr(p, k, v)
    h = Hub(p)
    assert h.set_map(world.meta) is None
    return h


class Fake:
    name, stale_s = "fake", 1.0

    def __init__(self, hub, name="fake"):
        self.hub, self.name = hub, name

    def start(self): pass
    def stop(self): pass
    def health(self): return {}

    def send(self, slot, kind, value, sigma, t=0.0, rx=None):
        self.hub.emit(Measurement(slot, t, kind, value, sigma, self.name, rx))


# ---------------------------------------------------------------- clocks
def test_imu_node_clock_offset_is_learnt_and_drift_followed():
    p, n, rng = Params(), Node(1), random.Random(1)
    errs = []
    for i in range(12000):  # 120 s at 100 Hz; the node clock runs 300 ppm fast and starts 500 s away from the host's
        t_true = 50.0 + i * 0.01
        t_node_s = 1.0 + i * 0.01 * 1.0003
        rx = t_true + 0.002 + rng.uniform(0, 0.006)  # 2 ms floor, up to 6 ms of jitter
        t, _, _ = n.convert(RawSample(1, i & 0xFFFF, int(t_node_s * 1e6) % 2 ** 32, (0, 0, 8192), (0, 0, 0), rx), p, None)
        errs.append(t - t_true)
    late = np.array(errs[3000:])
    assert abs(np.median(late)) < 0.004 and np.abs(late).max() < 0.01  # learnt, and still tracking after 2 minutes of drift


def test_clock_map_restarts_when_the_source_clock_does():
    c = ClockMap()
    for i in range(100):
        c.observe(100 + i * 0.01, 5 + i * 0.01 + 0.003, 10.0)
    for i in range(10):  # the source rebooted: its clock restarts near 0
        c.observe(0.5 + i * 0.01, 7.0 + i * 0.01 + 0.003, 10.0)
    assert c.to_local(0.6, 0.0) == pytest.approx(7.103, abs=0.01)


def test_cu_timestamps_are_mapped_through_the_cu_clock(world):
    hub = hub_for(world)
    rng, seen = random.Random(2), []
    emit = hub.emit
    hub.emit = lambda m: (seen.append(m.t), emit(m))
    for i in range(10):  # the CU clock is 40 s behind the host's; events reach us 30..60 ms after the crossing
        t_true = 100.0 + i * 3.0
        hub.crossing(0, 1, t_true + rng.uniform(0.03, 0.06), (t_true - 40) * 1000)
    t_true = 130.0
    hub.crossing(0, 1, t_true + 0.06, (t_true - 40) * 1000)  # the worst arrival: still placed by the learnt offset
    assert seen[-1] == pytest.approx(t_true, abs=0.035 + 1e-3)
    hub.crossing(0, 1, 136.0 + 3.0, (136.0 - 40) * 1000)  # queued 3 s by a radio fade: still placed by its cu_ts
    assert seen[-1] == pytest.approx(136.0, abs=0.035 + 1e-3)
    hub.crossing(0, 1, 140.05, 3000)  # a new session: the CU's clock restarts from 0, the old offset is 1300 s off
    assert seen[-1] == pytest.approx(140.05 - hub.p.fix_delay_s)


# ---------------------------------------------------------------- late data
def scenario(hub, late_t, order):
    """A car locked at t=0 by T0, then a camera fix for t=0.1 delivered in `order`; a clock tick at 0.2 in between or not."""
    f = Fake(hub)
    hub.add(f)
    hub.crossing(0, 1, hub.p.fix_delay_s)  # T0 at t = 0
    car = hub.cars[0]
    d = world_len = hub.tm.L
    del d, world_len
    if order == "ontime":
        f.send(0, "pos", 0.30, 0.05, t=0.1)
        car.tick(0.2)
    else:
        car.tick(0.2)
        f.send(0, "pos", 0.30, 0.05, t=late_t)
    return car


def test_a_late_camera_fix_equals_an_on_time_one(world):
    a, b = scenario(hub_for(world), 0.1, "ontime"), scenario(hub_for(world), 0.1, "late")
    assert a.t == pytest.approx(b.t)
    assert a.x == pytest.approx(b.x, abs=1e-9) and np.allclose(a.P, b.P, atol=1e-12)


def test_a_very_late_fix_is_applied_with_an_inflated_sigma(world):
    def run(age):
        hub = hub_for(world)
        f = Fake(hub)
        hub.add(f)
        hub.crossing(0, 1, hub.p.fix_delay_s)
        car = hub.cars[0]
        for k in range(1, 26):  # 2.5 s of clock: far beyond the 0.5 s of history (and under 1.5 laps: not overdue yet)
            car.tick(0.1 * k)
        before = car.P[0, 0]
        s_before = car.x[0]
        f.send(0, "pos", (s_before + 0.5) % hub.tm.L, 0.05, t=car.t - age)  # claims to be 0.5 m ahead of the filter
        return car, before, s_before

    fresh, b0, s0 = run(0.0)
    old, b1, s1 = run(2.0)
    assert old.P[0, 0] < b1 and fresh.P[0, 0] < b0  # a measurement only ever reduces the uncertainty
    assert old.P[0, 0] > fresh.P[0, 0]               # ... the old one by less: its own sigma grew with its age
    assert abs(old.x[0] - s1) < abs(fresh.x[0] - s0)  # and it pulls the state less


# ---------------------------------------------------------------- learnt accuracy
def test_a_source_that_is_too_confident_is_down_weighted_and_a_good_one_is_not(world):
    hub = hub_for(world)
    rng = random.Random(5)
    good, bad = Fake(hub, "good"), Fake(hub, "bad")
    hub.add(good)
    hub.add(bad)
    L = hub.tm.L
    hub.crossing(0, 1, hub.p.fix_delay_s)
    car = hub.cars[0]
    for k in range(1, 1500):  # a car at rest at s = 1.0 m (so noise is the only thing the sources disagree on)
        t = 0.02 * k
        car.x[1] = 0.0
        car.x[0] = 1.0 if k == 1 else car.x[0]
        good.send(0, "pos", 1.0 + rng.gauss(0, 0.05), 0.05, t=t)
        bad.send(0, "pos", 1.0 + rng.gauss(0, 0.15), 0.05, t=t + 0.001)  # 3x noisier than it says
    fg, fb = car.factor("good", "pos"), car.factor("bad", "pos")
    print("factors", fg, fb)
    assert fb > 1.4 and fb > fg * 1.3 and fg < 1.2
    assert L > 0


# ---------------------------------------------------------------- calibration against the crossings
def drive(world, lag, bias, shift=0.0, T=25):
    """A 30 Hz camera (lag, bias, claims to be fresh) and the CU, whose Check Lane sensor sits `shift` m past the map's."""
    hub = hub_for(world)
    L, rng = hub.tm.L, random.Random(7)
    dt = 0.005
    t, s, nxt_cam = 0.0, 0.0, 0.0
    marks = [0.0] + list(hub.tm.sectors)
    for _ in range(int(T / dt)):
        v = 1.6 + 0.9 * math.sin(0.9 * t)
        s_new = s + v * dt
        for j, m in enumerate(marks):  # crossings: exact, delivered fix_delay_s late, the CU's own sector numbering is j+1
            if (s % L) < m + (shift if j else 0) <= (s % L) + v * dt or (m == 0.0 and (s % L) + v * dt >= L):
                tc = t + dt * 0.5
                hub.crossing(0, j + 1, tc + hub.p.fix_delay_s)
        t, s = t + dt, s_new
        if t >= nxt_cam:  # a 30 Hz camera: its frame shows where the car was `lag` ago, +bias, and it says it is fresh
            nxt_cam += 1 / 30
            t_img = t - lag
            s_img = s - v * lag  # (v is nearly constant over 80 ms)
            hub.camera([{"slot": 0, "s": ((s_img + bias + rng.gauss(0, 0.005)) % L) / L}], t)
        if round(t / dt) % 10 == 0:
            hub.cars[0].tick(t) if 0 in hub.cars else None
    return hub


def test_camera_lag_and_bias_are_learnt_from_the_crossings(world):
    hub = drive(world, 0.08, 0.03)
    th = hub.calib.th["camera"]
    print("learnt bias", th[0], "lag", th[1], hub.calib.n["camera"], "crossings")
    assert th[1] == pytest.approx(0.08, abs=0.03) and th[0] == pytest.approx(0.03, abs=0.015)
    assert "lag" in hub.source_info(0.0)[1]["calibration"]


def test_a_sector_sensor_offset_is_learnt_from_the_camera_consensus(world):
    hub = drive(world, 0.0, 0.0, shift=0.03, T=60)  # the Check Lane's sensor is 3 cm past where the map puts it
    print("sector offsets", hub.sector_off)
    assert hub.sector_off[1] == pytest.approx(0.03, abs=0.02) and abs(hub.sector_off[1]) <= 0.05


def test_the_add_ons_own_load_is_reported(world):
    hub = hub_for(world)
    f = Fake(hub)
    hub.add(f)
    hub.crossing(0, 1, hub.p.fix_delay_s)
    for k in range(200):
        f.send(0, "pos", 0.1, 0.1, t=0.01 * k)
    load = hub.status(0.0)["load"]
    assert load["records_s"] > 30 and 0 < load["cpu_share"] < 1 and load["latency_ms_max"] >= load["latency_ms_mean"] > 0
    assert load["replays_s"] == 0.0  # everything arrived in order: nothing was rewound
