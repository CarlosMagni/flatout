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
    assert sent and not any(0 < u < 5 for u in sent) and max(sent) >= 8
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
    f0, held0 = p._f.get((0, 0), 1.0), p._held_v((0, 0))
    assert 0.7 * ref <= held0 <= 0.9 * ref + 1e-9  # taken for the wide lane's, scaled for the tight one
    for _ in range(6):
        p._crashed((0, 0), 0.4 * ref)  # six "crashes" at a crawl: power cuts
    assert (0, 0) not in p._crash and p._f.get((0, 0), 1.0) == f0 and p._held_v((0, 0)) == held0
    p._crashed((0, 0), 1.3 * ref)  # a real one, well over what holds
    assert p._crash[(0, 0)] == pytest.approx(1.3 * ref) and p._lim((0, 0)) * ref >= held0 - 1e-6
    q2 = MPCProfile(a_lat=10)  # ... off again and again at a real speed under the held one: this car may not hold it
    drive(q2, 1)
    q2.import_learned({"held_at": [[u, round(0.9 * ref, 3)]]})
    h = q2._held_v((0, 0))
    for _ in range(3):
        q2._crashed((0, 0), 0.95 * h)
    assert (0, 0) not in q2._crash  # a few: power cuts, pushes, a car put back (live 2026-12-21)
    q2._crashed((0, 0), 0.95 * h)  # the 4th: the floor yields for this session only
    assert q2._crash[(0, 0)] == pytest.approx(0.95 * h) and q2._lim((0, 0)) * ref < 0.9 * h
    assert q2._held_v((0, 0)) == h  # the humans' speed itself is never rewritten
    assert q2.export_learned()["held_at"][0][1] == round(0.9 * ref, 3)  # nor saved lower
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


def test_a_switch_piece_is_never_crawled_over_and_a_stall_on_it_is_not_a_crash():
    """Switch pieces (lane changers, narrowings, pit entries) have a dead spot: a car that crawls onto one coasts
    to a stop there, powerless. The plan carries at least `switch_speed` over them (braking before is fine), and an
    "off" at a crawl on one is a stall to push, not a crash that costs the corner its grip."""
    import copy

    geo = copy.deepcopy(GEO)
    p = MPCProfile(a_lat=10, switch_speed=1.0)
    at = lambda s, v, off=False, t=0.0: Context(now=t, since_cross_s=None, laps=0, geometry=geo,  # noqa: E731
                                                 pos={"s": s, "lane": 0, "v": v, "off": off, "age_ms": 0})
    p.output(at(0.0, 1.0))
    n, fin = len(p._near), p._geo["finish"]
    i = next(k for k in range(n) if p._near[k] >= 0 and p._near[(k + 12) % n] >= 0)  # well inside a corner
    u = (i + 6) / n
    geo["changers"] = [u]  # a changer in the middle of that corner
    s = (u - fin - 0.3 / p._geo["length"]) % 1.0  # 0.3 m before it, rolling at a crawl
    outs = []
    for k in range(8):
        outs.append(p.output(at(s, 0.4, t=1.0 + 0.05 * k)))
    assert max(outs) >= 5  # it adds throttle to get over, though the corner alone would let it coast
    q = MPCProfile(a_lat=10, switch_speed=0.0)
    q.output(at(0.0, 1.0))
    key = (0, p._near[(i + 6) % n])
    f0 = p._f.get(key, 1.0)
    on = (u - fin) % 1.0
    p.output(at(on, 0.5, t=3.0))
    p.output(at(on, 0.3, off=True, t=3.1))  # gone silent on the switch at a crawl
    assert p.why == "pilot.why.stalled_switch" and key not in p._crash and p._f.get(key, 1.0) == f0
    p.output(at(on, 0.3, t=9.0))  # pushed: it goes on
    assert p.why is None


def test_alone_on_the_road_the_throttle_is_a_hand_on_a_trigger_not_a_relay():
    """Seen on the real track: 8.6 throttle changes a second, 3.6 of them jumps of 4 notches or more (0 5 0 5 0 9 ...).
    Alone, a plan holds each throttle a moment and every move costs: a few moves a second, squeezed on, and the
    throttle only drops under the moving one after the plan has wanted it for LIFT_S (braking for a corner apart)."""
    p = MPCProfile(a_lat=10, f_max=1.5)
    sent = []
    out = p.output
    p.output = lambda ctx: (sent.append(out(ctx)), sent[-1])[1]
    times, offs, _top = drive(p, 12)
    moves = [abs(b - a) for a, b in zip(sent, sent[1:])]
    seconds = 0.05 * len(sent)
    print(f"{sum(m > 0 for m in moves) / seconds:.2f} moves/s, {sum(m >= 4 for m in moves) / seconds:.2f} of 4+ notches, laps {times[-3:]}")
    assert offs == 0 and min(times) < 0.75 * times[0]  # and it still learns the track and goes fast
    assert sum(m > 0 for m in moves) / seconds < 3.0
    ups = [b - a for a, b in zip(sent, sent[1:]) if b > a and a >= 5]
    assert max(ups) <= 3  # squeezed on: never more than the rate limit in one decision once rolling


def test_a_crash_is_learnt_at_the_speed_of_the_moment_it_left_and_only_shakes_the_pilot_if_it_was_one():
    """An off is told a second late (the node went silent), with the position standing still at speed 0: the crash
    speed is the one it had while still rolling. A stall or a power cut is no crash: no fear from it."""
    p = MPCProfile(a_lat=10)
    at = lambda s, v, off=False, t=0.0: Context(now=t, since_cross_s=None, laps=0, geometry=GEO,  # noqa: E731
                                                 pos={"s": s, "lane": 0, "v": v, "off": off, "age_ms": 0})
    p.output(at(0.0, 1.0))
    n, fin = len(p._near), p._geo["finish"]
    i = next(k for k in range(n) if p._near[k] >= 0 and p._near[(k + 6) % n] >= 0)
    c, s = p._near[(i + 3) % n], ((i + 3) / n - fin) % 1.0
    for k in range(4):
        p.output(at(s, 2.6, t=1.0 + 0.1 * k))  # through the corner at 2.6 m/s ...
    for k in range(10):
        p.output(at(s, 0.0, t=1.4 + 0.1 * k))  # ... then nothing: it stands (silent), not yet "off"
    assert p._crash_t is None
    p.output(at(s, 0.0, off=True, t=2.5))
    assert p._crash[(0, c)] == pytest.approx(2.6) and p._crash_t is not None  # that was a crash: careful for a moment
    q = MPCProfile(a_lat=10)
    q.output(at(0.0, 1.0))
    q.output(at(s, 0.2, t=1.0))
    q.output(at(s, 0.0, off=True, t=1.1))  # gone at a crawl (speed under what any corner holds): no crash
    assert not q._crash and q._crash_t is None


def test_what_was_learnt_before_crashes_could_be_told_is_not_believed():
    """Files saved when a jolt read as a crash and a real crash read as speed 0: limits, crashes and the global
    factor are dropped; what the car's other drivers held is kept."""
    p = MPCProfile(a_lat=10)
    drive(p, 1)
    doc = p.export_learned()
    assert doc["v"] == 2
    old = {k: v for k, v in doc.items() if k != "v"}
    old.update(gf=0.75, corners=[{"lane": 0, "c": 0, "f": 0.5, "conf": 0.0, "crash": 1.0, "n": 6, "t": 0}],
               held_at=[[0.5, 1.2]])
    q = MPCProfile(a_lat=10)
    drive(q, 1)
    q.import_learned(old)
    assert not q._crash and q._gf == 1.0 and q._f.get((0, 0), 1.0) >= 1.0
    assert q.export_learned()["held_at"] == [] or q._held  # the held speeds are kept (where they fall in a corner)
    q.import_learned({**doc, "gf": 0.9})  # the current version is believed
    assert q._gf == pytest.approx(0.9)


def test_a_standing_car_that_does_not_break_away_gets_more_throttle_and_the_start_is_remembered():
    """Live 2026-12-21: min_move (5) kept a rolling car going but did not start a standing one."""
    from racelab.bots.profiles import Context
    from racelab_bots.mpc import MPCProfile
    p = MPCProfile()
    p._instant, p._last_out = False, 5
    t, v, outs = 0.0, 0.0, []
    for _ in range(20):  # the car breaks away only at 7
        t += 0.075
        out = p._breakaway_kick(Context(now=t, since_cross_s=1, laps=1, pos={"s": 0.1, "lane": 0, "v": v}), 5, 5)
        outs.append(out)
        p._last_out = out
        if out >= 7:
            v = 0.6
    assert max(outs) == 7 and outs.index(7) <= 10  # +1 notch every 0.2 s after 0.25 s
    assert p._breakaway > 5  # the next start begins higher
    p._kick_t = None
    first = p._breakaway_kick(Context(now=t + 1, since_cross_s=1, laps=1, pos={"s": 0.1, "lane": 0, "v": 0.0}), 5, 5)
    assert first == p._breakaway
