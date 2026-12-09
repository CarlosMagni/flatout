"""Car-to-car contacts in the virtual CU, wrecks, the pit lane queue, and the bots' stop rule (the MPC pilot
following a slower car: addons/bots/tests/test_following.py)."""

from __future__ import annotations

from racelab.bots.profiles import Context
from racelab.sim.track import default_track

from .test_sim import make_cu, make_sim

GEO = default_track().geometry()


def start(**overrides):
    sim = make_sim(fuel_mode=False, contacts=True, **overrides)
    cu = make_cu(sim)
    cu.setbot(0, 0)
    cu.setbot(1, 0)
    for car in sim.cars[2:]:  # the rest of the field is off the road
        car.off, car.off_left = True, 1e9
    sim.step(0.2)
    return sim, cu


def place(car, lane, s, v=0.0):
    car.lane, car.s, car.v = lane, s, v
    car.armed = False


def test_contacts_are_off_by_default():
    sim = make_sim(fuel_mode=False)
    a, b = sim.cars[0], sim.cars[1]
    place(a, 0, 5.0, 4.0)
    place(b, 0, 5.1, 0.0)
    sim.step(0.05)
    assert not sim.cfg.contacts and a.contacts_caused == 0 and not b.off


def test_a_gentle_touch_slows_the_follower_to_the_leader():
    sim, _cu = start()
    a, b = sim.cars[0], sim.cars[1]
    place(a, 0, 5.0, 1.5)
    place(b, 0, 5.15, 1.0)
    sim._hit_check = None
    sim.step(0.01)
    assert (a.contacts_caused, b.contacts_taken) == (1, 1) and not a.off and not b.off
    assert a.v <= b.v + 1e-6 and sim.snapshot()["contact_log"][-1]["hard"] is False


def test_ramming_at_speed_deslots_the_hit_car():
    sim, _cu = start()
    a, b = sim.cars[0], sim.cars[1]
    place(a, 0, 5.0, 4.0)
    place(b, 0, 5.15, 0.5)  # closing 3.5 m/s
    sim.step(0.01)
    assert b.off and b.contacts_taken == 1 and a.contacts_caused == 1
    assert sim.snapshot()["contact_log"][-1]["hard"] is True


def test_a_lane_change_into_an_occupied_lane_is_a_contact():
    sim, cu = start()
    a, b = sim.cars[0], sim.cars[1]
    changer = sim.track.lanes[0].changer_s[0]
    place(a, 0, changer - 0.01, 2.0)
    a.armed = True
    place(b, 1, sim.track.arc(1, sim.track.fraction(0, changer)) + 0.05, 2.0)  # alongside, just ahead
    sim.step(0.02)
    assert a.lane == 1 and a.contacts_caused == 1 and b.contacts_taken == 1


def test_the_stop_rule_is_top_priority_and_needs_a_stopped_or_off_car_strictly_ahead():
    from racelab.bots.profiles import blocked_by_stopped_car

    sim = make_sim(fuel_mode=False)
    lap = GEO["length_m"][0]
    s = 0.3

    def blocked(other, **pos):
        o = {"slot": 1, "lane": 0, "v": 0.0, "off": False, **other}
        return blocked_by_stopped_car(Context(now=1.0, since_cross_s=None, laps=0, geometry=GEO, slot=0, others=[o],
                                              pos={"s": s, "lane": 0, "v": 3.0, "off": False, "age_ms": 0, **pos}))

    assert blocked({"s": s + 0.8 / lap}) is True                   # stopped, 0.8 m ahead, our lane
    assert blocked({"s": s + 0.8 / lap, "v": 2.0}) is False        # moving
    assert blocked({"s": s + 0.8 / lap, "v": 2.0, "off": True}) is True  # off the track, being marshalled
    assert blocked({"s": s + 1.5 / lap}) is False                  # too far
    assert blocked({"s": s - 0.5 / lap}) is False                  # behind us: never
    assert blocked({"s": s + 0.8 / lap, "lane": 1}) is False       # other lane, outside a zone
    assert blocked({"s": s + 0.8 / lap, "conf": 0.1}) is False     # doubtful position
    assert blocked({"s": s + 0.8 / lap, "age_ms": 900}) is False   # stale


def test_a_deslotted_car_lies_out_in_its_lane_or_across_more_often_across_from_the_inner_lane():
    import random
    from collections import Counter

    sim = make_sim(fuel_mode=False, contacts=True)
    car = sim.cars[0]
    lane = sim.track.lanes[0]
    inner = next(i for i, t in enumerate(lane.turn) if t > 0.05)
    outer = next(i for i, t in enumerate(lane.turn) if t < -0.05)

    def lies(i):
        rng, seen = random.Random(1), Counter()
        for _ in range(400):
            car.lane, car.s, car.off = 0, lane.s[i], False
            car.deslot(rng)
            seen[car.lie] += 1
            assert car.blocks == {"out": [], "lane": [0], "both": [0, 1]}[car.lie] or sim.track.single_file
        return seen

    a, b = lies(inner), lies(outer)
    assert set(a) == set(b) == {"out", "lane", "both"}
    assert a["both"] > 3 * b["both"]  # thrown across the outer lane from the inner one


def test_a_car_lying_across_both_lanes_stops_the_car_in_the_other_lane():
    sim, _cu = start()
    a, b = sim.cars[0], sim.cars[1]
    place(b, 0, 5.0)
    b.off, b.off_left, b.lie = True, 10.0, "both"
    place(a, 1, sim.track.arc(1, sim.track.fraction(0, 5.0)) - 0.15, 0.4)  # slow, in the OTHER lane, just behind
    sim.step(0.05)
    assert not a.off and a.v == 0.0 and a.contacts_taken == 1  # held by the wreck
    b.lie = "out"  # thrown off the road instead: nobody's business
    place(a, 1, sim.track.arc(1, sim.track.fraction(0, 5.0)) - 0.15, 0.4)
    sim.step(0.2)
    assert a.v > 0 and a.contacts_taken == 1


def test_the_bot_stop_rule_follows_where_the_wreck_lies():
    from racelab.bots.profiles import blocked_by_stopped_car

    me = {"s": 0.30, "lane": 1, "v": 2.0, "off": False, "age_ms": 0}
    wreck = {"slot": 1, "s": 0.30 + 0.5 / GEO["length_m"][0], "lane": 0, "v": 0.0, "off": True}

    def stops(**kw):
        return blocked_by_stopped_car(Context(now=1.0, since_cross_s=None, laps=0, geometry=GEO, slot=0,
                                              others=[dict(wreck, **kw)], pos=me))

    assert stops() is False                    # unknown: in its own lane, the other one
    assert stops(blocks=[0, 1]) is True        # across both: ours too
    assert stops(blocks=[0]) is False
    assert stops(lane=1, blocks=[]) is False   # thrown off the road, even from our lane
    assert stops(lane=1) is True               # unknown, in our lane


def test_two_cars_never_overlap_in_the_pit_lane_the_second_waits_its_turn():
    sim = make_sim(fuel_mode=True, pit_lane=True)
    a, b = sim.cars[0], sim.cars[1]
    lane = sim.track.lanes[sim.track.pit_from if sim.track.pit_from is not None else 0]
    for car, s in ((a, lane.pit_stop - 0.1), (b, lane.pit_stop - 0.3)):
        car.lane, car.s, car.v, car.in_pit, car.armed = sim.track.pit_from or 0, s, 0.9, True, False
    for _ in range(40):  # both roll to the stop
        a.step(0.01, 6); b.step(0.01, 6); sim._pit_queue()
        assert a.s - b.s >= 0.199
    assert a.stop_left > 0 and b.stop_left == 0  # a refuels, b waits behind it
