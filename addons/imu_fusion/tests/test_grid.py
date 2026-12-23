"""The exact locator (grid.py) and the network of holes (comeback.py): what the particle filter's tests ask of it, its own word on
its place, and what it does of a hole."""

import math

import numpy as np
import pytest

from imu_fusion.comeback import Comeback, heard
from imu_fusion.grid import FAR_M, GridLocator

from .test_locator import Drive, Map, err, params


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
        loc.gap(3.0, True)
        car.t += 3.0
        assert loc.jumps  # (that lap is not one to learn from)
        seen = follow(loc, car, 14.0)
        wrong += sum(e > 1.0 and sigma < 1.0 for e, _, sigma in seen)
        steps += len(seen)
        assert seen[-1][0] < 0.4 and seen[-1][1] > 0.9
    assert wrong / steps < 0.05


def test_what_the_network_says_of_a_hole_moves_the_car_that_far():
    tm = Map()
    loc = GridLocator(tm, params(), s=6.0, sigma=0.1, v=2.0)
    loc.t = 0.0
    loc.gap(1.02, False, (2.4, 0.15, 0.98, 1.3, 0.2))
    assert abs(loc.mean_s - 8.4) < 0.15 and abs(loc.mean_v - 1.3) < 0.25 and loc.t == pytest.approx(1.02)
    assert loc.near > 0.9 and not loc.jumps  # it drove on: not lost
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


def test_the_network_hears_the_last_third_of_a_second_and_answers_in_metres():
    tm = Map()
    past = [(t / 50, 5.0, -2.0) for t in range(50)] + [(5.0, 1.0, 1.0)]  # the last one after the hole: not heard
    x = heard(tm, 1.02, False, 1.0, 1.0, 3.0, past, [(0.9, 0.5), (2.0, 9.0)], [(0.0, 5), (0.8, 10), (1.5, 0)])
    assert len(x) == len(Comeback().mean) == 20 and np.isfinite(x).all()
    assert x[8:14] == pytest.approx([5 / 15, 10 / 15, 10 / 15, 0.1, -0.4, 1.0])
    assert heard(tm, 1.02, False, 1.0, 1.0, 3.0, [], [], [(0.0, 5), (0.5, None)])[10] == -0.2  # a human took over
    far, spread, near, v, dv = Comeback()(x)
    assert -1.0 < far < 5.0 and 0.03 < spread < 5.0 and 0.0 < near < 1.0 and 0.0 <= v < 5.0 and dv > 0
    # a braid bounce at 3 m/s: it went on; three seconds without power: it stopped there
    bounce = Comeback()(heard(tm, 0.27, True, 1.0, 9.0, 3.0, past, [], []))
    crash = Comeback()(heard(tm, 5.0, True, 1.0, 9.0, 3.0, past, [], []))
    assert 0.3 < bounce[0] < 1.3 and bounce[1] < 0.4 and bounce[3] > 1.0 and crash[3] < 0.6
    assert math.isfinite(crash[0])
