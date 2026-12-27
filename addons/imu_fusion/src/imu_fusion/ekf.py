"""One car: an EKF on [s, v, gyro z bias] fed by `Measurement`s (measure.py), by `kind`, whoever sent them:
absolute fixes (`pos`, `sector`), speed (`speed`, and `dspeed` as the speed model's feed-forward), and the IMU's
`yaw` (= v*kappa(s)), `ay` (= v^2*kappa(s)) and `accel`; `lane` and `off` are votes / flags.
The lane is a log-odds `llr` (> 0 = lane 1) that IMU radius, camera and changer transitions vote on.
"""

from __future__ import annotations

import dataclasses
import logging
import math
from collections import deque

import numpy as np

from .comeback import MOTOR, Comeback, _order, drove, heard
from .ear import Ear
from .grid import GridLocator
from .locator import Locator
from .measure import Measurement
from .params import Params
from .speed import Motor, Profile
from .trackmap import TrackMap

log = logging.getLogger(__name__)
RAW_MAX = 15.0  # m/s²: a sample over this is a knock at a joint, not the motor
CRASH_ROLL, STALL_ROLL, STALL_V = 2.0, 0.6, 1.0  # rad/s, rad/s, m/s: see Car.why_off
TUMBLE_ROLL = 3.5  # rad/s: over this just before a silence, 84 cars in 100 are off: 362 such silences lasted over 1.1 s, 69 were over by then (2026-12-21 to 26)
COMEBACK = Comeback()
HOLE_S = 0.25  # a hole shorter than this needs no guess: the car went on
SILENT_S = 0.1  # no sample for this long: a hole, the car goes on by its motor's model ...
HOLE_DRIFT = 0.9  # ... which is that many metres wrong after 1 s, as t^1.5 (700 holes, 2026-12-21 and 22)
# a hole that lasts (over imu_active_s) is seldom a car without power: its node hung as the rail was cut, and its guard starts it again
# 0.7 to 0.9 s later. A bot's motor went without for 0.1 s of it, then pushed on (the likeliest of 15 such holes, 2026-12-22 evening and
# 23, and of 8 others since; coasting all along is excluded). At the end of a hole it was told 0.38 +- 0.09 m too far, now 0.10 (50 holes)
DEAD_S = 0.1
# when an order reaches the motor is known to this much (s): it is heard with RaceLab's state (20 a second), the CU hands it over every 75 ms.
# In the 40 ms after a change the sheet was more than 3 m/s² off 20 to 57 times in 100, about 5 after 0.1 s (BMW and Audi, 2026-12-22 evening and 23)
ORDER_EARLY, ORDER_LATE = 0.05, 0.03
# the CU cuts all the rails for 7 s after a short circuit: a car that is back with the power stands where it rolled out, give or take (m), with
# this chance (34 cars, 2026-12-21 to 26; 0.9 of 31 in the race that judged it); one that comes back later was in a hand
CUT_S, CUT_STAYS = 9.0, (0.22, 0.8)
PUT_BACK_CONF = 0.25  # the most a car put back by hand, or lost, is sure of its place at first (the bots drive on from 0.3)
APART_M, APART_S = 1.0, 2.0  # the ear and the locator this far apart for this long: one of them is lost, the place is doubtful
# the car's motor, on the orders it was sent, says over FAST_V, the ear SLOWER less for SLOW_S, and the locator is nearer the motor (over
# ALSO above the ear): the ear hears a fast car as a slow one, and a bot brakes too late on that. The locator is published for the
# LEAVE_S that follow. Two against one, and only for a fast car: at any speed, an ear 0.5 m/s under the motor is the one that is right
# (the power was cut, the motor does not know). Real bots, 2026-12-22: 0.04 % of the time
FAST_V, SLOWER, ALSO, SLOW_S, LEAVE_S = 3.0, 0.8, 0.4, 0.1, 1.0
LEFT_N, LEFT_S = 5, 60.0  # that many times in that long (real bots: 3 at most): this network does not suit this car, it stays with the locator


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
        self._roll: deque[tuple[float, float, float]] = deque(maxlen=64)  # (t, roll / pitch rate, a_y): see why_off, _ay
        self._coast: tuple[float, float] | None = None  # a silent car's place and speed if it has no power (see advance)
        self.llr, self.lane_pub = 0.0, 0  # lane log-odds; the lane held (hysteresis)
        self.throttle: int | None = None  # throttle RaceLab applies (a bot's, a game pad's); None = a Carrera controller drives it
        self.by_hand = True  # a person drives, whatever with: their car goes on when nobody hears it, a bot told off stops
        self._orders: deque[tuple[float, int | None]] = deque(maxlen=64)  # (t, throttle) each time it changed
        self.armed_t: float | None = None  # last time a lane request was pending
        self.motor, self.profile = Motor(tm, p), Profile(tm, p)
        self.motor_sheet: dict | None = None  # the motor part of its calibration sheet, if it was measured (inputs.Node)
        self._bot = False
        self.off_impact, self.off_t = False, None  # a jolt was felt (and when)
        self.ax = 0.0  # forward acceleration (IMU, bias-corrected): the mean of the speed prediction
        self.imu_t = self.abs_t = None  # last IMU record; last absolute fix (pos / sector)
        self.seen: dict[str, float] = {}  # source name -> time of its last record
        self.fixes = self.imu_n = 0
        self._v_heard = 0.0
        self.shake = 1.0  # the acceleration's fast noise (m/s²): under still_vib_ms2 the car is not moving
        # in its rhythm: the lap before this one was driven through with no crash, no put-back, the locator never lost.
        # Then the lap profile is how this car laps, and the locator leans on it between the curves.
        self.rhythm, self._jumps = False, 0
        self.loc: Locator | GridLocator | None = None  # a car with an IMU: the filter that says where it is
        # ... and the network that hears its samples, on a track and a car it was taught (Hub._tune): what it says is what is
        # published of the place, the lane, the speed and the confidence; the locator keeps all the rest
        self.ear: Ear | None = None
        self._apart = 0.0  # m from the locator's place to the ear's, when the car was last heard
        self._apart_t: float | None = None  # since when they are over APART_M apart
        self._stood = False  # it stands, or stood and the ear was not the surer of the two since
        self._motor_v: tuple[float, float] | None = None  # (t, m/s): a bot's speed by its motor on the orders it was sent
        self._slow_t: float | None = None  # since when the ear is far under it, the car being fast
        self._leave_t = -math.inf  # the locator is published until then
        self._left: deque[float] = deque(maxlen=LEFT_N)  # when it had to be, the last times
        self.lap_s: float | None = None  # the last time between two crossings of the finish line
        self.cut_t: float | None = None  # the last time the CU cut the rails, all of them (Hub.short_circuit)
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
        """Something else than the car's own sensor says its lane: the camera, the CU, the track (no IMU: a merge, a
        changer). A car with an IMU has its lane in its locator."""
        if self.loc is not None and not self.replaying:
            self.loc.seen_on(lane, llr)
            llr = abs(self._lane_llr()) if (self._lane_llr() > 0) == (lane == 1) else -abs(self._lane_llr())
        m = self.p.lane_llr_max
        self.llr = max(-m, min(m, llr if lane == 1 else -llr))

    def _lane_llr(self) -> float:
        q = min(0.9999, max(0.0001, self.loc.p_lane1))
        return math.log(q / (1.0 - q))

    def ratio(self) -> float:
        return self.tm.ratio(self.lane if self.lane_known else None, self.x[0])

    def _changer_pass(self, i: int, t: float) -> None:
        """The car went by changer i: a pending lane request (a bot) flips it as the map allows."""
        armed = self.armed_t is not None and t - self.armed_t < self.p.lane_armed_hold_s
        if self.loc is not None:  # its particles change lane themselves, the last ones a little later than the car
            self.armed_t = t + 0.5 - self.p.lane_armed_hold_s if armed else None
            return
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

    @property
    def _motor(self) -> dict:
        """What takes it on in a hole: its own motor (its sheet), else a mean one."""
        m = self.motor_sheet or MOTOR
        return m if self.p.motor else {**m, "push_max": math.inf}

    def set_lane_request(self, pending: bool, t: float) -> None:
        if pending:
            self.armed_t = t
        if self.ear is not None:
            self.ear.ask(t, pending)

    # ------------------------------------------------------------------ time
    def set_throttle(self, thr: int | None, t: float = -math.inf, by_hand: bool = False) -> None:
        self.by_hand = by_hand or thr is None
        if thr != self.throttle:
            self._orders.append((t, thr))
        self.throttle = thr
        if self.ear is not None:
            self.ear.order(t, thr)

    def advance(self, t: float) -> None:
        """Predict to time t, then the speed model's measurement of v."""
        if self.t is None or not self.locked:
            self.t = t if self.t is None or t > self.t else self.t
            return
        dt = t - self.t
        if dt <= 0:
            return
        s_old, imu = self.x[0], self.imu_active(t)
        lies = self.blind and self.tumbled and not self.mute  # however often it drove unheard before
        if imu and self.loc is not None and (lies or not self.blind) and t - self.imu_t > SILENT_S:
            imu = False
        if not imu:
            self.ax = 0.0  # a stale reading must not keep accelerating the car
            if self.imu_t is not None and t - self.imu_t > self.p.off_silence_s:
                self.silent_t = t
                if self.blind:
                    self.loc = None  # the speed model carries on from here
            if (self.loc is not None and not self.blind) or lies or self.overdue(t):
                # an IMU car gone silent has no power (the rails feed its node): it stands where it stopped, not
                # where a speed model would drive it. A car with no IMU whose crossing is overdue: the same.
                # Until the silence is an "off" (off_silence_s) it may be a braid bounce, its node starting again or its sensor
                # stuck while the car drives: it is told where its motor takes it on the orders a bot really gave, a human's
                # car at his pace. Published as standing, or as slowing down, a bot gave it throttle and met the next corner at
                # full speed; at its last speed (2026-12-22), a bot that braked was still told 3 m/s, took its corner for lost
                # and went back on the throttle. After 1 s: 0.5 m/s wrong instead of 2.3 (33 real holes of bots).
                silent = t - self.imu_t if self.imu_t is not None else math.inf
                h = t - self.t if self.t is not None else 0.0
                if self.loc is not None and silent < self.quiet_s and self.t is not None:
                    fresh = self._coast is None
                    s, v = self._coast or (self.x[0], 0.0 if self.quiet_s < self.p.off_silence_s else self.x[1])  # (one that tumbled does not roll on)
                    v1 = max(0.0, v - self.p.coast_decel * h) if silent > self.p.boot_s else v
                    self._coast = ((s + (v + v1) / 2 * h) % self.tm.L, v1)  # where it is if it had no power: told if it is off
                    dead = min(DEAD_S, h) if fresh and self.p.motor and self.throttle is not None else 0.0
                    v0, v1 = self.x[1], max(0.0, self.x[1] - self.p.coast_decel * dead)
                    went, self.x[1] = drove(self.tm, h - dead, self.t + dead, self.x[0], v1, self._orders, self.profile.v, self._motor)
                    went += (v0 + v1) / 2 * dead
                    self.x[0] = (self.x[0] + went) % self.tm.L
                    self.P[0, 0] += HOLE_DRIFT ** 2 * (silent ** 3 - max(0.0, silent - h) ** 3)
                else:
                    if self._coast:
                        self.x[0] = self._coast[0]
                    self.x[1], self._coast = 0.0, None
                self.t = t
                return
        if imu and self.shake < self.p.still_vib_ms2:  # its sensor is heard and dead quiet: it stands, whatever the speed
            self.x[1], self.t = 0.0, t  # model says (a car that drives without its sensor, `blind`, is on that model)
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
        for c, _a, b in self.tm.merges if self.loc is None else ():  # a narrowing: whatever lane it was on, it is on that one now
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
    _SNAP = ("t", "locked", "llr", "lane_pub", "armed_t", "ax", "off_impact", "off_t", "imu_t", "abs_t", 
             "fixes", "imu_n", "_bot", "lap_s", "blind", "silent_t", "rhythm", "_jumps")

    def _snapshot(self):
        mo, pr = self.motor, self.profile
        return (self.x.copy(), self.P.copy(),
                {a: getattr(self, a) for a in self._SNAP}, (mo.g, mo.v, mo.d, mo.last), (list(pr.v), pr.last))

    def _restore(self, s) -> None:
        x, P, attrs, mo, pr = s
        self.x, self.P = x.copy(), P.copy()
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
        if i is not None and m.t >= hist[0][1][2]["t"] - 1e-6:  # inside the history: exact replay
            m2, saved, base = m, hist[i:], i
        elif hist and m.t < hist[0][1][2]["t"]:  # older than the oldest kept state
            m2, saved, base = self._inflate(m, hist[0][1][2]["t"] - m.t, hist[0][1]), hist, 0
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
    LOCATOR = {"accel", "yaw", "restart"}  # the IMU's records, once the car has a locator
    GATED = {"pos"}  # outliers of these are down-weighted (see _update)
    LEARNED = {"pos", "speed"}  # kinds whose source accuracy is learnt (the CU's crossings are the reference)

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
            self.imu_t, self._coast = m.t, None
            self.imu_n += 1
            self.shake = m.sigma if m.source != "model" else 1.0
            if m.raw is not None and not self.replaying:
                t0, v0 = self._dv[-1] if self._dv else (m.raw[0], 0.0)
                if m.raw[0] > t0 or not self._dv:
                    a = max(-RAW_MAX, min(RAW_MAX, m.raw[1])) * p.ax_gain
                    self._dv.append((m.raw[0], v0 + a * min(m.raw[0] - t0, 0.05)))
            if self.loc is None and not self.replaying:
                seed = self.slot + 1000 * int(p.pf_seed)
                kind = GridLocator if p.grid else Locator
                self.loc = (kind(self.tm, p, seed, float(self.x[0]), math.sqrt(self.P[0, 0]), float(self.x[1]))
                            if self.locked else kind(self.tm, p, seed))
                if self.blind:  # somewhere around where the speed model has it, or anywhere
                    self.loc.scatter(p.putback_sigma_m, p.putback_any)
            if self.locked:
                self.ax = p.ax_gain * m.value if self.located else 0.0
                self.advance(m.t)
        elif k == "restart":
            if self.loc is not None and not self.replaying:
                if isinstance(self.loc, GridLocator):
                    # a crossing told in the hole moved the grid on to it (GridLocator.fix): what is left counts from there. (m.t is
                    # no help: the first packet of a sensor that was stuck is stamped in the middle of the hole)
                    since = self.loc.t - self.imu_t if self.loc.t is not None and self.imu_t is not None else 0.0
                    dt = max(0.0, m.value - max(0.0, since))
                    # it fell silent with the rails: one silent before went off, and may be what shorted them
                    cut = p.cut_stays and m.sigma > 0 and dt < CUT_S and None not in (self.cut_t, self.imu_t) and abs(self.cut_t - self.imu_t) < 1.0
                    guess = (self.loc.mean_v ** 2 / (2 * p.coast_decel), *CUT_STAYS, 0.0, 0.3) if cut else self._comeback(dt, m.sigma > 0)
                    self.loc.gap(dt, m.sigma > 0, guess, kept=bool(cut))
                else:
                    self.loc.gap(m.value, m.sigma > 0, self._v_ref())
                self._located(m.t)
        elif k == "yaw" and self.loc is not None:
            if m.raw is not None and not self.replaying:
                self._roll.append(m.raw)
            if self.throttle is not None:
                self.loc.asked = self.armed_t is not None and m.t - self.armed_t < p.lane_armed_hold_s
            else:
                self.loc.asked = None
            tells = p.motor and self.motor_sheet and self.throttle is not None
            self.loc.motor = self.motor_sheet if tells else None
            if tells:  # the order that reached it in the middle of the step, and those that may be acting still, or already
                t = m.t - 0.02 - self.motor_sheet["latency_s"]
                self.loc.order = {_order(self._orders, t - ORDER_EARLY), *(u for x, u in self._orders if t - ORDER_EARLY < x <= t + ORDER_LATE)}
            if not self.replaying and self.loc.step(m.t, m.value - self.x[2], self._mean_ax(self.loc.t, m.t),
                                                        still=self.shake < p.still_vib_ms2, ay=self._ay(m.t)):
                if not self.locked and self.loc.sigma_s < p.conf_sigma_lo_m:
                    self._lock(self.loc.mean_s, self.loc.sigma_s, m.t)  # found from the curves alone, before any crossing
                    self.t = m.t
            self._located(m.t)
            if self.located:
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
                    self._apart = 0.0
                self._located(m.t)
            else:
                return self._update(name, self.tm.wrap(m.value - self.x[0]), [1, 0, 0], m.sigma ** 2, gate)
        elif k == "speed":
            self.advance(m.t)
            self._update(name, m.value - self.x[1], [0, 1, 0], m.sigma ** 2)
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

    def _ay(self, t: float) -> float | None:
        """The sideways acceleration around `t`, from the samples themselves: a low-pass would be late, and a_y / w²
        only is a radius when both are of the same instant."""
        v = [x[2] for x in self._roll if abs(x[0] - t) <= 0.031]
        return sum(v) / len(v) if v else None

    def _comeback(self, dt: float, rebooted: bool) -> tuple[float, float, float, float, float] | None:
        """For the grid locator, over a hole in the samples: how far the car went, as a network guesses it (comeback.py)."""
        lo = self.loc
        if lo.t is None or dt < HOLE_S:
            return None
        return COMEBACK(heard(self.tm, dt, rebooted, lo.t, lo.mean_s, lo.mean_v, lo.past, [x[:2] for x in self._roll], self._orders,
                              self.profile.v, self._motor))

    def _v_ref(self) -> np.ndarray | None:
        """For the locator, over a hole in the samples: how fast this driver goes there (a bot's laps are not his)."""
        return np.asarray(self.profile.v) if self.rhythm and self.throttle is None else None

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
        self.x[0], self.x[1] = (lo.mean_s + lo.mean_vs * ahead) % self.tm.L, v
        self.llr = max(-self.p.lane_llr_max, min(self.p.lane_llr_max, self._lane_llr()))
        b = self.P[2, 2]
        self.P = np.diag([max(lo.sigma_s, 1e-3) ** 2, max(lo.sigma_v, 1e-2) ** 2, b])

    def _conf(self) -> float:
        """The confidence of the place: its spread's, and no more than "doubtful" until a car put back by hand, or lost,
        went through the turns that tell one place from another (Locator.turns_left)."""
        c = self.p.conf(math.sqrt(self.P[0, 0]))
        return min(c, PUT_BACK_CONF) if self.loc is not None and (self.loc.turns_left or not self.level_known) else c

    def overdue(self, now: float) -> bool:
        """A car with no IMU, driven by a speed model alone, that should have crossed the line long ago: it is not
        where the model says (it crashed, or stands)."""
        if (self.loc is not None and not self.mute) or self.abs_t is None or self.seen.get("camera", -1e9) > now - 2.0:
            return False
        lap = self.lap_s if self.lap_s is not None else self.tm.L / max(self.profile.mean(), 0.2)
        return bool(now - self.abs_t > self.p.overdue_laps * lap)  # (the profile learns numpy's numbers: JSON refuses their bool)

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
        if j == 0:
            if (last := self.seen.get("cu0")) is not None and tc > last:  # (not since abs_t: a Check Lane or a camera moves it)
                self.lap_s = tc - last
            self.seen["cu0"] = tc
        if not self.replaying and j == 0:
            if self.imu_t is not None and self.t - self.imu_t > p.off_silence_s:
                self.blind, self.loc = True, None  # it crosses the line with no sample: it drives without its IMU
            elif self.silent_t is None or (self.abs_t is not None and self.silent_t < self.abs_t):
                self.blind = False
        self._apart = 0.0  # seen here: the locator is told, and what the ear had said against it counts no more (a car that stands is told by it)
        if self.loc is not None and not self.replaying:
            in_hole = self.loc.t is not None and tc > self.loc.t + 0.1
            self.loc.fix(s_fix, tc, math.hypot(p.fix_sigma_m, self.x[1] * p.fix_jitter_s))
            if in_hole and self.located:  # from the line on, as it is told in a hole
                since = max(0.0, self.t - tc)
                self.x[0] = (s_fix + drove(self.tm, since, tc, s_fix, self.x[1], self._orders, self.profile.v, self._motor)[0]) % self.tm.L
                self.P[0, 0] = m.sigma ** 2 + (HOLE_DRIFT * since ** 1.5) ** 2
            else:
                self._located(self.t)
        self.off_impact = False
        self.abs_t, self.fixes = tc, self.fixes + 1
        return gated

    # ------------------------------------------------------------------ output
    def imu_active(self, now: float) -> bool:
        return self.imu_t is not None and now - self.imu_t < self.p.imu_active_s

    @property
    def mute(self) -> bool:
        """The CU saw it cross the line after its last sample: it is on the track and drives, only its sensor is silent. By hand: a
        bot told off stops, and stands about where it is told: the others had better see it (one was hit so, 2026-12-22)."""
        return bool(self.p.mute_line) and self.by_hand and self.imu_t is not None and self.seen.get("cu0", -math.inf) > self.imu_t

    @property
    def unheard(self) -> bool:
        """By hand, it drives without being heard: `mute`, or the CU sees it pass lap after lap with its sensor silent (`blind`), and it did not tumble."""
        return self.mute or self.p.mute_line >= 2 and self.blind and self.by_hand and not self.tumbled

    def off(self, now: float) -> bool:
        silent = self.imu_t is not None and self.quiet_s < now - self.imu_t and not self.unheard and (
            self.loc is not None or self.tumbled or now - self.imu_t < self.p.imu_lost_s)
        # a node is powered by the rails: a car really off the track goes silent. A jolt while the samples keep
        # coming is a hard corner or a knock, not a deslot: it only counts for impact_hold_s.
        jolt = self.off_impact and (self.off_t is None or now - self.off_t < self.p.impact_hold_s)
        return jolt or silent or self.unheard and self.overdue(now)  # (one that misses its next pass has stopped somewhere)

    def _last_roll(self) -> float:
        """The fastest it rolled or pitched in the half second before its last sample (rad/s)."""
        t1 = self.imu_t if self.imu_t is not None else 0.0
        return max((x[1] for x in self._roll if t1 - 0.5 <= x[0]), default=0.0)

    @property
    def tumbled(self) -> bool:
        return self.p.mute_line >= 2 and self._last_roll() > TUMBLE_ROLL

    @property
    def quiet_s(self) -> float:
        """How long a silence is an off: sooner for a car that tumbled as it was last heard (not one whose radio comes and goes: `blind`)."""
        return min(self.p.tumble_s, self.p.off_silence_s) if self.tumbled and not self.blind else self.p.off_silence_s

    def why_off(self) -> str:
        """Why an IMU car is off, from its last half second before the silence. 1594 silences of 2026-12-21 and 22:
        "crash": it tumbled out of its slot (roll or pitch over 2 rad/s; 2.3 m/s in the median, turning hard);
        "stall": it stood, or crawled, dead calm (0.7 m/s, 6 times in 10 on a switch piece's dead spot);
        "cut": it drove normally: its power, or its node's, went (a braid, a joint, a node stuck at its start)."""
        roll = self._last_roll()
        if roll > CRASH_ROLL:
            return "crash"
        return "stall" if roll < STALL_ROLL and self._v_heard < STALL_V else "cut"

    def _silent_trust(self, now: float) -> float:
        """1 for a car that is heard; for a silent IMU car, down to 0 over silent_forget_s; for one that drives unheard, 1.4 s after the last sign of it."""
        if self.unheard and self.imu_t is not None and now - self.imu_t > self.p.off_silence_s:  # where its driver's habit takes it: soon nobody knows
            return min(PUT_BACK_CONF, self.p.conf(HOLE_DRIFT * max(0.0, now - max(self.imu_t, self.seen.get("cu0", -math.inf))) ** 1.5))
        if (self.loc is None or self.blind) and not self.tumbled or self.imu_t is None or self.p.silent_forget_s <= 0:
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
               "conf": 0.0 if self.overdue(now) else round(min(self._conf(), self._silent_trust(now)), 3)}
        if self._dv:  # by the last sample's own time: imu_t is that of the filtered one, up to 0.1 s before
            out["heard"] = round(max(0.0, float(now - self._dv[-1][0])), 2)
        if out["off"] and (self.loc is not None or self.tumbled):
            out["why"] = self.why_off()
        if self.lane_known:  # no `lane` = not known: RaceLab's map draws the car between the lanes
            out["lane"] = self.lane
        if self.ear is not None and self.ear.t is not None and self.loc is not None:
            self._by_ear(out, s, now)
        return out

    def _by_ear(self, out: dict, s_loc: float, now: float) -> None:
        """What the ear says, put in `out` in place of what the locator does (`s_loc`: its place, m)."""
        e = self.ear
        if out["off"]:  # where the locator stopped it, from where the ear had it
            out["s"], self._motor_v = round((s_loc + self._apart) % self.tm.L / self.tm.L, 5), None
            return
        ahead, lane = max(now - e.t, 0.0), e.lane
        if ahead > 0.2:  # the loop stood still: its last word is old, the next one comes with the next turn (Ear.listen)
            return
        standing = self.shake < self.p.still_vib_ms2 and self.imu_active(now)
        v = 0.0 if standing else max(0.0, e.v + self._gained(e.t, now))
        s = (e.s + (0.0 if standing else self.tm.ratio(lane, e.s) * (e.v + v) / 2 * ahead)) % self.tm.L
        if self.p.ear >= 2 and isinstance(self.loc, GridLocator):
            if standing:  # nothing to hear: the ear forgets where it is, the locator does not. It stays where both had it as it stopped
                out["s"] = round((s_loc + self._apart) % self.tm.L / self.tm.L, 5)  # (by the locator alone it jumped, up to 2 m, and back as it went)
                return
            self._both(out, s_loc, self.tm.wrap(s - e.s), v, now)
            self._apart = self.tm.wrap(out["s"] * self.tm.L - s_loc)
            return
        if self._too_slow(now, s, v, out["v"]):
            self._apart = 0.0
            return
        conf = min(e.conf, self._silent_trust(now))
        # standing, there is nothing to hear: the ear's memory melts (sure 0.9 -> 0.1 in seconds), the locator's does not. When it goes
        # again, the ear needs a second or two to know where it is; and in a silence that starts there, the locator has it stand or go
        # by the orders it is sent
        self._stood = standing or self._stood and out["conf"] > conf
        if self._stood and out["conf"] > conf:
            self._apart = 0.0
            if standing:
                out["v"] = 0.0
            return
        self._apart = self.tm.wrap(s - s_loc)
        if abs(self._apart) < APART_M:
            self._apart_t = None
        elif self._apart_t is None:
            self._apart_t = now
        elif now - self._apart_t > APART_S:
            conf = min(conf, PUT_BACK_CONF)
        out.update(s=round(s / self.tm.L, 5), v=round(v, 3), conf=round(conf, 3))
        out.pop("lane", None)
        if lane is not None:
            out["lane"] = lane

    def _both(self, out: dict, s_loc: float, gone: float, v: float, now: float) -> None:
        """`ear` = 2: what the locator and the ear say in one (GridLocator.with_ear), in `out`. `gone`, `v`: what the ear has the car drive
        since its last step, and its speed now. 3: the same, but of a bot whose motor the locator hears, the lane alone."""
        lo, e, L = self.loc, self.ear, self.tm.L
        here = self.tm.wrap(s_loc - lo.mean_s)  # what the locator has it drive since its last sample
        n, m = lo.road.bins, e.p.shape[1]
        at = ((np.arange(n) + 0.5) / n + (here - gone) / L) * m - 0.5  # each 5 cm of the locator, in the ear's own steps
        ear = np.stack([np.interp(at, np.arange(m), p, period=m) for p in e.p])
        s, sigma, lane1, speed = lo.with_ear(ear, math.sqrt(max(0.0, self.P[0, 0] - lo.sigma_s ** 2)))
        out.pop("lane", None)
        if max(lane1, 1.0 - lane1) >= e.model.lane_from:
            out["lane"] = int(lane1 > 0.5)
        if self.p.ear == 3 and lo.motor is not None:
            return
        # sure enough to drive on, both of them, and of places over 1 m apart: what is told then was wrong 58 % of the time (bots, 33 times in 35 min)
        torn = min(out["conf"], e.conf) > 0.5 and abs(self.tm.wrap(e.s + gone - s_loc)) > APART_M
        doubt = torn or lo.turns_left or not self.level_known
        # (they heard the same samples: together they are never surer than the surer of the two. In a hole of 1 s both doubted, 0.4, and what they
        # agreed on was told with 0.75, 1.5 m behind)
        conf = min(self.p.conf(sigma), self._silent_trust(now), max(out["conf"], e.conf), PUT_BACK_CONF if doubt else 1.0)
        if self.throttle is None:  # a human's: the locator knows nothing of his motor, the ear is the better one (0.45 m/s wrong, not 0.60)
            out["v"] = round(v, 3)
        elif now - self.imu_t <= SILENT_S:  # (in a hole a bot's speed is its motor's)
            out["v"] = round(max(0.0, out["v"] + speed - lo.mean_v), 3)
        out.update(s=round((s + here) % L / L, 5), conf=round(conf, 3))

    def _too_slow(self, now: float, s: float, v: float, v_loc: float) -> bool:
        """The ear takes a fast car for a slow one (`s`, `v`: what it says of it; `v_loc`: the locator): see FAST_V."""
        if self.throttle is None or self.motor_sheet is None:  # a human's car, or a motor nobody measured: nothing to tell it by
            self._motor_v = None
            return False
        t, by_motor = self._motor_v if self._motor_v is not None and 0.0 <= now - self._motor_v[0] < 1.0 else (now, v)
        by_motor = drove(self.tm, now - t, t, s, by_motor, self._orders, self.profile.v, self._motor)[1]
        self._motor_v = now, by_motor
        # in a hole of the samples the locator has no word of its own: it goes by that motor (advance), which knows of no power cut
        if self.imu_active(now) and by_motor > FAST_V and by_motor - v > SLOWER and v_loc - v > ALSO and v > 1.0:  # (else off, or held)
            self._slow_t = now if self._slow_t is None else self._slow_t
            if now - self._slow_t >= SLOW_S - 1e-6 and self._leave_t < math.inf:
                if now >= self._leave_t:
                    self._left.append(now)
                self._leave_t = now + LEAVE_S
                if len(self._left) == LEFT_N and now - self._left[0] < LEFT_S:
                    self._leave_t = math.inf
                    log.warning("car %d: heard as slow when fast %d times in %.0f s, left to the locator from now on", self.slot, LEFT_N, LEFT_S)
        else:
            self._slow_t = None
        return now < self._leave_t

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
                       "ear": None if self.ear is None or self.ear.t is None else {
                           "s": round(self.ear.s, 2), "v": round(self.ear.v, 2), "near": round(self.ear.near, 3), "lane": self.ear.lane,
                           "left": self._leave_t > now},  # (to the locator, see FAST_V)
                       "rhythm": self.rhythm, "still": self.shake < self.p.still_vib_ms2, "camera_age_s": age(self.seen.get("camera")),
                       "sources": {k: age(v) for k, v in self.seen.items()}},
        }
