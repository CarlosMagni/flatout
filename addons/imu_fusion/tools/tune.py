"""Tune the fusion's parameters on recordings of real driving (replay_eval.py is the measure).

Fit on some recordings, check on others that were never used to choose a value: a set of values is only worth
keeping if it is better on both. The search is a small evolution strategy: each generation tries `--pop` variants of
the best set so far (one to three parameters moved by a random factor, within their bounds), each replayed with
`--seeds` different random seeds of the particle filter (the mean is compared: one lucky run does not win), and
the best variant is kept if it beats the current set by more than 1 %.

    python tune.py --fit BASE... --validate BASE... [--track geometry.json] [--params base.json] [--out best.json]
                   [--gens 20] [--pop 5] [--seeds 2] [--jobs 10] [--cache DIR]

`--params`: what is not tuned and differs from the code's defaults (node_slots, axis_signs, a previous best to start from).
"""

from __future__ import annotations

import argparse
import json
import math
import random
from multiprocessing import Pool
from pathlib import Path

import replay_eval as R

# name: (low, high); a value moves by a log-normal factor, clipped to its bounds
SPACE = {
    "pf_accel_sigma": (0.1, 2.0), "ax_gain": (0.5, 1.5), "tow_m": (0.06, 0.16),
    "pf_yaw_sigma": (0.03, 0.6), "pf_yaw_rel": (0.05, 0.6), "pf_outlier": (0.001, 0.3), "pf_tau_s": (0.02, 0.4),
    "pf_ay_sigma": (0.5, 5.0), "pf_ay_rel": (0.05, 0.6), "putback_sigma_m": (0.3, 6.0), "putback_any": (0.02, 0.95),
    "pf_lost_fit": (0.005, 0.5), "pf_lost_share": (0.005, 1.0), "pf_lost_s": (0.04, 1.0), "coast_decel": (1.0, 12.0),
    "conf_sigma_lo_m": (0.2, 3.0), "yaw_fc_max": (6.0, 30.0), "acc_fc_max": (3.0, 30.0), "v_max": (3.5, 7.0),
    "off_silence_s": (0.3, 2.5), "profile_imu_alpha": (0.002, 0.2), "profile_alpha": (0.1, 1.0),
}
_RECS: list[dict] = []
_GEO: dict | None = None


def _init(paths: list[str], cache: str | None, track: str | None) -> None:
    global _GEO
    _RECS[:] = [R.load(b, cache) for b in paths]
    _GEO = json.loads(Path(track).read_text()) if track else next((r["track"] for r in _RECS if r["track"]), None)


def _job(a: tuple[int, dict]) -> dict:
    i, params = a
    return R.evaluate([_RECS[i]], _GEO, params)[0]


def mutate(x: dict, rng: random.Random, step: float) -> dict:
    y = dict(x)
    for k in rng.sample(sorted(SPACE), rng.choice((1, 1, 2, 3))):
        lo, hi = SPACE[k]
        y[k] = round(min(hi, max(lo, x[k] * math.exp(step * rng.gauss(0, 1)))), 4)
    return y


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fit", nargs="+", required=True)
    ap.add_argument("--validate", nargs="*", default=[])
    ap.add_argument("--track")
    ap.add_argument("--params", default="{}")
    ap.add_argument("--out")
    ap.add_argument("--cache")
    ap.add_argument("--gens", type=int, default=20)
    ap.add_argument("--pop", type=int, default=5)
    ap.add_argument("--seeds", type=int, default=2)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--step", type=float, default=0.4)
    a = ap.parse_args()
    base = json.loads(Path(a.params).read_text() if Path(a.params).exists() else a.params)
    fit, val = R.bases(a.fit), R.bases(a.validate)
    paths = fit + val
    defaults = R.Params()
    x = {k: base.get(k, getattr(defaults, k)) for k in SPACE}
    rng = random.Random(1)

    with Pool(a.jobs, _init, (paths, a.cache, a.track)) as pool:
        def run(cands: list[dict], idx: range) -> list[float]:
            """The objective of each candidate over the recordings `idx`, mean of the seeds."""
            jobs = [(i, {**base, **c, "pf_seed": s}) for c in cands for s in range(a.seeds) for i in idx]
            res = pool.map(_job, jobs, chunksize=1)
            n = len(idx)
            return [sum(R.objective(res[(ci * a.seeds + s) * n: (ci * a.seeds + s + 1) * n]) for s in range(a.seeds)) / a.seeds
                    for ci in range(len(cands))]

        i_fit, i_val = range(len(fit)), range(len(fit), len(paths))
        best = run([x], i_fit)[0]
        v0 = run([x], i_val)[0] if val else math.nan
        print(f"start: fit {best:.4f} m  validation {v0:.4f} m", flush=True)
        log = [{"gen": 0, "fit": best, "validation": v0, "params": dict(x)}]
        for g in range(1, a.gens + 1):
            cands = [mutate(x, rng, a.step) for _ in range(a.pop)]
            f = run(cands, i_fit)
            j = min(range(len(f)), key=f.__getitem__)
            moved = {k: v for k, v in cands[j].items() if v != x[k]}
            if f[j] < 0.99 * best:
                x, best = cands[j], f[j]
                v = run([x], i_val)[0] if val else math.nan
                log.append({"gen": g, "fit": best, "validation": v, "params": dict(x)})
                print(f"gen {g}: fit {best:.4f} m  validation {v:.4f} m  {moved}", flush=True)
            else:
                print(f"gen {g}: no better ({f[j]:.4f} with {moved})", flush=True)
            if a.out:
                Path(a.out).write_text(json.dumps({"start": log[0], "best": log[-1], "path": log}, indent=1))
    print(json.dumps(log[-1], indent=1))


if __name__ == "__main__":
    main()
