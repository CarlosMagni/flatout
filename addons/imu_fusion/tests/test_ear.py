"""The network that hears the raw samples (ear.py): what it hears of a car, and when; the file it comes from; what is published of it."""

import json
import math
import time
from types import SimpleNamespace

import numpy as np
import pytest

from imu_fusion.ear import (AGE, ASKED, BEHIND_S, BOOT, CAP, CAR, CROSSED, GAP, HEARD, HUMAN, LATE_S, MOTOR, ORDERS, SINCE, STEP_S,
                            Ear, Model, find, track_print)
from imu_fusion.ekf import APART_S, LEAVE_S, PUT_BACK_CONF
from imu_fusion.grid import GridLocator
from imu_fusion.hub import Hub
from imu_fusion.sources import RaceLabSource
from imu_fusion.trackmap import TrackMap

from .synth import World, run
from .test_estimator import hub_for
from .test_locator import Map, params

pytestmark = pytest.mark.filterwarnings("ignore")
HIDDEN, BINS = 4, 32
SHEET = {"schema": 1, "sensor": {"node": 1, "signs": [1] * 6, "up": [0.0, 0.0, 1.0], "z_offset": 0.0, "radius_offset": 0.0,
                                 "stands": 9, "spread_deg": 1.0, "date": "2026-12-23"}}


@pytest.fixture(scope="module")
def world():
    return World()


def weights(path, geometry, place=20, lane=1, speed=1.5, seed=None, car="Audi"):
    """A network that says the same place (a bin), lane and speed whatever it hears; `seed`: random weights instead."""
    shapes = {"enc.weight": (3, HEARD), "enc.bias": (3,), "gru.weight_ih": (3 * HIDDEN, 3), "gru.bias_ih": (3 * HIDDEN,),
              "gru.weight_hh": (3 * HIDDEN, HIDDEN), "gru.bias_hh": (3 * HIDDEN,), "place.weight": (2 * BINS, HIDDEN),
              "place.bias": (2 * BINS,), "speed.weight": (1, HIDDEN), "speed.bias": (1,)}
    rng = np.random.default_rng(seed)
    w = {k: np.zeros(v) if seed is None else rng.normal(0, 0.5, v) for k, v in shapes.items()}
    w["place.bias"][lane * BINS + place] += 20.0
    w["speed.bias"][0] += speed / 3
    about = {"track": track_print(TrackMap(geometry)), "cars": {car: {"motor": dict.fromkeys(MOTOR, 1.0), "cap": 12}},
             "conf": [[0.0, 0.5, 1.0], [0.0, 0.2, 0.9]], "lane": 0.8}
    np.savez(path, about=json.dumps(about), **w)
    return Model(path)


def test_a_step_hears_what_arrived_before_it_once_and_nothing_else(tmp_path, world):
    ear = Ear(weights(tmp_path / "a.npz", world.meta), "audi", 5.0)
    ear.order(-math.inf, 7)
    for i in range(5):
        ear.sample(1.0 + 0.01 * i, (1.0, 3.0 + i, 9.8), (0.5, -1.0, 3.0), False)
    ear.crossing(1.02, 0.99)
    ear.order(1.03, 9)
    ear.ask(1.04, True)
    ear.sample(1.06, (0.0, 0.0, 9.8), (0.0, 0.0, 6.0), False)
    ear.order(1.07, 0)
    x = ear.heard(1.05)
    assert x[:5] == pytest.approx([0.5, 7 / 15, 0.1, 0.2, 1.0])  # the newest first: yaw rate, sideways, forward, roll, "heard"
    assert x[:AGE].reshape(6, 5)[:, 4].tolist() == [1, 1, 1, 1, 1, 0]
    assert x[AGE] == pytest.approx(0.01 / 3) and not x[GAP:CROSSED].any()
    assert x[CROSSED:SINCE] == pytest.approx([1.0, 0.03 / 0.5]) and x[SINCE] == pytest.approx(0.006)
    assert x[ORDERS:ASKED] == pytest.approx([9 / 15, 7 / 15, 7 / 15, 7 / 15]) and x[ASKED] == 1 and x[CAP] == pytest.approx(0.8)
    assert x[CAR] == pytest.approx(1 / 0.25 - 1)
    x = ear.heard(1.10)
    assert x[0] == 1.0 and x[4] == 1 and x[9] == 0 and not x[CROSSED] and x[ORDERS] == 0
    ear.order(1.12, None)
    assert ear.heard(1.15)[ORDERS:ASKED] == pytest.approx([HUMAN] * 4)  # a human took it over: his throttle is not known


def test_a_silence_is_heard_while_it_lasts_then_told_with_the_sample_that_ends_it(tmp_path, world):
    ear = Ear(weights(tmp_path / "a.npz", world.meta), "audi", 5.0)
    assert ear.heard(0.5)[AGE] == pytest.approx(10 / 3) and ear.heard(0.55)[SINCE] == 3.0  # never heard, never seen at the line
    ear.sample(1.0, (0, 0, 9.8), (0, 0, 0), False)
    ear.heard(1.05)
    x = ear.heard(1.8)
    assert x[AGE:GAP] == pytest.approx([0.8 / 3, math.log1p(0.8)]) and not x[:AGE].any() and not x[GAP:CROSSED].any()
    ear.sample(2.02, (0, 0, 9.8), (0, 0, 0), True)
    x = ear.heard(2.05)
    assert x[GAP:CROSSED] == pytest.approx([1.02 / 3, math.log1p(1.02), 1.0]) and x[AGE] == pytest.approx(0.03 / 3)


def test_lines_handed_over_in_batches_and_a_slow_loop_are_heard_alike(tmp_path, world):
    """RaceLab gives the radio's lines 20 ms after the first of a batch, and the add-on's loop takes a little over 50 ms."""
    model, rng = weights(tmp_path / "a.npz", world.meta, seed=3), np.random.default_rng(1)
    lines = [(1.0 + 0.01 * i + rng.uniform(0, 0.003), tuple(rng.normal(0, 3, 3)), tuple(rng.normal(0, 2, 3)), False) for i in range(300)]
    one, two = Ear(model, "audi", 5.0), Ear(model, "audi", 5.0)
    one.listen(1.0), two.listen(1.0)
    for line in lines:
        one.sample(*line)
    for k in range(1, 41):
        one.listen(1.0 + k * STEP_S + LATE_S + 1e-6)
    now, given = 1.0, 0
    while two.t is None or two.t < 3.0 - 1e-6:
        now += 0.051
        while given < len(lines) and lines[given][0] + 0.02 < now:
            two.sample(*lines[given])
            given += 1
        two.listen(now)
        assert two.t is None or LATE_S <= now - two.t < LATE_S + STEP_S + 0.002
    assert two.t == pytest.approx(3.0) and one.t == pytest.approx(two.t) and np.array_equal(one.h, two.h)


def test_a_loop_that_stood_still_makes_up_its_steps_once_the_lines_that_waited_are_read(tmp_path, world):
    """It publishes first, and only then are the lines taken from their queue (seen on the real programs, stopped for 0.9 to 4.5 s)."""
    model, rng = weights(tmp_path / "a.npz", world.meta, seed=3), np.random.default_rng(2)
    lines = [(1.0 + 0.01 * i, tuple(rng.normal(0, 3, 3)), tuple(rng.normal(0, 2, 3)), False) for i in range(900)]

    def hear(stop, back, turns):
        """Turns of 50 ms from 1 s on, none between `stop` and `back`."""
        ear, given = Ear(model, "audi", 5.0), 0
        for now in [t for t in 1.0 + 0.05 * np.arange(turns) + 0.031 if not stop < t < back]:
            if now - 0.05 < back <= now:
                ear.listen(now)  # ... with nothing new to hear
                now += 0.005
            while given < len(lines) and lines[given][0] < now:
                ear.sample(*lines[given])
                given += 1
            ear.listen(now)
        return ear
    slow = Ear(model, "audi", 5.0)
    slow.listen(1.0)
    for now in 1.0 + 0.12 * np.arange(1, 20):  # a loop that is slow at every turn waits for nothing
        slow.listen(now)
        assert slow.t is not None and now - slow.t < LATE_S + STEP_S + 1e-6
    never = hear(9.0, 9.0, 140)
    for back in (3.4, 6.5):  # 1.4 s, 4.5 s
        stood = hear(2.0, back, 140)
        assert stood.t == pytest.approx(never.t) and np.array_equal(stood.h, never.h)
    ear = hear(9.0, 9.0, 40)
    ear.listen(ear._turn + BEHIND_S + 1.0)  # a computer that slept: what it remembers is of another time
    assert not ear.h.any() and never.h.any()


def test_the_hours_of_lines_read_late_are_kept():
    now, source = time.monotonic(), RaceLabSource()
    source.feed([[now - 4.0, "I,1"], [now + 50_000.0, "I,2"]])  # the same computer's clock, after a stall; another's
    assert source.q.get_nowait()[0] == now - 4.0 and source.q.get_nowait()[0] == pytest.approx(now, abs=1.0)


def test_the_weights_are_for_one_track_and_its_cars(tmp_path, world, caplog):
    model = weights(tmp_path / "home.npz", world.meta)
    (tmp_path / "a-broken-one.npz").write_bytes(b"not weights")
    assert find(tmp_path, TrackMap(world.meta)).path == model.path and "a-broken-one" in caplog.text
    model.w["place.bias"][3] = math.nan
    np.savez(tmp_path / "a-diverged-one.npz", about=json.dumps(model.about), **model.w)
    assert find(tmp_path, TrackMap(world.meta)).path == model.path and "a-diverged-one" in caplog.text
    longer = World(pieces=[{"piece": "cu-connecting-section"}, {"piece": "straight"}, *[{"piece": "curve-r1-60", "turn": "left"}] * 3,
                           {"piece": "straight"}, {"piece": "straight"}, *[{"piece": "curve-r1-60", "turn": "left"}] * 3])
    assert find(tmp_path, TrackMap(longer.meta)) is None and find(tmp_path / "nowhere", TrackMap(world.meta)) is None
    hub = Hub(hub_for(world).p, weights=tmp_path)
    hub.set_map(world.meta)
    hub.use_sheets({"Audi": SHEET, "Porsche": SHEET})
    for name, setting, heard in (("Audi", 1, True), ("Porsche", 1, False), ("AUDI", 1, True), ("Audi", 0, False)):
        hub.physics.use_drivers([{"slot": 0, "car": name}])
        hub.p.ear = setting
        hub.car(0)
        hub.tick(1.0)
        assert (hub.cars[0].ear is not None) == heard, name
    assert hub.status(1.0)["ear"] == {"file": "home.npz", "cars": ["audi"]}


def test_what_the_ear_says_is_published_where_the_car_is_now(tmp_path, world):
    weights(tmp_path / "home.npz", world.meta, place=20, lane=1, speed=1.5)
    hub = Hub(hub_for(world).p, weights=tmp_path)
    hub.p.ear = 1
    hub.set_map(world.meta)
    hub.use_sheets({"Audi": SHEET})
    hub.physics.use_drivers([{"slot": 0, "car": "Audi"}])
    run(hub, world, T=12.0, tick=True)
    car, now, L = hub.cars[0], 12.0, hub.tm.L
    p, e = car.position(now), car.ear
    assert e.t is not None and LATE_S <= now - e.t < 0.1 and e.s == pytest.approx(20.5 * L / BINS) and e.near > 0.99
    assert 0 < (p["s"] * L - e.s) < 0.25 and p["lane"] == 1  # it drove on since the step
    hub.p.ear = 0
    q = next(q for q in hub.tick(now) if q["slot"] == 0)
    assert abs(hub.tm.wrap(q["s"] * L - float(car.x[0]))) < 0.2 and q["conf"] > 0.6  # the locator's again


def lump(bins, L, s, lane, wide=0.1):
    """The chances of an ear sure of one place: [slot, bin]"""
    d = ((np.arange(bins) + 0.5) / bins * L - s + L / 2) % L - L / 2
    p = np.zeros((2, bins))
    p[lane] = np.exp(-0.5 * (d / wide) ** 2)
    return p / p.sum()


def test_the_grid_and_the_ear_in_one():
    grid = GridLocator(Map(), params(), s=6.0, sigma=0.1, v=2.0)  # it knows the place, not the slot
    n, L, before = grid.road.bins, grid.L, grid.P.copy()
    s, sigma, lane1, v = grid.with_ear(lump(n, L, 6.0, 1), 0.0)
    assert abs(s - 6.0) < 0.05 and sigma < 0.3 and lane1 > 0.95 and v == pytest.approx(grid.mean_v, abs=0.05)
    assert 6.05 < grid.with_ear(lump(n, L, 6.3, 0), 0.0)[0] < 6.3 and grid.with_ear(lump(n, L, 6.3, 0), 0.0)[2] < 0.05
    alone = grid.with_ear(np.full((2, n), 0.5 / n), 0.0)  # an ear that knows nothing takes nothing away (a car that stood long, a start)
    assert abs(alone[0] - 6.0) < 0.05 and alone[1] < 0.3 and 0.3 < alone[2] < 0.7
    lost = GridLocator(Map(), params())
    s, sigma, lane1, _ = lost.with_ear(lump(n, L, 9.0, 0), 0.0)  # ... nor does a grid that knows nothing
    assert lost.sigma_s > 1.0 and abs(s - 9.0) < 0.05 and sigma < 0.3 and lane1 < 0.05
    s, sigma, _, _ = grid.with_ear(lump(n, L, 7.0, 1), 1.0)  # in a hole the grid has drifted by a metre or so: the ear's word counts more
    assert abs(s - 7.0) < 0.2 and sigma < 0.6
    assert np.array_equal(grid.P, before)


def test_with_the_setting_at_2_both_are_published_in_one(world):
    hub = hub_for(world)
    run(hub, world, T=12.0)
    car, L, hub.p.ear = hub.cars[0], hub.tm.L, 2
    car.level_known = True  # (its chip is level, though no sheet says so)
    grid = car.position(12.0)

    def says(metres, now=12.0, v=1.0, lane=1, conf=0.9):
        s = (grid["s"] * L + metres) % L
        car.ear = SimpleNamespace(t=now, s=s, v=v, p=lump(BINS, L, s, lane), lane=lane, conf=conf, model=SimpleNamespace(lane_from=0.8),
                                  order=lambda *_: None)
        return car.position(now)
    away = lambda p: hub.tm.wrap((p["s"] - grid["s"]) * L)  # noqa: E731
    p = says(0.0)
    assert abs(away(p)) < 0.1 and p["conf"] > 0.7 and p["lane"] == 1
    assert p["v"] == 1.0  # a human's car: the ear's speed ...
    car.set_throttle(6, 0.0)
    assert says(0.0)["v"] == pytest.approx(grid["v"], abs=0.1)  # ... a bot's: the locator's
    assert 0.05 < away(says(0.4)) < 0.4 and says(0.4)["conf"] > 0.7
    assert says(L / 2)["conf"] == PUT_BACK_CONF  # each sure of its own place: neither is believed
    assert says(0.4, now=12.0)["s"] == says(0.4, now=12.0)["s"]  # asked twice, it says the same
    was, car.P[0, 0] = car.P[0, 0], 1.0  # in a hole both doubt: that they lean to the same place makes neither surer
    assert car.p.conf(1.0) < 0.4 and says(0.0, conf=0.4)["conf"] == pytest.approx(0.4, abs=0.001)
    car.P[0, 0] = was
    hub.p.ear = 3
    assert away(says(0.4)) > 0.05  # the same ...
    car.loc.motor = {}
    assert says(0.4) == {**grid, "lane": 1} and says(0.4, lane=0)["lane"] == 0  # ... but where the grid hears the motor, its place stays
    car.loc.motor = None
    hub.p.ear = 1
    assert away(says(0.4)) == pytest.approx(0.4, abs=0.01)  # the ear alone, at once
    hub.p.ear, car.shake = 2, 1.0
    d, car.shake = away(says(0.4)), 0.05
    stands = says(3.0)  # it stands: the ear forgets where it is, and both had it there
    assert away(stands) == pytest.approx(d, abs=0.001) and {**stands, "s": 0} == {**grid, "s": 0}
    car.shake = 1.0
    d, off = away(says(0.4)), says(L / 2, now=14.0)
    car.ear = None
    assert off["off"] and hub.tm.wrap((off["s"] - car.position(14.0)["s"]) * L) == pytest.approx(d, abs=0.01)  # it stays where it was told
    car._apart, car.shake = 2.0, 0.05
    hub.crossing(0, 1, 12.0)  # heard once it stands: it is at the line, not 2 m from what the locator has just learnt
    assert abs(hub.tm.wrap(says(3.0)["s"] * L)) < 0.3


def test_apart_for_long_they_are_doubtful_and_an_off_car_stays_where_the_ear_had_it(world):
    hub = hub_for(world)
    hub.p.ear = 1
    run(hub, world, T=12.0)
    car, L = hub.cars[0], hub.tm.L
    grid = car.position(12.0)

    def says(metres, now):
        car.ear = SimpleNamespace(t=now, s=(grid["s"] * L + metres) % L, v=2.0, conf=0.8, lane=None)
        return car.position(now)

    p = says(0.4, 12.0)
    assert p["conf"] == 0.8 and "lane" not in p and hub.tm.wrap((p["s"] - grid["s"]) * L) == pytest.approx(0.4, abs=0.01)
    car.imu_t = 12.0 + APART_S + 1  # (still heard)
    assert says(1.5, 12.1)["conf"] == 0.8 and says(1.5, 12.1 + APART_S + 0.1)["conf"] == PUT_BACK_CONF
    assert says(0.4, 12.2 + APART_S)["conf"] == 0.8 and says(1.5, 12.3 + APART_S)["conf"] == 0.8  # together again: from the start
    p = says(1.5, 12.3 + APART_S + 3.0)  # silent for over a second: off, and what the ear makes of the silence is not told
    assert p["off"] and p["v"] == grid["v"] and hub.tm.wrap((p["s"] - grid["s"]) * L) == pytest.approx(1.5, abs=0.01)
    car.ear.s = 0.0
    assert car.position(12.4 + APART_S + 3.0)["s"] == p["s"]


def test_a_car_that_stands_is_where_the_surer_of_the_two_has_it(world):
    """Nothing to hear for long, the ear forgets where it is; it once wandered by 7.6 m in 78 s at the side of the track."""
    hub = hub_for(world)
    hub.p.ear = 1
    run(hub, world, T=12.0)
    car, L = hub.cars[0], hub.tm.L

    def says(metres, conf, now, age=0.0):
        car.ear = None
        locator = car.position(now)
        car.ear = SimpleNamespace(t=now - age, s=(locator["s"] * L + metres) % L, v=0.4, conf=conf, lane=1)
        return car.position(now), locator
    p, locator = says(3.0, 0.9, 12.0, age=0.9)
    assert p == locator  # the loop stood still: the ear's last word is of 0.9 s ago
    car.shake, car.level_known = 0.05, True  # (its chip is level, though no sheet says so)
    p, locator = says(3.0, 0.1, 12.0)
    assert p == {**locator, "v": 0.0} and locator["conf"] > 0.6
    p, _ = says(0.4, 0.99, 12.0)  # surer than the locator: the ear's, and it does not move
    assert p["conf"] == 0.99 and p["v"] == 0.0 and hub.tm.wrap((p["s"] - locator["s"]) * L) == pytest.approx(0.4, abs=0.01)
    p, locator = says(3.0, 0.1, 12.6)  # silent since: the locator's still, with its speed (2 of 36 went off by their motor, 2026-12-21 to 23)
    assert not p["off"] and p == locator and p["v"] > 0.0
    p, locator = says(3.0, 0.1, 14.0)
    assert p["off"] and p == locator  # ... and when it is told off, not 3 m from where it stands
    car.shake = 1.0
    p, locator = says(3.0, 0.5, 12.0)
    assert p == locator  # it goes: the ear does not know yet from where
    assert says(0.4, 0.99, 12.0)[0]["conf"] == 0.99 and says(0.4, 0.5, 12.0)[0]["conf"] == 0.5  # once it was the surer, it is believed


def test_a_fast_car_heard_as_a_slow_one_is_left_to_the_locator(world):
    """Its motor, on the orders it was sent, says 4 m/s: the ear is wrong. A power cut the motor knows nothing of is not that."""
    hub = hub_for(world)
    hub.p.ear = 1
    run(hub, world, T=12.0)
    car, L = hub.cars[0], hub.tm.L
    car.motor_sheet = {"k": 0.3, "c": 0.4, "tau_acc": 0.3, "tau_coast": 0.3, "b0": 2.5, "b1": 2.0, "drag": 0.0, "min_move": 3, "latency_s": 0.05}
    grid = car.position(12.0)
    by_locator = [grid["v"]]

    def told(says, throttle, t0, seconds, silent=0.0):
        """Whose speed is published while the ear says `says`, the bot sends `throttle` and the last sample is `silent` s old."""
        out = []
        for k in range(round(seconds / 0.05)):
            now = t0 + 0.05 * k
            car.imu_t = now - silent
            car.set_throttle(throttle, now)
            car.ear = SimpleNamespace(t=now, s=grid["s"] * L, v=says, conf=0.8, lane=None, order=lambda *_: None)
            car.x[1] = by_locator[0]
            out.append(car.position(now)["v"] == says)  # by the ear?
        return out
    assert all(told(2.0, 5, 20.0, 2.0))  # 1.9 m/s by its motor
    assert all(told(1.5, 14, 16.0, 1.5))  # the motor alone against it: its power is cut, the ear is the one to believe
    told(4.4, 14, 17.5, 2.0)
    by_locator[0] = 4.0
    fast = told(2.5, 14, 22.0, 1.5)  # ... then 4.6 m/s, and the locator says so too: believed until they are well over it, then not
    assert fast[0] and not fast[-1] and 3 <= fast.index(False) <= 12
    after = told(4.4, 14, 23.5, 2.0)  # it hears it as fast as it is: again the one that is published, a second later
    assert not after[0] and after[-1] and after.index(True) == pytest.approx(LEAVE_S / 0.05, abs=2)
    assert all(told(1.0, 5, 26.5, 2.0)[8:])  # 0.9 m/s under the motor, but no fast car: the ear knows better (its power is cut)
    assert all(told(1.0, None, 30.0, 1.0))  # a human's throttle is not known
    told(4.4, 14, 32.0, 2.0)
    assert all(told(2.5, 14, 34.0, 1.0, silent=0.4))  # in a silence the locator says what that motor does: still the motor alone
    for k in range(5):
        told(2.5, 14, 40.0 + 5 * k, 1.5), told(4.4, 14, 41.5 + 5 * k, 3.5)
    assert not any(told(4.4, 14, 65.0, 3.0)) and car._leave_t == math.inf  # every lap: this car stays with the locator
