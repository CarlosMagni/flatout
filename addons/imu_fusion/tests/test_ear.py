"""The network that hears the raw samples (ear.py): what it hears of a car, and when; the file it comes from; what is published of it."""

import json
import math
from types import SimpleNamespace

import numpy as np
import pytest

from imu_fusion.ear import (AGE, ASKED, BOOT, CAP, CAR, CROSSED, GAP, HEARD, HUMAN, LATE_S, MOTOR, ORDERS, SINCE, STEP_S, Ear, Model,
                            find, track_print)
from imu_fusion.ekf import APART_S, LEAVE_S, PUT_BACK_CONF
from imu_fusion.hub import Hub
from imu_fusion.trackmap import TrackMap

from .synth import World, run
from .test_estimator import hub_for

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


def test_the_weights_are_for_one_track_and_its_cars(tmp_path, world, caplog):
    model = weights(tmp_path / "home.npz", world.meta)
    (tmp_path / "a-broken-one.npz").write_bytes(b"not weights")
    assert find(tmp_path, TrackMap(world.meta)).path == model.path and "a-broken-one" in caplog.text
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


def test_apart_for_long_they_are_doubtful_and_an_off_car_stays_where_the_ear_had_it(world):
    hub = hub_for(world)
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


def test_a_fast_car_heard_as_a_slow_one_is_left_to_the_locator(world):
    """Its motor, on the orders it was sent, says 4 m/s: the ear is wrong. A power cut the motor knows nothing of is not that."""
    hub = hub_for(world)
    run(hub, world, T=12.0)
    car, L = hub.cars[0], hub.tm.L
    car.motor_sheet = {"k": 0.3, "c": 0.4, "tau_acc": 0.3, "tau_coast": 0.3, "b0": 2.5, "b1": 2.0, "drag": 0.0, "min_move": 3, "latency_s": 0.05}
    grid = car.position(12.0)
    by_locator = [grid["v"]]

    def told(says, throttle, t0, seconds):
        """The speeds published while the ear says `says` and the bot sends `throttle`."""
        out = []
        for k in range(round(seconds / 0.05)):
            now = t0 + 0.05 * k
            car.imu_t = now  # (still heard)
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
    for k in range(5):
        told(2.5, 14, 40.0 + 5 * k, 1.5), told(4.4, 14, 41.5 + 5 * k, 3.5)
    assert not any(told(4.4, 14, 65.0, 3.0)) and car._leave_t == math.inf  # every lap: this car stays with the locator
