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
        target = self.g * VMAX * throttle / 15 if throttle >= self.p.min_move_throttle else 0.0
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
        w = tm.L / p.profile_bins
        self.curve = [abs(tm.kap(None, (i + 0.5) * w)[0]) > 1.0 for i in range(p.profile_bins)]  # bins inside a curve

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

    def on_fix(self, s: float, t: float, learn: bool = True, straights: bool = False) -> None:
        """A fix at `s` at time `t`: the speeds driven through since the last one are rescaled so that their time is
        the time it took. `learn` False: only remembered (a lap with a crash teaches nothing). `straights`: the car
        has an IMU, which gives the speed in the curves (yaw rate x radius): only the straights are rescaled, to
        make up the rest of the time."""
        if learn and self.last is not None and t - self.last[1] > 0.05:
            s0, dt = self.last[0], t - self.last[1]
            L = self.tm.L
            D = (s - s0) % L
            if D < 1e-6:
                D = L  # the same sensor twice: exactly one lap (the CU reports every crossing), however long it took
            else:
                D += L * max(0, round((self.mean() * dt - D) / L))
            steps = list(self._walk(s0, D))
            f = sum(ds / self.v[i] for i, ds in steps) / dt
            if straights:
                t_curves = sum(ds / self.v[i] for i, ds in steps if self.curve[i])
                steps = [(i, ds) for i, ds in steps if not self.curve[i]]
                f = sum(ds / self.v[i] for i, ds in steps) / (dt - t_curves) if dt > t_curves and steps else 0.0
            if f >= 0.4:  # much slower than the profile: the car stood somewhere (crash, pit, pause), not a lap to learn
                f = min(3.0, f)
                for i, _ in steps:
                    self.v[i] = min(self.p.v_max, max(0.2, self.v[i] * f ** self.p.profile_alpha))
        self.last = (s, t)

    def learn(self, s: float, v: float) -> None:
        i = self._bin(s)
        self.v[i] += self.p.profile_imu_alpha * (v - self.v[i])
