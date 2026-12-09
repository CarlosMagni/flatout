"""Single-file zones: computed by the assembler, used by the virtual CU, the MPC pilot and the brain."""

from __future__ import annotations

import pytest

from racelab.assembler import build
from racelab.bots.mpc import MPCProfile
from racelab.bots.profiles import Context
from racelab.sim.track import Track

from .test_assembler import CAT, oval
from .test_sim import make_cu, make_sim

NARROW = {"id": "nl", "kind": "other", "length_mm": 345,
          "narrow": {"side": "left", "width_mm": 100, "from": 0.25, "to": 0.75}}
CAT2 = {**CAT, "pieces": CAT["pieces"] + [NARROW]}


def layout():
    items = oval(first={"piece": "lap"})
    items[7] = {"piece": "nl"}  # the second straight narrows to one lane
    return build(items, CAT2)


def test_the_assembler_finds_the_single_file_zone_and_who_merges():
    b = layout()
    g = b["geometry"]
    assert len(g["single_file"]) == 1 and g["single_file_merging"] == [0]  # the left slot rides into the other
    lo, hi = g["single_file"][0]
    total = b["length_mm"]
    start = (345 + 6 * 400 * 0.5236) / total  # the narrowing piece: where it starts, as a lap fraction
    assert start - 0.01 <= lo < hi <= start + 345 / total + 0.01  # inside that piece
    plain = build(oval(first={"piece": "lap"}), CAT)["geometry"]
    assert plain["single_file"] == [] and plain["single_file_merging"] == []  # an ordinary oval has none


def test_the_virtual_track_carries_the_zone():
    g = layout()["geometry"]
    track = Track(plan=g, grip=6.0)
    finish = g["finish"]
    assert len(track.single_file) == 1
    a, b, merging = track.single_file[0]
    assert a == pytest.approx((g["single_file"][0][0] - finish) % 1.0) and merging == 0
    assert track.zone_at((a + b) / 2) == 0 and track.zone_at((b + 0.2) % 1.0) is None
    assert track.geometry()["single_file"] and track.geometry()["single_file_merging"] == [0]


def sim_in_zone():
    track = Track(plan=layout()["geometry"], grip=6.0)
    sim = make_sim(fuel_mode=False, contacts=True)
    sim.track = track
    for car in sim.cars:
        car.track = track
    cu = make_cu(sim)
    cu.setbot(0, 0)
    cu.setbot(1, 0)
    for car in sim.cars[2:]:
        car.absent = True
    return sim, track


def put(sim, track, car, lane, u, v):
    car.lane, car.s, car.v = lane, track.arc(lane, u), v


def test_two_cars_alongside_in_the_zone_collide_and_the_merging_one_hits():
    sim, track = sim_in_zone()
    a, b = sim.cars[0], sim.cars[1]
    mid = sum(track.single_file[0][:2]) / 2
    put(sim, track, a, 0, mid, 2.0)  # lane 0 is the one that merges
    put(sim, track, b, 1, mid, 2.0)
    sim.step(0.01)
    assert a.contacts_caused == 1 and b.contacts_taken == 1  # the merging car (lane 0) hit the other
    assert sim.contact_log[-1]["kind"] == "single_file"


def test_a_fast_car_behind_in_the_other_lane_deslots_the_one_ahead_in_the_zone():
    sim, track = sim_in_zone()
    a, b = sim.cars[0], sim.cars[1]
    zone = track.single_file[0]
    put(sim, track, a, 1, zone[0] + 0.02, 4.0)
    put(sim, track, b, 0, zone[0] + 0.02 + 0.17 / track.lanes[0].length, 0.5)  # 0.17 m ahead, other lane
    sim.step(0.01)
    assert b.off and a.contacts_caused == 1


def test_outside_the_zone_two_lanes_do_not_collide():
    sim, track = sim_in_zone()
    a, b = sim.cars[0], sim.cars[1]
    put(sim, track, a, 0, 0.9, 2.0)
    put(sim, track, b, 1, 0.9, 2.0)
    sim.step(0.01)
    assert a.contacts_caused == b.contacts_caused == 0


def test_a_human_behind_yields_before_the_zone():
    from racelab.sim.physics import Human
    import random

    sim, track = sim_in_zone()
    a, b = sim.cars[0], sim.cars[1]
    zone = track.single_file[0]
    put(sim, track, b, 1, zone[0] + 0.01, 1.0)   # slow, already in the zone (other lane)
    put(sim, track, a, 0, zone[0] - 0.5 / track.lanes[0].length, 3.0)  # 0.5 m before the zone
    human = Human(a, random.Random(1), (1.0, 1.0), sim.cars, 0.2)
    assert human._follow_speed(a) < 3.0  # it will not run into the zone behind a car in it
    human2 = Human(a, random.Random(1), (1.0, 1.0), [a], 0.2)
    assert human2._follow_speed(a) == 99.0


def test_mpc_counts_the_car_ahead_in_either_lane_in_a_zone_and_ties_go_to_the_lower_slot():
    g = layout()["geometry"]
    pilot = MPCProfile(a_lat=10)
    track = Track(plan=g, grip=6.0)
    a, b, _ = track.single_file[0]
    s = a + 0.01  # physical fractions of the positions feed (from the finish)

    def leader(other_lane, other_s, slot=1, me=0, **extra):
        ctx = Context(now=1.0, since_cross_s=None, laps=0, geometry=g, slot=me,
                      pos={"s": s, "lane": 0, "v": 3.0, "off": False, "age_ms": 0},
                      others=[{"slot": slot, "s": other_s, "lane": other_lane, "v": 1.0, "off": False, **extra}])
        pilot.output(ctx)
        return pilot._leader(ctx, pilot._geo, 0, s)

    ahead = s + 0.15 / g["length_m"][0]
    assert leader(1, ahead) is not None          # in the zone: the other lane's car counts
    assert leader(1, (a - 0.2) % 1.0) is None    # not in the zone, other lane: no
    assert leader(1, (s - 0.5 / g["length_m"][0]) % 1.0) is None  # behind: never a leader
    assert leader(1, s, slot=1, me=2) is not None and leader(1, s, slot=3, me=2) is None  # tie: lower slot ahead
    assert leader(1, ahead, age_ms=900) is None  # stale: no phantom car


def test_the_brain_does_not_change_lane_into_a_zone():
    from racelab.bots import brain

    view = {"length": 15.0, "single_file": [(0.30, 0.40)]}
    assert brain.BrainProfile._ends_single_file(view, 0.29) is True    # the switch lands inside (1 m = 0.067 lap)
    assert brain.BrainProfile._ends_single_file(view, 0.20) is False
    assert brain.BrainProfile._ends_single_file(view, 0.35) is True


def test_a_stopped_car_in_the_zone_stops_us_whatever_its_lane():
    from racelab.bots.profiles import blocked_by_stopped_car

    g = layout()["geometry"]
    a, b, _ = Track(plan=g, grip=6.0).single_file[0]
    s = a + 0.01
    lap = g["length_m"][0]

    def blocked(lane, at):
        return blocked_by_stopped_car(Context(
            now=1.0, since_cross_s=None, laps=0, geometry=g, slot=0,
            pos={"s": s, "lane": 0, "v": 3.0, "off": False, "age_ms": 0},
            others=[{"slot": 1, "s": at, "lane": lane, "v": 0.0, "off": False}]))

    assert blocked(1, s + 0.15 / lap) is True        # other lane, in the zone, ahead of us
    assert blocked(1, (a - 0.3) % 1.0) is False     # not in the zone
    assert blocked(1, s - 0.2 / lap) is False       # behind


# ------------------------------------------------------------------ the narrowing: forced merge + exit switch


def _drive(track, lane, armed, seconds=6.0):
    import random

    from racelab.sim.physics import Car

    car = Car(0, track, random.Random(0), fuel_mode=False, pit_lane=False)
    car.lane, car.v = lane, 1.5
    car.s = track.arc(lane, track.forced[0][0]) - 0.1
    car.armed = armed
    seen = []
    for _ in range(int(seconds / 0.01)):
        car.step(0.01, 6)
        seen.append((round(track.fraction(car.lane, car.s), 4), car.lane))
    return car, seen


def test_the_narrowing_publishes_a_forced_merge_and_an_estimated_exit_changer():
    g = layout()["geometry"]
    assert g["merges"] == [{"at": pytest.approx(g["merges"][0]["at"]), "from_lane": 0, "to_lane": 1}]
    assert g["changers"] and g["changer_moves"] == ["to_left"] and g["changer_estimated"] == [True]
    narrow_from = (345 + 6 * 400 * 0.5236) / layout()["length_mm"]
    assert g["merges"][0]["at"] > narrow_from  # at the start of the one-slot stretch, inside the piece
    assert g["changers"][0] > g["merges"][0]["at"]  # the exit comes after the merge


def test_a_car_unarmed_leaves_the_narrowing_on_the_straight_lane_whatever_lane_it_came_from():
    track = Track(plan=layout()["geometry"], grip=6.0)
    exit_u = track.changers[0]
    for lane in (0, 1):
        car, seen = _drive(track, lane, armed=False)
        inside = [l for u, l in seen if track.forced[0][0] < u < exit_u - 0.01]
        assert inside and set(inside) == {1}                 # forced onto the straight lane at the merge
        after = [l for u, l in seen if exit_u + 0.03 < u < exit_u + 0.1]
        assert after and set(after) == {1}                   # and it goes straight at the exit
        assert not car.off


def test_an_armed_car_takes_the_other_branch_at_the_exit():
    track = Track(plan=layout()["geometry"], grip=6.0)
    exit_u = track.changers[0]
    car, seen = _drive(track, 0, armed=True)
    seen = seen[:next((i for i in range(1, len(seen)) if seen[i][0] < seen[i - 1][0] - 0.5), len(seen))]  # first pass
    assert {l for u, l in seen if track.forced[0][0] < u < exit_u - 0.01} == {1}
    assert {l for u, l in seen if exit_u + 0.03 < u < exit_u + 0.1} == {0}  # the moving-side branch
    assert car.armed is False


def test_the_brain_only_asks_for_a_lane_change_a_one_way_changer_takes():
    from racelab.bots import brain

    view = {"moves": ["to_left", "both"], "lane": 0}
    assert brain.BrainProfile._lets_through(view, 0) is False   # to_left: only the right lane's cars go
    assert brain.BrainProfile._lets_through({**view, "lane": 1}, 0) is True
    assert brain.BrainProfile._lets_through(view, 1) is True


# ------------------------------------------------------------------ the slot network: each piece type's maps


def test_each_piece_types_slot_maps_in_the_catalog():
    from racelab.assembler import catalog

    by = {p["id"]: p for p in catalog()["pieces"]}

    def pts(pid):
        return (by[pid].get("slots") or {}).get("points") or []

    ident = {"0": "0", "1": "1"}
    for pid in ("straight", "curve-r1-60", "hairpin-r1-60", "check-lane", "bridge-crossing"):
        assert pts(pid) == []                                              # no switch point: identity
    (left,), (right,), (double,) = pts("changer-left"), pts("changer-right"), pts("changer-double")
    assert (left["default"], left["switched"]) == (ident, {"1": "0"})      # the right lane can go left
    assert (right["default"], right["switched"]) == (ident, {"0": "1"})
    assert double["switched"] == {"0": "1", "1": "0"} and double["sensor_at"] > 0
    for pid, moving, straight in (("narrow-left", "0", "1"), ("narrow-right", "1", "0")):
        merge, exit_ = pts(pid)
        assert merge["kind"] == "merge" and merge["switched"] is None
        assert merge["default"] == {moving: straight, straight: straight}  # forced: the moving slot ends
        assert exit_["kind"] == "switch" and exit_["default"] == ident and exit_["switched"] == {straight: moving}
        assert exit_["sensor_estimated"] is True and merge["at"] < exit_["at"]
    (x,) = pts("crossover-lane-swap")
    assert x["kind"] == "swap" and x["default"] == {"0": "1", "1": "0"} and x["switched"] is None
    assert pts("pit-entry")[0]["switched"] == {"1": "pit"} and pts("pit-entry")[0]["default"] == ident
    assert pts("pit-exit")[0]["default"]["pit"] == "1"


def test_the_geometry_publishes_the_network_and_derives_the_changers_from_it():
    g = layout()["geometry"]
    kinds = [sp["kind"] for sp in g["switch_points"]]
    assert kinds == ["merge", "switch"]                                    # in driving order
    merge, switch = g["switch_points"]
    assert merge["default"] == {0: 1, 1: 1} and merge["switched"] is None
    assert switch["default"] == {0: 0, 1: 1} and switch["switched"] == {1: 0} and switch["sensor_estimated"]
    assert g["changers"] == [switch["sensor_at"]] and g["changer_moves"] == ["to_left"]


def test_a_crossover_swaps_the_lanes_without_any_request():
    import random

    from racelab.sim.physics import Car

    cat = {**CAT, "pieces": CAT["pieces"] + [{"id": "x", "kind": "crossing", "length_mm": 345, "swaps_lanes": True,
                                              "lane_lengths_mm": {"left": 345, "right": 345}}]}
    items = oval(first={"piece": "lap"})
    items[7] = {"piece": "x"}
    g = build(items, cat)["geometry"]
    assert [sp["kind"] for sp in g["switch_points"]] == ["swap"] and g["changers"] == []
    track = Track(plan=g, grip=6.0)
    for lane in (0, 1):
        car = Car(0, track, random.Random(0), fuel_mode=False, pit_lane=False)
        car.lane, car.v = lane, 1.5
        car.s = track.arc(lane, track.forced[0][0]) - 0.1
        for _ in range(60):  # 0.6 s: past the crossover, not yet a lap
            car.step(0.01, 6)
        assert car.lane == 1 - lane and not car.armed and not car.off
