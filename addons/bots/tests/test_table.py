"""The "table" pilot: what its table orders, what it leaves to the MPC, and that it does not swallow a noisy speed whole."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

from racelab.bots.profiles import Context, curvature, moving
from racelab_bots import table
from racelab_bots.brain import BrainProfile
from racelab_bots.mpc import CUT_END_M, CUT_V, MPCProfile
from racelab_bots.table import SPEEDS, TableProfile
from test_corners import GEO
from test_sheet import SHEET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import closed_loop as C  # noqa: E402


@pytest.fixture(autouse=True)
def at_once(monkeypatch):
    monkeypatch.setattr(table, "WAIT", True)
    monkeypatch.setattr(table, "_made", {})


def pilot(kind=TableProfile, **kw):
    p = kind(**{"a_lat": 10, "cap": 15, "ramp_s": 0, "risk": 0.5, **kw})
    p.real_car(True)
    p.car_sections(SHEET)
    return p


def drive(p, t, s, v=1.5, others=(), **pos):
    return p.output(Context(now=t, since_cross_s=None, laps=0, geometry=GEO, others=list(others),
                            pos={"s": s, "lane": 0, "v": v, "off": False, "age_ms": 0, "conf": 0.9, **pos}))


def corners(p):
    """Per lane, the places of the road that lie in a real corner."""
    return np.abs(np.array(p._geo["kappa"])) > table.CORNER_K


def test_it_brakes_for_a_corner_and_not_on_a_straight():
    p = pilot(rear_care=0)
    drive(p, 0.0, 0.3)
    act, inside = p._gas, corners(p)
    entry = inside & ~np.roll(inside, 1)
    assert entry.any() and (act[:, entry, SPEEDS - 1] == 0).all()  # 5.5 m/s into a corner: on the brake
    assert (act[:, :, 0] >= p.min_move).all()  # standing: it goes
    straight = ~inside & ~np.roll(inside, -40) & ~np.roll(inside, -20)  # nothing to brake for within 2 m
    gives = (p._sheet["k"] * act[:, straight, 20] + p._sheet["c"] - 1.0) / p._sheet["tau_acc"]
    assert straight.any() and (gives >= 0.95 * table.PUSH_MAX).all()  # 1 m/s there: all the push the wheels have, and no more throttle than that takes
    assert set(np.unique(act)) <= {0, *range(int(p._sheet["min_move"]), 16)}  # only what drives the car


def test_it_is_as_careful_as_it_is_told_and_keeps_to_its_cap():
    push = {}
    for risk in (0.0, 1.0):
        p = pilot(risk=risk)
        drive(p, 0.0, 0.3)
        push[risk] = p._gas.astype(int).sum()
    assert push[0.0] < push[1.0]
    p = pilot(cap=9)
    drive(p, 0.0, 0.3)
    assert p._gas.max() == 9


def test_its_own_boldness_is_the_free_roads_and_leaves_the_mpc_pilot_its_own():
    """`risk` at 1 made the table bold, and with it the MPC pilot that drives behind a car: an off cost it 3 m there instead of 16."""
    near, made = [{"slot": 1, "s": 0.3 + 1.0 / GEO["length_m"][0], "lane": 0, "v": 1.0, "off": False}], {}
    for name, how in (("auto", {}), ("bold", {"bold": 1.0}), ("risk 0.5", {"risk": 0.5}), ("risk 1", {"risk": 1.0})):
        p = pilot(**{"risk": "auto", **how})
        drive(p, 0.0, 0.3)
        gas = p._gas.astype(int)
        drive(p, 0.1, 0.3, others=near)
        made[name] = gas, p.risk_now
    assert (made["auto"][0] == made["risk 0.5"][0]).all()  # as before
    assert (made["bold"][0] == made["risk 1"][0]).all() and made["bold"][0].sum() > made["auto"][0].sum()
    assert made["bold"][1] == made["auto"][1] < made["risk 1"][1] == 1
    with pytest.raises(ValueError):
        TableProfile(bold=2)


def test_bold_elsewhere_it_takes_the_corners_that_this_car_often_leaves_about_as_before():
    """Boldness 100 also put the BMW 0.14 m/s faster into its hairpin, where it is lost most, to gain 0.01 s there (planned, 2026-12-27)."""
    def made(**kw):
        p = pilot(risk="auto", **kw)
        drive(p, 0.0, 0.3)
        return p
    calm, bold = made(), made(bold=1.0)
    g, inside = bold._geo, corners(bold)
    starts = np.flatnonzero(inside & ~np.roll(inside, 1))
    m = (starts[4] / g["n"] - g["finish"]) % 1 * g["length"]
    care = json.loads(json.dumps({round(m + 0.1, 2): 3}))  # (as settings.json hands it back: its keys are texts)
    kept = made(bold=1.0, care_at=care)
    there = np.arange(g["n"]) - starts[4]
    entry, out = (there >= 0) & (there < 4), ~inside & (there > 0) & (there < starts[5] - starts[4])
    others = inside & ((there < 0) | (there >= starts[5] - starts[4]))
    speeds = [[v[w & (v > 0)].mean() for w in (entry, others)] for v in (along(p, 0) for p in (calm, bold, kept))]
    (slow, slow_else), (fast, _), (v, v_else) = speeds
    assert fast > slow + 0.2 and v < slow + 0.1 and v_else > slow_else + 0.15
    assert kept._gas[0, out, 32:52].mean() < bold._gas[0, out, 32:52].mean()  # (1.6 to 2.6 m/s) less throttle out of it too
    # no difference with the slider at 50, nor where no corner begins within 0.3 m of there (another track)
    assert (made(care_at=care)._gas == calm._gas).all() and (made(bold=1.0, care_at={m + 1.0: 3})._gas == bold._gas).all()
    assert (made(bold=1.0, care_at={m + g["length"]: 3})._gas == bold._gas).all()  # (a place past the end of a shorter lap is no corner of its)
    # saved only where it is used: a RaceLab from before it refuses the whole pilot for a setting it does not know
    said = [BrainProfile(pilot="table", pilot_params=x).to_dict()["pilot_params"] for x in ({}, {"care_at": {}}, {"care_at": care})]
    assert [x.get("care_at") for x in said] == [None, None, care] and "care_at" not in said[1]
    for bad in ({"5.5": 0.5}, {"5.5": 11}, {"5.5": None}, {"5.5": math.nan}, {"x": 2}, {"nan": 2}, [5.5], None):
        with pytest.raises(ValueError):
            TableProfile(care_at=bad)


def test_a_corner_it_left_is_taken_more_slowly():
    p = pilot()
    drive(p, 0.0, 0.3)
    before, inside = p._gas.astype(int), corners(p)
    c = int(p._near_np[np.flatnonzero(inside)[0]])
    p._f[(0, c)], p._conf[(0, c)] = 0.7, 1.0
    drive(p, 0.1, 0.3)
    there = p._near_np == c
    assert p._gas.astype(int)[0, there].sum() < before[0, there].sum() and (p._gas[1, there] == before[1, there]).all()


def test_the_mpc_pilot_drives_only_a_car_without_a_sheet(monkeypatch):
    """A car ahead, or one that went off, anywhere, gave it the throttle: on the laps of the table it drove 42 to 54 % of the time (2026-12-26)."""
    asked = []
    monkeypatch.setattr(MPCProfile, "_plan", lambda self, *a, **k: asked.append(1) or 5.0)
    p, old, bare = pilot(), pilot(far_off=0), TableProfile(a_lat=10, ramp_s=0)
    bare.real_car(True)  # (no sheet: no table, and nothing to work out a braking distance from)
    for k, (gap, lane, v, off) in enumerate(((1.0, 0, 1.0, False), (0.6, 0, 0.0, False), (9.0, 1, 0.0, True), (0.5, 1, 0.0, True), (-0.2, 1, 0.0, True))):
        for q, mpc in ((p, False), (old, True), (bare, True)):  # (far_off 0: as before)
            asked.clear()
            drive(q, 1.0 + k, 0.3, others=[{"slot": 1, "s": (0.3 + gap / GEO["length_m"][0]) % 1.0, "lane": lane, "v": v, "off": off, "conf": 0.9}])
            assert (bool(asked) == mpc or gap == 0.6) and not q._warned, (gap, off)  # (0.6 m behind one that stands: the stop rule)


def test_until_its_table_is_made_the_mpc_pilot_drives(monkeypatch):
    monkeypatch.setattr(table, "WAIT", False)
    held, asked = [], []
    monkeypatch.setattr(TableProfile, "_make", lambda self, *a: held.append(a))  # (never done)
    monkeypatch.setattr(MPCProfile, "_plan", lambda self, *a, **k: asked.append(1) or 5.0)
    p = pilot()
    for k in range(3):
        drive(p, 0.1 * k, 0.3)
    p._gas_job.join() if hasattr(p._gas_job, "join") else None
    assert len(asked) == 3 and len(held) == 1  # asked for once


def test_a_speed_that_jumps_moves_its_own_reckoning_little():
    p = pilot()
    t, s = 0.0, 0.05
    drive(p, t, s, v=2.0)
    length = p._geo["length"]
    for k in range(1, 9):
        t += 0.05
        s += 2.0 * 0.05 / length
        drive(p, t, s, v=2.0)
    calm = p._own[2]
    drive(p, t + 0.05, s + 0.1 / length, v=3.0)
    assert abs(p._own[2] - calm) < 0.35  # 1 m/s told, a third of it believed at most
    drive(p, t + 0.1, (s + 0.5) % 1.0, v=1.0)  # put down half a lap away: believed at once
    assert abs(p._own[1] - ((s + 0.5) % 1.0) * length) < 0.1 and p._own[2] == 1.0


def test_it_goes_round_sooner_than_the_mpc_pilot():
    laps = {}
    for kind in (MPCProfile, TableProfile):
        how = {"rear_care": 0} if kind is TableProfile else {}  # (a simulated car whose rear never goes)
        r = [C.run(GEO, pilot(kind, **how), car=C.Car.of_sheet(pilot()._sheet, leave=True), laps=8, seed=seed).summary() for seed in (1, 2)]
        laps[kind] = np.mean([x["late_median_s"] for x in r])
    assert laps[TableProfile] < laps[MPCProfile]  # (0.3 s less before it squeezed the trigger: a car that slides loses more)


def test_unsure_of_its_place_it_is_ready_for_the_road_ahead():
    """After a hole of the sensor the car is lost for a moment: full throttle there put the Audi off (2026-12-23)."""
    def orders(conf):
        out = []
        for k in range(120):
            p = pilot()
            out.append(drive(p, 0.0, k / 120, v=2.5, conf=conf))
        return np.array(out)
    sure, lost = orders(1.0), orders(0.3)
    assert (lost <= sure).all() and lost.sum() < 0.95 * sure.sum()


def test_it_does_not_brake_to_land_on_the_end_of_a_lane():
    """2026-12-26: a 0 to 3 just before the lane that ends in 20 of 24 passes of the Audi, 1 m/s where the MPC pilot drove 1.8."""
    p = pilot()
    drive(p, 0.0, 0.3)
    g, n, bent = p._geo, p._geo["n"], np.abs(np.array(p._geo["lanes"])).max(0) > 1e-3
    end = next(j for j in range(n) if not any(bent[(j + d) % n] for d in range(-14, 15)))  # 0.7 m of straight on each side
    a = table.solve(g, ((end / n + 1e-6, 1, 0),), p._sheet, 15, 8.0, 0.16, 0.12, np.ones((2, n)))
    before = [(end - d) % n for d in range(1, 11)]  # two lanes of one straight road, and one road after it
    assert (a[1, before] == a[0, before]).all() and a[1, before][:, 20:49].min() >= 5  # (1 to 2.4 m/s)


def test_it_does_not_floor_it_while_the_car_still_turns():
    p = pilot()
    drive(p, 0.0, 0.3)
    out = corners(p)
    for _ in range(int(table.EXIT_M / p._geo["ds"])):
        out |= np.roll(out, 1)
    assert p._gas[:, out].max() <= table.EXIT_MAX < p._gas.max()


def test_a_crash_told_late_is_put_on_the_corner_it_left_not_on_the_one_its_place_rolled_to():
    p = pilot(MPCProfile)
    drive(p, 0.0, 0.3)
    g, near = p._geo, p._near
    left = near[int(((0.3 + g["finish"]) % 1) * g["n"])]
    first = next(s / 200 for s in range(60, 260) if (c := near[int(((s / 200 + g["finish"]) % 1) * g["n"])]) >= 0 and c != left)
    corner = near[int(((first + g["finish"]) % 1) * g["n"])]
    beyond = next(s / 200 for s in range(int(first * 200), 460) if near[int(((s / 200 + g["finish"]) % 1) * g["n"])] not in (corner, -1) and near[int(((s / 200 + g["finish"]) % 1) * g["n"])] >= 0)
    for k in range(30):
        drive(p, 1 + k * 0.05, first % 1, v=1.6)
    for k in range(20):  # silent: its place rolls on, into the next corner
        drive(p, 2.55 + k * 0.05, beyond % 1, v=1.0)
    p.output(Context(now=3.6, since_cross_s=None, laps=0, geometry=GEO, others=[],
                     pos={"s": beyond % 1, "lane": 0, "v": 0.9, "off": True, "why": "crash", "age_ms": 0, "conf": 0.9}))
    assert {c for _, c in p._ncrash} == {corner}


def held_sheet(p, grip, **corners_):
    """The sheet with what drivers held: `grip` m/s² of sideways force, all along every corner of both lanes."""
    g, inside, held = p._geo, corners(p), []
    for lane in (0, 1):
        for j in np.flatnonzero(inside & ~np.roll(inside, 1)):
            span = [i % g["n"] for i in range(j, j + g["n"])]
            span = span[:next(k for k, i in enumerate(span) if not inside[i])]
            v = [round(min(5.0, float(np.sqrt(grip / abs(g["lanes"][lane][i])))), 3) for i in span]
            held.append({"lane": lane, "from_m": round((j / g["n"] - g["finish"]) % 1 * g["length"], 3), "v": v})
    data = {**SHEET["calibration"]["data"], "corners": {"length_m": g["length"], "held": held, **corners_}}
    return {"calibration": {**SHEET["calibration"], "data": data}}


def along(p, lane):
    """The speed at each place (0: jumped over) of a car that follows the table, no noise and no delay."""
    g, s, v, out = p._geo, 0.0, 1.0, np.zeros(p._geo["n"])
    for k in range(1200):
        j = int(((s / g["length"] + g["finish"]) % 1) * g["n"]) % g["n"]
        out[j] = v if k > 300 else 0.0
        p._sent = [(-9.0, float(p._gas[lane, j, round(v / table.DV)]))]
        s, v = p._go(g, lane, s, v, 0.0, table.DT)
    return out


def test_it_takes_the_corners_as_its_drivers_held_them_and_never_faster():
    p = pilot()
    drive(p, 0.0, 0.3)
    sheet, inside = held_sheet(p, 9.0), corners(p)
    entry = inside & ~np.roll(inside, 1) | np.roll(inside, -1) & ~inside
    enters = {}
    for as_held in (0.0, 0.5, 1.0):
        q = pilot(as_held=as_held)
        q.car_sections(sheet)
        drive(q, 0.0, 0.3)
        v = np.array([along(q, lane) for lane in (0, 1)])
        enters[as_held] = v[:, entry][v[:, entry] > 0].mean()
        if as_held == 0:
            assert (q._gas == p._gas).all()  # as before, to the notch
        else:
            top = np.sqrt(9.0 / np.maximum(np.abs(np.array(q._geo["lanes"])), 0.3))
            assert (v[:, inside] <= top[:, inside] + 0.05).all()
    assert enters[0.0] + 0.05 < enters[0.5] < enters[1.0] - 0.05
    # its place is not sure to 0.1 m: the bound of a corner starts that much before it, and falls that much sooner in it
    first = int(np.flatnonzero(inside & ~np.roll(inside, 1))[0])
    near, exact = (table.bound(p._geo, q._sheet_held, np.ones((2, p._geo["n"])), m)[0] for m in (0.1, 0.0))
    assert np.isnan(exact[first - 1]) and near[first - 2] == exact[first] and (near[inside] <= exact[inside]).all()


def test_where_nobody_knows_what_was_held_it_drives_as_before():
    p = pilot()
    drive(p, 0.0, 0.3)
    for sheet in (SHEET, held_sheet(p, 9.0, length_m=p._geo["length"] + 1), held_sheet(p, 9.0, held=[])):  # no part, another track, no corner
        q = pilot(as_held=1)
        q.car_sections(sheet)
        drive(q, 0.0, 0.3)
        assert (q._gas == p._gas).all()
    sheet = held_sheet(p, 9.0)
    sheet["calibration"]["data"]["corners"]["held"] = [h for h in sheet["calibration"]["data"]["corners"]["held"] if h["lane"] == 0]
    q = pilot(as_held=1)
    q.car_sections(sheet)
    drive(q, 0.0, 0.3)
    far = ~corners(q) & ~np.roll(corners(q), 1)
    assert (q._gas[1][far] <= p._gas[1][far]).all() and not (q._gas[0] == p._gas[0]).all()


def test_a_corner_it_left_is_held_to_less_than_its_drivers_and_the_setting_is_raised_live():
    p = pilot()
    drive(p, 0.0, 0.3)
    assert BrainProfile(pilot="table").to_dict()["pilot_params"]["as_held"] == 1.0  # (chosen anew in its panel: as the car's drivers)
    brain = BrainProfile(pilot="table", pilot_params={"cap": 15, "ramp_s": 0, "risk": 0.5, "as_held": 0})
    m = brain._model
    m.real_car(True)
    brain.car_sections(held_sheet(p, 9.0))
    drive(m, 0.0, 0.3)
    before = m._gas
    assert brain.set_params({"as_held": 1}) == {"as_held": 1.0} and brain.to_dict()["pilot_params"]["as_held"] == 1.0
    drive(m, 0.1, 0.3)
    assert not (m._gas == before).all()
    c = int(m._near_np[np.flatnonzero(corners(m))[0]])
    there, free = m._near_np == c, along(m, 0)
    m._f[(0, c)], m._conf[(0, c)] = 0.8, 1.0
    drive(m, 0.2, 0.3)
    slower = along(m, 0)
    assert slower[there & corners(m)].max() < 0.9 * free[there & corners(m)].max()
    for bad in (2, -0.1, True, "auto"):
        with pytest.raises(ValueError):
            brain.set_params({"as_held": bad})
    with pytest.raises(ValueError):
        BrainProfile(pilot="mpc").set_params({"as_held": 1})
    with pytest.raises(ValueError):
        TableProfile(as_held=2)


def test_its_own_reckoning_never_gains_speed_faster_than_real_wheels_do():
    p = pilot()
    drive(p, 0.0, 0.3)
    p._sent = [(-1.0, 15.0)]
    _, v = p._go(p._geo, 0, 5.0, 0.5, 0.0, 0.5)
    assert v <= 0.5 + 4.0 * 0.5 + 1e-6  # (its sheet alone says 3.4 m/s)


def test_its_table_never_brakes_a_slow_car_on_a_changer_nor_on_the_cut_after_it():
    zeros = []
    for care in (0, 1):
        p = pilot(cut_care=care)
        drive(p, 0.0, 0.3)
        g = p._geo
        dead = [int(c * g["n"] + m / g["ds"]) % g["n"] for c in GEO["changers"] for m in np.arange(0, CUT_END_M, g["ds"])]
        zeros.append(((p._gas[:, dead, :int(CUT_V / table.DV)] == 0).sum(), (p._gas == 0).sum()))
    assert zeros[0][0] > 0 and zeros[1][0] == 0  # ... there
    assert zeros[1][1] > 0.8 * zeros[0][1]  # and it still brakes for its corners


@pytest.mark.parametrize("kind", (TableProfile, MPCProfile))
def test_a_slow_car_is_not_sent_a_zero_that_reaches_it_on_a_changer_or_on_the_cut_after_it(kind, monkeypatch):
    """Whoever wants to brake: the table, the MPC pilot, or the table by a doubtful place."""
    monkeypatch.setattr(kind, "_plan", lambda self, *a, **k: 0.0)

    def order(after_m, v, ahead_m=None, sent=4.0, **kw):
        p = pilot(kind, **kw)
        at = lambda m: (GEO["changers"][0] - GEO["finish"] + m / curvature(GEO)["length"]) % 1.0  # noqa: E731
        p._sent = [(-1.0, sent)]
        here = after_m - v * p._lat  # about where the car is now for the order to reach it `after_m` past the changer
        others = [] if ahead_m is None else [{"slot": 3, "s": at(here + ahead_m), "v": 0.0, "lane": 0, "off": False, "age_ms": 0, "conf": 1.0}]
        return drive(p, 0.0, at(here), v=v, others=others)

    low = moving(1, pilot(kind).min_move, rising=True)
    assert order(0.1, 1.4) == order(0.6, 1.4) == low
    assert order(-0.3, 1.4) == order(1.0, 1.4) == 0  # before it, and once past the cut: it may brake
    assert order(0.4, 2.2) == 0  # fast enough to roll over it ...
    assert order(0.4, 2.2, sent=0.0) == low  # ... but not after the braking that is already on its way
    assert order(0.4, 1.4, ahead_m=0.6) == order(0.4, 1.4, ahead_m=1.5) == 0 and order(0.4, 1.4, ahead_m=2.5) == low  # not into the car ahead
    assert order(0.4, 1.4, cut_care=0) == 0  # as before


def test_it_pushes_less_out_of_a_corner_where_the_rear_goes():
    got = []
    for care in (0, 1):
        p = pilot(rear_care=care)
        drive(p, 0.0, 0.3)
        inside = corners(p)
        out = np.zeros_like(inside)
        for k in range(1, int(0.8 / p._geo["ds"])):
            out |= np.roll(inside, k)
        out &= ~inside
        fast = slice(int(1.6 / table.DV), int(2.6 / table.DV))
        got.append((p._gas[:, out, fast].mean(), p._gas[:, ~(out | inside), fast].mean()))
    assert got[1][0] < got[0][0] - 1  # just out of the corner
    assert got[1][1] > got[0][1] - 1  # not on the straights


def test_a_corner_that_always_held_is_entered_faster_but_not_driven_over_the_force_that_throws_the_car_out():
    entry, most = {}, {}
    for f in (1.0, 1.2):
        p = pilot()
        drive(p, 0.0, 0.3)
        p._f, p._conf = ({(lane, c): x for lane in (0, 1) for c in range(len(p._spans))} for x in (f, 1.0))
        drive(p, 0.1, 0.3)
        inside, v = corners(p), np.array([along(p, lane) for lane in (0, 1)])
        entry[f] = v[:, inside & ~np.roll(inside, 1) | np.roll(inside, -1) & ~inside].max()
        most[f] = (v ** 2 * np.abs(np.array(p._geo["lanes"])))[:, inside].max()
    assert entry[1.2] > entry[1.0] + 0.05
    assert most[1.2] < 1.25 * most[1.0]  # (1.44 times that force when the learnt share counted in there too)
