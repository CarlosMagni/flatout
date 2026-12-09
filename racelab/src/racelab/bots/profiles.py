"""Local autopilots (bot profiles).

The CU gives no continuous position: only finish-line crossings (and Check
Lanes when present). A profile therefore drives "blind" between two passes,
estimating the fraction of the lap covered from the time elapsed since the
last pass and a reference lap time.
"""

from __future__ import annotations

import logging
import math
import random
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

MIN_CONF = 0.3  # below this a position (`conf`) is too doubtful to follow or to stop for
CON_SHARE = 0.25  # a corner pass constrained (by traffic, the stop rule...) this share of the time is not judged
CON_EXPLAINS = 0.6  # a slow lap whose lost time is this much constrained time blames no corner
HIT_EXCUSE_S = 1.5  # an off track this soon after another car hit us records no crash speed
STOP_V = 0.15  # m/s: a car slower than this is stopped
STOP_GAP_M = 1.0  # a stopped car this close ahead in our lane: full stop
STOP_ZONE_LOOK_M = 1.5  # a single-file zone this close ahead counts as "entering it"
STOP_ZONE_RANGE_M = 3.0  # ... and a stopped car in it, up to this far ahead, stops us
POS_MAX_AGE_MS = 500  # positions older than this are not used to drive (profiles fall back)


@dataclass
class Context:
    now: float
    since_cross_s: float | None  # since the last pass over the line
    laps: int
    rival_lap_ms: float | None = None  # rival reference ("rival" profile)
    # own car, from the published positions: {s, lane, v, off, age_ms}; None = unknown or stale
    pos: dict[str, Any] | None = None
    # track shape (state["positions"] companion: meta.track / track.set), None = unknown
    geometry: dict[str, Any] | None = None
    # race state, for the race brain (bots/brain.py); the other profiles ignore it
    fuel: int | None = None  # own tank, 0..15 (cars[].fuel), None = unknown
    in_pit: bool = False  # own car in the pit lane (cars[].pit, the CU's flag)
    fuel_mode: bool = False  # cu.fuel_mode
    pit_lane: bool = False  # cu.pit_lane
    session_laps: int | None = None  # laps this car must complete (lap-target session), else None
    remaining_s: float | None = None  # time left in a timed session (session.remaining_s), else None
    others: list[dict[str, Any]] = field(default_factory=list)  # the other cars' fresh positions
    # the "copy" pilot's lookup: reference lap of a driver key or "best" on this layout (bots/reference.py)
    refs: Callable[[str], dict[str, Any] | None] | None = None
    slot: int = 0  # the bot's slot: seeds its human-like imperfections (level < 0.9)
    position: int | None = None  # race position (1 = leading), cars[].position
    # the car's CU settings {"speed": 0..15, "brake": 0..15, "fuel": 0..15} (cars[].settings), None = unknown
    settings: dict[str, Any] | None = None


@dataclass
class Profile:
    """Base: gradual start + periodic lane change."""

    kind = "base"
    ramp_s: float = 1.2  # throttle ramp-up at the start (avoids wheelspin / leaving the track)
    lane_every: int = 0  # change lane every N laps (0 = never)

    def __post_init__(self) -> None:
        self._launch: float | None = None
        self._react = 0.0
        self._lane_due = False

    def reset(self) -> None:
        """New session: forget everything that was learned."""
        self.relaunch()
        self._lane_due = False

    def relaunch(self) -> None:
        """Next non-zero throttle = new start (ramp)."""
        self._launch = None

    def on_lap(self, laps: int, ms: int, neutralized: bool) -> None:
        if self.lane_every and laps % self.lane_every == 0:
            self._lane_due = True

    def take_lane_request(self) -> bool:
        due, self._lane_due = self._lane_due, False
        return due

    def throttle(self, ctx: Context) -> float:
        raise NotImplementedError

    def output(self, ctx: Context) -> int:
        value = self.throttle(ctx)
        if self._launch is None:
            self._launch = ctx.now
            self._react = self._reaction(ctx)
        t = ctx.now - self._launch - self._react
        if t < 0:
            return 0
        if self.ramp_s > 0:
            value *= min(1.0, t / self.ramp_s)
        return max(0, min(15, int(value + 0.5)))  # round to nearest, .5 rounds up

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, **asdict(self)}

    # ------------------------------------------------------------ human-like imperfections

    def _human(self, ctx: Context) -> tuple[random.Random, float] | None:
        """(rng seeded per bot, weakness 0..1) when `level` is under HUMAN_BELOW, else None."""
        level = getattr(self, "level", 1.0)
        if level >= HUMAN_BELOW:
            return None
        rng = getattr(self, "_irng", None)
        if rng is None:
            rng = self._irng = random.Random(getattr(self, "seed", 0) * 7919 + ctx.slot)
        return rng, (HUMAN_BELOW - level) / (HUMAN_BELOW - 0.5)

    def _reaction(self, ctx: Context) -> float:
        """Seconds a weak bot takes to react to the start lights (0 at full level)."""
        h = self._human(ctx)
        return 0.0 if h is None else h[0].uniform(0.1, 0.3) * (1 + 2 * h[1])


@dataclass
class ConstantProfile(Profile):
    """Fixed throttle: the simplest, handy for tuning a car or an RL test."""

    kind = "constant"
    value: int = 8

    def throttle(self, ctx: Context) -> float:
        return self.value


@dataclass
class TargetLapProfile(Profile):
    """Target pace: adjusts the throttle after each lap to hold `target_ms`.

    Bounded integral correction (±`max_step` per lap). A lap longer than
    `crash_ratio` × the best of the last clean laps is read as a crash (the
    putting the car back on track costs 2 to 4 s): the bot lifts and keeps a throttle
    ceiling just under the one that caused the crash. After `recover_laps`
    clean laps in a row, the ceiling goes back up by half a notch: the bot
    thus learns the maximum throttle the track can take, even when the
    target is out of reach.
    """

    kind = "target"
    target_ms: int = 6000
    start: float = 8.0
    min_value: float = 3.0
    max_value: float = 12.0
    gain: float = 8.0  # throttle notches per 100 % deviation
    max_step: float = 1.5
    crash_ratio: float = 1.25
    recover_laps: int = 5
    level: float = 1.0  # 0.5..1.0: scales every target speed (the bot's skill)

    def __post_init__(self) -> None:
        super().__post_init__()
        if isinstance(self.level, bool) or not isinstance(self.level, (int, float)) or not 0.5 <= self.level <= 1.0:
            raise ValueError("level: number between 0.5 and 1 expected")
        self._current_target = float(self.target_ms)
        self.reset()

    def reset(self) -> None:
        super().reset()
        self._value = float(self.start)
        self._ceiling = float(self.max_value)
        self._clean: list[int] = []  # last clean laps
        self._streak = 0

    def target(self, ctx: Context) -> float:
        return float(self.target_ms)

    def on_lap(self, laps: int, ms: int, neutralized: bool) -> None:
        super().on_lap(laps, ms, neutralized)
        if neutralized:
            return
        if self._clean and ms > self.crash_ratio * min(self._clean):
            # probable crash: ceiling below the throttle that caused it
            self._ceiling = max(self.min_value, min(self._ceiling, self._value - 1))
            self._value = min(self._value - 1, self._ceiling)
            self._streak = 0
        else:
            self._clean = (self._clean + [ms])[-4:]
            self._streak += 1
            if self._streak >= self.recover_laps and self._ceiling < self.max_value:
                self._ceiling = min(self.max_value, self._ceiling + 0.5)
                self._streak = 0
            step = self.gain * (ms - self._current_target) / self._current_target  # too slow -> more throttle
            self._value += max(-self.max_step, min(self.max_step, step))
        self._value = max(self.min_value, min(self._ceiling, self._value))

    def throttle(self, ctx: Context) -> float:
        self._current_target = self.target(ctx) / self.level  # a lower level = a longer lap, not more throttle
        return self._value


@dataclass
class RivalProfile(TargetLapProfile):
    """Beat the bot: aims at the rival's pace, within `margin_pct` (+ = slower)."""

    kind = "rival"
    rival_slot: int = 0
    margin_pct: float = 3.0

    def target(self, ctx: Context) -> float:
        if ctx.rival_lap_ms:
            return ctx.rival_lap_ms * (1 + self.margin_pct / 100)
        return float(self.target_ms)


@dataclass
class MapProfile(Profile):
    """Throttle map: throttle per lap fraction (straights / corners).

    `points` = [[fraction 0..1, throttle], …] ascending; the throttle of the
    nearest point behind applies. The lap reference follows the average of
    the last valid laps. Beyond 1.3 laps without a pass (probable crash), it
    drives at the most cautious throttle of the map.
    """

    kind = "map"
    points: list[list[float]] = field(
        default_factory=lambda: [[0.0, 11], [0.3, 7], [0.45, 11], [0.7, 6], [0.85, 10]]
    )
    ref_lap_ms: int = 6500

    def __post_init__(self) -> None:
        super().__post_init__()
        self.points = sorted([[float(f), float(v)] for f, v in self.points])
        self._ref = float(self.ref_lap_ms)

    def reset(self) -> None:
        super().reset()
        self._ref = float(self.ref_lap_ms)

    def on_lap(self, laps: int, ms: int, neutralized: bool) -> None:
        super().on_lap(laps, ms, neutralized)
        if not neutralized and 0.6 * self._ref < ms < 1.4 * self._ref:
            self._ref = 0.8 * self._ref + 0.2 * ms

    def throttle(self, ctx: Context) -> float:
        if not self.points:
            return 0.0
        if ctx.since_cross_s is None:
            return self.points[0][1]
        frac = ctx.since_cross_s * 1000 / self._ref
        if frac > 1.3:
            return min(v for _, v in self.points)
        frac %= 1.0
        value = self.points[-1][1]
        for f, v in self.points:
            if f <= frac:
                value = v
        return value


# ---------------------------------------------------------------- corner speed

V_MAX = 4.2  # m/s at throttle 15 (virtual CU; a real car: set `v_max`, a test pins the sim value)
PAD_M = 0.12  # each corner is widened by this much: tolerates map smoothing and position error
SMOOTH_M = 0.10  # half-window of the curvature smoothing
BRAKE_PLAN = 0.8  # braking is planned at 80 % of what lifting off gives
HORIZON_S = 0.15  # the throttle is chosen to reach the target speed this far ahead
V_MIN = 0.3  # m/s, a target never asks the car to stall
F_MIN, F_MAX = 0.5, 1.2  # per-corner speed factor range; F_MAX is the default of the `f_max` parameter
# (1.2 = 1.44x the model's grip: raise it once a real car's grip is measured)
FALLBACK_HOLD_S = 1.0  # positions lost: for this long, never more throttle than the last driven value
F_UP, F_DOWN = 1.03, 0.92  # clean pass (at confidence CONF0) / off track
DRIVEN = 0.9  # a pass only teaches if the car kept at least this share of the target
CORNER_NS = 0.05  # m, spacing of the resampled track
# confidence per corner (0..1): the target is the learned limit minus a margin that shrinks as it grows
CONF0 = 0.5  # a corner not met yet
UNSURE = 0.06  # share of the limit taken off at confidence 0
CONF_UP = 0.12  # confidence regained by a clean pass (divided by 1 + earlier crashes there)
CONF_CRASH = 0.25  # confidence is multiplied by this after an off track
CONF_DRIFT = 0.03  # a pass slower than predicted
CRASH_CAP = 0.97  # the limit stays under this share of the lowest recorded crash speed (an off costs a marshal)
CRASH_PLAUSIBLE = 0.6  # a crash speed under this share of the corner's speed at factor 1 is not recorded
FORGIVE_PASSES, FORGIVE = 40, 1.01  # that many clean passes in a row since the last off there: the crash speed x this
WEEK_S = 7 * 86400.0  # saved confidence halves every week
HUMAN_BELOW = 0.9  # under this level the bot gets human imperfections
CHANGER_LEN_M = 0.8  # length over which a lane change shifts the car sideways
ARM_S = 10.0  # a lane change request that no changer answers is forgotten after this


def _in_zones(zones: list[tuple[float, float]], u: float) -> bool:
    return any((a <= u <= b) if a <= b else (u >= a or u <= b) for a, b in zones)


def _conf(value: Any) -> float:
    """A position's confidence 0..1 (track.positions `conf`); absent or invalid = sure."""
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value == value
    return max(0.0, min(1.0, float(value))) if ok else 1.0


def blocked_by_stopped_car(ctx: "Context") -> bool:
    """Top-priority safety rule of the map pilots: a car stopped (slower than STOP_V) or off the track
    (marshalled; lying where its `blocks` lanes say when known, else in its own lane), strictly ahead within
    STOP_GAP_M in our lane, or anywhere ahead in a single-file zone we
    are in or entering, means full stop (throttle 0), whatever the risk, level or strategy. It resumes by
    itself once that car moves away or leaves. Others are the session's participants (the manager's
    filter); a stale or doubtful position is no reason to stop."""
    pos, geo = ctx.pos, ctx.geometry
    if not pos or not geo or not ctx.others or pos.get("age_ms", 0) > POS_MAX_AGE_MS:
        return False
    length, s = _unit_length(geo), pos.get("s")
    if not length or isinstance(s, bool) or not isinstance(s, (int, float)):
        return False
    fin = geo.get("finish") if isinstance(geo.get("finish"), (int, float)) else 0.0
    zones = [((z[0] - fin) % 1.0, (z[1] - fin) % 1.0) for z in geo.get("single_file") or ()
             if isinstance(z, (list, tuple)) and len(z) == 2 and all(isinstance(v, (int, float)) for v in z)]
    entering = bool(zones) and (_in_zones(zones, s) or any((a - s) % 1.0 <= STOP_ZONE_LOOK_M / length for a, _ in zones))
    for o in ctx.others:
        os_, v = o.get("s"), o.get("v")
        if isinstance(os_, bool) or not isinstance(os_, (int, float)):
            continue
        if o.get("age_ms", 0) > POS_MAX_AGE_MS or _conf(o.get("conf")) < MIN_CONF:
            continue
        if not (o.get("off") or (isinstance(v, (int, float)) and v == v and v < STOP_V)):
            continue  # moving, or its speed is unknown
        gap = ((os_ - s) % 1.0) * length  # strictly ahead along the track, never symmetric
        if gap == 0.0 and o.get("slot", 0) < ctx.slot:
            gap = 1e-6  # an exact tie: the lower slot is ahead
        if gap <= 0:
            continue
        blocks = o.get("blocks") if o.get("off") else None  # where an off car lies, when known (sim)
        if isinstance(blocks, list) and not blocks:
            continue  # thrown off the road: in nobody's way
        mine = 1 if pos.get("lane") == 1 else 0
        if (mine in blocks if isinstance(blocks, list) else o.get("lane", 0) == mine) and gap <= STOP_GAP_M:
            return True
        if entering and _in_zones(zones, os_) and gap <= STOP_ZONE_RANGE_M:
            return True
    return False


def _unit_length(geometry: dict[str, Any]) -> float | None:
    """Centre line length in m from `length_m` (number, or [lane 0, lane 1]); None if unusable."""
    raw = geometry.get("length_m")
    vals = raw if isinstance(raw, (list, tuple)) else [raw]
    if not vals or not all(isinstance(x, (int, float)) and not isinstance(x, bool)
                           and math.isfinite(x) and x > 0 for x in vals):
        return None
    return sum(vals) / len(vals)


def curvature(geometry: dict[str, Any]) -> dict[str, Any] | None:
    """Signed curvature (1/m, + = left) of the centre line, on equidistant samples.

    The shape is normalised ([0, 1]², y up); `length_m` gives the scale. Samples are
    indexed by the fraction of the path from the first point (arc length).
    """
    try:
        pts = [(float(x), float(y)) for x, y in geometry["points"]]
        length = _unit_length(geometry)
        if length is None or len(pts) < 8:
            return None
        cum = [0.0]
        for i in range(len(pts)):
            a, b = pts[i], pts[(i + 1) % len(pts)]
            cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
        if cum[-1] <= 0:
            return None
        k = length / cum[-1]  # m per normalised unit
        n = max(120, min(1200, round(length / CORNER_NS)))
        ds = length / n
        xs, ys, j = [], [], 0
        for t in range(n):
            target = cum[-1] * t / n
            while cum[j + 1] < target:
                j += 1
            a, b = pts[j], pts[(j + 1) % len(pts)]
            f = (target - cum[j]) / (cum[j + 1] - cum[j]) if cum[j + 1] > cum[j] else 0.0
            xs.append((a[0] + f * (b[0] - a[0])) * k)
            ys.append((a[1] + f * (b[1] - a[1])) * k)
        head = [math.atan2(ys[(i + 1) % n] - ys[i - 1], xs[(i + 1) % n] - xs[i - 1]) for i in range(n)]
        kap = [((head[(i + 1) % n] - head[i - 1] + math.pi) % (2 * math.pi) - math.pi) / (2 * ds)
               for i in range(n)]
        half = max(1, round(SMOOTH_M / ds))
        kap = [sum(kap[(i + d) % n] for d in range(-half, half + 1)) / (2 * half + 1) for i in range(n)]
        off = geometry.get("lane_offset")
        off = float(off) * k if isinstance(off, (int, float)) and math.isfinite(off) and off > 0 else 0.0
        finish = geometry.get("finish")
        finish = float(finish) if isinstance(finish, (int, float)) and math.isfinite(finish) else 0.0
        chg = [float(c) % 1.0 for c in geometry.get("changers") or []
               if isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c)]
        cl = geometry.get("changer_len_m")
        cl = float(cl) if isinstance(cl, (int, float)) and not isinstance(cl, bool) and 0.1 <= cl <= 5 else CHANGER_LEN_M
        return {"n": n, "ds": ds, "length": length, "kappa": kap, "lane_off": off, "finish": finish % 1.0,
                "changers": chg, "change_len": cl}
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None


def lane_curvature(kappa: list[float], lane_off: float, lane: int) -> list[float]:
    """|curvature| of lane 0 (left of the driving direction) or 1 (right)."""
    sign = 1.0 if lane == 0 else -1.0
    return [abs(k / (1 - sign * lane_off * k)) for k in kappa]


def segment_corners(kappa: list[float], enter: float, leave: float) -> tuple[list[int], list[range]]:
    """Corners = runs with |kappa| above `enter` (until it falls under `leave`); a change of
    sign starts a new corner. Returns the corner id of each sample (-1 = straight) and each
    corner's span of samples, widened by PAD_M."""
    n = len(kappa)
    cid = [-1] * n
    first: list[int] = []
    last: list[int] = []
    start = min(range(n), key=lambda j: abs(kappa[j]))  # begin on a straight
    sign = 0
    for t in range(n):
        j = (start + t) % n
        k = kappa[j]
        if sign == 0 and abs(k) > enter or sign and abs(k) > enter and (k > 0) != (sign > 0):
            sign = 1 if k > 0 else -1
            first.append(t)
            last.append(t)
            cid[j] = len(first) - 1
        elif sign and abs(k) < leave:
            sign = 0
        elif sign:
            last[-1] = t
            cid[j] = len(first) - 1
    return cid, [range(start + a, start + b + 1) for a, b in zip(first, last)]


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

    _src = None  # shape the tables were computed from (a cache: survives reset())
    _geo = None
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

    def arm_lane(self) -> None:
        """A lane change was requested: the next changer counts as a corner (the manager calls this)."""
        self._arm_req = True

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

    def _touch(self, key: tuple[int, int]) -> None:
        self._upd[key] = time.time()
        self._prof[key[0]] = None
        self._cc.clear()

    def _set_f(self, key: tuple[int, int], f: float) -> None:
        hi = max(1.0, min(self.f_max, 1.5))
        if key in self._crash:  # never back up to a crash speed (it is only forgiven slowly, see _good)
            ref = self._ref(key)
            if ref:
                f = min(f, CRASH_CAP * self._crash[key] / ref / self._gf)
        self._f[key] = max(F_MIN, min(hi, f))
        self._touch(key)

    def _good(self, key: tuple[int, int]) -> None:
        """A pass that ran at the target: more confidence, the limit up (less when confident or after crashes)."""
        c, n = self._conf.get(key, CONF0), self._ncrash.get(key, 0)
        self._since_off[key] = self._since_off.get(key, 0) + 1
        if key in self._crash and self._since_off[key] >= FORGIVE_PASSES:  # long clean: look a little higher
            self._crash[key] *= FORGIVE
            self._since_off[key] = 0
        step = (F_UP - 1) * (1 - 0.5 * max(0.0, (c - CONF0) / (1 - CONF0))) / (1 + n)
        self._conf[key] = min(1.0, c + CONF_UP / (1 + n))
        self._set_f(key, self._f.get(key, 1.0) * (1 + step))

    def _drift(self, key: tuple[int, int]) -> None:
        """A pass slower than predicted, or a slow lap blamed on this corner: a little less sure."""
        self._conf[key] = max(0.0, self._conf.get(key, CONF0) - CONF_DRIFT)
        self._touch(key)

    def _crashed(self, key: tuple[int, int], v: float | None) -> None:
        """Off track at `v` m/s: record it, limit under it, confidence down a lot (it regrows pass after pass).
        Not when another car had just hit us: that was not the corner's doing."""
        if self._hit_flag:
            return
        self._ncrash[key] = self._ncrash.get(key, 0) + 1
        self._since_off[key] = 0
        ref = self._ref(key)
        if v and ref and v < CRASH_PLAUSIBLE * ref:  # far under what the corner holds: not its grip (pushed, stalled)
            v = None
        if v is not None and v > 0:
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
        if not keys:
            return None
        return {"ncorners": len(self._spans), "nchangers": len(self._chg), "gf": round(self._gf, 4),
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
            if d["ncorners"] != len(self._spans) or d["nchangers"] != len(self._chg):
                return  # another track shape: nothing to reuse
            f, conf, crash, nc, upd = {}, {}, {}, {}, {}
            for e in d["corners"]:
                k = (int(e["lane"]), int(e["c"]))
                f[k] = max(F_MIN, min(1.5, float(e["f"])))
                conf[k] = max(0.0, min(1.0, float(e["conf"]) * d["decay"]))
                if e.get("crash"):
                    crash[k] = float(e["crash"])
                nc[k], upd[k] = int(e.get("n", 0)), float(e.get("t", 0))
            self._f, self._conf, self._crash, self._ncrash, self._upd = f, conf, crash, nc, upd
            self._gf, self._gdone = max(0.7, min(1.3, float(d.get("gf", 1.0)))), True
            self._prof = [None, None]
            self._cc.clear()
        except (KeyError, TypeError, ValueError):
            logger.warning("learned corners ignored: unreadable")

    # ------------------------------------------------------------ tables

    def _prepare(self, geo: dict[str, Any]) -> None:
        key = (id(geo), self.a_lat, self.margin_pct, self.cap, self._vm, self._tb)
        if key == self._key:
            return
        self._key = key
        self._prof = [None, None]
        self._cc.clear()
        self._refc.clear()
        n, ds, kap = geo["n"], geo["ds"], geo["kappa"]
        enter = self.a_lat / self._vm ** 2  # where the nominal target is below top speed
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
            ak = lane_curvature(kap, geo["lane_off"], lane)
            kd = [max(ak[(i + d) % n] for d in range(-pad, pad + 1)) for i in range(n)]
            self._raw.append([math.sqrt(self.a_lat / max(k, 1e-6)) for k in kd])
        # changers: a lane change is an S bend, 2 x lane offset sideways over `change_len` (cosine blend)
        self._chg = [int(c * n) % n for c in geo["changers"]] if geo["lane_off"] > 0 else []
        self._chg_half = round(geo["change_len"] / 2 / ds) + pad + round(0.3 / ds)  # + the car settling
        self._chg_k = 4.93 * 2 * geo["lane_off"] / geo["change_len"] ** 2
        self._chg_ref = math.sqrt(self.a_lat / max(self._chg_k, 1e-6))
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
            value = base
            # the lap-average pace is usually too hot for a corner: right after losing the positions, hold
            # at most the last driven throttle (the car may be in a corner) instead of jumping to it
            if self._driven is not None and ctx.now - self._driven[0] <= FALLBACK_HOLD_S:
                value = min(value, self._driven[1])
        return max(0.0, min(math.floor(self.cap), value, 15.0))  # output() rounds: stay on a whole notch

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
        n, ds = geo["n"], geo["ds"]
        lane = 1 if pos.get("lane") == 1 else 0
        fi = ((s + geo["finish"]) % 1.0) * n
        v = self._speed(pos, fi * ds, ctx.now - pos.get("age_ms", 0) / 1000, geo["length"])
        off = bool(pos.get("off"))
        self._new_corner_offset(ctx, int(fi) % n, ds)
        self._observe(geo, lane, int(fi) % n, v, off, ctx.now)
        if off:
            self._u_prev = 0.0
            return 0.0
        prof = self._table(geo, lane)  # rebuilt if what was just learned changed it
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
        self._u_prev = max(0.0, min(float(self.cap), u, 15.0))
        return self._u_prev

    def _model(self, v: float, u: float, h: float) -> float:
        vss = self._vm * u / 15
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
        if edge:
            self._crash_t = now
        if self._arm_req:
            self._arm_req = False
            if self._chg:
                n = len(self._near)
                self._arm = min(range(len(self._chg)), key=lambda k: (self._chg[k] - i + self._chg_half) % n)
                self._arm_t, self._cin, self._cvmin = now, False, math.inf
        blamed = self._watch_changer(lane, i, v, edge, now)
        if edge and not blamed:
            corner = self._last_c if self._last_c is not None else self._nearest(i)
            if corner is not None:
                self._crashed((lane, corner), max(v, self._v_prev))
        if edge:
            self._off_lap = self._pass_off = True
        elif self._was_off and not off:
            self.relaunch()  # put back on the track: ramp up again
        self._was_off = off
        if not off:
            self._v_prev = v
        if self._last_c is not None and prof[i] > 0 and not self._following:
            key = (lane, self._last_c)
            self._lost[key] = self._lost.get(key, 0.0) + dt * max(0.0, 1 - v / prof[i])

    def _judge(self, key: tuple[int, int], vmin: float, target: float) -> None:
        """A finished pass of a corner or changer: at the target = clean, under it = a little less sure."""
        if not math.isfinite(target) or target <= 0:
            return
        r = vmin / target
        if r >= DRIVEN:
            self._good(key)
        elif r >= 0.6 and self.level >= HUMAN_BELOW and key in self._conf:  # moving, but not at the limit
            self._drift(key)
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


PROFILES: dict[str, type[Profile]] = {
    p.kind: p for p in (ConstantProfile, TargetLapProfile, RivalProfile, MapProfile, CornersProfile)
}

PROFILE_LABELS = {
    "constant": "Constant throttle",
    "target": "Target pace",
    "map": "Throttle map",
    "rival": "Rival",
    "corners": "Corner speed (map)",
}


def profile_from_dict(data: dict[str, Any]) -> Profile:
    data = dict(data)
    kind = data.pop("kind", "constant")
    cls = PROFILES.get(kind)
    if cls is None:
        raise ValueError(f"unknown profile: {kind}")
    names = set(cls.__dataclass_fields__)
    unknown = set(data) - names
    if unknown:
        raise ValueError(f"unknown parameters for {kind}: {', '.join(sorted(unknown))}")
    return cls(**data)
