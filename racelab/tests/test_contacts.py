"""Car-to-car contacts in the virtual CU, and the MPC pilot following a slower car."""

from __future__ import annotations

import pytest

from racelab.bots.mpc import MPCProfile
from racelab.bots.profiles import Context

from .test_corners import GEO
from .test_sim import make_cu, make_sim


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


def test_the_mpc_follows_a_slower_car_without_touching_it():
    sim, cu = start()
    a, b = sim.cars[0], sim.cars[1]
    pilot = MPCProfile(a_lat=10, risk=0.5)
    place(a, 0, 3.0, 3.0)
    place(b, 0, 4.2, 1.5)   # the leader crawls
    queue = [0, 0]
    gaps = []
    for _ in range(400):  # 20 s
        snap = sim.snapshot()["cars"]
        own = {"s": snap[0]["s"], "lane": snap[0]["lane"], "v": snap[0]["v"], "off": snap[0]["off"], "age_ms": 0}
        others = [{"s": snap[1]["s"], "lane": snap[1]["lane"], "v": snap[1]["v"], "off": snap[1]["off"]}]
        queue.append(pilot.output(Context(now=sim.t, since_cross_s=None, laps=0, pos=own, geometry=GEO,
                                          others=others)))
        cu.setbot(0, queue.pop(0))
        cu.setbot(1, 4)  # about 1.5 m/s
        sim.step(0.05)
        if a.lane == b.lane:
            gaps.append((b.s - a.s) % sim.track.lanes[0].length)
    assert a.contacts_caused == 0 and not a.off and not b.off
    assert min(gaps) > 0.2 and a.v < 2.5  # held behind: never closer than a car length, at about its speed


def _planned(pace, leader=True):
    """Throttles the MPC plans along the straight before the first corner, with a leader 0.8 m ahead at
    our speed whose pace (EWMA against our reference profile) is `pace`; None = alone."""
    import numpy as np

    sim = make_sim(fuel_mode=False)
    pilot = MPCProfile(a_lat=10, risk=0.5, ramp_s=0)
    out = []
    for k, s_m in enumerate(np.arange(14.0, 17.0, 0.25)):
        if leader:
            pilot._pace[1] = pace
        others = [{"slot": 1, "s": sim.track.fraction(0, s_m + 0.8), "lane": 0, "v": 3.0, "off": False}] if leader else []
        pos = {"s": sim.track.fraction(0, s_m), "lane": 0, "v": 3.0, "off": False, "age_ms": 0}
        out.append(pilot.output(Context(now=1.0 + k * 0.05, since_cross_s=None, laps=0, pos=pos, geometry=GEO,
                                        others=others)))
    return out


def test_behind_a_leader_that_slows_for_the_corner_the_mpc_brakes_earlier():
    solo, behind = _planned(None, leader=False), _planned(0.4)
    assert sum(behind) < sum(solo) - 12  # anticipates: lifts off and brakes before its own braking point


def test_the_leader_is_predicted_to_brake_for_the_corner():
    pilot = MPCProfile(a_lat=10, risk=0.5, ramp_s=0)
    sim = make_sim(fuel_mode=False)
    pos = {"s": sim.track.fraction(0, 15.0), "lane": 0, "v": 3.0, "off": False, "age_ms": 0}
    pilot.output(Context(now=1.0, since_cross_s=None, laps=0, pos=pos, geometry=GEO))
    geo = pilot._geo
    pos_l, v_l = pilot._leader_track((0.5, 3.0, 1), 0, geo, 15.0 * geo["n"] / geo["length"] * geo["ds"], 40)
    assert v_l[-1] < 0.8 * 3.0 and v_l.min() < v_l[0]  # it slows for what is ahead of it


def test_auto_risk_is_unchanged_when_blocked_without_an_overtake_and_rises_with_one():
    sim = make_sim(fuel_mode=False)
    changer_f = GEO["changers"][0]
    free = (changer_f - 4.0 / GEO["length_m"][0]) % 1.0   # a changer 4 m ahead; else far from any
    far = 0.80 if min(abs(0.80 - c) for c in GEO["changers"]) > 0.1 else 0.1

    def risk(s, blocked, other_lane=None):
        p = MPCProfile(a_lat=10, ramp_s=0)  # risk auto
        others = [{"slot": 1, "s": (s + 1.0 / GEO["length_m"][0]) % 1.0, "lane": 0, "v": 1.0, "off": False}] if blocked else []
        if other_lane is not None:
            others.append({"slot": 2, "s": other_lane, "lane": 1, "v": 3.0, "off": False})
        p.output(Context(now=1.0, since_cross_s=None, laps=0, geometry=GEO, others=others,
                         pos={"s": s, "lane": 0, "v": 3.0, "off": False, "age_ms": 0}))
        return p.risk_now

    assert risk(far, True) == pytest.approx(risk(far, False))      # blocked, nowhere to pass: just follow
    assert risk(free, True) > risk(free, False) + 0.1              # a changer in reach, lane free: attack
    assert risk(free, True, other_lane=changer_f) < risk(free, True)  # the other lane is taken: no attack


def test_the_safe_gap_grows_with_position_uncertainty():
    pilot = MPCProfile(a_lat=10, risk=0.5, ramp_s=0)
    sim = make_sim(fuel_mode=False)
    pilot.output(Context(now=1.0, since_cross_s=None, laps=0, geometry=GEO,
                         pos={"s": 0.3, "lane": 0, "v": 3.0, "off": False, "age_ms": 0}))

    def extra(leader_conf, own_conf):
        ctx = Context(now=1.0, since_cross_s=None, laps=0, geometry=GEO,
                      pos={"s": 0.3, "lane": 0, "v": 3.0, "off": False, "age_ms": 0, **own_conf},
                      others=[{"slot": 1, "s": 0.3 + 1.0 / GEO["length_m"][0], "lane": 0, "v": 1.0, "off": False,
                               **leader_conf}])
        return pilot._leader(ctx, pilot._geo, 0, 0.3)[3]

    sure = extra({}, {})                                                # no conf: sure (the trusted-leader margin)
    assert abs(extra({"conf": 0.5}, {}) - sure - 0.2) < 1e-9            # unsure leader: +0.4 x 0.5
    assert abs(extra({"conf": 0.4}, {"conf": 0.5}) - sure - 0.44) < 1e-9  # and us as well
    ctx = Context(now=1.0, since_cross_s=None, laps=0, geometry=GEO,
                  pos={"s": 0.3, "lane": 0, "v": 3.0, "off": False, "age_ms": 0},
                  others=[{"slot": 1, "s": 0.3 + 1.0 / GEO["length_m"][0], "lane": 0, "v": 1.0, "off": False,
                           "conf": 0.1}])
    assert pilot._leader(ctx, pilot._geo, 0, 0.3) is None              # too doubtful: no phantom car ahead


def test_a_bot_stops_behind_a_stopped_car_and_restarts_when_it_goes():
    sim, cu = start()
    a, b = sim.cars[0], sim.cars[1]
    pilot = MPCProfile(a_lat=10, risk=1.0, ramp_s=0)   # a bold one: the stop rule does not care
    place(a, 0, 3.0, 3.0)
    place(b, 0, 5.5, 0.0)   # parked, 2.5 m ahead
    queue = [0, 0]

    def tick(b_throttle):
        snap = sim.snapshot()["cars"]
        own = {k: snap[0][k] for k in ("s", "lane", "v", "off")} | {"age_ms": 0}
        others = [{"slot": 1, **{k: snap[1][k] for k in ("s", "lane", "v", "off")}}]
        queue.append(pilot.output(Context(now=sim.t, since_cross_s=None, laps=0, pos=own, geometry=GEO,
                                          others=others)))
        cu.setbot(0, queue.pop(0))
        cu.setbot(1, b_throttle)
        sim.step(0.05)

    for _ in range(120):
        tick(0)
    gap = (b.s - a.s) % sim.track.lanes[0].length
    assert a.v < 0.1 and 0.2 < gap < 1.3 and a.contacts_caused == 0   # stopped short of it, not touching
    for _ in range(100):  # it drives off: we follow
        tick(8)
    assert a.v > 0.8 and a.s > 4.0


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


def test_the_mpc_throttle_is_steady_on_a_straight():
    """Capped at 6 on the long straight the output stays within a notch or two of 5, no jumping about; the
    rate limit and the change cost do that (a corner's braking stays immediate: see the other tests)."""
    sim = make_sim(fuel_mode=False)
    cu = make_cu(sim)
    cu.setbot(0, 0)
    pilot = MPCProfile(a_lat=10, f_max=1.5, cap=6)
    car, queue, rows = sim.cars[0], [0, 0], []
    for k in range(1200):
        c = sim.snapshot()["cars"][0]
        pos = {"s": c["s"], "lane": c["lane"], "v": c["v"], "off": c["off"], "age_ms": 0}
        value = pilot.output(Context(now=sim.t, since_cross_s=None, laps=c["laps"], pos=pos, geometry=GEO))
        queue.append(value)
        cu.setbot(0, queue.pop(0))
        sim.step(0.05)
        if k > 400 and 12.7 < car.s < 16.3:
            rows.append(value)
    assert len(rows) > 40
    steps = [abs(b - a) for a, b in zip(rows, rows[1:]) if abs(b - a) < 8]  # inside one pass of the straight
    assert max(steps) <= 2 and sum(steps) / len(steps) < 0.8
    assert max(rows) - min(rows) <= 3


def test_the_safe_gap_is_smaller_behind_a_car_that_drives_well():
    p = MPCProfile(a_lat=10, risk=0.5, ramp_s=0)
    me = {"s": 0.3, "lane": 0, "v": 3.0, "off": False, "age_ms": 0}
    ahead = {"slot": 1, "s": 0.3 + 1.0 / GEO["length_m"][0], "lane": 0, "v": 3.0, "off": False}

    def margin(now, others):
        p.output(Context(now=now, since_cross_s=None, laps=0, geometry=GEO, others=others, pos=me))
        return p._leader(Context(now=now, since_cross_s=None, laps=0, geometry=GEO, others=[ahead], pos=me),
                         p._geo, 0, me["s"])[3]

    trusted = margin(1.0, [ahead])
    margin(2.0, [dict(ahead, off=True)])  # it goes off
    assert margin(2.1, [ahead]) > trusted + 0.2  # just back on track: keep room
    assert margin(20.0, [ahead]) == pytest.approx(trusted)  # 10 s clean: trusted again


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


def test_the_mpc_slows_to_pass_a_wreck_in_the_other_lane_or_off_the_road():
    def throttle(**wreck):
        p = MPCProfile(a_lat=10, risk=0.5, ramp_s=0)
        me = {"s": 0.55, "lane": 0, "v": 2.0, "off": False, "age_ms": 0}  # on a straight
        others = [{"slot": 1, "s": 0.55 + 1.2 / GEO["length_m"][0], "lane": 1, "v": 0.0, "off": True, **wreck}] if wreck else []
        out = None
        for k in range(8):  # past the output rate limit
            out = p.output(Context(now=1.0 + 0.05 * k, since_cross_s=None, laps=0, geometry=GEO, others=others, pos=me))
        return out

    free = throttle()
    beside, thrown = throttle(blocks=[1]), throttle(blocks=[])
    assert beside < thrown < free  # careful, more so with it lying next to us
    assert throttle(blocks=None) <= beside  # where it lies not known (the real track): an accident zone


def test_the_mpc_brakes_when_already_over_a_corners_limit_instead_of_giving_up():
    def outs(f):
        p = MPCProfile(a_lat=10, risk=0.5, ramp_s=0)
        me = {"s": 0.55, "lane": 0, "v": 2.0, "off": False, "age_ms": 0}
        p.output(Context(now=0.0, since_cross_s=None, laps=0, geometry=GEO, pos=me))
        n = p._geo["n"]
        j = next(j for j in range(n // 12, n) if p._near_np[j] >= 0 and p._kd[0][j] > 1.5)  # in a tight corner
        p._f[(0, int(p._near_np[j]))] = f
        u, seen = (j / n - p._geo["finish"]) % 1.0, []
        for k in range(8):  # the car goes on at 2 m/s
            seen.append(p.output(Context(now=1.0 + 0.05 * k, since_cross_s=None, laps=0, geometry=GEO,
                                         pos={**me, "s": u + 2.0 * 0.05 * k / GEO["length_m"][0]})))
        return seen

    # learned very low there, 2 m/s is far over it: brakes, not "doomed, floor it" (the first ticks: later, the
    # fed position that ignores the throttle fools its motor estimate)
    assert max(outs(0.3)[:3]) <= 1 < max(outs(1.0)[:3])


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
