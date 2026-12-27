"""Offline evaluation of the fusion on recordings of real driving.

A recording is a set of files `<base>-radio.txt` (`<wall> [<monotonic t>, '<hub line>']`), `<base>-events.jsonl`
(RaceLab's events: crossing, track, pit_in / pit_out ...) and `<base>-state.jsonl` (RaceLab's state, for the bots),
each plain or gzipped (`.gz`, as RaceLab leaves them in ~/.racelab/sessions).
`replay` feeds them to a fresh Hub faster than real time and keeps what it would have published at 20 Hz;
`truth` builds what is known of where the cars really were; `score` compares.

Ground truth:
- a CU crossing: the car is at s = 0 at the crossing's own time (its cu_ts on the host clock, not its arrival);
- the gyro heading aligned on the map's heading (monotone DTW), ending at a crossing: s inside the curves. A lap
  with no hole in the gyro is pinned at both ends; after a crash (the node reboots) only the end is pinned;
- pit laps are left out; a car off the track is not scored (nothing says where it is).

Two sets, reported apart:
- "good" laps, the trusted set: between two crossings, no hole in the node's samples, no pit, and a lap time within
  LAP_BAND of the car's median such lap. The car went from 0 to L on the racing line in exactly that time;
- "odd" laps: all the others with a live IMU at the line (crash, put back by hand, a stop): how fast the fusion recovers.

    python replay_eval.py DIR_OR_BASE... [--track geometry.json] [--params '{"k": v}'] [--cache DIR] [--json OUT]
"""

from __future__ import annotations

import argparse
import ast
import bisect
import gzip
import hashlib
import json
import math
import os
import pickle
import sys
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
# IMU_FUSION_SRC: another copy of the add-on's sources to evaluate (an older commit, to compare)
for p in (Path(os.environ.get("IMU_FUSION_SRC") or HERE.parent / "src"), HERE.parents[2] / "racelab" / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from imu_fusion.hub import Hub  # noqa: E402
from imu_fusion.params import Params  # noqa: E402
from imu_fusion.sources import RawSample  # noqa: E402
from imu_fusion.trackmap import TrackMap  # noqa: E402

TICK = 0.05          # the trace's period (the add-on publishes at 20 Hz)
GAP_S = 0.4          # a hole this long in a node's samples: the heading is lost across it
OFF_S = 1.0          # a silence this long: the car left the rails (crash, lift)
CURVE_KAPPA = 2.0    # 1/m: "inside a curve" for the heading truth
GOOD_M = 0.5         # an estimate within this of the truth is "right"
LAP_BAND = 0.25      # a good lap's time is within this share of the car's median clean lap
CONF_MIN = 0.3       # the bots ignore a position under this confidence
FIX_DELAY = 0.03     # CU crossing -> its cu_ts, as the add-on assumes
BODY_LAG = 0.10      # m: the body (its gyro) turns this much track after the guide; the truth is where the guide is


# ---------------------------------------------------------------------------------------------- loading
def bases(args: list[str]) -> list[str]:
    """Recording bases from paths: a base itself, or a folder (every `*-radio.txt` or `.txt.gz` in it)."""
    out = []
    for a in args:
        p = Path(a).expanduser()
        out += sorted({str(f).split("-radio.txt")[0] for f in p.glob("*-radio.txt*")}) if p.is_dir() else [str(p)]
    return out


def _file(name: str) -> Path:
    """The recording's file, plain or gzipped."""
    return Path(name) if Path(name).exists() else Path(name + ".gz")


def _lines(name: str) -> Iterator[str]:
    """Its lines. A gzip that stops short (RaceLab was killed, or still writes it) gives what it has."""
    p = _file(name)
    try:
        with (gzip.open if p.suffix == ".gz" else open)(p, "rt", encoding="utf-8", errors="replace") as f:
            yield from f
    except (EOFError, zlib.error):
        return


VERSION = "3"  # of the parsed form (in the cache's file names)


def load(base: str, cache: str | None = None) -> dict:
    """-> {name, ev: [(t, order, kind, data)] sorted, track: geometry | None, pits: {slot: [t]}, cars: {slot: name}}."""
    sizes = "|".join(f"{f}:{_file(base + f).stat().st_size}" for f in ("-radio.txt", "-events.jsonl"))
    key = hashlib.sha1(f"{VERSION}|{sizes}".encode()).hexdigest()[:12]
    cfile = Path(cache) / f"{Path(base).name}-{key}.pkl" if cache else None
    if cfile and cfile.exists():
        return pickle.loads(cfile.read_bytes())
    ev, track, pits, marks, cars = [], None, {}, [], {}
    for ln in _lines(base + "-radio.txt"):
        _, _, rest = ln.partition(" ")
        if "'I," not in rest:
            continue
        try:
            rx, line = ast.literal_eval(rest.strip())
            v = [int(x) for x in line[2:].split(",")]
        except (ValueError, SyntaxError):
            continue
        if len(v) == 9:
            ev.append((float(rx), 1, "imu", tuple(v)))
    for ln in _lines(base + "-events.jsonl"):
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        t, d, name = e.get("t", e.get("mono")), e.get("data") or {}, e.get("name")
        if t is None or not isinstance(d, dict):
            continue
        marks.append((e.get("wall"), t))
        if name == "crossing" and "slot" in d:
            ev.append((t, 0, "cross", (d["slot"], d.get("sector", 1), d.get("cu_ts"))))
        elif name == "cu_lane" and "slot" in d:
            ev.append((t, 0, "cu_lane", (d["slot"], d.get("sensor", 0))))
        elif name == "session":
            ev.append((t, 0, "session", d.get("state")))
        elif name == "track" and d.get("geometry"):
            track = d["geometry"]
        elif name in ("pit_in", "pit_out") and "slot" in d:
            pits.setdefault(d["slot"], []).append(t)
    if _file(base + "-state.jsonl").exists():
        prev = None
        for ln in _lines(base + "-state.jsonl"):
            i = ln.find('"mono": ')
            j = ln.find('"bots": [')
            if i < 0 or j < 0:
                continue
            if cars and ln.startswith('[]', j + 8) and prev == []:
                continue  # no bot, as before: nothing to tell the hub
            try:
                e = json.loads(ln)
            except ValueError:
                continue
            cars = cars or {c["slot"]: c["car"] for c in e.get("cars") or [] if c.get("car")}
            bots = [{k: b.get(k) for k in ("slot", "active", "driver", "applied", "requested", "lane_pending")} for b in e.get("bots") or []]
            if bots == prev and not any(b["active"] for b in bots):
                continue
            prev = bots
            ev.append((e["mono"], 2, "state", bots))
    ev.sort(key=lambda x: (x[0], x[1]))
    rec = {"name": Path(base).name, "ev": ev, "track": track, "pits": pits, "cars": cars, "marks": marks[:: max(1, len(marks) // 200)]}
    if cfile:
        cfile.parent.mkdir(parents=True, exist_ok=True)
        cfile.write_bytes(pickle.dumps(rec))
    return rec


def signals(base: str) -> dict[int, dict[str, np.ndarray]]:
    """What the hubs also said of each car's packets, by node (nothing in a recording from before 2026-12-23). `t`: arrival, as in `load`;
    `hub`: 0 the hub, 1 the listener; `seq`: the packet's number.
    dbm: t, hub, seq, dBm | mute: t, seq (numbers the car sent without a sample, its sensor silent) |
    vitals: t, chip in degrees C, failed reads since its boot | channel: t, hub, seq, dBm, rate, then its 128 values."""
    kinds = {"R": "dbm", "N": "mute", "V": "vitals", "P": "channel"}
    out: dict[int, dict[str, list]] = {}
    told: dict[int, str] = {}  # the last vitals of each node: both hubs hear them
    for ln in _lines(base + "-radio.txt"):
        rest = ln.partition(" ")[2]
        i = rest.find("'")
        if rest[i + 1:i + 2] not in kinds or rest[i + 2:i + 3] != ",":
            continue
        try:
            rx, line = ast.literal_eval(rest.strip())
            kind, *f = line.split(",")
            node = int(f[0] if kind == "N" else f[1])
            if kind == "R":
                row = [int(f[0]), int(f[2]), int(f[3])]
            elif kind == "N":
                row = [int(f[1])]
            elif kind == "V":
                if told.get(node) == f[2]:
                    continue
                told[node] = f[2]
                row = [float(f[3]), int(f[4])]
            else:
                row = [int(f[0]), *map(int, f[2:5]), *np.frombuffer(bytes.fromhex(f[5]), np.int8)]
                if len(row) != 132:
                    continue
        except (ValueError, SyntaxError, IndexError):
            continue
        out.setdefault(node, {k: [] for k in kinds.values()})[kinds[kind]].append([float(rx), *row])
    wide = {"dbm": 4, "mute": 2, "vitals": 3, "channel": 133}
    return {n: {k: np.array(v, float).reshape(-1, wide[k]) for k, v in d.items()} for n, d in out.items()}


# ---------------------------------------------------------------------------------------------- replay
def replay(rec: dict, p: Params, geo: dict, setup: Callable[[Hub], None] | None = None,
           probe: Callable[[float, Hub], None] | None = None) -> dict:
    """Feed the recording to a fresh Hub. -> {slot: arrays t, s (m, NaN = not published), v, conf, sigma, off, imu}.
    `setup(hub)` is called before the first record, `probe(t, hub)` after each tick (bench.py)."""
    now = [0.0]
    hub = Hub(p, clock=lambda: now[0])
    hub.set_map(geo)
    if setup:
        setup(hub)
    rows: dict[int, list] = {}
    nxt = None
    for t, _, kind, d in rec["ev"]:
        if nxt is None:
            nxt = t
        while nxt <= t:
            now[0] = nxt
            pub = {c["slot"]: c for c in hub.tick(nxt)}
            for slot, c in hub.cars.items():
                if c.locked:
                    q = pub.get(slot)
                    rows.setdefault(slot, []).append(
                        (nxt, q["s"] * hub.tm.L if q else math.nan, q["v"] if q else float(c.x[1]), q["conf"] if q else 0.0,
                         math.sqrt(c.P[0, 0]), bool(q and q["off"]), c.imu_active(nxt),
                         q.get("lane", -1) if q else -1))
            if probe:
                probe(nxt, hub)
            nxt += TICK
        now[0] = t
        if kind == "imu":
            hub.ingest(RawSample(d[0], d[1], d[2], d[3:6], d[6:9], t))
        elif kind == "cross":
            hub.crossing(d[0], d[1], t, d[2])
        elif kind == "cu_lane":
            hub.cu_lane(*d)
        elif kind == "session" and hasattr(hub, "session"):
            hub.session(d)
        elif kind == "state":
            hub.set_state({"bots": d})
    out = {}
    for slot, r in rows.items():
        a = np.array(r, dtype=float)
        out[slot] = {k: a[:, i] for i, k in enumerate(("t", "s", "v", "conf", "sigma", "off", "imu", "lane"))}
    return out


# ---------------------------------------------------------------------------------------------- truth
def _crossing_times(rec: dict) -> dict[int, list[float]]:
    """Finish-line crossings per slot at their own time: cu_ts + the smallest (arrival - cu_ts) of the CU clock's
    epoch - the CU's usual delay. The CU's clock restarts with each session start ("grid"); also taken as a new epoch:
    cu_ts going back, or (arrival - cu_ts) moving by more than any radio delay."""
    cr, grid = [], False
    for t, _, k, d in rec["ev"]:
        if k == "session" and d == "grid":
            grid = True
        elif k == "cross" and d[1] == 1:
            cr.append((t, d, grid))
            grid = False
    eps, ep, last, dl = [], [], None, None
    for t, (_, _, ts), grid in cr:
        if ts is not None:
            if last is None or grid or ts < last - 1000 or abs(t - ts / 1000 - dl) > 3.0:
                eps.append(([], []))
            last, dl = ts, t - ts / 1000
            eps[-1][0].append(t), eps[-1][1].append(dl)
        ep.append(len(eps) - 1)
    off = [_clock_offset(np.array(a), np.array(b)) for a, b in eps]
    out: dict[int, list[float]] = {}
    for (t, (slot, _, ts), _), k in zip(cr, ep):
        out.setdefault(slot, []).append(t - FIX_DELAY if ts is None else ts / 1000 + float(off[k](t)) - FIX_DELAY)
    return out


def _clock_offset(t: np.ndarray, d: np.ndarray, win: float = 150.0):
    """The offset host - device clock at any time, from (arrival, arrival - device time) pairs: the earliest arrivals
    within `win` s, the clocks' drift taken out. Two crystals drift: the CU's 90 ppm off the Mac on 2026-12-21, 65 ms in
    12 minutes = 20 cm at 3 m/s. One offset for the whole recording put that in the truth, as an error of the fusion."""
    o = np.argsort(t)
    t, d = t[o], d[o]
    b = np.floor((t - t[0]) / win).astype(int)
    lo = np.array([[t[b == k].mean(), d[b == k].min()] for k in np.unique(b) if (b == k).sum() >= 4])
    drift = float(np.clip(np.polyfit(lo[:, 0], lo[:, 1], 1)[0], -3e-4, 3e-4)) if len(lo) >= 3 else 0.0
    q = d - drift * (t - t[0])
    g = np.unique(np.concatenate([np.arange(t[0], t[-1], win / 5), t[-1:]]))
    m = np.array([q[np.searchsorted(t, x - win): np.searchsorted(t, x + win, side="right")].min() for x in g])
    return lambda x: np.interp(x, g, m) + drift * (np.asarray(x) - t[0])


def node_time(rx: np.ndarray, tn: np.ndarray) -> np.ndarray:
    """A node's samples on the host clock, from their arrival and the node's own time (s). The node clock restarts at
    each reboot: one offset per run of samples, the smallest (arrival - node time) of the run."""
    t, i0 = np.empty_like(tn), 0
    for i in range(1, len(tn) + 1):
        if i == len(tn) or tn[i] < tn[i - 1] or tn[i] - tn[i - 1] > 2.0:
            t[i0:i] = tn[i0:i] + _clock_offset(rx[i0:i], rx[i0:i] - tn[i0:i], 20.0)(rx[i0:i]) - 0.002
            i0 = i
    return t


def _gyro(rec: dict) -> dict[int, tuple[np.ndarray, np.ndarray]]:
    """Per node: (time on the host clock, yaw rate rad/s about the vertical: the mean acceleration while
    not turning)."""
    by: dict[int, list] = {}
    for t, _, k, d in rec["ev"]:
        if k == "imu":
            by.setdefault(d[0], []).append((t, d[2], d[3], d[4], d[5], d[6], d[7], d[8]))
    out = {}
    for node, rows in by.items():
        a = np.array(rows, dtype=float)
        t = node_time(a[:, 0], a[:, 1] / 1e6)
        calm = np.abs(a[:, 5:8]).max(axis=1) < 20 * 65.5  # not turning: the acceleration is gravity (plus what averages out)
        u = a[calm if calm.sum() > 50 else slice(None), 2:5].mean(axis=0)
        u /= np.linalg.norm(u)
        gz = np.radians(a[:, 5:8] @ u / 65.5)
        o = np.argsort(t, kind="stable")
        out[node] = (t[o], gz[o])
    return out


def _dtw(a: np.ndarray, b: np.ndarray, free_start: bool) -> np.ndarray:
    """Monotone alignment of the time series a on the map series b, the end pinned (the start too unless
    `free_start`). -> for each i the index j."""
    n, m = len(a), len(b)
    cost = np.abs(a[:, None] - b[None, :])
    D = np.empty((n, m))
    D[0] = cost[0] if free_start else np.cumsum(cost[0])
    for i in range(1, n):
        D[i] = cost[i] + np.minimum.accumulate(D[i - 1])
    j, path = m - 1, np.empty(n, dtype=int)
    path[-1] = j
    for i in range(n - 1, 0, -1):
        prev = D[i - 1][: j + 1]
        j = len(prev) - 1 - int(np.argmin(prev[::-1]))
        path[i - 1] = j
    return path


def _map_heading(tm: TrackMap, ds: float = 0.02) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    s = np.arange(0, tm.L + 1e-9, ds)
    k = np.array([tm.kap(None, x - BODY_LAG)[0] for x in s])
    return s, k, np.concatenate([[0], np.cumsum((k[1:] + k[:-1]) / 2 * ds)])


def _align(mh, t, w, t0, t1, pinned: bool, bias: float, dt: float = 0.05):
    """Truth for the samples (t, w) of one run ending at the crossing t1. -> (times, s, in-curve mask) or None."""
    s_grid, k, th_map = mh
    m = (t >= t0) & (t <= t1)
    tt, ww = t[m], w[m] - bias
    if len(tt) < 20 or np.max(np.diff(tt)) > GAP_S or t1 - tt[-1] > GAP_S or (pinned and tt[0] - t0 > GAP_S):
        return None
    th = np.concatenate([[0], np.cumsum((ww[1:] + ww[:-1]) / 2 * np.diff(tt))])
    th += th_map[-1] - th[-1]  # the heading at the line is the map's
    if pinned:
        err = th[0] - th_map[0]
        if abs(err) > math.radians(30):
            return None  # the heading does not close the lap: the car was handled, or samples are missing
        th -= err * (tt[-1] - tt) / (tt[-1] - tt[0])
    tg = np.arange(t1, tt[0], -dt)[::-1]
    thg = np.interp(tg, tt, th)
    j = _dtw(thg, th_map, not pinned)
    s = s_grid[j]
    resid = np.abs(thg - th_map[j])
    curve = (np.abs(k[j]) > CURVE_KAPPA) & (resid < math.radians(12))
    if not curve.any():
        return None
    if not pinned:  # before the first curve seen nothing tells where the car is
        first = int(np.argmax(curve))
        tg, s, curve = tg[first:], s[first:], curve[first:]
    anchor = curve.copy()
    anchor[-1] = True
    if pinned:
        anchor[0] = True
        s[0] = 0.0
    s[-1] = tm_L = s_grid[-1]
    s_true = np.interp(tg, tg[anchor], s[anchor])
    if np.max(np.diff(s_true) / dt, initial=0.0) > 7.0:
        return None  # a jump in the alignment: not a usable truth
    return tg, np.minimum(s_true, tm_L), curve


def truth(rec: dict, tm: TrackMap, node_slots: dict[str, int]) -> dict:
    """-> {slot: {"cross": [(t, kind)], "curve_t", "curve_s", "curve_good" arrays, "seg": [...], "back": [(t, silence)]}}.
    `kind` of a crossing = of the lap it ends: "good", "odd" or "noimu" (no sample in the last second before the line)."""
    cross, gyro, mh = _crossing_times(rec), _gyro(rec), _map_heading(tm)
    slot_node = {s: int(n) for n, s in node_slots.items()}
    out = {}
    for slot, cs in cross.items():
        t, w = gyro.get(slot_node.get(slot), (np.array([]), np.array([])))
        gaps = np.flatnonzero(np.diff(t) > GAP_S)  # the node comes back at t[g + 1]
        back = [(float(t[g + 1]), float(t[g + 1] - t[g])) for g in gaps]
        pits = rec["pits"].get(slot, [])
        laps = []  # (a, b, holes)
        res = {"cross": [], "seg": [], "back": [b for b in back if b[1] >= OFF_S]}
        for a, b in zip(cs, cs[1:]):  # the first crossing is what locks the car: no estimate to score
            if any(a - 1 <= x <= b + 1 for x in pits):
                continue
            i = bisect.bisect_left(t, b)
            if not len(t) or i == 0 or b - t[i - 1] > 1.0:
                res["cross"].append((b, "noimu"))
                continue
            j = bisect.bisect_right(t, a)
            holes = [tb for tb, _ in back if a < tb <= b] + ([t[j]] if j >= len(t) or t[j] - a > GAP_S else [])
            laps.append((a, b, max(holes) if holes else None))
        clean = [b - a for a, b, h in laps if h is None]
        med = float(np.median(clean)) if clean else math.nan
        closed = []
        for a, b, h in laps:
            if h is None:
                m = (t >= a) & (t <= b)
                closed.append((float(np.sum((w[m][1:] + w[m][:-1]) / 2 * np.diff(t[m]))) - mh[2][-1]) / (b - a))
        bias = float(np.median(closed)) if closed else 0.0
        ct, cs_, cg = [], [], []
        for a, b, h in laps:
            good = h is None and abs(b - a - med) <= LAP_BAND * med
            r = _align(mh, t, w, a if h is None else h, b, h is None, 0.0 if h is None else bias)
            if good and r is None:
                good = False  # the heading does not close: not a lap on the racing line
            res["cross"].append((b, "good" if good else "odd"))
            if r is None:
                continue
            tg, s, curve = r
            ct.append(tg[curve]), cs_.append(s[curve]), cg.append(np.full(int(curve.sum()), good))
            res["seg"].append((float(tg[0]), b, h is None, tg, s, good))
        res["cross"].sort()
        res["curve_t"], res["curve_s"] = (np.concatenate(x) if x else np.array([]) for x in (ct, cs_))
        res["curve_good"] = np.concatenate(cg) if cg else np.array([], dtype=bool)
        res["gyro_bias"], res["lap_med"] = bias, med
        out[slot] = res
    return out


# ---------------------------------------------------------------------------------------------- score
def _at(tr: dict, times: np.ndarray, L: float) -> tuple[np.ndarray, np.ndarray]:
    """What was published at each time: the last tick before it, carried on at its speed. -> (s, conf)."""
    i = np.searchsorted(tr["t"], times, side="right") - 1
    ok = (i >= 0) & (times - tr["t"][np.maximum(i, 0)] < 2 * TICK)
    i = np.maximum(i, 0)
    s = (tr["s"][i] + tr["v"][i] * (times - tr["t"][i])) % L
    s[~ok] = np.nan
    return s, np.where(ok & ~np.isnan(s), tr["conf"][i], 0.0)


def cost(err: np.ndarray, conf: np.ndarray) -> np.ndarray:
    """One figure per truth point, in metres: the error (capped at 2 m) of a position the bots would use, and
    GOOD_M for a position they would ignore (confidence under CONF_MIN, or none): "I do not know" costs as much as
    being half a metre off, and much less than being sure of a wrong place."""
    e = np.minimum(np.abs(np.nan_to_num(err, nan=99.0)), 2.0)
    return np.where(conf >= CONF_MIN, e, GOOD_M)


def score(trace: dict, tru: dict, L: float) -> dict:
    """Per slot: the figures of the report and the raw per-point costs (for the optimizer)."""
    wrap = lambda d: (d + L / 2) % L - L / 2  # noqa: E731
    out = {}
    for slot, tt in tru.items():
        tr = trace.get(slot)
        if tr is None or not len(tr["t"]):
            continue
        r: dict = {}
        ct = np.array([c[0] for c in tt["cross"]])
        kinds = np.array([c[1] for c in tt["cross"]])
        s, conf = _at(tr, ct, L) if len(ct) else (np.array([]), np.array([]))
        e = wrap(s)
        r["cross_t"], r["cross_err"], r["cross_conf"], r["cross_kind"] = ct, e, conf, kinds
        r["cross_cost"] = cost(e, conf)
        s, conf = _at(tr, tt["curve_t"], L) if len(tt["curve_t"]) else (np.array([]), np.array([]))
        ec = wrap(s - tt["curve_s"])
        r["curve_err"], r["curve_conf"], r["curve_cost"], r["curve_good"] = ec, conf, cost(ec, conf), tt["curve_good"]
        # relocalisation: from the node's return after a silence to the estimate being right (and used) for good
        reloc = []
        for t_back, _ in tt["back"]:
            seg = next((g for g in tt["seg"] if not g[2] and abs(g[0] - t_back) < 30 and g[0] >= t_back - 0.1 and
                        not any(t_back < b2 < g[1] for b2, _ in tt["back"])), None)
            if seg is None:
                continue
            _, t1, _, tg, st, _ = seg
            s, conf = _at(tr, tg, L)
            bad = ~((np.abs(np.nan_to_num(wrap(s - st), nan=99.0)) < GOOD_M) & (conf >= CONF_MIN))
            last_bad = np.flatnonzero(bad)
            t_ok = t1 if len(last_bad) and last_bad[-1] == len(tg) - 1 else (tg[last_bad[-1] + 1] if len(last_bad) else tg[0])
            reloc.append((t_ok - t_back, t1 - t_back, t_ok < t1 - 1e-6))
        r["reloc"] = reloc
        drive = tr["imu"] > 0
        r["drive_s"] = float(drive.sum() * TICK)
        r["lowconf_share"] = float(((tr["conf"] < CONF_MIN) & drive).sum() / max(1, drive.sum()))
        # a ghost: published, not marked off, though no IMU sample for over a second and no crossing either
        r["ghost_s"] = float(((tr["imu"] == 0) & ~np.isnan(tr["s"]) & (tr["off"] == 0) & (tr["conf"] >= CONF_MIN)).sum() * TICK)
        out[slot] = r
    return out


SETS = ("good", "odd")


def _parts(rs: list[dict]) -> dict[str, np.ndarray]:
    """The per-point costs of one car, by set and kind of truth."""
    cat = lambda k: np.concatenate([np.atleast_1d(r[k]) for r in rs])  # noqa: E731
    kind, good = cat("cross_kind"), cat("curve_good").astype(bool)
    return {"good_cross": cat("cross_cost")[kind == "good"], "good_curve": cat("curve_cost")[good],
            "odd_cross": cat("cross_cost")[kind == "odd"], "odd_curve": cat("curve_cost")[~good]}


def summary(scores: list[dict]) -> dict:
    """Pool the per-recording scores per slot. -> {slot: figures}."""
    out = {}
    q = lambda a, p: float(np.percentile(a, p)) if len(a) else math.nan  # noqa: E731
    mean = lambda a: float(np.mean(a)) if len(a) else math.nan  # noqa: E731
    for slot in sorted({s for sc in scores for s in sc}):
        rs = [sc[slot] for sc in scores if slot in sc]
        cat = lambda k: np.concatenate([np.atleast_1d(r[k]) for r in rs])  # noqa: E731
        e, conf, kind = np.abs(np.nan_to_num(cat("cross_err"), nan=99.0)), cat("cross_conf"), cat("cross_kind")
        ec, cc, cgood = np.abs(np.nan_to_num(cat("curve_err"), nan=99.0)), cat("curve_conf"), cat("curve_good").astype(bool)
        reloc = [x for r in rs for x in r["reloc"]]
        d = {"lowconf": sum(r["lowconf_share"] * r["drive_s"] for r in rs) / max(1e-9, sum(r["drive_s"] for r in rs)),
             "ghost_s": sum(r["ghost_s"] for r in rs), "n_noimu": int((kind == "noimu").sum()),
             "n_reloc": len(reloc), "reloc_med": q(np.array([x[0] for x in reloc]), 50),
             "reloc_before_line": mean([x[2] for x in reloc])}
        for k in SETS:
            m, mc = kind == k, cgood == (k == "good")
            d.update({f"{k}_n": int(m.sum()), f"{k}_med": q(e[m], 50), f"{k}_p90": q(e[m], 90),
                      f"{k}_right": mean((e[m] < GOOD_M) & (conf[m] >= CONF_MIN)),
                      f"{k}_sure_wrong": mean((e[m] >= GOOD_M) & (conf[m] >= CONF_MIN)),
                      f"{k}_curve_n": int(mc.sum()), f"{k}_curve_med": q(ec[mc], 50), f"{k}_curve_p90": q(ec[mc], 90),
                      f"{k}_curve_right": mean((ec[mc] < GOOD_M) & (cc[mc] >= CONF_MIN)),
                      f"{k}_curve_sure_wrong": mean((ec[mc] >= GOOD_M) & (cc[mc] >= CONF_MIN))})
        parts = [float(np.mean(x)) for x in _parts(rs).values() if len(x)]
        d["cost"] = sum(parts) / len(parts) if parts else math.nan
        out[slot] = d
    return out


def objective(scores: list[dict]) -> float:
    """The optimizer's figure (m): the mean cost of each of the four sets of truth points (good / odd laps, at the
    line / in the curves), all cars together, averaged: the many curve points do not outweigh the crossings, nor
    the good laps the odd ones."""
    parts = [_parts([sc[slot] for sc in scores if slot in sc]) for slot in sorted({s for sc in scores for s in sc})]
    sets = [np.concatenate([p[k] for p in parts]) for k in ("good_cross", "good_curve", "odd_cross", "odd_curve")] if parts else []
    means = [float(np.mean(x)) for x in sets if len(x)]
    return sum(means) / len(means) if means else math.nan


def table(summ: dict, names: dict[int, str] | None = None) -> str:
    """At the line: median / p90 of |error| in m, then the share right (within GOOD_M and used) / sure of a wrong place."""
    f = lambda x, n=2: "-" if x != x else f"{x:.{n}f}"  # noqa: E731
    pc = lambda x: "-" if x != x else f"{100 * x:.0f}%"  # noqa: E731
    h = ("car", "GOOD line med/p90 m (n)", "right/sure-wrong", "curves med/p90", "right/s-w", "ODD line med/p90 m (n)", "right/sure-wrong",
         "curves med/p90", "right/s-w", "reloc med s (n)", "before line", "conf<0.3", "ghost s", "no-IMU laps", "cost")
    rows = [h]
    for slot, d in summ.items():
        r = [(names or {}).get(slot, f"slot {slot}")]
        for k in SETS:
            r += [f"{f(d[k + '_med'])}/{f(d[k + '_p90'])} ({d[k + '_n']})", f"{pc(d[k + '_right'])}/{pc(d[k + '_sure_wrong'])}",
                  f"{f(d[k + '_curve_med'])}/{f(d[k + '_curve_p90'])}", f"{pc(d[k + '_curve_right'])}/{pc(d[k + '_curve_sure_wrong'])}"]
        r += [f"{f(d['reloc_med'], 1)} ({d['n_reloc']})", pc(d["reloc_before_line"]), pc(d["lowconf"]), f(d["ghost_s"], 0),
              str(d["n_noimu"]), f(d["cost"], 3)]
        rows.append(tuple(r))
    w = [max(len(r[i]) for r in rows) for i in range(len(h))]
    return "\n".join("  ".join(c.ljust(w[i]) for i, c in enumerate(r)) for r in rows)


# ---------------------------------------------------------------------------------------------- run
def evaluate(recs: list[dict], geo: dict, overrides: dict | None = None, base_params: dict | None = None,
             sheets: dict | None = None) -> list[dict]:
    """Replay and score each recording with the code's defaults + `base_params` + `overrides`."""
    out = []
    for rec in recs:
        p = Params()
        p.update({**(base_params or {}), **(overrides or {})})
        tm = TrackMap(rec["track"] or geo)
        tru = rec.setdefault("_truth", {}).get(json.dumps(p.node_slots, sort_keys=True))
        if tru is None:
            tru = rec["_truth"][json.dumps(p.node_slots, sort_keys=True)] = truth(rec, tm, p.node_slots)
        out.append(score(replay(rec, p, rec["track"] or geo, (lambda hub: hub.use_sheets(sheets)) if sheets else None), tru, tm.L))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rec", nargs="+", help="recording bases or folders")
    ap.add_argument("--track", help="geometry JSON for recordings with no `track` event (default: another recording's)")
    ap.add_argument("--params", default="{}", help="JSON (or a file) of parameter overrides; node_slots / axis_signs go here too")
    ap.add_argument("--cache", help="folder for the parsed recordings")
    ap.add_argument("--json", help="write the summary here")
    a = ap.parse_args()
    ov = json.loads(Path(a.params).read_text() if Path(a.params).exists() else a.params)
    recs = [load(b, a.cache) for b in bases(a.rec)]
    geo = json.loads(Path(a.track).read_text()) if a.track else next((r["track"] for r in recs if r["track"]), None)
    per = {}
    for rec in recs:
        sc = evaluate([rec], geo, ov)
        per[rec["name"]] = sc[0]
        print(f"\n== {rec['name']}  objective {objective(sc):.3f} m")
        print(table(summary(sc)))
    allsc = list(per.values())
    print(f"\n== all  objective {objective(allsc):.3f} m")
    print(table(summary(allsc)))
    if a.json:
        Path(a.json).write_text(json.dumps({"objective": objective(allsc), "all": summary(allsc),
                                            **{k: summary([v]) for k, v in per.items()}}, indent=1))


if __name__ == "__main__":
    main()
