"""The virtual CU's physics knobs (SimConfig) and the lane-change S."""

from __future__ import annotations

import random

import pytest

from racelab.config import SimConfig
from racelab.sim import Simulator
from racelab.sim.physics import Car
from racelab.sim.track import Track, default_track


def test_grip_is_an_argument_and_scales_critical_speed():
    low, high = default_track(5.0), default_track(20.0)
    assert low is default_track(5.0) and low is not high  # cached per grip
    i = min(range(low.n), key=lambda k: low.lanes[0].vc[k])
    assert abs(low.lanes[0].vc[i] / high.lanes[0].vc[i] - 0.5) < 1e-9  # sqrt(5 / 20)


def test_car_reads_the_config_knobs():
    sim = Simulator(SimConfig(top_speed=5.0, slip_limit=0.2, drift_loss=3.0, human_skill=(1.0, 1.0), humans=[1],
                              seed=1), realtime=False)
    car = sim.cars[0]
    assert (car.top_speed, car.slip_limit, car.drift_loss) == (5.0, 0.2, 3.0)
    assert car.vmax() == 5.0 and sim._humans[1].skill == 1.0


def test_speed_and_brake_settings_act_on_the_car():
    track = default_track()
    fast, slow = (Car(0, track, random.Random(0), fuel_mode=False, pit_lane=False) for _ in range(2))
    slow.speed = 0
    assert slow.vmax() < 0.6 * fast.vmax()
    soft, hard = (Car(0, track, random.Random(0), fuel_mode=False, pit_lane=False) for _ in range(2))
    soft.brake, hard.brake = 0, 15
    for c in (soft, hard):
        c.v, c.s = 4.0, 0.5
        c.step(0.1, 0)
    assert hard.v < soft.v  # a stronger brake setting slows faster


def test_a_changer_is_taken_flat_out_and_a_merge_may_drift_but_never_deslots():
    track = default_track()
    car = Car(0, track, random.Random(0), fuel_mode=False, pit_lane=False, switch_m=0.5)
    assert car.switch_vc() < 99.0  # a merge's S has a critical speed
    plain = Car(0, track, random.Random(0), fuel_mode=False, pit_lane=False)
    assert plain.switch_vc() == 99.0
    c = track.lanes[0].changer_s[0]
    car.armed, car.s, car.v = True, c - 0.01, 4.0
    car.step(0.01, 15)
    assert car.lane == 1 and car.switch_left == 0  # through the changer: no S to slow for
    for _ in range(30):
        car.step(0.01, 15)
    assert not car.off and car.v > 3.9
    lane = track.lanes[0]
    straight = next(i for i in range(track.n) if all(lane.vc[(i + k) % track.n] >= 9 for k in range(60)))
    m = Car(0, track, random.Random(0), fuel_mode=False, pit_lane=False, switch_m=0.5)
    m.s, m.v, m.switch_left = lane.s[straight], 4.5, 0.5  # a narrowing's merge S on a straight, taken flat out
    for _ in range(10):
        m.step(0.01, 15)
    assert not m.off and m.v < 4.5 and m.slip > 0  # it drifts (scrubs speed), it stays on


def test_maison_like_plan_builds_with_grip():
    plan = default_track().geometry()
    assert Track(plan={**plan, "points": plan["points"], "lane_offset": 0.01}, grip=6.0).grip == 6.0


def test_fuel_laps_sets_how_long_a_tank_lasts_on_this_track():
    track = default_track()
    short = Car(0, track, random.Random(0), fuel_mode=True, pit_lane=False, fuel_laps=4)
    usual = Car(0, track, random.Random(0), fuel_mode=True, pit_lane=False)
    assert short.fuel_per_m * 4 * track.lanes[0].length * 0.75 == pytest.approx(15.0)
    assert short.fuel_per_m > 4 * usual.fuel_per_m
