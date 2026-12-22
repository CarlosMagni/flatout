"""tools/motor_fit.py on a made-up car: the fit gives back the motor the throttles were driven through."""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import motor_fit as M  # noqa: E402

CAR = dict(k=0.38, c=0.25, tau_acc=0.42, tau_coast=0.6, b0=2.4, b1=1.7, drag=0.35)


def session(name: str, seed: int, share: float = 1.0, seconds: float = 200.0) -> dict:
    """What `windows` gives of a car that got `share` of its drive, its throttles sent 0.05 s before they act."""
    rng = np.random.default_rng(seed)
    T = np.cumsum(rng.uniform(0.1, 0.6, int(seconds / 0.35)))
    V = rng.choice([0, 0, 3, 4, 5, 7, 9, 12], len(T)).astype(float)
    t = np.arange(1.0, T[-1] - 1, M.HOP)
    kap = np.where(np.sin(t) > 0.5, 3.0, 0.0)
    u = V[np.maximum(np.searchsorted(T, t + M.HOP / 2 - 0.05, side="right") - 1, 0)]
    p, v = [CAR["k"] * share, CAR["c"] * share, *(CAR[k] for k in M.KEYS[2:])], np.empty(len(t))
    v[0] = 1.0
    for i in range(1, len(t)):
        v[i] = M.step(p, 3, v[i - 1], u[i - 1], kap[i - 1], M.HOP)
    i = np.arange(0, len(t) - 40, 2)
    n = round(max(M.AHEAD) / M.HOP)
    seen = v + rng.normal(0, 0.05, len(v))
    return {"v0": v[i], "v1": np.stack([seen[i + round(a / M.HOP)] for a in M.AHEAD], 1), "t": t[i], "stint": np.ones(len(i), int),
            "kap": kap[i[:, None] + np.arange(n)], "tx": (T, V), "name": name}


def test_the_fit_gives_the_motor_back_and_a_badly_seated_car_is_told_apart():
    W = [session("a", 1), session("b", 2)]
    p, lat = M.fit(W, 3)
    assert lat == pytest.approx(0.05)
    for u in (3, 5, 8, 12):
        assert p["k"] * u + p["c"] == pytest.approx(CAR["k"] * u + CAR["c"], abs=0.12)
    for v in (0.5, 2.0):
        assert p["b0"] + p["b1"] * v == pytest.approx(CAR["b0"] + CAR["b1"] * v, rel=0.08)
    assert M.errors(p, 3, W, lat)["rms"] < 0.08
    assert M.lowest_driving(W, lat)[0] == 3
    shares = {s["session"]: s["share"] for s in M.stints([*W, session("weak", 3, share=0.6)], p, 3, lat)}
    assert shares["a"] == pytest.approx(1.0, abs=0.06) and shares["weak"] == pytest.approx(0.6, abs=0.06)
