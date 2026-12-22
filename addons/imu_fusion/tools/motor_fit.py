"""A car's motor, measured from recorded sessions a bot drove: the `motor` part of its calibration sheet (docs/calibration.md).

The speeds RaceLab published are not used (some sessions' were late or wrong). The real speed is rebuilt from the raw IMU:
- the forward acceleration, the chip's reading at rest on the track taken off (its mount: never learnt here);
- in a turn the speed is |yaw rate| x the radius of the lane driven (lateral accel / yaw rate² tells which lane);
- between two turns recognised on the map, the car covered the straight's known length;
- least squares over each run of samples without a hole gives the speed that fits all three (`speeds`).
Then the model is driven by the throttles really sent, from the real speed at one instant, and its parameters are those
that best give the real speed 0.25 and 0.5 s later (`fit`). `error_ms` is measured on sessions left out of the fit.

    python motor_fit.py --car Audi --track geometry.json SESSION_BASE... [--params imu_fusion.json] [--json OUT]
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import car_physics as CP  # noqa: E402  (puts the add-on's sources on the path)
from replay_eval import _clock_offset  # noqa: E402

from imu_fusion.calibrate import write  # noqa: E402
from racelab import calibration  # noqa: E402
from racelab.bots.profiles import curvature  # noqa: E402

KEYS = ("k", "c", "tau_acc", "tau_coast", "b0", "b1", "drag")
START = (0.2, 0.8, 0.45, 1.5, 2.5, 1.3, 0.35)
LOW = (0.02, -1.0, 0.1, 0.1, 0.0, 0.0, 0.0)
HIGH = (0.8, 4.0, 3.0, 6.0, 9.0, 6.0, 2.0)
HOP = 0.025  # s, integration step
GRID = 0.04  # s, the speed is solved at this step
LANE_SPLIT = 0.275  # m: a turn driven on a radius read under this is the inner lane (the two read 0.21 and 0.33)
AHEAD = (0.25, 0.5)  # s, where the prediction is compared
HANDLED = 1.5  # m/s²: the accelerometer off by more than this against the turns and the map: the car is in a hand
WEAK = 0.8  # a stint (from one put-back to the next) that gets under this share of the drive: a bad contact, not the motor
MIN_WINDOWS, MIN_LIFTS = 600, 100  # fewer 0.05 s instants than this (driving, braking): no sheet


# ------------------------------------------------------------------------------------------------ reading
def read(base: str, car: str, params: dict) -> dict | None:
    """One session of `car` driven by a bot: IMU rows (time on the host clock, ax, ay, wz) and the throttles sent."""
    slot = None
    for ln in CP.lines(Path(base + "-state.jsonl")):
        slot = next((c["slot"] for c in json.loads(ln)["cars"] if c.get("car") == car), None)
        break
    node = next((int(n) for n, s in params["node_slots"].items() if s == slot), None)
    if node is None:
        return None
    tx = [(e["t"], e["data"]["value"]) for e in (json.loads(ln) for ln in CP.lines(Path(base + "-events.jsonl")) if '"bot_tx"' in ln)
          if e["data"]["slot"] == slot]
    rows = []
    for ln in CP.lines(Path(base + "-radio.txt")):
        i = ln.find(f"'I,{node},")
        if i < 0:
            continue
        try:
            v = [int(x) for x in ln[i + 3: ln.rfind("'")].split(",")]
            rows.append([float(ln[ln.find("[") + 1: ln.find(",", ln.find("["))])] + v)
        except ValueError:
            continue
    r = np.array([x for x in rows if len(x) == 10], float)
    if len(tx) < 20 or len(r) < 500:
        return None
    r = r[np.argsort(r[:, 0], kind="stable")]
    rx, tn = r[:, 0], r[:, 3] / 1e6
    t, i0 = np.empty(len(r)), 0
    for i in list(np.flatnonzero((np.diff(tn) < 0) | (np.diff(tn) > 2.0)) + 1) + [len(r)]:  # one clock offset per boot
        t[i0:i] = tn[i0:i] + (_clock_offset(rx[i0:i], rx[i0:i] - tn[i0:i], 20.0)(rx[i0:i]) if i - i0 > 1 else rx[i0] - tn[i0]) - 0.002
        i0 = i
    sg = np.array(params.get("axis_signs", {}).get(str(node), [1] * 6), float)
    rest = np.array(params.get("mounts", {}).get(str(node), [0, 0, 1.0]), float)
    a = r[:, 4:7] * sg[:3] / 8192 * CP.G - (rest if np.linalg.norm(rest) > 2 else rest * CP.G)
    g = np.radians(r[:, 7:10] * sg[3:] / 65.5)
    M = CP.rotation_to_z(rest / np.linalg.norm(rest))
    al, gl = a @ M.T, g @ M.T
    quiet = np.abs(gl[:, 2]) < 0.15
    o = np.argsort(t, kind="stable")
    return {"name": Path(base).name, "t": t[o], "ax": al[o, 0], "ay": al[o, 1],
            "wz": gl[o, 2] - (np.median(gl[quiet, 2]) if quiet.sum() > 50 else 0.0),
            "roll": np.abs(gl[o, :2] - (np.median(gl[quiet, :2], axis=0) if quiet.sum() > 50 else 0.0)).max(axis=1),
            "tx": (np.array([x[0] for x in tx]), np.array([float(x[1]) for x in tx]))}


# ------------------------------------------------------------------------------------------------ the map's turns
def turns(geometry: dict) -> list[dict]:
    """The turns of the map in driving order: signed angle (rad), where half of it is done (m along the centre line),
    how far the middle of the next one is, the straight in between (m)."""
    g = curvature(geometry)
    k, ds, n = np.array(g["kappa"]), g["ds"], g["n"]
    s = np.where(np.abs(k) > 1.2, np.sign(k), 0)
    i0 = next(i for i in range(n) if s[i] and not s[i - 1])
    k, s = np.roll(k, -i0), np.roll(s, -i0)
    b = np.r_[0, np.flatnonzero(np.diff(s)) + 1, n]
    out = []
    for i, j in zip(b, b[1:]):
        if s[i]:
            i, j = max(0, i - 3), min(n, j + 3)  # (the curvature is smoothed over 0.1 m: the turn's edges)
            th = np.cumsum(k[i:j]) * ds
            out.append({"angle": float(th[-1]), "mid": (i + float(np.interp(abs(th[-1]) / 2, np.abs(th), np.arange(j - i)))) * ds})
    for x, y in zip(out, out[1:] + out[:1]):
        x["next"] = (y["mid"] - x["mid"]) % g["length"]
        x["straight"] = x["next"] - (abs(x["angle"]) + abs(y["angle"])) / 2 * (CP.R_IN + CP.R_OUT) / 2
    return out


# ------------------------------------------------------------------------------------------------ the real speed
def _runs(d: dict) -> list[tuple[int, int]]:
    b = np.r_[0, np.flatnonzero(np.diff(d["t"]) > 0.06) + 1, len(d["t"])]
    return [(i, j) for i, j in zip(b, b[1:]) if d["t"][j - 1] - d["t"][i] > 1.0]


def _passes(t, w, ay) -> list[dict]:
    """The turns the gyro saw in one run: signed angle, where it began and ended, the lane's radius, its steady part."""
    ws = CP.ma(w, 7)
    th = np.r_[0, np.cumsum((w[1:] + w[:-1]) / 2 * np.diff(t))]
    k = np.where(np.abs(ws) > 0.9, np.sign(ws), 0)
    b = np.r_[0, np.flatnonzero(np.diff(k)) + 1, len(k)]
    out = []
    for i, j in zip(b, b[1:]):
        if not k[i] or abs(th[j - 1] - th[i]) < math.radians(15):
            continue
        h = np.maximum.accumulate(np.abs(th[i:j] - th[i])) + np.arange(j - i) * 1e-9
        H = h[-1]
        m = (h > 0.25 * H) & (h < 0.75 * H)
        if m.sum() < 4:
            continue
        rad = float(np.abs(ay[i:j][m]).sum() / np.sum(w[i:j][m] ** 2))
        out.append({"i": i, "j": j, "angle": float(th[j - 1] - th[i]), "rad": rad, "R": CP.R_OUT if rad > LANE_SPLIT else CP.R_IN, "sure": abs(rad - LANE_SPLIT) > 0.02,
                    "tmid": float(np.interp(H / 2, h, t[i:j])), "steady": (i + int(np.argmax(m)), i + len(m) - int(np.argmax(m[::-1])))})
    return out


def _known(seq: list[dict], z: int, tm: list[dict]) -> int | None:
    """The map's turn that the pass `z` is: the only one whose angle and both neighbours' fit."""
    ok = lambda x, y: abs(x - y) < math.radians(18 if abs(y) < 2.3 else 28)  # noqa: E731
    c = [q for q in range(len(tm)) if all(ok(seq[z + e]["angle"], tm[(q + e) % len(tm)]["angle"]) for e in (-1, 0, 1, 2))]
    return c[0] if len(c) == 1 else None


def speeds(d: dict, tm: list[dict], scale: float = 1.0) -> dict:
    """The real speed at every sample (NaN: not known), the curvature driven. `pairs`: per straight between two known turns,
    what the forward accelerometer says of the distance and what the map does: their ratio is its scale."""
    t, n = d["t"], len(d["t"])
    v, kap, off, pairs = np.full(n, np.nan), np.zeros(n), np.zeros(n), []
    for i0, i1 in _runs(d):
        ts, w, ay = t[i0:i1], d["wz"][i0:i1], d["ay"][i0:i1]
        P = _passes(ts, w, ay)
        if not P:
            continue
        ax = d["ax"][i0:i1] * scale
        A = np.r_[0, np.cumsum((ax[1:] + ax[:-1]) / 2 * np.diff(ts))]  # speed gained since the run began
        tt = np.arange(ts[0], ts[-1], GRID)
        N, dv = len(tt), np.diff(np.interp(tt, ts, A))
        turn = np.interp(tt, ts, (np.abs(CP.ma(w, 7)) > 0.9).astype(float)) > 0.5
        H, g = np.zeros((2 * N, 2 * N)), np.zeros(2 * N)  # unknowns: speed, accelerometer offset

        def eq(cols, coef, y, sig):
            c = np.asarray(coef, float) / sig
            H[np.ix_(cols, cols)] += np.outer(c, c)
            g[cols] += c * (y / sig)
        for q in range(N - 1):  # in a turn the chip reads part of the lateral acceleration
            eq([q, q + 1, N + q], [-1, 1, GRID], dv[q], (1.5 if turn[q] else 0.35) * math.sqrt(GRID))
            eq([N + q, N + q + 1], [-1, 1], 0.0, 0.15 * math.sqrt(GRID))
        eq([N], [1.0], 0.0, 0.5)
        at = lambda x: int(np.clip(round((x - tt[0]) / GRID), 0, N - 1))  # noqa: E731
        for p in P:
            a, b = p["steady"]
            for q in range(at(ts[a]), at(ts[b - 1]) + 1):
                eq([q], [1.0], abs(np.interp(tt[q], ts[a:b], w[a:b])) * p["R"], 0.25 if p["sure"] else 0.8)
            kap[i0 + p["i"]: i0 + p["j"]] = 1.0 / p["R"]
        for z in range(1, len(P) - 2):
            m = _known(P, z, tm)
            if m is None:
                continue
            p, x = P[z], P[z + 1]
            Rc = (CP.R_IN + CP.R_OUT) / 2
            D = tm[m]["next"] + abs(p["angle"]) / 2 * (p["R"] - Rc) + abs(x["angle"]) / 2 * (x["R"] - Rc)  # on the lane driven
            c = np.arange(at(p["tmid"]), at(x["tmid"]) + 1)
            wt = np.full(len(c), GRID)
            wt[[0, -1]] /= 2
            eq(c, wt, D, 0.06)
            e, f = p["steady"][1] - 1, x["steady"][0]
            if f - e > 25 and p["sure"] and x["sure"]:
                v0, v1 = (float(np.median(np.abs(w[y["steady"][0]:y["steady"][1]]))) * y["R"] for y in (p, x))
                T, tq, Aq = ts[f] - ts[e], ts[e:f + 1] - ts[e], A[e:f + 1] - A[e]
                inside = sum(abs(np.trapezoid(w[i:j], ts[i:j])) * y["R"] for y, i, j in
                             ((p, np.searchsorted(ts, p["tmid"]), e), (x, f, np.searchsorted(ts, x["tmid"]))))
                pairs.append((float(np.trapezoid(Aq, tq)) - T * Aq[-1] / 2, D - inside - (v0 + v1) / 2 * T))
        sol, bias = np.split(np.linalg.solve(H + 1e-9 * np.eye(2 * N), g), 2)
        ok = (ts >= ts[P[0]["i"]] - 0.3) & (ts <= ts[P[-1]["j"] - 1] + 0.6)  # beyond the turns seen nothing holds the speed
        v[i0:i1] = np.where(ok, np.interp(ts, tt, sol), np.nan)
        off[i0:i1] = np.interp(ts, tt, bias)
    bad = (v < -0.2) | (v > 5) | (np.abs(off) > HANDLED)
    return {"v": np.where(bad, np.nan, np.maximum(v, 0.0)), "kap": kap, "pairs": pairs}


# ------------------------------------------------------------------------------------------------ the model
def step(p, min_move: float, v, u, kap, dt: float):
    """The pilot's motor model (racelab_bots.mpc `_dyn`) over `dt`."""
    k, c, ta, tc, b0, b1, drag = p
    target = k * u + c
    drive = u >= min_move
    rate = np.where(drive, 1.0 / np.where(target > v, ta, tc), b1) + drag * kap + 1e-9
    e = np.where(drive, target / np.where(target > v, ta, tc), -b0) / rate
    return np.maximum(e + (v - e) * np.exp(-rate * dt), 0.0)


def windows(d: dict, sp: dict, every: float = 0.05) -> dict | None:
    """Every `every` s: the real speed now and later, and what is needed to drive the model in between."""
    t, tx, V = d["t"], *d["tx"]
    out = {k: [] for k in ("v0", "v1", "t", "kap", "stint")}
    back = np.append(-np.inf, t[np.flatnonzero(np.diff(t) > 1.0) + 1])
    for i0, i1 in _runs(d):
        for q in np.arange(t[i0] + 0.3, t[i1 - 1] - max(AHEAD) - 0.35, every):  # (the end of a run: a crash, a cut)
            i = np.searchsorted(t, q)
            j = [np.searchsorted(t, q + a) for a in AHEAD]
            v = sp["v"][[i, *j]]
            if not np.isfinite(v).all() or q < tx[0] + 0.5 or q > tx[-1]:
                continue
            out["v0"].append(v[0]), out["v1"].append(v[1:]), out["t"].append(q)
            out["stint"].append(int(np.searchsorted(back, q)))
            out["kap"].append(np.interp(q + HOP * (np.arange(round(max(AHEAD) / HOP)) + 0.5), t[i0:i1], sp["kap"][i0:i1]))
    if not out["v0"]:
        return None
    return {**{k: np.array(x) for k, x in out.items()}, "tx": (tx, V), "name": d["name"]}


def throttles(w: dict, latency: float) -> np.ndarray:
    q = w["t"][:, None] + HOP * (np.arange(round(max(AHEAD) / HOP)) + 0.5) - latency
    return w["tx"][1][np.maximum(np.searchsorted(w["tx"][0], q, side="right") - 1, 0)]


def predict(p, min_move: float, W: list[dict], latency: float) -> np.ndarray:
    """-> (windows, len(AHEAD)) speeds."""
    out = []
    for w in W:
        u, v, at = throttles(w, latency), w["v0"].copy(), {round(a / HOP): n for n, a in enumerate(AHEAD)}
        r = np.empty((len(v), len(AHEAD)))
        for h in range(u.shape[1]):
            v = step(p, min_move, v, u[:, h], w["kap"][:, h], HOP)
            if h + 1 in at:
                r[:, at[h + 1]] = v
        out.append(r)
    return np.concatenate(out)


def _solve(W: list[dict], min_move: float, latency: float, p0=START, iters: int = 25) -> tuple[np.ndarray, float]:
    """Robust least squares (Huber, 0.25 m/s) by damped Gauss-Newton."""
    y = np.concatenate([w["v1"] for w in W])
    p, lo, hi, lam = np.array(p0, float), np.array(LOW), np.array(HIGH), 1e-2
    cost = lambda r: float(np.sum(np.where(np.abs(r) < 0.25, r * r / 2, 0.25 * (np.abs(r) - 0.125))))  # noqa: E731
    r = (predict(p, min_move, W, latency) - y).ravel()
    best = cost(r)
    for _ in range(iters):
        J = np.stack([((predict(p + h * np.eye(7)[q], min_move, W, latency) - y).ravel() - r) / h for q, h in enumerate([1e-3] * 7)], 1)
        wt = np.minimum(1.0, 0.25 / np.maximum(np.abs(r), 1e-9))
        A, b = (J * wt[:, None]).T @ J, (J * wt[:, None]).T @ r
        while lam < 1e6:
            q = np.clip(p - np.linalg.solve(A + lam * np.diag(np.diag(A) + 1e-3), b), lo, hi)
            rq = (predict(q, min_move, W, latency) - y).ravel()
            if cost(rq) < best:
                break
            lam *= 4
        else:
            break
        gain, p, r, best, lam = best - cost(rq), q, rq, cost(rq), max(lam / 5, 1e-6)
        if gain < 1e-5 * best:
            break
    return p, best


def fit(W: list[dict], min_move: float) -> tuple[dict, float]:
    """The parameters and the latency that predict these windows best."""
    res = [(*_solve(W, min_move, x, iters=8), x) for x in np.arange(0.025, 0.301, 0.025)]
    p0, _, lat = min(res, key=lambda x: x[1])
    p, _ = _solve(W, min_move, lat, p0)
    return dict(zip(KEYS, (float(x) for x in p))), float(lat)


def errors(p: dict, min_move: float, W: list[dict], latency: float) -> dict:
    """Of the speed predicted 0.5 s ahead: root mean square, mean, and the same by the throttle held most of that time."""
    e = predict([p[k] for k in KEYS], min_move, W, latency)[:, -1] - np.concatenate([w["v1"] for w in W])[:, -1]
    u = np.concatenate([np.median(throttles(w, latency), axis=1) for w in W])
    f = lambda m: {"n": int(m.sum()), "rms": round(float(np.sqrt(np.mean(e[m] ** 2))), 3), "mean": round(float(np.mean(e[m])), 3)}  # noqa: E731
    return {**f(np.ones(len(e), bool)), "bands": {nm: f(m) for nm, m in (("0", u < 1), ("1-5", (u >= 1) & (u <= 5)), ("6-7", (u > 5) & (u < 8)), ("8+", u >= 8)) if m.any()}}


def stints(W: list[dict], p: dict, min_move: float, latency: float) -> list[dict]:
    """Per stint (between two silences of 1 s or more) with enough throttle: the share of the motor's target speed the car
    really got. It is one figure per put-back (how the braids sit): 1 within 10 % for most, 0.3 to 0.75 for some."""
    out = []
    for w in W:
        u = np.median(throttles(w, latency), axis=1)
        for sid in np.unique(w["stint"]):
            m = (w["stint"] == sid) & (u >= 6) & (w["v0"] > 0.5)
            if m.sum() < 15:
                continue
            sub = {**w, **{k: w[k][m] for k in ("v0", "v1", "t", "kap")}}
            err = {}
            for g in np.arange(0.2, 1.31, 0.05):
                q = [p["k"] * g, p["c"] * g, *(p[k] for k in KEYS[2:])]
                err[round(float(g), 2)] = float(np.abs(predict(q, min_move, [sub], latency)[:, -1] - sub["v1"][:, -1]).mean())
            out.append({"session": w["name"], "stint": int(sid), "t": float(w["t"][m][0]), "windows": int(m.sum()), "share": min(err, key=err.get)})
    return out


def _without(W: list[dict], weak: set) -> list[dict]:
    out = []
    for w in W:
        m = np.array([(w["name"], int(x)) not in weak for x in w["stint"]])
        if m.sum() > 20:
            out.append({**w, **{k: w[k][m] for k in ("v0", "v1", "t", "kap", "stint")}})
    return out


def lowest_driving(W: list[dict], latency: float) -> tuple[int | None, dict]:
    """The lowest throttle seen to drive the car (it gains speed, or holds it, under 1 m/s where a lift brakes at 3 m/s²)."""
    seen = {}
    for u in range(1, 8):
        a = []
        for w in W:
            U = throttles(w, latency)[:, : round(AHEAD[0] / HOP)]
            m = (U == u).all(axis=1) & (w["v0"] > 0.3) & (w["v0"] < 1.2)
            a += list((w["v1"][m, 0] - w["v0"][m]) / AHEAD[0])
        if len(a) >= 10:
            seen[u] = (round(float(np.median(a)), 2), len(a))
    return next((u for u, (x, _) in sorted(seen.items()) if x > -0.5), None), seen


def starts(D: list[dict], latency: float) -> dict[int, tuple[int, int]]:
    """Per throttle: (times a standing car was given it for 0.2 s or more, times it began to move at it). Standing: nothing
    felt for 0.25 s when the first order came; moving: the forward acceleration stays over 0.8 m/s²."""
    out: dict[int, list[int]] = {}
    for d in D:
        t, (T, V) = d["t"], d["tx"]
        a, w = CP.ma(d["ax"], 7), np.abs(CP.ma(d["wz"], 7))
        for k in np.flatnonzero((V[1:] > 0) & (V[:-1] == 0)) + 1:
            i, j = np.searchsorted(t, T[k]), np.searchsorted(t, T[k] + 2.5)
            if i < 30 or j - i < 30 or t[i - 1] - t[i - 25] > 0.4 or np.std(d["ax"][i - 25:i]) > 0.25 or w[i - 25:i].max() > 0.15:
                continue
            m = np.flatnonzero((a[i:j - 5] > 0.8) & (a[i + 5:j] > 0.8))
            end = t[i + m[0]] - latency if len(m) else t[j - 1]
            if np.diff(t[i:np.searchsorted(t, end) + 2]).max(initial=0) > 0.1:
                continue  # a hole: nobody knows
            q = k
            while q < len(T) and T[q] < end and V[q] > 0:
                stop = min(end, T[q + 1] if q + 1 < len(T) else end)
                moved = bool(len(m) and stop == end)
                if moved or stop - T[q] >= 0.2:
                    e = out.setdefault(int(V[q]), [0, 0])
                    e[0] += 1
                    e[1] += moved
                q += 1
    return {u: tuple(x) for u, x in sorted(out.items())}


def measure(sessions: list[str], car: str, geometry: dict, params: dict) -> dict:
    """-> {"motor": the sheet's part or None, "why": what is missing, and what it was measured from}."""
    tm = turns(geometry)
    D = [d for b in sessions if (d := read(b, car, params)) is not None]
    W = [w for d in D if (w := windows(d, speeds(d, tm))) is not None and len(w["v0"]) > 20]
    n = sum(len(w["v0"]) for w in W)
    lifts = sum(int(((throttles(w, 0.05) < 1).mean(axis=1) > 0.5).sum()) for w in W)
    out = {"car": car, "sessions": [w["name"] for w in W], "windows": n, "braking": lifts, "motor": None}
    if n < MIN_WINDOWS or lifts < MIN_LIFTS or len(W) < 2:
        return {**out, "why": f"too little driving: {n} instants of {MIN_WINDOWS}, {lifts} braking of {MIN_LIFTS}, {len(W)} sessions of 2"}
    mm, seen = lowest_driving(W, 0.05)
    if mm is None:
        return {**out, "why": f"no throttle seen to drive the car: {seen}"}
    p, lat = fit(W, mm)
    st = stints(W, p, mm, lat)
    weak = {(s["session"], s["stint"]) for s in st if s["share"] < WEAK}
    G = _without(W, weak)
    p, lat = fit(G, mm)
    held = []  # each session predicted by the others
    for i, w in enumerate(W):
        tr = _without([x for x in W if x is not w], weak)
        q, _ = _solve(tr, mm, lat, [p[k] for k in KEYS], iters=10)
        held.append((w, dict(zip(KEYS, q))))
    e = np.concatenate([predict([q[k] for k in KEYS], mm, [w], lat)[:, -1] - w["v1"][:, -1] for w, q in held])
    ok = np.concatenate([[(w["name"], int(x)) not in weak for x in w["stint"]] for w, _ in held])
    rms = lambda x: round(float(np.sqrt(np.mean(x ** 2))), 3)  # noqa: E731
    go = starts(D, lat)
    motor = {**{k: round(p[k], 3) for k in KEYS}, "min_move": mm,
             # the lowest throttle at which a standing car starts one time in two or more; not seen often enough: min_move,
             # from where the pilot squeezes on until the car goes (`starts` in the output tells)
             "breakaway": next((u for u, (tries, moved) in go.items() if u >= mm and tries >= 4 and moved >= tries / 2), mm),
             "latency_s": lat, "samples": n,
             "error_ms": rms(e), "date": time.strftime("%Y-%m-%d")}
    return {**out, "motor": motor, "held_out": {"rms": rms(e), "rms_good_contact": rms(e[ok]), "median_abs": round(float(np.median(np.abs(e))), 3),
                                                "mean": round(float(e.mean()), 3)},
            "by_throttle": errors(p, mm, G, lat)["bands"], "min_move_seen": seen, "starts": go, "stints": st}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sessions", nargs="+")
    ap.add_argument("--car", required=True)
    ap.add_argument("--track", required=True)
    ap.add_argument("--params", default=str(Path.home() / ".racelab/addons/imu_fusion.json"))
    ap.add_argument("--json")
    ap.add_argument("--write", action="store_true", help="store it in the Garage (RaceLab closed)")
    a = ap.parse_args()
    doc = measure(a.sessions, a.car, json.loads(Path(a.track).read_text()), json.loads(Path(a.params).read_text()))
    print(json.dumps({**doc, "stints": [s for s in doc.get("stints", []) if s["share"] < WEAK]}, indent=1))
    if a.json:
        Path(a.json).write_text(json.dumps(doc, indent=1))
    if doc["motor"] is None:
        sys.exit(1)
    if a.write:
        write(a.car, {"schema": calibration.SCHEMA, "motor": doc["motor"]})


if __name__ == "__main__":
    main()
