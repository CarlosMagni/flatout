"""Which of two pilots is worth more, from recorded sessions: the laps of a trial (pilot "net" or "table", trial = 1), drawn by lot.

    python trial.py ~/.racelab/sessions/20261223-*-state.jsonl.gz [--price 5 8]

Any session works: without a trial, a lap is its pilot's ("mpc", "net"). A lap with an off counts for its pilot's median clean
lap plus the price of each off (s): how long a car waits for a hand depends on the hand, not on the pilot. The first lap, laps
with a pit stop and laps driven partly by hand or by both pilots are left out.
"""

from __future__ import annotations

import argparse
import gzip
import itertools
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median


def laps(path: Path) -> list[tuple[str, str, float, int]]:
    """(car, who drove, seconds, offs) of every whole lap a bot drove."""
    out, seen = [], {}
    with gzip.open(path, "rt") as f:
        while True:
            try:
                line = next(itertools.islice(f, 3, None), None)  # one state in four, about five a second: an off lasts longer
                d = json.loads(line) if line else None
            except (ValueError, EOFError):  # (a recording cut short, or still going on)
                break
            if d is None:
                break
            pos = d.get("positions") or {}
            pos = pos.get("cars", pos)
            pos = {c.get("slot"): c for c in (pos if isinstance(pos, list) else [v for v in pos.values() if isinstance(v, dict)])}
            bots = {b["slot"]: b for b in d["bots"]}
            for car in d["cars"]:  # (in the order of the race)
                k = car["slot"]
                bot = bots.get(k) or {}
                s = seen.setdefault(k, {"laps": car["laps"], "who": Counter(), "offs": 0, "off": False, "pit": False})
                if car["laps"] != s["laps"]:
                    who = s["who"].most_common(1)[0][0] if s["who"] else None
                    whole = who and s["who"][who] > 0.95 * sum(s["who"].values()) and not s["pit"]
                    if whole and car["laps"] == s["laps"] + 1 and s["laps"] > 0 and car["last_ms"]:
                        out.append((car.get("car") or car["name"], who, car["last_ms"] / 1000, s["offs"]))
                    s.update(laps=car["laps"], who=Counter(), offs=0, pit=False)
                brain = bot.get("brain") or {}
                s["who"][(brain.get("arm") or brain.get("pilot")) if bot.get("active") else None] += 1
                off = bool((pos.get(k) or {}).get("off"))
                s["offs"] += off and not s["off"]
                s["off"], s["pit"] = off, s["pit"] or bool(car.get("pit"))
    return out


def bill(rows: list[tuple[float, int]], price: float) -> float:
    clean = [t for t, n in rows if not n] or [t for t, _ in rows]
    return mean(median(clean) + price * n if n else t for t, n in rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("sessions", type=Path, nargs="+")
    ap.add_argument("--price", type=float, nargs="+", default=[5.0, 8.0], help="what an off costs, s")
    args = ap.parse_args()
    by = defaultdict(lambda: defaultdict(list))
    for path in args.sessions:
        for car, who, t, n in laps(path):
            by[car][who].append((t, n))
    rng = random.Random(1)
    for car, arms in sorted(by.items()):
        for who, r in sorted(arms.items()):
            clean = sorted(t for t, n in r if not n)
            print(f"{car:10}{who:6}{len(r):4} laps | clean: best {clean[0]:.2f} median {median(clean):.2f} | {100 * sum(n for _, n in r) / len(r):3.0f} offs in 100 laps | "
                  + "  ".join(f"at {p:g} s an off: {bill(r, p):.2f} s" for p in args.price) if clean else f"{car:10}{who:6}{len(r):4} laps, none clean")
        for new in sorted({"net", "table"} & set(arms)) if "mpc" in arms else ():
            for p in args.price:
                d = sorted(bill(rng.choices(arms[new], k=len(arms[new])), p) - bill(rng.choices(arms["mpc"], k=len(arms["mpc"])), p) for _ in range(2000))
                print(f"{'':10}{new} - mpc at {p:g} s an off: {bill(arms[new], p) - bill(arms['mpc'], p):+.2f} s a lap (90 %: {d[100]:+.2f} to {d[-100]:+.2f})")


if __name__ == "__main__":
    main()
