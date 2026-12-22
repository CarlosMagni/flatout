"""Is the closed loop (closed_loop.py) the real track? The same figures on a recorded session and on the simulator.

1. Open loop, no pilot: from the car's real speed at an instant, the throttles really sent are given to the simulated
   car; its speed 0.5 to 2 s later is compared with the real one.
2. Closed loop: the pilot of this checkout, with the settings the bot had in that session, on the simulated car. The conditions are those
   measured on that same session (silences, power cuts, wrong lanes, how the braids sat, how long a marshal took), the
   outcomes (laps, offs, throttle) are not used: they are what is compared. One car alone: the other cars, the lane
   changes and the pit lane of the real session are not simulated.

    python compare_real.py SESSION_BASE --car Audi --sheet sheet.json --track geometry.json
           [--physics garage_car.json] [--learned FILE] [--pilot-sheet] [--runs 8] [--json OUT]

`--sheet`: the car's calibration sheet ({"motor": {...}}, docs/calibration.md). `--pilot-sheet` gives it to the pilot too.
Real speeds: rebuilt from the raw IMU by the IMU add-on's tools/motor_fit.py, not the published ones.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
for p in (HERE, HERE.parent / "src", HERE.parents[2] / "racelab" / "src", HERE.parents[1] / "imu_fusion" / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import closed_loop as C  # noqa: E402
import motor_fit as M  # noqa: E402

from racelab.bots.profiles import profile_from_dict  # noqa: E402

HOME = Path.home() / ".racelab"
ROLL = 2.0  # rad/s: rolling or pitching over this in the last half second before a silence = it left the slot
# the place told against the real one on the 22nd, by metres since the turn: told 0.04 m at the turn and 0.26 at 3 m, in truth
# off by 0.04 and 0.35 to 0.45: the spread the fusion gives is half of what it should be on a straight
PLACE = {"sigma0": 0.042, "grow": 0.065, "err_share": 2.0}
CORNER_AHEAD = (0.5, 1.0, 1.5, 2.0)


# ------------------------------------------------------------------------------------------------ the real session
def states(base: str, car: str) -> tuple[int, dict]:
    """What RaceLab told and ordered of the car, per recorded state while a bot had it. -> (slot, arrays)."""
    rows, slot, laps, prof = [], None, [], None
    for ln in M.CP.lines(Path(base + "-state.jsonl")):
        e = json.loads(ln)
        slot = next((c["slot"] for c in e["cars"] if c.get("car") == car), slot)
        c = next((c for c in (e.get("positions") or {}).get("cars") or [] if c["slot"] == slot), None)
        b = next((b for b in e.get("bots") or [] if b["slot"] == slot), None)
        if c is None or b is None or not b.get("active"):
            continue
        prof = b["profile"]
        rows.append((e["mono"], b.get("applied") or 0, bool(c.get("off")), {"crash": 1, "cut": 2, "stall": 3}.get(c.get("why"), 0),
                     c.get("lane", -1), c.get("lane_known") is not False, 
                     b.get("gate") is None and (b.get("brain") or {}).get("intent_key") != "brain.intent.pit_lane", c.get("conf") or 0.0))
    for ln in M.CP.lines(Path(base + "-events.jsonl")):
        if '"lap"' in ln:
            e = json.loads(ln)
            if e["name"] == "lap" and e["data"]["slot"] == slot:
                laps.append((e["t"], e["data"]["ms"] / 1000))
    a = np.array(rows, float)
    return slot, {**dict(zip(("t", "u", "off", "why", "lane", "known", "free", "conf"), a.T)), "laps": laps, "profile": prof}


def real(base: str, car: str, geometry: dict, params: dict, motor: dict) -> dict:
    """The session's outcomes (`figures`), its conditions (`track`), and the car's open-loop material."""
    _, st = states(base, car)
    d = M.read(base, car, params)
    sp = M.speeds(d, M.turns(geometry))
    t, dt = st["t"], np.clip(np.diff(st["t"], append=st["t"][-1]), 0, 0.3)
    on = (st["off"] == 0) & (st["free"] == 1)
    T, V = d["tx"]
    at = lambda x: np.clip(np.searchsorted(t, x, side="right") - 1, 0, len(t) - 1)  # noqa: E731
    drv = float(dt[on].sum())
    flip = sum(1 for a, b, x in zip(V, V[1:], T[1:]) if (a == 0) != (b == 0) and on[at(x)])
    edge = np.flatnonzero((st["off"][1:] == 1) & (st["off"][:-1] == 0)) + 1
    back = [float(t[i + np.argmax(st["off"][i:] == 0)] - t[i]) for i in edge if (st["off"][i:] == 0).any()]
    entry, lanes, td = [], [], d["t"]
    for i, j in M._runs(d):
        tt = d["t"][i:j]
        for q in M._passes(tt, d["wz"][i:j], d["ay"][i:j]):
            x = float(np.median(sp["v"][i:j][max(0, q["i"] - 3): q["i"] + 6]))
            if x == x and on[at(tt[q["i"]])]:
                entry.append(x)
            k = at(tt[q["j"] - 1] + 0.3)
            if q["sure"] and abs(q["angle"]) > 1.7 and on[k]:
                lanes.append((st["known"][k] == 1, st["lane"][k] == (1 if (q["angle"] < 0) == (q["R"] < 0.3) else 0)))
    holes = np.array([b - a for a, b in zip(td, td[1:]) if 0.06 < b - a < 1.0 and on[at(a)]])
    W = M.windows(d, sp)
    shares = [s["share"] for s in M.stints([W], motor, motor["min_move"], motor["latency_s"])] if W else []
    # laps in which the bot believed it was in the pit lane (capped at its throttle: sessions before 2026-12-22 13:48) say nothing
    share = lambda m, a, b: float(m[(t >= a) & (t < b)].mean()) if ((t >= a) & (t < b)).any() else 0.0  # noqa: E731
    L = [(e - x, e, x) for e, x in st["laps"] if share((st["free"] == 0) & (st["off"] == 0), e - x, e) == 0]
    laps, n = np.array([x for *_, x in L]), max(1, len(L))
    clean = [x for a, b, x in L if not any(a <= t[i] <= b for i in edge)]
    ends = np.array([d["t"][i:j][q["j"] - 1] for i, j in M._runs(d) for q in M._passes(d["t"][i:j], d["wz"][i:j], d["ay"][i:j])])
    kind = []  # per off: in a turn, elsewhere, a stall, or a cut
    for i in edge:
        q = min(np.searchsorted(td, t[i]), len(td)) - 1  # the last sample before the silence that made it "off"
        while q > 0 and td[q] > t[i] - 2.5 and td[q] - td[q - 1] < 0.5 and t[i] - td[q] < 0.8:
            q -= 1
        q -= int(q > 0 and td[q] - td[q - 1] >= 0.5)
        m = (td > td[q] - 0.5) & (td <= td[q])
        crash = (st["why"][i] == 1) if st["why"][i] else bool(m.any() and d["roll"][m].max() > ROLL)
        near = len(ends) and np.abs(ends - td[q]).min() < 0.5
        kind.append(("turn" if near else "elsewhere") if crash else "stall" if st["why"][i] == 3 else "cut")
    cuts = kind.count("cut")
    inlap = [k for i, k in zip(edge, kind) if any(a <= t[i] <= b for a, b, _ in L)]
    find, lost, k = [], 0, 0  # spells of not knowing its place: turns until found, after a put-back or not
    low = (st["conf"] < 0.3) & (st["off"] == 0)
    while k < len(t):
        if low[k]:
            z = k
            while z < len(t) and not st["off"][z] and st["conf"][z] < 0.5:
                z += 1
            if st["off"][max(0, k - 3):k].any():
                find.append(int(((ends > t[k]) & (ends < t[min(z, len(t) - 1)])).sum()))
            else:
                lost += 1
            k = z
        k += 1
    nl = max(1, len(lanes))
    return {"figures": {"laps": len(laps), "lap_median_s": float(np.median(laps)) if len(laps) else math.nan,
                        "lap_best_s": float(laps.min()) if len(laps) else math.nan, "turn_crashes_per_lap": inlap.count("turn") / n, "stalls_per_lap": inlap.count("stall") / n,
                        "clean_lap_s": float(np.median(clean)) if clean else math.nan, "flips_per_s": flip / drv,
                        "lost_share": float(dt[on & (st["conf"] < 0.3)].sum()) / drv,
                        "share_at_0": float(dt[on & (st["u"] == 0)].sum()) / drv,
                        "share_1_to_5": float(dt[on & (st["u"] > 0) & (st["u"] <= 5)].sum()) / drv, "entry_median": float(np.median(entry)),
                        "entry_p90": float(np.percentile(entry, 90))},
            "track": {"dropout_per_min": 60 * len(holes) / drv, "cut_per_min": 60 * cuts / drv,
                      "lane_unknown": sum(not k for k, _ in lanes) / nl, "lane_wrong": sum(k and not ok for k, ok in lanes) / nl,
                      "find_turns": find or [2], "lost_per_min": 60 * lost / drv, "v_err": 0.2, "shares": shares or [1.0], "marshal_s": [1.0 + b for b in back] or [6.0]},
            "kinds": kind, "not_simulated": {"crashes outside a recognised turn, per lap": round(inlap.count("elsewhere") / n, 2)},
            "motion": (d, sp), "profile": st["profile"]}


# ------------------------------------------------------------------------------------------------ 1. open loop
def open_loop(d: dict, sp: dict, motor: dict, shares: bool = False) -> dict:
    """The simulated car on the throttles really sent, against the real speed. Per horizon: bias, rms, median |error|; the same
    for "it keeps its speed", to tell what the model brings. `shares`: each stint with the share of the drive it got."""
    car = C.Car.of_sheet(motor)
    t, (T, V) = d["t"], d["tx"]
    out = {a: [] for a in CORNER_AHEAD}
    keep = {a: [] for a in CORNER_AHEAD}
    back = np.append(-np.inf, t[np.flatnonzero(np.diff(t) > 1.0) + 1])
    W = M.windows(d, sp)
    share = {s["stint"]: s["share"] for s in M.stints([W], motor, motor["min_move"], motor["latency_s"])} if shares and W else {}
    for i0, i1 in M._runs(d):
        for q in np.arange(t[i0] + 0.3, t[i1 - 1] - 0.5 - 0.35, 0.1):
            v = sp["v"][np.searchsorted(t, q)]
            if v != v or q < T[0] + 0.5 or q > T[-1]:
                continue
            v0, car.share = float(v), share.get(int(np.searchsorted(back, q)), 1.0)
            for h in range(round(max(CORNER_AHEAD) / C.DT)):
                x = q + (h + 0.5) * C.DT
                if x + 0.35 > t[i1 - 1]:
                    break
                u = V[max(0, np.searchsorted(T, x - motor["latency_s"], side="right") - 1)]
                v = car.step(float(v), float(u), sp["kap"][np.searchsorted(t, x)], C.DT)
                a = round((h + 1) * C.DT, 3)
                if a in out:
                    r = sp["v"][np.searchsorted(t, q + a)]
                    if r == r:
                        out[a].append(v - r)
                        keep[a].append(v0 - r)
    f = lambda e: {"n": len(e), "bias": round(float(np.mean(e)), 3), "rms": round(float(np.sqrt(np.mean(np.square(e)))), 3), "median_abs": round(float(np.median(np.abs(e))), 3)}  # noqa: E731
    return {a: {**f(e), "rms_if_speed_kept": f(keep[a])["rms"]} for a, e in out.items() if len(e) > 30}


# ------------------------------------------------------------------------------------------------ 2. closed loop
def one(job: tuple) -> dict:
    geometry, motor, track, prof, sections, learned, pilot_sheet, seed, laps = job
    profile = profile_from_dict(prof)
    profile.real_car(True)
    if learned:
        profile.import_learned(learned)
    profile.car_sections({**sections, **({"calibration": {"data": {"schema": 1, "motor": motor}}} if pilot_sheet else {})})
    car = C.Car.of_sheet(motor, leave=True, shares=tuple(track["shares"]))
    fus = C.Fusion(v_noise=0.03, **PLACE, **{k: track[k] for k in ("dropout_per_min", "cut_per_min", "lane_unknown", "lane_wrong", "v_err", "lost_per_min")}, find_turns=tuple(track["find_turns"]))
    r = C.run(geometry, profile, car=car, fusion=fus, laps=laps, lane=seed % 2, seed=seed, marshal_s=track["marshal_s"], max_s=900)
    n = max(1, len(r.laps))
    return {"laps": len(r.laps), "lap_median_s": float(np.median(r.laps)) if r.laps else math.nan, "lap_best_s": min(r.laps, default=math.nan),
            "clean_lap_s": float(np.median(r.clean)) if r.clean else math.nan, "lost_share": r.lost_s / max(1e-9, r.driven_s), "turn_crashes_per_lap": r.offs / n, "stalls_per_lap": r.stalls / n,
            "flips_per_s": r.flips / max(1e-9, r.driven_s), "share_at_0": r.zero_s / max(1e-9, r.driven_s), "share_1_to_5": sum(0 < u <= 5 for u in r.sent) * C.DT / max(1e-9, r.driven_s),
            "entry_median": float(np.median(r.entries)), "entry_p90": float(np.percentile(r.entries, 90))}


def simulate(geometry, motor, track, prof, sections, learned=None, pilot_sheet=False, runs: int = 8, laps: int = 16, first: int = 1, workers: int = 4) -> dict:
    """-> per figure: (mean over the runs, its standard error)."""
    jobs = [(geometry, motor, track, prof, sections, learned, pilot_sheet, first + i, laps) for i in range(runs)]
    with ProcessPoolExecutor(workers) as ex:
        R = list(ex.map(one, jobs))
    return {k: (float(np.nanmean([r[k] for r in R])), float(np.nanstd([r[k] for r in R], ddof=1) / math.sqrt(len(R))) if len(R) > 1 else math.nan) for k in R[0]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("session")
    ap.add_argument("--car", required=True)
    ap.add_argument("--sheet", required=True)
    ap.add_argument("--track", required=True)
    ap.add_argument("--params", default=str(HOME / "addons/imu_fusion.json"))
    ap.add_argument("--physics", help="the car's garage file (its measured physics seed the pilot, as in RaceLab)")
    ap.add_argument("--learned", help="a learned file of the bots; without it the pilot starts knowing nothing")
    ap.add_argument("--pilot-sheet", action="store_true", help="the pilot has the sheet too")
    ap.add_argument("--runs", type=int, default=8)
    ap.add_argument("--json")
    a = ap.parse_args()
    load = lambda f: json.loads(Path(f).read_text())  # noqa: E731
    geometry, motor = load(a.track), load(a.sheet)["motor"]
    r = real(a.session, a.car, geometry, load(a.params), motor)
    prof = r["profile"]
    prof["pilot_params"].pop("_seed", None)
    sections = load(a.physics).get("sections", {}) if a.physics else {}
    learned = load(a.learned)["profile"] if a.learned else None
    print(f"{a.car}, {Path(a.session).name}\n1. open loop: speed after the throttles really sent, simulated - real (m/s)")
    ol, ols = open_loop(*r["motion"], motor), open_loop(*r["motion"], motor, shares=True)
    for h, e in ol.items():
        print(f"   {h:.1f} s  n {e['n']:5}  bias {e['bias']:+.2f}  rms {e['rms']:.2f}  median {e['median_abs']:.2f}  | with each stint's contact: bias {ols[h]['bias']:+.2f} rms {ols[h]['rms']:.2f} | if it kept its speed: rms {e['rms_if_speed_kept']:.2f}")
    print("2. closed loop. Conditions of the session:", json.dumps({k: (round(v, 2) if isinstance(v, float) else [round(x, 1) for x in v]) for k, v in r["track"].items()}))
    s = simulate(geometry, motor, r["track"], prof, sections, learned, a.pilot_sheet, a.runs, laps=max(8, r["figures"]["laps"]))
    print(f"   {'':16}{'real':>8}{'simulated':>18}   ({a.runs} runs, +- standard error)")
    for k, x in r["figures"].items():
        print(f"   {k:16}{x:8.2f}{s[k][0]:11.2f} +- {s[k][1]:.2f}")
    print("   not simulated:", r["not_simulated"])
    if a.json:
        Path(a.json).write_text(json.dumps({"car": a.car, "session": Path(a.session).name, "open_loop": ol, "open_loop_contact": ols, "track": r["track"], "real": r["figures"], "simulated": s}, indent=1))


if __name__ == "__main__":
    main()
