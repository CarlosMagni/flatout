"""A pilot held back by traffic, stopped behind a car, or hit by one is not punished for it."""

from __future__ import annotations

from racelab_bots.mpc import MPCProfile
from racelab.bots.profiles import Context
from racelab_bots.corners import CONF0

from tests.test_contacts import place, start
from test_corners import GEO, at_corner, use_once


def run(sim, cu, pilot, seconds, *, leader=None, on_lap=None):
    """Slot 0 under `pilot` (positions of slot 1 as another car), slot 1 at a fixed throttle (None = parked)."""
    a, b = sim.cars[0], sim.cars[1]
    queue, last = [0, 0], a.laps
    for _ in range(int(seconds / 0.05)):
        snap = sim.snapshot()["cars"]
        own = {k: snap[0][k] for k in ("s", "lane", "v", "off")} | {"age_ms": 0}
        others = [{"slot": 1, **{k: snap[1][k] for k in ("s", "lane", "v", "off")}}] if not b.off else []
        queue.append(pilot.output(Context(now=sim.t, since_cross_s=None, laps=a.laps, pos=own, geometry=GEO,
                                          others=others, slot=0)))
        cu.setbot(0, queue.pop(0))
        cu.setbot(1, leader or 0)
        t0 = sim.t
        sim.step(0.05)
        if a.laps > last:
            last = a.laps
            if on_lap:
                on_lap(a.laps)


def test_following_a_slower_car_through_corners_does_not_lower_their_confidence():
    sim, cu = start()
    a, b = sim.cars[0], sim.cars[1]
    pilot = MPCProfile(a_lat=10, risk=0.5, ramp_s=0)
    place(a, 0, 0.5, 2.0)
    place(b, 0, 1.6, 1.5)
    run(sim, cu, pilot, 40, leader=4)   # a leader at about 1.5 m/s all the way round
    assert a.laps >= 1                                               # it went round, behind the leader
    assert min(pilot._conf.values(), default=CONF0) >= CONF0 - 1e-9  # nothing blamed on any corner


def test_a_lap_stopped_behind_a_parked_car_blames_no_corner():
    sim, cu = start()
    a, b = sim.cars[0], sim.cars[1]
    pilot = MPCProfile(a_lat=10, risk=0.5, ramp_s=0)
    place(a, 0, 0.5, 2.0)
    place(b, 0, 40.0, 0.0)
    b.off, b.off_left = True, 1e9           # nobody there: two laps to learn the track
    laps = []
    run(sim, cu, pilot, 60, on_lap=lambda n: (laps.append(sim.t), pilot.on_lap(len(laps), 6000 if len(laps) > 1 else 9000, False)))
    f, conf = dict(pilot._f), dict(pilot._conf)
    assert len(laps) >= 2
    # a car now parks 1 m ahead of ours; we wait 10 s behind it, then it is gone
    snap = sim.snapshot()["cars"][0]
    b.off, b.off_left = False, 0.0
    place(b, 0, a.s + 2.0, 0.0)
    run(sim, cu, pilot, 10)
    assert a.v < 0.2
    after_wait = dict(pilot._f)
    assert after_wait == f                                            # waiting moved no limit
    b.off, b.off_left = True, 1e9
    pilot.on_lap(99, min(pilot._clean) + 10_000, False)             # a lap 10 s slower: the wait
    assert pilot._f == f                                              # no corner's limit moved
    assert all(pilot._conf.get(k, CONF0) >= v - 1e-9 for k, v in conf.items())


def test_being_rammed_records_no_crash_speed():
    def crash(hit_before, hit_after):
        p = MPCProfile(a_lat=10)
        use_once(p)
        c = 0
        for k, hit in enumerate((hit_before, hit_after)):
            pos = at_corner(p, c, v=3.0, hit=hit) | ({"off": True} if k == 1 else {})
            p.output(Context(now=1.0 + k * 0.05, since_cross_s=None, laps=0, pos=pos, geometry=GEO))
        return dict(p._crash)

    assert crash(0, 0) != {}          # leaving the track by ourselves: the speed is recorded
    assert crash(0, 1) == {}          # another car had just hit us: not the corner's doing
