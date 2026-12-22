"""What a car's drivers show about it, kept per (layout, car) with what the bots learn (bots/learned.py).

`CarWatch` follows the published positions of the cars a human drives and keeps, per corner, the speed they hold
there without leaving the track: the median speed of each clean pass, the median of the last passes. A bot on the
same car starts from it (`held_at` in the learned file): its corner limits never go under a speed somebody holds
lap after lap, and an "off" at such a speed (a node that lost its power) is not taken for a crash.

Corners are told by position, not by number: `held_at` is [[lap fraction of the corner's middle from the finish
line, m/s], ...], so that any pilot maps them on its own corners.
"""

from __future__ import annotations

import statistics
from collections import deque
from typing import Any

from .profiles import MIN_CONF, POS_MAX_AGE_MS, _conf, curvature

CORNER_KAPPA = 1.0  # 1/m: tighter than this is a corner (a Carrera R4 is 1.5, an R1 3.4)
MIN_PASSES = 3  # clean passes of a corner before its held speed is told
KEEP = 8  # passes remembered per corner
HELD_SHARE = 0.97  # the held speed is this share of the median pass
HELD_MAX_LAT = 12.0  # m/s²: a pass over this was misread, no car holds it lap after lap (the best of four: 12.4 at p95)
SAME_U = 0.01  # two held speeds this close (lap fraction) are the same corner


class CarWatch:
    def __init__(self) -> None:
        self._src: Any = None
        self._run: list[int] = []  # per track sample: its corner (-1 = straight)
        self._mid: list[float] = []  # per corner: lap fraction of its middle, from the finish line
        self._cur: dict[int, tuple[int, list, bool]] = {}  # slot -> (corner, speeds so far, clean so far)
        self._passes: dict[int, dict[int, deque]] = {}  # slot -> corner -> median speeds of its clean passes

    def _prepare(self, geometry: dict[str, Any]) -> bool:
        src = (geometry.get("points"), geometry.get("length_m"))
        if self._src is not None and src[0] is self._src[0] and src[1] == self._src[1]:
            return bool(self._run)
        self._src, self._run, self._mid, self._cur, self._passes = src, [], [], {}, {}
        geo = curvature(geometry)
        if geo is None:
            return False
        n, kap = geo["n"], geo["bends"]
        start = min(range(n), key=lambda j: abs(kap[j]))  # begin on a straight
        run, sign, first = [-1] * n, 0, 0
        for t in range(n + 1):
            j = (start + t) % n
            k = kap[j] if t < n else 0.0
            s = 0 if abs(k) < CORNER_KAPPA else (1 if k > 0 else -1)
            if s != sign:
                if sign:
                    self._mid.append((((start + (first + t - 1) / 2) / n) - geo["finish"]) % 1.0)
                sign, first = s, t
            if s and t < n:
                run[j] = len(self._mid)
        self._run, self._n, self._finish = run, n, geo["finish"]
        self._bend = [statistics.median(abs(k) for k, r in zip(kap, run) if r == c) for c in range(len(self._mid))]
        return True

    def observe(self, slot: int, pos: dict[str, Any] | None, geometry: dict[str, Any] | None) -> None:
        """One fresh position of a human-driven car (or None: lost)."""
        if not geometry or not self._prepare(geometry):
            return
        s, v = (pos or {}).get("s"), (pos or {}).get("v")
        ok = (isinstance(s, (int, float)) and isinstance(v, (int, float)) and v == v
              and pos.get("age_ms", 0) <= POS_MAX_AGE_MS)
        c = self._run[int(((s + self._finish) % 1.0) * self._n) % self._n] if ok else -1
        cur = self._cur.get(slot)
        if cur is not None and c != cur[0]:  # left a corner
            m = statistics.median(cur[1])
            if cur[2] and ok and len(cur[1]) >= 3 and m > 0.2 and m * m * self._bend[cur[0]] <= HELD_MAX_LAT:
                self._passes.setdefault(slot, {}).setdefault(cur[0], deque(maxlen=KEEP)).append(m)
            cur = None
        if c >= 0:
            clean = ok and not pos.get("off") and _conf(pos.get("conf")) >= max(MIN_CONF, 0.5)
            cur = (c, (cur[1] if cur else []) + [v], clean and (cur[2] if cur else True))
        if cur is None:
            self._cur.pop(slot, None)
        else:
            self._cur[slot] = cur

    def held(self, slot: int) -> list[list[float]]:
        """[[lap fraction, m/s], ...] of the corners this car's driver has passed cleanly often enough."""
        return [[round(self._mid[c], 4), round(HELD_SHARE * statistics.median(p), 3)]
                for c, p in sorted(self._passes.get(slot, {}).items()) if len(p) >= MIN_PASSES]

    def forget(self, slot: int) -> None:
        self._cur.pop(slot, None)
        self._passes.pop(slot, None)


def merge_held(old: list | None, new: list | None) -> list[list[float]]:
    """`old` brought up to date by `new`: per corner (same place within SAME_U) the latest speed. Not the highest: one
    misread session (4.1 m/s in an R1 curve, 2026-12-21) then stayed what "drivers hold" there for ever."""
    new = [[float(u), float(v)] for u, v in new or []]
    return sorted([*([float(u), float(v)] for u, v in old or [] if all(abs(u - n[0]) > SAME_U for n in new)), *new])
