"""The car's calibration sheet (docs/calibration.md) in the predictive pilot: its motor is a fact, used and never relearnt;
and a lane nobody knows is driven as the tighter one."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from racelab_bots.brain import BrainProfile
from racelab_bots.mpc import MPCProfile, ORDER_S, REAL_CAR
from racelab.bots.profiles import MIN_MOVE, Context

from test_corners import GEO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import closed_loop as C  # noqa: E402

# the Audi's, measured on nine sessions of 2026-12-22
AUDI = {"k": 0.381, "c": 0.253, "tau_acc": 0.423, "tau_coast": 0.381, "b0": 2.388, "b1": 1.679, "drag": 0.357, "min_move": 3,
        "breakaway": 5, "latency_s": 0.05, "samples": 21442, "error_ms": 0.294, "date": "2026-12-22"}
SHEET = {"calibration": {"addon": "imu", "rev": 1, "data": {"schema": 1, "motor": AUDI}}}
LEARNT = {"motor": {"vmax": 3.1, "lat": 0.3, "sxy": 2.3, "sxx": 3.2}, "car_key": "?/?",
          "cars": {"?/?": {**REAL_CAR, "b0": 0.3, "gain": 0.74, "breakaway": 8}}}


def pilot(sections=None, **kw) -> MPCProfile:
    p = MPCProfile(**{"a_lat": 10, "cap": 15, **kw})
    p.real_car(True)
    p.import_learned({"held_at": [], **LEARNT})  # (the manager's order: what was learnt, then the garage's sections)
    p.car_sections(sections or {})
    return p


def facts(p: MPCProfile) -> tuple:
    return ({k: p._car[k] for k in REAL_CAR}, p.gain, p._lat, p._breakaway, p.min_move)


def test_the_sheets_motor_is_used_and_nothing_driven_or_saved_changes_it():
    want = ({k: AUDI[k] for k in REAL_CAR}, 1.0, 0.05 + ORDER_S, 5, 3)  # (from the decision, not from the order)
    p = pilot(SHEET, min_move=5)
    assert facts(p) == want  # not the learnt one, nor the saved min_move
    res = C.run(GEO, p, car=C.Car.of_sheet({**AUDI, "b0": 1.0, "k": 0.3}), laps=4, seed=1)  # a car that is not its sheet's
    assert facts(p) == want and 3 in res.sent and not {1, 2} & set(res.sent)
    assert not {"motor", "cars", "car_key"} & set(p.export_learned())
    p.reset()
    assert facts(p) == want
    p.import_learned(LEARNT)
    p._settings(Context(now=0, since_cross_s=None, laps=0, settings={"speed": 3, "brake": 2}))
    assert facts(p) == want


def test_it_plans_from_the_speed_the_car_has_now_not_from_the_one_it_was_told():
    """Told 40 ms late, a braking car is slower than told: planned from the old speed, it went back on the throttle late."""
    p, planned = pilot(SHEET), []
    p._plan, plan = lambda *a, **kw: (planned.append(a[3]), plan(*a, **kw))[1], p._plan
    at = lambda t, age: Context(now=t, since_cross_s=None, laps=3, geometry=GEO,  # noqa: E731
                                pos={"s": 0.3, "lane": 0, "v": 2.0, "off": False, "age_ms": age})
    p.output(at(0.0, 0))
    p._sent = [(0.0, 0.0)]  # braking since a second
    p.output(at(1.0, 40))
    assert planned[0] == 2.0 and planned[1] < 2.0 - 0.04 * (AUDI["b0"] + AUDI["b1"] * 1.8)


def test_without_a_sheet_or_with_half_of_one_the_pilot_is_as_before():
    p = pilot(SHEET)
    p.car_sections({})  # another car, without a sheet: the setting and the default motor are back
    assert p.min_move == 5 and p._car == REAL_CAR and p.motor_drift is None
    half = {"calibration": {"data": {"motor": {k: v for k, v in AUDI.items() if k != "b1"}}}}
    q = pilot(half)
    assert q._sheet is None and q._car["b0"] == 0.3 and "cars" in q.export_learned()


def test_the_saved_settings_keep_the_owners_min_move():
    b = BrainProfile(pilot="mpc", pilot_params={"min_move": 5})
    b.real_car(True)
    b.car_sections(SHEET)
    assert b._model.min_move == 3 and b.to_dict()["pilot_params"]["min_move"] == 5


@pytest.mark.parametrize("share", [1.0, 0.6])
def test_the_running_check_tells_a_car_that_does_not_get_its_drive(share):
    p = pilot(SHEET)
    C.run(GEO, p, car=C.Car.of_sheet(AUDI, share=share), laps=5, seed=2, fusion=C.Fusion(v_noise=0.03))
    assert p.motor_drift == pytest.approx(share, abs=0.12) and p.learned["motor_drift"] == p.motor_drift


def test_an_unknown_lane_is_driven_as_the_tighter_one_and_only_an_off_teaches_it():
    """`lane_known: false` came with lane 0, and was driven as lane 0: too fast where lane 1 is the inner one."""
    def speeds(lane: int, known: bool) -> list[float]:
        p, out = pilot(SHEET), []
        n, fin = 0, 0.0
        p.output(Context(now=0.0, since_cross_s=None, laps=0, geometry=GEO, pos={"s": 0.0, "lane": lane, "lane_known": known, "v": 1.0, "off": False, "age_ms": 0}))
        n, fin, L = len(p._near), p._geo["finish"], p._geo["length"]
        for span in p._spans:  # 2.6 m/s at throttle 6, 0.75 m before each corner: the throttles it sends
            s = ((span.start / n - fin) - 0.75 / L) % 1.0
            p._drop()
            p._sent = [(9.0 + 5 * span.start, 6.0)]
            out.append(sum(p.output(Context(now=10.0 + 5 * span.start + 0.05 * k, since_cross_s=None, laps=0, geometry=GEO,
                                            pos={"s": s, "lane": lane, "lane_known": known, "v": 2.6, "off": False, "age_ms": 0}))
                           for k in range(4)))
        return out
    a, b, unknown = speeds(0, True), speeds(1, True), speeds(0, False)
    assert all(u <= min(x, y) + 5 for x, y, u in zip(a, b, unknown)) and sum(unknown) <= min(sum(a), sum(b))
    p = pilot(SHEET)
    at = lambda t, s, known, off=False: Context(now=t, since_cross_s=None, laps=5, geometry=GEO,  # noqa: E731
                                                pos={"s": s % 1.0, "lane": 0, "lane_known": known, "v": 1.6, "off": off, "age_ms": 0, "why": "crash" if off else None})
    for k in range(200):
        p.output(at(0.05 * k, 0.004 * k, False))
    assert not p._f  # which lane's limit it held, nobody knows
    p.output(at(10.05, 0.8, False, off=True))
    (lane, corner), = p._crash  # ... but it left the slot in a corner that is known: the lane it was driven as pays, that one only
    tight = [min(v for v, c in zip(p._table(p._geo, ln), p._near) if c == corner) for ln in (0, 1)]
    assert p._f[lane, corner] < 1 and set(p._f) == {(lane, corner)} and tight[lane] <= tight[1 - lane]


def test_a_short_straight_is_used():
    """Two U turns 1.4 m apart: the throttle goes up and comes back down again, it is not held at what the turns take."""
    from racelab.assembler import build
    from racelab.track import normalize_geometry

    half = [{"piece": "curve-r1-60", "turn": "left"}] * 3
    geo = normalize_geometry(build([*[{"piece": "straight"}] * 4, *half, *[{"piece": "straight"}] * 4, *half])["geometry"])
    seen = []
    res = C.run(geo, pilot(SHEET), car=C.Car.of_sheet(AUDI), laps=8, seed=1, on_tick=lambda t, s, v, u, pos: seen.append(v))
    fast = sorted(seen[len(seen) // 3:])
    assert res.offs == 0 and fast[int(0.95 * len(fast))] > 2.1  # (1.9 when each notch had its price)


def test_an_off_at_a_speed_no_car_reaches_teaches_nothing():
    """Live 2026-12-22: an off at 12.5 m/s, a slip of the position, had slowed a corner by 17 %."""
    p = pilot(SHEET)
    p.output(Context(now=0.0, since_cross_s=None, laps=0, geometry=GEO, pos={"s": 0.0, "lane": 0, "v": 1.0, "off": False, "age_ms": 0}))
    p._crashed((0, 0), 12.5, sure=True)
    ref = p._ref
    p._ref = lambda key: 11.3  # a "corner" nearly straight on this lane: the 12.5 came from its limit, for a car told at 2.5
    p._crashed((0, 0), 2.5, sure=True)
    p._ref = ref
    assert not p._crash and not p._f
    p._crashed((0, 0), 1.6, sure=True)
    assert p._f[0, 0] < 1


def test_a_car_with_a_sensor_and_no_place_rolls_slowly_to_the_line_and_stops_after_it():
    """The tracking off or mute, the bots drove blind at throttle 8 for ever. A normal start has no place either, for 0.3 to
    2 s of driving, and a car put on the track minutes after the start still has to go."""
    def drive(p, t, crossed=None, pos=None, others=()):
        return p.output(Context(now=t, since_cross_s=None if crossed is None or t < crossed else t - crossed, laps=0, geometry=GEO, pos=pos, others=list(others)))
    p = pilot(SHEET)
    assert {drive(p, k / 20) for k in range(2000)} == {AUDI["breakaway"]} and p.why == "pilot.why.no_place"  # 100 s, never at the line
    assert drive(p, 100.5, 100.0) > 0  # just over it: the place is on its way
    assert drive(p, 101.5, 100.0) == 0 and p.why == "pilot.why.no_tracking"
    assert drive(p, 200.0, 100.0) == 0
    there = {"s": 0.3, "lane": 0, "v": 0.0, "off": False, "age_ms": 0, "conf": 0.9}
    assert drive(p, 201.0, 100.0, there) > 0 and p.why is None  # told again: it goes
    assert drive(p, 201.5, 100.0) > 0 and drive(p, 203.0, 100.0) == 0 and p.why == "pilot.why.no_tracking"  # the tracking dies in the race
    assert drive(p, 204.0, 100.0, others=[{**there, "slot": 1}]) == AUDI["breakaway"]  # it is back, another car is told: it rolls, to be found
    p.reset()  # (an E-STOP, a new session: that line was crossed before)
    assert drive(p, 210.0, 100.0) > 0
    b = BrainProfile(pilot="mpc")
    b.real_car(True)
    b.car_sections(SHEET)
    for t, crossed, said in ((0.0, None, "brain.intent.pace"), (9.0, 5.0, "brain.intent.stopped")):
        b.output(Context(now=t, since_cross_s=None if crossed is None else t - crossed, laps=0, geometry=GEO))
        assert b.status["intent_key"] == said
    assert b.status["intent_args"] == {"why": "pilot.why.no_tracking"} and b.status["pilot_why"] == "pilot.why.no_tracking"
    for q in (pilot(), pilot(SHEET, blind_stop=0)):  # nothing tracks this one; the setting off
        for k in range(200):
            drive(q, k / 20, 0.0)
        assert drive(q, 10.0, 0.0) == q.start > MIN_MOVE and q.why is None


def test_the_tracking_starts_again_and_the_bots_do_not_stand_for_good():
    """It forgot every car, and places none that stands: with no car driven by hand, all the bots waited for ever for a place."""
    p, there = pilot(SHEET), {"s": 0.3, "lane": 0, "v": 1.0, "off": False, "age_ms": 0, "conf": 0.9}
    sent = {}
    for k in range(1200):  # told for 1 s, then nothing; it crosses the line at 20 s
        t = k / 20
        sent[t] = p.output(Context(now=t, since_cross_s=None if t < 20 else t - 20, laps=0, geometry=GEO, pos=there if t < 1 else None))
    orders = lambda a, b: {u for t, u in sent.items() if a <= t < b}  # noqa: E731
    assert orders(2.1, 8.9) == {0}
    assert orders(9.1, 21.0) == {AUDI["breakaway"]}  # once more, as at a start: slowly, to the line at most ...
    assert orders(21.1, 60.0) == {0} and p.why == "pilot.why.no_tracking"  # ... where a tracking that runs would have placed it
    other = {**there, "slot": 1}
    assert p.output(Context(now=61.0, since_cross_s=41.0, laps=0, geometry=GEO, others=[other])) == AUDI["breakaway"]  # it does run


def test_a_lost_car_told_slower_than_every_corner_holds_gets_a_notch_more():
    def crawl(v, **kw):
        p = pilot(SHEET, ramp_s=0, **kw)
        told = lambda t: Context(now=t, since_cross_s=None, laps=1, geometry=GEO, pos={"s": 0.3, "lane": 0, "v": v, "off": False, "age_ms": 0, "conf": 0.1})  # noqa: E731
        p.output(told(0.0))
        return p.output(told(0.05)), p._safe()
    lowest, safe = AUDI["min_move"], crawl(1.0)[1]
    assert crawl(safe - 0.6, creep_more=1)[0] == lowest + 1 and crawl(safe - 0.6)[0] == lowest
    assert crawl(safe - 0.1, creep_more=1)[0] == lowest and crawl(safe + 0.1, creep_more=1)[0] == 0
    assert crawl(safe - 0.6, creep_more=1, cap=lowest)[0] == lowest
