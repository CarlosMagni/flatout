"""The exact locator (grid.py) and the network of holes (comeback.py): what the particle filter's tests ask of it, its own word on
its place, and what it does of a hole."""

import math

import numpy as np
import pytest

from imu_fusion.comeback import Comeback, drove, heard
from imu_fusion.grid import FAR_M, GridLocator
from imu_fusion.measure import Measurement

from .synth import World, run
from .test_estimator import hub_for
from .test_locator import Drive, Map, err, params

PACE = [2.0] * 48  # m/s, a driver's speed per bin of the lap


def follow(loc, car, seconds):
    """[(error, chance to be near, sigma)] at each step"""
    out = []
    for _ in range(round(seconds / 0.01)):
        t, yaw, ax = car.step()
        if loc.step(t, yaw, ax, ay=car.ay):
            out.append((err(loc, car), loc.near, loc.sigma_s))
    return out


@pytest.mark.parametrize("lane", [0, 1])
def test_a_car_is_found_from_the_curves_alone_and_followed(lane):
    tm = Map()
    loc, car = GridLocator(tm, params()), Drive(tm, s=5.0, lane=lane)
    assert loc.near < 0.2 and loc.sigma_s > 0.7 * FAR_M / 2  # nothing heard: it does not know, and says so
    follow(loc, car, 12.0)
    seen = follow(loc, car, 15.0)
    assert max(e for e, _, _ in seen) < 0.4 and np.median([e for e, _, _ in seen]) < 0.1
    assert loc.near > 0.95 and loc.sigma_s < 0.3 and abs(loc.mean_v - car.v) < 0.3
    assert (loc.p_lane1 > 0.9) == (lane == 1)


def test_a_car_put_back_elsewhere_is_found_again_and_seldom_sure_of_a_wrong_place():
    tm, wrong, steps = Map(), 0, 0
    for seed in range(6):
        loc, car = GridLocator(tm, params()), Drive(tm, s=5.0, seed=seed)
        follow(loc, car, 15.0)
        car.s, car.v = (car.s + 6.0) % tm.L, 0.0
        loc.gap(3.0, True, (0.1, 0.3, 0.9, 0.0, 0.1) if seed % 2 else None)  # what the network says of it, or nothing
        assert loc.turns_left == 1  # (ekf.Car._conf: not believed yet)
        car.t += 3.0
        assert loc.jumps  # (that lap is not one to learn from)
        seen = follow(loc, car, 14.0)
        wrong += sum(e > 1.0 and sigma < 1.0 for e, _, sigma in seen)
        steps += len(seen)
        assert seen[-1][0] < 0.4 and seen[-1][1] > 0.9 and loc.turns_left == 0
    assert wrong / steps < 0.05


def test_what_the_network_says_of_a_hole_moves_the_car_that_far():
    tm = Map()
    loc = GridLocator(tm, params(), s=6.0, sigma=0.1, v=2.0)
    loc.t = 0.0
    loc.gap(1.02, False, (2.4, 0.15, 0.98, 1.3, 0.2))
    assert abs(loc.mean_s - 8.4) < 0.15 and abs(loc.mean_v - 1.3) < 0.25 and loc.t == pytest.approx(1.02)
    assert loc.near > 0.85 and not loc.jumps  # it drove on: not lost
    loc = GridLocator(tm, params(), s=6.0, sigma=0.1, v=2.0)
    loc.t = 0.0
    loc.gap(5.0, True, (0.0, 0.2, 0.6, 0.0, 0.2))
    assert abs(loc.mean_s - 6.0) < 0.15 and loc.near < 0.75 and loc.sigma_s > 1.0  # near by, or anywhere


def test_a_car_that_stands_does_not_move_and_a_late_crossing_puts_it_where_it_has_driven_since():
    tm = Map()
    loc, car = GridLocator(tm, params(), s=2.0, sigma=0.1), Drive(tm, s=2.0)
    for i in range(200):
        loc.step(i * 0.02, 0.0, 0.0, still=True)
    assert abs(loc.mean_s - 2.0) < 0.1 and loc.mean_v == 0.0
    loc, car = GridLocator(tm, params(), s=5.0, sigma=0.1), Drive(tm, s=5.0)
    follow(loc, car, 14.0)
    v, s, t = loc.mean_v, loc.mean_s, loc.t
    loc.fix((s + 3.0 - v * 0.2) % tm.L, t - 0.2, 0.05)  # it was 3 m further than it thought, 0.2 s ago
    assert abs((loc.mean_s - s - 3.0 + tm.L / 2) % tm.L - tm.L / 2) < 0.2


def test_a_crossing_heard_long_after_puts_the_car_where_its_odometer_says():
    tm = Map()
    for late in (0.3, 1.0, 2.0):
        loc, car = GridLocator(tm, params(), s=5.0, sigma=0.1), Drive(tm, s=5.0)
        been = [(t, car.s) for t in [0.0]]
        for _ in range(1500):
            t, yaw, ax = car.step()
            loc.step(t, yaw, ax, ay=car.ay)
            been.append((t, car.s))
        t_fix, s_fix = been[-1 - round(late / 0.01)]
        loc.P = np.roll(loc.P, 60, axis=2)  # it thinks it is 2.4 m further on, and is sure of it
        loc._est()
        assert err(loc, car) > 2.0
        loc.fix(s_fix, t_fix, 0.05)
        assert err(loc, car) < 0.3, late


def test_a_hole_that_passes_two_switches_keeps_every_chance_and_none_below_zero():
    tm = Map()
    tm.changers, tm.merges = [(7.0, "both"), (8.5, "both"), (8.6, "to_right")], [(7.2, 1, 0)]
    for asked in (None, True, False):
        loc = GridLocator(tm, params(), s=6.0, sigma=0.3, v=3.0)
        loc.t, loc.asked = 0.0, asked
        for far in (3.4, 9.0, 0.0):
            loc.gap(1.02, False, (far, 0.4, 0.95, 3.0, 0.3))
            assert loc.P.min() >= 0 and loc.P.sum() == pytest.approx(1.0, abs=1e-4)


def test_a_crossing_inside_a_hole_is_not_driven_twice_and_a_standing_car_stays():
    tm = Map()
    loc = GridLocator(tm, params(), s=tm.L - 1.0, sigma=0.05, v=2.0)
    loc.t = 10.0
    loc.fix(0.0, 10.5, 0.05)  # half a second after its last sample
    assert loc.t == 10.5 and abs((loc.mean_s + 1) % tm.L - 1) < 0.1
    loc.gap(0.5, False, (1.0, 0.1, 0.99, 2.0, 0.1))
    assert loc.mean_s == pytest.approx(1.0, abs=0.15) and loc.t == 11.0
    for k in range(20):
        loc.step(11.0 + 0.02 * (k + 1), 0.0, 0.0, still=True)
    at = loc.mean_s
    for _ in range(4):
        loc.gap(0.3, True, (0.6, 0.1, 0.99, 1.4, 0.3))
        loc.step(loc.t + 0.02, 0.0, 0.0, still=True)
    assert abs(loc.mean_s - at) < 0.05


def test_a_hole_that_ends_as_the_line_is_crossed_leaves_the_car_on_the_line():
    tm = Map()
    loc = GridLocator(tm, params(), s=tm.L - 1.0, sigma=0.05, v=2.0)
    loc.t = 10.0
    loc.fix(0.0, 10.5, 0.05)
    at, chances = loc.mean_s, loc.P.copy()
    loc.gap(0.0, False)  # nothing is left of the hole
    assert loc.mean_s == at and (loc.P == chances).all()


@pytest.mark.parametrize("lane", [0, 1])
def test_a_bot_that_asked_goes_over_once_and_its_lane_is_known(lane):
    tm = Map()
    tm.changers = [(8.0, "both")]
    loc = GridLocator(tm, params(), s=7.0, sigma=0.05)
    loc.seen_on(lane, 12.0)
    loc.asked = True
    rows = np.exp(-np.abs(loc.speeds - 2.0) / 0.05)  # at 2 m/s, on a straight that says nothing
    loc.P = (loc.P.sum(1)[:, None] * (rows / rows.sum())[None, :, None]).astype(np.float32)
    loc.step(0.0, 0.0, 0.0)
    for k in range(1, 50):
        loc.step(k * 0.02, 0.0, 0.0)
    assert 8.6 < loc.mean_s < 9.4 and (loc.p_lane1 if lane == 0 else 1 - loc.p_lane1) == pytest.approx(params().lane_change_asked, abs=0.05)


def test_the_network_hears_the_last_third_of_a_second_and_answers_in_metres():
    tm = Map()
    past = [(t / 50, 5.0, -2.0) for t in range(50)] + [(5.0, 1.0, 1.0)]  # the last one after the hole: not heard
    x = heard(tm, 1.02, False, 1.0, 1.0, 3.0, past, [(0.9, 0.5), (2.0, 9.0)], [(0.0, 5), (0.8, 10), (1.5, 0)], PACE)
    assert len(x) == len(Comeback().mean) == 26 and np.isfinite(x).all()
    assert x[8:14] == pytest.approx([5 / 15, 10 / 15, 10 / 15, 0.1, -0.4, 1.0]) and x[20:24].tolist() == [10 / 15, 0.0, 0.0, 0.0]
    assert heard(tm, 1.02, False, 1.0, 1.0, 3.0, [], [], [(0.0, 5), (0.5, None)], PACE)[10] == -0.2  # a human took over
    far, spread, near, v, dv = Comeback()(x)
    assert -1.0 < far < 5.0 and 0.03 < spread < 5.0 and 0.0 < near < 1.0 and 0.0 <= v < 5.0 and dv > 0
    # a braid bounce at 3 m/s: it went on; three seconds without power: it stopped there
    bounce = Comeback()(heard(tm, 0.27, True, 1.0, 9.0, 3.0, past, [], [], PACE))
    crash = Comeback()(heard(tm, 5.0, True, 1.0, 9.0, 3.0, past, [], [], PACE))
    assert 0.3 < bounce[0] < 1.3 and bounce[1] < 0.4 and bounce[3] > 1.0 and crash[3] < 0.6
    assert math.isfinite(crash[0])


def test_a_second_of_silence_at_full_speed_ends_as_fast_as_what_the_bot_ordered():
    """Taught on real holes alone, whose cars mostly braked, it said 1.5 m/s after any of them: a bot at 3 m/s on a straight
    believed it and left the next turn four times in ten."""
    tm, past = Map(), [(t / 50, 0.0, 0.5) for t in range(50)]
    go = Comeback()(heard(tm, 1.02, False, 1.0, 6.0, 3.0, past, [], [(0.0, 9)], PACE))
    brake = Comeback()(heard(tm, 1.02, False, 1.0, 6.0, 3.0, past, [], [(0.0, 9), (1.1, 0)], PACE))
    assert go[3] > 2.3 and 2.2 < go[0] < 3.8 and brake[3] < go[3] - 0.8 and brake[0] < go[0] - 0.4


def test_in_a_hole_a_bot_is_told_what_its_own_orders_do():
    """Told its last speed all along, a bot that braked took the corner for lost and went back on the throttle."""
    w = World()
    hub = hub_for(w)
    run(hub, w, T=6.0)
    car, t = hub.cars[0], hub.cars[0].imu_t
    car.x[1] = v = 3.0
    car.set_throttle(9, t - 1.0)
    car.set_throttle(0, t + 0.1)
    for k in range(1, 13):
        hub.tick(t + 0.05 * k)
    slow = car.position(t + 0.6)["v"]
    assert slow < 1.2
    car.set_throttle(10, t + 0.6)
    for k in range(13, 19):
        hub.tick(t + 0.05 * k)
    assert car.position(t + 0.9)["v"] > slow + 0.8 and v > slow


def test_the_line_crossed_while_the_sensor_was_stuck_leaves_the_rest_of_the_hole_to_drive():
    """The first packet of a sensor that was stuck is stamped in the middle of the hole: taken for its end, the car was left on the
    line (2026-12-23, replayed sessions)."""
    w = World()
    hub = hub_for(w)
    run(hub, w, T=6.0)
    car, t = hub.cars[0], hub.cars[0].imu_t
    car.set_throttle(8, t - 1.0)
    lag = t - car.loc.t
    hub.emit(Measurement(0, t + 0.2, "sector", 0, hub.p.fix_sigma_m, "cu", t + 0.23))
    for k in range(5, 20):
        hub.tick(t + 0.05 * k)
        if k == 5:
            assert abs((car.position(t + 0.25)["s"] * hub.tm.L + 1) % hub.tm.L - 1.1) < 0.2  # told on the line
    told = car.position(t + 0.95)["s"] * hub.tm.L
    hub.emit(Measurement(0, t + 0.06, "restart", 1.02, 0.0, "imu", t + 1.03))
    assert car.loc.t == pytest.approx(t + 1.02, abs=0.001) and lag < 0.05
    assert 1.0 < car.loc.mean_s < 3.0 and abs(car.loc.mean_s - told) < 0.5  # 0.8 s at 2 to 3 m/s, and so it was told


MOTOR = {"k": 0.25, "c": 0.5, "tau_acc": 0.35, "tau_coast": 0.4, "b0": 2.2, "b1": 2.0, "drag": 0.35, "min_move": 4, "latency_s": 0.05}


def test_a_measured_motor_tells_the_speed_on_a_straight():
    """Nothing but the forward acceleration speaks there, and it reads off: the motor, on the order given, sets it right."""
    tm, goal, said = Map(), MOTOR["k"] * 8 + MOTOR["c"], {}  # 2.5 m/s, held
    for known in (False, True):
        g = GridLocator(tm, params(), s=16.0, sigma=0.1, v=goal)  # 4.8 m of straight
        g.motor, g.order = (MOTOR, 8) if known else (None, None)
        for i in range(31):  # 1.2 s of a sensor that reads 0.8 m/s² too much
            g.step(i * 0.04, 0.0, 0.8)
        said[known] = g.mean_v
    assert said[False] > goal + 0.3 and abs(said[True] - goal) < 0.15


def test_a_blocked_car_is_not_told_as_driving_because_its_throttle_is_on():
    """No acceleration on throttle 8 is a car at its top speed, or one that stands against something: it stays where it was."""
    for v, low, high in ((0.0, 0.0, 0.3), (2.5, 2.3, 2.7)):
        g = GridLocator(Map(), params(), s=16.0, sigma=0.1, v=v)
        g._times((g.speeds < 0.1 if v == 0 else g.speeds > 1.0)[:, None])  # it stands; it drives
        g.motor, g.order = MOTOR, 8
        for i in range(26):
            g.step(i * 0.04, 0.0, 0.1 * (-1) ** i)  # it shakes: not dead quiet
        assert low <= g.mean_v < high


def test_the_motor_is_heard_for_a_bot_whose_sheet_has_one_and_the_setting_takes_that_back():
    w = World()
    hub = hub_for(w)
    run(hub, w, T=6.0)
    car = hub.cars[0]

    def order(throttle, sheet, on):
        car.motor_sheet, hub.p.motor = sheet, on
        car.set_throttle(throttle, car.imu_t - 1.0)
        hub.emit(Measurement(0, car.loc.t + 0.05, "yaw", 0.0, 0.03, "imu"))
        return car.loc.order if car.loc.motor else None

    assert order(8, MOTOR, 1) == {8}
    assert order(8, MOTOR, 0) is order(8, None, 1) is order(None, MOTOR, 1) is None


def test_for_a_moment_after_the_order_changes_the_one_before_may_still_act():
    """The car holds 2.5 m/s on throttle 8, 0 has just been sent: anything between what the two give is right."""
    for order, believed in ((0, False), ({0, 8}, True)):
        g = GridLocator(Map(), params(), s=16.0, sigma=0.1, v=2.5)
        g._times((g.speeds > 1.5)[:, None])
        g.motor, g.order = MOTOR, order
        for i in range(8):
            g.step(i * 0.04, 0.0, 0.0)
        assert (g.obeys > 0.5) == believed
    w = World()
    hub = hub_for(w)
    run(hub, w, T=6.0)
    car, heard_of = hub.cars[0], []
    car.motor_sheet = MOTOR
    t = car.loc.t
    for thr, ago in ((8, 1.0), (0, 0.06)):
        car.set_throttle(thr, t + 0.05 - ago)
    for late in (0.0, 0.05, 0.1):
        hub.emit(Measurement(0, t + 0.05 + late, "yaw", 0.0, 0.03, "imu"))
        heard_of.append(car.loc.order)
    assert heard_of == [{8, 0}, {8, 0}, {0}]


def test_an_order_the_car_never_got_does_not_stop_it_on_the_map():
    """It holds 2.5 m/s on throttle 8; it is told that the bot let go, for a second. No speed it may have fits that: the order is wrong."""
    g = GridLocator(Map(), params(), s=16.0, sigma=0.1, v=2.5)  # 4.8 m of straight
    g._times((g.speeds > 1.0)[:, None])
    g.motor = MOTOR
    for i in range(41):
        g.order = 8 if i <= 15 else 0
        g.step(i * 0.04, 0.0, 0.0)
        if i == 15:
            s, v = g.mean_s, g.mean_v
    assert v > 2.2 and g.mean_v > v - 0.3 and (g.mean_s - s) % g.L == pytest.approx(v, abs=0.3)  # a second at that speed


def test_a_car_gains_no_more_than_its_wheels_hold():
    """At throttle 15 and 2 m/s a sheet gives 6 to 7 m/s², a car does 4 (`push_max`, measured), and so does one whose sheet does not say."""
    end = lambda m: drove(Map(), 0.5, 10.0, 16.0, 2.0, [(0.0, 15)], PACE, m)  # noqa: E731  (a straight)
    strong = {**MOTOR, "k": 0.35}
    (far, v), (free, fast) = end({**strong, "push_max": 4.0}), end({**strong, "push_max": 20.0})
    assert 3.8 < v < 4.01 and far < free - 0.1 and fast > v + 0.6
    assert end(strong) == (far, v) and end(None)[1] < 4.01  # a sheet that does not say, a car whose motor was never measured


def test_a_long_hole_begins_with_a_cut_of_the_rail():
    """The guard restarts a node that hung when its rail was cut: 0.1 s without power, then the motor pushes on (50 real holes)."""
    told = {}
    for on in (0, 1):
        w = World()
        hub = hub_for(w)
        hub.p.motor = on
        run(hub, w, T=6.0)
        car, t = hub.cars[0], hub.cars[0].imu_t
        s, car.x[1] = car.x[0], 2.2
        car.set_throttle(8, t - 1.0)
        for k in range(1, 15):
            hub.tick(t + 0.05 * k)
        told[on] = (car.x[0] - s) % hub.tm.L
    assert 0.1 < told[0] - told[1] < 0.3
