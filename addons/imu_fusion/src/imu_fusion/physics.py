"""A car's physics, measured while it drives: the figures of tools/car_physics.py, computed sample by sample.

Per IMU node (samples already levelled and de-biased by inputs.Node), as car_physics.py defines them:
- curve passes: a run of yaw rate of one sign over W_OFF that reaches W_ON (yaw rate and lateral accel centred moving
  averages of 5 and 10 samples, so the live figures lag 5 samples); `pass_figures` measures it (shared with the tool);
- the shake (fast accel noise over its white-noise scale, mean of 20 samples): moving over 0.3, standing under 0.15;
- vibration: the fast noise of each accel axis and of the yaw rate, standing and moving outside the passes;
- gaps: the node's sample counter against its clock. Consistent = radio loss; seq + <= 3 with the clock 0.3 s+ on =
  the sensor dropped out (ESP alive); else the node rebooted: under 1 s of silence while moving = a power cut, 1 s+
  = an off, unless another node went silent within 0.3 s of it (the track's power). In a curve if a pass ended
  within 0.3 s before; its grip = the highest |a_y| of the last 40 samples;
- laps from RaceLab's lap events; human or bot from RaceLab's `who`, the car from its `cars[].car`.

What is known of a car is a state: per driver kind, fixed-bin histograms of each figure (mergeable: a session adds to
what was known before) and counters; per car, sums for vibration, reliability and calibration. Median, p95 and max,
and the median's 95 % interval (order statistics: ranks n/2 -/+ 0.98 sqrt(n)), come from the histograms. A state
is first seeded from the tool's file (`seed_state`), then grows with every session; over CAP_PASSES passes of a kind
(CAP_DRIVE_S of driving for the car-level figures) all of it halves, so that a car that changes is followed.
"""

from __future__ import annotations

import copy
import logging
import math
from collections import deque
from statistics import NormalDist
from typing import Any

import numpy as np

from .vibration import D2_MAD

log = logging.getLogger(__name__)

SCHEMA = 1
G = 9.80665
W_ON, W_OFF = 1.5, 0.6  # rad/s
ANGLE_MIN, ANGLE_USE = 40.0, 80.0  # deg: a shorter run is no pass; the figures use passes over ANGLE_USE
MAX_HOLE_S = 0.06  # a pass with a hole longer than this is not measured
R_SPLIT = 0.30  # m: inner / outer lane (R1: 0.248 / 0.347 m)
MOVING, STILL = 0.3, 0.15  # shake thresholds
SCALE_TOL = 0.15  # the absolute accelerations are trusted when the accel at rest reads g within 15 %
ACCEL_PCT = 15  # what they are known to, at best (car_physics.py: the lanes' radius spread reads 9-25 % high)
LAP_MAX_S = 30.0  # laps over this are left out of the median (a stop)
CAP_PASSES = 5000
CAP_DRIVE_S = 5 * 3600.0
OFF_DECIDE_S = 2.0  # an off is decided this long after its node came back (the other nodes have come back too)
BINS = {"lap_s": 0.01, "v": 0.01, "v_in": 0.01, "v_out": 0.01, "a": 0.05, "a_in": 0.05, "a_out": 0.05, "a_off": 0.05,
        "beta": 0.1, "osc": 0.002}
WHO = ("human", "bot")


def pass_figures(tt: np.ndarray, ww: np.ndarray, aa: np.ndarray) -> dict[str, float] | None:
    """One curve pass (time s, yaw rate rad/s of one sign, lateral accel m/s²) -> turned angle (deg), radius driven
    R = sum|a_y| / sum w² (m), speed v = sum|a_y| / sum|w|, grip held a_lat = mean|a_y|, peak, slide beta_max (deg: the
    body turning ahead of its path, path rate = sqrt(|a_y| / R)) and yaw oscillation, over the middle half of the turned
    angle. None: not measurable (short, holes, under ANGLE_MIN)."""
    if len(tt) < 10 or np.max(np.diff(tt)) > MAX_HOLE_S:
        return None
    dtt = np.gradient(tt)
    th = np.cumsum(np.abs(ww) * dtt)
    if th[-1] < math.radians(ANGLE_MIN):
        return None
    m = (th > 0.25 * th[-1]) & (th < 0.75 * th[-1])
    if m.sum() < 4:
        return None
    R = float(np.sum(np.abs(aa[m])) / np.sum(ww[m] ** 2))
    path = np.sqrt(np.abs(aa) / max(R, 0.05))
    beta = np.cumsum((np.abs(ww) - path) * dtt)
    return {"angle": math.degrees(th[-1]), "R": R, "v": float(np.sum(np.abs(aa[m])) / np.sum(np.abs(ww[m]))),
            "a_lat": float(np.mean(np.abs(aa[m]))), "a_peak": float(np.max(np.abs(aa))),
            "beta_max": math.degrees(float(np.max(beta[: max(1, len(beta) * 2 // 3)]))),
            "osc": float(np.std(np.abs(ww[m]) - path[m]) / np.mean(np.abs(ww[m])))}


# ------------------------------------------------------------ histograms: {"w": bin width, "c": {bin index: count}}

def hist(w: float) -> dict[str, Any]:
    return {"w": w, "c": {}}


def h_add(h: dict, x: float, k: float = 1.0) -> None:
    b = str(round(x / h["w"]))
    h["c"][b] = h["c"].get(b, 0.0) + k


def h_q(h: dict, *ps: float) -> list[float | None]:
    items = sorted((int(b), c) for b, c in h["c"].items() if c > 0)
    n = sum(c for _, c in items)
    out = []
    for p in ps:
        if not n:
            out.append(None)
            continue
        cum, x = 0.0, items[-1][0]
        for b, c in items:
            cum += c
            if cum >= p * n - 1e-9:
                x = b
                break
        out.append(round(x * h["w"], 4))
    return out


def h_n(h: dict) -> float:
    return sum(h["c"].values())


def h_stats(h: dict) -> dict[str, Any]:
    """{value: the median, ci95: half-width of its 95 % interval, n} (as car_physics.boot: no interval under 3)."""
    n = h_n(h)
    if n < 0.5:
        return {"value": None, "ci95": None, "n": 0}
    d = 0.98 / math.sqrt(n)
    med, lo, hi = h_q(h, 0.5, max(0.0, 0.5 - d), min(1.0, 0.5 + d))
    return {"value": med, "ci95": round((hi - lo) / 2, 3) if n >= 3 else None, "n": round(n)}


def h_share_over(h: dict, x: float) -> float | None:
    n = h_n(h)
    return round(sum(c for b, c in h["c"].items() if int(b) * h["w"] > x) / n, 3) if n else None


# ------------------------------------------------------------ the state of a car

def _block() -> dict[str, Any]:
    return {"laps": 0, "lap_best_s": None, "drive_s": 0.0, "passes": 0, "offs": 0, "offs_in_curve": 0,
            **{k: hist(w) for k, w in BINS.items()}}


def new_state() -> dict[str, Any]:
    return {"schema": SCHEMA, "seed": None, "human": _block(), "bot": _block(),
            # vib_*: [samples, sum of the x / y / z accel noise, sum of the yaw-rate noise]; rest_g: sum of |a| standing
            "car": {"vib_rest": [0.0] * 5, "vib_move": [0.0] * 5, "drive_s": 0.0, "cuts": 0, "drops": 0, "samples": 0,
                    "span_s": 0.0, "rest_n": 0, "rest_g": 0.0, "tilt_deg": None}}


def merge(a: dict, b: dict) -> dict:
    """What `a` knew plus what `b` measured (b's newest tilt; a's seed)."""
    out = {}
    for k in a.keys() | b.keys():
        x, y = a.get(k), b.get(k)
        if x is None or y is None:
            out[k] = copy.deepcopy(x if y is None else y)
        elif k == "lap_best_s":
            out[k] = min(x, y)
        elif k in ("schema", "seed"):
            out[k] = x
        elif k == "tilt_deg":
            out[k] = y
        elif isinstance(x, dict) and "c" in x:
            out[k] = {"w": x["w"], "c": {i: x["c"].get(i, 0.0) + y["c"].get(i, 0.0) for i in x["c"].keys() | y["c"].keys()}}
        elif isinstance(x, dict):
            out[k] = merge(x, y)
        elif isinstance(x, list):
            out[k] = [p + q for p, q in zip(x, y)]
        else:
            out[k] = x + y
    return out


def _halve(d: dict) -> None:
    for k, v in d.items():
        if k in ("lap_best_s", "tilt_deg", "w"):
            continue
        if isinstance(v, dict):
            _halve(v)
        elif isinstance(v, list):
            d[k] = [x / 2 for x in v]
        elif isinstance(v, (int, float)):
            d[k] = v / 2


def decay(state: dict) -> dict:
    state = copy.deepcopy(state)
    for who in WHO:
        if state[who]["passes"] > CAP_PASSES:
            _halve(state[who])
    if state["car"]["drive_s"] > CAP_DRIVE_S:
        _halve(state["car"])
    return state


# ------------------------------------------------------------ figures (the shape of car_physics.py's output)

def figures(state: dict) -> dict[str, Any]:
    out: dict[str, Any] = {"schema": SCHEMA, "seed": state.get("seed")}
    for who in WHO:
        b = state[who]
        if b["passes"] < 0.5:
            continue
        v95, vmax = h_q(b["v"], 0.95, 0.995)
        a95, amax = h_q(b["a"], 0.95, 0.995)
        laps, offs = round(b["laps"]), round(b["offs"])
        out[who] = {
            "laps": laps, "lap_best_s": b["lap_best_s"], "lap_median_s": h_q(b["lap_s"], 0.5)[0],
            "drive_min": round(b["drive_s"] / 60, 1), "curve_passes": round(b["passes"]),
            "curve_speed_ms": {**h_stats(b["v"]), "p95": v95, "max": vmax},
            "grip_held_ms2": {**h_stats(b["a"]), "p95": a95, "max": amax},
            "grip_by_radius": {side: {**h_stats(b[f"a_{k}"]), "v_median": h_q(b[f"v_{k}"], 0.5)[0]}
                               for side, k in (("inner", "in"), ("outer", "out"))},
            "slide_beta_deg": {**h_stats(b["beta"]), "p90": h_q(b["beta"], 0.9)[0],
                               "share_over_10deg": h_share_over(b["beta"], 10.0)},
            "yaw_oscillation": h_stats(b["osc"]),
            "offs": offs, "offs_per_lap": round(b["offs"] / max(1.0, b["laps"]), 3),
            "offs_in_curve": round(b["offs_in_curve"]), "a_lat_before_off_ms2": h_stats(b["a_off"]),
        }
    c = state["car"]
    mean = lambda acc, nd: [round(x / acc[0], nd) for x in acc[1:]] if acc[0] else [None] * 4  # noqa: E731
    rest, move = mean(c["vib_rest"], 3), mean(c["vib_move"], 3)
    drive_min = c["drive_s"] / 60
    rest_g = round(c["rest_g"] / c["rest_n"], 2) if c["rest_n"] else None
    out["vibration"] = {"rest_accel_xyz_ms2": None if rest[0] is None else rest[:3], "rest_yaw_rad_s": rest[3],
                        "moving_accel_xyz_ms2": None if move[0] is None else move[:3], "moving_yaw_rad_s": move[3]}
    out["reliability"] = {"drive_min": round(drive_min, 1),
                          "power_cuts_per_min": round(c["cuts"] / drive_min, 2) if drive_min else None,
                          "sensor_dropouts_per_min": round(c["drops"] / drive_min, 2) if drive_min else None,
                          "samples_per_s": round(c["samples"] / c["span_s"], 1) if c["span_s"] else None}
    out["calibration"] = {"rest_accel_ms2": rest_g, "tilt_deg": c["tilt_deg"],
                          "scale_ok": rest_g is not None and abs(rest_g / G - 1) <= SCALE_TOL}
    out["accuracy"] = {"accel_pct": ACCEL_PCT, "speed_pct": ACCEL_PCT,
                       "note": "absolute accelerations and speeds are known to about 15 % (sensor scale); the ci95 of "
                               "each median is its statistical uncertainty only. scale_ok false: the accel at rest is "
                               "over 15 % off g, absolute figures not to be trusted"}
    return out


def summary(data: dict) -> dict[str, Any]:
    """The headline figures (garage.list): of the driver kind with the most curve passes."""
    basis = max(WHO, key=lambda w: (data.get(w) or {}).get("curve_passes", 0))
    d, rel = data.get(basis) or {}, data.get("reliability") or {}
    pick = lambda f, *ks: {k: (d.get(f) or {}).get(k) for k in ks}  # noqa: E731
    return {"basis": basis if d else None, "laps": d.get("laps", 0), "curve_passes": d.get("curve_passes", 0),
            "drive_min": rel.get("drive_min"), "lap_best_s": d.get("lap_best_s"),
            "grip_held_ms2": pick("grip_held_ms2", "value", "ci95", "p95"),
            "curve_speed_ms": pick("curve_speed_ms", "value", "ci95", "p95"),
            "slide_beta_p90_deg": (d.get("slide_beta_deg") or {}).get("p90"), "offs_per_lap": d.get("offs_per_lap"),
            "a_lat_before_off_ms2": pick("a_lat_before_off_ms2", "value", "ci95", "n"),
            "power_cuts_per_min": rel.get("power_cuts_per_min"),
            "sensor_dropouts_per_min": rel.get("sensor_dropouts_per_min"),
            "scale_ok": (data.get("calibration") or {}).get("scale_ok")}


# ------------------------------------------------------------ seed: car_physics.py's file as a first state

def _fill(h: dict, n: float, qf) -> None:
    """n pseudo-values at the quantiles (k + 0.5) / n of `qf`."""
    n = int(round(n or 0))
    for k in range(n):
        h_add(h, qf((k + 0.5) / n))


def _points(pts: list[tuple[float, float]], shift: float = 0.0, floor: float | None = 0.0):
    ps, xs = zip(*sorted(pts))
    xs = np.maximum.accumulate(np.array(xs, float) + shift)
    if floor is not None:
        xs = np.maximum(xs, floor)
    return lambda p: float(np.interp(p, ps, xs))


def _spread(f: dict) -> list[tuple[float, float]]:
    """A figure's median / p95 / max as quantiles, its 95 % interval around the median (ranks n/2 -/+ 0.98 sqrt(n));
    below the median taken symmetric (unknown)."""
    v, p95, mx = f["value"], f.get("p95") or f["value"], f.get("max") or f.get("p95") or f["value"]
    pts = [(0.0, 2 * v - mx), (0.05, 2 * v - p95), (0.5, v), (0.95, p95), (0.995, mx), (1.0, mx)]
    if f.get("ci95") and (f.get("n") or 0) >= 3:
        d = 0.98 / math.sqrt(f["n"])
        pts += [(0.5 - d, v - f["ci95"]), (0.5 + d, v + f["ci95"])]
    return pts


def _normal(f: dict):
    """A median known with its 95 % interval only: normal, of the spread that gives that interval over n."""
    v, ci, n = f.get("value"), f.get("ci95"), f.get("n") or 0
    if not ci or n < 3:
        return lambda p: v
    return NormalDist(v, max(1e-6, ci * math.sqrt(n) / (1.96 * 1.2533))).inv_cdf


def seed_state(doc: dict) -> dict | None:
    """A state from car_physics.py's file (~/.racelab/cars/physics/<car>.json). The file has summaries only: each
    figure becomes n pseudo-values through its median, p95 and max (symmetric below the median), or a normal of its
    interval. None: not such a file."""
    # ponytail: pseudo-values, not the passes; rerunning the tool's analysis into histograms would be exact
    try:
        s = new_state()
        for who in WHO:
            d = doc.get(who)
            if not isinstance(d, dict):
                continue
            b, n = s[who], d["curve_passes"]
            b.update(laps=d["laps"], lap_best_s=d.get("lap_best_s"), drive_s=60.0 * d["drive_min"], passes=n,
                     offs=d["offs"], offs_in_curve=d["offs_in_curve"])
            if d.get("lap_best_s") and d.get("lap_median_s"):
                best, med = d["lap_best_s"], d["lap_median_s"]
                _fill(b["lap_s"], d["laps"], _points([(0.0, best), (0.5, med), (1.0, 2 * med - best)]))
            v, a = d["curve_speed_ms"], d["grip_held_ms2"]
            _fill(b["v"], n, _points(_spread(v)))
            _fill(b["a"], n, _points(_spread(a)))
            for side, k in (("inner", "in"), ("outer", "out")):
                r = d["grip_by_radius"][side]
                if r.get("value") is not None:
                    _fill(b[f"a_{k}"], r["n"], _points(_spread(a), r["value"] - a["value"]))
                    _fill(b[f"v_{k}"], r["n"], _points(_spread(v), (r.get("v_median") or v["value"]) - v["value"]))
            sb = d["slide_beta_deg"]
            bv, p90, share = sb["value"], sb.get("p90") or sb["value"], sb.get("share_over_10deg") or 0.0
            top = [(1 - share, 10.0), (1.0, 20.0)] if share > 0 else [(1.0, 2 * p90 - bv)]  # the tail: not known
            _fill(b["beta"], n, _points([(0.1, 2 * bv - p90), (0.5, bv), (0.9, p90), *top], floor=None))
            _fill(b["osc"], n, _normal(d["yaw_oscillation"]))
            off = d["a_lat_before_off_ms2"]
            if off.get("value") is not None:
                _fill(b["a_off"], off["n"], _normal(off))
        c, rel, vib, cal = s["car"], doc["reliability"], doc.get("vibration") or {}, doc.get("calibration") or {}
        drive_s = 60.0 * rel["drive_min"]
        w = drive_s * (rel.get("samples_per_s") or 100.0)
        c.update(drive_s=drive_s, cuts=rel["power_cuts_per_min"] * rel["drive_min"],
                 drops=rel["sensor_dropouts_per_min"] * rel["drive_min"],
                 samples=(rel.get("samples_per_s") or 0.0) * drive_s, span_s=drive_s if rel.get("samples_per_s") else 0.0)
        for key, xyz, yaw in (("vib_rest", "rest_accel_xyz_ms2", "rest_yaw_rad_s"), ("vib_move", "moving_accel_xyz_ms2", "moving_yaw_rad_s")):
            if vib.get(xyz) and vib.get(yaw) is not None:
                c[key] = [w, *(x * w for x in vib[xyz]), vib[yaw] * w]
        if cal.get("rest_accel_ms2"):
            c.update(rest_n=1000, rest_g=1000 * cal["rest_accel_ms2"], tilt_deg=cal.get("tilt_deg"))
        s["seed"] = {"tool": doc.get("tool"), "date": doc.get("date"), "recordings": doc.get("recordings") or []}
        return s
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


# ------------------------------------------------------------ live: every IMU sample

class _Node:
    """One IMU node's running signals."""

    def __init__(self) -> None:
        self.last: tuple[int, int, float, float] | None = None  # (seq, t_us, rx, t) of the last sample
        self.a1: tuple | None = None
        self.a2: tuple | None = None
        self.d2: deque[float] = deque(maxlen=20)  # |second difference of the accel| / its white-noise scale
        self.shakes: deque[float] = deque(maxlen=50)  # the shake of the last samples: was it moving?
        self.buf: deque[tuple] = deque(maxlen=11)  # (t, wz, ay, a, gz, shake, car, who): the centred one is buf[5]
        self.ays: deque[float] = deque(maxlen=40)  # |centred a_y| of the last samples: the grip at an off
        self.run: list[tuple[float, float, float]] = []  # the curve pass being driven: (t, wz, a_y)
        self.sign, self.run_car, self.run_who = 0, "", "human"
        self.run_vib = [0.0] * 5  # its vibration: counted as "moving" unless it turns out to be a pass
        self.passes: deque[tuple[float, float]] = deque(maxlen=8)  # (t0, t1) of its last passes
        self.silences: deque[float] = deque(maxlen=8)  # arrival time each 1 s+ silence began


class Physics:
    """Feeds on the IMU samples, RaceLab's state (car and driver kind per slot) and its lap events; `take()` hands
    what was measured since the last call, per garage car (a state to `merge` into what was known)."""

    def __init__(self) -> None:
        self.nodes: dict[int, _Node] = {}
        self.delta: dict[str, dict] = {}
        self.car_of: dict[int, str] = {}  # slot -> garage car
        self.who_of: dict[int, str] = {}  # slot -> "human" | "bot"
        self.pending: list[tuple] = []  # offs to decide: (at rx, node, t, rx, car, who, a_lat)
        self._broken = False

    def use_drivers(self, drivers: list[dict]) -> None:
        """RaceLab's drivers config (meta.drivers): the car of each slot, when the state does not say it."""
        for d in drivers or []:
            if isinstance(d, dict) and isinstance(d.get("slot"), int):
                self.car_of[d["slot"]] = str(d.get("car") or "").strip()

    def set_state(self, state: dict) -> None:
        for c in state.get("cars") or []:
            if isinstance(c, dict) and isinstance(c.get("car"), str) and isinstance(c.get("slot"), int):
                self.car_of[c["slot"]] = c["car"].strip()
        if isinstance(state.get("who"), list):  # a game pad's car is a person's, though RaceLab drives it (`driven_by` says "bot")
            self.who_of = {i: "bot" if w in ("computer", "program") else "human" for i, w in enumerate(state["who"])}
        elif isinstance(state.get("driven_by"), list):  # an older RaceLab
            self.who_of = {i: "bot" if w == "bot" else "human" for i, w in enumerate(state["driven_by"])}

    def _st(self, car: str) -> dict | None:
        return self.delta.setdefault(car, new_state()) if car else None

    def take(self) -> dict[str, dict]:
        out, self.delta = self.delta, {}
        return out

    def lap(self, slot: int, ms: Any) -> None:
        st = self._st(self.car_of.get(slot, ""))
        if st is None or not isinstance(ms, (int, float)) or ms <= 0:
            return
        b, s = st[self.who_of.get(slot, "human")], ms / 1000
        b["laps"] += 1
        b["lap_best_s"] = s if b["lap_best_s"] is None else min(b["lap_best_s"], s)
        if s < LAP_MAX_S:
            h_add(b["lap_s"], s)

    def sample(self, node: int, raw: Any, t: float, a: tuple, g: tuple, slot: int | None, up: tuple | None = None) -> None:
        """One levelled sample (accel m/s², gyro rad/s de-biased) of `node`; `raw` its RawSample (seq, t_us, rx)."""
        if self._broken:
            return
        try:
            self._sample(node, raw, t, a, g, slot, up)
        except Exception:  # never at the cost of the positions
            self._broken = True
            log.exception("car physics stopped")

    def _sample(self, node: int, raw: Any, t: float, a: tuple, g: tuple, slot: int | None, up: tuple | None) -> None:
        n = self.nodes.setdefault(node, _Node())
        car = self.car_of.get(slot, "") if slot is not None else ""
        who = self.who_of.get(slot, "human") if slot is not None else "human"
        st = self._st(car)
        dt = 0.01
        if n.last is not None:
            drx, dt = raw.rx - n.last[2], t - n.last[3]
            if drx > 0.2:
                self._gap(node, n, raw, drx, st, car, who)
            if st is not None and drx < 1.0:
                st["car"]["span_s"] += drx
        n.last = (raw.seq, raw.t_us, raw.rx, t)
        if n.a2 is not None:
            n.d2.append(math.sqrt(sum((x - 2 * y + z) ** 2 for x, y, z in zip(a, n.a1, n.a2))) / D2_MAD)
        n.a1, n.a2 = a, n.a1
        shake = sum(n.d2) / len(n.d2) if n.d2 else 9.9
        n.shakes.append(shake)
        if st is not None:
            c = st["car"]
            c["samples"] += 1
            if shake > MOVING and dt < 0.1:
                st[who]["drive_s"] += 0.01
                c["drive_s"] += 0.01
            if shake < STILL and math.sqrt(sum(x * x for x in g)) < 0.1:
                c["rest_n"] += 1
                c["rest_g"] += math.sqrt(sum(x * x for x in a))
                if up is not None:
                    c["tilt_deg"] = round(math.degrees(math.acos(max(-1.0, min(1.0, up[2])))), 1)
        n.buf.append((t, g[2], a[1], a, g[2], shake, car, who))
        if len(n.buf) == 11:
            self._centred(n)
        if self.pending and raw.rx >= self.pending[0][0]:
            self._decide(raw.rx)

    def _centred(self, n: _Node) -> None:
        b = list(n.buf)
        t, _, _, a, gz, shake, car, who = b[5]
        wz = sum(x[1] for x in b[3:8]) / 5  # as car_physics: ma(gz, 5), ma(ay, 10) centred ("same")
        ays = sum(x[2] for x in b[0:10]) / 10
        n.ays.append(abs(ays))
        # the pass being driven
        s = 1 if wz > 0 else -1
        if n.run and (s != n.sign or abs(wz) <= W_OFF):
            self._close(n)
        if abs(wz) > W_OFF:
            if not n.run:
                n.sign, n.run_car, n.run_who = s, car, who
            n.run.append((t, wz, ays))
        # vibration: the fast noise at this sample, standing / moving (outside the passes)
        st = self._st(car)
        if st is None or b[6][0] - t >= 0.015:
            return
        a0, a1 = b[3][3], b[4][3]
        vib = [1.0, *(abs(x - 2 * y + z) / D2_MAD for x, y, z in zip(a, a1, a0)), abs(gz - 2 * b[4][4] + b[3][4]) / D2_MAD]
        if shake < STILL and abs(gz) < 0.1:
            acc = st["car"]["vib_rest"]
        elif shake > MOVING:
            acc = n.run_vib if n.run else st["car"]["vib_move"]
        else:
            return
        for i, x in enumerate(vib):
            acc[i] += x

    def _close(self, n: _Node) -> None:
        run, vib, n.run, n.run_vib = n.run, n.run_vib, [], [0.0] * 5
        f = None
        if max(abs(w) for _, w, _ in run) > W_ON:
            arr = np.array(run)
            f = pass_figures(arr[:, 0], arr[:, 1], arr[:, 2])
        st = self._st(n.run_car)
        if f is None:  # not a pass: its samples were driving outside the curves
            if st is not None:
                st["car"]["vib_move"] = [x + y for x, y in zip(st["car"]["vib_move"], vib)]
            return
        n.passes.append((run[0][0], run[-1][0]))
        if st is None or f["angle"] <= ANGLE_USE:
            return
        b, side = st[n.run_who], "in" if f["R"] < R_SPLIT else "out"
        b["passes"] += 1
        for k, x in (("v", f["v"]), ("a", f["a_lat"]), (f"a_{side}", f["a_lat"]), (f"v_{side}", f["v"]),
                     ("beta", f["beta_max"]), ("osc", f["osc"])):
            h_add(b[k], x)

    def _gap(self, node: int, n: _Node, raw: Any, drx: float, st: dict | None, car: str, who: str) -> None:
        seq0, tus0, rx0, t0 = n.last
        dseq = (raw.seq - seq0) % 65536
        dt = (raw.t_us - tus0) % 2 ** 32 / 1e6
        consistent = abs(dseq * 0.01 - dt) <= max(0.05, 0.05 * dt)
        dropout = not consistent and dseq <= 3 and 0.3 <= dt < 30
        was_moving = sum(n.shakes) / len(n.shakes) > MOVING if n.shakes else False
        if drx > 1.0:
            n.silences.append(rx0)
        if st is None:
            return
        if dropout:
            st["car"]["drops"] += was_moving
        elif not consistent and was_moving:
            if drx < 1.0:
                st["car"]["cuts"] += 1
            else:
                self.pending.append((raw.rx + OFF_DECIDE_S, node, t0, rx0, car, who, max(n.ays, default=0.0)))

    def _decide(self, now: float) -> None:
        due = [p for p in self.pending if p[0] <= now]
        self.pending = [p for p in self.pending if p[0] > now]
        for _, node, t0, rx0, car, who, a_lat in due:
            others = [s for m, o in self.nodes.items() if m != node for s in o.silences]
            others += [o.last[2] for m, o in self.nodes.items() if m != node and o.last and now - o.last[2] > 1.0]
            if any(abs(s - rx0) < 0.3 for s in others):
                continue  # the track's power, not this car
            b = self._st(car)[who]
            b["offs"] += 1
            if any(t1 > t0 - 0.3 and ta < t0 + 0.01 for ta, t1 in self.nodes[node].passes):
                b["offs_in_curve"] += 1
                h_add(b["a_off"], a_lat)
