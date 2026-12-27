"""The "net" pilot: what it leaves to the MPC, what it may order, and that it sees what the network was taught on."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

from racelab.bots.profiles import Context
from racelab_bots import net
from racelab_bots.mpc import MPCProfile
from racelab_bots.net import NetProfile, envelope
from test_corners import GEO
from test_sheet import AUDI, SHEET

HERE = Path(__file__).resolve().parent


def pilot(kind=NetProfile, here=True, **kw):
    p = kind(a_lat=10, cap=kw.pop("cap", 15), ramp_s=0, risk=0.5, **kw)
    p.real_car(True)
    p.car_sections(SHEET)
    if kind is NetProfile and here:
        drive(p, 0.0, 0.3)
        p._net_length = p._geo["length"]  # (as if it had been trained on this track)
    return p


def drive(p, t, s, v=1.5, others=(), **pos):
    return p.output(Context(now=t, since_cross_s=None, laps=0, geometry=GEO, others=list(others),
                            pos={"s": s, "lane": 0, "v": v, "off": False, "age_ms": 50, "conf": 0.9, **pos}))


def test_the_shipped_network_fits_its_inputs():
    doc = json.loads(net.WEIGHTS.read_text())
    own = 5 + 4 + len(net.AHEAD) + 2 * len(net.SOON) + len(net.KEYS) + 1
    assert np.array(doc["layers"][0][0]).shape[1] == own + bool(doc["cap"]) + bool(doc.get("price")) + 3 * doc["memory"]
    assert len(doc["layers"][-1][1]) == 16 and doc["length_m"] > 1


def test_it_orders_only_what_drives_the_car_and_no_more_than_its_cap(monkeypatch):
    p = pilot(cap=9)
    wish = np.zeros(16)
    p._net = [(np.zeros((16, p._net[0][0].shape[1])), wish)]
    for best, sent in ((15, 9), (2, 0), (7, 7), (0, 0)):  # over the cap; under the lowest driving throttle (3)
        wish[:] = -np.abs(np.arange(16) - best)
        p._net_t = None
        got = drive(p, 1.0 + best, 0.3)
        assert got in (sent, 3) if best == 2 else got == sent


def test_other_tracks_and_a_car_without_a_sheet_are_the_mpc_pilots(monkeypatch):
    asked = []
    monkeypatch.setattr(MPCProfile, "_plan", lambda self, *a, **k: asked.append(1) or 5.0)
    p = pilot()
    asked.clear()
    drive(p, 1.0, 0.3)
    assert not asked  # a free road: the network
    drive(p, 1.1, 0.3, others=[{"slot": 1, "s": 0.3 + 1.0 / GEO["length_m"][0], "lane": 0, "v": 1.0, "off": False}])
    assert not asked  # nor does a car ahead take the throttle from it
    drive(pilot(here=False), 1.0, 0.3)
    assert len(asked) == 1  # another track than the one it was trained on
    p._net_motors = np.array([[2 * p._sheet[k], 3 * p._sheet[k]] for k in net.KEYS])
    drive(p, 1.3, 0.3)
    assert len(asked) == 2  # a motor unlike those it was trained on
    p = NetProfile(a_lat=10, ramp_s=0)
    drive(p, 0.0, 0.3)
    p._net_length = p._geo["length"]
    drive(p, 1.0, 0.3)
    assert len(asked) == 4  # no motor sheet at all


def test_from_the_envelope_the_brake_makes_every_turn():
    lim, ds = np.full((1, 100), 6.0), 0.05
    lim[0, 60:70] = 1.5
    v = envelope(lim, {"b0": 2.4, "b1": 1.7}, ds)[0]
    assert (v[60:70] == 1.5).all() and v[70] == 6.0 and (np.diff(v[20:60]) <= 0).all()
    x = v[40]
    for _ in range(20):
        x -= (2.4 + 1.7 * x) * ds / x
    assert 1.0 < x < 1.5  # (a little in hand: 90 % of the brake)


def test_the_pilot_sees_what_the_network_was_taught_on():
    torch = pytest.importorskip("torch")
    sys.path.insert(0, str(HERE.parent / "tools"))
    import train_net as T

    p, road = pilot(), T.Track(GEO)
    t = lambda x, d=torch.float32: torch.tensor([x], dtype=d)  # noqa: E731
    for k in range(60):
        now, s, known = 1 + 0.05 * k, (0.017 * k) % 1.0, k % 3 > 0
        drive(p, now, s, v=1.2 + 0.02 * k, lane_known=known, lane=k % 2 if known else 0)
        mine = p.features(p._geo, now)
        sent = [p._sent_at(now - 0.05 * (j + 1) + 1e-3) for j in range(4)]
        last = [p._sent_at(now - 0.05 * (2 * j + 1) + 1e-3) for j in range(4)]
        theirs = T.features(road, t(s * road.length), t(1.2 + 0.02 * k), t(0.9), t(k % 2 if known else 0, torch.long), t(known, torch.bool), t(sent),
                            t(last), t([p._car[q] for q in T.KEYS]), t(p.min_move), t(p._net_lim.tolist()), t(p._net_env.tolist()))[0].numpy()
        assert np.abs(mine - theirs).max() < 0.02


def test_the_training_runs():
    torch = pytest.importorskip("torch")
    sys.path.insert(0, str(HERE.parent / "tools"))
    import train_net as T

    torch.manual_seed(1)
    sheets = {"a": {"motor": AUDI}}
    doc = json.loads(T.dump(T.train(T.Track(GEO), sheets, iterations=1, lessons=2, cars=32), 5.0, sheets))
    assert np.isfinite(np.array(doc["layers"][0][0])).all()


def test_its_memory_goes_on_whoever_drives(monkeypatch, tmp_path):
    """Kept from before a crawl or a lead car, it told the network of a car that was braking a while ago as if it did now."""
    doc = json.loads(net.WEIGHTS.read_text())
    w, b = doc["layers"][0]
    own = len(w[0]) - 3 * doc["memory"]
    doc["layers"][0] = [[[*row[:own], *([0.0] * 9)] for row in w], b]  # the shipped one, with a memory of 3 it does not listen to
    doc["memory"] = 3
    (tmp_path / "net.json").write_text(json.dumps(doc))
    monkeypatch.setattr(net, "WEIGHTS", tmp_path / "net.json")
    p = pilot()
    for k in range(8):
        drive(p, 1 + 0.05 * k, 0.3, v=1.5)
    for k in range(8):  # its place in doubt: it crawls, slower and slower
        out = drive(p, 2 + 0.05 * k, 0.3, v=1.0 - 0.1 * k, conf=0.1)
    assert p._net_mem.shape == (3, 3) and np.allclose(p._net_mem[:, 0] * 3, [0.4, 0.6, 0.8], atol=0.11) and p._net_mem[0, 2] in (out / 15, p._sent[-2][1] / 15)


def test_a_trial_draws_the_laps_between_the_network_and_the_mpc_pilot(monkeypatch):
    planned = []
    monkeypatch.setattr(MPCProfile, "_plan", lambda self, *a, **k: planned.append(1) or 5.0)
    p, arms = pilot(trial=1), []
    for lap in range(8):
        planned.clear()
        p.output(Context(now=1.0 + lap, since_cross_s=None, laps=lap, geometry=GEO, others=[],
                         pos={"s": 0.3, "lane": 0, "v": 1.5, "off": False, "age_ms": 50, "conf": 0.9}))
        arms.append(p.arm)
        assert bool(planned) == (p.arm == "mpc") and p.rate_step == (MPCProfile if planned else NetProfile).rate_step
    assert sorted(arms[:4]) == sorted(arms[4:]) == ["mpc", "mpc", "net", "net"]
    assert pilot().arm is None
