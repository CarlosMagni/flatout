"""Corner speed from the published positions and the track shape (profile kind "corners"): the learned
limits and confidences per corner, the crash speeds, the fair learning. Part of the bots extension; the
race brain's "mpc" pilot builds on it."""

from __future__ import annotations

import logging
import math
import time

from dataclasses import dataclass, field
from typing import Any

from racelab.bots.profiles import (  # noqa: F401  the core's profile interface and map helpers
    CON_EXPLAINS, CON_SHARE, Context, HIT_EXCUSE_S, HUMAN_BELOW, MIN_CONF, PAD_M, POS_MAX_AGE_MS, TargetLapProfile,
    _conf, blocked_by_stopped_car, curvature, moving, segment_corners,
)

logger = logging.getLogger(__name__)

V_MAX = 4.2  # m/s at throttle 15 (virtual CU; a real car: set `v_max`, a test pins the sim value)
BRAKE_PLAN = 0.8  # braking is planned at 80 % of what lifting off gives
HORIZON_S = 0.15  # the throttle is chosen to reach the target speed this far ahead
V_MIN = 0.3  # m/s, a target never asks the car to stall
F_MIN, F_MAX = 0.5, 1.2  # per-corner speed factor range; F_MAX is the default of the `f_max` parameter
# (1.2 = 1.44x the model's grip: raise it once a real car's grip is measured)
FALLBACK_HOLD_S = 1.0  # positions lost: for this long, never more throttle than the last driven value
F_UP, F_DOWN = 1.06, 0.92  # clean pass (at confidence CONF0) / off track (1.03 took 20 laps to find a real car's grip)
DRIVEN = 0.9  # a pass at this share of the target or more: a clean pass at the limit
CLEAN_TEACHES = 0.6  # a clean pass over this share of the target teaches too (the corner held at its speed)
# confidence per corner (0..1): the target is the learned limit minus a margin that shrinks as it grows
CONF0 = 0.5  # a corner not met yet
UNSURE = 0.06  # share of the limit taken off at confidence 0
CONF_UP = 0.2  # confidence regained by a clean pass (divided by 1 + earlier crashes there)
CONF_CRASH = 0.25  # confidence is multiplied by this after an off track
CONF_DRIFT = 0.03  # a pass slower than predicted
CRASH_CAP = 0.87  # the limit stays under this share of the lowest recorded crash speed (an off costs a marshal, and
# the speed it is known by is a noisy one: at 0.97 the bot came back to the edge and left again every few laps)
CRASH_PLAUSIBLE = 0.6  # a crash speed under this share of the corner's speed at factor 1 is not recorded
FLOOR_CUT_AFTER = 4  # offs at a plausible speed under the humans' speed, in one corner and lane, before the floor yields
FORGIVE_PASSES, FORGIVE = 40, 1.01  # that many clean passes in a row since the last off there: the crash speed x this
WEEK_S = 7 * 86400.0  # saved confidence halves every week
LEARNED_V = 2  # version of what is learnt and saved (see _apply_pending)
ARM_S = 10.0  # a lane change request that no changer answers is forgotten after this
SWITCH_HALF_M = 0.25  # a switch piece (narrowing, pit entry / exit) reaches this far around its point ...
CHANGER_M = 0.75  # ... and a lane changer this far after it: its point is the sensor, at the start of a piece of 0.69 m,
# the rails cross behind it. A car that stops there has no power, or shorts the track (live 2026-12-22)
SWITCH_MORE = 0.5  # m/s: the most that stalls on switches add to `switch_speed`
STALL_SHARE = 1.5  # an "off" on a switch at under this many times `switch_speed` is a stall on its dead spot, not a crash
# the car's measured physics (garage section "physics", the IMU add-on's schema 1), see grip_seed
SEED_SHARE = 0.85  # its accelerations are known to 15 %: the grip prior is their low end ...
SEED_SLACK = 1.15  # ... and the ceiling of the learning their high end
SEED_MIN_PASSES, SEED_MIN_OFFS = 50, 5  # fewer curve passes: no seed; fewer offs in curves: no crash figure
# not knowing where it is (its position's confidence under MIN_CONF: put back after an off, mostly), a car drives at this
# share of the speed its tightest corner holds until it is found (confidence over FOUND_CONF), and learns nothing. Live
# 2026-12-21: 20 of the bots' 44 offs came while lost, two to five times the rate per minute of a car that knew its place.
LOST_SHARE, FOUND_CONF = 0.9, 0.5
PROVEN_CONF = 0.8  # a reloaded corner this sure, never crashed at, keeps its limit over the measured ceiling


def grip_seed(sections: dict[str, Any] | None, a_lat: float = 10.0, f_max: float = F_MAX, by_hand: bool = True) -> tuple[float, float] | None:
    """(a_lat, ceiling of the corner factors) from a garage car's measured physics, or None (none, too few passes,
    or an accelerometer whose scale is off: `calibration.scale_ok` false).

    The prior is the grip the car holds when pushed: SEED_SHARE x the p95 of the grip held in its curve passes (the
    median is a typical pass, not a limit: the Ferrari's 6.1 m/s² against the 10 its bots drive well on), by hand (`by_hand`
    False: of the driver kind with the most passes), by the bots only where no hand has enough of them: a bot shows what its
    pilot asks for, not what the car holds. On 2026-12-26 the Audi's bots had come to more passes than its drivers: its prior
    would have gone from 8.4 to 6.7 at the next start, and with it every share its table reads up by 12 %. The ceiling is
    where it leaves the track: the median lateral acceleration just before its offs in curves, never under that p95 (held
    cleanly, so under the limit), times SEED_SLACK. A measurement known to 15 % only ever makes the pilot more careful than
    its settings (`a_lat`, `a_lat` x `f_max`²): a car measured with more grip starts from them and its learning finds the
    rest (the Ferrari's 10.4 m/s² raised to the prior gave 14 offs in 200 closed-loop laps against 1)."""
    data = ((sections or {}).get("physics") or {}).get("data") or {}
    if data.get("schema") != 1 or not (data.get("calibration") or {}).get("scale_ok"):
        return None
    kinds = [data.get(w) or {} for w in ("human", "bot")]
    d = max(kinds, key=lambda x: x.get("curve_passes") or 0)
    if by_hand and (kinds[0].get("curve_passes") or 0) >= SEED_MIN_PASSES:
        d = kinds[0]
    p95 = (d.get("grip_held_ms2") or {}).get("p95")
    if not isinstance(p95, (int, float)) or p95 <= 0 or (d.get("curve_passes") or 0) < SEED_MIN_PASSES:
        return None
    off = d.get("a_lat_before_off_ms2") or {}
    top = max(p95, off["value"]) if (off.get("n") or 0) >= SEED_MIN_OFFS and isinstance(off.get("value"), (int, float)) else p95
    a = min(a_lat, SEED_SHARE * p95)
    ceiling = min(SEED_SLACK * top, a_lat * min(f_max, 1.5) ** 2)
    return round(a, 3), round(max(1.0, min(1.5, math.sqrt(ceiling / a))), 4)


@dataclass
class CornersProfile(TargetLapProfile):
    """Corner speed from the published positions and the track shape ("AI driver v1").

    From the shape (curvature, scaled by `length_m`) it builds a target speed along the lap
    for each lane: sqrt(`a_lat` / curvature) in corners, cut by `margin_pct`, then a backward
    pass so that it brakes in time (the motor is first order: lifting off sheds speed
    linearly with distance). Every tick it predicts the car's speed `latency_s` ahead with the
    motor model and picks the throttle that reaches the target speed of the road just ahead:
    it lifts when above it, and never exceeds `cap`.

    Each corner keeps a learned limit (a speed factor, within [0.5, 1.5]) and a confidence 0..1.
    The target is the limit minus a margin (`UNSURE`) that shrinks as confidence grows. A clean
    pass that really ran at the target raises confidence and nudges the limit up (+3 % when
    unsure, less when confident, smaller after each crash there); a pass slower than predicted
    lowers confidence a little. An off track (position `off`) lowers the limit under the speed
    it crashed at, records that speed and drops confidence a lot; confidence then regrows pass
    after pass, and the limit stays under CRASH_CAP x the lowest crash speed for good: an off costs
    a marshal, far more than the tenths found at the limit. Only FORGIVE_PASSES clean passes in a
    row there raise that crash speed by 1 %, so the bot looks higher again, slowly. A lap much
    slower than the best is blamed on the corner where most time was lost (a small step down).
    A lane change (`arm_lane()`) makes the changer ahead count as one more corner (an S bend
    from the lane offset over `changer_len_m`): slowed for, learned and crashed on like a corner.
    What is learned can be saved and reloaded (`export_learned` / `import_learned`, bots/learned.py).
    In the first two laps, corners that all come out consistently faster or slower than predicted
    shift every limit together (one global factor).

    Without usable positions or shape (missing, stale: older than 500 ms) it falls back to the
    "target pace" behaviour (`target_ms`, `start`, `min_value`, `max_value`), which keeps
    learning in the background.
    """

    kind = "corners"
    a_lat: float = 10.0  # m/s², lateral acceleration assumed at the start
    margin_pct: float = 5.0  # % taken off every target speed
    cap: float = 12.0  # highest throttle this profile ever outputs
    latency_s: float = 0.1  # delay between the decision and its effect on the car
    v_max: float = V_MAX  # m/s at throttle 15
    tau_acc: float = 0.45  # s, motor time constant
    tau_brake: float = 0.30  # s, lifting off
    f_max: float = F_MAX  # highest per-corner speed factor learned (the virtual CU tolerates 1.5)
    seed: int = 0  # imperfections of a weak bot (level < 0.9), with its slot
    # switch pieces have a dead spot (no voltage over the frog): a car that crawls onto one coasts to a stop there
    # and cannot restart. The speed (m/s) to carry over them at least; 0 = no such rule
    switch_speed: float = 1.0
    car_data: bool = True  # start from what this car's other drivers showed (the speeds they hold in each corner)
    grip_by_hand: bool = True  # the measured grip is what its drivers showed; False: of whoever has the most passes, the bots too (grip_seed)

    _src = None  # shape the tables were computed from (a cache: survives reset())
    _geo = None
    _seed: tuple[float, float] | None = None  # (a_lat, factor ceiling) from the car's measured physics; not a field
    source = None  # "map" (driven from positions + shape) or "pace" (fallback), None before the first tick; not a field

    def __post_init__(self) -> None:
        super().__post_init__()
        for name, lo, hi in (("a_lat", 0.5, 100), ("margin_pct", 0, 50), ("cap", 0, 15),
                             ("latency_s", 0, 1), ("v_max", 0.5, 20), ("tau_acc", 0.02, 5),
                             ("tau_brake", 0.02, 5), ("seed", 0, 2 ** 31)):
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise ValueError(f"{name}: number between {lo} and {hi} expected")

    def reset(self) -> None:
        super().reset()
        self.source = None
        self._f: dict[tuple[int, int], float] = {}  # (lane, corner) -> limit factor; corner -1-k = changer k
        self._conf: dict[tuple[int, int], float] = {}  # confidence 0..1 (CONF0 when absent)
        self._crash: dict[tuple[int, int], float] = {}  # lowest speed (m/s) an off track happened at
        self._ncrash: dict[tuple[int, int], int] = {}
        # corner -> speed (m/s) drivers hold there without leaving the track (from human laps: fit_drive / the watch):
        # the limit never goes under it, whatever an off track seemed to say. Either lane (humans' lane is not tracked).
        self._held: dict[int, float] = {}
        self._doubt: dict[tuple[int, int], int] = {}  # offs under the held speed, per corner and lane
        # reloaded corners the bot has proven (sure, never crashed at): their factor, which the measured ceiling of
        # the car does not cut (its aggregate of every corner is weaker evidence than clean passes in this one)
        self._proven: dict[tuple[int, int], float] = {}
        self._since_off: dict[tuple[int, int], int] = {}  # clean passes in a row since the last off there
        self._upd: dict[tuple[int, int], float] = {}  # epoch of the last change
        self._gf = 1.0  # global factor of the first laps
        self._ratios: list[float] = []  # speed / predicted, per corner pass of the first laps
        self._laps_seen = 0
        self._gdone = False
        self._pending: dict[str, Any] | None = None
        self._key = None
        self._prof: list[list[float] | None] = [None, None]
        self._cc: dict[tuple[int, int], tuple[Any, list[float]]] = {}
        self._chg: list[int] = []
        self._refc: dict[tuple[int, int], float] = {}
        self._arm: int | None = None  # changer being passed after a lane change request
        self._arm_req = False
        self._arm_t = 0.0
        self._cin = False
        self._cvmin = math.inf
        self._lost: dict[tuple[int, int], float] = {}  # time lost against the target, per corner, this lap
        self._following = False  # a slower leader holds us back (set by the MPC pilot each tick)
        self._con_lap = 0.0  # seconds this lap spent constrained (stop rule, following, pit lane)
        self._pass_c = self._pass_t = 0.0  # constrained / total time of the corner pass in progress
        self._tick_t: float | None = None
        self._taken: int | None = None  # contacts suffered so far (positions `hit`)
        self._hit_t: float | None = None
        self._hit_flag = False
        self._off_lap = False
        self._warned = False
        self._driven: tuple[float, float] | None = None  # (time, throttle) of the last position-driven output
        self._crash_t: float | None = None  # when the car last left the track
        self._bo = 0.0  # braking point offset, m (weak bots)
        self._vm, self._tb = self.v_max, self.tau_brake  # motor priors, adjusted by the car's CU settings
        self._set_sig: tuple | None = None
        self._drop()

    def _drop(self) -> None:
        """Positions went away: forget the tracking state (the limits are kept)."""
        self._cur: int | None = None  # corner the car is in (-1 = straight)
        self._last_c: int | None = None  # last corner entered
        self._vmin = self._tmin = math.inf
        self._pass_off = self._was_off = False
        self._v_prev = 0.0
        self._t_prev: float | None = None
        self._u_prev = 0.0
        self._vf = 0.0
        self._pt: tuple[float, float] | None = None
        self.why: str | None = None  # the pilot cannot go on by itself: a dictionary key for the UI (snapshot `brain.pilot_why`)
        self._seen: list[tuple[float, float, int | None, bool, int]] = []  # (time, speed, last corner, lost, lane) of the last 3 s
        self._place_lost, self._off_why = False, None
        self._lane_known = True  # (the position's `lane_known`: false = its lane is only a guess)
        self._sw_more = 0.0  # m/s over `switch_speed`, learnt from the switches it stalled on
        self._at: tuple[int, int] | None = None  # (lane, track sample) of the last position driven on
        self._pos_conf: float | None = None

    def arm_lane(self) -> None:
        """A lane change was requested: the next changer counts as a corner (the manager calls this)."""
        self._arm_req = True

    def _prepare_switches(self, geometry: dict[str, Any], n: int) -> None:
        """Per track sample: on a switch piece (the map's lane changers, merges and pit entry / exit)."""
        key = (id(geometry.get("changers")), id(geometry.get("merges")), id(geometry.get("pit")), n)
        if getattr(self, "_sw_key", None) == key:
            return
        self._sw_key, self._sw = key, [False] * n
        num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)  # noqa: E731
        pts = [c for c in geometry.get("changers") or [] if num(c)]
        pts += [m["at"] for m in geometry.get("merges") or [] if isinstance(m, dict) and num(m.get("at"))]
        pts += [c for c in geometry.get("pit") or [] if num(c)]
        half = round(SWITCH_HALF_M / self._geo["ds"])
        after = {c: round(CHANGER_M / self._geo["ds"]) for c in geometry.get("changers") or [] if num(c)}
        for u in pts:
            for d in range(-half, after.get(u, half) + 1):
                self._sw[(int((u % 1.0) * n) + d) % n] = True

    def _settings(self, ctx: Context) -> None:
        """The CU settings scale the motor priors: speed 0..15 -> top speed x0.85..1.15 (7.5 = as given),
        brake 0..15 -> braking time constant x1.25..0.75. Missing or invalid: the parameters as they are."""
        s = ctx.settings if isinstance(ctx.settings, dict) else {}
        ok = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= 15  # noqa: E731
        sp, br = s.get("speed"), s.get("brake")
        sig = (sp if ok(sp) else None, br if ok(br) else None)
        if sig == self._set_sig:
            return
        self._set_sig = sig
        self._vm = self.v_max * (1.0 if sig[0] is None else 0.85 + 0.30 * sig[0] / 15)
        self._tb = self.tau_brake * (1.0 if sig[1] is None else 1.25 - 0.50 * sig[1] / 15)

    # ------------------------------------------------------------ learning

    @property
    def learned(self) -> dict[str, Any]:
        """What this session taught the profile (snapshot `brain.learned`): corners known, corners
        taken faster / slower than the model's grip, corners still unsure (confidence under 0.5)."""
        return {"corners": len(self._spans) if self._key is not None else None,
                "faster": sum(f > 1 for f in self._f.values()), "slower": sum(f < 1 for f in self._f.values()),
                "unsure": sum(c < CONF0 for c in self._conf.values()), "global": round(self._gf, 3)}

    @property
    def confidence(self) -> dict[str, Any]:
        """Where the pilot is not sure, live (snapshot `brain.confidence`, for a bar under the level slider):
        `corner` 0..1 = how well it knows the grip of the corner it is in or coming to (None before the track is
        known), `position` 0..1 = the confidence of the position it drives on (None: no usable position, it
        drives blind on the lap pace), `risk` 0..1 = the boldness in use (the MPC's)."""
        corner = None
        if self._key is not None and self._at is not None:
            lane, i = self._at
            c = self._near[i] if self._near[i] >= 0 else self._nearest(i)
            corner = None if c is None else round(self._conf.get((lane, c), CONF0), 2)
        return {"corner": corner, "position": self._pos_conf if self.source == "map" else None,
                "risk": round(float(getattr(self, "risk_now", 0.5)), 2)}

    def car_sections(self, sections: dict[str, Any] | None) -> None:
        """What the garage holds of the car (the manager, at each session start): its measured physics, if any, sets
        the grip prior and the ceiling of the learning in place of `a_lat` / `f_max` (which stay the saved settings).
        What was learnt is kept in m/s: its factors are rescaled to the new prior when they are applied."""
        seed = grip_seed(sections, self.a_lat, self.f_max, self.grip_by_hand)
        if seed != self._seed:
            old, self._seed, self._key = self._a, seed, None
            r = math.sqrt(old / self._a)  # limits already learnt this session: the same m/s under the new prior
            self._f = {k: max(F_MIN, min(1.5, f * r)) for k, f in self._f.items()}
            self._proven = {k: min(1.5, f * r) for k, f in self._proven.items()}

    @property
    def _a(self) -> float:
        """The grip prior in use (m/s²)."""
        return self._seed[0] if self._seed else self.a_lat

    def _hi(self) -> float:
        """The highest corner factor: the measured ceiling, else `f_max` (1.5 at most)."""
        return self._seed[1] if self._seed else max(1.0, min(self.f_max, 1.5))

    def _hi_settings(self) -> float:
        """`f_max`'s ceiling (the settings') as a factor of the prior in use: what the humans' floor is capped at."""
        return min(1.5, max(1.0, min(self.f_max, 1.5)) * math.sqrt(self.a_lat / self._a))

    def _lim(self, key: tuple[int, int]) -> float:
        return self._f.get(key, 1.0) * self._gf

    def _eff(self, key: tuple[int, int]) -> float:
        """Factor the target is built on: the limit minus the margin of what is not sure yet."""
        return self._lim(key) * (1 - UNSURE * (1 - self._conf.get(key, CONF0)))

    def _ref(self, key: tuple[int, int]) -> float | None:
        """Speed (m/s) of the corner / changer at factor 1 (for turning a crash speed into a factor)."""
        if key not in self._refc:
            lane, c = key
            if c < 0:
                self._refc[key] = self._chg_ref
            else:
                self._refc[key] = min(self._raw[lane][i % len(self._near)] for i in self._spans[c])
        return self._refc[key]

    def _held_v(self, key: tuple[int, int]) -> float | None:
        """The speed (m/s) drivers hold in this corner, as far as it is believed: never over CRASH_CAP of the corner's
        speed at this car's own grip, where one off at that speed would put the limit. Speeds are read high in curves
        (up to +0.9 m/s): the Audi's limits, kept over the grip it was measured with, could not come down (2026-12-21)."""
        held = self._held.get(key[1]) if key[1] >= 0 else None
        if not held:
            return None
        ref = self._ref(key)
        # nobody knows which lane the drivers held it on: taken for the wide one, scaled down for the tight one
        wide = max(self._ref((0, key[1])), self._ref((1, key[1])))
        return min(held * ref / wide, CRASH_CAP * ref) if ref else None

    def _touch(self, key: tuple[int, int]) -> None:
        self._upd[key] = time.time()
        self._prof[key[0]] = None
        self._cc.clear()

    def _set_f(self, key: tuple[int, int], f: float) -> None:
        # the ceiling: the measured one (or f_max's), over it only what the bot proved in this corner
        hi = max(self._hi(), self._proven.get(key, 0.0) if self._seed and key not in self._crash else 0.0)
        if key in self._crash:  # never back up to a crash speed (it is only forgiven slowly, see _good)
            ref = self._ref(key)
            if ref:
                f = min(f, CRASH_CAP * self._crash[key] / ref / self._gf)
        held = self._held_v(key)
        if held:  # ... nor under what a human holds there, unless this bot really crashed at about that speed
            floor = min(held, CRASH_CAP * self._crash.get(key, 99.0)) / self._ref(key) / self._gf
            floor = min(self._hi_settings(), floor)  # (not cut by a measured ceiling)
            f, hi = max(f, floor), max(hi, floor)
        self._f[key] = max(F_MIN, min(hi, f))
        self._touch(key)

    def _good(self, key: tuple[int, int], share: float = 1.0) -> None:
        """A pass that ran at the target: more confidence, the limit up (less when confident or after crashes).
        `share` < 1: a clean pass under the target, which teaches part of it."""
        c, n = self._conf.get(key, CONF0), self._ncrash.get(key, 0)
        self._since_off[key] = self._since_off.get(key, 0) + 1
        if key in self._crash and self._since_off[key] >= FORGIVE_PASSES:  # long clean: look a little higher
            self._crash[key] *= FORGIVE
            self._since_off[key] = 0
        step = share * (F_UP - 1) * (1 - 0.5 * max(0.0, (c - CONF0) / (1 - CONF0))) / (1 + n)
        self._conf[key] = min(1.0, c + share * CONF_UP / (1 + n))
        self._set_f(key, self._f.get(key, 1.0) * (1 + step))

    def _drift(self, key: tuple[int, int]) -> None:
        """A pass slower than predicted, or a slow lap blamed on this corner: a little less sure."""
        self._conf[key] = max(0.0, self._conf.get(key, CONF0) - CONF_DRIFT)
        self._touch(key)

    def _crashed(self, key: tuple[int, int], v: float | None, sure: bool = False) -> None:
        """Off track at `v` m/s: record it, limit under it, confidence down a lot (it regrows pass after pass).
        Not when another car had just hit us: that was not the corner's doing. `sure`: the car's sensor felt it leave
        its slot. It then counts whatever its speed was read at: at a doubtful one, for about the limit it drove at."""
        if self._hit_flag:
            return
        if sure and self._ref(key):
            v = max(v or 0.0, 0.95 * self._lim(key) * self._ref(key))
        if (v or 0.0) > 1.5 * self._vm:
            return  # no car goes that fast: its place had jumped, or the "corner" is nearly straight and holds more than any car does
        held = self._held_v(key)
        if held and not sure and (v is None or v < held):
            # slower than what humans hold there lap after lap: a power cut, a lift, a push, a car put back... The
            # humans' speed is never rewritten from it (live 2026-12-21: two such offs per corner had brought every
            # limit to half the humans' speed, and the bot crawled at throttle 5 through every corner). Only after
            # FLOOR_CUT_AFTER offs at a plausible speed in the same corner and lane are they believed, for this
            # session only (see _apply_pending): this car, on this lane, may not hold what the others did.
            self._doubt[key] = self._doubt.get(key, 0) + 1
            if v is None or self._doubt[key] < FLOOR_CUT_AFTER or v < CRASH_PLAUSIBLE * (self._ref(key) or 0.0):
                return
        ref = self._ref(key)
        if not v or (ref and v < CRASH_PLAUSIBLE * ref):
            return  # far under what the corner holds, or no speed known: not its grip (a power cut, pushed, stalled)
        self._ncrash[key] = self._ncrash.get(key, 0) + 1
        self._since_off[key] = 0
        self._crash_t = self._t_prev  # a crash of its own: the pilot is shaken a moment
        self._crash[key] = min(self._crash.get(key, v), v)
        f = self._f.get(key, 1.0) * F_DOWN
        if v and ref:
            f = min(f, CRASH_CAP * v / ref / self._gf)
        self._conf[key] = self._conf.get(key, CONF0) * CONF_CRASH
        self._conf[key] = min(self._conf[key], 0.2)
        self._set_f(key, f)

    def on_lap(self, laps: int, ms: int, neutralized: bool) -> None:
        slow = bool(self._clean) and not neutralized and ms > self.crash_ratio * min(self._clean)
        super().on_lap(laps, ms, neutralized)
        lost_s = (ms - min(self._clean)) / 1000 if self._clean else 0.0
        explained = self._con_lap >= CON_EXPLAINS * lost_s  # traffic or a stop explains the slow lap
        if slow and not self._off_lap and self._lost and not explained:  # a stop nobody flagged: blame where time went
            key, lost = max(self._lost.items(), key=lambda kv: kv[1])
            if lost > 0:
                self._drift(key)
                self._set_f(key, self._f.get(key, 1.0) * 0.97)
        self._off_lap = False
        self._lost.clear()
        self._con_lap = 0.0
        if not neutralized:
            self._laps_seen += 1
            self._global_shift()

    def _global_shift(self) -> None:
        """First two laps: corners that all come out consistently faster / slower than predicted share
        one factor (a wrong grip guess), instead of each being relearned."""
        if self._gdone:
            return
        rs = sorted(self._ratios)
        if len(rs) >= max(3, 0.6 * (len(self._spans) if self._key is not None else 99)):
            med = rs[len(rs) // 2]
            if rs[-1] - rs[0] <= 0.25 and abs(med - 1) > 0.05:
                self._gf = max(0.7, min(1.3, self._gf * med))
                self._prof = [None, None]
                self._cc.clear()
                self._gdone = True
        if self._laps_seen >= 2:
            self._gdone = True
        self._ratios = []

    # ------------------------------------------------------------ persistence

    def export_learned(self) -> dict[str, Any] | None:
        """The corners' limits, confidences and crash speeds (small, JSON); None = nothing learned."""
        if self._key is None:
            return self._pending
        keys = sorted(set(self._f) | set(self._conf) | set(self._crash))
        if not keys and not self._held:
            return None
        n, fin = len(self._near), self._geo["finish"]
        mid = lambda r: (((r.start + r.stop - 1) / 2 / n) - fin) % 1.0  # noqa: E731  a corner's middle, from the finish line
        return {"v": LEARNED_V, "ncorners": len(self._spans), "nchangers": len(self._chg), "gf": round(self._gf, 4),
                "switch_more": round(self._sw_more, 2),
                "a_lat": round(self._a, 4),  # the prior the factors are of
                "held_at": [[round(mid(self._spans[c]), 4), round(v, 3)] for c, v in sorted(self._held.items())],
                "corners": [{"lane": k[0], "c": k[1], "f": round(self._f.get(k, 1.0), 4),
                             "conf": round(self._conf.get(k, CONF0), 3), "crash": self._crash.get(k),
                             "n": self._ncrash.get(k, 0), "t": round(self._upd.get(k, 0.0))} for k in keys]}

    def import_learned(self, data: dict[str, Any] | None, *, saved: float | None = None,
                       now: float | None = None) -> None:
        """Reload what `export_learned` gave. The limits are kept, confidence halves per week since `saved`
        (the end of the last session). Applied once the track is known (the corners must match)."""
        if not isinstance(data, dict):
            return
        age = max(0.0, (time.time() if now is None else now) - (saved if saved is not None else 0.0)) if saved else 0.0
        self._pending = {**data, "decay": 0.5 ** (age / WEEK_S)}
        if self._key is not None:
            self._apply_pending()

    def _apply_pending(self) -> None:
        d, self._pending = self._pending, None
        try:
            same = d.get("ncorners", len(self._spans)) == len(self._spans) and d.get("nchangers", len(self._chg)) == len(self._chg)
            f, conf, crash, nc, upd = {}, {}, {}, {}, {}
            rescale = math.sqrt(float(d.get("a_lat") or self.a_lat) / self._a)  # learnt under another prior: same m/s
            if d.get("v", 1) < LEARNED_V:
                # learnt when a jolt or a power cut read as a crash, and a real crash taught nothing (its speed read 0):
                # neither its limits nor its crashes are believed. What other drivers held (and the motor) is kept.
                d = {**d, "gf": 1.0, "corners": []}
            for e in d.get("corners", []) if same else []:  # another track shape: only what is told by place is reused
                k = (int(e["lane"]), int(e["c"]))
                f[k] = max(F_MIN, min(1.5, float(e["f"]) * rescale))
                conf[k] = max(0.0, min(1.0, float(e["conf"]) * d["decay"]))
                if e.get("crash"):
                    crash[k] = float(e["crash"])
                nc[k], upd[k] = int(e.get("n", 0)), float(e.get("t", 0))
            self._f, self._conf, self._crash, self._ncrash, self._upd = f, conf, crash, nc, upd
            self._proven = {k: x for k, x in f.items() if conf[k] >= PROVEN_CONF and k not in crash}
            self._held = {}
            n, fin = len(self._near), self._geo["finish"]
            for u, v in (d.get("held_at") or []) if self.car_data else []:  # by place: any pilot's corners
                c = self._near[int(((float(u) + fin) % 1.0) * n) % n]
                if c >= 0 and v > 0:
                    self._held[c] = min(self._held.get(c, 99.0), float(v))  # two of theirs in one of ours: the slower
            for k in list(self._crash):  # a crash recorded under what holds there was no crash
                if self._crash[k] < (self._held_v(k) or 0.0):
                    del self._crash[k]
                    self._ncrash[k] = 0
            self._sw_more = max(0.0, min(SWITCH_MORE, float(d.get("switch_more") or 0.0)))
            self._gf, self._gdone = max(0.7, min(1.3, float(d.get("gf", 1.0)))) if same else 1.0, True
            for k in {(lane, c) for lane in (0, 1) for c in self._held} | set(self._f):
                self._set_f(k, self._f.get(k, 1.0))  # the limits back above the held speeds
                if k[1] in self._held:
                    self._conf[k] = max(self._conf.get(k, CONF0), CONF0)  # somebody holds it: not an unknown corner
            self._prof = [None, None]
            self._cc.clear()
        except (KeyError, TypeError, ValueError):
            logger.warning("learned corners ignored: unreadable")

    # ------------------------------------------------------------ tables

    def _prepare(self, geo: dict[str, Any]) -> None:
        key = (id(geo), self.a_lat, self._seed, self.margin_pct, self.cap, self._vm, self._tb)
        if key == self._key:
            return
        self._key = key
        self._prof = [None, None]
        self._cc.clear()
        self._refc.clear()
        n, ds, kap = geo["n"], geo["ds"], geo["bends"]
        enter = self.a_lat / self._vm ** 2  # where the nominal target is below top speed (`a_lat`, not the measured
        # prior: the corners are the track's, the same for every car, and what was learnt is filed under their numbers)
        cid, spans = segment_corners(kap, enter, enter / 2)
        pad = round(PAD_M / ds)
        self._spans = [range(r.start - pad, r.stop + pad) for r in spans]
        near = list(cid)
        for c, r in enumerate(self._spans):
            for i in r:
                if near[i % n] < 0:
                    near[i % n] = c
        self._near = near
        self._raw = []
        for lane in (0, 1):
            ak = [abs(k) for k in geo["lanes"][lane]]
            kd = [max(ak[(i + d) % n] for d in range(-pad, pad + 1)) for i in range(n)]
            self._raw.append([math.sqrt(self._a / max(k, 1e-6)) for k in kd])
        # changers: a lane change is an S bend, 2 x lane offset sideways over `change_len` (cosine blend)
        self._chg = [int(c * n) % n for c in geo["changers"]] if geo["lane_off"] > 0 else []
        self._chg_half = round(geo["change_len"] / 2 / ds) + pad + round(0.3 / ds)  # + the car settling
        self._chg_k = 4.93 * 2 * geo["lane_off"] / geo["change_len"] ** 2
        self._chg_ref = math.sqrt(self._a / max(self._chg_k, 1e-6))
        if self._pending is not None:
            self._apply_pending()

    def _table(self, geo: dict[str, Any], lane: int) -> list[float]:
        if self._prof[lane] is None:
            self._prof[lane] = self._speeds(geo, lane)
        return self._prof[lane]

    def _brake_pass(self, v: list[float], ds: float) -> list[float]:
        rate = BRAKE_PLAN / self._tb * ds  # speed that can be shed per sample
        n = len(v)
        for i in range(2 * n - 1, -1, -1):  # two passes: the lap is periodic
            j = i % n
            v[j] = min(v[j], v[(j + 1) % n] + rate)
        return v

    def _speeds(self, geo: dict[str, Any], lane: int) -> list[float]:
        """Target speed (m/s) along the lap for `lane`, from the learned corner limits."""
        n, ds = geo["n"], geo["ds"]
        scale: list[float | None] = [None] * n
        for c, r in enumerate(self._spans):
            f = self._eff((lane, c))
            for i in r:
                scale[i % n] = f if scale[i % n] is None else min(scale[i % n], f)
        top = self._vm * max(0.0, min(15.0, self.cap)) / 15 * 0.98
        k = 1 - self.margin_pct / 100
        v = [max(V_MIN, min(top, k * (1.0 if scale[i] is None else scale[i]) * self._raw[lane][i]))
             for i in range(n)]
        return self._brake_pass(v, ds)

    def _chg_limit(self, lane: int, k: int) -> float:
        """Speed limit (m/s) of changer `k` for a car on `lane`, before the margin of `margin_pct`."""
        return self._eff((lane, -1 - k)) * self._chg_ref

    def _chg_table(self, geo: dict[str, Any], lane: int, k: int) -> list[float]:
        """Target speed along the lap that only knows the armed changer (braking included)."""
        key = (lane, k)
        sig = (self._key, self._chg_limit(lane, k))
        if key not in self._cc or self._cc[key][0] != sig:
            n = geo["n"]
            top = self._vm * max(0.0, min(15.0, self.cap)) / 15 * 0.98
            lim = max(V_MIN, min(top, (1 - self.margin_pct / 100) * sig[1]))
            v = [top] * n
            for d in range(-self._chg_half, self._chg_half + 1):
                v[(self._chg[k] + d) % n] = lim
            self._cc[key] = (sig, self._brake_pass(v, geo["ds"]))
        return self._cc[key][1]

    def _chg_zone(self, lane: int) -> tuple[float, float, float] | None:
        """(start m, length m, limit m/s) of the armed changer, for the planner; None = no lane change armed."""
        if self._arm is None:
            return None
        ds = self._geo["ds"]
        return ((self._chg[self._arm] - self._chg_half) * ds, 2 * self._chg_half * ds,
                max(V_MIN, self._chg_limit(lane, self._arm)))

    # ------------------------------------------------------------ driving

    def throttle(self, ctx: Context) -> float:
        base = super().throttle(ctx)  # target pace: the fallback, kept warm
        self._following = False
        self._instant = False  # this tick's output must not be rate-limited (stop rule, off track)
        pos = ctx.pos or {}
        self._pos_conf = round(_conf(pos.get("conf")), 2) if ctx.pos else None
        hit = pos.get("hit")
        if isinstance(hit, int) and not isinstance(hit, bool):
            if self._taken is not None and hit > self._taken:
                self._hit_t = ctx.now  # another car ran into us
            self._taken = hit
        if blocked_by_stopped_car(ctx):
            self._tick_con(ctx.now, True)
            self._instant = True
            self.source = "map"
            self._driven = (ctx.now, 0.0)
            return 0.0
        value = None
        try:
            value = self._drive(ctx)
        except Exception:
            if not self._warned:
                logger.exception("corners profile: falling back to target pace")
                self._warned = True
            self._drop()
        self._tick_con(ctx.now, self._following or ctx.in_pit)
        self.source = "map" if value is not None else "pace"
        if value is not None:
            self._driven = (ctx.now, value)
        else:
            value = self._blind(ctx, base)
        return max(0.0, min(math.floor(self.cap), value, 15.0))  # output() rounds: stay on a whole notch

    def _blind(self, ctx: Context, base: float) -> float:
        """No place told: the lap pace (`base`). It is usually too hot for a corner: right after losing the positions, hold
        at most the last driven throttle (the car may be in a corner) instead of jumping to it."""
        held = self._driven is not None and ctx.now - self._driven[0] <= FALLBACK_HOLD_S
        return min(base, self._driven[1]) if held else base

    def _tick_con(self, now: float, constrained: bool) -> None:
        """Account the time since the last tick as constrained or free: for the lap and the corner pass."""
        dt = 0.0 if self._tick_t is None else max(0.0, min(0.5, now - self._tick_t))
        self._tick_t = now
        if self._cur is not None and self._cur >= 0:
            self._pass_t += dt
            self._pass_c += dt if constrained else 0.0
        if constrained:
            self._con_lap += dt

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
        self._settings(ctx)
        self._prepare(geo)
        self._prepare_switches(geometry, geo["n"])
        n, ds = geo["n"], geo["ds"]
        lane = 1 if pos.get("lane") == 1 else 0
        fi = ((s + geo["finish"]) % 1.0) * n
        v = self._speed(pos, fi * ds, ctx.now - pos.get("age_ms", 0) / 1000, geo["length"])
        off = bool(pos.get("off"))
        self._new_corner_offset(ctx, int(fi) % n, ds)
        lost = self._is_lost(pos)
        self._lane_known = pos.get("lane_known") is not False
        self._observe(geo, lane, int(fi) % n, v, off, ctx.now)
        if off:
            self._u_prev = 0.0
            return 0.0
        if lost:
            self._u_prev = self._creep(v, self._u_prev)
            return self._u_prev
        prof = self._table(geo, lane)  # rebuilt if what was just learned changed it
        if not self._lane_known:  # the tighter lane of every corner
            prof = [min(a, b) for a, b in zip(prof, self._table(geo, 1 - lane))]
        chg = self._chg_table(geo, lane, self._arm) if self._arm is not None else None
        vp = self._model(v, self._u_prev, self.latency_s)  # speed when this decision takes effect
        j = int((fi * ds + (v + vp) / 2 * self.latency_s + self._bo) / ds)
        window = range(int(vp * HORIZON_S / ds) + 2)
        vt = min(prof[(j + k) % n] for k in window)
        if chg is not None:  # a lane change is coming: its S bend limits the speed too
            vt = min(vt, min(chg[(j + k) % n] for k in window))
        vt *= self.level
        tau = self.tau_acc if vt >= vp else self._tb
        e = math.exp(-HORIZON_S / tau)
        u = 15 * max(0.0, (vt - vp * e) / (1 - e)) / self._vm  # first-order motor: reach vt in HORIZON_S
        # what will really be sent: 0 or a throttle that moves the car (the model must know which)
        self._u_prev = float(moving(max(0.0, min(float(self.cap), u, 15.0)), self.min_move))
        return self._u_prev

    def _is_lost(self, pos: dict[str, Any]) -> bool:
        """Does the car not know where it is? (A position without a confidence is a sure one.)"""
        self._off_why = pos.get("why")  # why it is off, when the position's source can tell: "crash", "stall" or "cut"
        self._place_lost = _conf(pos.get("conf")) < (FOUND_CONF if self._place_lost else MIN_CONF)
        return self._place_lost

    def _safe(self) -> float:
        """A speed (m/s) every corner of the track holds in either lane: for a car that does not know where it is."""
        keys = [(lane, c) for lane in (0, 1) for c in range(len(self._spans))]
        safe = min((self._ref(k) * self._eff(k) for k in keys if self._ref(k)), default=V_MAX)
        return max(1.2 * (self.switch_speed + self._sw_more), LOST_SHARE * self.level * safe)

    def _creep(self, v: float, last: float) -> float:
        """The throttle of a car that does not know where it is: the lowest that drives, lifted over a speed every
        corner of the track holds in either lane. Slow enough for what comes, fast enough to reach a curve and be found.
        The lift is a dab, never two orders in a row (`last`: the one before): 0 is the full brake (6 m/s²), held until
        the speed is read lower it stops the car, on a switch piece's dead spot now and then."""
        return float(moving(1, self.min_move, rising=True)) if v < self._safe() or not last else 0.0

    def _model(self, v: float, u: float, h: float) -> float:
        vss = self._vm * u / 15 if u >= self.min_move else 0.0  # under the threshold the motor does not drive
        return vss + (v - vss) * math.exp(-h / (self.tau_acc if vss >= v else self._tb))

    def _new_corner_offset(self, ctx: Context, i: int, ds: float) -> None:
        """A weak bot (level < 0.9) misjudges its braking point by a few cm, drawn again at each corner."""
        if self._near[i] != self._cur:
            h = self._human(ctx)
            self._bo = 0.0 if h is None else h[0].uniform(-1, 1) * (0.03 + 0.05 * h[1])

    def _speed(self, pos: dict[str, Any], s_m: float, ts: float, length: float) -> float:
        v = pos.get("v")
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0:
            return float(v)
        prev = self._pt  # no speed published: differentiate the positions
        if prev is None:
            self._pt = (s_m, ts)
        elif ts - prev[1] > 1e-3:
            d = (s_m - prev[0] + length / 2) % length - length / 2
            self._vf = 0.5 * self._vf + 0.5 * max(0.0, d / (ts - prev[1]))
            self._pt = (s_m, ts)
        return self._vf

    def _observe(self, geo: dict[str, Any], lane: int, i: int, v: float, off: bool, now: float) -> None:
        """Learning: corner and changer passes, off tracks, time lost per corner."""
        dt = 0.0 if self._t_prev is None else max(0.0, min(0.5, now - self._t_prev))
        self._t_prev = now
        self._at = (lane, i)
        self._hit_flag = self._hit_t is not None and now - self._hit_t < HIT_EXCUSE_S
        prof = self._table(geo, lane)
        c = self._near[i]
        if c != self._cur:
            prev = self._cur
            held = self._pass_t > 0 and self._pass_c > CON_SHARE * self._pass_t  # held back by traffic or a stop
            if prev is not None and prev >= 0 and not self._pass_off and not held:  # left a corner
                self._judge((lane, prev), self._vmin, self._tmin)
            self._pass_c = self._pass_t = 0.0
            if c >= 0:
                self._vmin = self._tmin = math.inf
                self._pass_off = False
            self._cur = c
        if c >= 0:
            self._last_c = c
            self._vmin = min(self._vmin, v)
            self._tmin = min(self._tmin, prof[i])
        edge = off and not self._was_off
        # first seen off after a reset (E-STOP, new session, link back): it lay there before, and what it teaches was learnt then
        fell = edge and bool(self._seen)
        if self._arm_req:
            self._arm_req = False
            if self._chg:
                n = len(self._near)
                self._arm = min(range(len(self._chg)), key=lambda k: (self._chg[k] - i + self._chg_half) % n)
                self._arm_t, self._cin, self._cvmin = now, False, math.inf
        sw = getattr(self, "_sw", None)
        # the speed it had when it went: an off is told about a second after the node goes silent, and until then the
        # position rolls on, slowing down (the fusion lets a silent car coast). So: the speed of 0.9 to 1.6 s ago.
        before = [e for e in self._seen if 0.9 <= now - e[0] <= 1.6]
        rolled = max(v, self._v_prev)  # told at once (the virtual CU, a camera): the speed it has
        if edge and rolled <= 0.3 and before:
            rolled = max(e[1] for e in before)
        told = self._off_why if edge else None  # what the car's own sensor felt, better than the guess below
        if fell and told == "stall" and sw and sw[i]:
            self._sw_more = min(SWITCH_MORE, self._sw_more + 0.1)  # over them faster from now on
        if told in ("stall", "cut"):  # it stood, or its power went: no corner's doing
            blamed, self._arm = True, None
            self.why = "pilot.why.stalled_switch" if told == "stall" else None
        elif edge and told is None and sw and sw[i] and self.switch_speed > 0 and rolled < STALL_SHARE * self.switch_speed:
            # slow, on a switch, and gone: it stalled on the dead spot (its node lost its power with it). Not a crash,
            # of a corner or of the lane change in progress: no crash speed, no grip lost. It needs a push.
            blamed, self.why, self._arm = True, "pilot.why.stalled_switch", None
        else:
            blamed = self._watch_changer(lane, i, v, edge, now)
        if not off:
            self.why = None
            self._seen = [e for e in self._seen if now - e[0] <= 3.0] + [(now, v, self._last_c, self._place_lost, lane)]
        # it did not know where it was when it went (not: since it is silent): no corner is to blame, nor its speed there
        if edge and (any(e[3] for e in before) if before else self._place_lost):
            blamed = True
        if fell and not blamed:
            # the speed and the corner of the moment it left: an off is told a second late (its node went silent), and
            # by then the position stands still at speed 0
            vc, corner = rolled, self._last_c if self._last_c is not None else self._nearest(i)
            if (told == "crash" or max(v, self._v_prev) <= 0.3) and before and before[-1][2] is not None:
                # (a silent car's place rolls on, into the next corner: two spins out of the last one were put on the first)
                corner = before[-1][2]
                heard = [e for e in self._seen if 1.1 <= now - e[0] <= 1.8 and e[2] is not None]  # (off is told 1.1 s after its last sample)
                if told == "crash" and heard:
                    vc, corner, lane = max(e[1] for e in heard), heard[-1][2], heard[-1][4]
            if corner is not None:
                if not self._lane_known:  # the corner is known, its lane is not: it was driven as the tighter one
                    at = [k for k, c in enumerate(self._near) if c == corner]
                    lane = min((0, 1), key=lambda ln: min((self._table(geo, ln)[k] for k in at), default=0.0))
                self._crashed((lane, corner), vc, sure=told == "crash")
        if edge:
            self._off_lap = self._pass_off = True
        elif self._was_off and not off:
            self.relaunch()  # put back on the track: ramp up again
        self._was_off = off
        if not off:
            self._v_prev = v
        if self._place_lost or not self._lane_known:  # which corner, or which of its lanes, nobody knows
            self._pass_off = True  # the pass is not judged
        elif self._last_c is not None and prof[i] > 0 and not self._following:
            key = (lane, self._last_c)
            self._lost[key] = self._lost.get(key, 0.0) + dt * max(0.0, 1 - v / prof[i])

    def _judge(self, key: tuple[int, int], vmin: float, target: float) -> None:
        """A finished pass of a corner or changer: at the target = clean, under it = a little less sure."""
        if not math.isfinite(target) or target <= 0:
            return
        r = vmin / target
        if r >= DRIVEN:
            self._good(key)
        elif r >= CLEAN_TEACHES and self._laps_seen >= 2:  # (the first laps calibrate the global factor first)
            # a clean pass under the target still says the corner held at vmin: confidence up, the limit with it.
            # Caution is not evidence of low grip. Before (2026-12-21): such a pass only lowered the confidence, the
            # margins it buys kept every pass under the target, and the bot never learnt (plateau at ~11.7 s laps
            # in the closed loop and live, humans ~9.5 s). Half a step: it probes the limit without rushing into it.
            self._good(key, share=0.5)
        if self._laps_seen < 2 and 0.6 <= r <= 1.5 and key[1] >= 0:
            self._ratios.append(r / self.level)

    def _watch_changer(self, lane: int, i: int, v: float, edge: bool, now: float) -> bool:
        """The armed lane change: a pass through its zone is judged like a corner; an off track in or just
        after it is blamed on it (True). Forgotten when passed, or when no changer answers for ARM_S."""
        k = self._arm
        if k is None:
            return False
        n, key = len(self._near), (lane, -1 - k)
        inside = abs((i - self._chg[k] + n // 2) % n - n // 2) <= self._chg_half
        if inside:
            self._cin = True
            self._cvmin = min(self._cvmin, v)
        if edge and self._cin:
            self._arm = None
            self._crashed(key, max(v, self._v_prev))
            return True
        if self._cin and not inside:
            self._arm = None
            self._judge(key, self._cvmin, (1 - self.margin_pct / 100) * self._chg_limit(lane, k))
        elif now - self._arm_t > ARM_S:
            self._arm = None
        return False

    def _nearest(self, i: int) -> int | None:
        n = len(self._near)
        for d in range(n // 2 + 1):
            for j in (i - d, i + d):
                if self._near[j % n] >= 0:
                    return self._near[j % n]
        return None

