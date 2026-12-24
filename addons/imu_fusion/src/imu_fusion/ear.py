"""Where a car is, by ear: a recurrent network that hears the raw samples, for the tracks and the cars it was taught.

The locator (grid.py) weighs every place of the track against a model of the car and of its sensor. This network was taught
instead on recorded sessions whose trajectories were rebuilt afterwards from both ends. Every 50 ms it hears what the car gives,
and nothing that was worked out from it: the samples that came in, how long the car has been silent, the crossings of the line,
the orders sent to it, its motor. Its memory does the rest. On an evening it had never heard (4 cars, 30 min, 2026-12-22) it was
more than 0.5 m wrong 3.3 % of the time, the grid 6.2 %; the lane right 92 %, the grid 71 % (not known 26 %).

What it learnt is one track and a few cars, so its weights are data of this RaceLab, not a part of the add-on: a file of
<RaceLab data>/addons/imu_fusion/*.npz (`Model`). With no file for the track in use, or for another car, the locator speaks alone.
It runs next to the network in any case: what is not the place, the lane, the speed or the confidence stays its own (ekf.Car).
"""

from __future__ import annotations

import json
import logging
import math
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)
STEP_S, SLOTS = 0.05, 6  # one step of the network; the samples kept per step (100 Hz: 5, now and then 6)
LATE_S = 0.03  # a step waits this long for its last samples: RaceLab hands the radio's lines over 20 ms after the first of a batch
BEHIND_S = 5.0  # a loop that stood still for less than this makes up the steps it missed; for longer (a computer that slept), all starts again
MOTOR = ("k", "c", "tau_acc", "tau_coast", "b0", "b1", "drag", "min_move", "latency_s")  # the motor part of a calibration sheet
MOTOR_MID = np.array([0.25, 0.7, 0.35, 0.7, 3.0, 2.0, 0.35, 5.0, 0.05], np.float32)
HUMAN = -0.2  # the throttle of a human's car, which nobody knows
# what is heard at one step, in this order: 6 x (yaw rate, sideways, forward acceleration, roll or pitch rate, 1 = heard), newest
# first | time since the last sample (/ 3, log) | the silence that just ended (same) | the node restarted | a crossing was told, how
# late | time since that crossing | the last four orders | a lane request is pending | the motor | the throttle cap
AGE, GAP, BOOT, CROSSED, SINCE, ORDERS, ASKED, CAR, CAP = 30, 32, 34, 35, 37, 38, 42, 43, 52
HEARD = 53
TRACK_M, HEADING_RAD, HEADINGS = 0.05, 0.05, 64  # the same track: length and switches this close, and every heading of the lap


def track_print(tm: Any) -> dict[str, Any]:
    """What tells one track from another: its length, its heading all round from the finish line, its switches."""
    k = np.roll(np.asarray(tm._k[0]), -int(tm.finish * tm.n))
    turned = np.cumsum(k) * tm.ds
    return {"length_m": round(tm.L, 3), "heading": [round(float(x), 3) for x in turned[(np.arange(HEADINGS) * tm.n) // HEADINGS]],
            "changers": [[round(s, 3), move] for s, move in tm.changers], "merges": [[round(s, 3), a, b] for s, a, b in tm.merges]}


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if abs(a["length_m"] - b["length_m"]) > TRACK_M or np.abs(np.subtract(a["heading"], b["heading"])).max() > HEADING_RAD:
        return False
    return all(len(a[k]) == len(b[k]) and all(abs(x[0] - y[0]) < TRACK_M and x[1:] == y[1:] for x, y in zip(a[k], b[k]))
               for k in ("changers", "merges"))


class Model:
    """The weights of one track: `about` = {"track": track_print, "cars": {name, case aside: {"motor", "cap"}}, "conf": [chances,
    confidences], "lane": least chance of a lane that is told}. The motors are those the network learnt with, whatever the
    garage's sheets become: they tell it which car it hears."""

    def __init__(self, path: Path) -> None:
        with np.load(path) as d:
            self.about = json.loads(str(d["about"]))
            self.w = {k: d[k].astype(np.float32) for k in d.files if k != "about"}
        self.path, self.cars = path, {}
        for name, car in self.about["cars"].items():
            motor = np.array([car["motor"][k] for k in MOTOR], np.float32) / MOTOR_MID - 1
            self.cars[name.casefold()] = np.append(motor, np.float32(car["cap"] / 15))
        self.chances, self.confs = (np.array(x, float) for x in self.about["conf"])
        self.lane_from = float(self.about["lane"])
        self.start = np.zeros(self.w["gru.weight_hh"].shape[1], np.float32)
        self.bins = self.w["place.bias"].size // 2
        self.step(np.zeros(HEARD, np.float32), self.start)  # weights of another shape fail here, not on the track ...
        if not all(np.isfinite(x).all() for x in self.w.values()):  # ... and so does a teaching that diverged: one car nowhere, and RaceLab
            raise ValueError("a weight that is not a number")  # refuses the places of all

    def step(self, x: np.ndarray, h: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
        """-> (its memory, the chance of every [lane, place], the speed)"""
        w = self.w
        e = np.tanh(w["enc.weight"] @ x + w["enc.bias"])
        r, z, n = np.split(w["gru.weight_ih"] @ e + w["gru.bias_ih"], 3)
        r2, z2, n2 = np.split(w["gru.weight_hh"] @ h + w["gru.bias_hh"], 3)
        r, z = 1 / (1 + np.exp(-(r + r2))), 1 / (1 + np.exp(-(z + z2)))
        h = ((1 - z) * np.tanh(n + r * n2) + z * h).astype(np.float32)
        p = w["place.weight"] @ h + w["place.bias"]
        p = np.exp(p - p.max())
        return h, (p / p.sum()).reshape(2, -1), float((w["speed.weight"] @ h + w["speed.bias"])[0] * 3)


def find(folder: Path, tm: Any) -> Model | None:
    """The weights taught on this track, if there are some."""
    here = track_print(tm)
    for path in sorted(folder.glob("*.npz")):
        try:
            m = Model(path)
            if _same(m.about["track"], here):
                return m
        except Exception as e:  # any file may lie there: a bad one never stops the tracking
            log.warning("%s: no weights this version can use (%s: %s)", path, type(e).__name__, e)
    return None


class Ear:
    """One car's: what reaches it, with its time of arrival, and what the network makes of it at each step."""

    def __init__(self, model: Model, car: str, L: float) -> None:
        self.model, self.car, self.L, self.h = model, car, L, model.start
        self._const = model.cars[car.casefold()]
        self._samples: deque[tuple[float, tuple, bool]] = deque(maxlen=600)
        self._line: deque[tuple[float, float]] = deque()
        self._orders: deque[tuple[float, int | None]] = deque([(-math.inf, None)], maxlen=64)  # (sent at, throttle; None = a human's)
        self._asks: deque[tuple[float, bool]] = deque([(-math.inf, False)], maxlen=64)
        self._last = self._crossed = self._next = None
        self._turn, self._late = -math.inf, False  # the last turn of the loop, and whether it came late
        self.t: float | None = None  # the time of its last answer ...
        self.p: np.ndarray | None = None  # ... the chance of every [lane, place] (its bins, from the finish line on) ...
        self.s = self.v = self.near = 0.0  # ... the place (m), the speed, the chance that it is within 0.3 m of there
        self.lane1 = 0.5  # ... and the chance that it is on lane 1

    # what reaches the car, as it comes
    def sample(self, rx: float, a: tuple, g: tuple, restarted: bool) -> None:
        self._samples.append((rx, (g[2] / 6, a[1] / 15, a[0] / 10, max(abs(g[0]), abs(g[1])) / 5, 1.0), restarted))

    def crossing(self, told: float, at: float) -> None:
        self._line.append((told, at))

    def order(self, t: float, throttle: int | None) -> None:
        if throttle != self._orders[-1][1]:
            self._orders.append((t, throttle))

    def ask(self, t: float, pending: bool) -> None:
        if pending != self._asks[-1][1]:
            self._asks.append((t, pending))

    def listen(self, now: float) -> None:
        """Every step that is due at `now`. A loop that stood still publishes first, then reads the lines that waited: the steps
        it missed wait for its next turn, or they would hear a silence that there was not. One that is slow at every turn does not wait."""
        late = now - self._turn > 2 * STEP_S
        wait, self._late, self._turn = late and not self._late, late, now
        if self._next is None or now - self._next > BEHIND_S:
            self._next, self.h = now, self.model.start
        while not wait and self._next <= now - LATE_S:
            self.h, p, self.v = self.model.step(self.heard(self._next), self.h)
            self.p = p
            self.t, self._next = self._next, self._next + STEP_S
            self.lane1, q = float(p[1].sum()), p.sum(0)
            i = int(q.argmax())
            d = np.arange(-2, 3)
            m = q[(i + d) % len(q)]
            self.near = float(m.sum())
            self.s, self.v = (i + 0.5 + float(m @ d) / self.near) * self.L / len(q) % self.L, max(0.0, self.v)

    def heard(self, t: float) -> np.ndarray:
        """The step at `t`: what arrived before it, and was not heard yet."""
        x, got, gap, boot = np.zeros(HEARD, np.float32), [], 0.0, False
        while self._samples and self._samples[0][0] < t:
            rx, sample, restarted = self._samples.popleft()
            if self._last is not None and rx - self._last > 0.03:
                gap = max(gap, rx - self._last)
            self._last, boot = rx, boot or restarted
            got.append(sample)
        for i, sample in enumerate(reversed(got[-SLOTS:])):
            x[5 * i:5 * i + 5] = sample
        age, gap = 10.0 if self._last is None else min(10.0, t - self._last), min(10.0, gap)
        x[AGE:GAP], x[GAP:BOOT], x[BOOT] = (age / 3, math.log1p(age)), (gap / 3, math.log1p(gap)), boot
        while self._line and self._line[0][0] < t:
            told, self._crossed = self._line.popleft()
            x[CROSSED:SINCE] = 1.0, min(4.0, max(0.0, told - self._crossed) / 0.5)
        x[SINCE] = 3.0 if self._crossed is None else min(30.0, t - self._crossed) / 10
        x[ORDERS:ASKED] = self._last_orders(t)
        x[ASKED] = next(on for at, on in reversed(self._asks) if at < t)
        x[CAR:] = self._const
        return x

    def _last_orders(self, t: float) -> list[float]:
        """The throttle on its way at `t` and at the three steps before, newest first."""
        u = [next((u for at, u in reversed(self._orders) if at < t - k * STEP_S), None) for k in range(4)]
        return [HUMAN] * 4 if u[0] is None else [(x or 0) / 15 for x in u]

    # what it says
    @property
    def conf(self) -> float:
        """As sure of itself, as often, as the locator is: the bots' thresholds were set for that one's confidence."""
        return float(np.interp(self.near, self.model.chances, self.model.confs))

    @property
    def lane(self) -> int | None:
        return int(self.lane1 > 0.5) if max(self.lane1, 1 - self.lane1) >= self.model.lane_from else None
