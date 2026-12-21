"""Physical profile of each car from IMU recordings: grip and speed in curves, slides, vibration, reliability.

Recordings: bases of `<base>-radio.txt`, `-events.jsonl`, `-state.jsonl` (the external recorder), or RaceLab's own
session traces (the same files gzipped, `<base>-radio.txt.gz` ...). Never pass two recordings of the same time
(the IMU samples are deduplicated on (node, seq, t_us), the laps are not).

Method (per node):
- raw -> SI with the axis signs of the add-on's params; the node clock (t_us) is the time base (rx is batched);
- gaps: seq + 1 with t_us +0.5 s = the sensor dropped out (I2C, ESP still powered); seq consistent with t_us = radio
  loss; anything else = the node rebooted (a power cut). An off = a silence of 1 s+ ending in a reboot, the car moving
  just before, no other node silent at the same moment (that is the track's power);
- level: the median accel while standing (gyro quiet, no shake) is the vertical (as inputs.Node.level);
- curve passes: |yaw rate| > 1.5 rad/s, extended while > 0.6; in the middle half of the turned angle:
  R = sum|a_y| / sum w^2 (the radius driven), v = sum|a_y| / sum|w|, a_lat = mean |a_y|;
  slide: path yaw rate = sqrt(|a_y| / R), beta = integral of (|w| - path rate): the body turning ahead of its path;
- lateral accel scale: the two radius clusters (inner / outer lane, 0.248 / 0.347 m on R1) must be 0.099 m apart.

    python car_physics.py REC... [--fusion FUSION.jsonl...] [--out ~/.racelab/cars/physics] [--params imu_fusion.json]
"""

from __future__ import annotations

import argparse
import json
import math
import time
import zlib
from pathlib import Path

import numpy as np

G = 9.80665
D2_MAD = math.sqrt(6) * math.sqrt(2 / math.pi)
R_IN, R_OUT = 0.2475, 0.3466  # m, the lanes of a Carrera R1 curve (lane lengths 259.2 / 362.9 mm per 60 deg)


def lines(path: Path):
    """A text file, or its gzip (read to its end even while still being written)."""
    if path.exists():
        with open(path, encoding="utf-8", errors="replace") as f:
            yield from f
        return
    gz, d, buf = Path(str(path) + ".gz"), zlib.decompressobj(31), b""
    if not gz.exists():
        return
    with open(gz, "rb") as f:
        while chunk := f.read(1 << 22):
            buf += d.decompress(chunk)
            *ls, buf = buf.split(b"\n")
            yield from (x.decode(errors="replace") for x in ls)
    yield from (x.decode(errors="replace") for x in (buf + d.flush()).split(b"\n") if x)


def load(base: str) -> dict:
    imu, laps, spans = [], [], {}
    for ln in lines(Path(base + "-radio.txt")):
        i = ln.find("'I,")
        if i < 0:
            continue
        try:
            rx = float(ln[ln.find("[") + 1: ln.find(",", ln.find("["))])
            v = [int(x) for x in ln[i + 3: ln.rfind("'")].split(",")]
        except ValueError:
            continue
        if len(v) == 9:
            imu.append([rx] + v)
    for ln in lines(Path(base + "-events.jsonl")):
        if '"lap"' in ln:
            e = json.loads(ln)
            if e.get("name") == "lap":
                laps.append((e.get("t", e.get("mono")), e["data"]["slot"], e["data"].get("ms")))
    dec = json.JSONDecoder()
    for ln in lines(Path(base + "-state.jsonl")):
        i, j = ln.find('"mono": '), ln.find('"driven_by": ')
        if i < 0 or j < 0:
            continue
        t, by = float(dec.raw_decode(ln, i + 8)[0]), dec.raw_decode(ln, j + 13)[0]
        for slot, who in enumerate(by):
            sp = spans.setdefault(slot, [])
            if not sp or sp[-1][1] != who:
                sp.append((t, who))
    return {"name": Path(base).name, "imu": np.array(imu, dtype=float).reshape(-1, 10), "laps": laps, "spans": spans}


def driver_at(spans: list, t: float) -> str:
    i = np.searchsorted([x[0] for x in spans], t, side="right") - 1
    return spans[i][1] if spans and i >= 0 else "human"


def ma(x: np.ndarray, n: int) -> np.ndarray:
    return np.convolve(x, np.ones(n) / n, mode="same")


def rotation_to_z(u) -> np.ndarray:
    vx, vy, c = u[1], -u[0], u[2]
    f = 1.0 / (1.0 + c)
    return np.array([[1 - vy * vy * f, vx * vy * f, vy], [vx * vy * f, 1 - vx * vx * f, -vx], [-vy, vx, 1 - (vx * vx + vy * vy) * f]])


def node_signals(rows: np.ndarray, signs: list[int]) -> dict:
    """One node's samples of one recording -> time, levelled accel / gyro, gap classes."""
    rows = rows[np.argsort(rows[:, 0], kind="stable")]
    seq, tus = rows[:, 2], rows[:, 3]
    dseq = np.mod(np.diff(seq), 65536)
    dt = np.mod(np.diff(tus), 2 ** 32) / 1e6
    consistent = np.abs(dseq * 0.01 - dt) <= np.maximum(0.05, 0.05 * dt)
    dropout = ~consistent & (dseq <= 3) & (dt >= 0.3) & (dt < 30)
    reboot = ~consistent & ~dropout
    # time: node clock per boot run, offset by the smallest (arrival - node time) of the run
    t, i0, cuts = np.empty(len(rows)), 0, list(np.flatnonzero(reboot) + 1) + [len(rows)]
    for i1 in cuts:
        tn = (tus[i0:i1] - tus[i0]) % 2 ** 32 / 1e6
        t[i0:i1] = tn + np.min(rows[i0:i1, 0] - tn) - 0.002
        i0 = i1
    s = np.array(signs, dtype=float)
    a = rows[:, 4:7] * s[:3] / 8192 * G
    g = np.radians(rows[:, 7:10] * s[3:] / 65.5)
    d2 = np.zeros(len(a))
    d2[2:] = np.abs(np.linalg.norm(a[2:] - 2 * a[1:-1] + a[:-2], axis=1)) / D2_MAD
    shake = ma(d2, 20)
    gq = np.linalg.norm(g - np.median(g, axis=0), axis=1) < 0.1
    still = (shake < 0.15) & gq
    return {"rx": rows[:, 0], "t": t, "a": a, "g": g, "shake": shake, "still": still, "dt": np.append(dt, 0.01),
            "drx": np.append(np.diff(rows[:, 0]), 0.0), "dropout": np.append(dropout, False), "reboot": np.append(reboot, False),
            "radio_lost": int(np.sum((dseq[consistent] - 1).clip(0, 1000)))}


def passes(sig: dict) -> list[dict]:
    t, w, ay = sig["t"], sig["wz"], sig["ays"]
    out, n, i = [], len(t), 0
    big = np.abs(w) > 1.5
    while i < n:
        if not big[i]:
            i += 1
            continue
        sg, a, b = np.sign(w[i]), i, i
        while a > 0 and np.sign(w[a - 1]) == sg and abs(w[a - 1]) > 0.6:
            a -= 1
        while b < n - 1 and np.sign(w[b + 1]) == sg and abs(w[b + 1]) > 0.6:
            b += 1
        i = b + 1
        tt, ww, aa = t[a:b + 1], w[a:b + 1], ay[a:b + 1]
        if len(tt) < 10 or np.max(np.diff(tt)) > 0.06:
            continue
        dtt = np.gradient(tt)
        th = np.cumsum(np.abs(ww) * dtt)
        if th[-1] < math.radians(40):
            continue
        m = (th > 0.25 * th[-1]) & (th < 0.75 * th[-1])
        if m.sum() < 4:
            continue
        R = float(np.sum(np.abs(aa[m])) / np.sum(ww[m] ** 2))
        path = np.sqrt(np.abs(aa) / max(R, 0.05))
        beta = np.cumsum((np.abs(ww) - path) * dtt)
        out.append({"t0": float(tt[0]), "t1": float(tt[-1]), "sign": int(sg), "angle": math.degrees(th[-1]), "R": R,
                    "v": float(np.sum(np.abs(aa[m])) / np.sum(np.abs(ww[m]))), "a_lat": float(np.mean(np.abs(aa[m]))),
                    "a_peak": float(np.max(np.abs(aa))), "beta_max": math.degrees(float(np.max(beta[: max(1, len(beta) * 2 // 3)]))),
                    "osc": float(np.std(np.abs(ww[m]) - path[m]) / np.mean(np.abs(ww[m])))})
    return out


def q(x, p):
    return round(float(np.percentile(x, p)), 3) if len(x) else None


def boot(x, f=np.median, n=300):
    """Value and 95 % bootstrap half-width over the passes (each pass one draw: samples are not independent)."""
    x = np.asarray(x, float)
    if len(x) < 3:
        return {"value": round(float(f(x)), 3) if len(x) else None, "ci95": None, "n": int(len(x))}
    rng = np.random.default_rng(0)
    bs = [f(rng.choice(x, len(x))) for _ in range(n)]
    return {"value": round(float(f(x)), 3), "ci95": round(float((np.percentile(bs, 97.5) - np.percentile(bs, 2.5)) / 2), 3), "n": int(len(x))}


def analyse(bases: list[str], params: dict, fusion: list[str]) -> dict:
    node_slots = params.get("node_slots", {})
    signs = params.get("axis_signs", {})
    seen: dict[int, set] = {}
    per: dict[int, dict] = {}
    for base in bases:
        rec = load(base)
        imu = rec["imu"]
        sigs = {}
        for node in np.unique(imu[:, 1]).astype(int) if len(imu) else []:
            rows = imu[imu[:, 1] == node]
            s = seen.setdefault(node, set())
            keep = np.array([(k := (r[2], r[3])) not in s and not s.add(k) for r in rows])
            if keep.sum() > 100:
                sigs[node] = node_signals(rows[keep], signs.get(str(node), [1] * 6))
        starts = {n: sg["t"][np.flatnonzero(sg["drx"] > 1.0)] for n, sg in sigs.items()}
        for node, sg in sigs.items():
            slot = node_slots.get(str(node), node - 1)
            d = per.setdefault(node, {"slot": slot, "segs": [], "laps": {"human": [], "bot": []}, "rec": []})
            d["segs"].append((sg, rec["spans"].get(slot, []), [x for n, x in starts.items() if n != node]))
            d["rec"].append(rec["name"])
        for t, slot, ms in rec["laps"]:
            node = next((int(n) for n, s in node_slots.items() if s == slot), None)
            if node in per and ms:
                per[node]["laps"]["bot" if driver_at(rec["spans"].get(slot, []), t) == "bot" else "human"].append(ms / 1000)
    vib_fusion = {}
    for f in fusion:
        for ln in lines(Path(f)):
            for n in json.loads(ln).get("nodes", []):
                if not n.get("still") and n.get("age_s", 9) < 0.5 and "vib_acc" in n:
                    vib_fusion.setdefault(n["node"], []).append((n["vib_acc"], n["vib_yaw"]))
    return {node: profile(node, d, vib_fusion.get(node, [])) for node, d in per.items()}


def profile(node: int, d: dict, vibf: list) -> dict:
    up = np.median(np.concatenate([sg["a"][sg["still"]] for sg, _, _ in d["segs"]]), axis=0)
    rest_g = float(np.linalg.norm(up))
    rot = rotation_to_z(up / rest_g)
    ps, offs, rest_n, move_n = {"human": [], "bot": []}, {"human": [], "bot": []}, [], []
    drive_s = {"human": 0.0, "bot": 0.0}
    cuts = drops = n_samp = 0
    span_s = 0.0
    for sg, spans, others in d["segs"]:
        bias = np.median(sg["g"][sg["still"]], axis=0) if sg["still"].sum() > 50 else np.zeros(3)
        a, g = sg["a"] @ rot.T, (sg["g"] - bias) @ rot.T
        sg["wz"], sg["ays"] = ma(g[:, 2], 5), ma(a[:, 1], 10)
        moving = sg["shake"] > 0.3
        who = np.array([driver_at(spans, x) for x in sg["t"][::100]]).repeat(100)[: len(sg["t"])]
        for k in drive_s:
            drive_s[k] += float(np.sum(moving & (who == k) & (sg["dt"] < 0.1)) * 0.01)
        n_samp += len(sg["t"])
        span_s += float(np.sum(sg["drx"][sg["drx"] < 1.0]))
        pp = passes(sg)
        for p in pp:
            ps[driver_at(spans, p["t0"])].append(p)
        # vibration: d2 noise of the levelled accel / yaw rate, standing vs moving outside curves
        d2a = np.abs(a[2:] - 2 * a[1:-1] + a[:-2]) / D2_MAD
        d2w = np.abs(g[2:, 2] - 2 * g[1:-1, 2] + g[:-2, 2]) / D2_MAD
        inc = np.zeros(len(a), bool)
        for p in pp:
            inc[np.searchsorted(sg["t"], p["t0"]): np.searchsorted(sg["t"], p["t1"]) + 1] = True
        ok = sg["dt"][2:] < 0.015
        for mask, acc in ((sg["still"][2:] & ok, rest_n), (moving[2:] & ~inc[2:] & ok, move_n)):
            if mask.sum() > 50:
                acc.append((mask.sum(), d2a[mask].mean(axis=0), d2w[mask].mean()))
        # gaps
        for i in np.flatnonzero(sg["drx"] > 0.2):
            was_moving = sg["shake"][max(0, i - 50): i + 1].mean() > 0.3
            if sg["dropout"][i]:
                drops += was_moving
            elif sg["reboot"][i] and was_moving:
                gap = sg["drx"][i]
                if gap < 1.0:
                    cuts += 1
                elif not any(np.any(np.abs(o - sg["t"][i]) < 0.3) for o in others):
                    j0 = max(0, i - 40)  # the last ~0.4 s
                    last = [p for p in pp if p["t1"] > sg["t"][i] - 0.3 and p["t0"] < sg["t"][i] + 0.01]
                    offs[driver_at(spans, sg["t"][i])].append({"in_curve": bool(last), "a_lat": float(np.max(np.abs(sg["ays"][j0: i + 1])))})
    # lateral accel scale from the two lanes' radius clusters
    R = np.array([p["R"] for p in ps["human"] + ps["bot"] if 0.15 < p["R"] < 0.55])
    c = np.array([0.25, 0.35])
    for _ in range(20):
        lab = np.abs(R[:, None] - c[None]).argmin(axis=1)
        c = np.array([R[lab == k].mean() if np.any(lab == k) else c[k] for k in (0, 1)])
    k_scale = float((c[1] - c[0]) / (R_OUT - R_IN))
    usable = 0.8 < k_scale < 1.25 and min(np.sum(lab == 0), np.sum(lab == 1)) > 20
    # ponytail: not applied: all four cars come out 1.09-1.25, a bias of the method (sensor not on the guide, slides),
    # not of the chips. Apply per car once a reference pass (known speed) separates the two
    k = 1.0
    out = {"node": int(node), "slot": int(d["slot"]), "recordings": sorted(set(d["rec"])),
           "calibration": {"rest_accel_ms2": round(rest_g, 2), "tilt_deg": round(math.degrees(math.acos(up[2] / rest_g)), 1),
                           "radius_clusters_m": [round(float(x), 3) for x in c], "lateral_scale": round(k_scale, 3),
                           "lateral_scale_applied": round(k, 3),
                           "note": "lateral accel NOT corrected: lateral_scale is the radius clusters' spread / 0.099 m, all cars >1 (method bias)",
                           "lanes_separable": bool(usable)}}
    for who in ("human", "bot"):
        pl = [p for p in ps[who] if p["angle"] > 80]
        if not pl:
            continue
        a_lat = np.array([p["a_lat"] for p in pl]) / k
        v = np.array([p["v"] for p in pl]) / k
        laps = d["laps"][who]
        off = offs[who]
        out[who] = {
            "laps": len(laps), "lap_best_s": round(min(laps), 2) if laps else None,
            "lap_median_s": round(float(np.median([x for x in laps if x < 30])), 2) if laps else None,
            "drive_min": round(drive_s[who] / 60, 1), "curve_passes": len(pl),
            "curve_speed_ms": {**boot(v), "p95": q(v, 95), "max": q(v, 99.5)},
            "grip_held_ms2": {**boot(a_lat), "p95": q(a_lat, 95), "max": q(a_lat, 99.5)},
            "grip_by_radius": {f"{lbl}": {**boot(a_lat[sel]), "v_median": q(v[sel], 50)} for lbl, sel in
                               (("inner", np.array([p["R"] / k < 0.30 for p in pl])), ("outer", np.array([p["R"] / k >= 0.30 for p in pl])))},
            "slide_beta_deg": {**boot([p["beta_max"] for p in pl]), "p90": q([p["beta_max"] for p in pl], 90),
                               "share_over_10deg": round(float(np.mean([p["beta_max"] > 10 for p in pl])), 3)},
            "yaw_oscillation": boot([p["osc"] for p in pl]),
            "offs": len(off), "offs_per_lap": round(len(off) / max(1, len(laps)), 3),
            "offs_in_curve": int(sum(o["in_curve"] for o in off)),
            "a_lat_before_off_ms2": boot([o["a_lat"] / k for o in off if o["in_curve"]]),
        }
    rest = np.average([x[1] for x in rest_n], axis=0, weights=[x[0] for x in rest_n]) if rest_n else None
    mov = np.average([x[1] for x in move_n], axis=0, weights=[x[0] for x in move_n]) if move_n else None
    drive_min = (drive_s["human"] + drive_s["bot"]) / 60
    out["vibration"] = {
        "rest_accel_xyz_ms2": None if rest is None else [round(float(x), 3) for x in rest],
        "moving_accel_xyz_ms2": None if mov is None else [round(float(x), 2) for x in mov],
        "rest_yaw_rad_s": round(float(np.average([x[2] for x in rest_n], weights=[x[0] for x in rest_n])), 4) if rest_n else None,
        "moving_yaw_rad_s": round(float(np.average([x[2] for x in move_n], weights=[x[0] for x in move_n])), 3) if move_n else None,
        "fusion_vib_acc_median": q([x[0] for x in vibf], 50), "fusion_vib_yaw_median": q([x[1] for x in vibf], 50),
        "method": "RMS of the fast noise (second difference, as vibration.py), standing vs moving outside curves"}
    out["reliability"] = {"drive_min": round(drive_min, 1), "power_cuts_per_min": round(cuts / max(drive_min, 1e-9), 2),
                          "sensor_dropouts_per_min": round(drops / max(drive_min, 1e-9), 2),
                          "samples_per_s": round(n_samp / max(span_s, 1e-9), 1),
                          "method": "power cut = node reboot after < 1 s of silence while moving; dropout = sensor re-init (t_us +0.5 s, ESP alive)"}
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rec", nargs="+")
    ap.add_argument("--fusion", nargs="*", default=[])
    ap.add_argument("--params", default=str(Path.home() / ".racelab/addons/imu_fusion.json"))
    ap.add_argument("--settings", default=str(Path.home() / ".racelab/settings.json"))
    ap.add_argument("--out")
    a = ap.parse_args()
    params = json.loads(Path(a.params).read_text()) if Path(a.params).exists() else {}
    drivers = json.loads(Path(a.settings).read_text()).get("drivers", []) if Path(a.settings).exists() else []
    cars = {d["slot"]: d.get("car") for d in drivers}
    res = analyse(a.rec, params, a.fusion)
    for node, p in sorted(res.items()):
        car = cars.get(p["slot"]) or f"node{node}"
        doc = {"car": car, "date": time.strftime("%Y-%m-%d"), "tool": "addons/imu_fusion/tools/car_physics.py", **p}
        print(json.dumps(doc)[:3000])
        if a.out:
            Path(a.out).expanduser().mkdir(parents=True, exist_ok=True)
            (Path(a.out).expanduser() / f"{car}.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
