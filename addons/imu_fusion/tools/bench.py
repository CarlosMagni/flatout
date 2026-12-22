"""The acceptance gate of the fusion: every recorded session replayed as after a restart of the app, one table, a list
of violated invariants. Exit code 1 if there is any.

    python bench.py ~/.racelab/sessions --track geometry.json --params ~/.racelab/addons/imu_fusion.json
    python bench.py DIR --track T.json --params P.json --params '{"mounts": {}}'        # no known vertical
    python bench.py DIR --track T.json --params P.json --sheets sheets.json             # {car: calibration sheet}

Each session (or window of it, WINDOWS) goes through a FRESH Hub: nothing learnt before, that is the point. What is
compared with, never with the filter's own idea of it:
- the chip's vertical: the median of the raw acceleration over every dead-quiet stand of that node, all sessions;
- standing: raw samples dead quiet for half a second around (not the filter's own test, which sets its speed to 0);
- where the car is: replay_eval's truth (CU crossings, gyro heading on the map), inside the curves;
- a turn's start: the gyro at half of the turn's yaw rate, against the map's curvature at half of the turn's; which
  turn it is comes from that truth, or from the order of the turns since the last crossing, not from the place told.
Per car and day; a car with too little data for a figure is shown, not judged. The recordings are private: they stay
out of the repository.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

for _v in ("OMP_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_v, "1")  # one thread per process: the processes are the parallelism

import numpy as np
import replay_eval as E  # first: it sets the path to the sources under test (IMU_FUSION_SRC)
from imu_fusion.hub import Hub
from imu_fusion.inputs import G, _rotation_to_z
from imu_fusion.physics import Physics
from numpy.lib.stride_tricks import sliding_window_view

# a session too long for a gate of a minute: these windows of it only (s from its start), where all four cars drive most
WINDOWS = {"20261221-190622-practice": [(1890, 2310), (3990, 4410), (4620, 5040)]}
QUIET_N, QUIET_A, QUIET_G = 51, 0.10, 0.02  # samples; m/s², rad/s: std dev under this = stands (0.02 / 0.0007 in truth, over 0.7 rolling)
TURN_ON, TURN_CALM = 2.0, 1.2  # rad/s: a turn starts above the first, after 0.24 s under the second
LAGS = np.arange(-0.04, 0.305, 0.01)  # s, tried for the delay of the told speed
STATUS_S = 1.0  # the add-on's status is made and written as JSON this often

# key, what, unit scale, limit (violated when over it; `None`: shown only), least data to judge a car on.
# Limits: set on 2026-12-21, see README. A figure the current code does not reach stays in the list as a failure (KNOWN).
CHECKS = [
    ("tilt_off", "vertical off by > 1 deg, % of time", 100, 5.0, 600),
    ("stand_fast", "stands, told > 0.3 m/s, %", 100, 2.0, 400),
    ("turn_still", "turns, told < 0.3 m/s, %", 100, 2.0, 200),
    ("used", "place used (conf >= 0.3), % of driving", 100, None, 600),
    ("wrong05", "used and wrong > 0.5 m, % of time in curves", 100, 5.0, 400),
    ("wrong15", "used and wrong > 1.5 m, % of time in curves", 100, 3.0, 400),
    ("entry_med", "place at a turn's start, median m", 1, None, 20),
    ("entry_late", "... told > 0.3 m late, %", 100, 10.0, 20),
    ("entry_early", "... told > 0.3 m early, %", 100, 10.0, 20),
    ("delay_ms", "told speed late by, ms", 1, 60.0, 600),
    ("cost", "replay_eval cost, m", 1, None, 1),
]
KNOWN: dict[str, str] = {}  # check -> why the current code does not pass it


# ---------------------------------------------------------------------------------------------- the raw samples
def signals(rec: dict, p, node: int) -> dict | None:
    """One node's samples in SI after its axis signs, on the host clock: t, a (m/s²), g (rad/s), quiet (stands)."""
    r = np.array([(t, *d[2:9]) for t, _, k, d in rec["ev"] if k == "imu" and d[0] == node], dtype=float)
    if len(r) < 2 * QUIET_N:
        return None
    t = E.node_time(r[:, 0], r[:, 1] / 1e6)
    o = np.argsort(t, kind="stable")
    sg = np.array(p.signs(node), dtype=float)
    t, a, g = t[o], (r[:, 2:5] * sg[:3] / p.accel_lsb * G)[o], np.radians(r[:, 5:8] * sg[3:] / p.gyro_lsb)[o]
    h = QUIET_N // 2
    std = lambda x: sliding_window_view(x, QUIET_N, axis=0).std(-1).max(1)  # noqa: E731
    quiet = np.zeros(len(t), dtype=bool)
    quiet[h:-h] = (std(a) < QUIET_A) & (std(g) < QUIET_G) & (t[2 * h:] - t[: -2 * h] < 1.2 * QUIET_N / p.imu_hz)
    return {"t": t, "a": a, "g": g, "quiet": quiet}


def runs(on: np.ndarray, t: np.ndarray, hole: float = 0.1) -> list[tuple[int, int]]:
    """[i, j) of each stretch where `on`, cut at holes in the samples."""
    i = np.flatnonzero(on)
    if not len(i):
        return []
    cut = np.flatnonzero((np.diff(i) > 1) | (np.diff(t[i]) > hole)) + 1
    return [(int(s[0]), int(s[-1]) + 1) for s in np.split(i, cut)]


def stands(sig: dict) -> list[np.ndarray]:
    return [np.median(sig["a"][i:j], axis=0) for i, j in runs(sig["quiet"], sig["t"]) if j - i >= 50]


def vertical(st: list[np.ndarray]) -> dict | None:
    """The chip's vertical from its stands (medians): unit vector, z offset, spread between stands."""
    if len(st) < 3:
        return None
    a = np.array(st)
    u, z = np.median(a, axis=0), 0.0
    if abs(np.linalg.norm(u) - G) > 1.5 and math.hypot(u[0], u[1]) < G:  # a z far off (the BMW's chip): not a tilt
        z = float(u[2] - math.sqrt(G * G - u[0] ** 2 - u[1] ** 2))
    a = a - [0, 0, z]
    a /= np.linalg.norm(a, axis=1, keepdims=True)
    u = u - [0, 0, z]
    u /= np.linalg.norm(u)
    dev = np.degrees(np.arccos(np.clip(a @ u, -1, 1)))
    return {"up": u, "z": z, "tilt": math.degrees(math.acos(min(1.0, u[2]))), "spread": float(np.median(dev)), "n": len(st)}


def level(sig: dict, vert: dict) -> None:
    """Adds al (acceleration, levelled) and w (yaw rate, its bias at rest taken off)."""
    rot = np.array(_rotation_to_z(tuple(vert["up"])))
    sig["al"] = (sig["a"] - [0, 0, vert["z"]]) @ rot.T
    calm = sig["quiet"] if sig["quiet"].sum() > 50 else np.abs(sig["g"]).max(1) < 0.15
    bias = np.median(sig["g"][calm], axis=0) if calm.any() else np.zeros(3)
    sig["w"] = ((sig["g"] - bias) @ rot.T)[:, 2]
    sig["ws"] = np.convolve(sig["w"], np.ones(5) / 5, "same")


# ---------------------------------------------------------------------------------------------- the turns
def map_turns(tm) -> list[dict]:
    """The map's turns from the line on: where the body starts to turn (half of the turn's curvature, plus the length
    the body lags its guide by), direction, angle. Bends of one direction less than 0.5 m apart are one turn."""
    s = np.arange(0, tm.L, 0.01)
    k = np.array([tm.kap(None, x)[0] for x in s])
    out = []
    for i, j in runs(np.abs(k) > 0.5 * np.abs(k).max(), s, 0.015):
        sg, ang = int(np.sign(k[(i + j) // 2])), float(np.degrees(np.abs(k[i:j]).sum() * 0.01))
        if out and out[-1]["sign"] == sg and s[i] - out[-1]["end"] < 0.5:
            out[-1]["end"], out[-1]["ang"] = float(s[j - 1]), out[-1]["ang"] + ang
        else:
            out.append({"s": float(s[i]) + E.BODY_LAG, "end": float(s[j - 1]), "sign": sg, "ang": ang})
    for q in out:
        q["name"] = f"{'L' if q['sign'] > 0 else 'R'}@{q['s'] - E.BODY_LAG:.1f}"
    return out


def gyro_turns(sig: dict) -> list[dict]:
    """The turns the gyro saw: t (half of the yaw rate it settles at), direction, angle, whether a straight came before."""
    t, ws, out = sig["t"], sig["ws"], []
    for i, j in runs(np.abs(ws) > 1.0, t):
        sg = np.sign(ws[i:j])
        for a, b in runs(sg > 0, t[i:j]) + runs(sg < 0, t[i:j]):
            a, b = a + i, b + i
            hot = np.flatnonzero(np.abs(ws[a:b]) > TURN_ON)
            if not len(hot):
                continue
            h = a + int(hot[0])
            half = float(np.percentile(np.abs(ws[h: min(b, h + 30)]), 80)) / 2
            m = h
            while m > a and abs(ws[m - 1]) >= half:
                m -= 1
            while m < b - 1 and abs(ws[m]) < half:
                m += 1
            c0 = max(0, m - 30)
            out.append({"t": float(t[m]), "t1": float(t[b - 1]), "sign": int(np.sign(ws[h])), "i": a, "j": b,
                        "ang": float(np.degrees(np.abs(sig["w"][a:b]).sum() * 0.01)),
                        "clean": m >= 30 and t[m] - t[c0] < 0.36 and np.abs(ws[c0: m - 12]).max() < TURN_CALM})
    out.sort(key=lambda x: x["t"])
    joined: list[dict] = []  # two bends of one turn with a short straight between (turns proper are metres apart)
    for x in out:
        if joined and joined[-1]["sign"] == x["sign"] and x["t"] - joined[-1]["t1"] < 0.6:
            joined[-1].update(t1=x["t1"], j=x["j"], ang=joined[-1]["ang"] + x["ang"])
        else:
            joined.append(x)
    return [x for x in joined if x["ang"] > 30]


def name_turns(gt: list[dict], turns: list[dict], tru: dict | None, crossings: list[float], sig: dict, L: float) -> None:
    """Which turn of the map each one is (key `k`, or none): from the truth where there is one, else counted from the
    last crossing as long as directions and angles agree and no sample is missing."""
    for seg in (tru or {}).get("seg", []):
        for x in gt:
            if seg[0] <= x["t"] <= seg[1]:
                s = float(np.interp(x["t"], seg[3], seg[4]))
                d, k = min((abs((s - q["s"] + L / 2) % L - L / 2), k) for k, q in enumerate(turns) if q["sign"] == x["sign"])
                if d < 0.4:  # (else its second bend, the first one unseen)
                    x["k"], x["s_true"] = k, s
    holes = sig["t"][np.flatnonzero(np.diff(sig["t"]) > E.GAP_S)]
    for a, b in zip(crossings, [*crossings[1:], math.inf]):
        end = min([b, *(h for h in holes if h > a)][0:2])
        k = 0
        for x in gt:
            if not a + 0.2 < x["t"] < end:
                continue
            if k >= len(turns) or x["sign"] != turns[k]["sign"] or (x["t1"] < end - 0.3 and abs(x["ang"] - turns[k]["ang"]) > 40):
                break
            x.setdefault("k", k)
            k += 1


# ---------------------------------------------------------------------------------------------- one session
def windows(rec: dict) -> list[dict]:
    if not rec["ev"]:
        return []
    t0 = rec["ev"][0][0]
    return [{**rec, "ev": [e for e in rec["ev"] if t0 + a <= e[0] < t0 + b], "name": f"{rec['name']} {a}-{b} s"}
            for a, b in WINDOWS.get(rec["name"], [])] or [rec]


def params(overrides: list[dict]) -> E.Params:
    p, known = E.Params(), E.Params.__dataclass_fields__
    for o in overrides:
        p.update({k: v for k, v in o.items() if k in known})  # (an older copy of the add-on knows fewer)
    return p


def rest(a: tuple) -> dict:
    """First pass: each node's stands in one session."""
    base, ov, cache = a
    p, out = params(ov), defaultdict(list)
    rec = E.load(base, cache)
    for w in windows(rec):
        for n in p.node_slots:
            sig = signals(w, p, int(n))
            if sig:
                out[int(n)] += stands(sig)
    return {"stands": dict(out), "cars": rec["cars"]}


def told(tr: dict | None, t: np.ndarray) -> dict:
    """What was published for this car at each time (the last tick before)."""
    if tr is None or not len(tr["t"]):
        return {"v": np.full(len(t), np.nan), "conf": np.zeros(len(t)), "off": np.zeros(len(t))}
    i = np.searchsorted(tr["t"], t + 1e-6, side="right") - 1
    ok = (i >= 0) & (t - tr["t"][np.maximum(i, 0)] < 2 * E.TICK)
    ok &= ~np.isnan(tr["s"][np.maximum(i, 0)])
    return {k: np.where(ok, tr[k][np.maximum(i, 0)], np.nan if k == "v" else 0.0) for k in ("v", "conf", "off")}


def session(a: tuple) -> list[dict]:
    """Second pass: replay one session (each of its windows), measure every car in it."""
    base, ov, cache, geo, vert, sheets = a
    p, tm, out = params(ov), E.TrackMap(geo), []
    turns = map_turns(tm)
    Physics.sample = lambda *_a, **_k: None  # a third of the time, and the position does not depend on it
    for rec in windows(E.load(base, cache)):
        if not any(k == "imu" for _, _, k, _ in rec["ev"]):
            continue
        ups, bad, last = defaultdict(list), {}, [-1e9]

        def probe(t: float, hub: Hub) -> None:
            for n, node in hub.nodes.items():
                if n in vert and node.last_rx is not None and t - node.last_rx < 0.3:
                    ups[n].append(math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(node.up, vert[n]["up"])))))))
            if t - last[0] >= STATUS_S:
                last[0] = t
                try:
                    json.dumps(hub.status(t))
                except (TypeError, ValueError) as e:
                    bad[str(e)] = bad.get(str(e), 0) + 1

        def setup(hub: Hub) -> None:
            if sheets and hasattr(hub, "use_sheets"):
                hub.use_sheets(sheets)

        tr = E.replay(rec, p, geo, setup, probe)
        tru = E.truth(rec, tm, p.node_slots)
        sc, cross = E.score(tr, tru, tm.L), E._crossing_times(rec)
        for n, slot in ((int(n), s) for n, s in p.node_slots.items()):
            sig = signals(rec, p, n)
            if sig is None or n not in vert:
                continue
            level(sig, vert[n])
            t, x = sig["t"], tr.get(slot)
            i = np.unique(np.searchsorted(t, np.arange(t[0], t[-1], E.TICK)))  # one sample per tick heard
            q, ws, tt = sig["quiet"][i], np.abs(sig["ws"][i]), told(x, t[i])
            known = ~np.isnan(tt["v"])
            r = {"rec": rec["name"], "node": n, "n_live": len(i), "bad_status": bad,
                 "tilt_off": np.array(ups.get(n, [])) > 1.0, "tilt_max": max(ups.get(n, [0.0])),
                 "stand_fast": tt["v"][q & known] > 0.3, "turn_still": tt["v"][(ws > 2.5) & known] < 0.3,
                 "used": tt["conf"][~q] >= E.CONF_MIN}
            s = sc.get(slot)
            err, conf = (np.abs(np.nan_to_num(s["curve_err"], nan=99.0)), s["curve_conf"]) if s else (np.array([]),) * 2
            r["wrong05"], r["wrong15"] = (conf >= E.CONF_MIN) & (err > 0.5), (conf >= E.CONF_MIN) & (err > 1.5)
            r["score"] = s
            r["laps"] = [k for _, k in tru.get(slot, {}).get("cross", [])]
            gt = gyro_turns(sig)
            name_turns(gt, turns, tru.get(slot), cross.get(slot, []), sig, tm.L)
            r["turns_seen"], ent = sum(g["clean"] for g in gt), []
            for g in gt:
                if g["clean"] and "k" in g and x is not None:
                    pos, c = E._at(x, np.array([g["t"]]), tm.L)
                    e = (pos[0] - turns[g["k"]]["s"] + tm.L / 2) % tm.L - tm.L / 2
                    ref = (g["s_true"] - turns[g["k"]]["s"] + tm.L / 2) % tm.L - tm.L / 2 if "s_true" in g else math.nan
                    ent.append((g["k"], e, c[0], ref))
            r["entry"] = np.array(ent, dtype=float).reshape(-1, 4)
            r["lag"] = lag_sums(x, sig) if x is not None else None
            out.append(r)
    return out


def lag_sums(x: dict, sig: dict) -> np.ndarray | None:
    """For each lag: n, sums of a, b, a², b², ab (a: raw forward acceleration that much earlier, b: how the told speed moves)."""
    ok = (x["conf"] > 0.6) & (x["off"] == 0) & (x["imu"] > 0)
    ok = ok[:-2] & ok[2:] & (x["t"][2:] - x["t"][:-2] < 2.5 * E.TICK)
    mid, b = x["t"][1:-1][ok], np.clip(((x["v"][2:] - x["v"][:-2]) / (2 * E.TICK))[ok], -12, 12)
    if len(mid) < 100:
        return None
    ax = np.convolve(sig["al"][:, 0], np.ones(5) / 5, "same")
    out = []
    for z in LAGS:
        a = np.interp(mid - z, sig["t"], ax)
        out.append([len(a), a.sum(), b.sum(), a @ a, b @ b, a @ b])
    return np.array(out)


# ---------------------------------------------------------------------------------------------- the report
def pool(rs: list[dict]) -> dict:
    """One car's figures over some sessions: {key: (value, amount of data)}."""
    cat = lambda k: np.concatenate([np.asarray(r[k]) for r in rs])  # noqa: E731
    out = {k: (float(np.mean(cat(k))) if len(cat(k)) else math.nan, len(cat(k)))
           for k in ("tilt_off", "stand_fast", "turn_still", "used", "wrong05", "wrong15")}
    e = cat("entry")
    e = e[(e[:, 2] >= E.CONF_MIN) & ~np.isnan(e[:, 1])]
    d = e[:, 1]
    f = lambda v: (float(v) if len(d) else math.nan, len(d))  # noqa: E731
    out["entry_med"], out["entry_late"], out["entry_early"] = f(np.median(d) if len(d) else 0), f(np.mean(d < -0.3)), f(np.mean(d > 0.3))
    lag = [r["lag"] for r in rs if r["lag"] is not None]
    if lag:
        n, a, b, aa, bb, ab = np.sum(lag, axis=0).T
        c = (ab - a * b / n) / np.sqrt((aa - a * a / n) * (bb - b * b / n))
        out["delay_ms"], out["delay_corr"] = (float(1000 * LAGS[int(np.argmax(c))]), int(n[0])), (float(c.max()), int(n[0]))
    else:
        out["delay_ms"] = (math.nan, 0)
    sc = [{0: r["score"]} for r in rs if r["score"]]
    out["cost"] = (E.objective(sc) if sc else math.nan, sum(len(r["laps"]) for r in rs))
    return out


def table(rows: list[tuple]) -> str:
    w = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(str(c).ljust(w[i]) if i == 0 else str(c).rjust(w[i]) for i, c in enumerate(r)) for r in rows)


def cell(key: str, scale: float, v: float, n: int, least: int) -> str:
    if v != v:
        return "-"
    s = f"{v:+.2f}" if key == "entry_med" else f"{v:.3f}" if key == "cost" else f"{scale * v:.0f}" if key == "delay_ms" else f"{scale * v:.1f}"
    return s if n >= least else f"({s})"


def report(res: list[dict], names: dict[int, str], turns: list[dict]) -> tuple[dict, list[str]]:
    """Prints the table; -> (figures, violations)."""
    groups = defaultdict(list)
    for r in res:
        groups[(r["rec"][:8], r["node"])].append(r)
    keys = sorted(groups)
    fig = {k: pool(groups[k]) for k in keys}
    head = [("", *(f"{names.get(n, f'node {n}')} {d[4:]}" for d, n in keys))]
    rows = head + [(what + (f"  (max {lim:g})" if lim is not None else ""), *(cell(key, sc, *fig[k][key], least) for k in keys))
                   for key, what, sc, lim, least in CHECKS]
    rows.append(("minutes heard / laps", *(f"{sum(r['n_live'] for r in groups[k]) * E.TICK / 60:.0f} / {fig[k]['cost'][1]}" for k in keys)))
    print(table(rows))
    print("(in brackets: too little data to judge)\n")
    rows = [("place told at each turn's start, m: median [p10 p90] late% early% (n)", *head[0][1:])]
    for i, q in enumerate(turns):
        row = [f"{q['name']}  {q['ang']:.0f} deg"]
        for k in keys:
            e = np.concatenate([r["entry"] for r in groups[k]])
            d = e[(e[:, 0] == i) & (e[:, 2] >= E.CONF_MIN) & ~np.isnan(e[:, 1]), 1]
            row.append("-" if not len(d) else f"{np.median(d):+.2f} [{np.percentile(d, 10):+.2f} {np.percentile(d, 90):+.2f}] "
                                              f"{100 * np.mean(d < -.3):.0f} {100 * np.mean(d > .3):.0f} ({len(d)})")
        rows.append(tuple(row))
    row = ["turns named / seen"]
    for k in keys:
        row.append(f"{sum(len(r['entry']) for r in groups[k])} / {sum(r['turns_seen'] for r in groups[k])}")
    print(table([*rows, tuple(row)]), "\n")
    bad = []
    for k in keys:
        for key, what, sc, lim, least in CHECKS:
            v, n = fig[k][key]
            if lim is not None and n >= least and v * sc > lim:
                bad.append(f"{names.get(k[1], k[1])} {k[0]}: {what}: {v * sc:.1f} > {lim:g} (n {n})"
                           + (f"  [known: {KNOWN[key]}]" if key in KNOWN else ""))
    st: dict[str, int] = {}
    for r in {r["rec"]: r for r in res}.values():
        for m, c in r["bad_status"].items():
            st[m] = st.get(m, 0) + c
    bad += [f"the status is no JSON, {c} times: {m}" for m, c in st.items()]
    return {f"{names.get(n, n)} {d}": {q: v for q, (v, _) in fig[(d, n)].items()} for d, n in keys}, bad


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rec", nargs="+", help="recording bases or folders")
    ap.add_argument("--track", required=True, help="geometry JSON of the track that was driven")
    ap.add_argument("--params", action="append", default=[], help="JSON or a file, over the code's defaults; may be repeated")
    ap.add_argument("--sheets", help="JSON file {car: calibration sheet}, given to Hub.use_sheets")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--cache", default=str(Path(tempfile.gettempdir()) / "racelab-bench"), help="folder for the parsed recordings")
    ap.add_argument("--json", help="write the figures here")
    a = ap.parse_args()
    t0 = time.time()
    ov = [json.loads(o if o.lstrip().startswith("{") else Path(o).expanduser().read_text()) for o in a.params]
    geo, sheets = json.loads(Path(a.track).read_text()), json.loads(Path(a.sheets).read_text()) if a.sheets else None
    if sheets and not hasattr(Hub, "use_sheets"):
        print("warning: this add-on has no Hub.use_sheets, the sheets are ignored")
    bs = sorted(E.bases(a.rec), key=lambda b: -E._file(b + "-radio.txt").stat().st_size)  # the longest first
    with ProcessPoolExecutor(a.jobs) as ex:
        first = list(ex.map(rest, [(b, ov, a.cache) for b in bs]))
        nodes = sorted({n for r in first for n in r["stands"]})
        vert = {n: v for n in nodes if (v := vertical([s for r in first for s in r["stands"].get(n, [])]))}
        res = [r for rs in ex.map(session, [(b, ov, a.cache, geo, vert, sheets) for b in bs]) for r in rs]
    p = params(ov)
    cars = {int(s): c for r in first for s, c in r["cars"].items()}
    names = {int(n): cars.get(s, f"slot {s}") for n, s in p.node_slots.items()}
    print("each chip's vertical (stands, all sessions): " + ", ".join(
        f"{names.get(n, n)} {v['tilt']:.1f} deg ({v['n']} stands, spread {v['spread']:.1f})" for n, v in vert.items()), "\n")
    if p.mounts:
        print("the parameters give the vertical of nodes", ", ".join(sorted(p.mounts)), "\n")
    fig, bad = report(res, names, map_turns(E.TrackMap(geo)))
    obj = {d: E.objective([{r["node"]: r["score"]} for r in res if r["score"] and r["rec"].startswith(d)]) for d in sorted({r["rec"][:8] for r in res})}
    print("replay_eval's objective, m: " + ", ".join(f"{d} {o:.3f}" for d, o in obj.items()))
    print(f"{len(bs)} sessions, {time.time() - t0:.0f} s\n")
    print(f"{len(bad)} violated:" if bad else "all invariants hold")
    for b in bad:
        print(" -", b)
    if a.json:
        Path(a.json).write_text(json.dumps({"figures": fig, "objective": obj, "violated": bad}, indent=1))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
