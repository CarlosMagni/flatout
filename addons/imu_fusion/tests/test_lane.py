import pytest

from imu_fusion.hub import Hub
from imu_fusion.params import Params

from .synth import World, run


def hub_for(world):
    p = Params()
    p.fix_jitter_s, p.fix_sigma_m = 0.003, 0.02
    h = Hub(p)
    assert h.set_map(world.meta) is None
    return h


@pytest.fixture(scope="module")
def world():
    return World()


def test_bot_lane_change_follows_the_request_without_any_imu(world):
    hub = hub_for(world)
    # lane known from the camera at the start; a bot asks for a change at 12 s, the car takes the changer
    rows = run(hub, world, lane=0, T=26.0, imu=lambda t: False, bot=True, tick=True, request_at=12.0, camera_lane=True)
    assert {r[2] for r in rows if r[0] < 11.5} == {0} and {r[2] for r in rows if r[0] > 16.0} == {1}
    before = [r for r in rows if 6.0 < r[0] < 11.5]
    after = [r for r in rows if r[0] > 16.0]
    assert all(r[3] == 0 for r in before) and all(r[3] == 1 for r in after)
    car = hub.cars[0]
    assert car.lane_known and car.confidence > 0.8
    assert car.info(26.0)["lane_confidence"] > 0.8


def test_lane_change_is_also_seen_from_the_curves(world):
    hub = hub_for(world)
    rows = run(hub, world, lane=1, T=36.0, request_at=12.0)  # IMU only: no state, nobody tells the add-on
    assert {r[2] for r in rows if r[0] > 14.0} == {0}
    assert all(r[3] == 0 for r in rows if r[0] > 24.0)


def test_unknown_lane_is_published_with_its_confidence():
    world = World()
    hub = hub_for(world)
    hub.camera([{"slot": 0, "s": 0.0}], 1.0)  # a camera fix without a lane
    car = hub.cars[0]
    pos = car.position(1.0)
    assert "lane" not in pos  # unknown: left out, RaceLab marks it lane_known false and draws it between the lanes
    info = car.info(1.0)
    assert info["lane_known"] is False and info["lane_confidence"] == pytest.approx(0.5)


@pytest.mark.parametrize("changer, start, asked, end", [
    ("changer-left", 0, True, 0),    # a "to_left" changer cannot take a car out of the left lane
    ("changer-left", 1, True, 0),
    ("changer-left", 1, False, 1),   # no request: the lane is kept
    ("changer-right", 0, True, 1),
    ("changer-right", 1, True, 1),
    ("changer-double", 0, True, 1),
    ("changer-double", 1, True, 0),
])
def test_changer_moves(changer, start, asked, end):
    hub = hub_for(World(changer))
    hub.camera([{"slot": 0, "s": 0.0, "lane": start}], 1.0)
    car = hub.cars[0]
    car.set_lane_request(asked, 1.0)
    car._changer_pass(0, 1.5)
    assert car.lane == end and car.lane_known
