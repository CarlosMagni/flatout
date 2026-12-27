"""Model-predictive pilot ("MPC"): the AI driver v1.

Every decision it imagines `samples` throttle sequences over the next `horizon_s` seconds,
simulates each with the first-order motor model, scores them, keeps the best `elite`, refits
and repeats (`iters`, the cross-entropy method), then sends only the first throttle of the best
plan. The next decision starts from that plan shifted by the time that passed (receding
horizon).

Score of a sequence (lower is better), in metres of progress:
    - progress
    + penalty(risk) x deslot probability in each corner it crosses (v^2 x curvature against the
      corner's grip, blurred by `sigma`)
    + the same penalty if even full braking from the end of the horizon cannot make the next corner
    + 0.01 x throttle changes

A car with a calibration sheet (docs/calibration.md) has its motor and its delay from there, never relearnt. Without one
it estimates them while driving, from the published positions only:
- the actuation delay (`latency_s` is only the starting guess): among a few candidates, the one
  that best predicts the measured speed;
- a gain on top speed (heating, a weaker car): least squares with forgetting.
The grip of each corner is learned exactly like the corner speed profile (it subclasses it):
a_lat x (limit x confidence margin)^2, with its confidence rules, crash speeds and persistence.
`risk` is "auto" by default: derived from the corners' confidences and the race situation
(see `_auto_risk`); a number 0..1 overrides it. `level` scales the grip and the throttle cap. A lane
change armed by the manager adds its changer's S bend as one more limit the plans must respect.
Without usable positions it falls back to target pace like the corner profile.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from racelab.calibration import motor
from racelab.bots.profiles import (MIN_MOVE, OTHER_CONF, POS_MAX_AGE_MS, Context, _conf, _in_zones, _unit_length, curvature, maybe_same_lane,
                                   moving, pos_sigma)

from .corners import CONF0, CornersProfile

ORDER_S = 0.09  # s from a decision here to its order on the rails, where the latency of a car's sheet starts (2 cars, 2026-12-22).
# Left out, the plan braked that much late: in the closed loop, 105 offs in 100 laps against 41 (Ferrari), 55 / 38 (Audi), 29 / 20 (BMW)
PLAN_DT = 0.075  # s, one planning step = one CU rail cycle
LATENCIES = (0.05, 0.1, 0.15, 0.2, 0.25, 0.3)  # s, actuation delays the estimator chooses from
FORGET = 0.97  # forgetting factor of the estimators
PEN_SAFE, PEN_ATTACK = 40.0, 3.0  # deslot penalty (m of progress) at risk 0 / risk 1
BRAKE_REACH = 0.85  # terminal check: braking assumed at 85 % of what lifting off gives
NO_GRIP_LIMIT = 1e9  # grip on a straight: never the limit
CLOSE_M = 1.5  # auto risk: a car this close ahead in our lane makes the bot attack
COMFORT_M = 3.0  # auto risk: leading with nobody this close behind lets it relax
ROOM_LIMITS = (0.5, 1.3)  # less room outside the slot = less margin: bounds of the factor on the grip ratio
BRAKE_NOW = 0.7  # a corner needs braking now when the speed it would take on entering is this share of its limit
START_V = 0.25  # m/s: under this the car is standing; a plan that wants to drive it starts it now
KICK_WAIT_S, KICK_STEP_S, KICK_MAX = 0.25, 0.2, 10  # a standing car that does not start: +1 notch every 0.2 s, up to 10
# ... for `stuck_s` ([safety], 2 s), then it lets go for REST_S: a hand may reach for it. ROLL_S: a start that has not rolled by then is held (70 real
# ones in 71 had, whatever the first throttle, 2026-12-26); an order of 0 shorter than that is the plan's, and does not begin the count again
REST_S, ROLL_S = 2.0, 0.65
RATE_STEP = 2  # throttle notches per planning step: the most the output moves, braking for a corner apart
HOLD_STEPS = 2  # a plan holds each throttle for this many planning steps (0.15 s): a hand on a trigger, not a relay
MOVE_COST = 0.03  # planning cost (m of progress) per move of the trigger, whatever its size: one clean move, not eight small ones
SHEET_MOVE_COST = 0.06  # ... of a car whose motor is measured (its sheet). The size is then free: at `smooth` a notch, up and
# down again on a 1.4 m straight cost more than it brought, and the bots held throttle 5 there (live 2026-12-22: 1.7 to 1.9 m/s
# between the two U turns, quick drivers 2.6). Not for a motor only guessed: bolder, it left the track three times as often
KEEP_M = 0.15  # the plan in hand is kept unless another one is better by this much (m of progress)
B0_RATE = 0.08  # share of each measured lift taken into the braking model (a lift gives 3 to 6 measures)
REAL_SIGMA = 0.12  # uncertainty on the grip ratio with a real car (see _plan)
POS_AHEAD = 0.5  # sigmas of its own position spread at which plans are also scored (worse end kept). It was 0 since
# 2026-12-21: the spread grew far too fast on the straights and the bot braked early everywhere. The fusion's spread is
# right since 2026-12-22, and ignoring it cost offs: live, 0.8 m late after 3.5 m without a turn (confidence 0.65), it
# never braked for the U. Closed loop, 0 -> 0.5: Audi 0.47 -> 0.15 offs a lap, Ferrari 0.70 -> 0.50, laps no slower;
# 1.0 gains nothing more and 1.5 crawls. The margin kept for the OTHER cars (UNSURE_M) is separate.
CRASH_RISK_CUT, CRASH_RELAX_S = 0.15, 8.0  # auto risk: boldness cut after a crash of its own, regained over this time
FOLLOW_HELD_M = 2.0  # a leader this close, not slower than us by much: we are held back, not driving freely
FOLLOW_RANGE_M = 4.0  # a slower car this close ahead in our lane is followed, not approached
CAR_M = 0.2  # a 1:24 car's length: gaps are between centres
# the rail is cut 0.3 to 0.8 m after a changer. A bot under 1.8 m/s whose last order before it was 0, the brake, stayed there without power
# 18 times in 201; with some throttle, 6 times in 1319. An order sent 0.5 s sooner or later makes no difference (bots, 2026-12-21 to 23).
# So a slow car gets the lowest throttle that drives from the changer to the end of the cut, unless another car is close ahead, in either
# lane, driving, standing or off: with a gap told 0.27 m too long and a speed 0.4 m/s too low it touched 10 of 40 that stopped short, 3 without
CUT_END_M, CUT_V, CUT_GAP_M = 0.8, 1.8, 1.8
FOLLOW_M, FOLLOW_S = 0.4, 0.15  # safe gap: car length + 0.4 m + 0.15 s of closing speed (the throttle lags)
TRUST_S, TRUST_CUT = 10.0, 0.6  # a leader not off for TRUST_S drives well: the 0.4 m shrinks by TRUST_CUT (a real car: `follow_trust`)
ZONE_LOOK_M = 1.5  # a single-file zone this close ahead already counts as "in it"
STOPPED_MS = 0.15  # a car slower than this is stopped (deslotted, waiting)
PAST_M = 0.6  # a car told over this far behind us as we stood is ahead of us only once told over this far ahead
PACE_ALPHA = 0.1  # EWMA of each other car's pace (its speed over our reference speed at the same place)
LEADER_BRAKE = 0.5  # the leader brakes at this share of vm / tb (m/s^2) when we predict its speed
UNSURE_M = 0.4  # more room per unit of position uncertainty (1 - conf) of the leader, and of us
FOLLOW_PEN = 100.0  # planning cost (m of progress) per metre inside the safe gap
REACH_M = 8.0  # auto risk: a changer this close ahead is within reach of an overtake
CLEAR_M = 0.6  # ... and the other lane is free when no car is this close to it
# passing a car that went off (a marshal reaches in there), as a share of the speed we would take there:
WRECK_SHARE = {"beside": 0.5, "out": 0.7, "unknown": 0.5}  # lying in the other lane / off the road / not known
WRECK_M = {"beside": 0.5, "out": 0.5, "unknown": 1.0}  # that slow from this far before it to WRECK_END_M after it,
# and never slower than the lowest throttle drives: 0.65 m/s where it drives at 0.84, up to 1 m past the wreck, was a place to stand in
# for as long as the wreck was told (live 2026-12-26: 6.8 s, the wreck half a metre behind; simulated 3.2 s, mean of 12, 0.15 now)
WRECK_END_M = 0.3
WRECK_PEN = 20.0  # planning cost (m of progress) per m/s over that speed there
SWITCH_PEN = 30.0  # planning cost (m of progress) per second spent on a switch piece, per m/s under `switch_speed`
# ... of which a corner on a switch piece is asked no more than this share of what it holds. Live 2026-12-22 stalls elsewhere
# had raised the speed asked to 1.3 m/s, the limit of T1: every way through cost, so the plan braked and stood before it.
SWITCH_SHARE = 0.6
# a (nearly) standing car's plan that ends (nearly) standing on a free road costs this much (m of progress), from nothing
# at CRAWL_V. Standing was free: after an off in the hairpin its limit came under the speed of the lowest throttle that
# drives, every way through cost more than not going, and the bot parked before it. Not for a faster car: it made the
# bots brake less than they should, 0.4 s a lap.
STAND_PEN, CRAWL_V = 40.0, 0.8
# a car with a sensor (its calibration sheet) and no place at all: the line places it, 0.2 s after it at the latest (39 times in 39,
# 2026-12-21 to 23). A time from the start would not do: 17 cars of 37 were put on the track after it, 6 to 467 s after
BLIND_S, BLIND_TELL_S = 1.0, 3.0  # s with no place, after the line or after having had one: it stops; s without a place before it is said
DRIFT_S, DRIFT_TAU_S = 0.5, 20.0  # the check of a sheet's motor: over stretches this long, forgotten over this time ...
DRIFT_MIN = 3.0  # ... told from about 5 s of driving on (the sum of the squares of the speeds the throttle gave)
LEARN_SHARE = 0.75  # grip learning: a pass at >= 90 % of this share of the corner's limit speed teaches


# planning cost (m of progress) per second spent over a limit, per unit of v^2 ratio over it. The deslot
# probability (a logistic) saturates: a car already over a limit would see every plan as a certain crash, with
# nothing to choose between them but the progress, and floor it. Time over the limit keeps braking worth it.
OVER_PEN = 20.0

# A real car's motor, as measured on its own bot laps (sent throttle against the accelerometer and the speed in
# the curves): what the first-order model of the virtual CU gets wrong is what made the bots crawl.
# - a throttle under min_move shorts the motor: it brakes at b0 + b1 v m/s², down to a stop (2.4 m/s² at a crawl,
#   5 to 6 at speed; the first-order model had it coast for ever at low speed, so plans lifted and the car stood);
# - above, the speed goes to k u + c (5 -> 1.8 m/s on a straight, not 1.4), in tau_acc when that is faster, in
#   tau_coast (far slower: the motor does not brake unless shorted) when the throttle is only eased;
# - a curve drags (the guide and the tyres scrub): drag x curvature x v.
# `breakaway`: the throttle a standing car needs to start (learnt by the kick, see _breakaway_kick).
# a "corner" where the road turns by less than this (rad) is a slot moving sideways on a straight (a narrowing, like an
# armed changer): it bends one way then the other within 40 cm and a real car feels this share of it. As corners, the three
# such places of a home track's long straight held the bots at throttle 8 and 2.5 m/s. Real cars (2026-12-21 and 22) were off
# 3 times in 94 passes of that narrowing at over 3 m/s, 12 times in 727 slower ones. The real corners there turn by 58 degrees or more
SHIFT_RAD, SHIFT_SHARE = 0.35, 0.5
REAL_CAR = {"k": 0.2, "c": 0.8, "tau_acc": 0.45, "tau_coast": 1.5, "b0": 2.5, "b1": 1.3, "drag": 0.35}


def _risk(pen: float, ratio: np.ndarray, sigma: float) -> np.ndarray:
    """Cost of ending the plan heading into a limit at `ratio` (v^2 over the limit's v^2): the deslot
    probability, plus how far over (so that braking harder still counts when over)."""
    return pen * _logistic((ratio - 1) / sigma) + OVER_PEN * np.maximum(ratio - 1, 0.0)


def _logistic(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-1.702 * z))  # ~ normal CDF


@dataclass
class MPCProfile(CornersProfile):
    """Model-predictive pilot. Same fields as the corner profile (grip, cap, motor model,
    fallback), plus the planner's: `risk` (0 = cautious, 1 = attack), the horizon and the
    sampling budget."""

    kind = "mpc"
    rate_step = RATE_STEP
    risk: float | str = "auto"  # "auto", or 0 (cautious) .. 1 (attack)
    horizon_s: float = 1.2
    samples: int = 48
    iters: int = 2
    elite: int = 8
    sigma: float = 0.05  # uncertainty on the grip ratio in the deslot probability
    smooth: float = 0.02  # planning cost per throttle notch of change between two steps (steadier output)
    follow_trust: float = 0.3  # a real car's TRUST_CUT (0.6 as before): the gap it is told is 0.27 m too long one time in ten (2026-12-22)
    creep_more: int = 0  # notches a lost car with a sheet adds to the lowest throttle while it is slower than all corners hold (0: none; 1: 4 % further, a quarter more offs, simulated)
    cut_care: float = 1.0  # 1: a slow car with a sheet is never sent a 0 that reaches it on a changer or on the cut of the rail after it (0: as before)
    blind_stop: int = 1  # 1: a car with a sensor and no place starts slowly, to the line at most, and stops when it loses it; 0: at the lap pace, for ever

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.risk != "auto" and (isinstance(self.risk, bool) or not isinstance(self.risk, (int, float))
                                    or not 0 <= self.risk <= 1):
            raise ValueError("risk: 'auto' or a number between 0 and 1 expected")
        for name, lo, hi in (("horizon_s", 0.3, 3), ("sigma", 0.01, 0.5), ("smooth", 0, 1)):
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise ValueError(f"{name}: number between {lo} and {hi} expected")
        for name, lo, hi in (("samples", 8, 256), ("iters", 1, 5), ("elite", 2, 64)):
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                raise ValueError(f"{name}: integer between {lo} and {hi} expected")
        if self.elite >= self.samples:
            raise ValueError("elite: fewer than samples expected")
        if self.cut_care not in (0, 1):
            raise ValueError("cut_care: 0 or 1 expected")

    # ------------------------------------------------------------ state

    def reset(self) -> None:
        super().reset()
        self._rng = np.random.default_rng(self.seed)
        self._sent: list[tuple[float, float]] = []  # (time, throttle sent), last ~2 s
        self._lat = min(LATENCIES, key=lambda d: abs(d - self.latency_s))
        self._lat_score = {d: 0.0 for d in LATENCIES}
        self.gain = 1.0  # estimated top-speed gain (not a field)
        self.latency_est = self._lat  # estimated actuation delay, s (not a field)
        self._sxy = self._sxx = 0.0
        self._grip_key: tuple | None = None
        self._last_out: int | None = None  # the last throttle sent, for the rate limit
        self._last_t = 0.0
        self._instant = False
        self._brake_now = False  # the plan must brake for a corner now: a decrease is not rate-limited
        self._pace: dict[int, float] = {}  # per other car: its pace ratio against our reference profile
        self._off_t: dict[int, float] = {}  # per other car: when we last saw it off the track
        self._behind: dict[int, float] = {}  # the cars told behind us as we stood -> where we stood (see _not_past)
        self._stuck, self._push_t = False, 0.0  # ... and when it last wanted to drive, standing
        self._env_cache: tuple | None = None  # cached reference-speed envelope per lane
        self.lane_wish = False  # set by the race brain: a lane change is wanted (an overtake)
        self.risk_now = 0.5  # the boldness in use (not a field): the manual risk, or the automatic one
        self._motor: dict[str, Any] | None = None  # reloaded motor model, applied at the first tick
        self._car: dict[str, float] | None = getattr(self, "_car", None)  # the measured motor of a real car (REAL_CAR's keys)
        self._cars: dict[str, dict] = getattr(self, "_cars", {})  # ... per CU setting "speed/brake" ("?" = not known)
        self._car_key: str = getattr(self, "_car_key", "?/?")
        self._sheet: dict[str, float] | None = getattr(self, "_sheet", None)  # its calibration sheet's motor: never relearnt
        self._win: list[float] | None = None  # the running check of that motor (see _check_motor)
        self._blind_t: float | None = None  # since when no place is told
        self._placed = False  # ... and whether one was, before
        self._dxy = self._dxx = 0.0
        self._use_sheet()

    def car_sections(self, sections: dict[str, Any] | None) -> None:
        """... and its calibration sheet, if it has one: the motor, `min_move`, breakaway throttle and latency are the
        sheet's. They are facts of the car: nothing here changes them, nor saves them with what is learnt."""
        super().car_sections(sections)
        had, self._sheet = self._sheet, motor(sections)
        if self._sheet is None and had is not None:  # another car, or its sheet was taken away
            self.min_move, self._car, self._cars, self._breakaway = self._min_move_set, dict(REAL_CAR), {}, None
            self.gain, self._lat = 1.0, min(LATENCIES, key=lambda d: abs(d - self.latency_s))
            self.latency_est, self._env_cache = self._lat, None
        self._use_sheet()

    def _use_sheet(self) -> None:
        m = self._sheet
        if m is None:
            return
        if not hasattr(self, "_min_move_set"):
            self._min_move_set = self.min_move  # the saved setting, for a car without a sheet
        self._car, self._cars, self._motor = {k: float(m[k]) for k in REAL_CAR}, {}, None
        self.gain, self._lat = 1.0, float(m["latency_s"]) + ORDER_S
        self.latency_est = self._lat
        self.min_move, self._breakaway, self._env_cache = float(m["min_move"]), int(m.get("breakaway") or math.ceil(m["min_move"])), None

    @property
    def motor_drift(self) -> float | None:
        """Measured / expected over the last ~20 s of driving: what the throttle really gave the car, as a share of what
        its sheet says (1 = the sheet's car). None: no sheet, or not enough driving yet. Told, never used to drive, and no
        alarm on it: it is only as good as the speed the car is told at. Replayed on the bot sessions of 2026-12-22, stints that
        got all of their drive read 0.83 (BMW) and 0.92 (Audi) with the new locator, and weak ones were not told apart. As the
        model's gain it was right in the closed loop only (a car at 75 %: 23 -> 14 s a lap); on the track it would have given
        a good car too much throttle. Badly seated braids make a slow bot, not a crash."""
        return round(self._dxy / self._dxx, 2) if self._sheet is not None and self._dxx > DRIFT_MIN else None

    @property
    def learned(self) -> dict[str, Any]:
        return {**super().learned, "motor_drift": self.motor_drift}

    def _check_motor(self, v: float, t: float, u: float, dt: float) -> None:
        """Half-second stretches: the sheet's motor is driven by the throttles sent from the speed at their start, once as it
        is and once giving nothing. Where the measured speed lies between the two is the share of the drive it got."""
        if self._win is None:
            self._win = [t, v, v]
            return
        kap = float(self._kd[self._at[0]][self._at[1]]) if self._at is not None else 0.0
        w = self._win
        w[1], w[2] = float(self._dyn(np.float64(w[1]), u, kap, dt, 1.0)), float(self._dyn(np.float64(w[2]), u, kap, dt, 0.0))
        if t - w[0] < DRIFT_S:
            return
        x, y, keep = w[1] - w[2], v - w[2], math.exp(-(t - w[0]) / DRIFT_TAU_S)
        self._dxy, self._dxx, self._win = keep * self._dxy + x * y, keep * self._dxx + x * x, [t, v, v]

    def _drop(self) -> None:
        super()._drop()
        self._mu: np.ndarray | None = None
        self._keep: np.ndarray | None = None  # the plan being carried out (what is left of it)
        self._t_plan: float | None = None
        self._meas: tuple[float, float] | None = None  # (time, speed) of the last measurement

    def export_learned(self) -> dict[str, Any] | None:
        data = super().export_learned()
        if self._sheet is not None:
            return data
        if data is None and self._sxx == 0 and self._car is None:
            return None
        out = {**(data or {}), "motor": {"vmax": round(self.gain * self._vm, 4), "lat": self._lat,
                                         "sxy": self._sxy, "sxx": self._sxx}}
        if self._car is not None:  # the measured motor of a real car, refined while driving (gain, b0, breakaway),
            # one per CU setting of the car (speed / brake level, "?" = not known): a change of brake is another car
            self._cars[self._car_key] = self._car_doc()
            out["cars"], out["car_key"] = dict(self._cars), self._car_key
        return out

    def _car_doc(self) -> dict[str, Any]:
        return {**{k: round(float(v), 4) for k, v in self._car.items()}, "gain": round(self.gain, 4),
                "breakaway": getattr(self, "_breakaway", None)}

    def _car_load(self, doc: dict[str, Any]) -> bool:
        try:
            self._car = {k: float(doc[k]) for k in REAL_CAR}
            self.gain = max(0.5, min(1.6, float(doc.get("gain") or 1.0)))
            self._breakaway = int(doc["breakaway"]) if doc.get("breakaway") else None
            self._env_cache = None
            return True
        except (KeyError, TypeError, ValueError):
            return False

    def real_car(self, on: bool = True) -> None:
        """The car is a real one (the manager says so for a real track): unless a model of it was learnt, the
        measured motor of REAL_CAR instead of the virtual CU's first-order one."""
        if on and self._car is None:
            self._car, self._key = dict(REAL_CAR), None  # (the corners' tables depend on it)

    @staticmethod
    def _setting_scale(sig: tuple | None) -> tuple[float, float]:
        """(top speed, braking) factors of the CU settings (speed, brake) 0..15; not known = as measured."""
        sp, br = sig if sig else (None, None)
        return (1.0 if sp is None else 0.85 + 0.30 * sp / 15), (1.0 if br is None else 1.0 / (1.25 - 0.50 * br / 15))

    def _settings(self, ctx: Context) -> None:
        old = self._set_sig
        super()._settings(ctx)
        new = self._set_sig
        if new == old or self._car is None or self._sheet is not None:
            return
        # the car's speed or brake level was changed in the Garage: its motor is another one. The model learnt at
        # these levels if there is one, else the one in hand scaled as a first guess (the estimators take it from there)
        key = "/".join("?" if x is None else str(int(x)) for x in new)
        if key == self._car_key:
            return
        self._cars[self._car_key] = self._car_doc()
        if not (key in self._cars and self._car_load(self._cars[key])):
            (s0, b0), (s1, b1) = self._setting_scale(old), self._setting_scale(new)
            self._car = {**self._car, "k": self._car["k"] * s1 / s0, "c": self._car["c"] * s1 / s0,
                         "b0": self._car["b0"] * b1 / b0, "b1": self._car["b1"] * b1 / b0}
        self._car_key, self._env_cache = key, None

    def import_learned(self, data: dict[str, Any] | None, **kw: Any) -> None:
        super().import_learned(data, **kw)
        if self._sheet is not None:
            return
        if isinstance(data, dict) and isinstance(data.get("motor"), dict):
            self._motor = data["motor"]
        if isinstance(data, dict):
            cars = data.get("cars") if isinstance(data.get("cars"), dict) else {}
            if isinstance(data.get("car"), dict):  # a single model, its settings not known
                cars = {"?/?": data["car"], **cars}
            key = data.get("car_key") if data.get("car_key") in cars else next(iter(cars), None)
            if key is not None and self._car_load(cars[key]):
                self._cars, self._car_key = dict(cars), key
                self._set_sig = None  # the settings are looked at again: the model of the levels in use is taken

    def _apply_motor(self) -> None:
        m, self._motor = self._motor, None
        try:
            self.gain = max(0.5, min(1.6, float(m["vmax"]) / self._vm))
            self._lat = min(LATENCIES, key=lambda d: abs(d - float(m["lat"])))
            self.latency_est = self._lat
            self._sxy, self._sxx = float(m["sxy"]), float(m["sxx"])
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            pass

    def relaunch(self) -> None:
        super().relaunch()
        self._kick_t = None  # (held by the lights, a short circuit: it is not stuck)

    def _not_past(self, ctx: Context) -> list[dict[str, Any]]:
        """The others without those told just ahead that were behind us as we stood: nobody drives through a standing car, so their place is
        told too far. Live 2026-12-26, evening: 22 of the 47 s that bots stood for a car, it was level with them or behind, and waited
        for them too. Until told PAST_M ahead, off or doubtful (a hand may have moved it), a changer or merge between us, or we went PAST_M on.
        Only where wrecks are remembered (`wreck_s`): a bot that waited for one behind such a car else left into it (replayed, that evening)."""
        pos, geo = ctx.pos or {}, ctx.geometry or {}
        length, s = _unit_length(geo), pos.get("s")
        if not ctx.safety.wreck_s or not length or not isinstance(s, (int, float)) or pos.get("off"):
            self._behind.clear()
            return ctx.others
        self._behind = {k: at for k, at in self._behind.items() if abs((s - at + 0.5) % 1.0 - 0.5) * length < PAST_M}
        joins = [((c - (geo.get("finish") or 0.0) - s) % 1.0) * length for c in [*(geo.get("changers") or []), *(m["at"] for m in geo.get("merges") or [])]]
        out = []
        for o in ctx.others:
            k, at = o.get("slot", 0), o.get("s")
            rel = ((at - s + 0.5) % 1.0 - 0.5) * length if isinstance(at, (int, float)) else 99.0
            if o.get("off") or _conf(o.get("conf")) < OTHER_CONF or rel > PAST_M or rel > 0 and min(joins, default=99.0) < rel:
                self._behind.pop(k, None)
            elif -FOLLOW_RANGE_M < rel < -PAST_M and (pos.get("v") or 0.0) < STOPPED_MS:
                self._behind[k] = s
            if rel <= 0 or k not in self._behind or not maybe_same_lane(pos, o):  # (on the other lane it can have driven past us)
                out.append(o)
        return out

    def output(self, ctx: Context) -> int:
        ctx.others = self._not_past(ctx)
        self._brake_now = False
        value = super().output(ctx)
        # steadier throttle: at most RATE_STEP notches per planning step, up or down, except where the plan must brake
        # for a corner (and the stop rule or an off track: `_instant`), which stay immediate
        last = self._last_out
        mm = moving(1, self.min_move, rising=True)  # the lowest throttle that drives
        value = self._breakaway_kick(ctx, value, mm)
        if last is not None and not self._instant and value > last:  # a hand squeezes the trigger, and lets go at once
            step = max(1, math.ceil(self.rate_step * (ctx.now - self._last_t) / PLAN_DT - 1e-9))
            limited = int(min(last + step, value))
            # the rate limit never parks the throttle in 1..min_move-1: on the way up it starts at the lowest
            # throttle that moves the car, on the way down it ends at 0
            value = moving(limited, self.min_move, rising=value > last) if limited != value else value
        self._last_out, self._last_t = value, ctx.now
        self._sent.append((ctx.now, float(value)))  # what really goes out (ramp, rounding, cap)
        while len(self._sent) > 2 and self._sent[1][0] < ctx.now - 2.0:
            self._sent.pop(0)
        return value

    def _stands(self, now: float) -> bool:
        """It has pushed for longer than a start takes, and is told standing."""
        return self._kick_t is not None and now - self._kick_t > ROLL_S

    def _breakaway_kick(self, ctx: Context, value: int, mm: int) -> int:
        """A standing car needs more throttle to break away than to keep rolling (static friction): min_move keeps
        a rolling car going but may not start a standing one (live 2026-12-21: the Ferrari sat at 5 until pushed).
        While the car wants to drive and does not move, squeeze on like a hand: one notch every KICK_STEP_S after
        KICK_WAIT_S, up to KICK_MAX. The throttle that got it rolling is remembered (this car's breakaway) and is
        where the next start begins."""
        pos = ctx.pos if isinstance(ctx.pos, dict) else None
        v = pos.get("v") if pos else None
        brk = getattr(self, "_breakaway", None) or mm
        if self._blind_t is not None and value:  # nobody sees it stand: at once what gets it rolling, no ramp
            return max(value, min(brk, math.floor(self.cap)))
        if v is None or self._instant or value < mm or pos.get("off"):  # (0 is an order: a wreck ahead, a cap of 0)
            if v is None or self._instant or pos.get("off") or v >= START_V or ctx.now - self._push_t > ROLL_S:
                self._kick_t, self._stuck = None, False
            return value
        if v >= START_V:
            if self._sheet is None and getattr(self, "_kick_t", None) is not None and self._last_out and self._last_out > mm:
                # it moved: the throttle that broke it away (a running mean, never under min_move)
                self._breakaway = max(mm, round(0.5 * brk + 0.5 * self._last_out))
            self._kick_t, self._stuck = None, False
            return value
        if getattr(self, "_kick_t", None) is None:
            self._kick_t = ctx.now
        self._push_t = ctx.now
        waited, stuck_s = ctx.now - self._kick_t, ctx.safety.stuck_s
        self._stuck = self._stuck or waited > stuck_s > 0 and not ctx.in_pit  # (in the pits it is the brain that has it stand)
        if self._stuck:
            self.why = "pilot.why.stalled_switch"
            if waited > stuck_s:
                self._kick_t = self._kick_t if waited < stuck_s + REST_S else None
                return 0
        extra = 0 if waited < KICK_WAIT_S else 1 + int((waited - KICK_WAIT_S) / KICK_STEP_S)
        cap = max(mm, min(KICK_MAX, math.floor(self.cap * self.level)))
        return int(max(value, min(cap, brk + extra)))

    def _sent_at(self, t: float) -> float:
        """Throttle that was being sent at time `t` (0 before the history)."""
        value = 0.0
        for ts, u in self._sent:
            if ts <= t:
                value = u
            else:
                break
        return value

    # ------------------------------------------------------------ tables

    def _prepare(self, geo: dict[str, Any]) -> None:
        key = self._key
        super()._prepare(geo)
        if self._key == key and hasattr(self, "_kd"):
            return
        n, ds = geo["n"], geo["ds"]
        pad = round(0.12 / ds)
        self._near_np = np.array(self._near, dtype=np.int64)
        self._kd, self._dn, self._nid, self._kn, self._kj, self._rf_key = [], [], [], [], [], None
        around = sorted(range(-pad, pad + 1), key=abs)
        ncorner = len(self._spans)
        felt = [1.0] * n
        for r in self._spans if self._car is not None else ():
            if abs(sum(geo["kappa"][i % n] for i in r)) * ds < SHIFT_RAD:
                for i in r:
                    felt[i % n] = SHIFT_SHARE
        for lane in (0, 1):
            ak = [abs(k) * share for k, share in zip(geo["lanes"][lane], felt)]
            kj = np.array([max(((i + d) % n for d in around), key=ak.__getitem__) for i in range(n)])  # the tightest place around
            kd = np.array(ak)[kj]
            self._kd.append(kd)
            self._kj.append(kj)
            kmax = np.zeros(max(ncorner, 1))
            for c in range(ncorner):
                sel = self._near_np == c
                kmax[c] = kd[sel].max() if sel.any() else 0.0
            self._kn.append(kmax)
            dn, nid = np.zeros(n), np.full(n, -1, dtype=np.int64)
            dist, nxt = 0.0, -1
            for t in range(2 * n - 1, -1, -1):  # backwards, twice: the lap is periodic
                j = t % n
                c = self._near[j]
                if c >= 0 and self._near[j - 1] != c:  # a corner starts here
                    nxt, dist = c, 0.0
                else:
                    dist += ds
                dn[j], nid[j] = dist, nxt
            self._dn.append(dn)
            self._nid.append(nid)
        self._grip_key = None

    def _chg_limit(self, lane: int, k: int) -> float:
        return super()._chg_limit(lane, k) * (1.0 if self._car is None else SHIFT_SHARE ** -0.5)

    def _speeds(self, geo: dict[str, Any], lane: int) -> list[float]:
        """Reference speed of the grip learning (not a target the car is driven to): a corner
        teaches (+3 %) when the car kept at least 90 % of it. The planner stays under its own
        limit, so the reference is a share of that limit, otherwise a cautious plan never learns."""
        n = geo["n"]
        scale: list[float | None] = [None] * n
        for c, r in enumerate(self._spans):
            f = self._lim((lane, c))
            for i in r:
                scale[i % n] = f if scale[i % n] is None else min(scale[i % n], f)
        top = self._vm * max(0.0, min(15.0, self.cap)) / 15
        return [min(top, LEARN_SHARE * (1.0 if scale[i] is None else scale[i]) * self._raw[lane][i])
                for i in range(n)]

    def _grip(self, lane: int) -> np.ndarray:
        """Grip (m/s^2) per corner for `lane`: the start value times the learned factor squared."""
        key = (lane, tuple(sorted(self._f.items())), tuple(sorted(self._conf.items())), self._gf,
               self._a, self.level, id(self._near_np))
        if key != self._grip_key:
            self._grip_key = key
            ncorner = len(self._spans)
            self._grip_c = np.array([self._a * (self.level * self._eff((lane, c))) ** 2 for c in range(ncorner)]
                                    + [NO_GRIP_LIMIT])  # index -1 = straight
        return self._grip_c

    # ------------------------------------------------------------ estimation

    def _estimate(self, v: float, t: float, off: bool) -> None:
        last, self._meas = self._meas, (t, v)
        dt = t - last[0] if last is not None else 0.0
        if off or not 0.01 <= dt <= 0.5:
            self._win = None
            return
        v0 = last[1]
        mid = t - dt / 2
        if self._sheet is not None:
            self._check_motor(v, t, self._sent_at(mid - self._lat), dt)
            return
        for d in LATENCIES:  # which delay explains the measured speed best
            pred = self._model_g(v0, self._sent_at(mid - d), dt, self.gain)
            self._lat_score[d] = FORGET * self._lat_score[d] + (v - pred) ** 2
        best = min(LATENCIES, key=self._lat_score.__getitem__)
        if self._lat_score[best] < 0.9 * self._lat_score[self._lat]:
            self._lat = best
        self.latency_est = self._lat
        u = self._sent_at(mid - self._lat)
        k, c, ta, tc, b0, b1, _drag = self._motor_now()
        if self._car is not None and u < self.min_move and v0 > 0.5 and v > 0.1:
            # a lift on a real car: how hard it really brakes (b0, the part that does not depend on the speed)
            seen = (v0 - v) / dt - b1 * (v0 + v) / 2
            # fast: a changed brake level (not always known) shows within three or four lifts
            self._car["b0"] = max(0.3, min(8.0, self._car["b0"] + B0_RATE * (seen - self._car["b0"])))
        if u >= max(3.0, self.min_move) and (self._car is None or min(v0, v) > 0.4):
            # enough excitation: top-speed gain, least squares with forgetting. The speed after dt is linear in the
            # gain: v = A + gain x. Not from a real car that stands or barely rolls (it has not broken away, or it has
            # just left the track and its position stands still): that taught "no speed for this throttle", so more
            # throttle everywhere, so more offs.
            a0 = self._model_k(v0, u, dt, 0.0)
            x, y = self._model_k(v0, u, dt, 1.0) - a0, v - a0
            self._sxy = FORGET * self._sxy + x * y
            self._sxx = FORGET * self._sxx + x * x
            self.gain = max(0.5, min(1.6, (self._sxy + 0.3) / (self._sxx + 0.3)))

    def _model_g(self, v: float, u: float, dt: float, g: float) -> float:
        return float(self._dyn(np.float64(v), np.float64(u), 0.0, dt, g))

    def _model_k(self, v: float, u: float, dt: float, g: float) -> float:
        """As _model_g, in the curve the car is in (its drag), with the regime (speeding up / coasting) of the gain in use."""
        kap = float(self._kd[self._at[0]][self._at[1]]) if self._at is not None and self._car is not None else 0.0
        k, c, ta, tc, _b0, _b1, drag = self._motor_now()
        tau = ta if self.gain * (k * u + c) > v else tc
        rate = 1.0 / tau + drag * kap
        eq = g * (k * u + c) / tau / rate
        return eq + (v - eq) * math.exp(-rate * dt)

    def _motor_now(self) -> tuple[float, float, float, float, float, float, float]:
        """(k, c, tau_acc, tau_coast, b0, b1, drag): the measured car's (`_car`), else the first-order motor of the
        parameters (the virtual CU's: speed to v_max u / 15, braking to 0 in tau_brake)."""
        m = self._car
        if m is None:
            return self._vm / 15, 0.0, self.tau_acc, self._tb, 0.0, 1.0 / self._tb, 0.0
        return m["k"], m["c"], m["tau_acc"], m["tau_coast"], m["b0"], m["b1"], m["drag"]

    def _dyn(self, v, u, kappa, dt: float, g: float | None = None):
        """Speed after `dt` at throttle `u` from speed `v` in a curve of curvature `kappa` (arrays or numbers)."""
        k, c, ta, tc, b0, b1, drag = self._motor_now()
        g = self.gain if g is None else g
        drive = u >= self.min_move
        target = g * (k * u + c)
        tau = np.where(target > v, ta, tc)
        rate = np.where(drive, 1.0 / tau, b1) + drag * kappa
        eq = np.where(drive, target / tau, -b0) / rate
        vn = np.maximum(eq + (v - eq) * np.exp(-rate * dt), 0.0)
        brk = getattr(self, "_breakaway", None)
        if brk:  # a standing car does not start under its breakaway throttle (learnt, so never taken for more than what
            # may be sent: with a cap under it no plan could start the car, and the bot stood for ever)
            vn = np.where((v < 0.03) & (u < min(brk, math.floor(self.cap * self.level))), 0.0, vn)
        return vn

    def _braked(self, v, d):
        """Speed left after braking (a full lift) over `d` metres from `v`, at BRAKE_REACH of what the motor gives."""
        _k, _c, _ta, _tc, b0, b1, _drag = self._motor_now()
        if b0 <= 0:  # first order: the speed falls linearly with the distance
            return np.maximum(v - BRAKE_REACH * d * b1, 0.0)
        return np.sqrt(np.maximum(v * v - 2 * BRAKE_REACH * (b0 + 0.6 * b1 * v) * d, 0.0))

    # ------------------------------------------------------------ driving

    def _drive(self, ctx: Context) -> float | None:
        pos, geometry = ctx.pos, ctx.geometry
        if not pos or not geometry or pos.get("age_ms", 0) > POS_MAX_AGE_MS:
            self._drop()
            return None
        src = (geometry.get("points"), geometry.get("length_m"))
        if self._src is None or src[0] is not self._src[0] or src[1] != self._src[1]:
            self._src, self._geo, self._key = src, curvature(geometry), None
        geo = self._geo
        s = pos.get("s")
        if (geo is None or isinstance(s, bool) or not isinstance(s, (int, float))
                or not math.isfinite(s) or not 0 <= s <= 1):
            self._drop()
            return None
        self._blind_t, self._placed = None, True
        self._settings(ctx)
        self._prepare(geo)
        self._prepare_switches(geometry, geo["n"])
        self._prepare_room(geometry, geo["n"])
        if self._motor is not None:
            self._apply_motor()
        n, ds = geo["n"], geo["ds"]
        lane = 1 if pos.get("lane") == 1 else 0
        fi = ((s + geo["finish"]) % 1.0) * n
        t_meas = ctx.now - pos.get("age_ms", 0) / 1000
        v = self._speed(pos, fi * ds, t_meas, geo["length"])
        off = bool(pos.get("off"))
        self._new_corner_offset(ctx, int(fi) % n, ds)
        lead = self._leader(ctx, geo, lane, s)
        # held back: a slower leader close ahead (in the lane, or in a single-file zone): not a verdict on the corner
        self._following = lead is not None and lead[0] < FOLLOW_HELD_M and lead[1] <= v + 0.3
        lost = self._is_lost(pos)
        self._lane_known = pos.get("lane_known") is not False
        self._observe(geo, lane, int(fi) % n, v, off, ctx.now)  # grip learning (corner profile)
        self._estimate(v, t_meas, off or lost)  # (a lost car's speed is as doubtful as its place)
        if off:
            self._mu = None
            self._instant = True  # an off-track car is stopped at once, never eased
            return 0.0
        if lost:
            self._mu = self._keep = None
            if lead is not None and v > lead[1] and lead[0] < CAR_M + lead[3] + FOLLOW_S * (v - lead[1]) and _conf(pos.get("conf")) >= OTHER_CONF:
                return 0.0  # closing on a car, from a place that is doubtful but told
            return self._creep(v, self._last_out or 0)
        # the measurement is `age_ms` old: plan from where the car is now, at the speed it has now. Braking at 5 m/s² it lost
        # 0.2 m/s since: planned from the speed told, it went back on the throttle late and fell to 0.7 m/s in every turn
        # ... and, as far as that place is not sure, a little further: a corner met early costs time, met late the car
        dt, v_then = ctx.now - t_meas, v
        v = float(self._dyn(np.float64(v), self._sent_at(ctx.now - dt / 2 - self._lat), float(self._kd[lane][int(fi) % n]), dt))
        s_now = fi * ds + (v_then + v) / 2 * dt + self._bo
        self.risk_now = self.risk if self.risk != "auto" else self._auto_risk(ctx, geo, lane, s)
        self._track_pace(ctx, geo)
        u = self._plan(geo, lane, s_now, v, ctx.now, lead, self._wrecks(ctx, geo, lane),
                       unsure=POS_AHEAD * pos_sigma(pos.get("conf")), lanes=(lane,) if self._lane_known else (0, 1))
        if u == 0 and self.cut_care and self._sheet is not None and v >= START_V and not any(
                isinstance(o.get("s"), (int, float)) and ((o["s"] - s) % 1.0) * geo["length"] < CUT_GAP_M for o in ctx.others):
            to, then, h = s_now, v, self._lat / 3
            for i in range(3):  # where the car is when this order reaches it, and its speed: what was sent before is still on its way
                after = float(self._dyn(np.float64(then), self._sent_at(ctx.now - self._lat + (i + 0.5) * h), float(self._kd[lane][int(fi) % n]), h))
                to, then = to + (then + after) / 2 * h, after
            if then < CUT_V and any((to - c * geo["length"]) % geo["length"] < CUT_END_M for c in geometry.get("changers") or ()):
                return float(min(moving(1, self.min_move, rising=True), math.floor(self.cap * self.level)))
        return u

    def _creep(self, v: float, last: float) -> float:
        """The lowest throttle takes it to 0.8 m/s in a turn, where 1.2 holds everywhere: lost, the bots of 2026-12-22 and 23
        drove 0.2 m/s and more under that speed two thirds of the time. Its speed is told well even then (0.2 m/s off, median 0)."""
        u = super()._creep(v, last)
        more = min(self.creep_more, round((self._safe() - v) / self._sheet["k"])) if u and self._sheet is not None else 0
        return min(u + max(0, more), max(u, math.floor(self.cap * self.level)))

    def _blind(self, ctx: Context, base: float) -> float:
        """A car with a sensor is found within a few metres of driving. Until then it goes no faster than it takes to roll:
        at the lap pace, 4 of the 7 real starts away from the line left the track within 3 s. Past the line and still no place, or
        no place any more, its tracking is off or mute: it stops, and says so. A place, a new session or an E-STOP starts it
        again, and so does the place of another car: the tracking is back, it has to roll to be found."""
        value = super()._blind(ctx, base)
        if self._sheet is None or not self.blind_stop:
            return value
        self._blind_t = ctx.now if self._blind_t is None else self._blind_t
        blind = ctx.now - self._blind_t
        if self._placed and not ctx.others and blind > BLIND_S or ctx.since_cross_s is not None and BLIND_S < ctx.since_cross_s < blind:
            self.why = "pilot.why.no_tracking"
            return 0.0
        if blind > BLIND_TELL_S:
            self.why = "pilot.why.no_place"
        return min(value, max(self._breakaway, MIN_MOVE))

    def _wrecks(self, ctx: Context, geo: dict[str, Any], lane: int) -> list[tuple[float, float, float]]:
        """Slow zones (start m, length m, speed m/s) around the cars that went off. Where it lies (`blocks`) known:
        in our lane, the stop rule; in the other lane or off the road, pass it slowly. Not known (the real
        track): an accident zone where it left the track, slow in both lanes (and the stop rule in its lane)."""
        out, length, ds = [], geo["length"], geo["ds"]
        env = self._envelope(lane, ds)
        for o in ctx.others:
            # it stands about there, or it does not; one that went off is passed slowly on either lane: a hand may be reaching for it
            doubt = o.get("doubt") and (o.get("off") or maybe_same_lane(ctx.pos, o) or _in_zones(self._zones(ctx), o["s"]))
            if not doubt and (not o.get("off") or not isinstance(o.get("s"), (int, float)) or _conf(o.get("conf")) < OTHER_CONF):
                continue  # not off, or nobody knows where it is any more (picked up, moved)
            blocks = o.get("blocks")
            kind = "unknown" if not isinstance(blocks, list) else "beside" if blocks else "out"
            if kind != "unknown" and lane in blocks:
                continue
            at, m = ((o["s"] + geo["finish"]) % 1.0) * length, WRECK_M[kind]
            end = m if doubt else WRECK_END_M
            span = [int(((at + d) % length) / ds) % geo["n"] for d in np.arange(-m, end, ds)]
            slowest = float(self._dyn(np.float64(1.0), moving(1, self.min_move, rising=True), float(self._kd[lane][span].max()), 5.0))
            out.append(((at - m) % length, m + end, slowest if doubt else max(WRECK_SHARE[kind] * float(env[span].min()), slowest)))
        return out

    def _prepare_room(self, geometry: dict[str, Any], n: int) -> None:
        """Per lane and track sample, how much margin the road gives on the outside of the slot, as a factor on
        the deslot ratio: sqrt(room / reference room) clamped to ROOM_LIMITS (1 without `room` in the geometry,
        i.e. a plain road with one border, what the grip is calibrated for). Read where the curvature is read (`_kj`):
        the edges of a corner (its padding) lie on the straight, which has no border. With the corner's curvature and
        the straight's room, the planner saw 1.2 to 1.5 m/s at the entry of corners it took at 1.7 (until 2026-12-22).
        1 for a real car: more grip with more room is the virtual CU's rule, nobody measured it on a track, and what a
        corner holds in each lane is learnt there."""
        room = geometry.get("room") if self._car is None else None
        key = (id(room), n)
        if getattr(self, "_rf_key", None) == key:
            return
        self._rf_key = key
        ref = float(geometry.get("room_ref_mm") or 159.5)
        self._rf = []
        for lane in (0, 1):
            pts = sorted((float(u), float(r)) for u, r, *_ in room[lane]) if room and len(room) == 2 and room[lane] else []
            if not pts:
                self._rf.append(np.ones(n))
                continue
            us = np.array([p[0] for p in pts])
            rooms = np.array([p[1] for p in pts])
            idx = (np.searchsorted(us, np.arange(n) / n, side="right") - 1) % len(pts)  # hold until the next point
            self._rf.append(np.clip(np.sqrt(rooms[idx] / ref), *ROOM_LIMITS)[self._kj[lane]])

    def _leader(self, ctx: Context, geo: dict[str, Any], lane: int, s: float) -> tuple[float, float] | None:
        """(gap m, speed m/s, slot, margin m) of the nearest car ahead in our lane within FOLLOW_RANGE_M, else None.
        The margin is small behind a car that drives well (not off for TRUST_S), larger right after its off track.
        A car whose speed is unknown counts as stopped."""
        best = None
        mine = _conf((ctx.pos or {}).get("conf"))
        zones = self._zones(ctx)
        single = bool(zones) and (_in_zones(zones, s)
                                  or any((a - s) % 1.0 <= ZONE_LOOK_M / geo["length"] for a, _b in zones))
        for o in ctx.others:
            if o.get("off") or not isinstance(o.get("s"), (int, float)):
                continue
            if not maybe_same_lane(ctx.pos, o) and not (single and _in_zones(zones, o["s"])):
                continue  # our own lane only; in or before a single-file zone, a car in the zone in either lane
            if o.get("age_ms", 0) > POS_MAX_AGE_MS or _conf(o.get("conf")) < OTHER_CONF:
                continue  # a stale or doubtful position must not create a phantom car ahead
            gap = ((o["s"] - s) % 1.0) * geo["length"]  # strictly ahead along the track: never symmetric
            if gap == 0.0 and o.get("slot", 0) < ctx.slot:
                gap = 1e-6  # an exact tie: the lower slot is ahead, so two cars never wait for each other
            if 0 < gap <= FOLLOW_RANGE_M and (best is None or gap < best[0]):
                v = o.get("v")
                trust = min(1.0, (ctx.now - self._off_t.get(o.get("slot", 0), -1e9)) / TRUST_S)
                cut = TRUST_CUT if self._car is None else self.follow_trust
                best = (gap, float(v) if isinstance(v, (int, float)) and v == v else 0.0, o.get("slot", 0),
                        FOLLOW_M * (1 - cut * trust) + UNSURE_M * ((1 - _conf(o.get("conf"))) + (1 - mine)))
        return best

    def _envelope(self, lane: int, ds: float) -> np.ndarray:
        """Reference speed (m/s) per track sample: the corner limits of our own profile (grip learned so
        far), pulled forward by a braking-limited envelope (a car brakes before a corner, not in it).
        What a car of our pace would do there; the leader's is this times its pace ratio."""
        grip = self._grip(lane)
        top = self.gain * self._vm * max(0.0, min(15.0, self.cap)) / 15
        key = (lane, id(self._near_np), grip.tobytes(), round(top, 3), round(self._tb, 3))
        if self._env_cache is not None and self._env_cache[0] == key:
            return self._env_cache[1]
        kd, near, n = self._kd[lane], self._near_np, len(self._near_np)
        lim = np.where(near >= 0, np.sqrt(grip[near] / np.maximum(kd, 1e-9)), top)
        lim = np.minimum(lim, top)
        a = LEADER_BRAKE * self._vm / self._tb
        env = lim.copy()
        for _ in range(2):  # twice round: the lap is periodic
            for j in range(2 * n - 1, -1, -1):
                i = j % n
                env[i] = min(env[i], math.sqrt(env[(i + 1) % n] ** 2 + 2 * a * ds))
        self._env_cache = (key, env)
        return env

    def _track_pace(self, ctx: Context, geo: dict[str, Any]) -> None:
        """EWMA, per other car, of its speed against our reference speed where it is."""
        n = geo["n"]
        for o in ctx.others:
            v, s = o.get("v"), o.get("s")
            if o.get("off"):
                self._off_t[o.get("slot", 0)] = ctx.now
            if o.get("off") or not isinstance(v, (int, float)) or not isinstance(s, (int, float)) or v != v:
                continue
            ref = float(self._envelope(1 if o.get("lane") == 1 else 0, geo["ds"])[int(((s + geo["finish"]) % 1.0) * n) % n])
            ratio = max(0.0, min(1.3, v / max(ref, 0.3)))
            key = o.get("slot", 0)
            if v < STOPPED_MS or key not in self._pace:  # a stopped car stays stopped: no smoothing
                self._pace[key] = ratio
            else:
                self._pace[key] = (1 - PACE_ALPHA) * self._pace[key] + PACE_ALPHA * ratio

    def _leader_track(self, lead: tuple, lane: int, geo: dict[str, Any], s0: float, H: int):
        """The leader's predicted (path position, speed) at each planning step: its speed relaxes towards
        pace x reference envelope at the place it will be at, with our acceleration and braking constants."""
        n, ds, length = geo["n"], geo["ds"], geo["length"]
        env = self._envelope(lane, ds)
        ratio = self._pace.get(lead[2], 1.0)
        pos, v = s0 + lead[0], lead[1]
        ea, eb = math.exp(-PLAN_DT / self.tau_acc), math.exp(-PLAN_DT / self._tb)
        ps, vs = np.empty(H), np.empty(H)
        for h in range(H):
            target = ratio * float(env[int((pos % length) / ds) % n])
            v = target + (v - target) * (ea if target >= v else eb)
            pos += v * PLAN_DT
            ps[h], vs[h] = pos, v
        return ps, vs

    @staticmethod
    def _zones(ctx: Context) -> list[tuple[float, float]]:
        """The single-file zones of the geometry as (from, to) fractions in the positions' frame (from the
        finish line)."""
        geo = ctx.geometry or {}
        fin = geo.get("finish") or 0.0
        out = []
        for z in geo.get("single_file") or ():
            if len(z) == 2 and all(isinstance(v, (int, float)) for v in z):
                out.append(((z[0] - fin) % 1.0, (z[1] - fin) % 1.0))
        return out

    def _overtake_possible(self, ctx: Context, geo: dict[str, Any], lane: int, s: float) -> bool:
        """A lane change can really pass: a changer within REACH_M ahead and the other lane free there
        (no car within CLEAR_M of it), or the brain wants a lane change (`lane_wish`)."""
        if self.lane_wish:
            return True
        fin = geo.get("finish", 0.0)
        raw = (ctx.geometry or {}).get("changers") or []
        for c in raw:
            if not isinstance(c, (int, float)):
                continue
            d = ((c - fin - s) % 1.0) * geo["length"]
            if 0 < d <= REACH_M:
                return not any(
                    o.get("lane", 0) != lane and not o.get("off") and isinstance(o.get("s"), (int, float))
                    and abs((o["s"] - (c - fin) + 0.5) % 1.0 - 0.5) * geo["length"] <= CLEAR_M
                    for o in ctx.others)
        return False

    def _auto_risk(self, ctx: Context, geo: dict[str, Any], lane: int, s: float) -> float:
        """Boldness 0..1 from what the bot knows: surer corners = bolder; a car close ahead in our lane
        and a way past it = bolder (blocked with no way past: unchanged, it just follows); leading with nobody close behind = more careful; right after an off track = much more careful."""
        n = len(self._spans)
        confs = [self._conf.get((lane, c), CONF0) for c in range(n)]
        risk = 0.2 + 0.5 * (sum(confs) / len(confs) if confs else CONF0)
        gaps = [(((o["s"] - s) % 1.0) * geo["length"]) for o in ctx.others
                if o.get("lane", 0) == lane and not o.get("off") and isinstance(o.get("s"), (int, float))]
        if any(g < CLOSE_M for g in gaps):
            # blocked: bolder when an overtake is possible; else just follow (the safe gap does it): calming
            # down would slow our own corners below the leader's and the cars behind would pile up
            if self._overtake_possible(ctx, geo, lane, s):
                risk += 0.2
        elif ctx.position == 1 and ctx.others and all(geo["length"] - g > COMFORT_M for g in gaps):
            risk -= 0.15
        if self._crash_t is not None:
            risk -= CRASH_RISK_CUT * max(0.0, 1 - (ctx.now - self._crash_t) / CRASH_RELAX_S)
        return max(0.0, min(1.0, risk))

    def _plan(self, geo: dict[str, Any], lane: int, s0: float, v0: float, now: float,
              lead: tuple | None = None, slow: list | tuple = (), unsure: float = 0.0,
              lanes: tuple[int, ...] | None = None) -> float:
        """`lanes`: the lanes the car may be on (both when nobody knows): a plan counts for its worse one too, so it holds on
        the tighter lane of every corner. `unsure`: metres the car may be ahead of or behind `s0` (its position's spread). Then every plan is scored
        from both ends and counts for its worse: it brakes for a corner where that corner may already begin, and
        only goes back on the throttle where it may well be over; on a straight it simply keeps going."""
        n, ds, length = geo["n"], geo["ds"], geo["length"]
        j0 = int((s0 % length) / ds) % n  # where we are: is a corner close enough that we must brake for it?
        lanes = lanes or (lane,)
        self._brake_now = False
        for ln in lanes:
            nc0, kd0 = self._nid[ln][j0], self._kd[ln][j0]
            grip0 = self._grip(ln)
            if self._near_np[j0] >= 0:
                self._brake_now |= bool(v0 * v0 * kd0 / grip0[self._near_np[j0]] > BRAKE_NOW)
            elif nc0 >= 0:
                ve0 = float(self._braked(v0, self._dn[ln][j0]))
                self._brake_now |= bool(ve0 * ve0 * self._kn[ln][nc0] / grip0[nc0] > BRAKE_NOW)
        cap = max(0, min(15, math.floor(self.cap * self.level)))
        H, S, E = max(2, round(self.horizon_s / PLAN_DT)), self.samples, self.elite
        mm = math.ceil(self.min_move - 1e-9)
        if self._mu is None or len(self._mu) != H:
            self._mu = np.full(H, min(cap, 6.0))
        elif self._t_plan is not None:  # receding horizon: shift by the time that passed
            k = max(0, min(H - 1, round((now - self._t_plan) / PLAN_DT)))
            if k:
                self._mu = np.concatenate([self._mu[k:], np.repeat(self._mu[-1:], k)])
                if self._keep is not None and len(self._keep) == H:
                    self._keep = np.concatenate([self._keep[k:], np.repeat(self._keep[-1:], k)])
        self._t_plan = now
        # throttles already sent but not applied yet (the delay), then the plan
        lat_steps = self._lat / PLAN_DT
        h_idx = np.arange(H)
        t_apply = now + h_idx * PLAN_DT - self._lat
        sent = np.array([self._sent_at(t) for t in t_apply])
        plan_idx = np.floor(h_idx - lat_steps + 1e-9).astype(int)
        from_plan = plan_idx >= 0
        near = self._near_np
        # a lower bound next to the corners' upper ones: the speed carried over a switch piece (its dead spot stops a
        # crawling car for good). Braking hard before it is fine; arriving, or being, slower than that is not. Not
        # behind a car we follow: stopping short of it comes first.
        sw = np.array(self._sw, dtype=bool) if self.switch_speed > 0 and lead is None else None
        pen = PEN_SAFE + (PEN_ATTACK - PEN_SAFE) * self.risk_now
        # a real car does not hold the speed a plan asks for to better than some 8 % (its motor model, its measured
        # speed): the grip ratio is that much less sure than on the virtual track
        sig = self.sigma if self._car is None else max(self.sigma, REAL_SIGMA)
        cz = self._chg_zone(lane)  # a lane change is armed: its changer is one more limit
        zones = [(cz[0], cz[1], cz[2] * self.level)] if cz is not None else []
        for z in zones + list(slow):
            if not self._brake_now:  # an armed changer's S bend, a wreck: braking for it is immediate too
                vz0 = float(self._braked(v0, (z[0] - s0) % length))
                self._brake_now = (vz0 / z[2]) ** 2 > BRAKE_NOW
        sd = np.full(H, 3.5)
        # alone on its road the plan is a hand on a trigger: each throttle held a moment, every move costs. Behind a
        # car it reacts as fast as it can (as before): not touching comes before driving nicely.
        free = lead is None
        starts = (s0 - unsure, s0 + unsure) if unsure > 0.1 and lead is None else (s0,)
        hold = (np.arange(H) // HOLD_STEPS) * HOLD_STEPS if free else np.arange(H)
        last_u = float(self._last_out or 0)
        smooth, move = (0.0, SHEET_MOVE_COST) if free and self._sheet is not None else (self.smooth, MOVE_COST if free else 0.0)
        shapes = None
        if free:
            # what a hand does, always among the candidates next to the random ones: one throttle held all the way, or a
            # throttle held a while and then a lift (to 0 or to the lowest that drives) held to the end
            lo = max(mm, 1)
            rows = [np.full(H, float(x)) for x in [0, *range(lo, cap + 1)]]
            for x in sorted({lo, min(cap, lo + 2), min(cap, 8), min(cap, 10), min(cap, 12), cap}):
                for k in (1, 2, 4, 6, 9, 12):
                    for y in (0.0, float(lo)):
                        if k < H and y < x:
                            rows.append(np.where(np.arange(H) < k, float(x), y))
            # ... or what a driver does before a corner: on it, a short hard brake (the motor shorted), then the
            # throttle that carries the car through
            for x in sorted({min(cap, 8), min(cap, 11), cap}):
                for k1 in (0, 1, 2, 4, 6, 9):
                    for k2 in (1, 2, 3, 4, 6):
                        if k1 + k2 < H:
                            i = np.arange(H)
                            rows.append(np.where(i < k1, float(x), np.where(i < k1 + k2, 0.0, float(lo))))
            for k in (1, 2, 4, 6):  # ... or a lift now, and back on the throttle after
                for x in sorted({lo, min(cap, 8), cap}):
                    rows.append(np.where(np.arange(H) < k, 0.0, float(x)))
            if self._keep is not None and len(self._keep) == H:
                rows.append(self._keep)  # the plan in hand, last: kept unless another is clearly better (KEEP_M)
            shapes = np.array(rows)
        mu = self._mu
        lead_p, lead_v = self._leader_track(lead, lane, geo, s0, H) if lead is not None else (None, None)
        if lead is not None or slow:
            self._brake_now = True  # behind a car, by a wreck: lifting off is never delayed
        for _ in range(self.iters):
            U = np.clip(np.rint(mu + sd * self._rng.standard_normal((S, H))), 0, cap)
            U[0] = np.clip(np.rint(mu), 0, cap)
            U = U[:, hold]  # each throttle held HOLD_STEPS steps
            if shapes is not None:
                U = np.vstack([U, shapes])
            S = U.shape[0]
            if 1 < mm <= cap:  # only what can be sent: 0, or a throttle that moves the car
                U = np.where(U < mm / 2, 0.0, np.maximum(U, mm))
            applied = np.where(from_plan, U[:, np.clip(plan_idx, 0, H - 1)], sent)
            applied = np.where(applied >= self.min_move, applied, 0.0)  # under the threshold the motor does not drive
            worst = None
            for ln, s_h in ((ln, s_h) for ln in lanes for s_h in starts):  # where the car may be: a plan is worth its worst case
                kd, grip_c, rf = self._kd[ln], self._grip(ln), self._rf[ln]
                dn, nid, kn = self._dn[ln], self._nid[ln], self._kn[ln]
                if sw is not None:
                    carry = sw * np.minimum(self.switch_speed + self._sw_more, SWITCH_SHARE * np.sqrt(grip_c[near] * rf / np.maximum(kd, 1e-9)))
                s = np.full(S, s_h)
                v = np.full(S, max(0.0, v0))
                seg, prev, cost = np.zeros(S), np.full(S, -2), np.zeros(S)
                j = np.full(S, int((s_h % length) / ds) % n)
                segz = np.zeros((len(zones), S))
                over = np.zeros(S)  # most m/s over the passing speed of a wreck
                overc = np.zeros(S)  # time over a corner's or a zone's limit, weighted by how far over (v^2 ratio - 1)
                viol = np.zeros(S)  # deepest intrusion into the safe gap behind the leader (m)
                under = np.zeros(S)  # m/s under the speed to carry over a switch piece, summed over the steps on one
                for h in range(H):
                    vn = self._dyn(v, applied[:, h], kd[j], PLAN_DT)
                    s = s + (v + vn) / 2 * PLAN_DT
                    v = vn
                    j = np.floor((s % length) / ds).astype(int) % n
                    c = near[j]
                    r = np.where(c >= 0, v * v * kd[j] / grip_c[c] / rf[j], 0.0)
                    new = c != prev
                    cost += np.where(new & (prev >= 0), pen * _logistic((seg - 1) / sig), 0.0)
                    seg = np.where(new, r, np.maximum(seg, r))
                    overc += np.maximum(r - 1.0, 0.0)
                    if sw is not None:
                        under += np.maximum(carry[j] - v, 0.0)
                    prev = c
                    for k, z in enumerate(zones):
                        inz = ((s % length) - z[0]) % length <= z[1]
                        segz[k] = np.maximum(segz[k], np.where(inz, (v / z[2]) ** 2, 0.0))
                        overc += np.where(inz, np.maximum((v / z[2]) ** 2 - 1.0, 0.0), 0.0)
                    for z in slow:
                        inz = ((s % length) - z[0]) % length <= z[1]
                        over = np.maximum(over, np.where(inz, v - z[2], 0.0))
                    if lead_p is not None:  # at every step: a car length + margin + 0.15 s x closing speed behind it
                        gap = lead_p[h] - (s - s_h + s0)
                        viol = np.maximum(viol, CAR_M + lead[3] + FOLLOW_S * np.maximum(v - lead_v[h], 0.0) - gap)
                cost += np.where(prev >= 0, pen * _logistic((seg - 1) / sig), 0.0)
                cost += OVER_PEN * PLAN_DT * overc + SWITCH_PEN * PLAN_DT * under
                j = np.floor((s % length) / ds).astype(int) % n  # can the next corner still be made?
                nc = nid[j]
                ve = self._braked(v, dn[j])
                ratio = np.where(nc >= 0, ve * ve * kn[np.maximum(nc, 0)] / grip_c[np.maximum(nc, 0)], 0.0)
                cost += _risk(pen, ratio, sig)
                for k, z in enumerate(zones):
                    dz = (z[0] - s % length) % length
                    vz = self._braked(v, dz)
                    cost += _risk(pen, np.maximum(segz[k], (vz / z[2]) ** 2), sig)
                cost += FOLLOW_PEN * np.maximum(viol, 0.0) + WRECK_PEN * over
                if v0 < CRAWL_V and free and not slow:  # stopping short of a corner does not avoid it: drive on
                    cost += STAND_PEN * np.maximum(1.0 - v / CRAWL_V, 0.0)
                cost += -(s - s_h)
                worst = cost if worst is None else np.maximum(worst, cost)
            cost = worst
            dU = np.abs(np.concatenate([(U[:, :1] - last_u), np.diff(U, axis=1)], axis=1))
            cost += smooth * dU[:, 0 if free else 1:].sum(axis=1) + move * (dU > 0).sum(axis=1)
            elite = U[np.argpartition(cost, E)[:E]]
            best = U[int(np.argmin(cost))]
            if free and self._keep is not None and len(self._keep) == H and cost[-1] <= cost.min() + KEEP_M:
                best = U[-1]  # a driver carries out what he decided: no new plan for a few centimetres
            self._last_plan = (best, cost, U)  # for tools and tests: the plan chosen, every candidate and its cost
            mu, sd = elite.mean(axis=0), elite.std(axis=0) + 0.7
        self._mu = mu
        self._keep = best.copy() if free else None
        # the elites' median: their mean is pulled up by the 0 floor when following, and falls into 1..min_move-1
        # (a throttle that does not exist) when half of them brake and half drive
        first = best[0] if free else np.median(elite[:, 0])  # free: the best plan's own first move (the median of
        # plans of different shapes is the move of none of them)
        if v0 < START_V and first < mm and cap >= mm and best.max() >= mm:
            # a standing car the plan wants to drive "a bit later" goes now: "wait one step, then go" costs about the
            # same as "go", so a receding horizon re-picks it at every decision and the car never starts (live
            # 2026-12-21: parked at 0 after every stop). Stop rules (wreck, off, a car ahead) never reach here.
            first = mm
        return float(np.clip(np.rint(first), 0, cap))


# the race brain's pilot registry loads this module (brain.load_pilot("mpc")): Pilot is defined
# before the registry is built, so this import is safe
from .brain import Pilot  # noqa: E402

PILOT = Pilot(MPCProfile, "Predictive (MPC)", "pilot.mpc.label", (  # risk: own control in the AI panel
    {"key": "a_lat", "label_key": "profile.a_lat", "min": 1, "max": 40},
    {"key": "cap", "label_key": "profile.cap", "min": 0, "max": 15},
    {"key": "target_ms", "label_key": "profile.fallback_time", "min": 1, "max": 120, "scale": 0.001}), needs=("positions", "map"))
