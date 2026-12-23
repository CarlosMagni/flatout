"""Where a car with an IMU is, worked out exactly: the chance of every (slot, speed, place) of the track at once.

The particle filter (locator.py) follows 2000 guesses and needs rules around them: guesses thrown back in when none fits any
more, two turns to drive before a car put back is believed. Here nothing is drawn at random and nothing is thrown away: a grid
of 4 cm x 0.1 m/s x 2 slots holds the whole posterior. A car put back is at once in every place it may be, each with its
chance, and the turns that follow settle it by themselves.

What it hears is what the particles heard: the yaw rate against speed x curvature, the sideways acceleration against the
radius, the forward acceleration as the change of speed, the car standing still, the CU's line. The settings (GRID) were
fitted on recorded sessions against their rebuilt trajectories (the same model run forwards and backwards in time, which finds
98.6 % of the line crossings hidden from it), each half of the sessions judged on the other: docs in README.md.

After a hole of the sensor a small network says where the car comes back (comeback.py): it drove on, it stopped there, it was
put back near by, or anywhere.

Two tricks keep it exact and cheap. The accelerometer changes the speed of every hypothesis by the same amount: the speed rows
ride on it (row j is v0(t) + j DV) instead of being smeared from one to the next. And each row moves by whole cells, its
remainder carried to the next step.
"""

from __future__ import annotations

import math
from collections import deque

import numpy as np

from .params import Params
from .trackmap import TrackMap, towed

DS, DV, ROWS = 0.04, 0.1, 54  # m, m/s, speeds up to 5.3 m/s
NEAR_M, FAR_M = 0.5, 3.0  # the place told is the metre of track that holds the most chance; in its spread no error counts more than FAR_M
CHANGE_M = 0.4  # a changer takes this far to carry a car over
STEP_S = 0.032  # s: samples that come sooner are averaged into the next step (25 steps a second)
F = np.float32


class Road:
    """The track as the grid sees it: each slot on its own length, one cell every DS."""

    def __init__(self, tm: TrackMap, tow: float) -> None:
        n, c0 = tm.n, np.asarray(tm._k[0], dtype=float)
        r2 = [1.0 / (1.0 - np.asarray(o) * c0) for o in tm._offs]  # centre-line metres per metre of slot
        bent = [towed(k, tm.ds / r, tow) for k, r in zip(tm._k[1:], r2)]
        order = (np.arange(n) + int(tm.finish * n)) % n  # from the finish line on
        metres = [tm.ds / r[order] for r in r2]
        self.L = tm.L
        self.length = np.array([m.sum() for m in metres])
        self.n = np.round(self.length / DS).astype(int)
        self.cell = self.length / self.n
        w = self.w = int(self.n.max())
        self.ok = np.arange(w)[None] < self.n[:, None]
        self._cum = [np.r_[0, np.cumsum(m)] for m in metres]
        self._line = np.arange(n + 1) * tm.ds
        self.centre, self.kap, self.radius = np.zeros((2, w)), np.zeros((2, w), F), np.ones((2, w), F)
        for l in (0, 1):
            c = np.interp((np.arange(self.n[l]) + 0.5) * self.cell[l], self._cum[l], self._line)
            i = ((tm.finish + c / tm.L) % 1.0 * n).astype(int) % n
            k, a = bent[l]
            self.centre[l, : self.n[l]] = c
            self.kap[l, : self.n[l]] = k[i]  # yaw rate over speed; and the sideways acceleration over the yaw rate squared
            self.radius[l, : self.n[l]] = np.where(np.abs(k[i]) > 1.0, np.abs(a[i]) / np.maximum(k[i] ** 2, 1.0), 1.0).clip(0.0, 1.0)
        self.other = np.zeros((2, w), int)  # the cell beside, on the other slot
        for l in (0, 1):
            self.other[l, : self.n[l]] = self.cells(1 - l, self.centre[l, : self.n[l]])
        # the cells just after each changer or merge: where a car may go over, from slot 0 / from slot 1
        ways = [(s, "to_left" not in m, "to_right" not in m, False) for s, m in ((s, (m,)) for s, m in tm.changers)]
        ways += [(s, b == 1, b == 0, True) for s, _a, b in tm.merges]
        self.over = []
        for merge in (False, True):
            at = [np.flatnonzero(self.ok[l] & np.any([((self.centre[l] - w_[0]) % tm.L < CHANGE_M) & bool(w_[1 + l])
                                                      for w_ in ways if w_[3] == merge] or [np.zeros(w, bool)], axis=0)) for l in (0, 1)]
            if len(at[0]) or len(at[1]):
                self.over.append((merge, at))
        self.bins = int(round(tm.L / 0.05))  # the answer is read on the centre line, every 5 cm
        self.bin = np.where(self.ok, (self.centre / tm.L * self.bins).astype(int) % self.bins, self.bins)

    def cells(self, l: int, centre: np.ndarray) -> np.ndarray:
        return (np.interp(centre % self.L, self._line, self._cum[l]) / self.cell[l]).astype(int) % self.n[l]


class GridLocator:
    """The place of one car. Same calls as locator.Locator; `near`: the chance to be within NEAR_M of `mean_s`."""

    turns_left = 0  # (a rule of the particle filter: none here)

    def __init__(self, tm: TrackMap, p: Params, seed: int = 0, s: float | None = None, sigma: float = 0.0, v: float = 0.0) -> None:
        self.tm, self.p, self.L = tm, p, tm.L
        road = getattr(tm, "_grid_road", None)
        if road is None:
            road = tm._grid_road = Road(tm, p.tow_m)
        self.road = road
        self.v0 = 0.0  # speed of row 0, within half a row of 0
        self.rest = np.zeros((2, ROWS))  # cells each row still has to move
        self.P = np.zeros((2, ROWS, road.w), F)
        self.P[:, :30] = road.ok[:, None]
        if s is not None:
            self._times(np.exp(-0.5 * (self._from(s) / max(0.1, sigma)) ** 2)[:, None])
        self.t: float | None = None
        self.asked: bool | None = None  # a bot: it asked for a lane change (True) or not (False); None: a human, who may
        self._heard: list[tuple[float, float, float | None]] = []  # (t, yaw rate, sideways) since the last step
        self.past: deque[tuple[float, float, float]] = deque(maxlen=32)  # the last (t, yaw rate, forward acceleration)
        self.jumps = 0  # how many times it was lost, or put back
        self._norm()
        self._est()

    # ------------------------------------------------------------------ the grid's own moves
    @property
    def speeds(self) -> np.ndarray:
        return np.maximum(self.v0 + np.arange(ROWS) * DV, 0.0)

    def _from(self, s: float) -> np.ndarray:
        """Metres along the centre line from `s` to every cell (signed)."""
        return (self.road.centre - s + self.L / 2) % self.L - self.L / 2

    def _times(self, x: np.ndarray) -> None:
        self.P *= x.astype(F)

    def _norm(self) -> None:
        z = float(self.P.sum())
        if z > 1e-28:
            self.P /= z
        else:  # nothing left of it (never seen: every likelihood has a floor)
            self.P[:] = self.road.ok[:, None] / (self.road.ok.sum() * ROWS)

    def _faster(self, dv: float) -> None:
        """Every hypothesis gains the same speed: the rows' own speed moves, and past half a row the rows shift."""
        self.v0 += dv
        P, r = self.P, self.rest
        while self.v0 > DV / 2:
            P[:, -1] += P[:, -2]
            P[:, 1:-1] = P[:, :-2].copy()
            P[:, 0] = 0
            r[:, 1:] = r[:, :-1].copy()
            self.v0 -= DV
        while self.v0 <= -DV / 2:
            P[:, 1] += P[:, 0]
            P[:, :-1] = P[:, 1:].copy()
            P[:, -1] = 0
            r[:, :-1] = r[:, 1:].copy()
            self.v0 += DV

    def _wander(self, q: float, leap: float = 0.0) -> None:
        """The speed is not known better than that: a share `q` of each row to each neighbour, a share `leap` anywhere."""
        a = self.P
        b = a * F((1 - leap) * (1 - 2 * q))
        g = F((1 - leap) * q)
        b[:, 1:] += g * a[:, :-1]
        b[:, :-1] += g * a[:, 1:]
        b[:, 0] += g * a[:, 0]
        b[:, -1] += g * a[:, -1]
        if leap:
            b += a.sum(1, keepdims=True) * F(leap / ROWS)
        self.P = b

    def _anywhere(self, share: float) -> None:
        """A `share` of the chance goes to every place alike: a grid sure of a wrong place must be able to leave it."""
        here = self.P.sum((0, 2))
        self.P *= F(1 - share)
        self.P += (here * F(share / self.road.ok.sum()))[None, :, None] * self.road.ok[:, None]

    def _move(self, d: np.ndarray, share: float) -> None:
        """Row j drives `d[j]` metres of its slot; past a changer a `share` of it goes over."""
        road, P = self.road, self.P
        for l in (0, 1):
            x = self.rest[l] + d / road.cell[l]
            n = np.floor(x).astype(int)
            self.rest[l] = x - n
            k = road.n[l]
            for m in np.unique(n[n > 0]):  # (at 25 steps a second a row moves 0 to 6 cells: whole blocks at once)
                j = np.flatnonzero(n == m)
                a = P[l, j, :k]
                P[l, j, m:k], P[l, j, :m] = a[:, :-m], a[:, -m:]
        for merge, at in road.over:
            f = (1 - (1 - (0.98 if merge else share)) ** np.minimum(1.0, d / CHANGE_M)).astype(F)[:, None]
            if not f.any():
                continue
            go = [P[l][:, at[l]] * f for l in (0, 1)]
            for l in (0, 1):
                P[l][:, at[l]] -= go[l]
            for l in (0, 1):  # (two cells of a slot may face the same one of the other)
                np.add.at(P[1 - l].T, road.other[l, at[l]], go[l].T)

    # ------------------------------------------------------------------ what it hears
    def step(self, t: float, yaw: float, ax: float, still: bool = False, ay: float | None = None) -> bool:
        """One IMU sample, as Locator.step: `ax` is the mean since the last step. False: kept for the next step."""
        g, p = GRID, self.p
        if self.t is None:
            self.t = t
            return False
        dt = t - self.t
        if t - (self._heard[-1][0] if self._heard else self.t) < 0.8 / p.pf_hz:
            return False
        self.past.append((t, yaw, ax))
        if still:
            self.t = t
            self._heard.clear()
            j = max(0, round(-self.v0 / DV))
            all_ = self.P.sum(1)
            self.P *= F(g["leak"])
            self.P[:, j] += F(1 - g["leak"]) * all_
            self._norm()
            self._est()
            self.mean_v = self.mean_vs = self.sigma_v = 0.0
            return True
        self._heard.append((t, yaw, ay))
        if dt < STEP_S:
            return False
        yaw = sum(y for _, y, _ in self._heard) / len(self._heard)
        side = [a for _, _, a in self._heard if a is not None]
        self._heard.clear()
        self.t, dt = t, min(dt, 0.2)
        gained = ax * p.ax_gain * dt
        self._faster(gained)
        self._wander(min(0.33, g["acc"] ** 2 * dt / (2 * DV * DV)), g["leap"] * dt)
        self._anywhere(g["elsewhere"] * dt)
        self._move(np.maximum(0.0, self.speeds - gained / 2) * dt,
                   p.lane_change_human if self.asked is None else p.lane_change_asked if self.asked else p.lane_change_unasked)
        # the gyro: v * kappa of the place, within a floor and a share of the rate; the radius driven, whatever the speed
        m = np.clip(self.speeds[:, None].astype(F) * self.road.kap[:, None], -SATURATED, SATURATED)
        e = (F(yaw) - m) ** 2 * F(1 / (g["sig"] ** 2 + (g["rel"] * yaw) ** 2))
        if side and abs(yaw) > p.pf_turn_rad_s:
            a = sum(side) / len(side)
            e += ((F(a) - F(yaw * abs(yaw)) * self.road.radius) ** 2 * F(1 / (g["aysig"] ** 2 + (g["ayrel"] * a) ** 2)))[:, None]
        like = np.exp(-0.5 * e) + F(g["floor"])
        w = min(1.0, dt / g["tau"])  # samples closer than tau are not independent
        self.P *= like if w == 1.0 else like ** F(w)
        self._norm()
        self._est()
        return True

    def gap(self, dt: float, rebooted: bool, guess: tuple[float, float, float, float, float] | None = None) -> None:
        """The samples are back after `dt` s without any (see Locator.gap). `guess`: what comeback.Comeback says of it."""
        g, p = GRID, self.p
        self._heard.clear()
        off = rebooted and dt >= p.off_silence_s  # no power that long: it stopped, or left the slot and was put back
        self.jumps += off
        if off or guess is not None:
            here, v = self.P.sum(1), self.speeds
            if guess is not None:
                far, spread, near, v1, dv1 = guess
                rows = np.exp(-np.abs(v - v1) / max(0.08, dv1)) + 1e-3
            else:
                far, spread, near = 0.0, p.putback_sigma_m, 1 - p.putback_any
                rows = np.where(v < 0.45, np.exp(-v / 0.12), 0.0)
            same = g["same"] if off else 0.97  # put back by hand: on either slot
            out, road = np.zeros((2, self.road.w)), self.road
            for l in (0, 1):
                k = road.n[l]
                x = (np.arange(k) * road.cell[l] - far + road.length[l] / 2) % road.length[l] - road.length[l] / 2
                shape = np.exp(-np.abs(x) / spread) if guess is not None else np.exp(-0.5 * (x / spread) ** 2)
                y = np.fft.irfft(np.fft.rfft(here[l, :k]) * np.fft.rfft(shape / shape.sum()), k).clip(0)
                out[l, :k] += same * near * y
                np.add.at(out[1 - l], road.other[l, :k], (1 - same) * near * y)
            out += road.ok * (1 - near) * float(here.sum()) / road.ok.sum()
            self.P = (out[:, None] * (rows / rows.sum())[None, :, None]).astype(F)
        else:
            drove = min(dt, p.boot_s) if rebooted else dt
            if rebooted and dt > drove:  # without power, then on again while the node started
                v = self.speeds
                v1 = np.maximum(0.0, v - p.coast_decel * (dt - drove))
                self._move((v * v - v1 * v1) / (2 * p.coast_decel), 0.0)
                to = np.clip(np.round((v1 - self.v0) / DV), 0, ROWS - 1).astype(int)
                q = np.zeros_like(self.P)
                np.add.at(q.transpose(1, 0, 2), to, self.P.transpose(1, 0, 2))
                self.P = q
            h = max(1, math.ceil(drove / 0.1))
            x = g["blind"] ** 2 * (drove / h) / (2 * DV * DV)
            m = max(1, math.ceil(x / 0.3))
            for _ in range(h):
                for _ in range(m):
                    self._wander(x / m)
                self._move(self.speeds * (drove / h), p.lane_change_human)
        if self.t is not None:
            self.t += dt
        self._norm()
        self._est()

    def fix(self, s_fix: float, t_fix: float, sigma: float) -> None:
        """The car was at `s_fix` at `t_fix` (a CU crossing, maybe heard late): whatever the grid thought, it was there."""
        self._anywhere(1e-3)
        since = max(-0.1, self.t - t_fix) if self.t is not None else 0.0
        d = (self.road.centre[:, None] - (s_fix + self.speeds[:, None] * since) + self.L / 2) % self.L - self.L / 2
        self._times(np.exp(-0.5 * (d / max(GRID["fix"], sigma)) ** 2) + 1e-7)
        self._norm()
        self._est()

    def pos(self, s: float, sigma: float) -> None:
        """A position seen by another source (the camera) now."""
        self._times((np.exp(-0.5 * (self._from(s) / sigma) ** 2) + 1e-3)[:, None])
        self._norm()
        self._est()

    def seen_on(self, lane: int, llr: float) -> None:
        """Another source (the camera, the CU's sensor) saw it on `lane`, with these log-odds."""
        self.P[1 - lane] *= F(math.exp(-llr))
        self._norm()
        self._est()

    def scatter(self, sigma: float, anywhere: float) -> None:
        """The car may have been moved by up to `sigma` (m), or `anywhere`."""
        self.jumps += 1
        near = np.exp(-0.5 * (self._from(self.mean_s) / max(sigma, 0.1)) ** 2) * self.road.ok
        out = (1 - anywhere) * near / max(near.sum(), 1e-9) + anywhere * self.road.ok / self.road.ok.sum()
        rows = np.where(self.speeds < 0.45, np.exp(-self.speeds / 0.12), 0.0)
        self.P = (out[:, None] * (rows / rows.sum())[None, :, None]).astype(F)
        self._norm()
        self._est()

    # ------------------------------------------------------------------ what it says
    def _est(self) -> None:
        """The place told is the metre of track that holds the most chance."""
        road, n = self.road, self.road.bins
        place = self.P.sum(1)
        m = np.bincount(road.bin.ravel(), place.ravel(), n + 1)[:n]
        w = round(NEAR_M * n / self.L)
        held = np.convolve(np.r_[m[-w:], m, m[:w]], np.ones(2 * w + 1), "valid")
        i = int(held.argmax())
        x = np.arange(i - w, i + w + 1)
        mm = m[x % n]
        z = float(mm.sum())
        self.near = min(1.0, z)
        c = float(x @ mm) / z
        self.mean_s = (c + 0.5) / n * self.L % self.L
        far = np.minimum(np.abs((np.arange(n) - c + n / 2) % n - n / 2) * self.L / n, FAR_M)
        self.sigma_s = math.sqrt(float(m @ (far * far)) / max(float(m.sum()), 1e-9))
        self.jumps += self.near < 0.5
        inside = np.zeros(n + 1, F)
        inside[x % n] = 1.0
        mine = np.einsum("lvk,lk->lv", self.P, inside[road.bin])  # the hypotheses of that metre: their slot and speed
        z, v = max(float(mine.sum()), 1e-12), self.speeds
        self.p_lane1 = float(mine[1].sum()) / z
        rows = mine.sum(0) / z
        self.mean_v = float(rows @ v)
        self.sigma_v = math.sqrt(max(0.0, float(rows @ (v - self.mean_v) ** 2)))
        self.mean_vs = self.mean_v * self.L / float(road.length.mean())


SATURATED = F(8.73)  # rad/s: the gyro's range
# Fitted on 2026-12-23, two halves of the sessions apart (they chose the same values):
GRID = {
    "sig": 0.3, "rel": 0.2,  # noise of the yaw rate: a floor (rad/s) and a share of it
    "aysig": 1.5, "ayrel": 0.25,  # ... of the sideways acceleration (m/s², share)
    "floor": 0.003,  # likelihood of a sample that fits nothing
    "tau": 0.1,  # s: samples closer than this are not independent
    "acc": 0.2,  # m/s per sqrt(s): how far the speed wanders from the integrated acceleration
    "leap": 0.01,  # per second: chance that the speed is something else altogether (a knock, a slide)
    "leak": 0.01,  # per sample: chance that a car whose sensor is dead quiet moves all the same
    "same": 0.6,  # a car put back by hand is put back on the same slot this often
    "blind": 2.0,  # m/s per sqrt(s): the same as acc, over a hole nothing else tells about
    "elsewhere": 1e-5,  # per second: chance that it is somewhere else altogether
    "fix": 0.06,  # m: how well a crossing of the CU's line places it, at best
}
