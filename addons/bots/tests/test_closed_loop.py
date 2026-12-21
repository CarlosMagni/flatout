"""The pilots on a model of a real car (tools/closed_loop.py): what the virtual CU does not have, and what the
first sessions on a real track showed the bots could not cope with."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from racelab_bots.mpc import REAL_CAR, MPCProfile
from racelab.bots.profiles import Context, pos_sigma

from test_corners import GEO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import closed_loop as C  # noqa: E402


def pilot(real: bool = True, **kw) -> MPCProfile:
    p = MPCProfile(a_lat=10, cap=15, **kw)
    p.real_car(real)
    return p


def test_a_real_car_is_driven_without_stopping_crawling_or_leaving_the_track():
    """Its motor brakes hard on a lift (to a stop), drives at k u + c, coasts when the throttle is only eased, needs
    more than min_move to start, and its position drifts on the straights. With the virtual CU's first-order motor
    in its head the pilot lifted and stood, crawled into the corners and never used the straights."""
    new = C.run(GEO, pilot(), laps=14, seed=1)
    old = C.run(GEO, pilot(real=False), laps=14, seed=1)
    a, b = new.summary(), old.summary()
    print("measured motor:", a, "\nfirst-order motor:", b)
    assert a["stops_per_lap"] == 0 and a["stalls_per_lap"] == 0 and a["offs_per_lap"] <= 0.15
    assert a["late_median_s"] < 0.95 * b["late_median_s"]  # and faster than with the wrong motor in its head
    assert max(new.laps[3:]) < 1.25 * a["late_median_s"]  # settled after three laps


def test_a_brake_level_changed_in_the_garage_is_noticed_within_a_few_lifts():
    """Not told (the settings unknown): the lift braking is re-estimated from each lift. Told: the model of that
    level is taken, or the one in hand scaled as a first guess; the old one is kept for when it comes back."""
    p = pilot()
    soft = {"b0": 1.3, "b1": 0.5}
    res = C.run(GEO, p, laps=16, seed=2, changes={6: (soft, None)})  # half the braking after lap 6, nobody says
    assert p._car["b0"] < 0.75 * REAL_CAR["b0"]  # it noticed
    late = sorted(res.laps[10:])
    assert max(res.laps[12:]) < 1.3 * late[len(late) // 2]  # and drives clean laps again
    q = pilot()
    ctx = lambda brake: Context(now=0.0, since_cross_s=None, laps=0, geometry=GEO, settings={"speed": 10, "brake": brake},  # noqa: E731
                                pos={"s": 0.3, "lane": 0, "v": 1.0, "off": False, "age_ms": 0})
    q.output(ctx(10))
    b10 = q._car["b0"]
    q._car["b0"] = b10 + 0.4  # learnt at this level
    q.output(ctx(2))
    assert q._car_key == "10/2" and q._car["b0"] < 0.85 * (b10 + 0.4)  # a softer brake: a first guess, scaled
    q.output(ctx(10))
    assert q._car_key == "10/10" and q._car["b0"] == pytest.approx(b10 + 0.4, abs=1e-3)  # back: what was learnt there
    doc = q.export_learned()
    assert set(doc["cars"]) >= {"10/10", "10/2"} and doc["car_key"] == "10/10"
    r = MPCProfile(a_lat=10)
    r.import_learned(doc)
    assert r._car is not None and r._car["b0"] == pytest.approx(b10 + 0.4, abs=1e-3)


def test_a_standing_car_does_not_teach_that_the_throttle_gives_no_speed():
    """Before it breaks away, and in the second between leaving the track and being told "off", a real car shows
    speed 0 under a driving throttle. Taken into the top-speed gain it halved it: more throttle everywhere, more offs."""
    p = pilot()
    at = lambda t, v: Context(now=t, since_cross_s=None, laps=0, geometry=GEO,  # noqa: E731
                              pos={"s": 0.3, "lane": 0, "v": v, "off": False, "age_ms": 0})
    p.output(at(0.0, 1.5))
    for k in range(1, 60):
        p._sent.append((0.05 * k - 0.02, 9.0))
        p._estimate(0.0, 0.05 * k, False)
    assert p.gain == pytest.approx(1.0)


def test_unsure_of_its_place_it_keeps_going_on_the_straight_and_brakes_where_the_corner_may_begin():
    """No stop on a long straight because the position is doubtful; and since 2026-12-21 (POS_AHEAD 0) plans use the
    most probable position: a doubtful place brakes no earlier than a sure one (the fusion was right nearly always)."""
    def first(conf, back_m):
        p = pilot()
        p.output(Context(now=0.0, since_cross_s=None, laps=0, geometry=GEO, pos={"s": 0.0, "lane": 0, "v": 1.0, "off": False, "age_ms": 0}))
        n, L = len(p._near), p._geo["length"]
        i = next(k for k in range(n) if p._near[k] < 0 and p._near[(k + 1) % n] >= 0 and all(p._near[(k - d) % n] < 0 for d in range(40)))
        s = ((i / n - p._geo["finish"]) % 1.0 - back_m / L) % 1.0  # back_m before a corner, on its straight
        out = [p.output(Context(now=1.0 + 0.05 * k, since_cross_s=None, laps=0, geometry=GEO,
                                pos={"s": s, "lane": 0, "v": 2.6, "off": False, "age_ms": 0, "conf": conf})) for k in range(4)]
        return out
    assert pos_sigma(0.3) == pytest.approx(1.05) and pos_sigma(None) == 0.0
    far = first(0.5, 1.9)
    assert min(far) >= 5  # 1.9 m before the corner, hardly knowing where: it drives on, it does not stop
    sure, unsure = first(1.0, 0.75), first(0.5, 0.75)
    assert sum(unsure) == sum(sure)  # POS_AHEAD 0 (2026-12-21): the most probable position, no earlier brake for doubt
