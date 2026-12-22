"""Where a car with an IMU is: a particle filter on (s, lane, v), driven by the yaw rate and the sideways acceleration
against the curvature of the two slots.

Why not the EKF alone: the yaw rate v * kappa(s) is a step function of s (straight / curve of one radius), the same
for every curve of the track. One Gaussian around one s cannot say "one of these three right hairpins", cannot find a
car put back somewhere else after a crash, and its linearisation at a curve's edge throws the speed anywhere.
A few hundred particles can: each is one (s, lane, v) hypothesis, moved by the forward acceleration, weighted by how
well v * kappa explains the gyro and v² * kappa the sideways acceleration; the sequence of curves (direction, length, the
straights between) leaves one cluster.

`v` is the car's speed along its slot. The lane belongs in there: the yaw rate alone gives the speed over the radius, and
the two slots' radii differ by 40 %. A car believed on the wrong one leaves a curve 17 % too slow or too fast, and is off
by half a metre at the end of the straight. A particle changes lane where the track lets it: at a changer, at a merge.

Positions are metres along the centre line. The spread of the particles is the position's standard deviation: two
clusters = a large one = a low confidence, honestly.
"""

from __future__ import annotations

import math

import numpy as np

from .params import Params
from .trackmap import TrackMap, towed

BLIND_SIGMA = 2.0  # m/s per sqrt(s): how far the speed may wander while no sample says anything (a hole)
TURN_RAD, TURNS = 0.7, 2  # after it was put back a car is not sure of its place before it went through this many turns (of
# this much at least) or crossed the line: one turn and a straight look the same in several places (live 2026-12-22:
# sure of the start straight after the end of a U, it accelerated into the next one). The same after its gyro contradicted
# the map (_reseed): told sure in the hairpin while it was still before the last turn, a car ran into the next one at
# 3.2 m/s. There it was in nobody's hand: found again within reach of the last place it was sure of, it needs no turn
SURE_M, SURE_FIT, NEAR_M, NEAR_S = 0.5, 0.3, 1.0, 2.0  # sure: spread (m) under, fit over; in reach: this far (m) around, this long (s)
LANE_DOUBT = 0.003  # share of the particles that try the other slot at each resampling: a lane is never certain for good
HIST_DT, HIST_N = 0.1, 32  # the distance each particle has driven, kept every 0.1 s for 3.2 s: a late crossing is placed with it


class Locator:
    def __init__(self, tm: TrackMap, p: Params, seed: int = 0, s: float | None = None, sigma: float = 0.0, v: float = 0.0) -> None:
        """Around `s` +- `sigma` (m) at speed `v`, or anywhere on the track (`s` None)."""
        self.tm, self.p, self.L = tm, p, tm.L
        self.rng = np.random.default_rng(seed)
        n = self.n = max(50, int(p.pf_n))
        c0 = np.asarray(tm._k[0], dtype=float)
        self.r2 = np.array([1.0 / (1.0 - np.asarray(o) * c0) for o in tm._offs])  # centre-line metres per metre of slot
        slots = [towed(k, tm.ds / r, p.tow_m) for k, r in zip(tm._k[1:], self.r2)]
        self.kap = towed(c0, np.full(tm.n, tm.ds), p.tow_m)[0]
        self.k2 = np.array([k for k, _ in slots])  # per slot: yaw rate over speed
        # ... and a_y / w²: the radius driven, whatever the speed. 0.215 and 0.325 m settled on the slots of an R1 (0.248
        # and 0.347), alike on the four cars, left and right (5400 passes, 2026-12-21 and 22). None on a straight
        self.rad2 = np.array([np.where(np.abs(k) > 1.0, np.abs(a) / np.maximum(k * k, 1.0), 1.0) for k, a in slots]).clip(0.0, 1.0)
        # where the lane may change, in track order: (sample, share of the cars on lane 0 that go to 1, of 1 that go to 0)
        at = lambda s: int(((tm.finish + s / tm.L) % 1.0) * tm.n) % tm.n  # noqa: E731
        ev = [(at(s), "to_left" not in m, "to_right" not in m, False) for s, m in ((s, (m,)) for s, m in tm.changers)]
        ev = sorted(ev + [(at(s), b == 1, b == 0, True) for s, _a, b in tm.merges])
        self.ev = np.array([(x[1], x[2]) for x in ev], dtype=float).reshape(-1, 2)
        self.ev_merge = np.array([x[3] for x in ev], dtype=bool)
        self.ev_n = np.searchsorted([x[0] for x in ev], np.arange(tm.n), side="right")  # how many are at or before each sample
        self.asked: bool | None = None  # a bot: it asked for a lane change (True) or not (False); None: a human, who may
        self.lane = self.rng.integers(0, 2, n)
        if s is None:
            self.s = self.rng.uniform(0, self.L, n)
            self.v = self.rng.uniform(0, 0.6 * p.v_max, n)
        else:
            self.s = (s + sigma * self.rng.standard_normal(n)) % self.L
            self.v = np.clip(v + 0.3 * self.rng.standard_normal(n), 0, p.v_max)
        self.w = np.full(n, 1.0 / n)
        self.odo = np.zeros(n)
        self.h_t: list[float] = []
        self.h_odo: list[np.ndarray] = []
        self.t: float | None = None
        self.fit = 1.0  # how well the particles explain the gyro lately (mean likelihood, 1 = perfectly)
        self.turns_left, self._turn = 0, 0.0  # turns to go through before the place is believed, the angle of this one
        self.sure: tuple[float, float, float] | None = None  # when, where and how fast it was last sure; None: put back since
        self.jumps = 0  # times hypotheses were moved by hand: put back after a crash, lost and looked for again
        self._est()

    def _i(self, s: np.ndarray) -> np.ndarray:
        return ((self.tm.finish + s / self.L) % 1.0 * self.tm.n).astype(int) % self.tm.n

    def _roll(self, d: np.ndarray) -> None:
        """Every particle `d` metres of its slot further, over the changers and merges on the way."""
        i0 = self._i(self.s)
        d = d * self.r2[self.lane, i0]
        self.s, self.odo = (self.s + d) % self.L, self.odo + d
        if not len(self.ev):
            return
        i1 = self._i(self.s)
        j = np.flatnonzero((self.ev_n[i1] != self.ev_n[i0]) & (d > 0))
        if len(j):
            e, lane = self.ev_n[i0[j]] % len(self.ev), self.lane[j]
            share = np.where(self.ev_merge[e], 1.0, self.p.lane_change_human if self.asked is None else
                             self.p.lane_change_asked if self.asked else self.p.lane_change_unasked)
            self.lane[j] = np.where(self.rng.random(len(j)) < share * self.ev[e, lane], 1 - lane, lane)

    # ------------------------------------------------------------------ time
    def step(self, t: float, yaw: float, ax: float, still: bool = False, ay: float | None = None) -> bool:
        """One IMU sample (yaw rate rad/s, forward and sideways acceleration m/s²) at time t; `still`: the car does not shake, it stands (every speed is 0,
        nothing moves, the gyro tells nothing). Returns False when it came too soon after the last one."""
        p = self.p
        if self.t is None:
            self.t = t
            return False
        dt = t - self.t
        if dt < 0.8 / p.pf_hz:
            return False
        self.t, dt = t, min(dt, 0.2)
        if still:
            self.v[:] = 0.0
            self.mean_v = self.mean_vs = self.sigma_v = 0.0
            return True
        if self.turns_left:
            if abs(yaw) > p.pf_turn_rad_s and yaw * self._turn >= 0:
                self._turn += yaw * dt
            elif abs(yaw) < 0.5 * p.pf_turn_rad_s or yaw * self._turn < 0:
                self.turns_left -= abs(self._turn) > TURN_RAD
                self._turn = 0.0
        n = self.n
        v = self.v + p.ax_gain * ax * dt + p.pf_accel_sigma * math.sqrt(dt) * self.rng.standard_normal(n)
        v = np.clip(v, 0.0, p.v_max)
        d, self.v = (self.v + v) / 2 * dt, v
        self._roll(d)
        if not self.h_t or t - self.h_t[-1] >= HIST_DT:
            self.h_t.append(t)
            self.h_odo.append(self.odo.copy())
            del self.h_t[:-HIST_N], self.h_odo[:-HIST_N]
        # the gyro: v * kappa(s), within the car's own noise and a share of the rate (slides, the map's radius)
        i = self._i(self.s)
        k = self.k2[self.lane, i]
        r = yaw - v * k
        q = r * r / (p.pf_yaw_sigma ** 2 + (p.pf_yaw_rel * yaw) ** 2)
        if ay is not None and abs(yaw) > p.pf_turn_rad_s:  # the radius driven, whatever the speed: which slot
            r = ay - yaw * abs(yaw) * self.rad2[self.lane, i]
            q = q + r * r / (p.pf_ay_sigma ** 2 + (p.pf_ay_rel * ay) ** 2)
        lik = np.exp(-0.5 * q) + p.pf_outlier
        mean_lik = float(self.w @ lik)
        self.fit += min(1.0, dt / p.pf_lost_s) * (mean_lik - self.fit)
        self.w = self.w * lik ** min(1.0, dt / p.pf_tau_s)  # samples closer than pf_tau_s are not independent
        self.w /= self.w.sum()
        if 1.0 / float(self.w @ self.w) < 0.5 * n:
            self._resample()
        if self.fit < p.pf_lost_fit:
            self._reseed(yaw, min(n // 2, max(1, round(p.pf_lost_share * n * dt / p.pf_lost_s))))
        self._est()
        self._settle()
        return True

    def _settle(self) -> None:
        """Remembers the last sure place, and ends the doubt of a car found again where it can have driven since."""
        if self.sigma_s > SURE_M or self.fit < SURE_FIT:
            return
        if self.turns_left and self.sure:
            t, s, v = self.sure
            dt = self.t - t
            if dt < NEAR_S and (self.mean_s - s + NEAR_M) % self.L < 2 * NEAR_M + min(v + 1.0, 3.5) * dt:
                self.turns_left = 0
        if not self.turns_left:
            self.sure = (self.t, self.mean_s, self.mean_vs)

    def _reseed(self, yaw: float, k: int) -> None:
        """Nothing explains the gyro any more: the car is not where any particle is. The `k` least likely ones start
        over at a place that fits what the gyro shows now: in a curve that turns this way (at the speed the gyro
        gives there), or on a straight. Like a car put back by hand: the nearest such place to a hypothesis held so
        far if there is one within 2 putback_sigma_m (the car was only a little ahead or behind), else, and for a
        share putback_any of them, any such place of the track. The ones that go on fitting take over."""
        p, n, rng = self.p, self.n, self.rng
        turning = abs(yaw) > p.pf_turn_rad_s
        bins = np.flatnonzero((self.kap * yaw > 0) & (np.abs(self.kap) > 1.0) if turning else np.abs(self.kap) < 0.3)
        if not len(bins):
            return
        self.jumps += 1
        if self.sure:  # (else it was put back, and its turns are being counted)
            self.turns_left, self._turn = TURNS, 0.0
        j = np.argsort(self.w)[:k]
        b = rng.choice(bins, k)
        near = self._i(self.s[rng.choice(n, k, p=self.w)])
        i = np.searchsorted(bins, near)
        lo, hi = bins[(i - 1) % len(bins)], bins[i % len(bins)]
        d_lo, d_hi = (near - lo) % self.tm.n, (hi - near) % self.tm.n
        nb, d = np.where(d_lo < d_hi, lo, hi), np.minimum(d_lo, d_hi) * self.tm.ds
        local = (d < 2 * p.putback_sigma_m) & (rng.random(k) >= p.putback_any)
        b[local] = nb[local]
        self.s[j] = ((b + rng.random(k)) / self.tm.n - self.tm.finish) % 1.0 * self.L
        self.v[j] = (np.clip(yaw / self.kap[b] * (1 + 0.1 * rng.standard_normal(k)), 0, p.v_max) if turning
                     else rng.uniform(0, 0.6 * p.v_max, k))
        self.lane[j] = rng.integers(0, 2, k)
        self.odo[j] = 0.0
        for h in self.h_odo:
            h[j] = 0.0
        self.w[j] = 1.0 / n
        self.w /= self.w.sum()

    def _resample(self) -> None:
        n, p = self.n, self.p
        idx = np.searchsorted(np.cumsum(self.w), (self.rng.random() + np.arange(n)) / n).clip(0, n - 1)
        self.s, self.v, self.odo, self.lane = self.s[idx], self.v[idx], self.odo[idx], self.lane[idx]
        j = self.rng.random(n) < LANE_DOUBT
        self.lane[j] = 1 - self.lane[j]
        self.h_odo = [h[idx] for h in self.h_odo]
        self.s = (self.s + 0.01 * self.rng.standard_normal(n)) % self.L
        self.v = np.clip(self.v + 0.03 * self.rng.standard_normal(n), 0, p.v_max)
        self.w = np.full(n, 1.0 / n)

    def _est(self) -> None:
        a = self.s * (2 * math.pi / self.L)
        c, sn = float(self.w @ np.cos(a)), float(self.w @ np.sin(a))
        r = min(1.0, math.hypot(c, sn))
        self.mean_s = math.atan2(sn, c) % (2 * math.pi) * self.L / (2 * math.pi)
        self.sigma_s = min(self.L / 2, math.sqrt(max(0.0, -2.0 * math.log(max(r, 1e-12)))) * self.L / (2 * math.pi))
        self.mean_v = float(self.w @ self.v)
        self.mean_vs = float(self.w @ (self.v * self.r2[self.lane, self._i(self.s)]))  # the same along the centre line
        self.p_lane1 = float(self.w @ self.lane)
        self.sigma_v = math.sqrt(max(0.0, float(self.w @ (self.v - self.mean_v) ** 2)))

    # ------------------------------------------------------------------ events
    def gap(self, dt: float, rebooted: bool, v_ref: np.ndarray | None = None) -> None:
        """The samples are back after `dt` s without any. The node is powered by the rails: if it `rebooted` the car
        had no power. A short cut (a braid bounce) = it coasted on; a long one = it left the rails (crash, lifted)
        and was put back: near where it stopped, or anywhere. A node that kept its clock was only out of radio
        range: the car drove on for dt, at the lap profile's speed (`v_ref`, per bin) if there is one."""
        p, n, rng = self.p, self.n, self.rng
        drove = dt
        if rebooted:  # without power, then on again while the node started
            drove = min(dt, p.boot_s)
            v1 = np.maximum(0.0, self.v - p.coast_decel * (dt - drove))
            self._roll((self.v ** 2 - v1 ** 2) / (2 * p.coast_decel))
            self.v = v1
        if rebooted and dt >= p.off_silence_s:
            self.v = np.abs(0.2 * rng.standard_normal(n))
            self.scatter(p.putback_sigma_m, p.putback_any)
        else:
            k = max(1, math.ceil(drove / 0.1))
            h = drove / k
            for _ in range(k):
                self.v = self.v + BLIND_SIGMA * math.sqrt(h) * rng.standard_normal(n)
                if v_ref is not None:
                    ref = v_ref[np.minimum((self.s / self.L * len(v_ref)).astype(int), len(v_ref) - 1)]
                    self.v += (ref - self.v) * min(1.0, h / 0.2)
                self.v = np.clip(self.v, 0, p.v_max)
                self._roll(self.v * h)
        if self.t is not None:
            self.t += dt
        self._est()

    def scatter(self, sigma: float, anywhere: float) -> None:
        """The car may have been moved: each hypothesis is shifted by a draw of std dev `sigma` (m), and a share
        `anywhere` of them restart at any place of the track."""
        n, rng = self.n, self.rng
        self.jumps += 1
        self.turns_left, self._turn, self.sure = TURNS, 0.0, None
        self.s = (self.s + sigma * rng.standard_normal(n)) % self.L
        j = rng.random(n) < anywhere
        self.s[j] = rng.uniform(0, self.L, int(j.sum()))
        self.lane = rng.integers(0, 2, n)  # put back by hand: on either slot
        self.odo[:] = 0.0
        self.h_t, self.h_odo = [], []
        self.w = np.full(n, 1.0 / n)
        self.fit = 1.0
        self._est()

    def fix(self, s_fix: float, t_fix: float, sigma: float) -> None:
        """The car was at `s_fix` at `t_fix` (a CU crossing, maybe heard late): each particle is put there plus what
        it has driven since."""
        n = self.n
        if self.t is None or t_fix >= self.t or not self.h_t:
            since = np.zeros(n) if self.t is None or t_fix >= self.t else self.v * (self.t - t_fix)  # (the line is on a straight)
        elif t_fix <= self.h_t[0]:
            since = self.odo - self.h_odo[0] + self.v * (self.h_t[0] - t_fix)
        else:
            k = int(np.searchsorted(self.h_t, t_fix, side="right")) - 1
            t0, o0 = self.h_t[k], self.h_odo[k]
            t1, o1 = (self.h_t[k + 1], self.h_odo[k + 1]) if k + 1 < len(self.h_t) else (self.t, self.odo)
            since = self.odo - (o0 + (o1 - o0) * ((t_fix - t0) / (t1 - t0) if t1 > t0 else 0.0))
        self.s = (s_fix + since + sigma * self.rng.standard_normal(n)) % self.L
        self.fit, self.turns_left = 1.0, 0
        self._est()

    def pos(self, s: float, sigma: float) -> None:
        """A position seen by another source (the camera) now."""
        d = (self.s - s + self.L / 2) % self.L - self.L / 2
        self._weigh(np.exp(-0.5 * (d / sigma) ** 2) + 1e-3)

    def seen_on(self, lane: int, llr: float) -> None:
        """Another source (the camera, the CU's sensor) saw it on `lane`, with these log-odds."""
        self._weigh(np.where(self.lane == lane, 1.0, math.exp(-llr)))

    def _weigh(self, lik: np.ndarray) -> None:
        self.w = self.w * lik
        self.w /= self.w.sum()
        if 1.0 / float(self.w @ self.w) < 0.5 * self.n:
            self._resample()
        self._est()
