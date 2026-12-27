"""Race brain (profile kind "brain"): a pilot, a lane planner, a pit planner and a small arbiter.

- PILOT: the throttle, from a driving model of the `PILOTS` registry ("corners" by default, "target",
  "mpc", or "copy": a person's reference lap, bots/copy_pilot.py). In the pit lane it obeys the pit
  plan: capped at `pit.throttle`, 0 at the stop until the tank is full, then out at the cap.
- LANE PLANNER: the lane to be on after the next changer. `keep`; `fastest` (clean lap time per
  lane, hysteresis); `overtake` (a slower car close ahead in our lane and the other lane free
  alongside, otherwise like `fastest`); `alternate` (every N laps, for tests).
- PIT PLANNER: measures the fuel used per lap from cars[].fuel. `auto` pits when the fuel left after
  the next lap would be under `reserve_laps` laps of it (never on the last lap(s), never twice within
  `min_laps`); `now` pits once per session; `off`. Only with the CU's fuel mode and pit lane on.
- ARBITER: the manager's safety gates come first and are untouched (a gated car gets 0 whatever
  this says), then pit > manual request > overtake > fastest > alternate > keep. It sends at most one
  lane request per lane changer / pit entry pass, between `d_min_m` (+ `latency_s` of travel) and
  `d_max_m` before it, never in the pit lane, and says what it is doing (`status`).

Lane and pit moves need fresh positions (with the speed `v`) and a track map in metres; without them
the brain never guesses where the car is: it only drives (the pilot falls back like `corners` does)
and its intent says why. Geometry `changers` / `pit` are fractions along the drawn path; positions'
`s` and the `pit.zone` override are fractions from the finish line (s = path - finish).
"""

from __future__ import annotations

import importlib
import logging
import math
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from racelab.bots.profiles import (MIN_CONF, OTHER_CONF, PROFILE_LABELS, PROFILES, Context, TargetLapProfile, _conf, maybe_same_lane, moving,
                                   pos_sigma)

from .corners import CornersProfile

logger = logging.getLogger(__name__)

FUEL_FULL = 15  # the CU's tank scale (cars[].fuel)
SWITCH_M = 1.0  # road a lane change takes (sim lane_switch_m)
STRETCH_SAMPLES = 2  # clean timings per lane before a stretch is judged by the clock instead of the map
# before that, a lane is worth a change when its path is this much shorter: it is the inside of the corners, so half of it
# at most comes back as time, and a change costs its share. Real cars, 2026-12-21 and 22: 6 % shorter lost 0.1 s, 8 % won 0.2 s
SHORTER_PCT = 7.0
TWISTY_MPS = 1.7  # what turns `merge_s` into metres while the lanes are compared by their length: the pace between two corners
PIT_EASE_M = 5.0  # ease off this far before the switch point ahead of a close pit entry
PIT_AFTER_M = 0.05  # a pit request may follow the previous switch point this closely
REARM_M = 0.3  # a changer / pit entry counts as passed once this far behind the car (position jitter)
WINDOW_MIN_M = 0.5  # the request window is never narrower than this (a fast car, a slow tick)
PIT_NOW_LAPS = 2  # a "pit now" that could not be honoured (entry missed) is dropped after this many laps
SLOW_LAP = 1.5  # a lap this much slower than the best clean one (a stop, a crash) does not count for the fuel per lap
HOLD_MAX_S = 6.0  # a request is held (the button kept down) until its switch point is passed, at most this long
# ... and `past_m` further: the place told runs up to 0.5 m ahead of the car. Real cars, 2026-12-22: let go once the car had really passed
# the changer's mark, 151 requests in 170 changed lane; before it, 18 in 130. Up again NEXT_M before the next switch point (a pit entry),
# where a car at v m/s is LET_GO_S x v further once the release got through
NEXT_M, LET_GO_S = 0.2, 0.3
PIT_BLIND_STOP_S = 0.5  # pit lane without a usable position: stop this long after the CU's pit flag
EXPLORE_LAPS = 2  # `fastest`: clean laps on a lane before trying, then judging, the other one
CRASH_RATIO = 1.25  # a lap this much slower than the lane's best is an incident: it teaches nothing
SLOWER_MPS = 0.2  # `overtake`: the car ahead is slower than us by at least this much
HELD_M, HELD_MPS = 2.0, 0.3  # ... or this close and not running away while the pilot says it is held back: behind a car we
# drive at its speed, 1.2 m back, so "slower than us" and "within gap_m" were never true for long (live 2026-12-22: 102 of 173)

LANE_POLICIES = ("keep", "fastest", "overtake", "alternate")
PIT_POLICIES = ("off", "auto", "now", "ask")  # ask: only when told to (`request`), by a person or an agent
LANE_DEFAULTS: dict[str, Any] = {
    "policy": "keep", "every": 1, "past_m": 0.6, "gap_m": 0.8, "clear_m": 0.4, "hysteresis_pct": 2.0,
    "d_min_m": 0.15, "d_max_m": 2.0, "latency_s": 0.25,
    # s that a lane which ends in the other is held to cost. There the car crosses the other lane's rail, and its power drops: the
    # BMW's node went silent on 79 of 177 passes at 7.1 m on the lane that ends, 21 of 214 on the other (2026-12-21 to 23), and a
    # car that was silent brakes too early for the next corner. 0: only the length and the clock count, as before
    "merge_s": 0.4,
    # m after the line: the lane changers where it never asks to change lane (it goes straight on there and overtakes at the others). A car that
    # crosses over can stop on the piece with no current and nobody but a hand gets it out: bots, 2026-12-21 to 27, stopped so 38 times in 1130
    # changes of lane, 51 in 4637 straight passes; 13 in 201 at the worst changer (14 in 766 straight)
    "avoid_m": [],
}
AVOID_M = 0.3  # ... a changer this near one of them
PIT_DEFAULTS: dict[str, Any] = {
    "policy": "auto", "reserve_laps": 2.0, "last_laps": 1, "min_laps": 5, "throttle": 5,
    "max_stop_s": 12.0, "zone": None, "lane": None,
}
LIMITS = {  # key: (low, high, whole number)
    "every": (1, 50, True), "past_m": (0, 1.5, False), "gap_m": (0.1, 5, False), "clear_m": (0, 2, False),
    "hysteresis_pct": (0, 20, False), "d_min_m": (0, 2, False), "d_max_m": (0.2, 10, False),
    "latency_s": (0, 1, False), "merge_s": (0, 3, False), "reserve_laps": (0, 10, False), "last_laps": (0, 20, True),
    "min_laps": (0, 100, True), "throttle": (1, 15, True), "max_stop_s": (1, 60, False),
}


# ---------------------------------------------------------------- pilots


@dataclass(frozen=True)
class Pilot:
    """A driving model the brain can wrap. `make(**params)` returns an object with the profile
    interface: `output(ctx) -> 0..15`, `on_lap(laps, ms, neutralized)`, `reset()`, `relaunch()`,
    `to_dict()` (its parameters) and optionally `source` ("map" / "pace")."""

    make: Callable[..., Any] | None
    label: str  # English, the fallback of `label_key` (UI dictionary)
    label_key: str
    params: tuple[dict[str, Any], ...] = ()  # the few the UI shows: {key, label_key, min, max, scale?}
    reason: str | None = None  # why it cannot be used (a missing dependency...); None = available
    needs: tuple[str, ...] = ()  # inputs it drives from, else it falls back: positions, speed, map, reference

    def meta(self, name: str) -> dict[str, Any]:
        ok = self.reason is None and self.make is not None
        defaults = {k: v for k, v in self.make().to_dict().items() if k != "kind"} if ok else {}
        return {"name": name, "label": self.label, "label_key": self.label_key, "available": ok,
                "reason": self.reason, "params": [dict(p) for p in self.params], "needs": list(self.needs), "defaults": defaults}


def load_pilot(module: str) -> Pilot:
    """A pilot kept in its own module (racelab_bots/<module>.py, exposing `PILOT`): listed as not
    available, with the reason, when that module cannot be loaded (a missing dependency...)."""
    try:
        return importlib.import_module(f"{__package__}.{module}").PILOT
    except Exception as e:  # an optional pilot never takes the app down
        return Pilot(None, module, f"pilot.{module}.label", reason=f"{type(e).__name__}: {e}")


def pilots_meta() -> list[dict[str, Any]]:
    """The pilot choices for the UI (meta.pilots)."""
    return [p.meta(name) for name, p in PILOTS.items()]


# ---------------------------------------------------------------- helpers


def _fraction(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and 0 <= x <= 1


def _speed(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


def _lane_length(raw: Any, lane: int) -> float | None:
    """Metres of `lane` from `length_m` (a number, or [lane 0, lane 1]); None if unusable."""
    vals = list(raw) if isinstance(raw, (list, tuple)) else [raw]
    if not vals or not all(isinstance(x, (int, float)) and not isinstance(x, bool)
                           and math.isfinite(x) and x > 0 for x in vals):
        return None
    return float(vals[lane] if len(vals) > lane else vals[0])


def _section(name: str, given: Any, defaults: dict[str, Any], policies: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(given, dict):
        raise ValueError(f"{name}: object expected")
    unknown = set(given) - set(defaults)
    if unknown:
        raise ValueError(f"unknown parameters for brain {name}: {', '.join(sorted(unknown))}")
    out = {**defaults, **given}
    if out["policy"] not in policies:
        raise ValueError(f"{name}.policy: one of {', '.join(policies)}")
    for key, (lo, hi, whole) in LIMITS.items():
        if key in out:
            v = out[key]
            if isinstance(v, bool) or not isinstance(v, int if whole else (int, float)) or not lo <= v <= hi:
                raise ValueError(f"{name}.{key}: {'integer' if whole else 'number'} between {lo} and {hi} expected")
    if "avoid_m" in out and not (isinstance(out["avoid_m"], (list, tuple)) and all(_speed(m) for m in out["avoid_m"])):
        raise ValueError(f"{name}.avoid_m: a list of metres after the line expected")
    return out


# ---------------------------------------------------------------- the profile


_STRETCH_CACHE: dict[int, tuple[dict, Any]] = {}


def _stretch_lengths(geo: dict[str, Any] | None, a: float, b: float, finish: float) -> list[float] | None:
    """Length (m) of each lane from lap fraction `a` to `b` (positions' frame, from the finish line), from the
    drawn shape: the two offset polylines. None without a usable shape."""
    if not geo or not geo.get("points") or not isinstance(geo.get("lane_offset"), (int, float)):
        return None
    hit = _STRETCH_CACHE.get(id(geo))
    if hit is None or hit[0] is not geo:
        pts = [(float(x), float(y)) for x, y in geo["points"]]
        n = len(pts)
        lengths = geo.get("length_m")
        if n < 8 or not isinstance(lengths, (list, tuple)) or len(lengths) != 2:
            return None
        off = float(geo["lane_offset"])
        tan = []
        for k in range(n):
            (x0, y0), (x1, y1) = pts[k - 1], pts[(k + 1) % n]
            m = math.hypot(x1 - x0, y1 - y0) or 1.0
            tan.append(((x1 - x0) / m, (y1 - y0) / m))
        edges = []
        for sign in (1.0, -1.0):
            q = [(x - sign * off * ty, y + sign * off * tx) for (x, y), (tx, ty) in zip(pts, tan)]
            edges.append([math.dist(q[k], q[(k + 1) % n]) for k in range(n)])
        centre = [math.dist(pts[k], pts[(k + 1) % n]) for k in range(n)]
        total, run, mid = sum(centre), 0.0, []
        for c in centre:
            mid.append(((run + c / 2) / total - finish) % 1.0)
            run += c
        scale = [lengths[0] / sum(edges[0]), lengths[1] / sum(edges[1])]
        hit = (geo, (mid, [[e * scale[j] for e in edges[j]] for j in (0, 1)]))
        if len(_STRETCH_CACHE) > 8:
            _STRETCH_CACHE.clear()
        _STRETCH_CACHE[id(geo)] = hit
    mid, edges = hit[1]
    span = (b - a) % 1.0 or 1.0
    inside = [k for k, u in enumerate(mid) if (u - a) % 1.0 < span]
    return [sum(edges[j][k] for k in inside) for j in (0, 1)]


def _in_zone(zone: tuple[float, float], u: float) -> bool:
    a, b = zone
    return (a <= u <= b) if a <= b else (u >= a or u <= b)


@dataclass
class BrainProfile:
    """The race brain (module docstring). Not a `Profile` subclass: the throttle is the pilot's."""

    kind = "brain"
    pilot: str = "corners"  # the default of a bare {"kind": "brain"}; a bot slot's own default is brain + "mpc" (profiles.DEFAULT_PROFILE)
    pilot_params: dict[str, Any] = field(default_factory=dict)
    lane: dict[str, Any] = field(default_factory=dict)
    pit: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        entry = PILOTS.get(self.pilot)
        if entry is None:
            raise ValueError(f"unknown pilot: {self.pilot} ({', '.join(PILOTS)})")
        if entry.reason is not None or entry.make is None:
            raise ValueError(f"pilot {self.pilot} unavailable: {entry.reason}")
        if not isinstance(self.pilot_params, dict):
            raise ValueError("pilot_params: object expected")
        try:
            self._model = entry.make(**self.pilot_params)
        except TypeError as e:
            raise ValueError(f"pilot_params: {e}") from None
        self.pilot_params = {k: v for k, v in self._model.to_dict().items() if k != "kind"}
        self.lane = _section("lane", self.lane, LANE_DEFAULTS, LANE_POLICIES)
        self.pit = _section("pit", self.pit, PIT_DEFAULTS, PIT_POLICIES)
        if self.lane["d_min_m"] >= self.lane["d_max_m"]:
            raise ValueError("lane.d_min_m must be below lane.d_max_m")
        zone = self.pit["zone"]
        if zone is not None:
            if not (isinstance(zone, (list, tuple)) and len(zone) == 2 and all(map(_fraction, zone))
                    and zone[0] % 1.0 != zone[1] % 1.0):
                raise ValueError("pit.zone: [entry, exit] as lap fractions from the finish line, or null")
            self.pit["zone"] = [float(zone[0]) % 1.0, float(zone[1]) % 1.0]
        if isinstance(self.pit["lane"], bool) or self.pit["lane"] not in (None, 0, 1):
            raise ValueError("pit.lane: 0, 1 or null (either lane)")
        self._per_lap: float | None = None  # fuel per lap: a property of the car, kept across sessions
        self.reset()

    def to_dict(self) -> dict[str, Any]:
        d = {"kind": self.kind, **asdict(self)}
        if not d["lane"].get("avoid_m"):  # saved only where it is used: a RaceLab from before it refuses the whole profile (an update undone)
            d["lane"].pop("avoid_m", None)
        return d

    @property
    def source(self) -> str | None:
        """The pilot's: "map" / "pace" for corners (snapshot `drive`)."""
        return getattr(self._model, "source", None)

    # ------------------------------------------------------------ profile interface

    def reset(self) -> None:
        """New session (also E-STOP, reconnection): every plan is dropped; the fuel per lap is kept."""
        self._model.reset()
        self._ask: tuple[int, float] | None = None  # (point, metres to it) to request this tick
        self._now = self._asked_t = 0.0
        self._asked: tuple[int, float] | None = None  # the same, once sent: until that point is passed
        self._fuel: int | None = None  # last tank reading (fuel mode on), for the laps
        self._fuel_rose = False
        self._used = [0, 0]  # the session's clean laps: how many, fuel used over them
        self._lap_ms: list[int] = []  # recent clean laps (laps left in a timed session)
        self._seg: dict[str, Any] | None = None  # the stretch being timed (see _time_stretches)
        self._seg_times: dict[tuple[float, int], list[float]] = {}  # clean times per (stretch start, lane)
        self._lane_laps: tuple[list[int], list[int]] = ([], [])  # clean lap times per lane
        self._ticks = [0, 0]  # ticks on each lane this lap
        self._dirty = False  # this lap had an off track or missing positions: no lane timing
        self._lap_pit = False  # the CU's pit flag was on this lap: it teaches nothing
        self._lane: int | None = None  # last known lane
        self._alt: int | None = None  # alternate: the lane to reach
        self._manual: int | str | None = None  # one-shot lane change: lane to reach, "flip" until known
        self._pit_now = self.pit["policy"] == "now"  # one-shot pit stop ("now": once per session)
        self._pit_now_lap = 0  # crossings since it was asked: not chased for ever if the entry is missed
        self._fuel_lap: int | None = None  # the tank at the last crossing
        self._best_ms: int | None = None  # the best lap so far (a lap far slower had a stop: no fuel figure from it)
        self._last_pit_lap: int | None = None
        self._pit_phase: list[Any] | None = None  # in the pit lane: ["in" | "stop" | "out", since]
        self._warned = False
        self._said: tuple[str, dict[str, Any], str | None, str | None, str | None] = (
            "brain.intent.pace", {}, None, None, None)  # intent, args, next, lane_why, pit_why

    def relaunch(self) -> None:
        self._model.relaunch()

    def on_lap(self, laps: int, ms: int, neutralized: bool) -> None:
        pit, self._lap_pit = self._lap_pit, self._pit_phase is not None
        self._pit_now_lap += 1 if self._pit_now else 0
        self._model.on_lap(laps, ms, neutralized or pit)  # a lap with a pit stop teaches the pilot nothing
        if not (neutralized or pit or self._dirty):
            self._lap_ms = (self._lap_ms + [ms])[-5:]
            for lane in (0, 1):  # a lap timed on one lane (90 % of its ticks), not an incident
                times = self._lane_laps[lane]
                if self._ticks[lane] >= 0.9 * sum(self._ticks) > 0 and (not times or ms < CRASH_RATIO * min(times)):
                    times.append(ms)
                    del times[:-3]
        self._ticks, self._dirty = [0, 0], False
        if self._fuel is not None:  # fuel per lap over the session's clean laps (readings are whole units)
            # only laps driven through: a lap with a stop, a crash or a wait burns fuel standing (the tank follows the
            # throttle, not the distance) and made the bot want a stop at every lap
            self._best_ms = ms if neutralized or pit else min(self._best_ms or ms, ms)
            clean = not (neutralized or pit) and ms <= SLOW_LAP * self._best_ms
            if clean and self._fuel_lap is not None and self._fuel <= self._fuel_lap:
                self._used = [self._used[0] + 1, self._used[1] + self._fuel_lap - self._fuel]
                if self._used[0] >= 2 and self._used[1] > 0:
                    self._per_lap = self._used[1] / self._used[0]
            self._fuel_lap = self._fuel
        if self.lane["policy"] == "alternate" and laps % self.lane["every"] == 0 and self._lane is not None:
            self._alt = 1 - self._lane

    def take_lane_request(self) -> bool:
        """True once when a request is due now: the manager sends it through its lane path."""
        if self._ask is None:
            return False
        self._asked, self._ask, self._asked_t = self._ask, None, self._now
        return True

    def lane_held(self) -> bool:
        """The lane button must stay down: on the track it only acts while the car is over the changer's sensor,
        and a press sent up to 2 m before it (0.12 s long) is over a second or two too early. From the request
        until its switch point is passed (at most HOLD_MAX_S); the manager holds it on links that can."""
        return self._asked is not None and self._now - self._asked_t <= HOLD_MAX_S

    def request(self, what: str) -> None:
        """Manual one-shot, timed like the rest: "pit" = pit at the next pit entry, "lane" = change
        lane at the next changer. Dropped by `reset()` (new session, E-STOP)."""
        if what == "pit":
            if self.pit["policy"] == "off":
                raise ValueError("pit stops are off for this bot")  # off means never
            self._pit_now, self._pit_now_lap = True, 0
        elif what == "lane":
            self._manual = "flip"
        else:
            raise ValueError("brain request: 'pit' or 'lane'")

    def set_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """Live parameters (`bot.params`): applied in place, everything learned is kept.

        Known: `risk` (the MPC pilot's boldness: a number 0..1, or "auto" to let the pilot choose from
        its confidence and the race), `level` (0.5..1: scales every target speed) and `as_held` (the table pilot's:
        0 = corners as before .. 1 = as the car's drivers held them). Unknown keys and
        invalid values are refused (the caller — the RL strategist — must see a mistake, not a silent no-op)."""
        if not isinstance(params, dict):
            raise ValueError("params: object expected")
        applied: dict[str, Any] = {}
        for key, value in params.items():
            if key == "level":
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.5 <= value <= 1:
                    raise ValueError("level: number between 0.5 and 1 expected")
                self._model.level = float(value)
            elif key == "risk":
                if not hasattr(self._model, "risk"):
                    raise ValueError(f"pilot {self.pilot} has no live risk")
                if value != "auto" and (isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1):
                    raise ValueError("risk: 'auto' or a number between 0 and 1 expected")
                self._model.risk = value if value == "auto" else float(value)
            elif key == "as_held":
                if not hasattr(self._model, "as_held"):
                    raise ValueError(f"pilot {self.pilot} has no live as_held")
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
                    raise ValueError("as_held: number between 0 and 1 expected")
                self._model.as_held = float(value)
            else:
                raise ValueError(f"unknown live parameter: {key}")
            self.pilot_params[key] = getattr(self._model, key)
            applied[key] = self.pilot_params[key]
        return applied

    def real_car(self, on: bool = True) -> None:
        getattr(self._model, "real_car", lambda on: None)(on)

    def car_sections(self, sections: dict[str, Any] | None) -> None:
        getattr(self._model, "car_sections", lambda s: None)(sections)

    def arm_lane(self) -> None:
        """A lane change was requested (any source): the pilot slows for the changer if it can."""
        getattr(self._model, "arm_lane", lambda: None)()

    def export_learned(self) -> dict[str, Any] | None:
        return getattr(self._model, "export_learned", lambda: None)()

    def import_learned(self, data: dict[str, Any] | None, **kw: Any) -> None:
        getattr(self._model, "import_learned", lambda d, **k: None)(data, **kw)

    def output(self, ctx: Context) -> int:
        self._ask, self._now = None, ctx.now
        value = self._model.output(ctx)  # a pilot failure goes up to the manager's guard: throttle 0
        try:  # the brain's own caps (pit lane, easing for a pit entry) never leave a throttle that does not move the car
            return moving(self._arbiter(ctx, value), getattr(self._model, "min_move", 0.0), rising=True)
        except Exception:
            if not self._warned:
                logger.exception("race brain: planner failure, the pilot drives alone")
                self._warned = True
            self._ask = None
            self._said = (self._pilot_intent(), {"why": "brain.why.error"}, None, None, None)
            return min(value, self.pit["throttle"]) if ctx.in_pit else value

    # ------------------------------------------------------------ arbiter

    def _arbiter(self, ctx: Context, value: int) -> int:
        fuel = ctx.fuel if ctx.fuel_mode else None
        self._fuel_rose = fuel is not None and self._fuel is not None and fuel > self._fuel
        self._fuel = fuel
        if ctx.in_pit:
            self._lap_pit = True
            return self._pit_lane(ctx, value)
        if self._pit_phase is not None:  # out of the pit lane: the visit is over
            self._pit_phase, self._pit_now, self._last_pit_lap = None, False, ctx.laps
        view, why = self._view(ctx)
        if view is None:
            self._dirty = True
        else:
            self._lane = view["lane"]
            self._time_stretches(ctx, view)
            self._ticks[view["lane"]] += view["lane_known"]
            self._dirty = self._dirty or bool(ctx.pos.get("off"))
        lane_why = why or (None if view["changers"] else "brain.why.changers")
        pit_why = ("brain.why.fuel_mode" if not ctx.fuel_mode else "brain.why.pit_lane" if not ctx.pit_lane
                   else why or (None if view["zone"] else "brain.why.pit_zone"))
        if self._pit_now and (self._pit_now_lap or 0) > PIT_NOW_LAPS:
            self._pit_now = False  # two whole laps since it was asked and still not in: given up, not wanted at every lap
        pit_want = self.pit["policy"] != "off" and (self._pit_now or (self.pit["policy"] == "auto" and self._pit_due(ctx)))
        # which way a changer sends the car depends on the lane it is on: no wish from a lane or a place not known (live
        # 2026-12-22: half of the requests went out like that, any of them could take the car to the lane it wanted to leave)
        placed = view is not None and view["lane_known"] and _conf(ctx.pos.get("conf")) >= MIN_CONF
        target, intent = self._lane_target(ctx, view) if placed else (None, None)
        if hasattr(self._model, "lane_wish"):  # the pilot's auto risk: an overtake is wanted (or asked for)
            self._model.lane_wish = bool(view) and target is not None and target != view["lane"]
        side = self.pit["lane"]
        if side is None and (ctx.geometry or {}).get("pit_lane_from") in (0, 1):
            side = ctx.geometry["pit_lane_from"]  # the track map says which lane the pit entry is taken from
        if pit_want and side is not None and view:
            target, intent = side, None  # the pit entry is taken from that lane: get there, then stay
        occupied = False
        points = self._points(view, ctx.pit_lane) if view else []
        if self._asked is not None and view is not None:
            i, d0 = self._asked
            here = -1.0 if i >= len(points) else (view["s"] - points[i][0]) % 1.0 * view["length"]  # m since its switch point (nearly a lap: before it)
            after = min(((p - points[i][0]) % 1.0 * view["length"] for j, (p, _) in enumerate(self._points(view, True)) if j != i), default=99.0) if here >= 0 else 0.0  # (its pit entry is there whatever the CU says)
            past = 0.0 if pit_want else max(0.0, min(self.lane["past_m"], after - NEXT_M - LET_GO_S * view["v"]))  # (a pit entry has to be asked for in time)
            if here < 0 or past < here < view["length"] - d0 - REARM_M:
                self._asked = None  # passed: its next pass may be asked
        if points:
            ahead = sorted((((p - view["s"]) % 1.0) * view["length"], i, kind) for i, (p, kind) in enumerate(points))
            d, i, kind = ahead[0]
            since = view["length"] - ahead[-1][0]  # metres after the previous point
            if kind == "pit":
                want = pit_want and pit_why is None and (side is None or view["lane"] == side)
            else:
                lane_at = self._lane_at(view, d)  # the lane we will be on there, after the forced moves on the way
                want = target is not None and target != lane_at
                if want and not self._lets_through({**view, "lane": lane_at}, i):
                    want = False  # a one-way changer (the narrowing's exit) that does not take this lane
                if want and i not in view["exits"] and self._ends_single_file(view, points[i][0]):
                    want, occupied = False, True  # the switch would end inside a single-file zone
                if want and not (self._free(ctx, view, target, d) and (intent is None or intent[0] != "brain.intent.overtake"
                                                                       or self._gains(ctx, view, target))):
                    want, occupied = False, True
            lo = self.lane["d_min_m"] + view["v"] * self.lane["latency_s"]
            if kind == "pit" and since + d < lo + PIT_AFTER_M + REARM_M:
                lo = self.lane["d_min_m"]  # the pit entry right after another switch: the request goes as soon as it can
            d_now = d - view["v"] * ctx.pos.get("age_ms", 0) / 1000  # where the car is now, not when seen
            if (want and self._asked is None and (since >= REARM_M or kind == "pit") and not ctx.pos.get("off")
                    and lo <= d_now <= max(self.lane["d_max_m"], lo + WINDOW_MIN_M)):
                self._ask = (i, d)  # the distance as seen: the "passed" test above compares like with like
        if pit_want and pit_why is None and points and view:
            value = self._pit_pace(view, ahead, value)
        shown = "–" if ctx.fuel is None else ctx.fuel
        if pit_want:
            args = {"fuel": shown} if pit_why is None else {"fuel": shown, "why": pit_why}
            self._said = ("brain.intent.pit", args, "pit", lane_why, pit_why)
        elif target is not None and target != view["lane"]:
            key, args = intent or ("brain.intent.lane", {})
            if occupied:
                args = {**args, "why": "brain.why.occupied"}
            self._said = (key, args, "lane", lane_why, pit_why)
        else:
            active = getattr(self._model, "why", None) or (lane_why if self.lane["policy"] != "keep" or self._manual is not None else None) or (
                pit_why if self.pit["policy"] != "off" else None)
            self._said = (self._pilot_intent(), {"why": active} if active else {}, None, lane_why, pit_why)
        return value

    def _pit_pace(self, view: dict[str, Any], ahead: list, value: int) -> int:
        """A pit entry that follows another switch point so closely that its request cannot be sent in time at the
        current speed (the request window needs d_min + speed x latency): ease off through that stretch, so the
        second request (the pit's, after the lane change that reaches its lane) still gets sent. Only while a pit
        stop is wanted."""
        pits = [k for k, (_d, _i, kind) in enumerate(ahead) if kind == "pit"]
        if not pits or pits[0] > 1:
            return value
        k = pits[0]
        gap = ahead[k][0] - (ahead[k - 1][0] if k else 0.0)  # from the switch point before it (or from here)
        if gap >= 3.0 or ahead[0][0] > PIT_EASE_M or (k == 0 and ahead[0][0] < 0.2):
            return value
        # a request needs d_min + speed x latency of road: from the point before (or now) the speed must allow it
        v_ok = max(0.5, (gap - PIT_AFTER_M - self.lane["d_min_m"]) / max(self.lane["latency_s"], 0.05))
        return value if view["v"] <= v_ok else max(1, round(value * v_ok / view["v"]))

    def _view(self, ctx: Context) -> tuple[dict[str, Any] | None, str | None]:
        """The car on the map: lap fraction, lane, speed, metres per lap, and the points that take a
        lane request (changers, pit zone) as fractions from the line; (None, why) when unusable."""
        pos, geo = ctx.pos, ctx.geometry
        if not pos or not _fraction(pos.get("s")):
            return None, "brain.why.positions"
        if not _speed(pos.get("v")):
            return None, "brain.why.speed"
        if not geo:
            return None, "brain.why.map"
        lane = 1 if pos.get("lane") == 1 else 0
        length = _lane_length(geo.get("length_m"), lane)
        if length is None:
            return None, "brain.why.length"
        finish = geo.get("finish") if _fraction(geo.get("finish")) else 0.0
        raw = [c for c in geo.get("changers") or [] if _fraction(c)]
        moves = list(geo.get("changer_moves") or [])
        moves = moves if len(moves) == len(raw) else ["both"] * len(raw)  # one-way changers: to_left / to_right
        pairs = sorted(((c - finish) % 1.0, m) for c, m in zip(raw, moves))
        avoid = self.lane["avoid_m"]
        pairs = [(c, m) for c, m in pairs if all(abs((c * length - a + length / 2) % length - length / 2) > AVOID_M for a in avoid)]
        changers = [c for c, _ in pairs]
        zone = self.pit["zone"]
        pit = geo.get("pit")
        if zone is None and isinstance(pit, (list, tuple)) and len(pit) == 2 and all(map(_fraction, pit)):
            zone = [(pit[0] - finish) % 1.0, (pit[1] - finish) % 1.0]
        zones = [((z[0] - finish) % 1.0, (z[1] - finish) % 1.0) for z in geo.get("single_file") or ()
                 if isinstance(z, (list, tuple)) and len(z) == 2 and all(map(_fraction, z))]
        # a narrowing's exit switch lies inside its own single-file zone (the zone runs on to the end of the widening
        # road): it is how a car leaves the zone, never refused for that: the changers after a merge in the same zone
        # the real track's map has its merges but no switch_points (track.normalize_geometry): without them a lane that ends was not seen
        nodes = geo.get("switch_points") or [{"kind": "merge", "at": m["at"], "default": {m["from_lane"]: m["to_lane"]}} for m in geo.get("merges") or ()]
        merges = [(sp["at"] - finish) % 1.0 for sp in nodes
                  if isinstance(sp, dict) and sp.get("kind") == "merge" and _fraction(sp.get("at"))]
        forced = []  # forced moves (a merge, a crossover) the car goes through whatever it asks: (lap fraction, {lane: lane})
        for sp in nodes:
            if isinstance(sp, dict) and sp.get("kind") in ("merge", "swap") and _fraction(sp.get("at")):
                moved = {int(k): int(v) for k, v in (sp.get("default") or {}).items()
                         if str(k) in ("0", "1") and str(v) in ("0", "1") and int(k) != int(v)}
                if moved:
                    forced.append(((sp["at"] - finish) % 1.0, moved))
        exits = {i for i, c in enumerate(changers)
                 if any(_in_zone(z, c) and any(_in_zone(z, m) and (c - m) % 1.0 < 0.5 for m in merges) for z in zones)}
        return {"s": float(pos["s"]), "lane": lane, "lane_known": pos.get("lane_known") is not False, "v": float(pos["v"]), "length": length,
                "changers": changers, "zone": zone, "single_file": zones, "exits": exits, "forced": forced,
                "moves": [m for _, m in pairs]}, None

    @staticmethod
    def _lane_at(view: dict[str, Any], d: float) -> int:
        """The lane the car is on after the forced moves (a merge, a crossover) within the next `d` metres."""
        lane = view["lane"]
        for u, moved in sorted(view["forced"], key=lambda f: (f[0] - view["s"]) % 1.0):
            if 0 < (u - view["s"]) % 1.0 * view["length"] < d:
                lane = moved.get(lane, lane)
        return lane

    @staticmethod
    def _lets_through(view: dict[str, Any], i: int) -> bool:
        move = view["moves"][i] if i < len(view["moves"]) else "both"
        return move == "both" or (move == "to_left" and view["lane"] == 1) or (move == "to_right" and view["lane"] == 0)

    @staticmethod
    def _ends_single_file(view: dict[str, Any], at: float) -> bool:
        """A lane change at the changer `at` (lap fraction) lands inside a single-file zone: there the two
        lanes are one road, the change would put the car into whoever is there (SWITCH_M of road)."""
        end = (at + SWITCH_M / view["length"]) % 1.0
        return any((a <= u <= b) if a <= b else (u >= a or u <= b) for a, b in view["single_file"] for u in (at, end))

    @staticmethod
    def _points(view: dict[str, Any], pit_lane: bool) -> list[tuple[float, str]]:
        """The points that take a lane request, (lap fraction, "lane" | "pit"): the lane changers and,
        with the CU's pit lane on, the pit entry (a car armed there goes into the pit lane)."""
        points = [(c, "lane") for c in view["changers"]]
        if pit_lane and view["zone"]:
            points.append((view["zone"][0], "pit"))
        return points

    def _pilot_intent(self) -> str:
        if self.source != "map":
            return "brain.intent.stopped" if getattr(self._model, "why", None) == "pilot.why.no_tracking" else "brain.intent.pace"
        return "brain.intent.copy" if self.pilot == "copy" else "brain.intent.map"

    @property
    def status(self) -> dict[str, Any]:
        """What the brain does and why (snapshot `brain`): intent as an i18n key + args."""
        key, args, nxt, lane_why, pit_why = self._said
        return {"intent_key": key, "intent_args": args, "pilot": self.pilot,
                "lane_policy": self.lane["policy"], "pit_policy": self.pit["policy"], "next": nxt,
                "fuel_per_lap": None if self._per_lap is None else round(self._per_lap, 2),
                "lane_why": lane_why, "pit_why": pit_why,
                "pilot_why": getattr(self._model, "why", None),  # the pilot cannot do its best: a dictionary key
                "learned": getattr(self._model, "learned", None),  # what the pilot learnt (corners), else None
                "arm": getattr(self._model, "arm", None),  # which of two pilots drives this lap of a trial, else None
                # where the pilot is not sure right now: {corner, position, risk} 0..1 (None = not known), else None
                "confidence": getattr(self._model, "confidence", None)}

    # ------------------------------------------------------------ lane planner

    def _lane_target(self, ctx: Context, view: dict[str, Any]) -> tuple[int | None, tuple[str, dict] | None]:
        """The lane to be on after the next changer, and why; (None, None) = no wish."""
        lane = view["lane"]
        if self._manual == "flip":
            self._manual = 1 - lane
        if self._manual is not None:
            if self._manual != lane:
                return self._manual, ("brain.intent.lane", {})
            self._manual = None  # done
        policy = self.lane["policy"]
        if policy == "overtake":
            ahead = self._blocker(ctx, view, lane)
            if ahead is not None:
                return 1 - lane, ("brain.intent.overtake", {"slot": ahead[1]})
        if policy in ("fastest", "overtake"):
            best = self._stretch_best(ctx, view)
            if policy == "overtake" and best not in (None, lane) and self._blocker(ctx, view, best) is not None:
                best = None  # the quicker lane has the car we are passing on it: not back behind it
            if best is not None:
                return best, ("brain.intent.fastest", {"lane": best + 1})
        if policy == "alternate" and self._alt is not None:
            return self._alt, ("brain.intent.alternate", {"n": self.lane["every"]})
        return None, None

    def _stretch_best(self, ctx: Context, view: dict[str, Any]) -> int | None:
        """`fastest`, per stretch: the lane to be on from the next lane changer to the next decision point (the
        next changer, forced move or pit entry): the clearly shorter path, or the one measured faster there once both
        lanes have STRETCH_SAMPLES timings, with hysteresis towards the lane we will be on. None = no wish."""
        chg = view["changers"]
        if not chg:
            return None
        s, length = view["s"], view["length"]
        i = min(range(len(chg)), key=lambda k: (chg[k] - s) % 1.0)
        at = chg[i]
        stops = sorted({*chg, *(u for u, _ in view["forced"]), *([view["zone"][0]] if view["zone"] else [])})
        end = min((u for u in stops if (u - at) % 1.0 > 1e-6), key=lambda u: (u - at) % 1.0, default=at)
        here = self._lane_at(view, ((at - s) % 1.0) * length)  # the lane we will be on at that changer
        times = [self._seg_times.get((round(at, 4), lane), []) for lane in (0, 1)]
        margin, per_s = self.lane["hysteresis_pct"] / 100, 1.0
        if all(len(t) >= STRETCH_SAMPLES for t in times):
            cost = [min(t) for t in times]
        else:
            lens = _stretch_lengths(ctx.geometry, at, end, self._finish(ctx))
            if lens is None:
                return None
            cost, margin, per_s = list(lens), max(margin, SHORTER_PCT / 100), TWISTY_MPS
        for ending in next((moved for u, moved in view["forced"] if u == end), ()):
            cost[ending] += self.lane["merge_s"] * per_s
        other = 1 - here
        return other if cost[other] * (1 + margin) < cost[here] else here

    @staticmethod
    def _finish(ctx: Context) -> float:
        f = (ctx.geometry or {}).get("finish")
        return f if _fraction(f) else 0.0

    def _time_stretches(self, ctx: Context, view: dict[str, Any]) -> None:
        """Time the car through each stretch between two decision points on one lane (clean ones only)."""
        stops = sorted({*view["changers"], *(u for u, _ in view["forced"]), *([view["zone"][0]] if view["zone"] else [])})
        if not stops:
            return
        s = view["s"]
        k = max((j for j, u in enumerate(stops) if u <= s), default=len(stops) - 1)
        seg = self._seg
        if seg is not None and seg["k"] != k:
            if not seg["dirty"] and len(seg["lanes"]) == 1:
                lane = next(iter(seg["lanes"]))
                times = self._seg_times.setdefault((round(seg["at"], 4), lane), [])
                times.append(ctx.now - seg["t0"])
                del times[:-3]
            seg = None
        if seg is None:
            seg = self._seg = {"k": k, "at": stops[k], "t0": ctx.now, "lanes": set(), "dirty": self._seg is None}
        if view["lane_known"]:
            seg["lanes"].add(view["lane"])
        seg["dirty"] = seg["dirty"] or bool(ctx.pos.get("off")) or ctx.in_pit

    def _fastest(self, lane: int) -> int | None:
        # ponytail: best of the last 3 clean laps per lane; the pilot still learns in the first laps,
        # which favours the lane timed last: re-time the other lane every N laps if that bias matters
        here, there = self._lane_laps[lane], self._lane_laps[1 - lane]
        if len(here) < EXPLORE_LAPS:
            return None  # still timing this lane
        if len(there) < EXPLORE_LAPS:
            return 1 - lane  # time the other lane
        return 1 - lane if min(here) > min(there) * (1 + self.lane["hysteresis_pct"] / 100) else lane

    def _blocker(self, ctx: Context, view: dict[str, Any], lane: int) -> tuple[float, int] | None:
        """(metres to it, slot) of the closest car ahead on `lane`, None if there is none. On our own lane: one within
        `gap_m` and slower than us, or holding us back (HELD_M). On the other one: any within HELD_M, whatever its speed
        at this moment (it leaves each corner before us), and one whose lane is not known, which may be there."""
        best, own = None, lane == view["lane"]
        held = getattr(self._model, "_following", False)
        for o in ctx.others:
            v = o.get("v")
            if o.get("off") or not _fraction(o.get("s")) or not _speed(v) or _conf(o.get("conf")) < OTHER_CONF:
                continue  # (nor is one that nobody can place ahead of us: a car without a sensor is told standing where it was last put)
            ahead = ((o["s"] - view["s"]) % 1.0) * view["length"]
            if own:
                hit = o.get("lane_known") is not False and o.get("lane", 0) == lane and (
                    ahead <= self.lane["gap_m"] and v < view["v"] - SLOWER_MPS or held and ahead <= HELD_M and v <= view["v"] + HELD_MPS)
            else:
                hit = maybe_same_lane({"lane": lane}, o) and ahead <= HELD_M
            if hit and ahead > 0 and (best is None or ahead < best[0]):
                best = (ahead, o["slot"])
        return best

    def _gains(self, ctx: Context, view: dict[str, Any], lane: int) -> bool:
        """Is there more road ahead on `lane`? With a car ahead on each lane the bot changed at every changer."""
        here, there = self._blocker(ctx, view, view["lane"]), self._blocker(ctx, view, lane)
        return here is None or there is None or there[0] > here[0] + self.lane["clear_m"]

    def _free(self, ctx: Context, view: dict[str, Any], lane: int, d: float) -> bool:
        """No car on `lane` (nor one that may be there: a lane not known) within `clear_m` of us now, nor when we reach the
        changer `d` metres ahead."""
        t = d / max(view["v"], 0.3)
        for o in ctx.others:
            if not maybe_same_lane({**ctx.pos, "lane": lane}, o) or o.get("off") or not _fraction(o.get("s")):
                continue
            rel = ((o["s"] - view["s"] + 0.5) % 1.0 - 0.5) * view["length"]  # + = ahead of us
            v = o["v"] if _speed(o.get("v")) else view["v"]
            clear = self.lane["clear_m"] + (pos_sigma(o.get("conf")) if _conf(o.get("conf")) < MIN_CONF else 0.0)
            if min(abs(rel), abs(rel + (v - view["v"]) * t)) < clear:
                return False
        return True

    # ------------------------------------------------------------ pit planner

    def _pit_due(self, ctx: Context) -> bool:
        """`auto`: the fuel left after the next lap would be under `reserve_laps` laps of fuel."""
        per, fuel = self._per_lap, self._fuel
        if per is None or per <= 0 or fuel is None:
            return False  # still measuring (or no fuel mode)
        if self._last_pit_lap is not None and ctx.laps - self._last_pit_lap < self.pit["min_laps"]:
            return False
        left = self._laps_left(ctx)
        if left is not None and (left <= self.pit["last_laps"] or fuel >= left * per):
            return False  # the last lap(s), or enough fuel to finish
        return fuel - per < self.pit["reserve_laps"] * per

    def _laps_left(self, ctx: Context) -> float | None:
        if ctx.session_laps:
            return ctx.session_laps - ctx.laps
        if ctx.remaining_s is not None and self._lap_ms:
            return ctx.remaining_s * 1000 / (sum(self._lap_ms) / len(self._lap_ms)) + 1  # + the lap in progress
        return None

    def _pit_lane(self, ctx: Context, value: int) -> int:
        """In the pit lane (the CU's flag): to the stop at the pit throttle, 0 until the tank is full
        (or `max_stop_s`), then out at the pit throttle. No lane request in here."""
        now = ctx.now
        phase, since = self._pit_phase or ("in", now)
        refuel = ctx.fuel_mode and ctx.fuel is not None and ctx.fuel < FUEL_FULL
        if phase == "in" and not refuel:
            phase = "out"  # nothing to fill: drive through
        elif phase == "in" and self._at_stop(ctx, since):
            phase, since = "stop", now
        if phase == "stop" and (not refuel or now - since >= self.pit["max_stop_s"]):
            phase = "out"
        self._pit_phase = [phase, since]
        if phase == "stop":
            self._said = ("brain.intent.refuel", {"fuel": ctx.fuel}, None, None, None)
            return 0
        self._said = ("brain.intent.pit_lane", {}, None, None, None)
        return min(value, self.pit["throttle"])

    def _at_stop(self, ctx: Context, since: float) -> bool:
        """Time to stop: the CU is filling the tank, or the car reached the middle of the pit zone
        (without a usable position: PIT_BLIND_STOP_S after the CU's pit flag)."""
        if self._fuel_rose:
            return True
        view, _ = self._view(ctx)
        if view is None or view["zone"] is None:
            return ctx.now - since >= PIT_BLIND_STOP_S
        a, b = view["zone"]
        stop = (a + (b - a) % 1.0 / 2) % 1.0
        return (view["s"] - stop) % 1.0 < 0.5  # at or past the stop point


# a new pilot = one module exposing PILOT = Pilot(...) (it may import Pilot from here) plus one line
# below, e.g. "mpc": load_pilot("mpc") for racelab_bots/mpc.py; the UI lists it from meta.pilots, the manager
# needs nothing, and a module that cannot load (numpy missing) is listed as unavailable with the reason
_LAP_S = {"key": "target_ms", "min": 1, "max": 120, "scale": 0.001}  # stored in ms, shown in s
PILOTS: dict[str, Pilot] = {
    "corners": Pilot(CornersProfile, "Corner speed (map)", "profile.corners.label", (
        {"key": "a_lat", "label_key": "profile.a_lat", "min": 1, "max": 40},
        {"key": "margin_pct", "label_key": "profile.corner_margin", "min": 0, "max": 50},
        {"key": "cap", "label_key": "profile.cap", "min": 0, "max": 15},
        {**_LAP_S, "label_key": "profile.fallback_time"}), needs=("positions", "map")),
    "target": Pilot(TargetLapProfile, "Target pace", "profile.target.label", (
        {**_LAP_S, "label_key": "profile.target_time"},
        {"key": "start", "label_key": "profile.start", "min": 0, "max": 15},
        {"key": "min_value", "label_key": "profile.min", "min": 0, "max": 15},
        {"key": "max_value", "label_key": "profile.max", "min": 0, "max": 15})),
    "mpc": load_pilot("mpc"),
    "copy": load_pilot("copy_pilot"),
    "net": load_pilot("net"),
    "table": load_pilot("table"),
}

PROFILES[BrainProfile.kind] = BrainProfile  # type: ignore[assignment]  (duck-typed profile)
PROFILE_LABELS[BrainProfile.kind] = "Race brain"
