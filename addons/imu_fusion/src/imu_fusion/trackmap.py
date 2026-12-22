"""The assembled map as the estimator needs it: signed curvature (per lane), lengths, fix positions."""

from __future__ import annotations

from typing import Any

import numpy as np
from racelab.bots.profiles import curvature


class TrackMap:
    """Built from RaceLab's `meta.track` (or a `track` event). Positions `s` are metres along the
    centre line from the finish line; `lane` is 0 (left in the driving direction), 1 or None."""

    def __init__(self, geometry: dict[str, Any]) -> None:
        c = curvature(geometry)  # RaceLab's own derivation: not repeated here
        if c is None:
            raise ValueError("the map has no usable curvature (points, length_m)")
        self.L, self.n, self.ds, self.finish = c["length"], c["n"], c["ds"], c["finish"]
        # signed (+ = left) curvature of the centre line, of the left slot, of the right one
        self._k = [np.array(c["kappa"]), *(np.array(k) for k in c["lanes"])]
        self.off, self._offs = c["lane_off"], c["offs"]
        # a narrowing: the road may end one lane further over, its middle then makes an S nobody drives: the slot
        # that runs straight is the reference there
        c0, l0, l1 = self._k
        u = np.arange(self.n) / self.n
        for (a, b), lane in zip(geometry.get("single_file") or [], geometry.get("single_file_merging") or []):
            if lane is not None:
                pad = 0.15 / self.L  # the curvature is smoothed: a bend shows a little before and after its place
                z = (u - a + pad) % 1.0 <= (b - a) % 1.0 + 2 * pad
                c0[z] = np.where(np.abs(l0) < np.abs(l1), l0, l1)[z]
        self.sectors = [((u - self.finish) % 1.0) * self.L for u in geometry.get("sectors") or []]
        moves = geometry.get("changer_moves") or []
        # a narrowing: at `s` a car on lane `a` is moved to lane `b`, whatever it wants
        self.merges = [(((m["at"] - self.finish) % 1.0) * self.L, int(m["from_lane"]), int(m["to_lane"]))
                       for m in geometry.get("merges") or [] if isinstance(m, dict) and {"at", "from_lane", "to_lane"} <= set(m)]
        self.changers = [(((u - self.finish) % 1.0) * self.L, moves[i] if i < len(moves) else "both")
                         for i, u in enumerate(geometry.get("changers") or [])]

    def ratio(self, lane: int | None, s: float) -> float:
        """Centre-line metres per metre driven on the lane at `s`: 1 on a straight, more on the
        inside lane of a curve (the inside lane is the shorter one)."""
        if lane is None:
            return 1.0
        off = self._offs[lane][int(((self.finish + s / self.L) % 1.0) * self.n) % self.n]
        return 1.0 / (1.0 - off * self.kap(None, s)[0])

    def kap(self, lane: int | None, s: float) -> tuple[float, float]:
        """(curvature 1/m, its derivative along s) at centre position `s`."""
        f = ((self.finish + s / self.L) % 1.0) * self.n
        i = int(f) % self.n
        a = self._k[0 if lane is None else lane + 1]
        k0, k1 = float(a[i]), float(a[(i + 1) % self.n])
        return k0 + (f - int(f)) * (k1 - k0), (k1 - k0) / self.ds

    def fix_s(self, sector: int) -> float | None:
        """Where `sector` is: 0 = the finish line (the CU's T0), k >= 1 = the map's k-th Check Lane."""
        if sector == 0:
            return 0.0
        return self.sectors[sector - 1] if 1 <= sector <= len(self.sectors) else None

    def wrap(self, d: float) -> float:
        """d into [-L/2, L/2)."""
        return (d + self.L / 2) % self.L - self.L / 2
