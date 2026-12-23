"""Where a car is when its sensor is heard again: a small network, for the grid locator (grid.py).

A hole is one of several stories: its node was stuck for a second and the car drove on, a braid bounced and it coasted, it
stopped, it left the slot and was put back a little further. What tells them apart is what the car was doing (speed, sideways
load, a roll), how long the hole is, the turns ahead, and what the bot ordered before and during it. It starts from where the car
is if nothing went wrong (`drove`: its motor on those orders, a human's car at that driver's pace), and says how far from there.

It learnt on recorded sessions whose trajectories were rebuilt afterwards from both ends, so that the place is known at every
moment: on 1400 real holes, and on tens of thousands that never were, the sensor hidden in the middle of normal driving. Without
those, and without the orders of the hole, it said 1.5 m/s after any second of silence: a bot at 3 m/s on a straight believed it,
and left the next turn four times in ten (closed loop, 2026-12-23).
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Sequence
from pathlib import Path

import numpy as np

AHEAD_M = (0.0, 0.4, 0.8, 1.2, 1.8, 2.6)
# a car whose motor was not measured: the mean of four that were (the `motor` part of a sheet, docs/calibration.md)
MOTOR = {"k": 0.35, "c": 0.3, "tau_acc": 0.36, "tau_coast": 0.33, "b0": 2.7, "b1": 2.0, "drag": 0.39, "min_move": 4, "latency_s": 0.05}
# m/s²: a car never gains more than that, whatever its sheet says. The sheets were measured under throttle 11 or so: at 12 to 15 they
# give 5 to 7, the four cars did 3.7 to 4.6 (780 half tenths of a second, 2026-12-21 to 23)
PUSH = 4.5


def pull(m: dict[str, float], u: float, v):
    """The acceleration (m/s²) a motor gives on a straight at the speed `v` (a number or an array), on the order `u`."""
    if u < m["min_move"]:
        return -(m["b0"] + m["b1"] * v)
    goal = m["k"] * u + m["c"]
    return np.where(goal > v, np.minimum((goal - v) / m["tau_acc"], m.get("push", PUSH)), (goal - v) / m["tau_coast"])


def _order(orders: Sequence[tuple[float, float | None]], t: float) -> float | None:
    return next((u for x, u in reversed(orders) if x <= t), None)


def drove(tm, dt: float, t0: float, s: float, v: float, orders: Sequence[tuple[float, float | None]],
          pace: Sequence[float], motor: dict[str, float] | None = None) -> tuple[float, float]:
    """(metres, speed) after `dt` s (3 at most) if it just drove on: its `motor` on the orders given, or at this driver's `pace`
    (his speed per bin of the lap)."""
    m = motor or MOTOR
    kap, n, went, t, end = np.abs(tm._k[0]), tm.n, 0.0, t0, t0 + min(dt, 3.0)
    while t < end - 1e-6:
        h, at = min(0.05, end - t), (s + went) / tm.L % 1.0
        u = _order(orders, t - m["latency_s"])
        if u is None:
            a = (pace[min(int(at * len(pace)), len(pace) - 1)] - v) / 0.2 if v > 0 else 0.0  # (nobody knows when he starts)
        else:
            a = float(pull(m, u, v))
        w = max(0.0, v + (a - (0.0 if u is None else m["drag"] * float(kap[int((at + tm.finish) % 1.0 * n) % n]) * v)) * h)
        went, v, t = went + (v + w) / 2 * h, w, t + h
    return went, v


def heard(tm, dt: float, rebooted: bool, t0: float, s: float, v: float, past: Sequence[tuple[float, float, float]],
          roll: Iterable[tuple[float, float]], orders: Sequence[tuple[float, float | None]], pace: Sequence[float],
          motor: dict[str, float] | None = None) -> np.ndarray:
    """What the network hears of a hole of `dt` s that began at `t0`, the car at `s` (m) doing `v`. `past`: its last (time, yaw
    rate, forward acceleration); `roll`: (time, roll and pitch rate); `orders`: (time, throttle; None = a human's) each time
    it changed, the hole included; `pace`, `motor`: see `drove`."""
    p = [(y, a) for t, y, a in past if t0 - 0.35 < t <= t0 + 0.005]
    r = [x for t, x in roll if t0 - 0.35 < t <= t0 + 0.01]

    def order(t: float) -> float:
        u = _order(orders, t)
        return -0.2 if u is None else u / 15

    k, n = np.asarray(tm._k[0]), tm.n
    bend = [float(k[int(((s + x) / tm.L + tm.finish) % 1.0 * n) % n]) / 4 for x in AHEAD_M]
    went, w = drove(tm, dt, t0, s, v, orders, pace, motor)
    return np.array([math.log(dt), min(dt, 1.5), min(dt, 4.0) / 4, dt > 8.5, rebooted, v / 3, min(v * dt, 4.0) / 4, v * v / 6,
                     order(t0 - 0.3), order(t0 - 0.15), order(t0), max(r, default=0.0) / 5,
                     sum(a for _, a in p) / max(len(p), 1) / 5, sum(abs(y) for y, _ in p) / max(len(p), 1) / 5, *bend,
                     *(order(t0 + dt * f) for f in (0.25, 0.5, 0.75, 1.0)), went / 4, w / 3], dtype=float)


class Comeback:
    def __init__(self, path: Path = Path(__file__).with_name("comeback.json")) -> None:
        d = json.loads(path.read_text())
        self.mean, self.std = np.array(d["mean"]), np.array(d["std"])
        self.layers = [(np.array(w), np.array(b)) for w, b in d["layers"]]

    def __call__(self, x: np.ndarray) -> tuple[float, float, float, float, float]:
        """(metres it went, give or take, chance that it is around there, its speed, give or take)"""
        metres, speed = float(x[-2]) * 4, float(x[-1]) * 3  # if it just drove on
        x = np.clip((x - self.mean) / self.std, -5, 5)
        for w, b in self.layers[:-1]:
            x = np.tanh(w @ x + b)
        far, spread, near, v, dv, keeps_v, keeps_s = (float(y) for y in self.layers[-1][0] @ x + self.layers[-1][1])
        return (far * 2 + metres / (1 + math.exp(-keeps_s)), math.exp(min(1.5, max(-3.2, spread))), 1 / (1 + math.exp(-near - 2)),
                max(0.0, v + speed / (1 + math.exp(-keeps_v))), math.exp(min(1.0, max(-3.0, dv))))
