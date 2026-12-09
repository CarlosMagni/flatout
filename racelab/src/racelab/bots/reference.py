"""Reference laps: how a person drives a layout, learnt from the published positions.

While a session runs, `ReferenceRecorder` collects each car's (s, v) from the positions RaceLab
already has (a track connector, or the virtual CU): `s` = lap fraction from the finish line, `v` in
m/s. When a lap ends cleanly (the engine's `lap` event: not neutralized, so not too fast either),
the trace of that lap becomes a speed profile, `BINS` values of v over s. `ReferenceStore` keeps the
fastest one per driver and layout in <data dir>/ai/references/<layout>/<driver>.json; the "copy"
pilot (addons/bots: racelab_bots/copy_pilot.py) follows it.

Layout and driver file names are hashes, like the assembler's LayoutStore (a name can hold any
character): the readable driver name and key are inside the file. The caller says which layout is in
use (`layout()`), so the virtual CU's references never mix with a real track's.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import logging
import math
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..race.records import name_key

logger = logging.getLogger(__name__)

BINS = 200  # samples of the speed profile along the lap
MAX_GAP = 0.1  # lap fraction: a trace with a hole wider than this (positions lost) is not a lap
MIN_POINTS = 20
BEST = "best"  # the reference of the fastest driver on the layout


def _digest(text: str) -> str:
    return hashlib.sha1(text.casefold().encode()).hexdigest()[:16]


def resample(points: list[tuple[float, float, int]], ms: int) -> dict[str, Any] | None:
    """A lap's (s, v, lane) samples as {v: BINS speeds over s, lane, ms}; None if the lap is not covered
    (too few samples, a hole wider than MAX_GAP: positions were lost)."""
    pts = sorted(points)
    if len(pts) < MIN_POINTS:
        return None
    ss = [p[0] for p in pts]
    gaps = [b - a for a, b in zip(ss, ss[1:])] + [ss[0] + 1 - ss[-1]]
    if max(gaps) > MAX_GAP:
        return None
    vs = [p[1] for p in pts]
    out = []
    for i in range(BINS):
        x = (i + 0.5) / BINS
        j = bisect.bisect_right(ss, x)
        a, b = j - 1, j % len(ss)  # the samples around x; the lap is circular
        sa, sb = ss[a] - (1 if a < 0 else 0), ss[b] + (1 if j == len(ss) else 0)
        f = 0.0 if sb <= sa else (x - sa) / (sb - sa)
        out.append(round(vs[a] + f * (vs[b] - vs[a]), 3))
    lane = round(sum(p[2] for p in pts) / len(pts))  # the lane most of the lap was driven on
    return {"v": out, "lane": lane, "ms": ms}


class ReferenceRecorder:
    """Per-slot traces of (s, v, lane); `on_lap` turns the lap just finished into a profile."""

    def __init__(self) -> None:
        # slot -> [samples, dirty]: the lap in progress, and the one just closed by the car passing the
        # line (the lap event may come before or after that crossing is seen in the positions)
        self._cur: dict[int, list[Any]] = {}
        self._prev: dict[int, list[Any]] = {}

    def feed(self, cars: list[dict[str, Any]], skip: set[int] | frozenset[int] = frozenset()) -> None:
        """One position update. `skip`: slots that are not a person driving (their traces are dropped)."""
        for c in cars:
            slot, s, v = c.get("slot"), c.get("s"), c.get("v")
            if slot in skip:
                self._cur.pop(slot, None)
                self._prev.pop(slot, None)
                continue
            trace = self._cur.setdefault(slot, [[], False])
            if trace[0] and isinstance(s, (int, float)) and s < trace[0][-1][0] - 0.5:  # passed the line
                self._prev[slot] = trace
                self._cur[slot] = trace = [[], False]
            if (c.get("off") or not _num(s) or not _num(v) or not 0 <= s <= 1 or v < 0):
                trace[1] = True  # off track or no speed: this lap teaches nothing
            else:
                trace[0].append((float(s), float(v), 1 if c.get("lane") == 1 else 0))

    def on_lap(self, slot: int, ms: int, neutralized: bool) -> dict[str, Any] | None:
        """The profile of the lap `slot` just finished, or None (neutralized, dirty, not covered)."""
        cur = self._cur.get(slot)
        if cur and cur[0] and cur[0][-1][0] > 0.5:  # still late in the lap: the line is not passed yet here
            trace, self._cur[slot] = cur, [[], False]
        else:
            trace = self._prev.pop(slot, None)
        if neutralized or not trace or trace[1]:
            return None
        return resample(trace[0], ms)


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


class ReferenceStore:
    """The references of the layout in use (`layout()` is read at each call), cached in memory: the
    copy pilot asks for its profile at every tick."""

    def __init__(self, folder: Path, layout: Callable[[], str]) -> None:
        self.folder = Path(folder)
        self._layout = layout
        self._cache: dict[str, dict[str, dict[str, Any]]] = {}

    def _dir(self) -> Path:
        return self.folder / _digest(self._layout())

    def _load(self) -> dict[str, dict[str, Any]]:
        """{driver key: reference} of the layout in use."""
        folder = self._dir()
        if folder.name not in self._cache:
            found = {}
            for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
                try:
                    doc = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(doc["driver"], str) and len(doc["v"]) == BINS and doc["ms"] > 0:
                        found[name_key(doc["driver"])] = doc
                except (OSError, ValueError, KeyError, TypeError):
                    logger.warning("reference ignored: %s", path)
            self._cache[folder.name] = found
        return self._cache[folder.name]

    def list(self) -> list[dict[str, Any]]:
        """[{driver, key, ms, lane, date}] of the layout in use, fastest first (the profiles are left out)."""
        rows = [{"driver": d["driver"], "key": k, "ms": d["ms"], "lane": d.get("lane", 0), "date": d.get("date")}
                for k, d in self._load().items()]
        return sorted(rows, key=lambda r: r["ms"])

    def get(self, key: str) -> dict[str, Any] | None:
        """The reference of driver `key`, or the fastest one for "best"; None if there is none."""
        refs = self._load()
        if key == BEST:
            return min(refs.values(), key=lambda d: d["ms"], default=None)
        return refs.get(name_key(str(key)))

    def offer(self, driver: str, profile: dict[str, Any]) -> bool:
        """Keep `profile` ({v, lane, ms}) as `driver`'s reference if it is faster than theirs; True if kept."""
        key, refs = name_key(driver), self._load()
        if not key or (key in refs and refs[key]["ms"] <= profile["ms"]):
            return False
        doc = {"driver": driver.strip(), **profile, "date": time.strftime("%Y-%m-%dT%H:%M:%S")}
        folder = self._dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{_digest(key)}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        refs[key] = doc
        return True

    def delete(self, key: str) -> bool:
        key = name_key(str(key))
        path = self._dir() / f"{_digest(key)}.json"
        gone = self._load().pop(key, None) is not None
        path.unlink(missing_ok=True)
        return gone
