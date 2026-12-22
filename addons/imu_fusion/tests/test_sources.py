"""The common interface: a fake source feeding Measurements, agreement, outlier gating, the CU's T0 as sector 0."""

import pytest

from imu_fusion.hub import Hub
from imu_fusion.measure import Measurement
from imu_fusion.params import Params

from .synth import World


@pytest.fixture(scope="module")
def world():
    return World()


def hub_for(world):
    h = Hub(Params())
    assert h.set_map(world.meta) is None
    return h


class Fake:
    """A source written against the interface only: no knowledge of the filter."""
    name, stale_s = "fake", 1.0

    def __init__(self, hub):
        self.hub = hub

    def start(self): pass
    def stop(self): pass
    def health(self): return {"extra": 1}

    def send(self, slot, kind, value, sigma, t=0.0):
        self.hub.emit(Measurement(slot, t, kind, value, sigma, self.name))


def test_a_fake_source_feeds_records_and_shows_in_the_health(world):
    hub = hub_for(world)
    f = Fake(hub)
    hub.add(f)
    f.send(3, "pos", 1.0, 0.05)
    car = hub.cars[3]
    assert car.locked and car.x[0] == pytest.approx(1.0)
    f.send(3, "speed", 2.0, 0.1)
    assert hub.cars[3].x[1] > 1.5
    info = {s["name"]: s for s in hub.source_info(0.0)}["fake"]
    assert info["n"] == 2 and info["state"] == "ok" and info["extra"] == 1
    assert "fake.pos" in car.innov or car.info(0.0)["inputs"]["sources"]["fake"] is not None


def test_two_agreeing_sources_are_more_confident_than_one(world):
    hub = hub_for(world)
    f = Fake(hub)
    hub.add(f)
    for slot in (0, 1):
        f.send(slot, "pos", 2.0, 0.2)  # locks both with sigma 0.2 m
    f.send(1, "pos", 2.0, 0.2)         # a second, agreeing measurement of slot 1 only
    one, two = hub.cars[0].info(0.0), hub.cars[1].info(0.0)
    assert two["sigma_s"] < one["sigma_s"] and two["conf"] > one["conf"]
    assert 0 < one["conf"] < two["conf"] <= 1


def test_an_outlier_is_gated(world):
    hub = hub_for(world)
    f = Fake(hub)
    hub.add(f)
    f.send(0, "pos", 2.0, 0.03)
    f.send(0, "pos", 2.02, 0.03)
    assert hub.cars[0].x[0] == pytest.approx(2.01, abs=0.01)  # an agreeing record is followed
    before = hub.cars[0].x[0]
    f.send(0, "pos", 3.5, 0.03)  # 1.5 m away, claims 3 cm
    assert abs(hub.cars[0].x[0] - before) < 0.05
    assert hub.stats["fake"]["gated"] == 1


def test_cu_t0_is_sector_0(world):
    hub = hub_for(world)
    f = Fake(hub)
    hub.add(f)
    f.send(0, "sector", 0, 0.03)        # the record: T0 = sector 0 = the finish line
    hub.crossing(1, 1, 0.0 + hub.p.fix_delay_s)  # the CU's own number for it (1) gives the same
    assert hub.cars[0].x[0] == 0.0 and hub.cars[1].x[0] == 0.0 and hub.cars[1].locked
    hub.crossing(2, 2, 1.0)  # CU sector 2 = the map's first Check Lane
    assert hub.cars[2].x[0] == pytest.approx(hub.tm.sectors[0])


def test_confidence_mapping():
    p = Params()
    assert p.conf(0.0) == 1 and p.conf(0.02) == 1 and p.conf(1.5) == 0 and p.conf(3.0) == 0
    assert p.conf(0.76) == pytest.approx(0.5)  # 1 - sigma / 1.5 m: what the bots read it as (profiles.CONF_SIGMA_M)
    p.update({"conf_sigma_lo_m": 1.02})
    assert p.conf(0.52) == pytest.approx(0.5)


def test_cu_finish_line_sensor_sets_the_lane_once_its_mapping_is_learnt(world):
    """Our hw8 firmware tells which finish-line sensor (one per lane) saw the car: `cu_lane`."""
    h = hub_for(world)
    known = h.car(0)
    known._vote(1, 6.0)  # the IMU or the camera says car 0 runs on lane 1
    for _ in range(2):
        h.cu_lane(0, 0)  # ...and sensor A saw it: A = lane 1
    assert h.cu_sensor_a is None  # not sure yet
    other = h.car(1)
    h.cu_lane(1, 1)  # no other source for car 1: does not count, no vote either
    assert not other.lane_known
    h.cu_lane(0, 0)
    assert h.cu_sensor_a == 1
    h.cu_lane(1, 1)  # sensor B = lane 0
    assert other.lane_known and other.lane == 0


def test_cu_sensor_mapping_set_by_hand(world):
    h = Hub(Params(cu_sensor_a_lane=0))
    assert h.set_map(world.meta) is None
    h.cu_lane(2, 1)
    assert h.cu_sensor_a == 0 and h.car(2).lane == 1


def test_a_check_lane_does_not_shorten_the_lap(world):
    """The lap time was counted from the last fix of any kind: with a Check Lane, a car without a sensor was soon `overdue`."""
    hub = hub_for(world)
    for t, sector in ((10.0, 1), (12.0, 2), (18.0, 1), (20.0, 2), (26.0, 1)):
        hub.crossing(3, sector, t)
    car = hub.cars[3]
    assert car.lap_s == pytest.approx(8.0, abs=0.1)
    assert not car.overdue(30.0) and car.overdue(26.0 + 8.0 * (hub.p.overdue_laps + 0.5))
