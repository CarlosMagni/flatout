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

from ..config import SafetyConfig

logger = logging.getLogger(__name__)

MIN_CONF = 0.3  # below this a car's own position (`conf`) is too doubtful to drive on
# ... and another car's, to follow it or stop for it. Lower: the IMU fusion tells a car just put back at 0.25 at most until
# it has done its turns, right to 0.06-0.2 m. Ignored, it was run into: 13 of the 18 contacts of 2026-12-22 (evening)
OTHER_CONF = 0.2
# what a confidence means in metres: conf = 1 - sigma / CONF_SIGMA_M (the IMU fusion's `conf_sigma_lo_m` default), so
# MIN_CONF is a position known to about +-1 m (one sigma), and a pilot can take its own place as that unsure
CONF_SIGMA_M = 1.5


def pos_sigma(conf: Any) -> float:
    """Standard deviation (m) of a position published with confidence `conf` (absent = sure)."""
    return CONF_SIGMA_M * (1.0 - _conf(conf))
CON_SHARE = 0.25  # a corner pass constrained (by traffic, the stop rule...) this share of the time is not judged
CON_EXPLAINS = 0.6  # a slow lap whose lost time is this much constrained time blames no corner
HIT_EXCUSE_S = 1.5  # an off track this soon after another car hit us records no crash speed
STOP_V = 0.15  # m/s: a car slower than this is stopped
STOP_GAP_M = 1.0  # a stopped car this close ahead in our lane: full stop
STOP_ZONE_LOOK_M = 1.5  # a single-file zone this close ahead counts as "entering it"
STOP_ZONE_RANGE_M = 3.0  # ... and a stopped car in it, up to this far ahead, stops us
POS_MAX_AGE_MS = 500  # positions older than this are not used to drive (profiles fall back)
MIN_MOVE = 5.0  # default of `min_move`: a throttle under this does not drive a real car, it brakes it


def moving(value: float, min_move: float, rising: bool | None = None) -> int:
    """The throttle 0..15 to send for `value`: 0, or one that moves the car (at least `min_move`). A real car does
    not drive under a threshold (about 5): 1-4 are not "slowly", they are a brake that keeps the motor humming.
    In between, the nearer of the two; `rising` (the throttle is going up / down) decides instead when given."""
    v = max(0, min(15, int(value + 0.5)))
    floor = min(15, math.ceil(min_move - 1e-9))
    if floor <= 1 or v == 0 or v >= floor:
        return v
    up = value >= min_move / 2 if rising is None else rising
    return floor if up else 0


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
    # race state, for the race brain (addons/bots: racelab_bots/brain.py); the other profiles ignore it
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
    safety: SafetyConfig = field(default_factory=SafetyConfig)  # racelab.toml's [safety]


@dataclass
class Profile:
    """Base: gradual start + periodic lane change."""

    kind = "base"
    ramp_s: float = 1.2  # throttle ramp-up at the start (avoids wheelspin / leaving the track)
    lane_every: int = 0  # change lane every N laps (0 = never)
    min_move: float = MIN_MOVE  # lowest throttle that drives the car: 1..min_move-1 are never sent (0 = no such threshold)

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
        if self.ramp_s > 0:  # the ramp starts at the lowest throttle that moves the car, not at 0
            base = min(value, max(0.0, self.min_move))
            value = base + (value - base) * min(1.0, t / self.ramp_s)
        return moving(value, self.min_move)  # round to nearest, .5 rounds up; never 1..min_move-1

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


# map helpers (the map pilots of extensions share them)

PAD_M = 0.12  # each corner is widened by this much: tolerates map smoothing and position error
SMOOTH_M = 0.10  # half-window of the curvature smoothing
CORNER_NS = 0.05  # m, spacing of the resampled track
HUMAN_BELOW = 0.9  # under this level the bot gets human imperfections
CHANGER_LEN_M = 0.8  # length over which a lane change shifts the car sideways


def _in_zones(zones: list[tuple[float, float]], u: float) -> bool:
    return any((a <= u <= b) if a <= b else (u >= a or u <= b) for a, b in zones)


def _conf(value: Any) -> float:
    """A position's confidence 0..1 (track.positions `conf`); absent or invalid = sure."""
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value == value
    return max(0.0, min(1.0, float(value))) if ok else 1.0


def maybe_same_lane(pos: dict[str, Any], other: dict[str, Any]) -> bool:
    """Is `other` in the lane of `pos`, as far as is known? A lane not known (`lane_known` false) reads 0, and may be either."""
    if pos.get("lane_known") is False or other.get("lane_known") is False:
        return True
    return other.get("lane", 0) == (1 if pos.get("lane") == 1 else 0)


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
        if o.get("age_ms", 0) > POS_MAX_AGE_MS or _conf(o.get("conf")) < OTHER_CONF:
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
        if (mine in blocks if isinstance(blocks, list) else maybe_same_lane(pos, o)) and gap <= STOP_GAP_M:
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
    `lanes`: per lane (0 left, 1 right) the signed curvature of its slot, `offs` its offset (m, + = left).
    `bends`: what the corners are cut from: the centre line's plus the most a slot adds to it.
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
        raw = geometry.get("lane_offsets")  # the slots' own offsets, where the map gives them
        raw = raw if raw and all(len(lane) == len(pts) for lane in raw) else None
        xs, ys, j = [], [], 0
        offs: list[list[float]] = [[], []]
        for t in range(n):
            target = cum[-1] * t / n
            while cum[j + 1] < target:
                j += 1
            a, b = pts[j], pts[(j + 1) % len(pts)]
            f = (target - cum[j]) / (cum[j + 1] - cum[j]) if cum[j + 1] > cum[j] else 0.0
            xs.append((a[0] + f * (b[0] - a[0])) * k)
            ys.append((a[1] + f * (b[1] - a[1])) * k)
            for lane in (0, 1) if raw else ():
                o0, o1 = raw[lane][j], raw[lane][(j + 1) % len(pts)]
                offs[lane].append((o0 + f * (o1 - o0)) * k)
        head = [math.atan2(ys[(i + 1) % n] - ys[i - 1], xs[(i + 1) % n] - xs[i - 1]) for i in range(n)]
        kap = [((head[(i + 1) % n] - head[i - 1] + math.pi) % (2 * math.pi) - math.pi) / (2 * ds)
               for i in range(n)]
        half = max(1, round(SMOOTH_M / ds))

        def smooth(a: list[float]) -> list[float]:
            return [sum(a[(i + d) % n] for d in range(-half, half + 1)) / (2 * half + 1) for i in range(n)]

        kap = smooth(kap)
        off = geometry.get("lane_offset")
        off = float(off) * k if isinstance(off, (int, float)) and math.isfinite(off) and off > 0 else 0.0
        if not raw:
            offs = [[off] * n, [-off] * n]
        # the bend of a slot that moves across the road, on top of the road's
        own = [smooth([(o[(i + 1) % n] - 2 * o[i] + o[i - 1]) / ds ** 2 for i in range(n)]) if raw else [0.0] * n
               for o in offs]
        lanes = [[c / (1 - w * c) + b for c, w, b in zip(kap, o, bend)] for o, bend in zip(offs, own)]
        bends = [max(c + a, c + b, key=abs) for c, a, b in zip(kap, *own)]
        finish = geometry.get("finish")
        finish = float(finish) if isinstance(finish, (int, float)) and math.isfinite(finish) else 0.0
        chg = [float(c) % 1.0 for c in geometry.get("changers") or []
               if isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c)]
        cl = geometry.get("changer_len_m")
        cl = float(cl) if isinstance(cl, (int, float)) and not isinstance(cl, bool) and 0.1 <= cl <= 5 else CHANGER_LEN_M
        return {"n": n, "ds": ds, "length": length, "kappa": kap, "lane_off": off, "lanes": lanes, "offs": offs,
                "bends": bends, "finish": finish % 1.0, "changers": chg, "change_len": cl}
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None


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




PROFILES: dict[str, type[Profile]] = {
    p.kind: p for p in (ConstantProfile, TargetLapProfile, RivalProfile, MapProfile)
}

PROFILE_LABELS = {
    "constant": "Constant throttle",
    "target": "Target pace",
    "map": "Throttle map",
    "rival": "Rival",
}

# Extensions (the "racelab.bots" entry point group, e.g. addons/bots: the race brain, its pilots, the learning)
# add their profile kinds to PROFILES / PROFILE_LABELS when imported (their ops and meta: their register(api)).
_loaded = False


def load_extensions() -> list[str]:
    """Import the installed bot extensions once (each registers its profile kinds); their names. One that
    fails to load is logged and left out: RaceLab runs with the built-in profiles."""
    global _loaded
    from importlib.metadata import entry_points
    eps = list(entry_points(group="racelab.bots"))
    if not _loaded:
        _loaded = True
        for ep in eps:
            try:
                ep.load()
            except Exception:  # an optional extension never takes the app down
                logger.exception("bot extension %s could not be loaded", ep.name)
    return [ep.name for ep in eps]


DEFAULT_PROFILE = {"kind": "brain", "pilot": "mpc"}  # what a bot slot drives with until told otherwise


def default_profile() -> Profile:
    """The default AI of a bot slot: the race brain with the predictive pilot (the bots extension); without the
    extension (or numpy), the plain constant throttle."""
    try:
        return profile_from_dict(DEFAULT_PROFILE)
    except (ValueError, ImportError):
        return ConstantProfile()


def profile_from_dict(data: dict[str, Any]) -> Profile:
    data = dict(data)
    kind = data.pop("kind", "constant")
    if kind not in PROFILES:
        load_extensions()
    cls = PROFILES.get(kind)
    if cls is None:
        raise ValueError(f"unknown profile: {kind}")
    names = set(cls.__dataclass_fields__)
    unknown = set(data) - names
    if unknown:
        raise ValueError(f"unknown parameters for {kind}: {', '.join(sorted(unknown))}")
    return cls(**data)
