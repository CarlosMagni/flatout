"""Model-predictive pilot ("mpc") on the virtual CU: it learns, estimates the delay, stays capped,
falls back without positions, and never moves an off-track car."""

from __future__ import annotations

import pytest

from racelab_bots.mpc import MPCProfile
from racelab.bots.profiles import Context

from test_corners import FRESH, GEO, drive


def test_parameters_are_validated():
    for bad in ({"risk": 2}, {"horizon_s": 0.1}, {"samples": 4}, {"elite": 48}, {"iters": 0}, {"sigma": 0}):
        with pytest.raises(ValueError):
            MPCProfile(**bad)


def test_it_learns_the_track_without_leaving_it():
    p = MPCProfile(a_lat=10, f_max=1.5)
    times, offs, top = drive(p, 15)
    assert offs == 0 and top <= 12
    assert times[0] > 1.2 * min(times)  # careful first laps, then the corners' grip is learned
    assert p._f and all(f > 1.0 for f in p._f.values())


@pytest.mark.parametrize("delay_steps, expected", [(2, 0.1), (4, 0.2)])
def test_it_estimates_the_actuation_delay(delay_steps, expected):
    p = MPCProfile(a_lat=10)
    drive(p, 4, delay_steps=delay_steps)  # the throttle reaches the car delay_steps x 50 ms late
    assert abs(p.latency_est - expected) <= 0.05


def test_stale_positions_fall_back_and_off_track_is_zero():
    p = MPCProfile(start=8, ramp_s=0)
    assert p.output(Context(now=1.0, since_cross_s=None, laps=0, pos={**FRESH, "age_ms": 900}, geometry=GEO)) == 8
    assert p.source == "pace"
    assert p.output(Context(now=1.1, since_cross_s=None, laps=0, pos={**FRESH, "off": True}, geometry=GEO)) == 0
    assert p.source == "map"


def test_the_cap_is_respected():
    p = MPCProfile(a_lat=10, cap=6)
    _, _, top = drive(p, 3)
    assert top <= 6


def test_the_race_brain_lists_and_drives_with_the_mpc_pilot():
    from racelab_bots import brain
    from racelab.bots.profiles import profile_from_dict

    assert {m["name"]: m["available"] for m in brain.pilots_meta()}["mpc"] is True
    b = profile_from_dict({"kind": "brain", "pilot": "mpc"})
    value = b.output(Context(now=1.0, since_cross_s=None, laps=0, pos=FRESH, geometry=GEO))
    assert 0 <= value <= 15


def test_it_never_sends_a_throttle_that_does_not_move_the_car():
    """Under `min_move` (5) a real car does not drive: the plans, the rate limit and the launch ramp only use 0
    and 5..cap, and the motor model knows that 1-4 are a brake."""
    p = MPCProfile(a_lat=10)
    sent = []
    out = p.output
    p.output = lambda ctx: (sent.append(out(ctx)), sent[-1])[1]
    times, offs, _top = drive(p, 6)
    assert offs == 0 and len(times) == 6
    assert sent and not any(0 < u < 5 for u in sent) and 0 in sent and max(sent) >= 8
    assert p._model_g(1.0, 4, 0.3, 1.0) < 1.0 < p._model_g(1.0, 6, 0.3, 1.0)  # 4 slows a car at 1 m/s, 6 speeds it up


def test_an_off_at_a_speed_drivers_hold_there_teaches_nothing():
    """A node that loses its power reads as an off track. A corner's limit never goes under the speed the car's
    other drivers hold there lap after lap, and an "off" at such a speed is not recorded as a crash."""
    p = MPCProfile(a_lat=10)
    drive(p, 2)
    ref = p._ref((0, 0))
    n, fin = len(p._near), p._geo["finish"]
    u = (((p._spans[0].start + p._spans[0].stop) / 2 / n) - fin) % 1.0  # the middle of corner 0, from the finish line
    p.import_learned({**p.export_learned(), "held_at": [[u, round(0.9 * ref, 3)]]})
    f0 = p._f.get((0, 0), 1.0)
    for _ in range(6):
        p._crashed((0, 0), 0.6 * ref)  # six "crashes" at a crawl: power cuts
    assert (0, 0) not in p._crash and p._f.get((0, 0), 1.0) == f0
    p._crashed((0, 0), 1.3 * ref)  # a real one, well over what holds
    assert p._crash[(0, 0)] == pytest.approx(1.3 * ref) and p._lim((0, 0)) * ref >= 0.9 * ref - 1e-6
    held = p.export_learned()["held_at"]
    assert len(held) == 1 and held[0][1] == round(0.9 * ref, 3) and abs(held[0][0] - u) < 0.01
    q = MPCProfile(a_lat=10, car_data=False)  # the option off: the car's other drivers are not listened to
    drive(q, 1)
    q.import_learned({"held_at": [[u, round(0.9 * ref, 3)]]})
    assert not q._held
    q = MPCProfile(a_lat=10)  # a file a human's laps wrote before any bot drove the car: only held speeds
    drive(q, 1)
    q.import_learned({"held_at": [[u, round(0.9 * ref, 3)]]})
    assert q._held == {0: round(0.9 * ref, 3)}
