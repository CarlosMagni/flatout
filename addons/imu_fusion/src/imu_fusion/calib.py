"""Calibrating the position sources against the CU's crossings (the ground truth).

At a crossing the car's true s is known (`s_fix`). A `pos` source reports s_raw(t) = s_true(t - d) + b (d = its lag,
b = its bias), so its series, read at the crossing's time, is off by e = b - v*d. Each crossing gives one such e with
the speed v; a two-parameter recursive least squares (with a little process noise, so it tracks) learns (b, d).
Later `pos` records of that source are corrected: t - d, value - b."""

from __future__ import annotations

import dataclasses
from collections import deque
from typing import Any

import numpy as np

from .measure import Measurement


class Calib:
    B_MAX, D_MAX, SO_MAX = 0.2, 0.5, 0.05

    def __init__(self, hub: Any) -> None:
        self.hub = hub
        self.reset()

    def reset(self) -> None:
        self.th: dict[str, np.ndarray] = {}  # source -> [bias m, lag s]
        self.P: dict[str, np.ndarray] = {}
        self.n: dict[str, int] = {}
        self.raw: dict[tuple[str, int], deque] = {}  # (source, slot) -> recent raw (t, s)
        self.pend: dict[int, list] = {}  # slot -> crossings waiting for a later raw sample (tc, s_fix, v)

    def _th(self, src: str) -> np.ndarray:
        if src not in self.th:
            self.th[src], self.P[src], self.n[src] = np.zeros(2), np.diag([0.05 ** 2, 0.2 ** 2]), 0
        return self.th[src]

    def correct(self, m: Measurement) -> Measurement:
        th, tm = self._th(m.source), self.hub.tm
        self.raw.setdefault((m.source, m.slot), deque(maxlen=60)).append((m.t, m.value))
        self._resolve(m.slot)
        return dataclasses.replace(m, t=m.t - th[1], value=(m.value - th[0]) % tm.L)

    def on_sector(self, slot: int, j: int, tc: float, s_fix: float, v: float) -> None:
        self.pend.setdefault(slot, []).append((tc, s_fix, v, j))
        del self.pend[slot][:-8]
        self._resolve(slot)

    def _resolve(self, slot: int) -> None:
        tm = self.hub.tm
        for (src, sl), q in self.raw.items():
            if sl != slot or len(q) < 2:
                continue
            for c in list(self.pend.get(slot, [])):
                tc, s_fix, v, j = c
                th = self._th(src)
                if j > 0:
                    tc += th[1]  # where the car really was at tc is shown `lag` later in the source's own time
                if q[-1][0] < tc:
                    continue  # no sample after the crossing yet
                self.pend[slot].remove(c)
                pts = [k for k in range(1, len(q)) if q[k - 1][0] <= tc <= q[k][0]]
                if not pts:
                    continue  # the crossing is outside what we kept
                k = pts[0]
                (t0, s0), (t1, s1) = q[k - 1], q[k]
                w = (tc - t0) / (t1 - t0) if t1 > t0 else 0.0
                s_cam = s0 + w * tm.wrap(s1 - s0)
                a, b = q[max(0, k - 3)], q[min(len(q) - 1, k + 2)]  # the speed from the source's own series around the crossing
                if b[0] - a[0] > 0.05:
                    v = tm.wrap(b[1] - a[1]) / (b[0] - a[0])
                if j == 0:  # T0 is the datum: it calibrates the source
                    self._rls(src, tm.wrap(s_cam - s_fix), v)
                elif self.n[src] >= 3 and abs(v) > 0.2:  # a calibrated source says where the sensor of sector j really is
                    r = tm.wrap(s_cam - th[0] - s_fix)
                    off = self.hub.sector_off
                    off[j] = max(-self.SO_MAX, min(self.SO_MAX, off.get(j, 0.0) + 0.1 * (r - off.get(j, 0.0))))

    def _rls(self, src: str, e: float, v: float) -> None:
        th, P = self._th(src), self.P[src]
        if v < 0.2 or abs(e) > 0.5:
            return  # standing, or a gross miss (a wrong lap): not a calibration sample
        H = np.array([1.0, -v])
        S = float(H @ P @ H) + 0.02 ** 2
        K = P @ H / S
        th = th + K * (e - H @ th)
        self.th[src] = np.array([max(-self.B_MAX, min(self.B_MAX, th[0])), max(0.0, min(self.D_MAX, th[1]))])
        self.P[src] = (np.eye(2) - np.outer(K, H)) @ P + np.diag([1e-6, 1e-6])  # a little process noise: it tracks
        self.n[src] += 1

    def describe(self, src: str, sector_off: dict | None = None) -> str:
        if sector_off is not None:
            return " ".join(f"sector {j}: {100 * o:+.1f} cm" for j, o in sorted(sector_off.items())) or "T0 is the reference"
        if src not in self.th or self.n[src] == 0:
            return ""
        return f"lag {1000 * self.th[src][1]:.0f} ms, bias {100 * self.th[src][0]:+.1f} cm ({self.n[src]} crossings)"
