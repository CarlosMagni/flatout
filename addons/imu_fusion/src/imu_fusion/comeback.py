"""Where a car is when its sensor is heard again: a small network, for the grid locator (grid.py).

A hole is one of several stories: its node was stuck for a second and the car drove on, a braid bounced and it coasted, it
stopped, it left the slot and was put back a little further. What tells them apart is what the car was doing (speed, sideways
load, a roll), what the bot had ordered, how long the hole is and the turns ahead. The network learnt it on 1055 holes of 51
recorded car-sessions whose trajectories were rebuilt afterwards from both ends (tools/train_comeback.py). On sessions it had
not seen it is within half a metre 95 % of the time after a braid bounce (0.25 to 0.6 s), 74 % after a put-back of 2.5 to 9 s,
53 % after a second of silence at full speed; it says how sure it is, and the turns that follow settle the rest. Tried and
dropped, no better: this driver's pace at that place, the orders given during the hole, which car it is.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Sequence
from pathlib import Path

import numpy as np

AHEAD_M = (0.0, 0.4, 0.8, 1.2, 1.8, 2.6)


def heard(tm, dt: float, rebooted: bool, t0: float, s: float, v: float, past: Sequence[tuple[float, float, float]],
          roll: Iterable[tuple[float, float]], orders: Sequence[tuple[float, float | None]]) -> np.ndarray:
    """What the network hears of a hole of `dt` s that began at `t0`, the car at `s` (m) doing `v`. `past`: its last (time, yaw
    rate, forward acceleration); `roll`: (time, roll and pitch rate); `orders`: (time, throttle; None = a human's) each time
    it changed."""
    p = [(y, a) for t, y, a in past if t0 - 0.35 < t <= t0 + 0.005]
    r = [x for t, x in roll if t0 - 0.35 < t <= t0 + 0.01]

    def order(t: float) -> float:
        u = next((u for x, u in reversed(orders) if x <= t), None)
        return -0.2 if u is None else u / 15

    k, n = np.asarray(tm._k[0]), tm.n
    bend = [float(k[int(((s + x) / tm.L + tm.finish) % 1.0 * n) % n]) / 4 for x in AHEAD_M]
    return np.array([math.log(dt), dt < 0.6, dt < 1.25, dt > 8.5, rebooted, v / 3, min(v * dt, 4.0) / 4, v * v / 6,
                     order(t0 - 0.3), order(t0 - 0.15), order(t0), max(r, default=0.0) / 5,
                     sum(a for _, a in p) / max(len(p), 1) / 5, sum(abs(y) for y, _ in p) / max(len(p), 1) / 5, *bend], dtype=float)


class Comeback:
    def __init__(self, path: Path = Path(__file__).with_name("comeback.json")) -> None:
        d = json.loads(path.read_text())
        self.mean, self.std = np.array(d["mean"]), np.array(d["std"])
        self.layers = [(np.array(w), np.array(b)) for w, b in d["layers"]]

    def __call__(self, x: np.ndarray) -> tuple[float, float, float, float, float]:
        """(metres it went, give or take, chance that it is around there, its speed, give or take)"""
        x = np.clip((x - self.mean) / self.std, -5, 5)
        for w, b in self.layers[:-1]:
            x = np.tanh(w @ x + b)
        far, spread, near, v, dv = (float(y) for y in self.layers[-1][0] @ x + self.layers[-1][1])
        return (far * 2, math.exp(min(1.5, max(-3.2, spread))), 1 / (1 + math.exp(-near - 2)),
                max(0.0, v), math.exp(min(1.0, max(-3.0, dv))))
