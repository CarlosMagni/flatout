"""Pilot "net": the MPC pilot, with the throttle of a free road given by a small neural network.

The network learnt to drive in a simulator of our own cars (tools/train_net.py): the motor of their calibration sheets,
the delay of an order, a place and a lane that are wrong or not known as often as on the track, turns left by chance as
fast as they were for real. It is told what the bot knows and no more: place, speed, confidence, lane, its last orders,
the road ahead, the corner limits this car has learnt, the throttle it is allowed, and what it saw and did at its last
eight decisions. All the rest stays the MPC pilot's: learning the limits,
following a car, passing a wreck, finding its place again. And it is the MPC pilot that drives a car without a motor
sheet, one with a motor unlike those the network learnt on, or any car on another track.
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .mpc import CAR_M, ORDER_S, MPCProfile

WEIGHTS = Path(__file__).with_name("net.json")
DT, TICKS = 0.05, 4  # s: the bots' tick; ticks from a position's time to the first effect of an order given on it
LOST = 0.0  # over this confidence the network also drives a car whose place is in doubt (0: never, it creeps like the MPC pilot's)
REP_S = 0.075  # s: a decision stands for two ticks, as in training
AHEAD = np.array([0.0, 0.1, 0.2, 0.3, 0.45, 0.6, 0.75, 0.9, 1.1, 1.3, 1.5, 1.75, 2.0, 2.4, 2.8, 3.3, 4.0, 5.0])  # m
SOON = np.array([0.0, 0.05, 0.1, 0.15, 0.2, 0.3, 0.4])  # s
KEYS = ("k", "c", "tau_acc", "tau_coast", "b0", "b1", "drag")
MID = np.array([0.25, 0.7, 0.35, 0.7, 3.0, 2.0, 0.35])
FREE_GRIP, V_TOP = 11.0, 6.0  # m/s² where no corner is, m/s
PRICE_S = (14.0, 2.0)  # s: what an off costs to a careful driver (risk 0), to a bold one (risk 1)
HAND_M = 1.5  # m kept over what it needs to slow down, for the MPC pilot to take over (FreeRoad._clear): the place told of a car off is that much too far one time in eight


def envelope(lim: np.ndarray, car: dict[str, float], ds: float) -> np.ndarray:
    """Fastest speed at each place [lane, place] from which the car's own brake (90 % of it) still makes every turn."""
    v, n = lim.copy(), lim.shape[1]
    b0, b1 = 0.9 * car["b0"], 0.9 * car["b1"]
    x = v[:, 0]
    for j in range(2 * n - 1, -1, -1):
        x = np.minimum(v[:, j % n], np.sqrt(x * x + 2 * (b0 + b1 * x) * ds))
        v[:, j % n] = x
    return v


@dataclass
class FreeRoad(MPCProfile):
    """The MPC pilot with another hand on the throttle of a free road (`_think`), once it is ready for this track and car
    (`_taught`); behind a car, by a wreck and when its place is lost it stays the MPC pilot."""

    trial: int = 0  # 1: lap by lap, drawn by lot, this pilot or the MPC pilot; tools/trial.py says which is worth more
    far_off: int = 1  # 1: a car that went off takes the throttle from it only once it is near enough to matter; 0: anywhere on the track

    rate_step = 15  # it does not go through the MPC's slower squeeze of the trigger
    arm = None  # who drives this lap of a trial, `kind` or "mpc" (the snapshot's `brain.arm`, kept in the recordings)

    def __post_init__(self) -> None:
        super().__post_init__()
        self._ctx = None
        self._bag, self._lap, self._lead_t = [], None, -math.inf

    def output(self, ctx: Any) -> int:
        self._ctx = ctx
        if not self.trial:
            self.arm = None
        elif ctx.laps != self._lap:  # two of each in every four laps: a track that changes is shared by both
            self._bag, self._lap = self._bag or random.sample([self.kind, self.kind, "mpc", "mpc"], 4), ctx.laps
            self.arm = self._bag.pop()
        return super().output(ctx)

    def _plan(self, geo: dict[str, Any], lane: int, s0: float, v0: float, now: float, lead: tuple | None = None,
              slow: list | tuple = (), unsure: float = 0.0, lanes: tuple[int, ...] | None = None) -> float:
        mine = self.arm != "mpc" and self._taught(geo)
        if lead is not None:
            self._lead_t = now
        wreck = any(not (mine and self.far_off and self._clear(z, s0, v0, unsure, geo["length"])) for z in slow)
        follow = wreck or now - self._lead_t < 1.0  # a car ahead that is not seen for a moment is still there
        self.rate_step = (type(self) if mine and not follow else MPCProfile).rate_step
        if not mine or follow:
            self._left()
            return super()._plan(geo, lane, s0, v0, now, lead, slow, unsure, lanes)
        self._mu = self._keep = None
        self._brake_now = False
        return self._think(geo, now)

    def _clear(self, zone: tuple[float, float, float], s: float, v: float, unsure: float, length: float) -> bool:
        """The slow zone (start m, length m, speed) of a car that went off is still far: from `v` there is room to brake to its speed."""
        if (s - zone[0]) % length < zone[1]:
            return False  # in it
        brake = lambda u: u * u / (2 * (self._sheet["b0"] + self._sheet["b1"] * u / 2))  # noqa: E731  (m from this speed to a stop)
        need = v * (self._sheet["latency_s"] + ORDER_S + DT) + max(0.0, brake(v) - brake(zone[2])) + CAR_M + HAND_M + unsure
        return (zone[0] - s) % length > need

    def _taught(self, geo: dict[str, Any]) -> bool:
        raise NotImplementedError

    def _think(self, geo: dict[str, Any], now: float) -> float:
        raise NotImplementedError

    def _left(self) -> None:
        """The MPC pilot drives this tick."""


@dataclass
class NetProfile(FreeRoad):
    kind = "net"

    def __post_init__(self) -> None:
        super().__post_init__()
        doc = json.loads(WEIGHTS.read_text())
        self._net = [(np.array(w), np.array(b)) for w, b in doc["layers"]]
        self._net_length = float(doc["length_m"])
        self._net_motors = np.array(doc["motors"]) if "motors" in doc else None  # per key, the lowest and highest it was taught on
        self._net_cap = bool(doc.get("cap"))  # it was taught to drive with its throttle capped, and is told where
        self._net_price = bool(doc.get("price"))  # ... and with offs that cost more or less, and is told how much
        self._net_mem = np.zeros((int(doc.get("memory", 0)), 3))  # its last decisions, newest first: speed told, speed foreseen, order
        self._net_t = self._net_key = self._net_mem_t = self._net_seen = None
        self._net_u = 0.0

    def output(self, ctx: Any) -> int:
        value = super().output(ctx)
        if len(self._net_mem) and ctx.pos and ctx.pos.get("s") is not None and getattr(self, "_geo", None) and self._car is not None and (
                self._net_mem_t is None or not 0 <= ctx.now - self._net_mem_t < REP_S):
            # what was seen and what was really ordered, whoever drove: the network, the MPC behind a car, the crawl
            seen = self._net_seen if self._net_seen is not None else self.features(self._geo, ctx.now)[:2]
            self._net_mem, self._net_mem_t = np.vstack([[*seen, value / 15], self._net_mem[:-1]]), ctx.now
        self._net_seen = None
        return value

    def _left(self) -> None:
        self._net_t = None

    def _taught(self, geo: dict[str, Any]) -> bool:
        """This track and a motor like those it learnt on? Elsewhere it is lost: on a car that brakes 1.5 times as hard as any
        of its three teachers it was 4 s a lap slower than the MPC pilot (simulated, 2026-12-23)."""
        if self._sheet is None or abs(geo["length"] - self._net_length) > 0.05:
            return False
        if self._net_motors is None:
            return True
        x = np.array([self._sheet[k] for k in KEYS])
        return bool((x > self._net_motors[:, 0] * 0.8).all() and (x < self._net_motors[:, 1] * 1.25).all())

    def _creep(self, v: float, last: float) -> float:
        """Its place in doubt, it goes on with its network, which was taught on such places; not where nobody knows."""
        pos, geo = self._ctx.pos, self._geo
        if not LOST or not self._taught(geo) or (pos.get("conf") or 0.0) < LOST:
            return super()._creep(v, last)  # ponytail: no eye for a lead car or a wreck here; give it one before raising LOST
        return self._think(geo, self._ctx.now)

    def _think(self, geo: dict[str, Any], now: float) -> float:
        if self._net_t is None or not 0 <= now - self._net_t < REP_S:
            x = self.features(geo, now)
            self._net_seen = x[:2]
            x = np.concatenate([x, [self.cap * self.level / 15] if self._net_cap else [],
                                [(PRICE_S[0] + (PRICE_S[1] - PRICE_S[0]) * self.risk_now) / 10] if self._net_price else [], self._net_mem.ravel()])
            for w, b in self._net[:-1]:
                x = np.tanh(w @ x + b)
            x = self._net[-1][0] @ x + self._net[-1][1]
            x[1:math.ceil(self.min_move - 1e-9)] = -np.inf  # (throttles that do not drive the car)
            x[max(0, min(15, math.floor(self.cap * self.level))) + 1:] = -np.inf
            self._net_t, self._net_u = now, float(np.argmax(x))
        return self._net_u

    def _roads(self, geo: dict[str, Any]) -> None:
        """Per place, on lane 0, on lane 1 and on the slower of both: the speed the corner holds, as learnt so far, and the
        fastest one from which the car can still brake for what comes."""
        grips = [self._grip(ln) for ln in (0, 1)]
        key = (id(geo), *(g.tobytes() for g in grips))
        if key == self._net_key:
            return
        near = self._near_np
        kap = np.abs(np.array([geo["lanes"][0], geo["lanes"][1]]))
        g = np.array([np.where(near >= 0, grips[ln][near] * np.asarray(self._rf[ln]), FREE_GRIP) for ln in (0, 1)])
        lim = np.minimum(np.sqrt(g / np.maximum(kap, 0.3)), V_TOP)
        self._net_lim = np.vstack([lim, lim.min(0)])
        self._net_env = envelope(self._net_lim, self._car, geo["ds"])
        self._net_kap, self._net_key = np.vstack([kap, kap.max(0)]), key

    def features(self, geo: dict[str, Any], now: float) -> np.ndarray:
        self._roads(geo)
        pos, n, length = self._ctx.pos, geo["n"], geo["length"]
        at = lambda s: (((s / length + geo["finish"]) % 1.0) * n).astype(int) % n  # noqa: E731  s: m from the finish line
        car, t0 = self._car, now - pos.get("age_ms", 0) / 1000
        known, conf = pos.get("lane_known") is not False, pos.get("conf")
        conf = 1.0 if conf is None else float(conf)
        ln = (1 if pos.get("lane") == 1 else 0) if known else 2
        s, told = pos["s"] * length, float(pos["v"])
        v, kap = told, self._net_kap[ln][at(np.array(s))]
        for j in range(TICKS):  # to where the order given now reaches the car
            u = self._sent_at(t0 + (j - TICKS + 1) * DT + 1e-3)
            goal = car["k"] * u + car["c"]
            a = -(car["b0"] + car["b1"] * v) if u < self.min_move else (goal - v) / (car["tau_acc"] if goal > v else car["tau_coast"])
            v2 = max(0.0, v + (a - car["drag"] * kap * v) * DT)
            s, v = s + (v + v2) / 2 * DT, v2
        fast = self._net_env[ln][at(s + v * SOON)]
        last = [self._sent_at(now - DT * (2 * j + 1) + 1e-3) / 15 for j in range(4)]
        return np.concatenate([[told / 3, v / 3, conf, conf < 0.3, known], last, self._net_lim[ln][at(s + AHEAD)] / 4, fast / 4,
                               np.clip(v - fast, -2, 2), np.array([car[k] for k in KEYS]) / MID - 1, [self.min_move / 5]])


from .brain import Pilot  # noqa: E402  (as in mpc.py)

PILOT = Pilot(NetProfile, "Neural network (beta)", "pilot.net.label", (
    {"key": "cap", "label_key": "profile.cap", "min": 0, "max": 15},
    {"key": "trial", "label_key": "pilot.net.trial", "min": 0, "max": 1},
    {"key": "target_ms", "label_key": "profile.fallback_time", "min": 1, "max": 120, "scale": 0.001}), needs=("positions", "map"))
