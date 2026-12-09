"""Pilot "copy": drives like a person, from a reference lap learnt from that person's driving.

The reference (bots/reference.py) is a speed profile v over the lap fraction s. Every tick the
target speed is v(s + `lookahead_m`) x `factor`, where s is the car's position now (the published
one, moved ahead by the speed times its age). The throttle is
    - a feedforward: target speed / (m/s per throttle notch), a gain learnt online from the speeds
      the car actually reaches (the first-order motor of the corner profile, least squares with
      forgetting, starting from `v_max`);
    - plus a P/I correction on the speed error (`kp` notches per m/s, `ki` per m/s and second, the
      integral bounded to +-I_MAX notches).
The result is 0..15; the manager's gates and its max throttle apply as for every pilot, and the
brain caps it in the pit lane.

It needs positions with the speed `v`, the track map (`length_m`) and a reference for `reference`
(a driver key, or "best" = the fastest on the layout). Without them it falls back like the corner
profile: the target pace (kept learning in the background), never more than the last driven
throttle for FALLBACK_HOLD_S after the positions go; `why` says which input is missing (a UI
dictionary key, shown by the brain).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any

from racelab.bots.profiles import POS_MAX_AGE_MS, Context, TargetLapProfile, _unit_length

from .corners import FALLBACK_HOLD_S, V_MAX

logger = logging.getLogger(__name__)

LIMITS = {  # key: (low, high, whole number)
    "factor": (0.7, 1.1, False), "lookahead_m": (0, 2, False), "kp": (0, 5, False), "ki": (0, 5, False),
    "v_max": (0.5, 20, False),
}
I_MAX = 3.0  # notches, bound of the integral term
FORGET = 0.97  # forgetting factor of the gain estimator
TAU_ACC = 0.45  # s, the motor's time constant (as the corner profile's)
GAIN_PRIOR = 0.3  # weight of the starting gain in the estimate: it takes a few laps of data to leave it


def _fraction(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and 0 <= x <= 1


def _speed(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


def speed_at(profile: list[float], x: float) -> float:
    """The profile's speed at lap fraction `x` (any real: the lap is circular), linear between bins."""
    n = len(profile)
    f = (x % 1.0) * n - 0.5
    i = math.floor(f)
    w = f - i
    return profile[i % n] * (1 - w) + profile[(i + 1) % n] * w


@dataclass
class CopyProfile(TargetLapProfile):
    """Copy pilot (module docstring). The `target` fields are its fallback when it cannot copy."""

    kind = "copy"
    reference: str = "best"
    factor: float = 0.95
    lookahead_m: float = 0.4
    kp: float = 1.5
    ki: float = 1.0
    v_max: float = V_MAX  # m/s at throttle 15: only the starting gain (learnt afterwards)

    source = None  # "map" (copying) or "pace" (fallback), None before the first tick; not a field
    why = None  # why it cannot copy right now: a dictionary key, else None; not a field

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.reference, str) or not 1 <= len(self.reference) <= 80:
            raise ValueError("reference: a driver key or 'best' expected")
        for name, (lo, hi, whole) in LIMITS.items():
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, int if whole else (int, float)) or not lo <= v <= hi:
                raise ValueError(f"{name}: {'integer' if whole else 'number'} between {lo} and {hi} expected")

    def reset(self) -> None:
        super().reset()
        self.source = self.why = None
        self.k_speed = self.v_max / 15  # m/s per throttle notch (not a field; `gain` is the target pace's)
        self._sxy = self._sxx = 0.0
        self._warned = False
        self._driven: tuple[float, float] | None = None  # (time, throttle) of the last copied output
        self._sent = 0  # what went out last tick
        self._drop()

    def _drop(self) -> None:
        """Positions went away: forget the tracking state (the gain is kept)."""
        self._i = 0.0
        self._t_prev: float | None = None
        self._meas: tuple[float, float] | None = None  # (time, speed) of the last measurement

    def output(self, ctx: Context) -> int:
        value = super().output(ctx)
        self._sent = value  # the ramp and the rounding included: what the car really got
        return value

    # ------------------------------------------------------------ driving

    def throttle(self, ctx: Context) -> float:
        base = super().throttle(ctx)  # target pace: the fallback, kept warm
        value = None
        try:
            value = self._drive(ctx)
        except Exception:
            self.why = "brain.why.error"
            if not self._warned:
                logger.exception("copy pilot: falling back to target pace")
                self._warned = True
            self._drop()
        self.source = "map" if value is not None else "pace"
        if value is not None:
            self._driven = (ctx.now, value)
            return max(0.0, min(15.0, value))
        if self._driven is not None and ctx.now - self._driven[0] <= FALLBACK_HOLD_S:
            base = min(base, self._driven[1])  # positions just lost: the car may be in a corner
        return max(0.0, min(15.0, base))

    def _drive(self, ctx: Context) -> float | None:
        pos, geo = ctx.pos, ctx.geometry
        self.why = None
        if not pos or pos.get("age_ms", 0) > POS_MAX_AGE_MS or not _fraction(pos.get("s")):
            self.why = "brain.why.positions"
        elif not _speed(pos.get("v")):
            self.why = "brain.why.speed"
        elif not geo:
            self.why = "brain.why.map"
        elif (length := _unit_length(geo)) is None:
            self.why = "brain.why.length"
        elif not (ref := ctx.refs(self.reference) if ctx.refs else None):
            self.why = "brain.why.reference"
        if self.why:
            self._drop()
            return None
        v, off = float(pos["v"]), bool(pos.get("off"))
        t_meas = ctx.now - pos.get("age_ms", 0) / 1000
        self._learn(v, t_meas, off)
        dt = 0.0 if self._t_prev is None else max(0.0, min(0.5, ctx.now - self._t_prev))
        self._t_prev = ctx.now
        if off:
            self._i = 0.0
            return 0.0
        here = pos["s"] + v * (ctx.now - t_meas) / length  # the measurement is old: where the car is now
        target = self.factor * speed_at(ref["v"], here + self.lookahead_m / length)
        err = target - v
        self._i = max(-I_MAX, min(I_MAX, self._i + self.ki * err * dt))
        return target / self.k_speed + self.kp * err + self._i

    def _learn(self, v: float, t: float, off: bool) -> None:
        """The gain (m/s per notch) from how the speed answered the throttle: least squares, forgetting."""
        last, self._meas = self._meas, (t, v)
        if last is None or off or self._sent < 3:
            return
        dt = t - last[0]
        if not 0.01 <= dt <= 0.5:
            return
        a = math.exp(-dt / TAU_ACC)
        x, y = (1 - a) * self._sent, v - a * last[1]
        self._sxy = FORGET * self._sxy + x * y
        self._sxx = FORGET * self._sxx + x * x
        self.k_speed = max(self.v_max / 30, min(self.v_max / 7.5, (self._sxy + GAIN_PRIOR * self.v_max / 15) / (self._sxx + GAIN_PRIOR)))


# the race brain's pilot registry loads this module (brain.load_pilot("copy_pilot")); same cycle-safe
# import as mpc.py
from .brain import Pilot  # noqa: E402

PILOT = Pilot(CopyProfile, "Copy a driver", "pilot.copy.label", (
    {"key": "reference", "label_key": "pilot.copy.reference", "type": "reference"},  # a driver key or "best"
    {"key": "factor", "label_key": "pilot.copy.factor", "min": 70, "max": 110, "scale": 100},  # stored 0.7..1.1, shown in %
    {"key": "lookahead_m", "label_key": "pilot.copy.lookahead", "min": 0, "max": 2},
    {"key": "kp", "label_key": "pilot.copy.kp", "min": 0, "max": 5},
    {"key": "ki", "label_key": "pilot.copy.ki", "min": 0, "max": 5}), needs=("positions", "speed", "map", "reference"))
