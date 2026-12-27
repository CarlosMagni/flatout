"""The bots extension's side of racelab/tests/test_contacts.py."""

from __future__ import annotations
import pytest
from racelab_bots.mpc import MPCProfile
from racelab.bots.profiles import Context
from test_corners import GEO
from tests.test_sim import make_cu, make_sim
from tests.test_contacts import start, place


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


def test_a_car_just_put_back_or_whose_lane_is_not_known_is_followed_and_stopped_for():
    """Live 2026-12-22, 13 contacts of 18: the car ahead was told at 0.25 (the fusion's most for a car just put back, its
    place right) or less, under the 0.3 the pilot asks of its own place, so it did not exist. And a lane not known reads 0."""
    from racelab.bots.profiles import blocked_by_stopped_car

    p = MPCProfile(a_lat=10, risk=0.5, ramp_s=0)
    me = {"s": 0.3, "lane": 1, "v": 3.0, "off": False, "age_ms": 0}
    p.output(Context(now=1.0, since_cross_s=None, laps=0, geometry=GEO, pos=me))

    def seen(own=None, **other):
        o = {"slot": 1, "s": 0.3 + 0.8 / GEO["length_m"][0], "lane": 1, "v": 0.0, "off": False, **other}
        ctx = Context(now=1.0, since_cross_s=None, laps=0, geometry=GEO, pos={**me, **(own or {})}, others=[o])
        return p._leader(ctx, p._geo, 1, 0.3) is not None, blocked_by_stopped_car(ctx)

    assert seen(conf=0.25) == (True, True) and seen(conf=0.1) == (False, False)  # (0.1: nobody knows where it is)
    assert seen(lane=0) == (False, False)  # the other lane, known
    assert seen(lane=0, lane_known=False) == (True, True) and seen({"lane": 0, "lane_known": False}) == (True, True)


def test_a_car_that_does_not_know_its_place_does_not_run_into_the_one_ahead():
    p = MPCProfile(a_lat=10, risk=0.5, ramp_s=0)

    def drive(gap_m, v, conf):
        p.output(Context(now=1.0, since_cross_s=None, laps=0, geometry=GEO, pos={"s": 0.3, "lane": 0, "v": 1.0, "off": False, "age_ms": 0}))
        p._last_out = 5
        return p.output(Context(now=1.05, since_cross_s=None, laps=0, geometry=GEO, others=[{"slot": 1, "s": 0.3 + gap_m / GEO["length_m"][0], "lane": 0, "v": v, "off": False}],
                                pos={"s": 0.3, "lane": 0, "v": 1.0, "off": False, "age_ms": 0, "conf": conf}))

    assert drive(0.5, 0.5, 0.25) == 0
    assert drive(3.0, 0.5, 0.25) > 0 and drive(0.5, 1.2, 0.25) > 0  # far, or running away: it goes on looking for its place
    assert drive(0.5, 0.5, 0.05) > 0  # it could be anywhere: no reason to stop for a car that may be elsewhere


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


def test_a_real_car_keeps_room_for_the_error_of_the_gap_it_is_told():
    """With 0.16 m, 90 of 570 real situations, driven on for 3 s in simulation, ended in a contact; 77 with 0.28 (2026-12-22, mostly)."""
    def margin(real, **kw):
        p = MPCProfile(a_lat=10, risk=0.5, ramp_s=0, **kw)
        p.real_car(real)
        ctx = Context(now=99.0, since_cross_s=None, laps=0, geometry=GEO, pos={"s": 0.3, "lane": 0, "v": 2.0, "off": False, "age_ms": 0},
                      others=[{"slot": 1, "s": 0.35, "lane": 0, "v": 2.0, "off": False}])
        p.output(ctx)
        return p._leader(ctx, p._geo, 0, 0.3)[3]
    assert margin(True) == pytest.approx(0.28) and margin(False) == margin(True, follow_trust=0.6) == pytest.approx(0.16)


def test_no_bot_stands_beside_a_wreck_it_has_passed():
    """Live 2026-12-26, 21:54: 6.8 s at 0, half a metre after a wreck, asked to pass it slower than the lowest throttle drives."""
    lap, fin = GEO["length_m"][0], GEO.get("finish") or 0.0

    def slow_road(gap_m):
        """Is the bot in it, and how slow is it."""
        p = MPCProfile(a_lat=10, risk=0.5, ramp_s=0)
        others = [{"slot": 1, "s": (0.3 + gap_m / lap) % 1.0, "lane": 1, "v": 0.0, "off": True}]
        ctx = Context(now=1.0, since_cross_s=None, laps=0, geometry=GEO, others=others, pos={"s": 0.3, "lane": 0, "v": 0.0, "off": False, "age_ms": 0})
        p.output(ctx)
        (start, long, v), lowest = p._wrecks(ctx, p._geo, 0)[0], min(float(p._dyn(1.0, 5, float(k), 5.0)) for k in p._kd[0])
        return ((0.3 + fin) % 1.0 * lap - start) % lap < long, v > 0.9 * lowest

    assert slow_road(0.5)[0] and slow_road(-0.2)[0] and not slow_road(-0.5)[0]
    assert all(slow_road(gap)[1] for gap in range(int(lap)))  # never less than what 5 drives at


def test_nor_does_the_mpc_pilot_beside_a_car_that_may_stand_there():
    """Asked for 1 m/s where its lowest throttle drives at 1.8, a standing car had better stay (as by a wreck, before)."""
    lap = GEO["length_m"][0]
    for gap_m in (0.6, 0.2, -0.5):
        p = MPCProfile(a_lat=10, risk=0.5, ramp_s=0)
        p.real_car(True)
        others = [{"slot": 1, "s": (0.3 + gap_m / lap) % 1.0, "lane": 0, "v": 0.0, "off": True, "conf": 0.0, "doubt": True}]
        out = [p.output(Context(now=1.0 + 0.05 * k, since_cross_s=None, laps=0, geometry=GEO, others=others, pos={"s": 0.3, "lane": 0, "v": 0.0, "off": False, "age_ms": 0}))
               for k in range(20)]
        assert min(out[5:]) >= 5, gap_m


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
    assert beside < thrown <= free  # careful, more so with it lying next to us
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
