"""Virtual track: centerline (closed Catmull-Rom spline) and two lanes.

Frame: meters, y axis up, counter-clockwise racing direction. Lane 0 is
offset to the left of the centerline (inner side: shorter, but tighter in
left-hand corners), lane 1 to the right. Sample 0 is the finish line; a car's
"physical" position is the lap fraction along the centerline (independent of
the lane).

Two kinds of track:

- the **default** layout (`default_track()`, cached): the hand-drawn one;
- **generated** layouts (`Track(shape_seed=...)` / `track_for(seed)`, cached):
  a perturbed circle — closed and star-shaped by construction, hence smooth and
  never self-intersecting — with its lane changers placed on the two
  straightest stretches (never in the pit zone). Same scaling as the default:
  lane 0 measures `LAP_LENGTH`, the variety is in the corner shapes and sizes.
"""

from __future__ import annotations

import math
import random
from bisect import bisect_right
from dataclasses import dataclass, field
from functools import lru_cache

LANE_OFFSET = 0.06  # m, offset of each lane from the centerline
CAR_REAR_M = 0.15  # m from the guide to the rear of a 1:24 car (what slides out)
LAP_LENGTH = 18.0  # m, length of lane 0
A_MAX = 20.0  # m/s², max lateral acceleration before breaking away
N_SAMPLES = 3600  # centerline samples (≈ 5 mm)
GEOMETRY_POINTS = 200  # points returned to the UI
PLAN_CHORD_M = 0.03  # tangent window on an assembled plan (assembler.STEP_MM chords)
SMOOTH_M = 0.10  # half-window for curvature smoothing (m)
V_C_MAX = 99.0  # critical speed of a straight

# Lap fractions (centerline), all on straights: the default layout's changers and pit zone.
CHANGERS = (0.385, 0.60)
PIT = (0.87, 0.97)


def _arc(cx: float, cy: float, r: float, a0: float, a1: float, n: int) -> list[tuple[float, float]]:
    """Points of a circular arc (angles in degrees, n segments)."""
    angles = (math.radians(a0 + (a1 - a0) * k / n) for k in range(n + 1))
    return [(cx + r * math.cos(a), cy + r * math.sin(a)) for a in angles]


def _control_points() -> list[tuple[float, float]]:
    """Layout in m, counter-clockwise; the first point is the finish line.

    Pit straight at the bottom, big left-hand curve, an S, a right-hand
    hairpin, a second tight curve, the top straight, then the return along
    the left side.
    """
    pts = [(3.55, 0.0)]
    pts += _arc(3.8, 0.65, 0.65, -90, 90, 6)  # big left-hand curve (180°)
    pts += [(3.3, 1.35), (2.85, 1.12), (2.4, 1.08)]  # S
    pts += _arc(1.45, 1.46, 0.38, -90, -270, 6)  # right-hand hairpin
    pts += [(2.1, 1.84), (2.8, 1.84)]
    pts += _arc(3.45, 2.3, 0.46, -90, 90, 4)  # tight left-hand curve
    pts += [(2.6, 2.76), (1.6, 2.76)]
    pts += _arc(0.7, 2.1, 0.66, 90, 180, 3)
    pts += [(0.04, 1.4)]
    pts += _arc(0.7, 0.66, 0.66, 180, 270, 3)
    pts += [(1.6, 0.0)]
    return pts


def _generated_control_points(seed: int, n_points: int = 26) -> list[tuple[float, float]]:
    """A random closed layout: a circle perturbed by low harmonics.

    `r(θ) = 1 + Σ a_k cos(kθ + φ_k)`, k = 2..5, `a_k` up to 0.11: the curve stays
    star-shaped (r > 0), so the closed Catmull-Rom is smooth and never crosses itself.
    The seed fixes everything; different seeds give genuinely different corner sizes,
    counts and directions. The first point (θ = 0) is the finish line.
    """
    rng = random.Random(seed * 1000003 + 17)
    harmonics = [(k, rng.uniform(0.03, 0.11), rng.uniform(0.0, 2 * math.pi)) for k in (2, 3, 4, 5)]
    sx, sy = rng.uniform(0.85, 1.20), rng.uniform(0.85, 1.20)  # elongation of the loop
    pts = []
    for i in range(n_points):
        th = 2 * math.pi * i / n_points
        r = 1.0 + sum(a * math.cos(k * th + ph) for k, a, ph in harmonics)
        pts.append((sx * r * math.cos(th), sy * r * math.sin(th)))
    return pts


def _straightest_fractions(kappa: list[float], n: int) -> tuple[float, float]:
    """Two lap fractions, on the two straightest stretches: where the lane changers go.

    The window is ±2 % of the lap; candidates within 3 % of the finish line or inside
    the pit zone are skipped. The two picks are at least 25 % of a lap apart."""
    w = round(0.02 * n)
    zone = (PIT[0] - 0.02, PIT[1] + 0.02)
    scored = []
    for i in range(0, n, n // 100):
        u = i / n
        if u < 0.03 or u > 0.97 or zone[0] <= u <= zone[1]:
            continue
        score = max(abs(kappa[(i + d) % n]) for d in range(-w, w + 1))
        scored.append((score, i))
    scored.sort()
    first = scored[0][1]
    for _score, i in scored[1:]:
        d = abs(i - first) / n
        if min(d, 1.0 - d) >= 0.25:
            return tuple(sorted((first / n, i / n)))
    return CHANGERS  # unreachable with the current layout space; a safe fallback


def _generated_single_file(seed: int, kappa: list[float], n: int, changers: tuple[float, ...],
                           ) -> list[tuple[float, float, int | None]]:
    """0-2 single-file zones for a generated layout (so the strategist meets them in training): ±2 % of
    the lap on the straightest stretches, clear of the line, the changers, the pit zone and each other."""
    rng = random.Random(seed * 7919 + 5)
    want = rng.choice((0, 1, 1, 2))
    w = round(0.02 * n)
    scored = sorted((max(abs(kappa[(i + d) % n]) for d in range(-w, w + 1)), i) for i in range(0, n, n // 100))
    picked: list[float] = []
    for _score, i in scored:
        u = i / n
        if len(picked) >= want:
            break
        clear = [0.0, 1.0, *changers, *picked]
        if any(min(abs(u - c), 1 - abs(u - c)) < (0.05 if c in changers or c in (0.0, 1.0) else 0.12) for c in clear):
            continue
        if PIT[0] - 0.05 <= u <= PIT[1] + 0.05:
            continue
        picked.append(u)
    return [((u - 0.02) % 1.0, (u + 0.02) % 1.0, rng.choice((0, 1))) for u in sorted(picked)]


def _catmull_rom(points: list[tuple[float, float]], per_segment: int = 400) -> list[tuple[float, float]]:
    """Closed centripetal Catmull-Rom spline (no loop or cusp)."""
    n = len(points)
    out: list[tuple[float, float]] = []

    def dist(a: tuple[float, float], b: tuple[float, float]) -> float:
        return math.hypot(a[0] - b[0], a[1] - b[1]) ** 0.5

    for i in range(n):
        p0, p1, p2, p3 = (points[(i + k) % n] for k in (-1, 0, 1, 2))
        t0 = 0.0
        t1 = t0 + dist(p0, p1)
        t2 = t1 + dist(p1, p2)
        t3 = t2 + dist(p2, p3)
        for j in range(per_segment):
            t = t1 + (t2 - t1) * j / per_segment

            def mix(a, b, ta, tb):
                u = (t - ta) / (tb - ta)
                return (a[0] * (1 - u) + b[0] * u, a[1] * (1 - u) + b[1] * u)

            a1, a2, a3 = mix(p0, p1, t0, t1), mix(p1, p2, t1, t2), mix(p2, p3, t2, t3)
            out.append(mix(mix(a1, a2, t0, t2), mix(a2, a3, t1, t3), t1, t2))
    return out


def _resample(points: list[tuple[float, ...]], n: int) -> tuple:
    """Resample a closed curve into n equidistant points (arc length); returns x, y, any column after them, length."""
    m = len(points)
    cum = [0.0]
    for i in range(m):
        a, b = points[i], points[(i + 1) % m]
        cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    total = cum[-1]
    cols: list[list[float]] = [[] for _ in points[0]]
    j = 0
    for k in range(n):
        target = total * k / n
        while cum[j + 1] < target:
            j += 1
        a, b = points[j], points[(j + 1) % m]
        f = (target - cum[j]) / (cum[j + 1] - cum[j])
        for col, u, v in zip(cols, a, b):
            col.append(u + f * (v - u))
    return (*cols, total)


def _smooth(values: list[float], half: int) -> list[float]:
    """Cyclic moving average with half-window `half` (samples)."""
    n = len(values)
    ext = values[-half:] + values + values[:half]
    prefix = [0.0]
    for v in ext:
        prefix.append(prefix[-1] + v)
    width = 2 * half + 1
    return [(prefix[i + width] - prefix[i]) / width for i in range(n)]


@dataclass
class Lane:
    """A lane: samples indexed like those of the centerline."""

    length: float  # m
    s: list[float]  # arc length at point i (n+1 values, s[n] = length)
    vc: list[float]  # critical speed at point i (n values)
    changer_s: list[float]  # arc length of the lane changers
    pit_in: float  # arc lengths of the pit lane zone
    pit_stop: float
    pit_out: float
    slip_f: list | None = None  # slip tolerance factor per sample (room / reference room), assembled plans only
    held: list | None = None  # per sample: a guardrail on the outside, the car cannot leave there
    turn: list = field(default_factory=list)  # per sample: lane offset x curvature, > 0 = inner lane of a bend
    forced_s: list = field(default_factory=list)  # (arc length, {lane: lane}, kind): forced moves (merge, crossover)


class Track:
    """Precomputed geometry: two lanes, lane changers, pit lane zone.

    `shape_seed=None` builds the default layout; an int builds the generated
    layout of that seed (see the module docstring). `plan` = an assembled layout's shape
    (`assembler.build()["geometry"]`, metres) instead: the track as built, its finish line moved
    to sample 0, its own lane gap, changers and pit zone."""

    def __init__(self, shape_seed: int | None = None, plan: dict | None = None,
                 grip: float | None = None) -> None:
        # grip = max lateral acceleration (m/s²); read here, at build time (None = the module's A_MAX)
        self.grip = float(A_MAX if grip is None else grip)
        n = N_SAMPLES
        # zones where two cars cannot be side by side: (from, to, merging lane | None), centre-line lap
        # fractions (from > to: across the line); only an assembled plan has them
        self.single_file: list[tuple[float, float, int | None]] = []
        # forced moves of the slot network: (lap fraction, {lane: lane}, "merge" | "swap")
        self.forced: list[tuple[float, dict[int, int], str]] = []
        self.pit_from: int | None = None  # the lane the pit entry is taken from (assembled plans); None = either
        self.room: list | None = None  # per lane [[u, room_mm, held], ...] of an assembled plan
        self.room_ref = 159.5  # mm: a plain road's outside room plus one border
        self.finish = 0.0
        self.moves: list[str] = []  # per changer, where a car can go: to_left, to_right or both
        self.lane_offset = LANE_OFFSET
        self.slots = False
        self.pit = PIT
        if plan:
            self.lane_offset = float(plan["lane_offset"])
            # where the plan draws each slot (a hairpin's or a narrowing's come together), else side by side
            self.slots = bool(plan.get("lane_offsets"))
            offs = plan.get("lane_offsets") or [[s * self.lane_offset] * len(plan["points"]) for s in (1, -1)]
            *cols, length = _resample([(float(x), float(y), a, b) for (x, y), a, b in zip(plan["points"], *offs)], n)
            finish = float(plan.get("finish") or 0.0)
            shift = round(finish * n) % n
            xs, ys, *offs = [c[shift:] + c[:shift] for c in cols]
            h = length / n
            pit = [(u - finish) % 1.0 for u in plan.get("pit") or ()]
            moving = list(plan.get("single_file_merging") or [])
            for k, z in enumerate(plan.get("single_file") or ()):
                if len(z) == 2:
                    self.single_file.append(((z[0] - finish) % 1.0, (z[1] - finish) % 1.0,
                                             moving[k] if k < len(moving) else None))
            # ponytail: a pit zone across the finish line keeps the default zone (no wrap in the physics)
            if len(pit) == 2 and pit[0] < pit[1]:
                self.pit = tuple(pit)
        else:
            raw = _control_points() if shape_seed is None else _generated_control_points(shape_seed)
            xs, ys, length = _resample(_catmull_rom(raw), n)
            # scaling: lane 0 (inner, total turning of 2π) measures LAP_LENGTH
            k = (LAP_LENGTH + 2 * math.pi * LANE_OFFSET) / length
            xs, ys, h = [x * k for x in xs], [y * k for y in ys], length * k / n
            offs = [[LANE_OFFSET] * n, [-LANE_OFFSET] * n]

        tx, ty = [], []
        # a plan is a polyline (25 mm chords in the curves): tangents over a chord, or the inner lane zigzags
        w = max(1, round(PLAN_CHORD_M / h)) if plan else 1
        for i in range(n):
            dx, dy = xs[(i + w) % n] - xs[i - w], ys[(i + w) % n] - ys[i - w]
            m = math.hypot(dx, dy)
            tx.append(dx / m)
            ty.append(dy / m)
        kappa = []
        for i in range(n):
            a = math.atan2(ty[i - 1], tx[i - 1])
            b = math.atan2(ty[(i + 1) % n], tx[(i + 1) % n])
            kappa.append(((b - a + math.pi) % (2 * math.pi) - math.pi) / (2 * h))
        kappa = _smooth(kappa, round(SMOOTH_M / h))

        self.n = n
        self.shape_seed = shape_seed
        if plan:
            chg = [(float(u) - finish) % 1.0 for u in plan.get("changers") or ()]
            self.finish = finish
            if plan.get("pit_lane_from") in (0, 1):
                self.pit_from = plan["pit_lane_from"]
            if plan.get("room"):
                self.room, self.room_ref = plan["room"], float(plan.get("room_ref_mm") or 159.5)
            moves = list(plan.get("changer_moves") or [])
            moves = moves if len(moves) == len(chg) else ["both"] * len(chg)
            order = sorted(range(len(chg)), key=chg.__getitem__)
            self.changers = tuple(chg[i] for i in order)
            self.moves = [moves[i] for i in order]
            for sp in plan.get("switch_points") or ():
                if isinstance(sp, dict) and sp.get("kind") in ("merge", "swap"):
                    moved = {int(k): int(v) for k, v in (sp.get("default") or {}).items()
                             if k in (0, 1, "0", "1") and v in (0, 1, "0", "1") and int(k) != int(v)}
                    if moved:
                        self.forced.append(((float(sp["at"]) - finish) % 1.0, moved, sp["kind"]))
        else:
            self.changers = CHANGERS if shape_seed is None else _straightest_fractions(kappa, n)
        self.lanes = tuple(self._lane(xs, ys, tx, ty, kappa, o, k) for k, o in enumerate(offs))
        if shape_seed is not None and not plan:
            self.single_file = _generated_single_file(shape_seed, kappa, n, self.changers)
        self._xs, self._ys = xs, ys
        self._geometry: dict | None = None

    def _room_samples(self, lane: int) -> tuple[list[float], list[bool]]:
        """Per centre-line sample: the slip tolerance factor (room outside the slot over the reference room,
        clamped to 0.25..2) and the guardrail flag, from the plan's `room` points (path fractions)."""
        pts = sorted(((float(u) - self.finish) % 1.0, float(r), bool(h)) for u, r, h in self.room[lane])
        if not pts:
            return [1.0] * self.n, [False] * self.n
        us = [p[0] for p in pts]
        factors, held = [], []
        for i in range(self.n):
            a = pts[bisect_right(us, i / self.n) - 1]  # the points are where it changes by 3 mm or more: hold until the next
            factors.append(max(0.25, min(2.0, a[1] / self.room_ref)))
            held.append(a[2])
        return factors, held

    def _lane(self, xs, ys, tx, ty, kappa, off: list[float], lane_index: int = 0) -> Lane:
        n = self.n
        lx = [xs[i] - off[i] * ty[i] for i in range(n)]  # left normal = (-ty, tx)
        ly = [ys[i] + off[i] * tx[i] for i in range(n)]
        s = [0.0]
        for i in range(n):
            s.append(s[-1] + math.hypot(lx[(i + 1) % n] - lx[i], ly[(i + 1) % n] - ly[i]))
        vc = []
        h = s[-1] / n
        w = max(1, round(SMOOTH_M / h))
        own = _smooth([(off[(i + w) % n] - 2 * off[i] + off[i - w]) / (w * h) ** 2 for i in range(n)], w) \
            if self.slots else [0.0] * n  # the bend of a slot that moves across the road
        for k, offset, b in zip(kappa, off, own):
            k_lane = abs(k / (1 - offset * k) + b)  # curvature of the offset line
            vc.append(min(V_C_MAX, math.sqrt(self.grip / k_lane)) if k_lane > 1e-6 else V_C_MAX)
        lane = Lane(s[-1], s, vc, [], 0.0, 0.0, 0.0)
        lane.turn = [offset * k for offset, k in zip(off, kappa)]

        def at(u: float) -> float:
            i = int(u * n)
            return s[i] + (u * n - i) * (s[i + 1] - s[i])

        lane.changer_s = [at(u) for u in self.changers]
        if self.room is not None:
            lane.slip_f, lane.held = self._room_samples(lane_index)
            # what slides out is the rear, still CAR_REAR_M behind the guide: leaving a bordered corner for a bare
            # stretch, it keeps the corner's room that far (else a normal exit slide deslots at the first bare mm)
            k = max(1, round(CAR_REAR_M / (s[-1] / n)))
            f = lane.slip_f
            lane.slip_f = [max(f[(i - j) % n] for j in range(k + 1)) for i in range(n)]
        lane.forced_s = [(at(u), moved, kind) for u, moved, kind in self.forced]
        lane.pit_in, lane.pit_out = at(self.pit[0]), at(self.pit[1])
        lane.pit_stop = at((self.pit[0] + self.pit[1]) / 2)
        return lane

    def locate(self, lane: int, s: float) -> int:
        """Index of the lane sample just before arc length `s`."""
        return min(bisect_right(self.lanes[lane].s, s) - 1, self.n - 1)

    def fraction(self, lane: int, s: float) -> float:
        """Physical position (centerline lap fraction) of the lane's arc length `s`."""
        ln = self.lanes[lane]
        i = self.locate(lane, s)
        return (i + (s - ln.s[i]) / (ln.s[i + 1] - ln.s[i])) / self.n

    def arc(self, lane: int, u: float) -> float:
        """Arc length on the lane of the physical position `u` (lap fraction)."""
        ln = self.lanes[lane]
        i = int(u * self.n) % self.n
        return ln.s[i] + (u * self.n - i) * (ln.s[i + 1] - ln.s[i])

    def zone_at(self, u: float) -> int | None:
        """Index of the single-file zone the centre-line fraction `u` is in, else None."""
        for k, (a, b, _m) in enumerate(self.single_file):
            if (a <= u <= b) if a <= b else (u >= a or u <= b):
                return k
        return None

    def zone_near(self, u: float, ahead: float) -> bool:
        """In a single-file zone at `u`, or one starts within `ahead` (lap fraction) in front of it."""
        return self.zone_at(u) is not None or any((a - u) % 1.0 <= ahead for a, _b, _m in self.single_file)

    def geometry(self) -> dict:
        """Drawing for the UI: centerline normalized into [0, 1]². Built once, do not modify."""
        if self._geometry is None:
            self._geometry = self._build_geometry()
        return self._geometry

    def _build_geometry(self) -> dict:
        xs, ys = self._xs, self._ys
        x0, y0 = min(xs), min(ys)
        size = max(max(xs) - x0, max(ys) - y0)
        step = self.n // GEOMETRY_POINTS
        return {
            "length_m": [round(ln.length, 3) for ln in self.lanes],
            "points": [[round((xs[i] - x0) / size, 4), round((ys[i] - y0) / size, 4)]
                       for i in range(0, self.n, step)],
            "lane_offset": round(self.lane_offset / size, 5),
            "changers": list(self.changers),
            "changer_moves": list(self.moves) or ["both"] * len(self.changers),
            "pit_lane_from": self.pit_from,
            "switch_points": [{"at": round(u, 5), "kind": kind, "default": {**{0: 0, 1: 1}, **moved}, "switched": None,
                               "sensor_at": None, "sensor_estimated": False} for u, moved, kind in self.forced],
            "merges": [{"at": round(u, 5), "from_lane": a, "to_lane": b}
                       for u, moved, kind in self.forced if kind == "merge" for a, b in moved.items()],
            "pit": list(self.pit),
            "single_file": [[round(a, 5), round(b, 5)] for a, b, _ in self.single_file],
            "single_file_merging": [m for _, _, m in self.single_file],
            "finish": 0.0,
        }


@lru_cache(maxsize=8)
def _default_track(grip: float) -> Track:
    return Track(grip=grip)


@lru_cache(maxsize=64)
def _track_for(seed: int, grip: float) -> Track:
    return Track(shape_seed=seed, grip=grip)


def default_track(grip: float | None = None) -> Track:
    """The track (immutable, built once per grip; None = A_MAX)."""
    return _default_track(float(A_MAX if grip is None else grip))


def track_for(seed: int, grip: float | None = None) -> Track:
    """The generated track of `seed` (built once per grip, cached): see Track(shape_seed)."""
    return _track_for(int(seed), float(A_MAX if grip is None else grip))
