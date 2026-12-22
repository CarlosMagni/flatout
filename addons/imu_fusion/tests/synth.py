"""Synthetic world: RaceLab's simulator drives a car round an assembled layout; its IMU is built from
the TRUE curvature of the simulated lane (not from the curvature the estimator derives from the map)."""

from __future__ import annotations

import math
import random

import numpy as np
from racelab.assembler import build
from racelab.sim.physics import Car
from racelab.sim.track import Track
from racelab.track import normalize_geometry

from imu_fusion.hub import G, Hub
from imu_fusion.params import Params
from imu_fusion.sources import RawSample
from imu_fusion.trackmap import towed

DT = 0.01


class World:
    """CU section, a Check Lane, a half turn (R1 60 deg x3), a lane changer, another half turn."""

    def __init__(self, changer: str = "changer-double", pieces: list[dict] | None = None) -> None:
        """`pieces`: another closed layout instead."""
        half = [{"piece": "curve-r1-60", "turn": "left"}] * 3
        plan = build(pieces or [{"piece": "cu-connecting-section"}, {"piece": "check-lane"}, *half, {"piece": changer}, *half])["geometry"]
        self.track = Track(plan=plan)
        self.meta = normalize_geometry(plan)  # what RaceLab's meta.track holds
        xs, ys, n = np.array(self.track._xs), np.array(self.track._ys), self.track.n
        ds = float(np.sum(np.hypot(np.diff(np.r_[xs, xs[0]]), np.diff(np.r_[ys, ys[0]])))) / n
        self.Lc, w = ds * n, 8
        head = np.unwrap(np.arctan2(np.roll(ys, -w) - np.roll(ys, w), np.roll(xs, -w) - np.roll(xs, w)))
        k = np.gradient(head, ds)
        self.kappa = np.convolve(np.r_[k[-40:], k, k[:40]], np.ones(81) / 81, mode="valid")[: n]

        self.body = []  # what the sensor of a car on each slot reads, per sample: (yaw rate / v, sideways acceleration / v²)
        for lane in (0, 1):
            k1 = np.array([self.kap(lane, (i + 0.5) / n) for i in range(n)])
            self.body.append(towed(k1, ds * (1 - (1 if lane == 0 else -1) * self.track.lane_offset * self.kappa), Params().tow_m))

    def kap(self, lane: int, u: float) -> float:
        k = float(self.kappa[int(u * self.track.n) % self.track.n])
        off = self.track.lane_offset
        return k / (1 - off * k) if lane == 0 else k / (1 + off * k)


def schedule(seed: int = 3):
    """Throttle 4..7 held for ~1.5 s at a time (stays under the critical speed of the tight lane)."""
    rng = random.Random(seed)
    state = {"until": 0.0, "thr": 6}

    def thr(t: float) -> int:
        if t >= state["until"]:
            state["until"], state["thr"] = t + rng.uniform(1.0, 2.0), rng.randint(4, 7)
        return state["thr"]
    return thr


def clip(x: float) -> int:
    return int(max(-32768, min(32767, round(x))))


def raw_sample(node: int, seq: int, t: float, a: tuple, g: tuple, rx: float, p: Params) -> RawSample:
    return RawSample(node, seq & 0xFFFF, int(t * 1e6) & 0xFFFFFFFF,
                     tuple(clip(x / G * p.accel_lsb) for x in a), tuple(clip(math.degrees(x) * p.gyro_lsb) for x in g), rx)


def run(hub: Hub, world: World, slot: int = 0, lane: int = 0, T: float = 40.0, speed_setting: int = 15, imu=lambda t: True,
        bot=False, request_at: float | None = None, camera_lane: bool = False, seed: int = 1, bias: float = 0.03,
        tick=False, fixes=True, by_position=False):
    """Drive the sim car for T s, feed the hub. Returns [(t, s error m, true lane, est lane)]. `bot`: the hub is told
    the throttle (state.bots); `request_at`: arm a lane change at that time (and tell RaceLab's state)."""
    rng, nrng = random.Random(seed), np.random.default_rng(seed)
    track, p, thr_of = world.track, hub.p, schedule(seed)
    car = Car(slot, track, rng, fuel_mode=False, pit_lane=False)
    car.lane, car.speed = lane, speed_setting
    car.s = track.lanes[lane].length - 0.3
    L, seq, out, t, v_prev = hub.tm.L, 0, [], 0.0, 0.0
    camera_done = False
    while t < T:
        thr = thr_of(t)
        if by_position:  # a human who brakes for the same corners every lap
            thr = 5 if abs(world.kappa[int(track.fraction(car.lane, car.s) * track.n) % track.n]) > 1.0 else 7
        if request_at is not None and abs(t - request_at) < DT / 2:
            car.armed = True
        pending = request_at is not None and 0 <= t - request_at < 0.3
        crossed = car.step(DT, thr)
        t = round(t + DT, 6)
        u = track.fraction(car.lane, car.s)
        yk, ak = (float(b[int(u * track.n) % track.n]) for b in world.body[car.lane])  # the body, and its sensor, are towed
        v = car.v
        if imu(t):
            a = (nrng.normal(0, 0.2) + (v - v_prev) / DT, v * v * ak + nrng.normal(0, 0.3), G + nrng.normal(0, 0.2))
            g = (nrng.normal(0, 0.01), nrng.normal(0, 0.01), v * yk + bias + nrng.normal(0, 0.02))
            hub.ingest(raw_sample(slot + 1, seq, t, a, g, t + rng.uniform(0, 0.004), p))
        seq += 1  # the node numbers every sample it takes, heard or not (a counter that restarts = a node that rebooted)
        v_prev = v
        if fixes and crossed is not None:
            hub.crossing(slot, 1, t - crossed + p.fix_delay_s)
        if camera_lane and not camera_done and hub.cars.get(slot) and hub.cars[slot].locked:
            hub.camera([{"slot": slot, "s": u, "lane": car.lane}], t)
            camera_done = True
        if tick and round(t / DT) % 5 == 0:
            hub.set_state({"bots": [{"slot": slot, "active": bot, "applied": thr, "lane_pending": pending}]})
            hub.tick(t)
        est = hub.cars.get(slot)
        if est is not None and est.locked:
            d = ((est.x[0] / L - u) + 0.5) % 1.0 - 0.5
            out.append((t, d * L, car.lane, est.lane, v, float(est.x[1]), u))
    return out


def errs(rows, after=8.0):
    e = np.array([abs(r[1]) for r in rows if r[0] > after])
    return float(np.percentile(e, 95)), float(e.max()), float(np.sqrt(np.mean(e ** 2)))
