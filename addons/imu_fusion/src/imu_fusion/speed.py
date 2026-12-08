"""Speed models between fixes: a bot's motor (RaceLab's simulator constants, gain learnt per car)
and a human's lap-time speed profile along s."""

from __future__ import annotations

from collections.abc import Iterator

from racelab.sim.physics import TAU_ACC, TAU_BRAKE, VMAX

from .params import Params
from .trackmap import TrackMap


class Motor:
    """First-order speed towards `gain * VMAX * throttle / 15`, as `racelab.sim.physics.Car.step`."""

    def __init__(self, tm: TrackMap, p: Params) -> None:
        self.tm, self.p = tm, p
        self.g, self.v, self.d, self.last = p.bot_gain0, 0.0, 0.0, None

    def step(self, dt: float, throttle: int, r: float) -> float:
        target = self.g * VMAX * throttle / 15
        self.v += (target - self.v) * min(1.0, dt / (TAU_ACC if target >= self.v else TAU_BRAKE))
        self.d += self.v * r * dt
        return self.v

    def anchor(self, s: float) -> None:
        self.last, self.d = s, 0.0

    def on_fix(self, s: float) -> None:
        """Learn the gain: the modelled distance since the last fix against the real one."""
        L = self.tm.L
        if self.last is not None and self.d > 0.3 * L:
            D = (s - self.last) % L
            D += L * round((self.d - D) / L)  # whole laps without a fix in between
            if D > 0 and 0.6 <= D / self.d <= 1.6:
                self.g = min(1.6, max(0.3, self.g * (D / self.d) ** self.p.gain_alpha))
        self.anchor(s)


class Profile:
    """Speed per bin of the lap, rescaled at each fix so the time between fixes matches (a lap
    time, or a sector time); refined by the EKF's speed when an IMU runs."""

    def __init__(self, tm: TrackMap, p: Params) -> None:
        self.tm, self.p = tm, p
        self.v = [p.init_speed] * p.profile_bins
        self.last: tuple[float, float] | None = None

    def _bin(self, s: float) -> int:
        return min(int(s % self.tm.L / self.tm.L * len(self.v)), len(self.v) - 1)

    def at(self, s: float) -> float:
        return self.v[self._bin(s)]

    def mean(self) -> float:
        return sum(self.v) / len(self.v)

    def _walk(self, s: float, dist: float) -> Iterator[tuple[int, float]]:
        w = self.tm.L / len(self.v)
        while dist > 1e-9:
            i = self._bin(s)
            step = max(min(dist, (i + 1) * w - s % self.tm.L), 1e-9)
            yield i, step
            s, dist = s + step, dist - step

    def on_fix(self, s: float, t: float) -> None:
        if self.last is not None and t - self.last[1] > 0.05:
            s0, dt = self.last[0], t - self.last[1]
            L = self.tm.L
            D = (s - s0) % L
            D += L * max(0, round((self.mean() * dt - D) / L))
            if D > 0.1:
                steps = list(self._walk(s0, D))
                f = min(3.0, max(0.3, sum(ds / self.v[i] for i, ds in steps) / dt))
                for i, _ in steps:
                    self.v[i] = min(8.0, max(0.2, self.v[i] * f ** self.p.profile_alpha))
        self.last = (s, t)

    def learn(self, s: float, v: float) -> None:
        i = self._bin(s)
        self.v[i] += self.p.profile_imu_alpha * (v - self.v[i])
