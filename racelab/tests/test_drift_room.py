"""Drift room: the slip tolerance follows the room outside the slot (borders, guardrails, the narrowing)."""

from __future__ import annotations

import random

from racelab.assembler import build
from racelab.sim.physics import Car
from racelab.sim.track import Track

from .test_assembler import CAT
from .test_single_file import CAT2


def curves(border):
    return [{"piece": "lap"}] + [{"piece": "c", "turn": "left", "border": border}] * 6 + [{"piece": "s"}] \
        + [{"piece": "c", "turn": "left", "border": border}] * 6


def track_of(items, cat=CAT):
    return Track(plan=build(items, cat)["geometry"], grip=6.0)


def mid_curve(track, lane=1):
    return min(range(track.n), key=lambda i: track.lanes[lane].vc[i])


def slide(track, *, seconds=3.0, over=1.0, lane=1):
    """A car (on the outer lane of the left-hand curves) kept `over` m/s above the critical speed at the
    middle of a curve, drift room on: how long until it deslots."""
    car = Car(0, track, random.Random(0), fuel_mode=False, pit_lane=False, slip_limit=0.2, drift_loss=2.0,
              drift_room=True)
    i = mid_curve(track, lane)
    vc = track.lanes[lane].vc[i]
    car.lane = lane
    for k in range(int(seconds / 0.005)):
        car.v, car.s = vc + over, track.lanes[lane].s[i]
        car.step(0.005, 15)
        if car.off:
            return k * 0.005, car
    return seconds, car


def test_the_geometry_publishes_the_room_per_lane():
    g = build(curves({"left": "strip", "right": "strip"}), CAT)["geometry"]
    assert len(g["room"]) == 2 and g["room"][0] and all(len(p) == 3 for p in g["room"][0])
    assert g["room_ref_mm"] == 160.0                                       # 50 mm to the edge + one 110 mm border
    plain = build(curves({}), CAT)["geometry"]
    assert max(r for _, r, _ in plain["room"][1]) < 60                       # no border: the road's outside room only
    assert max(r for _, r, _ in g["room"][1]) >= 159


def test_a_border_lets_the_car_slide_further_before_it_deslots():
    with_border = track_of(curves({"left": "strip", "right": "strip"}))
    without = track_of(curves({}))
    i = mid_curve(with_border)
    assert with_border.lanes[1].slip_f[i] > 2 * without.lanes[1].slip_f[i]
    t_with, _ = slide(with_border, seconds=4.0)
    t_without, _ = slide(without, seconds=4.0)
    assert t_with > t_without                                              # more slip tolerated with a border


def test_a_guardrail_keeps_the_car_on_and_scrubs_speed():
    rail = track_of(curves({"left": "rail", "right": "rail"}))
    assert rail.lanes[1].held[mid_curve(rail)]
    t, car = slide(rail, seconds=3.0, over=3.0)
    assert not car.off and t == 3.0                                        # never deslots outward


def test_the_narrowing_middle_tolerates_less_than_a_straight():
    items = [{"piece": "lap"}] + [{"piece": "c", "turn": "left"}] * 6 + [{"piece": "nl"}] + [{"piece": "c", "turn": "left"}] * 6
    track = track_of(items, CAT2)
    zone = track.single_file[0]
    mid = int(((zone[0] + zone[1]) / 2) * track.n)
    straight = track.lanes[0].slip_f[int(0.02 * track.n)]                   # the start straight
    assert track.lanes[0].slip_f[mid] < straight and track.lanes[1].slip_f[mid] < straight
    assert track.lanes[0].slip_f[mid] < 0.35  # almost no room (the clamp 0.25, the rear 15 cm back a bit more)
