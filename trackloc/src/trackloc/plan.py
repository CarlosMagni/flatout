"""The circuit drawn in RaceLab's track editor as the map: `PlanMap`, and the registration camera image <-> plan.

A slot car is a bead on a wire: it is on one of the two lanes of the drawn circuit. So once the image is registered
to the plan (a ground-plane homography `H`, image pixels -> plan metres), a detection is mapped onto the plan and
snapped to the nearest lane polyline: that gives the lane and `c`, the lap fraction of the CENTRE line from the finish
line (what `track.positions` calls `s`), with no map discovery and no printed marker.

Conventions (the plan side differs from geometry.py's image side):
- the plan is in metres, y UP (RaceLab's drawing), vertex 0 = the finish line, `c[j] = j / n` on both lanes;
- lane 0 is LEFT of the driving direction: centre + offset * (-ty, tx); lane 1 the right one;
- `meta.track` is RaceLab's normalised shape ([0,1]², `lane_offset` divided by the same scale): `plan_from_track`
  rescales it to metres with `length_m` (the mean of the two lane lengths is the centre line length).

`PlanMap` IS a `MapModel` (its lanes are the plan lanes seen through `inv(H)`, in pixels) so the detector, the tracker,
the identification, the preview and the re-registration work unchanged; only the projection is done in metres.

Registration (`fit_plan`): robust ICP of the detected blob trajectories onto the lane polylines (see its docstring).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .geometry import Lane, MapModel, apply_h, closest_on_closed, cum_length, interp_closed

GATE_M = 0.04  # a point within 4 cm of a lane is an inlier


class PlanError(ValueError):
    """The drawn circuit cannot be used (the message says what to do)."""


# ----------------------------------------------------------------------------- the plan

def plan_from_track(track: dict[str, Any], step_m: float = 0.01) -> dict[str, Any]:
    """RaceLab's `meta.track` (or the assembler's metre geometry) -> the plan in metres, from the finish line."""
    pts = np.asarray(track.get("points") or [], np.float64).reshape(-1, 2)
    if len(pts) > 2 and np.allclose(pts[0], pts[-1]):
        pts = pts[:-1]
    if len(pts) < 8:
        raise PlanError("RaceLab has no assembled circuit: draw it in the track editor first")
    lm = track.get("length_m")
    lens = [float(v) for v in (lm if isinstance(lm, (list, tuple)) else [lm]) if v]
    if not lens:
        raise PlanError("the drawn circuit has no length_m: it cannot be scaled to metres")
    cl = cum_length(pts)
    length_c = float(np.mean(lens))
    k = length_c / cl[-1]
    offset = float(track.get("lane_offset") or 0.0) * k
    if offset <= 0:
        raise PlanError("the drawn circuit has no lane_offset")
    closed = np.vstack([pts, pts[:1]]) * k
    n = int(np.clip(round(length_c / step_m), 400, 1500))
    finish = float(track.get("finish") or 0.0)
    t = ((finish + np.arange(n) / n) % 1.0) * length_c
    cum = cl * k
    ctr = np.column_stack([np.interp(t, cum, closed[:, 0]), np.interp(t, cum, closed[:, 1])])
    s = max(1, round(0.02 / (length_c / n)))  # tangent over about 4 cm: smooth on the 0.1 mm rounded points
    d = np.roll(ctr, -s, axis=0) - np.roll(ctr, s, axis=0)
    d /= np.maximum(np.hypot(*d.T), 1e-12)[:, None]
    left = np.column_stack([-d[:, 1], d[:, 0]])
    frac = lambda u: round(((float(u) - finish) % 1.0), 5)  # noqa: E731 (fractions from the first point -> from the finish)
    pit = track.get("pit")
    return {"centre": ctr, "lanes": [ctr + offset * left, ctr - offset * left], "offset": offset, "length_c": length_c,
            "length": [lens[0], lens[-1]] if len(lens) > 1 else [length_c, length_c],
            "changers": [frac(u) for u in track.get("changers") or []],
            "sectors": [frac(u) for u in track.get("sectors") or []],
            "pit": None if not pit else [frac(pit[0]), frac(pit[1])], "name": str(track.get("name") or "plan")}


def _plan_json(plan: dict[str, Any]) -> dict[str, Any]:
    return {k: (np.round(v, 5).tolist() if isinstance(v, np.ndarray) else [np.round(x, 5).tolist() for x in v] if k == "lanes" else v)
            for k, v in plan.items()}


def _plan_from_json(d: dict[str, Any]) -> dict[str, Any]:
    return {**d, "centre": np.array(d["centre"]), "lanes": [np.array(x) for x in d["lanes"]]}


# ----------------------------------------------------------------------------- the map model

@dataclass
class PlanMap(MapModel):
    plan: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def build(cls, plan: dict[str, Any], H: np.ndarray, size: tuple[int, int], background: np.ndarray | None = None, *,
              car_area_m2: float = 0.0, report: dict[str, Any] | None = None) -> PlanMap:
        """The plan seen by a camera: `H` maps image pixels (of a frame of `size`) to plan metres."""
        H = np.asarray(H, np.float64)
        Hi = np.linalg.inv(H)
        n = len(plan["centre"])
        lanes, pitch = [], None
        for i, m in enumerate(plan["lanes"]):
            w = np.column_stack([m, np.ones(n)]) @ Hi.T[:, 2]
            if not (np.all(w > 0) or np.all(w < 0)):
                raise PlanError("the circuit does not fit the camera view (part of it is behind the camera): aim again")
            lanes.append(Lane(apply_h(Hi, m), np.arange(n) / n, float(plan["length"][i]), i))
        sep = np.hypot(*(lanes[0].pts - lanes[1].pts).T)
        for ln in lanes:
            ln.pitch_px = sep
        px = PlanMap(tuple(size), lanes, float(plan["length_c"]), H,
                     [float(c) for c in plan["changers"]], [], {1: 0.0, **{2 + i: float(c) for i, c in enumerate(plan["sectors"])}},
                     float(np.median(sep)), 2 * float(plan["offset"]), 0.0, car_area_m2, None, "plan", plan["name"],
                     dict(report or {}), background, plan)
        if car_area_m2:
            c = np.array(size, float) / 2
            px.car_area_px = car_area_m2 / px.metres_per_pixel((c[0], c[1])) ** 2
        return px

    # -- projection in metres: the detection is put on the plan, then snapped to the nearest lane polyline

    def _snap(self, pts: np.ndarray) -> list[tuple[int, float, float, float]]:
        pts = np.asarray(pts, np.float64).reshape(-1, 2)
        if not len(pts):
            return []
        q = apply_h(self.H, pts)
        best = []
        for i, lane in enumerate(self.plan["lanes"]):
            f, d, side = closest_on_closed(lane, q)  # geometry's `side` is for y down: on the (y up) plan left is its opposite
            best.append((interp_closed(np.arange(len(lane)) / len(lane), f, 1.0) % 1.0, d, -side))
        mpp = np.array([self.metres_per_pixel((x, y)) for x, y in pts])
        out = []
        for k in range(len(pts)):
            j = 0 if best[0][1][k] <= best[1][1][k] else 1
            c, d, side = best[j]
            out.append((j, float(c[k]), float(side[k] / mpp[k]), float(d[k] / mpp[k])))
        return out

    def project(self, pts: np.ndarray) -> list[tuple[int, float, float, float]]:
        return self._snap(pts)

    def project_lane(self, lane_id: int, pt: tuple[float, float]) -> tuple[float, float, float]:
        q = apply_h(self.H, np.array([pt], np.float64))
        lane = self.plan["lanes"][lane_id]
        f, d, side = closest_on_closed(lane, q)
        mpp = self.metres_per_pixel(pt)
        c = float(interp_closed(np.arange(len(lane)) / len(lane), f, 1.0)[0] % 1.0)
        return c, float(-side[0] / mpp), float(d[0] / mpp)

    def sigma_floor_m(self, pt: tuple[float, float]) -> float:
        """Position noise of a detection at `pt`: half a pixel on the ground, and the fit residual of the registration."""
        return math.hypot(0.5 * self.metres_per_pixel(pt), 0.5 * float(self.report.get("residual_cm", 0.0)) / 100.0)

    def geometry(self) -> None:  # type: ignore[override]
        return None  # RaceLab already shows the layout (pit, sectors, borders): nothing to declare

    def warped(self, W: np.ndarray) -> PlanMap:
        return PlanMap.build(self.plan, self.H @ np.linalg.inv(W), self.size, self.background, car_area_m2=self.car_area_m2,
                             report=self.report)

    # -- files: the MapModel JSON plus the plan

    def save(self, path: str | Path) -> None:
        super().save(path)
        p = Path(path)
        d = json.loads(p.read_text(encoding="utf-8"))
        d["plan"] = _plan_json(self.plan)
        p.write_text(json.dumps(d), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> PlanMap:
        base = MapModel.load(path)
        plan = _plan_from_json(json.loads(Path(path).read_text(encoding="utf-8"))["plan"])
        return cls(**{f.name: getattr(base, f.name) for f in fields(MapModel)}, plan=plan)


def load_map(path: str | Path) -> MapModel:
    """A map file of either kind: from `map` (MapModel) or from `calibrate` (PlanMap)."""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    return PlanMap.load(path) if "plan" in d else MapModel.load(path)


# ----------------------------------------------------------------------------- registration

@dataclass
class Fit:
    H: np.ndarray  # image pixels -> plan metres
    residual_cm: float  # RMS distance of the inlier detections to their lane
    inlier_frac: float
    quality: str  # "good" | "rough" | "ambiguous" | "bad" | "manual"
    lanes: tuple[int, int]  # inliers per lane
    coverage: float  # share of the lap (20 bins) with an inlier
    finish_cm: float | None = None  # distance of the crossings' positions to the finish line, if crossings were given
    notes: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        return {"residual_cm": round(self.residual_cm, 2), "inlier_pct": round(100 * self.inlier_frac), "quality": self.quality,
                "lanes": list(self.lanes), "coverage_pct": round(100 * self.coverage),
                "finish_cm": None if self.finish_cm is None else round(self.finish_cm, 1), "notes": list(self.notes)}


def _snap_fast(fld: _Field, q: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Exact signed lateral offset and distance of plan points to their nearest lane (the field only picks the vertex):
    the offset is positive to the left of the driving direction (plan y up), as the lane offsets are."""
    g = (q - fld.lo) / fld.res
    i = np.clip(np.round(g[:, 0]).astype(int), 0, fld.shape[1] - 1)
    j = np.clip(np.round(g[:, 1]).astype(int), 0, fld.shape[0] - 1)
    lab = fld.lab[j, i]
    lane, v = fld.vlane[lab], fld.vidx[lab]
    n = fld.lanes.shape[1]
    best_d = np.full(len(q), np.inf)
    best_s = np.zeros(len(q))
    for first in (-1, 0):
        a, b = fld.lanes[lane, (v + first) % n], fld.lanes[lane, (v + first + 1) % n]
        ab = b - a
        L2 = np.maximum((ab * ab).sum(1), 1e-12)
        t = np.clip(((q - a) * ab).sum(1) / L2, 0.0, 1.0)
        diff = q - (a + t[:, None] * ab)
        dist = np.hypot(*diff.T)
        side = (diff * np.column_stack([-ab[:, 1], ab[:, 0]])).sum(1) / np.sqrt(L2)
        better = dist < best_d
        best_d, best_s = np.where(better, dist, best_d), np.where(better, side, best_s)
    return best_s, best_d


def _snap_plan(plan: dict[str, Any], q: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """For plan points q: (foot point on the nearest lane, distance, lane, centre fraction c)."""
    n = len(plan["centre"])
    res = []
    for lane in plan["lanes"]:
        f, d, _ = closest_on_closed(lane, q)
        i = np.floor(f).astype(int) % n
        a = (f - np.floor(f))[:, None]
        res.append((lane[i] * (1 - a) + lane[(i + 1) % n] * a, d, f / n))
    j = (res[1][1] < res[0][1]).astype(int)
    pick = lambda k: np.where(j[:, None] == 1, res[1][k], res[0][k]) if k == 0 else np.where(j == 1, res[1][k], res[0][k])  # noqa: E731
    return pick(0), pick(1), j, pick(2)


def _loss(d: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.minimum(d, GATE_M) ** 2)))  # truncated: outliers cost at most the gate


def _direction_ok(plan: dict[str, Any], H: np.ndarray, pts: np.ndarray, vel: np.ndarray | None) -> float:
    """Share of the moving detections whose motion, seen on the plan, goes the driving way (1.0 without motion)."""
    if vel is None:
        return 1.0
    mv = np.hypot(*vel.T) > 1.0
    if mv.sum() < 10:
        return 1.0
    q = apply_h(H, pts[mv])
    q2 = apply_h(H, pts[mv] + vel[mv])
    n = len(plan["centre"])
    f, d, _ = closest_on_closed(plan["centre"], q)
    i = np.floor(f).astype(int) % n
    tang = plan["centre"][(i + 1) % n] - plan["centre"][i]
    ok = (((q2 - q) * tang).sum(1) > 0) & (d < 0.2)
    return float(ok.sum() / max(1, (d < 0.2).sum()))


class _Field:
    """The plan as a distance field (5 mm cells): the distance to the nearest lane and the nearest lane point of any
    place, by lookup. The coarse search scores thousands of candidate registrations with it; exact snapping is for the end."""

    def __init__(self, plan: dict[str, Any], res: float = 0.005, pad: float = 1.5) -> None:
        allp = np.vstack(plan["lanes"])
        self.lo, self.res = allp.min(0) - pad, res
        w, h = np.ceil((allp.max(0) + pad - self.lo) / res).astype(int)
        img = np.full((h, w), 255, np.uint8)
        for lane in plan["lanes"]:
            cv2.polylines(img, [np.round((lane - self.lo) / res).astype(np.int32)], True, 0, 1)
        self.dist, lab = cv2.distanceTransformWithLabels(img, cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
        zy, zx = np.nonzero(img == 0)
        self.xy = np.zeros((int(lab.max()) + 1, 2))
        self.xy[lab[zy, zx]] = np.column_stack([zx, zy])
        self.lab, self.shape = lab, img.shape
        # which lane vertex each lane cell belongs to: the exact snap then only looks at the two segments around it
        self.lanes = np.stack(plan["lanes"])  # (2, n, 2)
        n = self.lanes.shape[1]
        flat = self.lanes.reshape(-1, 2)
        cells = self.lo + self.xy * res
        near = np.array([int(((flat - c) ** 2).sum(1).argmin()) for c in cells])
        self.vlane, self.vidx = near // n, near % n

    def look(self, q: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(distance, nearest lane point) of plan points q (any shape (..., 2))."""
        g = (q - self.lo) / self.res
        i = np.clip(np.round(g[..., 0]).astype(int), 0, self.shape[1] - 1)
        j = np.clip(np.round(g[..., 1]).astype(int), 0, self.shape[0] - 1)
        foot = self.lo + self.xy[self.lab[j, i]] * self.res
        return np.linalg.norm(q - foot, axis=-1), foot


def _starts(fld: _Field, plan: dict[str, Any], pts: np.ndarray, size: tuple[int, int], top: int) -> list[np.ndarray]:
    """Coarse guesses image -> plan from a pinhole camera: focal length (a few fields of view), tilt from the vertical,
    roll, mirrored or not, every rotation of the ground (5 degree steps). Each is scaled and centred on the circuit and
    scored on the distance field (the perspective matters: an affine guess is up to 20 cm off at 50 degrees of tilt).
    Returns the best of each (mirror, rotation sector), so that every basin is tried."""
    allq = np.vstack(plan["lanes"])
    cq = allq.mean(0)
    sq = math.sqrt(((allq - cq) ** 2).sum(1).mean())
    sub = pts[:: max(1, len(pts) // 200)]
    ang = np.radians(np.arange(0, 360, 5))
    rot = np.stack([np.stack([np.cos(ang), -np.sin(ang)], -1), np.stack([np.sin(ang), np.cos(ang)], -1)], -2)  # (72, 2, 2)
    cands = []
    for f in (0.6, 0.8, 1.0, 1.3, 1.8):  # focal length in image widths
        K = np.array([[1 / (f * size[0]), 0, -size[0] / 2 / (f * size[0])], [0, 1 / (f * size[0]), -size[1] / 2 / (f * size[0])], [0, 0, 1]])
        for tilt in np.radians(np.arange(0, 76, 6)):
            T = np.array([[1, 0, 0], [0, math.cos(tilt), math.sin(tilt)], [0, -math.sin(tilt), math.cos(tilt)]])
            for roll in np.radians((-24, -12, 0, 12, 24)):
                Rr = np.array([[math.cos(roll), -math.sin(roll), 0], [math.sin(roll), math.cos(roll), 0], [0, 0, 1]])
                Hp = T @ Rr @ K
                P = apply_h(Hp, sub)
                cp = P.mean(0)
                k = sq / math.sqrt(((P - cp) ** 2).sum(1).mean())
                for mir in (1.0, -1.0):
                    Q = np.einsum("aij,nj->ani", rot, (P - cp) * [mir, 1.0] * k) + cq  # (72, N, 2)
                    cost = np.mean(np.minimum(fld.look(Q)[0], 0.15) ** 2, axis=1)
                    for ia in range(len(ang)):
                        cands.append((float(cost[ia]), Hp, cp, k, mir, ang[ia]))
    best: dict[tuple[float, int], tuple[float, ...]] = {}
    for c in sorted(cands, key=lambda c: c[0]):
        best.setdefault((c[4], int(math.degrees(c[5]) // 20)), c)
    out = []
    for cost, Hp, cp, k, mir, a in sorted(best.values(), key=lambda c: c[0])[:top]:
        R = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]]) @ np.diag([mir, 1.0]) * k
        S = np.eye(3)
        S[:2, :2], S[:2, 2] = R, cq - R @ cp
        out.append(S @ Hp)
    return out


def _anneal(fld: _Field, plan_lanes: list[np.ndarray], H0: list[np.ndarray], pts: np.ndarray, gens: int = 70, lam: int = 48,
            wide: float = 1.0, gate0: float = 0.25, gate1: float = 0.03, sub_n: int = 200) -> list[np.ndarray]:
    """Refine every start at once by random search: a (1+lambda) evolution strategy on 8 correction parameters in plan
    space (affine and perspective), minimising the truncated distance to the lanes, with the gate shrinking from 25 cm
    to 3 cm and the steps from `wide` to a fiftieth of it. Nearest-point ICP is not used: from a start a few degrees off
    it gets stuck, and its point pairs slide along the track. Deterministic (fixed seed)."""
    rng = np.random.default_rng(0)
    ps = pts[:: max(1, len(pts) // sub_n)]
    sub = np.column_stack([ps, np.ones(len(ps))])
    base = np.array(H0)  # (S, 3, 3)
    x = np.zeros((len(base), 8))
    sig0 = np.array([0.08, 0.08, 0.15, 0.08, 0.08, 0.15, 0.05, 0.05])
    spread_ref = float(np.sqrt(np.vstack(plan_lanes).var(axis=0).sum()))

    def delta(v: np.ndarray) -> np.ndarray:  # (..., 8) -> (..., 3, 3)
        D = np.zeros(v.shape[:-1] + (3, 3))
        D[..., 0, 0], D[..., 0, 1], D[..., 0, 2] = 1 + v[..., 0], v[..., 1], v[..., 2]
        D[..., 1, 0], D[..., 1, 1], D[..., 1, 2] = v[..., 3], 1 + v[..., 4], v[..., 5]
        D[..., 2, 0], D[..., 2, 1], D[..., 2, 2] = v[..., 6], v[..., 7], 1.0
        return D

    for g in range(gens):
        gate = gate0 * (gate1 / gate0) ** (g / (gens - 1))
        cand = np.concatenate([x[:, None], x[:, None] + rng.normal(size=(len(base), lam, 8)) * sig0 * wide * 0.02 ** (g / gens)], axis=1)
        Hs = delta(cand) @ base[:, None]  # (S, lam+1, 3, 3)
        q = np.einsum("slij,nj->slni", Hs, sub)
        qq = q[..., :2] / q[..., 2:3]
        d, _ = fld.look(qq)
        spread = np.sqrt(qq.var(axis=2).sum(-1))  # a cloud collapsing onto one stretch of lane fits any lane: penalise it
        loss = np.mean(np.minimum(d, gate) ** 2, axis=2) + 0.2 * np.maximum(0.0, 0.8 - spread / spread_ref) ** 2  # (S, lam+1)
        x = cand[np.arange(len(base)), loss.argmin(1)]
    return [delta(x[i]) @ base[i] for i in range(len(base))]


def _anneal(fld: _Field, plan_lanes: list[np.ndarray], H0: list[np.ndarray], pts: np.ndarray, gens: int = 70, lam: int = 48,
            wide: float = 1.0, gate0: float = 0.25, gate1: float = 0.03, sub_n: int = 200) -> list[np.ndarray]:
    """Refine every start at once by random search: a (1+lambda) evolution strategy on 8 correction parameters in plan
    space (affine and perspective), minimising the truncated distance to the lanes, with the gate shrinking from 25 cm
    to 3 cm and the steps from `wide` to a fiftieth of it. Nearest-point ICP is not used: from a start a few degrees off
    it gets stuck, and its point pairs slide along the track. Deterministic (fixed seed)."""
    rng = np.random.default_rng(0)
    ps = pts[:: max(1, len(pts) // sub_n)]
    sub = np.column_stack([ps, np.ones(len(ps))])
    base = np.array(H0)  # (S, 3, 3)
    x = np.zeros((len(base), 8))
    sig0 = np.array([0.08, 0.08, 0.15, 0.08, 0.08, 0.15, 0.05, 0.05])
    spread_ref = float(np.sqrt(np.vstack(plan_lanes).var(axis=0).sum()))

    def delta(v: np.ndarray) -> np.ndarray:  # (..., 8) -> (..., 3, 3)
        D = np.zeros(v.shape[:-1] + (3, 3))
        D[..., 0, 0], D[..., 0, 1], D[..., 0, 2] = 1 + v[..., 0], v[..., 1], v[..., 2]
        D[..., 1, 0], D[..., 1, 1], D[..., 1, 2] = v[..., 3], 1 + v[..., 4], v[..., 5]
        D[..., 2, 0], D[..., 2, 1], D[..., 2, 2] = v[..., 6], v[..., 7], 1.0
        return D

    for g in range(gens):
        gate = gate0 * (gate1 / gate0) ** (g / (gens - 1))
        cand = np.concatenate([x[:, None], x[:, None] + rng.normal(size=(len(base), lam, 8)) * sig0 * wide * 0.02 ** (g / gens)], axis=1)
        Hs = delta(cand) @ base[:, None]  # (S, lam+1, 3, 3)
        q = np.einsum("slij,nj->slni", Hs, sub)
        qq = q[..., :2] / q[..., 2:3]
        d, _ = fld.look(qq)
        spread = np.sqrt(qq.var(axis=2).sum(-1))  # a cloud collapsing onto one stretch of lane fits any lane: penalise it
        loss = np.mean(np.minimum(d, gate) ** 2, axis=2) + 0.2 * np.maximum(0.0, 0.8 - spread / spread_ref) ** 2  # (S, lam+1)
        x = cand[np.arange(len(base)), loss.argmin(1)]
    return [delta(x[i]) @ base[i] for i in range(len(base))]


def _anneal(fld: _Field, plan_lanes: list[np.ndarray], H0: list[np.ndarray], pts: np.ndarray, gens: int = 70, lam: int = 48,
            wide: float = 1.0, gate0: float = 0.25, gate1: float = 0.03, sub_n: int = 200) -> list[np.ndarray]:
    """Refine every start at once by random search: a (1+lambda) evolution strategy on 8 correction parameters in plan
    space (affine and perspective), minimising the truncated distance to the lanes, with the gate shrinking from 25 cm
    to 3 cm and the steps from `wide` to a fiftieth of it. Nearest-point ICP is not used: from a start a few degrees off
    it gets stuck, and its point pairs slide along the track. Deterministic (fixed seed)."""
    rng = np.random.default_rng(0)
    ps = pts[:: max(1, len(pts) // sub_n)]
    sub = np.column_stack([ps, np.ones(len(ps))])
    base = np.array(H0)  # (S, 3, 3)
    x = np.zeros((len(base), 8))
    sig0 = np.array([0.08, 0.08, 0.15, 0.08, 0.08, 0.15, 0.05, 0.05])
    spread_ref = float(np.sqrt(np.vstack(plan_lanes).var(axis=0).sum()))

    def delta(v: np.ndarray) -> np.ndarray:  # (..., 8) -> (..., 3, 3)
        D = np.zeros(v.shape[:-1] + (3, 3))
        D[..., 0, 0], D[..., 0, 1], D[..., 0, 2] = 1 + v[..., 0], v[..., 1], v[..., 2]
        D[..., 1, 0], D[..., 1, 1], D[..., 1, 2] = v[..., 3], 1 + v[..., 4], v[..., 5]
        D[..., 2, 0], D[..., 2, 1], D[..., 2, 2] = v[..., 6], v[..., 7], 1.0
        return D

    for g in range(gens):
        gate = gate0 * (gate1 / gate0) ** (g / (gens - 1))
        cand = np.concatenate([x[:, None], x[:, None] + rng.normal(size=(len(base), lam, 8)) * sig0 * wide * 0.02 ** (g / gens)], axis=1)
        Hs = delta(cand) @ base[:, None]  # (S, lam+1, 3, 3)
        q = np.einsum("slij,nj->slni", Hs, sub)
        qq = q[..., :2] / q[..., 2:3]
        d, _ = fld.look(qq)
        spread = np.sqrt(qq.var(axis=2).sum(-1))  # a cloud collapsing onto one stretch of lane fits any lane: penalise it
        loss = np.mean(np.minimum(d, gate) ** 2, axis=2) + 0.2 * np.maximum(0.0, 0.8 - spread / spread_ref) ** 2  # (S, lam+1)
        x = cand[np.arange(len(base)), loss.argmin(1)]
    return [delta(x[i]) @ base[i] for i in range(len(base))]


def _anneal(fld: _Field, plan_lanes: list[np.ndarray], H0: list[np.ndarray], pts: np.ndarray, gens: int = 70, lam: int = 48,
            wide: float = 1.0, gate0: float = 0.25, gate1: float = 0.03, sub_n: int = 200) -> list[np.ndarray]:
    """Refine every start at once by random search: a (1+lambda) evolution strategy on 8 correction parameters in plan
    space (affine and perspective), minimising the truncated distance to the lanes, with the gate shrinking from 25 cm
    to 3 cm and the steps from `wide` to a fiftieth of it. Nearest-point ICP is not used: from a start a few degrees off
    it gets stuck, and its point pairs slide along the track. Deterministic (fixed seed)."""
    rng = np.random.default_rng(0)
    ps = pts[:: max(1, len(pts) // sub_n)]
    sub = np.column_stack([ps, np.ones(len(ps))])
    base = np.array(H0)  # (S, 3, 3)
    x = np.zeros((len(base), 8))
    sig0 = np.array([0.08, 0.08, 0.15, 0.08, 0.08, 0.15, 0.05, 0.05])
    spread_ref = float(np.sqrt(np.vstack(plan_lanes).var(axis=0).sum()))

    def delta(v: np.ndarray) -> np.ndarray:  # (..., 8) -> (..., 3, 3)
        D = np.zeros(v.shape[:-1] + (3, 3))
        D[..., 0, 0], D[..., 0, 1], D[..., 0, 2] = 1 + v[..., 0], v[..., 1], v[..., 2]
        D[..., 1, 0], D[..., 1, 1], D[..., 1, 2] = v[..., 3], 1 + v[..., 4], v[..., 5]
        D[..., 2, 0], D[..., 2, 1], D[..., 2, 2] = v[..., 6], v[..., 7], 1.0
        return D

    for g in range(gens):
        gate = gate0 * (gate1 / gate0) ** (g / (gens - 1))
        cand = np.concatenate([x[:, None], x[:, None] + rng.normal(size=(len(base), lam, 8)) * sig0 * wide * 0.02 ** (g / gens)], axis=1)
        Hs = delta(cand) @ base[:, None]  # (S, lam+1, 3, 3)
        q = np.einsum("slij,nj->slni", Hs, sub)
        qq = q[..., :2] / q[..., 2:3]
        d, _ = fld.look(qq)
        spread = np.sqrt(qq.var(axis=2).sum(-1))  # a cloud collapsing onto one stretch of lane fits any lane: penalise it
        loss = np.mean(np.minimum(d, gate) ** 2, axis=2) + 0.2 * np.maximum(0.0, 0.8 - spread / spread_ref) ** 2  # (S, lam+1)
        x = cand[np.arange(len(base)), loss.argmin(1)]
    return [delta(x[i]) @ base[i] for i in range(len(base))]


def _delta(v: np.ndarray) -> np.ndarray:
    D = np.eye(3)
    D[0, :], D[1, :], D[2, :2] = [1 + v[0], v[1], v[2]], [v[3], 1 + v[4], v[5]], [v[6], v[7]]
    return D


def _polish(fld: _Field, H0: np.ndarray, pts: np.ndarray, iters: int = 30) -> np.ndarray:
    """Levenberg-Marquardt on the signed distance of every point to its lane, 8 correction parameters, Tukey weights
    (4 cm): the exact answer from the basin the random search found."""
    x, lam = np.zeros(8), 1e-3

    def resid(v: np.ndarray) -> np.ndarray:
        return _snap_fast(fld, apply_h(_delta(v) @ H0, pts))[0]

    def cost(r: np.ndarray) -> float:
        c = 0.04
        return float(np.sum(np.where(np.abs(r) < c, 1 - (1 - (r / c) ** 2) ** 3, 1.0)))  # Tukey rho, saturating at 1

    r = resid(x)
    for _ in range(iters):
        w = np.where(np.abs(r) < 0.04, (1 - (r / 0.04) ** 2) ** 2, 0.0)
        J = np.column_stack([(resid(x + np.eye(8)[k] * 1e-4) - r) / 1e-4 for k in range(8)])
        A, g = J.T @ (w[:, None] * J), J.T @ (w * r)
        for _ in range(8):
            dx = -np.linalg.solve(A + lam * np.diag(np.diag(A) + 1e-9), g)
            rn = resid(x + dx)
            if cost(rn) < cost(r):
                x, r, lam = x + dx, rn, max(lam / 5, 1e-7)
                break
            lam *= 5
        else:
            break
    return _delta(x) @ H0


def _lap_c(plan: dict[str, Any], H: np.ndarray, pts: np.ndarray) -> np.ndarray:
    return _snap_plan(plan, apply_h(H, pts))[3]


def fit_plan(plan: dict[str, Any], pts: np.ndarray, vel: np.ndarray | None = None, *, anchors: np.ndarray | None = None,
             H0: np.ndarray | None = None, size: tuple[int, int] = (1280, 720), starts: int = 36, polish: int = 6) -> Fit:
    """Register the image to the plan from detected car positions.

    `pts`: (N, 2) blob centroids in pixels (cars driving; outliers allowed), `vel`: optional (N, 2) pixel displacement
    to the next sample of the same car (kills mirrored solutions), `anchors`: optional (M, 2) pixel positions of cars at
    a finish-line crossing (breaks the half-lap ambiguity of symmetric circuits), `H0`: a first guess (4 clicks), `size`: the frame size (the camera's principal point is its centre).

    Each coarse start (or `H0`) is refined by ICP; the candidate with the lowest truncated loss wins. The flag says how
    far to trust it: `ambiguous` when another distinct solution fits almost as well (a symmetric oval, or cars on one
    lane only: the lane labels may be swapped), `rough` when the residual is above 3 cm or the lap is poorly covered."""
    pts = np.asarray(pts, np.float64).reshape(-1, 2)
    if len(pts) < 40:
        raise PlanError("too few detections to register the camera: drive cars for the whole recording")
    # one point per small cell: a car parked or slow in a corner must not outweigh the rest
    cell = max(np.ptp(pts, axis=0)) / 120.0
    keep = np.unique(np.floor(pts / max(cell, 1e-6)).astype(int), axis=0, return_index=True)[1]
    pts, vel = pts[keep], None if vel is None else np.asarray(vel, np.float64).reshape(-1, 2)[keep]
    if len(pts) > 900:
        sel = np.random.default_rng(0).choice(len(pts), 900, replace=False)
        pts, vel = pts[sel], None if vel is None else vel[sel]
    fld = _Field(plan)
    inits = [H0] if H0 is not None else _starts(fld, plan, pts, size, starts)
    refined = _anneal(fld, plan["lanes"], inits, pts, wide=1.0 if H0 is None else 0.3)
    refined.sort(key=lambda H: _loss(fld.look(apply_h(H, pts))[0]))
    refined = [_polish(fld, H, pts) for H in refined[:polish]]  # the best few, exactly, on every point
    fits = []
    for H in refined:
        _, d, _, _ = _snap_plan(plan, apply_h(H, pts))
        wrong = _direction_ok(plan, H, pts, vel) < 0.7
        cost = _loss(d) + (1.0 if wrong else 0.0)
        fe = None
        if anchors is not None and len(anchors):
            ca = _lap_c(plan, H, np.asarray(anchors, np.float64).reshape(-1, 2))
            fe = float(np.median(np.minimum(ca, 1 - ca))) * plan["length_c"]
            cost += 0.1 * min(fe, 1.0)
        fits.append((cost, H, d, fe))
    if not fits:
        raise PlanError("the trajectories do not fit the drawn circuit: is it the right layout, with the whole circuit in view?")
    fits.sort(key=lambda f: f[0])
    cost, H, d, fe = fits[0]
    inl = d <= GATE_M
    _, _, lane, c = _snap_plan(plan, apply_h(H, pts))
    lanes = (int((inl & (lane == 0)).sum()), int((inl & (lane == 1)).sum()))
    cov = float(np.unique(np.floor(c[inl] * 20).astype(int)).size / 20)
    res = float(np.sqrt(np.mean(d[inl] ** 2)) * 100) if inl.any() else 99.0
    notes: list[str] = []
    q = "good"
    if float(inl.mean()) < 0.4 or res > 5 or cov < 0.4 or abs(np.linalg.det(H[:2, :2])) < 1e-12:
        q = "bad"
        notes.append("the detections do not fit the circuit well")
    elif res > 3 or cov < 0.7 or inl.mean() < 0.75:
        q = "rough"
        notes.append("residual above 3 cm, or part of the lap was not seen")
    if q == "good":  # an ambiguity only matters for a fit that is otherwise good
        side = _snap_fast(fld, apply_h(H, pts))[0][inl]
        if min(lanes) < 0.12 * max(1, sum(lanes)) or np.mean(np.abs(side) > 0.4 * plan["offset"]) > 0.35:
            q = "ambiguous"
            notes.append("cars were seen on one lane only (or between the lanes): the lane labels may be swapped, "
                         "a car on each lane fixes it")
        for oc, oH, od, _ in fits[1:]:
            if oc <= cost * 1.3 + 0.002 and np.mean(np.abs(_lap_c(plan, oH, pts) - c) % 1.0 > 0.04) > 0.3:
                q = "ambiguous"
                notes.append("another position of the circuit fits as well (symmetric shape): record a session with finish-line crossings, or click 4 points")
                break
    return Fit(H, res, float(inl.mean()), q, lanes, cov, None if fe is None else fe * 100, notes)


def fit_clicks(plan: dict[str, Any], image_pts: np.ndarray, plan_pts: np.ndarray, pts: np.ndarray | None = None) -> Fit:
    """The 4-click fallback: image points <-> the same points on the plan drawing (metres, y up). If trajectories are
    given they refine the clicks (ICP from that start); otherwise the clicks are the registration."""
    src, dst = np.asarray(image_pts, np.float32).reshape(-1, 2), np.asarray(plan_pts, np.float32).reshape(-1, 2)
    if len(src) != 4 or len(dst) != 4:
        raise PlanError("4 points on the image and the 4 matching points on the plan are needed")
    H0 = cv2.getPerspectiveTransform(src, dst).astype(np.float64)
    if pts is not None and len(pts) >= 40:
        try:
            f = fit_plan(plan, pts, H0=H0)
            if f.quality in ("good", "rough"):
                return f
        except PlanError:
            pass
    return Fit(H0, 0.0, 1.0, "manual", (0, 0), 0.0, notes=["registered from the 4 clicks only"])


# ----------------------------------------------------------------------------- from a recording

def calibration_points(frames: list[tuple[float, np.ndarray]], native: tuple[int, int], crossings: list[float] | None = None
                       ) -> dict[str, Any]:
    """Blobs of a recording of cars driving: median background, background subtraction, plain blobs.

    `frames`: [(t_host, image)] of any (equal) size; positions come out in pixels of the `native` frame. Returns
    {pts, vel, anchors, areas, background}. `crossings`: host times of finish-line crossings: the position of the
    only blob in the nearest frame becomes an anchor (several blobs: skipped, we do not know which car crossed)."""
    from .detect import Detector, DetectorConfig

    if len(frames) < 30:
        raise PlanError("the recording is too short: cars must drive for the whole recording")
    bg = np.median(np.stack([im for _, im in frames]), axis=0).astype(np.uint8)
    k = native[0] / bg.shape[1]
    det = Detector(bg, DetectorConfig(bg_alpha=0.0, width=0))
    per = [(t, det.detect(im)) for t, im in frames]
    largest = [max(b.area for b in bl) for _, bl in per if bl]
    if not largest:
        raise PlanError("no car was seen: check the view and the light, and drive cars during the recording")
    ref = float(np.median(largest))
    rows, vel, areas, anchors, prev = [], [], [], [], []
    ct = sorted(crossings or [])
    for i, (t, bl) in enumerate(per):
        ok = [b for b in bl if 0.25 * ref <= b.area <= 3.0 * ref][:6]
        gate = 0.12 * bg.shape[1]
        for b in ok:
            near = min(prev, key=lambda p: math.hypot(p[0] - b.cx, p[1] - b.cy), default=None)
            v = (b.cx - near[0], b.cy - near[1]) if near and math.hypot(near[0] - b.cx, near[1] - b.cy) < gate else (0.0, 0.0)
            rows.append((b.cx * k, b.cy * k))
            vel.append((v[0] * k, v[1] * k))
            areas.append(b.area * k * k)
        if ct and len(ok) == 1 and any(abs(t - c) < 0.5 * np.median(np.diff([f[0] for f in frames])) for c in ct):
            anchors.append((ok[0].cx * k, ok[0].cy * k))
        prev = [(b.cx, b.cy) for b in ok]
    if len(rows) < 40:
        raise PlanError("cars were seen in too few frames: drive them for the whole recording, in good light")
    return {"pts": np.array(rows), "vel": np.array(vel), "anchors": np.array(anchors) if anchors else None,
            "areas": np.array(areas), "background": bg}


def calibrate(plan: dict[str, Any], frames: list[tuple[float, np.ndarray]], native: tuple[int, int], *,
              crossings: list[float] | None = None, clicks: tuple[np.ndarray, np.ndarray] | None = None
              ) -> tuple[PlanMap, Fit]:
    """From a recording to a registered `PlanMap` (and how good the registration is)."""
    try:
        cp = calibration_points(frames, native, crossings)
    except PlanError:
        if clicks is None:
            raise
        cp = {"pts": None, "vel": None, "anchors": None, "areas": None,
              "background": np.median(np.stack([im for _, im in frames]), axis=0).astype(np.uint8)}
    if clicks is not None:
        fit = fit_clicks(plan, clicks[0], clicks[1], cp["pts"])
    else:
        fit = fit_plan(plan, cp["pts"], cp["vel"], anchors=cp["anchors"])
    if fit.quality == "bad":
        raise PlanError("the circuit does not fit what the camera saw (" + "; ".join(fit.notes) + "): check the layout, or click 4 points")
    car_m2 = 0.0
    if cp["areas"] is not None:  # a car looks bigger near the camera: its size on the ground, from every blob
        h = PlanMap.build(plan, fit.H, native)
        car_m2 = float(np.median([a * h.metres_per_pixel((x, y)) ** 2 for a, (x, y) in zip(cp["areas"][::5], cp["pts"][::5])]))
    model = PlanMap.build(plan, fit.H, native, cv2.resize(cp["background"], native) if cp["background"].shape[1] != native[0] else cp["background"],
                          car_area_m2=car_m2, report=fit.summary())
    return model, fit
