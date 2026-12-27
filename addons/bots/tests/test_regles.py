"""What a person who races against the bots can count on (2026-12-26): it follows, waits, passes a wreck, doubts and starts again always the same way."""

from __future__ import annotations

import pytest

from racelab.bots.profiles import Context
from racelab.config import SafetyConfig
from racelab_bots.mpc import MPCProfile
from test_corners import GEO
from test_table import at_once, drive, pilot  # noqa: F401  (at_once: a fixture)

L = GEO["length_m"][0]


def other(gap_m, **kw):
    return [{"slot": 1, "s": (0.3 + gap_m / L) % 1.0, "lane": 0, "v": 1.5, "off": False, "conf": 0.93, **kw}]


def order(others=(), v=1.5, **pos):
    """What a new pilot sends after a second at that speed, that far behind."""
    p, u = pilot(), 0
    for k in range(20):
        u = drive(p, 1.0 + 0.05 * k, 0.3, v=v, others=others, **pos)
    return u


def test_a_car_that_drives_ahead_takes_the_throttle_only_once_the_room_to_brake_is_needed(monkeypatch):
    monkeypatch.setattr(MPCProfile, "_plan", lambda *a, **k: pytest.fail("no other pilot takes over"))
    free = order()
    assert free > 3 and order(other(3.0)) == free  # seen from 4 m, and no reason to lift yet
    assert 0 < order(other(0.9)) < free and order(other(0.9), v=2.5) == 0  # close: no more than holds its speed; faster than it: the brake


def test_it_keeps_more_room_behind_a_faster_car():
    """How far behind a car, at its speed, it goes no faster than it: that car may brake, or crash."""
    p = pilot()
    drive(p, 0.0, 0.3)
    k, c = p._sheet["k"], p._sheet["c"]

    def gap(v):
        p._sent = [(0.0, (v - c) / k)]
        return max(g / 50 for g in range(1, 200) if p._ahead(15.0, p._geo, 0, 6.0, v, 5.0, (g / 50, v, 1, 0.28), (), 0.0) <= (v - c) / k + 1e-6)

    assert gap(3.0) > gap(1.5) + 0.2 and gap(1.5) > 0.9


def test_a_wreck_is_waited_for_on_its_lane_passed_slowly_on_the_other_and_forgotten_once_behind():
    free, low = order(), order(other(0.5, lane=1, v=0.0, off=True))
    assert low == 3 and order(other(0.9, v=0.0, off=True)) == 0 and order(other(0.9, lane=0, lane_known=False, v=0.0, off=True)) == 0
    assert order(other(-0.4, v=0.0, off=True)) == order(other(5.0, lane=1, v=0.0, off=True)) == free


def test_a_doubtful_car_that_stands_is_passed_slowly_never_stopped_for():
    assert order(other(0.5, lane=1, v=0.0, off=True, conf=0.0, doubt=True)) == 3  # (off, on the other lane too: a hand may be reaching for it)
    assert order(other(0.6, v=0.0, conf=0.1, doubt=True)) == 3 and order(other(0.6, v=0.0, conf=0.1)) == order()  # (never believed: a phantom)


def stand(p, t, others=(), v=0.0, in_pit=False, **safety):
    """What it sends at rest, with those settings of [safety]."""
    return p.output(Context(now=t, since_cross_s=None, laps=0, geometry=GEO, others=list(others), in_pit=in_pit, safety=SafetyConfig(**safety),
                            pos={"s": 0.3, "lane": 0, "v": v, "off": False, "age_ms": 0, "conf": 0.9}))


def test_a_car_that_came_from_behind_as_it_stood_is_not_ahead_of_it():
    """Live 2026-12-26, 21:44: a car driven by hand came up behind a bot that stood for a wreck, was told 0.1 to 0.3 m ahead, and each waited 12 s for the other."""
    wreck = [{**other(0.8, v=0.0, off=True)[0], "slot": 3}]

    def waited(**safety):  # it stands for the wreck; the car comes from 1.5 m behind to touch it, and is told 0.25 m ahead
        p = pilot()
        assert all(stand(p, 1.0 + 0.05 * k, wreck + other(min(0.25, -1.5 + 0.06 * k), v=0.0 if k > 28 else 1.2), **safety) == 0 for k in range(40))
        return p

    p = waited()
    assert stand(p, 3.0, other(0.25, v=0.0)) > 0  # the wreck is gone: it leaves
    assert stand(pilot(), 1.0, other(0.25, v=0.0)) == 0  # (a car that was not behind it: it waits)
    assert stand(p, 3.05, other(0.7, v=0.0)) == stand(p, 3.1, other(0.5, v=0.0)) == 0  # told further on: really ahead
    assert stand(waited(wreck_s=0), 3.0, other(0.25, v=0.0), wreck_s=0) == 0  # never without the memory of wrecks, which it may hide


def test_a_car_that_came_from_behind_on_the_other_lane_has_driven_past_and_is_not_hidden():
    """A hand-driven car that passes beside a bot that stands and stops just ahead, in the narrow stretch: hidden, the bot left into it."""
    p = pilot()
    for k in range(40):
        stand(p, 1.0 + 0.05 * k, other(min(0.25, -1.5 + 0.06 * k), lane=1, v=0.0 if k > 28 else 1.2))
    ctx = Context(now=3.0, since_cross_s=None, laps=0, geometry=GEO, others=other(0.25, lane=1, v=0.0), in_pit=False, safety=SafetyConfig(),
                  pos={"s": 0.3, "lane": 0, "v": 0.0, "off": False, "age_ms": 0, "conf": 0.9})
    assert p._not_past(ctx) == ctx.others


def test_it_lets_go_when_it_is_stuck_says_so_until_it_rolls_and_never_in_the_pits():
    p, out, why = pilot(), [], []
    for k in range(60):  # three seconds of lights: the manager tells it at every tick that its next throttle is a start
        stand(p, 1.0 + 0.05 * k)
        p.relaunch()
    for k in range(140):
        out.append(stand(p, 4.0 + 0.05 * k, v=0.02 * (k % 2)))
        why.append(p.why == "pilot.why.stalled_switch")
    assert 0 not in out[:40] and out[39] == max(out) == 10 and set(out[42:78]) == {0}  # it pushed for 2 s, the last half at the top; a hand has 2 s
    assert 0 not in out[82:118] and set(out[124:138]) == {0} and not any(why[:40]) and all(why[42:])  # and again, the message does not blink
    stand(p, 12.0, v=1.0)
    assert p.why is None
    for how in ({"in_pit": True}, {"stuck_s": 0}):  # a stop to refuel is no stall; as before
        q = pilot()
        assert all(stand(q, 1.0 + 0.05 * k, **how) > 0 and q.why is None for k in range(100)), how


def test_a_start_is_reckoned_by_its_motor_and_a_car_that_is_held_is_seen_to_be_wherever_it_stands():
    """Told standing for its first 0.15 s, a car that starts is faster than told: forgetting that cost 1 off in 100 laps (simulated, 24 sessions of the BMW)."""
    for place in range(0, 100, 7):
        p, said = pilot(), None
        for k in range(60):
            u = p.output(Context(now=1.0 + 0.05 * k, since_cross_s=None, laps=0, geometry=GEO, pos={"s": place / 100, "lane": 0, "v": 0.0, "off": False, "age_ms": 0, "conf": 0.9}))
            if k == 9 and p._kick_t == 1.0:
                assert p._own[2] > 0.3  # half a second of throttle: by its motor it drives
            said = said or (0.05 * k if p.why else None)
        assert said is not None and said < 2.2 and p._own[2] == 0.0, place  # held: it stands, and says so 2 s after it began to push
