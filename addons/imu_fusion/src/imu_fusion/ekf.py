"""One car: an EKF on [s, v, gyro z bias] fed by `Measurement`s (measure.py), by `kind`, whoever sent them:
absolute fixes (`pos`, `sector`), speed (`speed`, and `dspeed` as the speed model's feed-forward), and the IMU's
`yaw` (= v*kappa(s)), `ay` (= v^2*kappa(s)) and `accel`; `lane` and `off` are votes / flags.
The lane is a log-odds `llr` (> 0 = lane 1) that IMU radius, camera and changer transitions vote on.
"""

from __future__ import annotations

import dataclasses
import math
from collections import deque

import numpy as np

from .locator import Locator
from .measure import Measurement
from .params import Params
from .speed import Motor, Profile
from .trackmap import TrackMap

RAW_MAX = 15.0  # m/s²: a sample over this is a knock at a joint, not the motor
CRASH_ROLL, STALL_ROLL, STALL_V = 2.0, 0.6, 1.0  # rad/s, rad/s, m/s: see Car.why_off
PUT_BACK_CONF = 0.25  # the most a car put back by hand is sure of its place at first (the bots drive on from 0.3)


class Car:
    def __init__(self, slot: int, tm: TrackMap, p: Params, hooks: list | None = None,
                 acc: dict | None = None, sector_off: dict | None = None) -> None:
        self.slot, self.tm, self.p = slot, tm, p
        self.acc = acc if acc is not None else {}  # shared: 'source.kind' -> EW mean of normalised innovation^2
        self.sector_off = sector_off if sector_off is not None else {}  # shared: sector -> learnt sensor offset (m)
        self.hist: deque = deque()  # (t_event, snapshot before it, action): the last hist_window_s, for late data
        self.replays = 0
        self._depth, self.replaying, self._skip_learn, self._nu2, self._y = 0, False, False, None, 0.0
        self.hooks = hooks if hooks is not None else []  # called after each prediction: (car, dt, s_old, imu_active)
        self.x = np.array([0.0, p.init_speed, 0.0])
        self.P = np.diag([tm.L ** 2, 1.0, 0.05 ** 2])
        self.t: float | None = None
        self.locked = False  # a first fix tells where the car is
        self.level_known = True  # False: its chip's vertical is not known yet, its speed not to be believed (inputs.Node)
        # what the speed gained since the start, from the accelerometer's own samples: [(t, m/s)], ~0.6 s. The filtered
        # acceleration is 0.02 to 0.11 s late: the speed made of it was too, and a bot braked late, then too long
        self._dv: deque[tuple[float, float]] = deque(maxlen=64)
        self._roll: deque[tuple[float, float]] = deque(maxlen=64)  # (t, roll / pitch rate): did it tumble? (see why_off)
        self._coast: tuple[float, float] | None = None  # a silent car's place and speed if it has no power (see advance)
        self.llr, self.lane_pub = 0.0, 0  # lane log-odds; the lane held (hysteresis)
        self.cost: list[float] | None = None
        self.curve_t = 0.0
        self.throttle: int | None = None  # bot: throttle RaceLab applies; None = a human drives it
        self.armed_t: float | None = None  # last time a lane request was pending
        self.motor, self.profile = Motor(tm, p), Profile(tm, p)
        self._bot = False
        self.off_impact, self.off_t = False, None  # a jolt was felt (and when)
        self.ax = 0.0  # forward acceleration (IMU, bias-corrected): the mean of the speed prediction
        self.imu_t = self.abs_t = None  # last IMU record; last absolute fix (pos / sector)
        self.seen: dict[str, float] = {}  # source name -> time of its last record
        self.fixes = self.imu_n = 0
        self._imu_dt, self._g = 0.0, None
        # the last yaw rates and lateral accelerations (time, value): the lane vote reads both at the same instant
        self._gh: deque = deque(maxlen=16)
        self._v_heard = 0.0
        self._ah: deque = deque(maxlen=16)
        self._pass = [0.0, 0.0, 0, 0, 0.0]  # the curve being passed: sum |a_y|, sum w², samples, lefts - rights, its curvature
        self._r_seen: dict[bool, float] = {}  # the last radius measured in a left (True) / right curve
        self.r_off: float | None = None  # this car's radius offset (m): its sensor is not on the guide
        self.shake = 1.0  # the acceleration's fast noise (m/s²): under still_vib_ms2 the car is not moving
        # in its rhythm: the lap before this one was driven through with no crash, no put-back, the locator never lost.
        # Then the lap profile is how this car laps, and the locator leans on it between the curves.
        self.rhythm, self._jumps = False, 0
        self.loc: Locator | None = None  # a car with an IMU: the particle filter that says where it is (locator.py)
        self.lap_s: float | None = None  # the last time between two crossings of the finish line
        # a car seen crossing the line while its node was silent drives without its IMU (worn braids: the node keeps
        # restarting, the motor keeps pushing): for it a silence is not a stop but a stretch driven on the speed model,
        # and the locator starts wide at each return, used once it has found the car. Until a whole lap with the node alive.
        self.blind, self.silent_t = False, None
        self.innov: dict[str, list[float]] = {}

    # ------------------------------------------------------------------ lane
    @property
    def lane_known(self) -> bool:
        return bool(abs(self.llr) > self.p.lane_llr_hyst)  # (a numpy bool: the page's JSON refused it, error 500)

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

    def ratio(self) -> float:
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
            if self.imu_t is not None and t - self.imu_t > self.p.off_silence_s:
                self.silent_t = t
                if self.blind:
                    self.loc = None  # the speed model carries on from here
            if (self.loc is not None and not self.blind) or self.overdue(t):
                # an IMU car gone silent has no power (the rails feed its node): it stands where it stopped, not
                # where a speed model would drive it. A car with no IMU whose crossing is overdue: the same.
                # Until the silence is an "off" (off_silence_s) it may be a braid bounce, or its node starting again while
                # the car drives: it is told to go on at its last speed, the most it may be doing. Published as standing,
                # or as slowing down (until 2026-12-22), a bot gave it throttle and met the next corner at full speed.
                silent = t - self.imu_t if self.imu_t is not None else math.inf
                h = t - self.t if self.t is not None else 0.0
                if self.loc is not None and silent < self.p.off_silence_s and self.t is not None:
                    s, v = self._coast or (self.x[0], self.x[1])
                    v1 = max(0.0, v - self.p.coast_decel * h) if silent > self.p.boot_s else v
                    self._coast = ((s + (v + v1) / 2 * h) % self.tm.L, v1)  # where it is if it had no power: told if it is off
                    self.x[0] = (self.x[0] + self.x[1] * h) % self.tm.L
                else:
                    if self._coast:
                        self.x[0] = self._coast[0]
                    self.x[1], self._coast = 0.0, None
                self.t = t
                return
        n = math.ceil(dt / 0.1)
        for k in range(n):
            self._predict(dt / n, self.t + dt * (k + 1) / n)
        self.t = t
        for hook in self.hooks:
            hook(self, dt, s_old, imu)

    def _predict(self, dt: float, t: float) -> None:
        p, L, r = self.p, self.tm.L, self.ratio()
        s0 = self.x[0]
        self.x[0] = (s0 + r * (self.x[1] + self.ax * dt / 2) * dt) % L
        self.x[1] = max(self.x[1] + self.ax * dt, 0.0)
        F = np.array([[1, r * dt, 0], [0, 1, 0], [0, 0, 1.0]])
        # white acceleration noise (continuous form): the speed's uncertainty grows by accel_sigma per sqrt(second)
        # whatever the step. The old per-step form (q*dt^2) made it grow sqrt(dt / 1 s) as slowly: 10x too slowly at the
        # IMU's 100 Hz, so sigma_s stayed at a few cm while the car was metres away and every correction got gated.
        q = p.accel_sigma ** 2
        Q = np.array([[q * r * r * dt ** 3 / 3, q * r * dt ** 2 / 2, 0], [q * r * dt ** 2 / 2, q * dt, 0],
                      [0, 0, p.bias_walk ** 2 * dt]])
        Q[0, 0] += p.pos_walk ** 2 * dt
        self.P = F @ self.P @ F.T + Q
        for i, (c, _) in enumerate(self.tm.changers):
            if (c - s0) % L <= (self.x[0] - s0) % L < L / 2 and (c - s0) % L > 0:
                self._changer_pass(i, t)
        for c, _a, b in self.tm.merges:  # a narrowing: whatever lane it was on, it is on that one now
            if (c - s0) % L <= (self.x[0] - s0) % L < L / 2 and (c - s0) % L > 0:
                self._vote(b, p.lane_vote_merge)

    def _update(self, name: str, y: float, H: list[float], R: float, gate: float | None = None) -> bool:
        """Scalar measurement in plain floats (3x3 through numpy costs more than it saves)."""
        P = self.P.tolist()
        h0, h1, h2 = H
        ph = [P[i][0] * h0 + P[i][1] * h1 + P[i][2] * h2 for i in range(3)]  # P H'
        S = h0 * ph[0] + h1 * ph[1] + h2 * ph[2] + R
        self.innov[name] = (y, y * y / S)  # rounded when shown
        self._nu2, self._y = y * y / S, y
        gated = bool(gate and y * y > gate * gate * S)
        if gated:  # an outlier is down-weighted, not dropped: dropping can lock a lost filter out
            R += y * y / (gate * gate) - S
            S = y * y / (gate * gate)
        K = [v / S for v in ph]
        x = self.x
        x[0], x[1], x[2] = x[0] + K[0] * y, x[1] + K[1] * y, x[2] + K[2] * y
        # P - P H' H P / S (K = P H' / S is the optimal gain, also for the gated, inflated R, so this equals the Joseph form)
        self.P = np.array([[P[i][j] - K[i] * ph[j] for j in range(3)] for i in range(3)])
        x[0] %= self.tm.L
        x[1] = max(x[1], 0.0)
        return gated

    # ------------------------------------------------------------------ history: late measurements
    _SNAP = ("t", "locked", "llr", "lane_pub", "curve_t", "armed_t", "ax", "off_impact", "off_t", "imu_t", "abs_t", "_imu_dt", "_g",
             "fixes", "imu_n", "_bot", "lap_s", "blind", "silent_t", "rhythm", "_jumps", "r_off")

    def _snapshot(self):
        mo, pr = self.motor, self.profile
        return (self.x.copy(), self.P.copy(), None if self.cost is None else list(self.cost),
                {a: getattr(self, a) for a in self._SNAP}, (mo.g, mo.v, mo.d, mo.last), (list(pr.v), pr.last))

    def _restore(self, s) -> None:
        x, P, cost, attrs, mo, pr = s
        self.x, self.P, self.cost = x.copy(), P.copy(), None if cost is None else list(cost)
        for a, v in attrs.items():
            setattr(self, a, v)
        self.motor.g, self.motor.v, self.motor.d, self.motor.last = mo
        self.profile.v, self.profile.last = list(pr[0]), pr[1]

    def _do(self, t_event: float, action: tuple) -> bool:
        """Run an action (a measurement or a clock advance), remembering the state before it."""
        if self.locked:
            self.hist.append((t_event, self._snapshot(), action))
            while self.hist and self.hist[0][0] < (self.t or t_event) - self.p.hist_window_s:
                self.hist.popleft()
        self._depth += 1
        try:
            if action[0] == "m":
                return self._apply(action[1])
            self.advance(action[1])
            return False
        finally:
            self._depth -= 1

    def tick(self, now: float) -> None:
        """The clock moves a car with no live IMU on."""
        if self.locked and self.t is not None and now > self.t:
            self._do(now, ("adv", now))
        else:
            self.advance(now)

    def apply(self, m: Measurement) -> bool:
        """One measurement, by kind. Returns True when it was an outlier and got gated. In order: applied now.
        Late (older than the car's time): the car goes back to that time and replays what came after; older than
        the history: applied at the oldest kept state with the measurement's own sigma inflated by its age."""
        if self._depth or self.replaying:  # derived (the speed model's, from inside an advance) or being replayed
            return self._apply(m)
        if self.loc is not None and m.kind in self.LOCATOR:
            return self._apply(m)  # the locator keeps its own time and history: nothing to replay
        if not self.locked or self.t is None or m.t >= self.t - 1e-6:
            return self._do(m.t, ("m", m))
        t_now, hist = self.t, list(self.hist)
        i = next((k for k, h in enumerate(hist) if h[0] > m.t), None)
        if i is not None and m.t >= hist[0][1][3]["t"] - 1e-6:  # inside the history: exact replay
            m2, saved, base = m, hist[i:], i
        elif hist and m.t < hist[0][1][3]["t"]:  # older than the oldest kept state
            m2, saved, base = self._inflate(m, hist[0][1][3]["t"] - m.t, hist[0][1]), hist, 0
        else:  # nothing newer than it was recorded: apply at the current state, a little late
            m2, saved, base = self._inflate(m, t_now - m.t, self._snapshot()), [], None
        self.replays += 1
        if base is not None:
            self._restore(hist[base][1])
            while len(self.hist) > base:
                self.hist.pop()
        self._skip_learn = m2 is not m
        try:
            gated = self._do(m2.t, ("m", m2))
        finally:
            self._skip_learn = False
        self.replaying = True
        try:
            for te, _, act in saved:
                self._do(te, act)
            if self.t < t_now:
                self._do(t_now, ("adv", t_now))
        finally:
            self.replaying = False
        return gated

    def _inflate(self, m: Measurement, age: float, snap) -> Measurement:
        """Older than the history: only the measurement's own sigma grows with its age (the state covariance is
        never touched, so a late record can only reduce the uncertainty). A position is also carried forward."""
        v = float(snap[0][1])
        if m.kind == "pos":
            return dataclasses.replace(m, t=m.t + age, value=(m.value + self.ratio() * v * age) % self.tm.L,
                                       sigma=m.sigma + self.p.late_speed_rel * v * age)
        if m.kind == "sector":  # _sector carries it forward by (car time - its time)
            return dataclasses.replace(m, sigma=m.sigma + self.p.late_speed_rel * v * age)
        return dataclasses.replace(m, t=m.t + age, sigma=m.sigma * (1 + age / self.p.late_tau_s))

    # ------------------------------------------------------------------ measurements
    LOCATOR = {"accel", "yaw", "ay", "restart"}  # the IMU's records, once the car has a locator
    GATED = {"pos", "yaw", "ay"}  # outliers of these are down-weighted (see _update)
    LEARNED = {"pos", "speed", "yaw", "ay"}  # kinds whose source accuracy is learnt (the CU's crossings are the reference)

    def factor(self, source: str, kind: str) -> float:
        p = self.p
        return min(p.acc_max, max(p.acc_min, math.sqrt(self.acc.get(f"{source}.{kind}", 1.0))))

    def _apply(self, m: Measurement) -> bool:
        learn = m.kind in self.LEARNED and m.source != "model"
        if learn:
            m = dataclasses.replace(m, sigma=m.sigma * self.factor(m.source, m.kind))
        self._nu2 = None
        gated = self._dispatch(m)
        if learn and self._nu2 is not None and not gated and not self.replaying and not self._skip_learn:
            key = f"{m.source}.{m.kind}"
            self.acc[key] = (1 - self.p.acc_alpha) * self.acc.get(key, 1.0) + self.p.acc_alpha * self._nu2
        return gated

    def _dispatch(self, m: Measurement) -> bool:
        k, p = m.kind, self.p
        name = f"{m.source}.{k}"
        self.seen[m.source] = m.t
        gate = p.gate_sigma if k in self.GATED else None
        if k == "sector":
            return self._sector(name, m)
        if k == "off":
            self.off_impact, self.off_t = bool(m.value), m.t
        elif k == "lane":
            self._vote(int(m.value), p.lane_vote_camera)
        elif k == "dspeed":
            self.x[1] = max(self.x[1] + m.value, 0.0)
        elif k == "accel":
            prev, self.imu_t, self._coast = self.imu_t, m.t, None
            self.imu_n += 1
            self.shake = m.sigma if m.source != "model" else 1.0
            if m.raw is not None and not self.replaying:
                t0, v0 = self._dv[-1] if self._dv else (m.raw[0], 0.0)
                if m.raw[0] > t0 or not self._dv:
                    a = max(-RAW_MAX, min(RAW_MAX, m.raw[1])) * p.ax_gain
                    self._dv.append((m.raw[0], v0 + a * min(m.raw[0] - t0, 0.05)))
            self._imu_dt = min(0.1, m.t - prev) if prev is not None and m.t > prev else 0.0
            if self.loc is None and not self.replaying:
                seed = self.slot + 1000 * int(p.pf_seed)
                self.loc = (Locator(self.tm, p, seed, float(self.x[0]), math.sqrt(self.P[0, 0]), float(self.x[1]))
                            if self.locked else Locator(self.tm, p, seed))
                if self.blind:  # somewhere around where the speed model has it, or anywhere
                    self.loc.scatter(p.putback_sigma_m, p.putback_any)
            if self.locked:
                self.ax = p.ax_gain * m.value if self.located else 0.0
                self.advance(m.t)
        elif k == "restart":
            if self.loc is not None and not self.replaying:
                self.loc.gap(m.value, m.sigma > 0, self._v_ref())
                self._located(m.t)
        elif k == "yaw" and self.loc is not None:
            self._g = m.value
            if m.raw is not None and not self.replaying:
                self._roll.append(m.raw)
            if not self.replaying:
                self._gh.append((m.t, m.value))
            if not self.replaying and self.loc.step(m.t, m.value - self.x[2], self._mean_ax(self.loc.t, m.t), self._v_ref(),
                                                        still=self.shake < p.still_vib_ms2):
                if not self.locked and self.loc.sigma_s < p.conf_sigma_lo_m:
                    self._lock(self.loc.mean_s, self.loc.sigma_s, m.t)  # found from the curves alone, before any crossing
                    self.t = m.t
            self._located(m.t)
        elif k == "ay" and self.loc is not None:
            if not self.replaying:
                self._ah.append((m.t, m.value))
            if self.located and self._gh:
                t = min(m.t, self._gh[-1][0])  # the two filters have different delays: the older of the two times
                self._pass_vote(self._at(self._gh, t) - self.x[2], self._at(self._ah, t))
                self.profile.learn(self.x[0], self.x[1])
        elif not self.locked and k != "pos":
            pass
        elif k == "pos":
            self.advance(m.t)
            self.abs_t = m.t
            if not self.locked:
                self._lock(m.value, m.sigma, m.t)
            elif self.loc is not None:
                if not self.replaying:
                    self.loc.pos(m.value, m.sigma)
                self._located(m.t)
            else:
                return self._update(name, self.tm.wrap(m.value - self.x[0]), [1, 0, 0], m.sigma ** 2, gate)
        elif k == "speed":
            self.advance(m.t)
            self._update(name, m.value - self.x[1], [0, 1, 0], m.sigma ** 2)
        elif k == "yaw":
            kap, dk = self._kap()
            v, rel = self.x[1], p.kappa_rel_err
            self._g = m.value
            return self._update(name, m.value - (v * kap + self.x[2]), [v * dk, kap, 1.0], m.sigma ** 2 + (rel * m.value) ** 2, gate)
        elif k == "ay":
            kap, dk = self._kap()
            v, rel = self.x[1], p.kappa_rel_err
            gated = self._update(name, m.value - v * v * kap, [v * v * dk, 2 * v * kap, 0.0], m.sigma ** 2 + (rel * m.value) ** 2, gate)
            if self._g is not None:
                self._radius_vote(self._imu_dt, self._g - self.x[2], m.value)
            self.profile.learn(self.x[0], self.x[1])
            return gated
        return False

    def _gained(self, t0: float, t1: float) -> float:
        """The speed gained between two times (m/s), by the accelerometer's own samples."""
        if len(self._dv) < 2:
            return 0.0
        t, v = zip(*self._dv)
        a, b = np.interp((t0, t1), t, v)
        return float(b - a)

    def _mean_ax(self, t0: float | None, t1: float) -> float:
        if t0 is None or t1 - t0 < 1e-3 or len(self._dv) < 2:
            return 0.0
        return self._gained(t0, t1) / (t1 - t0) / (self.p.ax_gain or 1.0)  # (the locator applies ax_gain itself)

    @staticmethod
    def _at(h: deque, t: float) -> float:
        """The value of a short (time, value) history at time t. The yaw rate and the lateral acceleration go through
        filters of different delays, and a_y / w² only is a radius when both are of the same instant (a curve lasts
        half a second)."""
        prev = None
        for cur in reversed(h):
            if cur[0] <= t:
                if prev is None or prev[0] <= cur[0]:
                    return cur[1]
                return cur[1] + (prev[1] - cur[1]) * (t - cur[0]) / (prev[0] - cur[0])
            prev = cur
        return h[0][1]

    def _v_ref(self):
        """The speed model's speed for the locator: the motor model's for a bot, the lap profile (per bin) for a human."""
        if self.throttle is not None:
            return (self.motor.v if self._bot else None) if self.p.pf_bot_model else None
        return np.asarray(self.profile.v) if self.rhythm else None

    @property
    def located(self) -> bool:
        """The locator says where the car is (else: the speed model and the crossings)."""
        return self.locked and self.loc is not None and not (self.blind and self.loc.sigma_s >= self.p.conf_sigma_lo_m)

    def _located(self, t: float) -> None:
        """The locator's estimate is the car's: s, v and their spread."""
        lo = self.loc
        if lo is not None:
            self._v_heard = lo.mean_v  # the last speed its own sensor gave
        if not self.located:
            return
        ahead = max(0.0, min(0.1, (self.t or t) - lo.t)) if lo.t is not None else 0.0  # the car's clock may be a few ms on
        v = max(0.0, lo.mean_v + (self._gained(lo.t, lo.t + ahead) if lo.t is not None else 0.0))
        self.x[0], self.x[1] = (lo.mean_s + (lo.mean_v + v) / 2 * ahead) % self.tm.L, v
        b = self.P[2, 2]
        self.P = np.diag([max(lo.sigma_s, 1e-3) ** 2, max(lo.sigma_v, 1e-2) ** 2, b])

    def _conf(self) -> float:
        """The confidence of the place: its spread's, and no more than "doubtful" until a car put back by hand went
        through the turns that tell one place from another (Locator.turns_left)."""
        c = self.p.conf(math.sqrt(self.P[0, 0]))
        return min(c, PUT_BACK_CONF) if self.loc is not None and (self.loc.turns_left or not self.level_known) else c

    def overdue(self, now: float) -> bool:
        """A car with no IMU, driven by a speed model alone, that should have crossed the line long ago: it is not
        where the model says (it crashed, or stands)."""
        if self.loc is not None or self.abs_t is None or self.seen.get("camera", -1e9) > now - 2.0:
            return False
        lap = self.lap_s if self.lap_s is not None else self.tm.L / max(self.profile.mean(), 0.2)
        return now - self.abs_t > self.p.overdue_laps * lap

    def _lock(self, s: float, sigma: float, t: float) -> None:
        self.x[0], self.P[0, 0], self.locked = s, sigma ** 2, True
        self.motor.anchor(s)
        self.profile.last = (s, t)

    def _sector(self, name: str, m: Measurement) -> bool:
        """A CU crossing at a known s: the anchor (never gated; a car that disagrees beyond the gate is put back on it).
        Its s is the map's plus the sensor offset learnt for that sector (calib.py). Not advanced to: the car's own
        clock is the reference."""
        j = int(m.value)
        s_nom = self.tm.fix_s(j)
        if s_nom is None:
            return False
        p, tc, gated = self.p, m.t, False
        s_fix = s_nom + self.sector_off.get(j, 0.0)
        if self.t is None:
            self.t = tc
        if not self.locked:
            self._lock(s_fix, m.sigma, tc)
            self.t = max(self.t, tc)
        else:
            r, v = self.ratio(), self.x[1]
            s_meas = s_fix + r * v * (self.t - tc)  # the car moved on since the crossing
            R = m.sigma ** 2 + (r * v * p.fix_jitter_s) ** 2
            y = self.tm.wrap(s_meas - self.x[0])
            if y * y > p.gate_sigma ** 2 * (self.P[0, 0] + R):  # the filter was lost, sure of a wrong s: the crossing wins
                self.innov[name] = (y, y * y / (self.P[0, 0] + R))
                self.x[0] = s_meas % self.tm.L
                self.P[0, :] = self.P[:, 0] = 0.0
                self.P[0, 0] = R
            else:
                gated = self._update(name, y, [1, 0, 0], R)
            self.motor.on_fix(s_fix)
            lo = self.loc
            clean = lo is None or (lo.jumps == self._jumps and not self.blind)
            if j == 0 and lo is not None:
                self.rhythm, self._jumps = clean and self.fixes > 0, lo.jumps
            self.profile.on_fix(s_fix, tc, learn=clean, straights=lo is not None and self.located)
        if j == 0 and self.abs_t is not None and tc > self.abs_t:
            self.lap_s = tc - self.abs_t if self.seen.get("cu0") is not None else None
        if j == 0:
            self.seen["cu0"] = tc
        if not self.replaying and j == 0:
            if self.imu_t is not None and self.t - self.imu_t > p.off_silence_s:
                self.blind, self.loc = True, None  # it crosses the line with no sample: it drives without its IMU
            elif self.silent_t is None or (self.abs_t is not None and self.silent_t < self.abs_t):
                self.blind = False
        if self.loc is not None and not self.replaying:
            self.loc.fix(s_fix, tc, math.hypot(p.fix_sigma_m, self.x[1] * p.fix_jitter_s))
            self._located(self.t)
        self.off_impact = False
        self.abs_t, self.fixes = tc, self.fixes + 1
        return gated

    def _pass_vote(self, w: float, ay: float) -> None:
        """The lane from one whole pass of a curve: sum |a_y| / sum w² is the radius driven (sample by sample the
        ratio is far too noisy for the 5 cm between the lanes' lines). Voted when the pass ends."""
        p, a = self.p, self._pass
        if abs(w) >= p.lane_pass_omega:
            k = self.tm.kap(None, self.x[0])[0]  # the tightest the map shows along the pass: its curve, not its edges
            a[0], a[1], a[2], a[3] = a[0] + abs(ay), a[1] + w * w, a[2] + 1, a[3] + (1 if w > 0 else -1)
            a[4] = k if abs(k) > abs(a[4]) else a[4]
            return
        self._pass = [0.0, 0.0, 0, 0, 0.0]
        if a[2] < p.lane_pass_min or abs(a[3]) < 0.9 * a[2]:
            return
        left, r, kap = a[3] > 0, a[0] / a[1], a[4]
        if abs(kap) < 1.0 or (kap > 0) != left or self.tm.off <= 0:
            return  # the map has no such curve where the car is believed to be: not the moment to judge a lane
        rc = 1.0 / abs(kap)
        self._r_seen[left] = r - rc
        if len(self._r_seen) == 2:  # inner + outer average to the centre line: what is left is the car's own offset
            off = (self._r_seen[True] + self._r_seen[False]) / 2
            # by small steps: the two passes may have been on different lanes (a changer between them)
            self.r_off = max(-0.06, min(0.06, (self.r_off or 0.0) + 0.2 * (off - (self.r_off or 0.0))))
        d = (r - rc - (self.r_off or 0.0)) / self.tm.off  # +1 = the outer lane's line, -1 = the inner one's
        ev = max(-1.5, min(1.5, d)) * (1 if left else -1)  # outer on a left curve = the right lane = lane 1
        m = p.lane_llr_max
        self.llr = max(-m, min(m, p.lane_pass_keep * self.llr + p.lane_vote_pass * ev))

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
        silent = self.imu_t is not None and self.p.off_silence_s < now - self.imu_t and (
            self.loc is not None or now - self.imu_t < self.p.imu_lost_s)
        # a node is powered by the rails: a car really off the track goes silent. A jolt while the samples keep
        # coming is a hard corner or a knock, not a deslot: it only counts for impact_hold_s.
        jolt = self.off_impact and (self.off_t is None or now - self.off_t < self.p.impact_hold_s)
        return jolt or silent

    def why_off(self) -> str:
        """Why an IMU car is off, from its last half second before the silence. 1594 silences of 2026-12-21 and 22:
        "crash": it tumbled out of its slot (roll or pitch over 2 rad/s; 2.3 m/s in the median, turning hard);
        "stall": it stood, or crawled, dead calm (0.7 m/s, 6 times in 10 on a switch piece's dead spot);
        "cut": it drove normally: its power, or its node's, went (a braid, a joint, a node stuck at its start)."""
        t1 = self.imu_t if self.imu_t is not None else 0.0
        roll = max((r for t, r in self._roll if t1 - 0.5 <= t), default=0.0)
        if roll > CRASH_ROLL:
            return "crash"
        return "stall" if roll < STALL_ROLL and self._v_heard < STALL_V else "cut"

    def _silent_trust(self, now: float) -> float:
        """1 for a car that is heard; for a silent IMU car, down to 0 over silent_forget_s."""
        if self.loc is None or self.blind or self.imu_t is None or self.p.silent_forget_s <= 0:
            return 1.0
        return max(0.0, min(1.0, 1.0 - (now - self.imu_t - self.p.off_silence_s) / self.p.silent_forget_s))

    def stale(self, now: float) -> bool:
        """A human with no IMU and no fix for a few laps: the profile alone has drifted off."""
        if not self.locked:
            return True
        if self.throttle is not None or self.imu_active(now):
            return False
        ref = max((t for t in (self.abs_t, self.imu_t) if t is not None), default=None)  # the last sign of it
        return ref is None or now - ref > self.p.lost_laps * self.tm.L / max(self.profile.mean(), 0.2)

    def position(self, now: float) -> dict | None:
        if self.stale(now):
            return None
        ahead = min(max(now - self.t, 0.0), 0.2) if self.t is not None else 0.0
        v0 = float(self.x[1])
        v = max(0.0, v0 + self._gained(self.t, now)) if ahead and self.located else v0  # (no sample after self.t: + 0)
        s = (self.x[0] + self.ratio() * (v0 + v) / 2 * ahead) % self.tm.L
        out = {"slot": self.slot, "s": round(s / self.tm.L, 5), "v": round(v, 3), "off": self.off(now),
               "conf": 0.0 if self.overdue(now) else round(self._conf() * self._silent_trust(now), 3)}
        if out["off"] and self.loc is not None:
            out["why"] = self.why_off()
        if self.lane_known:  # no `lane` = not known: RaceLab's map draws the car between the lanes
            out["lane"] = self.lane
        return out

    def info(self, now: float) -> dict:
        age = lambda t: None if t is None else round(now - t, 2)  # noqa: E731
        return {
            "slot": self.slot, "locked": self.locked, "s": round(float(self.x[0]), 3), "v": round(float(self.x[1]), 3),
            "gyro_bias": round(float(self.x[2]), 4), "sigma_s": round(float(math.sqrt(self.P[0, 0])), 3),
            "lane": self.lane, "lane_known": self.lane_known, "lane_confidence": round(self.confidence, 3),
            "off": self.off(now), "published": not self.stale(now), "innovation": {k: [round(a, 4), round(b, 2)] for k, (a, b) in self.innov.items()},
            "conf": round(self._conf(), 3),
            "inputs": {"fix": {"age_s": age(self.seen.get("cu")), "n": self.fixes},
                       "model": ("motor" if self.throttle is not None else "profile"),
                       "gain": round(self.motor.g, 3) if self.throttle is not None else None,
                       "imu": self.imu_active(now), "imu_age_s": age(self.imu_t), "located": self.located, "blind": self.blind,
                       "rhythm": self.rhythm, "still": self.shake < self.p.still_vib_ms2, "camera_age_s": age(self.seen.get("camera")),
                       "sources": {k: age(v) for k, v in self.seen.items()}},
        }
