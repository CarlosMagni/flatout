"""The "table" pilot: what its table orders, what it leaves to the MPC, and that it does not swallow a noisy speed whole."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

from racelab.bots.profiles import Context
from racelab_bots import table
from racelab_bots.mpc import MPCProfile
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
    p = pilot()
    drive(p, 0.0, 0.3)
    act, inside = p._gas, corners(p)
    entry = inside & ~np.roll(inside, 1)
    assert entry.any() and (act[:, entry, SPEEDS - 1] == 0).all()  # 5.5 m/s into a corner: on the brake
    assert (act[:, :, 0] >= p.min_move).all()  # standing: it goes
    straight = ~inside & ~np.roll(inside, -40) & ~np.roll(inside, -20)  # nothing to brake for within 2 m
    assert straight.any() and (act[:, straight, 20] >= 12).all()  # 1 m/s there: on it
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


def test_a_corner_it_left_is_taken_more_slowly():
    p = pilot()
    drive(p, 0.0, 0.3)
    before, inside = p._gas.astype(int), corners(p)
    c = int(p._near_np[np.flatnonzero(inside)[0]])
    p._f[(0, c)], p._conf[(0, c)] = 0.7, 1.0
    drive(p, 0.1, 0.3)
    there = p._near_np == c
    assert p._gas.astype(int)[0, there].sum() < before[0, there].sum() and (p._gas[1, there] == before[1, there]).all()


def test_a_car_ahead_a_lost_place_and_a_car_without_a_sheet_are_the_mpc_pilots(monkeypatch):
    asked = []
    monkeypatch.setattr(MPCProfile, "_plan", lambda self, *a, **k: asked.append(1) or 5.0)
    p = pilot()
    drive(p, 1.0, 0.3)
    assert not asked
    drive(p, 1.1, 0.3, others=[{"slot": 1, "s": 0.3 + 1.0 / GEO["length_m"][0], "lane": 0, "v": 1.0, "off": False}])
    assert len(asked) == 1
    p = TableProfile(a_lat=10, ramp_s=0)
    p.real_car(True)
    drive(p, 1.0, 0.3)
    assert len(asked) == 2


def test_a_car_off_on_the_other_side_of_the_track_leaves_it_the_throttle(monkeypatch):
    """Any car off, anywhere on the track, gave the throttle to the MPC pilot: 12 % of the table's laps on 2026-12-23."""
    asked = []
    monkeypatch.setattr(MPCProfile, "_plan", lambda self, *a, **k: asked.append(1) or 5.0)
    length = GEO["length_m"][0]
    off = lambda gap: [{"slot": 1, "s": (0.3 + gap / length) % 1.0, "lane": 1, "v": 0.0, "off": True, "conf": 0.9}]  # noqa: E731
    p, old, bare = pilot(), pilot(far_off=0), TableProfile(a_lat=10, ramp_s=0)
    bare.real_car(True)  # (no sheet: no table, and nothing to work out a braking distance from)
    for k, (v, gap, table_drives) in enumerate(((3.0, length / 2, True), (3.0, 5.5, True), (3.0, 3.0, False), (1.0, 3.5, True), (3.0, -0.5, False), (3.0, -1.5, True))):
        for q, mine in ((p, table_drives), (old, False), (bare, False)):
            asked.clear()
            drive(q, 1.0 + k, 0.3, v=v, others=off(gap))
            assert bool(asked) != mine and not q._warned, (v, gap)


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
        r = [C.run(GEO, pilot(kind), car=C.Car.of_sheet(pilot()._sheet, leave=True), laps=8, seed=seed).summary() for seed in (1, 2)]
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
