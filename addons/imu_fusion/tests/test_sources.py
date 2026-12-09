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
    assert p.conf(0.0) == 1 and p.conf(0.02) == 1 and p.conf(0.5) == 0 and p.conf(3.0) == 0
    assert p.conf(0.26) == pytest.approx(0.5)
    p.update({"conf_sigma_lo_m": 1.02})
    assert p.conf(0.52) == pytest.approx(0.5)
