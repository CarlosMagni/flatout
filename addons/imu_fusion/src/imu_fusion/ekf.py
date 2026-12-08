"""One car: an EKF on [s, v, gyro z bias] fed by whatever is there.

- always: absolute fixes (CU crossings, camera) and a speed model (bot: motor model driven by
  the throttle RaceLab applies; human: lap-time profile) as a measurement of v;
- with an IMU: yaw rate = v*kappa(s), lateral accel = v^2*kappa(s), the curve radius for the lane.
The lane is a log-odds `llr` (> 0 = lane 1) that IMU radius, camera and changer transitions vote on.
"""

from __future__ import annotations

import math

import numpy as np

from .params import Params
from .speed import Motor, Profile
from .trackmap import TrackMap


class Car:
    def __init__(self, slot: int, tm: TrackMap, p: Params) -> None:
        self.slot, self.tm, self.p = slot, tm, p
        self.x = np.array([0.0, p.init_speed, 0.0])
        self.P = np.diag([tm.L ** 2, 1.0, 0.05 ** 2])
        self.t: float | None = None
        self.locked = False  # a first fix tells where the car is
        self.llr, self.lane_pub = 0.0, 0  # lane log-odds; the lane held (hysteresis)
        self.cost: list[float] | None = None
        self.curve_t = 0.0
        self.throttle: int | None = None  # bot: throttle RaceLab applies; None = a human drives it
        self.armed_t: float | None = None  # last time a lane request was pending
        self.motor, self.profile = Motor(tm, p), Profile(tm, p)
        self._bot = False
        self.off_impact = False
        self.ax = 0.0  # forward acceleration (IMU, bias-corrected): the mean of the speed prediction
        self.fix_t = self.imu_t = self.cam_t = None
        self.fixes = self.imu_n = 0
        self.innov: dict[str, list[float]] = {}

    # ------------------------------------------------------------------ lane
    @property
    def lane_known(self) -> bool:
        return abs(self.llr) > self.p.lane_llr_hyst

    @property
    def lane(self) -> int:
        """The most likely lane; flips only once the evidence passes the hysteresis."""
        if self.llr > self.p.lane_llr_hyst:
            self.lane_pub = 1
        elif self.llr < -self.p.lane_llr_hyst:
            self.lane_pub = 0
        return self.lane_pub

    @property
    def confidence(self) -> float:
        z = self.llr if self.lane == 1 else -self.llr
        return 1.0 / (1.0 + math.exp(-z))

    def _vote(self, lane: int, llr: float) -> None:
        m = self.p.lane_llr_max
        self.llr = max(-m, min(m, llr if lane == 1 else -llr))

    def _kap(self) -> tuple[float, float]:
        return self.tm.kap(self.lane if self.lane_known else None, self.x[0])

    def _r(self) -> float:
        return self.tm.ratio(self.lane if self.lane_known else None, self.x[0])

    def _changer_pass(self, i: int, t: float) -> None:
        """The car went by changer i: a pending lane request (a bot) flips it as the map allows."""
        self.cost, self.curve_t = None, 0.0
        armed = self.armed_t is not None and t - self.armed_t < self.p.lane_armed_hold_s
        self.armed_t = None
        if not armed:
            return
        move, v = self.tm.changers[i][1], self.p.lane_vote_changer
        if move == "to_left":
            self._vote(0, v)
        elif move == "to_right":
            self._vote(1, v)
        elif self.lane_known:
            self._vote(1 - self.lane, v)

    def set_lane_request(self, pending: bool, t: float) -> None:
        if pending:
            self.armed_t = t

    # ------------------------------------------------------------------ time
    def set_throttle(self, thr: int | None) -> None:
        self.throttle = thr

    def advance(self, t: float) -> None:
        """Predict to time t, then the speed model's measurement of v."""
        if self.t is None or not self.locked:
            self.t = t if self.t is None or t > self.t else self.t
            return
        dt = t - self.t
        if dt <= 0:
            return
        s_old, imu = self.x[0], self.imu_active(t)
        if not imu:
            self.ax = 0.0  # a stale reading must not keep accelerating the car
        n = math.ceil(dt / 0.1)
        for k in range(n):
            self._predict(dt / n, self.t + dt * (k + 1) / n)
        self.t = t
        r = self._r()
        if self.throttle is not None:
            if not self._bot:
                self.motor.v, self._bot = float(self.x[1]), True
            v_old = self.motor.v
            ref, sig = self.motor.step(dt, self.throttle, r), self.p.model_sigma_bot
            dv = ref - v_old
        else:
            self._bot = False
            ref, sig = self.profile.at(self.x[0]), self.p.model_sigma_human
            dv = ref - self.profile.at(s_old)
        if not imu:  # no accelerometer: the model says how the speed moves, then its level is a measurement
            self.x[1] = max(self.x[1] + dv, 0.0)
        self._update("model", ref - self.x[1], [0, 1, 0], sig ** 2 * max(1.0, self.p.model_tau_s / dt))

    def _predict(self, dt: float, t: float) -> None:
        p, L, r = self.p, self.tm.L, self._r()
        s0 = self.x[0]
        self.x[0] = (s0 + r * (self.x[1] + self.ax * dt / 2) * dt) % L
        self.x[1] = max(self.x[1] + self.ax * dt, 0.0)
        F = np.array([[1, r * dt, 0], [0, 1, 0], [0, 0, 1.0]])
        q = p.accel_sigma ** 2
        Q = np.array([[q * r * r * dt ** 4 / 4, q * r * dt ** 3 / 2, 0], [q * r * dt ** 3 / 2, q * dt * dt, 0],
                      [0, 0, p.bias_walk ** 2 * dt]])
        Q[0, 0] += p.pos_walk ** 2 * dt
        self.P = F @ self.P @ F.T + Q
        for i, (c, _) in enumerate(self.tm.changers):
            if (c - s0) % L <= (self.x[0] - s0) % L < L / 2 and (c - s0) % L > 0:
                self._changer_pass(i, t)

    def _update(self, name: str, y: float, H: list[float], R: float, gate: float | None = None) -> bool:
        Hm = np.asarray(H, dtype=float)
        PHt = self.P @ Hm
        S = float(Hm @ PHt) + R
        self.innov[name] = [round(y, 4), round(y * y / S, 2)]
        if gate and y * y > gate * gate * S:  # an outlier is down-weighted, not dropped: dropping can lock a lost filter out
            R += y * y / (gate * gate) - S
            S = y * y / (gate * gate)
        K = PHt / S
        self.x += K * y
        A = np.eye(3) - np.outer(K, Hm)
        self.P = A @ self.P @ A.T + R * np.outer(K, K)
        self.x[0] %= self.tm.L
        self.x[1] = max(self.x[1], 0.0)
        return True

    # ------------------------------------------------------------------ measurements
    def fix(self, sector: int, t_event: float) -> None:
        """A CU crossing: sector 1 = finish line, 2 / 3 = the map's Check Lanes."""
        s_fix = self.tm.fix_s(sector)
        if s_fix is None:
            return
        p, tc = self.p, t_event - self.p.fix_delay_s
        if self.t is None:
            self.t = tc
        if not self.locked:
            self.x[0], self.P[0, 0], self.locked = s_fix, p.fix_sigma_m ** 2, True
            self.motor.anchor(s_fix)
            self.profile.last = (s_fix, tc)
            self.t = max(self.t, tc)
        else:
            r, v = self._r(), self.x[1]
            s_meas = s_fix + r * v * (self.t - tc)  # the car moved on since the crossing
            R = p.fix_sigma_m ** 2 + (r * v * p.fix_jitter_s) ** 2
            self._update("fix", self.tm.wrap(s_meas - self.x[0]), [1, 0, 0], R)
            self.motor.on_fix(s_fix)
            self.profile.on_fix(s_fix, tc)
        self.off_impact = False
        self.fix_t, self.fixes = tc, self.fixes + 1

    def camera(self, t: float, s_frac: float, v: float | None, lane: int | None, off: bool | None) -> None:
        p = self.p
        self.advance(t)
        s_meas = s_frac * self.tm.L
        if not self.locked:
            self.x[0], self.P[0, 0], self.locked = s_meas, p.camera_sigma_m ** 2, True
            self.motor.anchor(s_meas)
            self.profile.last = (s_meas, t)
        else:
            self._update("camera", self.tm.wrap(s_meas - self.x[0]), [1, 0, 0], p.camera_sigma_m ** 2)
        if v is not None:
            self._update("camera_v", v - self.x[1], [0, 1, 0], p.camera_v_sigma ** 2)
        if lane in (0, 1):
            self._vote(lane, p.lane_vote_camera)
        if off is not None:
            self.off_impact = bool(off)
        self.cam_t = t

    def imu(self, t: float, a: tuple[float, float, float], g: tuple[float, float, float]) -> None:
        """One sample in SI, car axes (x forward, y left, z up); the gyro already minus its bias."""
        p = self.p
        prev, self.imu_t = self.imu_t, t
        self.imu_n += 1
        if math.sqrt(a[0] ** 2 + a[1] ** 2 + a[2] ** 2) > p.impact_ms2:
            self.off_impact = True
        if not self.locked:
            return
        self.ax = p.ax_gain * a[0]
        self.advance(t)
        k, dk = self._kap()
        v, rel = self.x[1], p.kappa_rel_err
        self._update("gyro", g[2] - (v * k + self.x[2]), [v * dk, k, 1.0],
                     p.gyro_sigma ** 2 + (rel * g[2]) ** 2, p.gate_sigma)
        k, dk = self._kap()
        v = self.x[1]
        self._update("ay", a[1] - v * v * k, [v * v * dk, 2 * v * k, 0.0],
                     p.ay_sigma ** 2 + (rel * a[1]) ** 2, p.gate_sigma)
        self._radius_vote(min(0.1, t - prev) if prev is not None and t > prev else 0.0, g[2] - self.x[2], a[1])
        self.profile.learn(self.x[0], self.x[1])

    def _radius_vote(self, dt: float, w: float, ay: float) -> None:
        """a_y / w^2 = the radius of the line the car is on: compare with each lane's radius."""
        p, s = self.p, self.x[0]
        if dt <= 0 or abs(self.tm.kap(None, s)[0]) < p.lane_min_kappa or abs(w) < p.lane_min_omega:
            return
        ks = [self.tm.kap(l, s)[0] for l in (0, 1)]
        c = [((ay - w * w / k) / (abs(ay) + 1.0)) ** 2 for k in ks]
        a = min(1.0, dt / p.lane_tau_s)
        self.cost = c if self.cost is None else [(1 - a) * o + a * n for o, n in zip(self.cost, c)]
        self.curve_t += dt
        if self.curve_t >= p.lane_min_curve_s:
            ev = max(-2.0, min(2.0, math.log((self.cost[0] + 1e-3) / (self.cost[1] + 1e-3)))) / 2.0
            m = p.lane_llr_max
            self.llr = max(-m, min(m, self.llr + ev * p.lane_vote_rate * dt))  # > 0: lane 1 fits better

    # ------------------------------------------------------------------ output
    def imu_active(self, now: float) -> bool:
        return self.imu_t is not None and now - self.imu_t < self.p.imu_active_s

    def off(self, now: float) -> bool:
        silent = self.imu_t is not None and self.p.off_silence_s < now - self.imu_t < self.p.imu_lost_s
        return self.off_impact or silent

    def stale(self, now: float) -> bool:
        """A human with no IMU and no fix for a few laps: the profile alone has drifted off."""
        if not self.locked:
            return True
        if self.throttle is not None or self.imu_active(now):
            return False
        ref = max((x for x in (self.fix_t, self.cam_t) if x is not None), default=None)
        return ref is None or now - ref > self.p.lost_laps * self.tm.L / max(self.profile.mean(), 0.2)

    def position(self, now: float) -> dict | None:
        if self.stale(now):
            return None
        ahead = min(max(now - self.t, 0.0), 0.2) if self.t is not None else 0.0
        s = (self.x[0] + self._r() * self.x[1] * ahead) % self.tm.L
        return {"slot": self.slot, "s": round(s / self.tm.L, 5), "lane": self.lane, "v": round(float(self.x[1]), 3),
                "off": self.off(now)}

    def info(self, now: float) -> dict:
        age = lambda t: None if t is None else round(now - t, 2)  # noqa: E731
        return {
            "slot": self.slot, "locked": self.locked, "s": round(float(self.x[0]), 3), "v": round(float(self.x[1]), 3),
            "gyro_bias": round(float(self.x[2]), 4), "sigma_s": round(float(math.sqrt(self.P[0, 0])), 3),
            "lane": self.lane, "lane_known": self.lane_known, "lane_confidence": round(self.confidence, 3),
            "off": self.off(now), "published": not self.stale(now), "innovation": self.innov,
            "inputs": {"fix": {"age_s": age(self.fix_t), "n": self.fixes},
                       "model": ("motor" if self.throttle is not None else "profile"),
                       "gain": round(self.motor.g, 3) if self.throttle is not None else None,
                       "imu": self.imu_active(now), "imu_age_s": age(self.imu_t), "camera_age_s": age(self.cam_t)},
        }
