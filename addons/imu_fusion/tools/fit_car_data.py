"""What recordings of human driving show of each car, for its bots: per corner, the speed held without leaving
the track (racelab.bots.cardata.CarWatch on the replayed fusion), written as `held_at` into the bots' learned
file of the (layout, car). A bot's corner limits never go under it, and an "off" at such a speed is no crash.

    python fit_car_data.py REC... --layout NAME --cars '{"0": "Porsche", "1": "BMW"}' [--params base.json]
                           [--track geometry.json] [--store ~/.racelab/bots/learned] [--cache DIR]

Only the stretches a human drove are used (the state file tells which slots were bots). Without --store: prints.
The human's trigger is not recorded anywhere: what needs it (the motor model) can only come from bot laps.
"""

from __future__ import annotations

import argparse
import bisect
import json
import shutil
import time
from pathlib import Path

import replay_eval as R

from racelab.bots.cardata import CarWatch, merge_held
from racelab.bots.learned import LearnedStore


def bot_spans(rec: dict) -> dict[int, list[tuple[float, bool]]]:
    """Per slot: [(time, a bot drives from here)] from the recorded state."""
    out: dict[int, list[tuple[float, bool]]] = {}
    for t, _, kind, d in rec["ev"]:
        if kind == "state":
            for b in d:
                span = out.setdefault(b["slot"], [])
                if not span or span[-1][1] != bool(b["active"]):
                    span.append((t, bool(b["active"])))
    return out


def held(recs: list[dict], geo: dict, params: dict) -> dict[int, list[list[float]]]:
    out: dict[int, list[list[float]]] = {}
    for rec in recs:
        g = rec["track"] or geo
        p = R.Params()
        p.update(params)
        tm, trace, spans, watch = R.TrackMap(g), R.replay(rec, p, g), bot_spans(rec), CarWatch()
        for slot, tr in trace.items():
            times = [t for t, _ in spans.get(slot, [])]
            for t, s, v, conf, off in zip(tr["t"], tr["s"], tr["v"], tr["conf"], tr["off"]):
                i = bisect.bisect_right(times, t) - 1
                bot = i >= 0 and spans[slot][i][1]
                pos = None if bot or s != s else {"s": (s / tm.L) % 1.0, "v": float(v), "conf": float(conf), "off": bool(off)}
                watch.observe(slot, pos, g)
            out[slot] = merge_held(out.get(slot), watch.held(slot))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rec", nargs="+")
    ap.add_argument("--layout")
    ap.add_argument("--cars", default="{}", help="JSON: slot -> car name (the learned files are per car)")
    ap.add_argument("--params", default="{}")
    ap.add_argument("--track")
    ap.add_argument("--store")
    ap.add_argument("--cache")
    a = ap.parse_args()
    params = json.loads(Path(a.params).read_text() if Path(a.params).exists() else a.params)
    params = {k: v for k, v in params.items() if k in vars(R.Params())}
    recs = [R.load(b, a.cache) for b in R.bases(a.rec)]
    geo = json.loads(Path(a.track).read_text()) if a.track else next((r["track"] for r in recs if r["track"]), None)
    cars = {int(k): v for k, v in json.loads(a.cars).items()}
    res = held(recs, geo, params)
    for slot, h in sorted(res.items()):
        print(f"slot {slot} ({cars.get(slot, '?')}): " + "  ".join(f"{u:.3f}: {v:.2f} m/s" for u, v in h))
    if a.store and a.layout:
        folder = Path(a.store).expanduser()
        if folder.exists():
            shutil.copytree(folder, folder.with_name(folder.name + time.strftime(".bak-%Y%m%d-%H%M%S")))
        store = LearnedStore(folder)
        for slot, h in res.items():
            if h and slot in cars:
                old = (store.load(a.layout, cars[slot]) or {}).get("profile") or {}
                store.save(a.layout, cars[slot], {**old, "held_at": merge_held(old.get("held_at"), h)})
                print("written:", store.path(a.layout, cars[slot]))


if __name__ == "__main__":
    main()
