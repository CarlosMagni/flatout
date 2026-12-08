"""The core, no I/O: nodes' raw samples + RaceLab's crossings / state + camera -> cars."""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from .ekf import Car
from .params import Params
from .sources import RawSample
from .trackmap import TrackMap

G = 9.80665


class Node:
    """One IMU node: raw -> SI with its axis signs, gyro bias learnt while the car stands still,
    node clock -> host clock, link statistics."""

    def __init__(self, node: int) -> None:
        self.node = node
        self.bias = [0.0, 0.0, 0.0]
        self.abias = [0.0, 0.0]  # accel x, y offset, learnt with the gyro bias
        self.last_seq: int | None = None
        self.lost = self.n = 0
        self.rx: deque[float] = deque()
        self.wraps, self.t_prev, self.offset = 0, 0, None
        self.still_t = 0.0
        self.still = False
        self.gyro = [0.0, 0.0, 0.0]
        self.last_rx: float | None = None
        self.t_node = 0.0

    def convert(self, s: RawSample, p: Params, throttle_zero: bool | None) -> tuple[float, tuple, tuple]:
        """-> (host time, accel m/s², gyro rad/s minus the learnt bias). `throttle_zero`: the
        slot's throttle is known to be 0 (True), known non-zero (False) or unknown (None)."""
        if s.t_us < self.t_prev - 2 ** 31:
            self.wraps += 1
        dt = (s.t_us - self.t_prev) % 2 ** 32 / 1e6 if self.n else 0.0
        self.t_prev = s.t_us
        self.t_node = (s.t_us + self.wraps * 2 ** 32) / 1e6
        d = s.rx - self.t_node
        # the smallest host-minus-node difference is the one with the least transport delay
        self.offset = d if self.offset is None or d < self.offset else self.offset + (d - self.offset) * 1e-3
        if self.last_seq is not None:
            gap = (s.seq - self.last_seq) & 0xFFFF
            if 1 < gap < 1000:
                self.lost += gap - 1
        self.last_seq, self.n, self.last_rx = s.seq, self.n + 1, s.rx
        self.rx.append(s.rx)
        while self.rx and s.rx - self.rx[0] > 1.0:
            self.rx.popleft()
        sg = p.signs(s.node)
        a = tuple(sg[i] * s.a[i] / p.accel_lsb * G for i in range(3))
        graw = [sg[3 + i] * s.g[i] / p.gyro_lsb * math.pi / 180 for i in range(3)]
        self.gyro = graw
        still = (throttle_zero is not False and math.sqrt(sum(x * x for x in graw)) < p.still_gyro_rad_s
                 and abs(math.sqrt(sum(x * x for x in a)) - G) < p.still_accel_ms2)
        self.still_t = self.still_t + dt if still else 0.0
        self.still = self.still_t >= p.still_min_s
        if self.still:
            k = min(1.0, dt / p.bias_tau_s)
            self.bias = [b + (g - b) * k for b, g in zip(self.bias, graw)]
            self.abias = [b + (x - b) * k for b, x in zip(self.abias, a[:2])]
        a = (a[0] - self.abias[0], a[1] - self.abias[1], a[2])
        return self.t_node + self.offset, a, tuple(g - b for g, b in zip(graw, self.bias))

    def info(self, now: float, slot: int | None) -> dict:
        return {"node": self.node, "slot": slot, "rate_hz": len(self.rx), "lost": self.lost, "n": self.n,
                "age_s": None if self.last_rx is None else round(now - self.last_rx, 2),
                "gyro": [round(g, 3) for g in self.gyro], "bias": [round(b, 4) for b in self.bias], "accel_bias": [round(b, 3) for b in self.abias],
                "still": self.still}


class Hub:
    def __init__(self, params: Params, clock: Callable[[], float] = time.monotonic) -> None:
        self.p, self.clock = params, clock
        self.tm: TrackMap | None = None
        self.cars: dict[int, Car] = {}
        self.nodes: dict[int, Node] = {}
        self.throttle: dict[int, int | None] = {}
        self.health: dict[str, int] = {}

    def set_map(self, geometry: dict[str, Any] | None) -> str | None:
        """New assembled map (`meta.track`, or a `track` event): cars start over. Returns an error text."""
        self.cars = {}
        try:
            self.tm = TrackMap(geometry) if geometry else None
        except (ValueError, KeyError, TypeError) as e:
            self.tm, err = None, str(e)
            return err
        return None

    def car(self, slot: int) -> Car | None:
        if self.tm is None:
            return None
        if slot not in self.cars:
            c = self.cars[slot] = Car(slot, self.tm, self.p)
            c.set_throttle(self.throttle.get(slot))
        return self.cars[slot]

    def set_state(self, state: dict[str, Any]) -> None:
        """RaceLab's state: what each bot is told (the speed model's input, the lane requests)."""
        now = self.clock()
        for b in state.get("bots") or []:
            slot = b["slot"]
            if b.get("active"):
                thr = b.get("applied") if b.get("applied") is not None else b.get("requested")
            else:
                thr = None
            self.throttle[slot] = thr
            car = self.cars.get(slot)
            if car:
                car.set_throttle(thr)
                car.set_lane_request(bool(b.get("lane_pending")) and thr is not None, now)

    def crossing(self, slot: int, sector: int, t: float) -> None:
        car = self.car(slot)
        if car:
            car.fix(sector, t)

    def camera(self, cars: list[dict[str, Any]], t: float) -> None:
        for c in cars:
            car = self.car(int(c["slot"]))
            if car:
                car.camera(t, float(c["s"]) % 1.0, c.get("v"), c.get("lane"), c.get("off"))

    def ingest(self, raw: RawSample) -> None:
        node = self.nodes.setdefault(raw.node, Node(raw.node))
        slot = self.p.node_slots.get(str(raw.node))
        thr = self.throttle.get(slot) if slot is not None else None
        t, a, g = node.convert(raw, self.p, None if thr is None else thr == 0)
        car = self.car(slot) if slot is not None else None
        if car:
            car.imu(t, a, g)

    def tick(self, now: float) -> list[dict]:
        """Cars without a live IMU are advanced by the clock; returns the positions to publish."""
        out = []
        for car in self.cars.values():
            if not car.imu_active(now):
                car.advance(now)
            pos = car.position(now)
            if pos:
                out.append(pos)
        return out

    def status(self, now: float) -> dict:
        return {"map": None if self.tm is None else {"length_m": round(self.tm.L, 3), "sectors": len(self.tm.sectors),
                                                      "changers": len(self.tm.changers)},
                "nodes": [n.info(now, self.p.node_slots.get(str(i))) for i, n in sorted(self.nodes.items())],
                "cars": [c.info(now) for _, c in sorted(self.cars.items())], "receiver": self.health}
