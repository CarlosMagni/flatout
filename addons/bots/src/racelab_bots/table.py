"""Pilot "table": the MPC pilot, with the throttle of a free road read in a table worked out beforehand.

For every place, speed and lane, the table holds the throttle that brings the car to the line soonest, the price of the offs it
risks included. It is worked out (dynamic programming) from the car's own motor sheet and from how often a car left a corner at
that sideways force: 7900 real ones, 2026-12-21 and 22. The place and the speed it is told are not sure, so the table is made for a
corner that may begin a little sooner and a speed a little higher. A corner the car has learnt to hold less weighs more, and the
table is made again. An order reaches the car late: the table is read where the car will be by then. With a sheet that says how fast its
drivers held a corner, it can be brought to those speeds (`as_held`), never over them.

The speed told jumps by 0.2 to 0.4 m/s; in between, the car can only do what its motor does on the orders it was sent. So the pilot
keeps its own reckoning from those, which what it is told corrects little by little: simulated with the real sensor's noise, that
halves the offs. Behind a car or by a wreck the table drives on, no faster than leaves it the room to brake (`FreeRoad._ahead`).
All the rest stays the MPC pilot's: finding its place again, lanes, learning.
"""

from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from racelab.bots.profiles import pos_sigma
from racelab.calibration import CORNER_STEP_M, PUSH_MAX, corners

from .mpc import CUT_END_M, CUT_V
from .net import FreeRoad

logger = logging.getLogger(__name__)

DT, DV, SPEEDS = 0.05, 0.05, 111  # s one step of the table stands for; m/s between its speeds, up to 5.5
ORDER_S = 0.09  # s from the pilot's decision to the rails, on top of the sheet's latency (as the MPC's)
# chance that a car leaves a corner it enters at this sideways force (m/s²: speed² x the tightest curvature of its lane in there) ...
LEAVE = ((0.0, 0.002), (4.0, 0.003), (7.0, 0.009), (9.0, 0.021), (11.0, 0.050), (13.0, 0.102), (15.0, 0.168), (18.0, 0.238), (22.0, 0.265), (40.0, 0.35))
# ... and counted again on drives rebuilt afterwards: 418 cars lost in 13923 corners, 2026-12-21 to 23. LEAVE was fitted on the speeds told
# live then, 0.45 m/s under those the cars really entered at (median), so half the force: it brakes for corners that hold
LEFT = ((0.0, 0.008), (8.0, 0.008), (10.0, 0.015), (13.0, 0.024), (16.0, 0.038), (20.0, 0.056), (25.0, 0.080), (30.0, 0.120), (40.0, 0.30))
HOLD, HOLD_M = (19.0, 2.0), 0.3  # ... and once in it, the force that throws it out (mean, spread), tried every HOLD_M metres
# in a corner and this far out of it, never more throttle. Cars lost by the bots per 100 s spent there, by the highest throttle of the last
# half second (2026-12-22 and 23): 0.4 at 7 and less, 3 +- 1 at 8 and 9 (11 cars), 14 +- 3 from 10 to 12 (27 cars), 17 +- 7 over
EXIT_M, EXIT_MAX = 0.5, 9
# the chance per second that the rear goes, in a corner or up to REAR_M after it: exp of this, times 1, the push that the throttle asks for
# (m/s², by the sheet, whatever the tyres then give), the sideways force (m/s²) and the speed (m/s). Fitted on the 32 times it went there,
# 2026-12-22 and 23. LEAVE, which looks at the entry only, expected 9 of the 20 of the 23rd
REAR, REAR_M = (-7.98, 0.591, 0.147, 1.109), 0.9
MOST = 1.2  # a corner that was passed clean again and again is believed to hold up to this share of the usual speed
CORNER_K = 1.0  # 1/m: the road bends by more than this in a corner (less: a narrowing, a bend taken flat out)
# from a careful driver (risk 0) to a bold one (risk 1): what an off costs (s), how unsure its speed (m/s) and place (m) are, and
# how much harder than measured it takes the forces
CAREFUL, BOLD = (12.0, 0.18, 0.15, 1.15), (4.0, 0.15, 0.10, 1.0)
UNSURE = 0.5  # sigmas of the told place that it reads ahead: after a hole of the sensor it is lost, and must not floor it
SPEED_GAIN, PLACE_GAIN, LOST_M = 0.07, 0.12, 1.5  # share of the gap to what it is told that its own reckoning takes back each step; a bigger jump is believed
WEAKEST, STEP = 0.7, 0.04  # a corner is never believed to hold less than this share of the usual speed; a learnt share that moved by less keeps the table
LATE_V = 0.03  # s: the speed told is that of so long before the time it carries, the place is not (2026-12-22, messages against rebuilt trajectories)
KEYS = ("k", "c", "tau_acc", "tau_coast", "b0", "b1", "drag", "min_move")
WAIT = False  # True: the table is worked out before the first order (tests, simulations faster than real time)
_made: dict[tuple, np.ndarray] = {}  # the last tables, for a bot set again on the same track and car


def bound(geo: dict[str, Any], held: tuple, force: np.ndarray, before_m: float) -> np.ndarray:
    """Per lane and place, the fastest the car may go: what its drivers held there (`held`: (lane, from m, speeds) per corner), never more,
    less where the bot has learnt that the corner holds less (`force` over 1), and from `before_m` sooner. NaN where nobody knows."""
    n, length, out = geo["n"], geo["length"], np.full((2, geo["n"]), np.nan)
    at = (np.arange(n) / n - geo["finish"]) * length
    for lane, start, v in held:
        x = ((at - start + CORNER_STEP_M / 2) % length) / CORNER_STEP_M - 0.5
        there = x < len(v) - 0.5
        out[lane, there] = np.interp(x[there], np.arange(len(v)), v)
    out *= np.minimum(force ** -0.5, 1.0)
    for _ in range(round(before_m / geo["ds"])):
        out = np.fmin(out, np.roll(out, -1, 1))
    return out


def cares(geo: dict[str, Any], at: tuple) -> np.ndarray:
    """Per place, how many times the price an off counts: `at` = (m after the line where a corner begins, times), from there to the next
    corner. Where none begins within 0.3 m of it, or past the end of the lap (another track): nothing."""
    n, length, inside = geo["n"], geo["length"], np.abs(np.asarray(geo["kappa"])) > CORNER_K
    starts, out = np.flatnonzero(inside & ~np.roll(inside, 1)), np.ones(n)
    begun = (np.searchsorted(starts, np.arange(n), "right") - 1) % max(1, len(starts))  # per place, the corner begun last
    for m, times in (x for x in at if 0 <= x[0] < length):
        away = np.abs(((starts / n - geo["finish"]) * length - m + length / 2) % length - length / 2)
        out[np.isin(begun, np.flatnonzero(away < 0.3))] = times
    return out


def solve(geo: dict[str, Any], merges: tuple, motor: dict[str, float], cap: int, price: float, v_unsure: float, s_unsure: float,
          force: np.ndarray, laps: int = 3, held: np.ndarray | None = None, as_held: float = 0.0, cuts: tuple = (),
          rear: bool = False, care: np.ndarray | float = 1.0) -> np.ndarray:
    """throttle[lane, place, speed]. `force`: per lane and place, how much stronger than measured the corner's sideways force counts.
    `held`: per lane and place, the fastest it may ever go there (NaN: no such bound); a corner with one is entered at the risk
    counted on real drives (LEFT) as far as `as_held` says, 0 to 1. `cuts`: the changers (fraction of the road), after which the rail is cut.
    `rear`: throttle out of a corner has its own risk (REAR). `care`: per place, how many times the price an off at the entry of its corner or
    out of it counts (`cares`)."""
    n, ds, v = geo["n"], geo["ds"], np.arange(SPEEDS) * DV
    care = np.broadcast_to(care, n)
    road, bend = np.asarray(geo["kappa"]), np.abs(np.array(geo["lanes"]))
    stretch = 1 / (1 - np.array(geo["offs"]) * road)  # metres of the road's middle per metre of slot
    inside = np.abs(road) > CORNER_K
    enters = inside & ~np.roll(inside, 1)
    risk = np.zeros((2, n, SPEEDS))
    for lane in (0, 1):
        # a corner learnt to hold more (MOST) is entered faster, but what throws the car out once in it (HOLD) was measured
        f = v[None] ** 2 * (bend[lane] * np.maximum(force[lane], 1.0))[:, None]
        risk[lane] = np.where(inside[:, None], 0.5 * (1 + np.vectorize(math.erf)((f - HOLD[0]) / HOLD[1] / math.sqrt(2))) * ds / HOLD_M, 0.0)
        for j in np.flatnonzero(enters):
            end = j
            while inside[end % n] and end < j + n:
                end += 1
            tightest = max(bend[lane][i % n] * force[lane][i % n] for i in range(j, end))
            law, left = (np.interp(v ** 2 * tightest, *zip(*x)) for x in (LEAVE, LEFT))
            risk[lane, j] += care[j] * (law + (left - law) * (as_held if held is not None and np.isfinite(held[lane, j]) else 0.0))
    risk = risk.clip(0, 0.9)
    blur = np.exp(-0.5 * ((v[:, None] - v) / v_unsure) ** 2)
    risk = risk @ (blur / blur.sum(1, keepdims=True)).T
    reach = int(3 * s_unsure / ds) + 1
    w = np.exp(-0.5 * (np.arange(-reach, reach + 1) * ds / s_unsure) ** 2)
    risk = sum(a * np.roll(risk, d, 1) for a, d in zip(w / w.sum(), range(-reach, reach + 1)))
    if held is not None:
        risk[v > held[:, :, None]] = 1.0  # an off for sure, at every place it crosses so fast
    # what one step does, for every place, throttle and speed: how far (in places), and the speed after it
    u = np.array([0, *range(max(1, math.ceil(motor["min_move"])), cap + 1)])
    goal = (motor["k"] * u + motor["c"])[:, None]
    push = np.where(u[:, None] == 0, -(motor["b0"] + motor["b1"] * v), np.minimum((goal - v) / np.where(goal > v, motor["tau_acc"], motor["tau_coast"]), motor.get("push_max") or PUSH_MAX))
    after = np.clip(v + (push - motor["drag"] * bend[:, :, None, None] * v) * DT, 0, (SPEEDS - 1.001) * DV)  # [lane, place, throttle, speed]
    go = (v + after) / 2 * DT * stretch[:, :, None, None] / ds
    dead = np.zeros(n, bool)  # from a changer to the end of the cut after it: no 0 for a slow car (mpc.CUT_END_M)
    for at in cuts:
        dead[[int(at * n + m / ds) % n for m in np.arange(0, CUT_END_M, ds)]] = True
    slow = go < 1  # not out of its place yet: the time it takes to be, at this pace
    lasts = np.where(slow, DT / np.maximum(go, 1e-3), DT) + np.where(go > 1e-3, 0.0, 1e3)
    speed = np.where(slow, np.clip(v + (after - v) / np.maximum(go, 1e-3), 0, (SPEEDS - 1.001) * DV), after) / DV
    go = np.clip(go, 1, 58)
    far, low = go.astype(int), speed.astype(int)
    fg, fv, mid = go - far, speed - low, np.rint((np.arange(SPEEDS) + speed) / 2).astype(int).clip(0, SPEEDS - 1)
    ends = [(m[1], int(m[0] * n) % n, m[2]) for m in merges]  # a lane that ends in the other
    turning = np.convolve(np.tile(inside, 2), np.ones(int(EXIT_M / ds) + 1))[n:2 * n] > 0  # in a corner, or just out of it
    wild = np.where(u > max(EXIT_MAX, u[min(1, len(u) - 1)]), 1e6, 0.0)[:, None]
    spin = np.zeros((2, n, len(u), SPEEDS))
    if rear:
        near = np.convolve(np.tile(inside, 2), np.ones(int(REAR_M / ds) + 1))[n:2 * n] > 0
        asked = np.where(u[:, None] == 0, 0.0, ((goal - v) / motor["tau_acc"]).clip(0, 12))
        side = (v ** 2 * bend[:, :, None]).clip(0, 20)
        rate = np.exp(REAR[0] + REAR[1] * asked[None, None] + REAR[2] * side[:, :, None, :] + REAR[3] * v)
        spin = (1 - np.exp(-rate * np.minimum(lasts, 1.0))) * (price + 1.0) * (near * care)[None, :, None, None]
    end = n * laps
    left = np.zeros((2, end + 60, SPEEDS))  # s to the far end of the road, from there at that speed
    sums = np.concatenate([np.zeros((2, 1, SPEEDS)), np.cumsum(np.tile(risk, (1, laps + 1, 1)), 1)], 1)  # risk met along the road
    out, col = np.zeros((2, n, SPEEDS), np.uint8), np.arange(SPEEDS)
    for x in range(end - 1, -1, -1):
        j = x % n
        for lane in (0, 1):
            a, b, f, g, m = far[lane, j], low[lane, j], fg[lane, j], fv[lane, j], mid[lane, j]
            rest, met = left[lane], sums[lane]
            for one, at, other in ends:  # past its end it is the other lane, whatever step crosses it: known only to a step that
                if one == lane and (d := (at - j) % n) < 60:  # began right there, the table braked to 1 m/s to begin one there
                    rest = np.concatenate([rest[:x + d], left[other, x + d:x + 60]])
            then = (1 - f) * ((1 - g) * rest[x + a, b] + g * rest[x + a, b + 1]) + f * ((1 - g) * rest[x + a + 1, b] + g * rest[x + a + 1, b + 1])
            offs = (1 - f) * met[x + a, m] + f * met[x + a + 1, m] - met[x, m]
            cost = lasts[lane, j] + then + offs * (price + 1.0) + (wild if turning[j] else 0.0) + spin[lane, j]
            best = cost.argmin(0)
            left[lane, x] = cost[best, col]
            if x < n:
                out[lane, j] = u[best]
    # (not as a cost: it would speed up past CUT_V to have its brake back)
    out[(out == 0) & dead[:, None] & (v < CUT_V)] = u[min(1, len(u) - 1)]
    return out


@dataclass
class TableProfile(FreeRoad):
    rate_step = 6  # it squeezes the trigger: full throttle at once spins the wheels out of a corner (seen on the track, 2026-12-23)
    kind = "table"

    # 0: corners as before; 1: as its drivers held them, by the car's sheet (docs/calibration.md). Over 0, never faster than they did
    as_held: float = 1.0
    # how bold its table is while `risk` is "auto": 0 careful .. 1 bold (0.5: as before). `risk` itself is also the MPC pilot's, wherever that
    # one drives (`trial`, `far_off` 0, no table yet): at 1 its price of an off falls there from about 16 m to 3
    bold: float = 0.5
    # corners it must not be bold in, {m after the line where one begins: how many times}. Over `bold` 0.5 an off there costs up to so many times
    # more (at 1): it takes them about as before; at 0.5 and under, no difference. For those that this car leaves more often than the laws above
    # say (the BMW's bots: 24 times in 628 passes of two of them, 12 in 1865 of the six others, 2026-12-21 to 26), or where being bold would have
    # it come in at speeds that it was lost at
    care_at: dict = field(default_factory=dict)
    rear_care: float = 1.0  # 1: it weighs the chance that the rear goes as it pushes out of a corner; 0: as before

    _sheet_held, _sheet_length = (), 0.0  # the sheet's corners, (lane, from m, speeds) each, and the length of their track; not fields

    def __post_init__(self) -> None:
        if isinstance(self.as_held, bool) or not isinstance(self.as_held, (int, float)) or not 0 <= self.as_held <= 1:
            raise ValueError("as_held: number between 0 and 1 expected")
        if isinstance(self.bold, bool) or not isinstance(self.bold, (int, float)) or not 0 <= self.bold <= 1:
            raise ValueError("bold: number between 0 and 1 expected")
        if self.rear_care not in (0, 1):
            raise ValueError("rear_care: 0 or 1 expected")
        try:
            self._care = tuple(sorted((float(m), float(x)) for m, x in self.care_at.items()))
            if not all(math.isfinite(m) and 1 <= x <= 10 for m, x in self._care):
                raise ValueError
        except (AttributeError, TypeError, ValueError):
            raise ValueError("care_at: {m after the line: 1 to 10} expected") from None
        super().__post_init__()
        self._gas = self._gas_key = self._gas_job = None  # the table in use, what it was made for, what is being made
        self._own = None  # (time, place m, speed): its own reckoning

    def to_dict(self) -> dict[str, Any]:
        d = super().to_dict()  # `care_at` is saved only where it is used: a RaceLab from before it refuses the whole pilot (an update undone)
        return d if self.care_at else {k: v for k, v in d.items() if k != "care_at"}

    def car_sections(self, sections: dict[str, Any] | None) -> None:
        super().car_sections(sections)
        sheet = corners(sections) or {"held": [], "length_m": 0.0}
        self._sheet_held = tuple((h["lane"], h["from_m"], tuple(h["v"])) for h in sheet["held"])
        self._sheet_length = sheet["length_m"]

    def _wanted(self, geo: dict[str, Any]) -> tuple:
        """What the table must be made for: track, motor, throttle allowed, boldness, what each corner is learnt to hold, what drivers held."""
        risk = float(self.bold if self.risk == "auto" else self.risk)
        share = [[round(min(MOST, max(WEAKEST, self.level * self._eff((lane, c)))) / STEP) for c in range(len(self._spans))] for lane in (0, 1)]
        merges = tuple((float(m["at"]) % 1.0, m["from_lane"], m["to_lane"]) for m in (self._ctx.geometry or {}).get("merges") or ())
        return (geo["n"], round(geo["length"], 3), round(float(np.abs(np.array(geo["lanes"])).sum()), 3), merges,
                (*(round(float(self._sheet[k]), 4) for k in KEYS), self._sheet.get("push_max") or PUSH_MAX), max(0, min(15, math.floor(self.cap * self.level))),
                tuple(round(a + (b - a) * risk, 3) for a, b in zip(CAREFUL, BOLD)), tuple(map(tuple, share)),
                (round(self.as_held, 2), self._sheet_held) if self.as_held and abs(geo["length"] - self._sheet_length) < 0.05 else (0.0, ()),
                tuple(float(c) % 1.0 for c in (self._ctx.geometry or {}).get("changers") or ()) if self.cut_care else (),
                bool(self.rear_care), tuple((m, round(1 + (x - 1) * (2 * risk - 1), 2)) for m, x in self._care) if risk > 0.5 else ())

    def _taught(self, geo: dict[str, Any]) -> bool:
        if self._sheet is None:
            return False
        key = self._wanted(geo)
        if key != self._gas_key:
            if key in _made:
                self._gas, self._gas_key = _made[key], key
            elif self._gas_job is None:
                self._gas_job = key
                job = threading.Thread(target=self._make, args=(key, geo, self._near_np.copy(), dict(self._sheet)), name="table pilot", daemon=True)
                job.start()
                if WAIT:
                    job.join()
                    self._gas, self._gas_key = _made[key], key
            if self._gas_key is not None and key[:6] != self._gas_key[:6]:
                return False  # another track, another car: the MPC pilot drives until its table is there
        return self._gas is not None

    def _make(self, key: tuple, geo: dict[str, Any], near: np.ndarray, motor: dict[str, float]) -> None:
        try:
            share = np.array(key[7], dtype=float).reshape(2, -1) * STEP  # (no corner at all: nothing to look up)
            force = np.where(near >= 0, 1 / share[:, near] ** 2, 1.0) if share.size else np.ones((2, geo["n"]))
            price, v_unsure, s_unsure, harder = key[6]
            as_held, held = key[8]
            held = bound(geo, held, force, s_unsure) if held else None
            table = solve(geo, key[3], motor, key[5], price, v_unsure, s_unsure, force * harder, held=held, as_held=as_held, cuts=key[9], rear=key[10],
                          care=cares(geo, key[11]))
            while len(_made) > 15:
                _made.pop(next(iter(_made)))
            _made[key] = table
        except Exception:
            logger.exception("table pilot: no table, the MPC pilot drives")
            _made[key] = None
        self._gas_job = None

    def _go(self, geo: dict[str, Any], lane: int, s: float, v: float, start: float, end: float) -> tuple[float, float]:
        """Where the car is at `end` and its speed, from `start`, by its motor on the orders already sent."""
        m, n, t = self._sheet, geo["n"], start
        while t < end - 1e-9:
            h = min(0.025, end - t)
            u = self._sent_at(t - m["latency_s"] - ORDER_S + 1e-3)
            j = int(((s / geo["length"] + geo["finish"]) % 1.0) * n) % n
            goal = m["k"] * u + m["c"]
            a = -(m["b0"] + m["b1"] * v) if u < m["min_move"] else min((goal - v) / (m["tau_acc"] if goal > v else m["tau_coast"]), m.get("push_max") or PUSH_MAX)
            after = max(0.0, v + (a - m["drag"] * abs(geo["lanes"][lane][j]) * v) * h)
            s, v, t = s + (v + after) / 2 * h / (1 - geo["offs"][lane][j] * geo["kappa"][j]), after, t + h
        return s, v

    def _think(self, geo: dict[str, Any], now: float) -> float:
        pos, length, m = self._ctx.pos, geo["length"], self._sheet
        v = max(0.0, float(pos["v"]))
        told, s = now - pos.get("age_ms", 0) / 1000 - LATE_V, pos["s"] * length - v * LATE_V
        s_told = s
        lanes = (int(pos.get("lane") == 1),) if pos.get("lane_known") is not False else (0, 1)
        if self._own is not None and 0 < told - self._own[0] < 1.5 and not self._stands(now):  # (held, it stands: its motor would have it drive on, into the next corner)
            s1, v1 = self._go(geo, lanes[0], self._own[1], self._own[2], self._own[0], told)
            off = (s - s1 + length / 2) % length - length / 2
            if abs(off) < LOST_M:
                share = 1 - (1 - SPEED_GAIN) ** ((told - self._own[0]) / DT), 1 - (1 - PLACE_GAIN) ** ((told - self._own[0]) / DT)
                s, v = s1 + share[1] * off, max(0.0, v1 + share[0] * (v - v1))
        if self._own is None or told > self._own[0]:
            self._own = (told, s, v)
        # what it doubts, or was just told, of being further than it reckons: it is ready for the road from here to there
        reach = max(UNSURE * pos_sigma(pos.get("conf")), (s_told - s + length / 2) % length - length / 2, 0.0)
        s, v = self._go(geo, lanes[0], s, v, told, now + m["latency_s"] + ORDER_S)
        j, i = int(((s / length + geo["finish"]) % 1.0) * geo["n"]) % geo["n"], min(SPEEDS - 1, round(v / DV))
        w = [(j + d) % geo["n"] for d in range(int(reach / geo["ds"] + 0.5) + 1)]
        u = min(int(self._gas[lane, w, i].min()) for lane in lanes)
        return float(min(max(u, (m.get("breakaway") or m["min_move"])) if v < 0.1 else u, math.floor(self.cap * self.level)))


from .brain import Pilot  # noqa: E402  (as in mpc.py)

PILOT = Pilot(TableProfile, "Worked-out table (beta)", "pilot.table.label", (
    {"key": "cap", "label_key": "profile.cap", "min": 0, "max": 15},
    {"key": "as_held", "label_key": "pilot.table.as_held", "min": 0, "max": 100, "scale": 100},
    {"key": "bold", "label_key": "pilot.table.bold", "min": 0, "max": 100, "scale": 100},
    {"key": "trial", "label_key": "pilot.table.trial", "min": 0, "max": 1},
    {"key": "target_ms", "label_key": "profile.fallback_time", "min": 1, "max": 120, "scale": 0.001}), needs=("positions", "map"))
