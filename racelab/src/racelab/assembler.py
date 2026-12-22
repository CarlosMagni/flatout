"""Track assembler: chain Carrera Digital 124/132 track pieces into a circuit.

A layout is its pieces: `[{"piece": "<catalog id>", "turn": "left" | "right", "at": {x, y, rot}}, ...]`
("turn" for curves only). A piece with `at` was placed by hand (mm, y axis up, its heading in
degrees); one without follows the piece before it in the list (the first one starts at the origin,
heading +x). Pieces join where an end meets a start: the circuit is the loop through the finish line.

`build()` returns:

- what the editor draws: per piece, its outline and its two lane lines, its pose and end;
- the loop check: how far the circuit's last end lands from its first start; the other loops (a
  second track beside the first) and the free connectors;
- the length of each lane, the parts list;
- the borders put along each piece's sides (`"border": {"left": "strip" | "rail" | "end", "right": …}`):
  a run-off strip, a strip with a guardrail that stops a car leaving the slot, or an end piece (a strip
  that tapers off);
- once the loop closes, the track shape in RaceLab's format (`track.set`, see track.py):
  metres, lane 0 = left of the driving direction, `changers` / `pit` / `finish` as fractions of
  the centre line from the start of the first piece, `length_m` = [lane 0, lane 1].

Layouts are saved one file each in `<data_dir>/layouts/`, under the layout name that records
are kept by (`layout.set`).
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

CATALOG_FILE = Path(__file__).with_name("data") / "carrera_pieces.json"
MAX_PIECES = 500
STEP_MM = 25.0  # centre line sampling
CLOSE_MM, CLOSE_DEG = 15.0, 3.0  # the loop is closed when its end meets its start within this
MAX_PHOTO = 900_000  # characters of the photo's data URL (the WebSocket takes 1 MB per message)
NAME_MAX = 40  # same limit as layout.set
# a Carrera shoulder (border): ~70 mm of black run-off then a ~40 mm red and white kerb, measured on the
# user's photos with the 99 mm slot spacing as the ruler; guardrail thickness (drawing)
STRIP_MM, RAIL_MM = 110.0, 12.0
BORDERS = ("strip", "rail", "end")  # end: Carrera's end piece, a shoulder that tapers off
NARROW_SENSOR_MM = 100.0  # ESTIMATE: the narrowing's exit switch reads the lane-change request this far before the split
CAR_WIDTH_MM = 80.0  # a 1:24 car: two slots closer than this are single file (nobody side by side)
SECTION_MM = 345.0  # a standard straight: long pieces come as several of these
LEVELS = (0, 1)  # 0 on the floor, 1 on a bridge over what is on the floor


MARKED = ("changer", "sensor", "pit_entry", "pit_exit")  # pieces drawn with their acting point


def _pose(p: tuple[float, float, float]) -> list[float]:
    return [round(p[0], 1), round(p[1], 1), round(math.degrees(p[2]) % 360, 2)]


class AssemblerError(ValueError):
    pass


@lru_cache(maxsize=1)
def catalog() -> dict[str, Any]:
    return json.loads(CATALOG_FILE.read_text(encoding="utf-8"))


def _segments(p: dict[str, Any]) -> list[tuple[float, float, float]]:
    """(length, radius, angle in rad) of each part of a piece's centre line, radius 0 = straight:
    a straight, a curve, or a straight lead then a curve (lane change curves)."""
    segs = []
    if p.get("length_mm"):
        segs.append((float(p["length_mm"]), 0.0, 0.0))
    if p.get("radius_mm") and p.get("angle_deg"):
        r, a = float(p["radius_mm"]), math.radians(float(p["angle_deg"]))
        segs.append((r * a, r, a))
    return segs[::-1] if p.get("lead") == "after" else segs  # the straight part after the curve


def _advance(pose: tuple[float, float, float], seg: tuple[float, float, float], sign: float,
             d: float) -> tuple[float, float, float]:
    """The pose `d` mm into a segment that starts at `pose` (sign: +1 turns left, -1 right)."""
    x, y, h = pose
    _, r, _ = seg
    if not r:
        return x + d * math.cos(h), y + d * math.sin(h), h
    cx, cy = x - sign * r * math.sin(h), y + sign * r * math.cos(h)
    hk = h + sign * d / r
    return cx + sign * r * math.sin(hk), cy - sign * r * math.cos(hk), hk


def _mark(p: dict[str, Any], length: float) -> float:
    """Where on the piece it acts, in mm from its start. A lane changer acts where its IR sensor reads
    the car's request: the piece start when that is not documented (a request must arrive before the
    sensor, and the switch point is after it); a sensor piece at its sensor (the middle if unknown)."""
    if p["kind"] in ("changer", "pit_entry"):
        at, default = (p.get("changer") or {}).get("sensor_at_mm"), 0.0
    else:
        at, default = p.get("sensor_at_mm"), length / 2
    return float(at) if isinstance(at, (int, float)) and 0 <= at <= length else default


MOVES = {"left": "to_left", "right": "to_right", "both": "both"}  # changer.to_lane -> where a car can go


def _interp(prof: list[list[float]], u: float) -> float:
    """Piecewise linear [[u, value], ...] at u."""
    for (u0, v0), (u1, v1) in zip(prof, prof[1:]):
        if u0 <= u <= u1:
            return v0 + (v1 - v0) * ((u - u0) / (u1 - u0) if u1 > u0 else 0.0)
    return prof[-1][1] if u > prof[-1][0] else prof[0][1]


def _squeeze(u: float, a0: float, a1: float) -> float:
    """0 at the ends of a narrowing piece, 1 over its narrow middle [a0, a1], eased in between."""
    if u <= 0 or u >= 1:
        return 0.0
    t = min(u / a0, 1.0) if u < a0 else min((1 - u) / (1 - a1), 1.0) if u > a1 else 1.0
    return t * t * (3 - 2 * t)


def _sections(p: dict[str, Any]) -> int:
    """How many 345 mm track sections a long straight-like piece is sold as (joints drawn between)."""
    n = round((p.get("length_mm") or 0) / SECTION_MM)
    return n if not p.get("radius_mm") and n > 1 and abs(p["length_mm"] - n * SECTION_MM) < 1 else 1


def _at(raw: Any, i: int) -> tuple[float, float, float] | None:
    """A piece placed by hand: {"x", "y" (mm), "rot" (degrees, its heading at its start)}."""
    if raw is None:
        return None
    vals = [raw.get(k) for k in ("x", "y", "rot")] if isinstance(raw, dict) else None
    if not vals or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                           and abs(v) <= 100_000 for v in vals):
        raise AssemblerError(f"piece {i + 1}: at is {{x, y, rot}} (numbers)")
    return float(vals[0]), float(vals[1]), math.radians(float(vals[2]))


def _joins(a: tuple[float, float, float], b: tuple[float, float, float]) -> float | None:
    """How far apart two connectors are when they join (same place, same heading), else None."""
    gap = math.hypot(a[0] - b[0], a[1] - b[1])
    turn = abs((math.degrees(a[2] - b[2]) + 180) % 360 - 180)
    return gap if gap <= CLOSE_MM and turn <= CLOSE_DEG else None


def _place(p: dict[str, Any], it: dict[str, Any], i: int, pose: tuple[float, float, float],
           half: float, edge: float) -> dict[str, Any]:
    """One piece laid at `pose`: its samples, lane lengths, acting point and what the editor draws."""
    segs = _segments(p)
    if not segs or p.get("lanes") == 1:
        raise AssemblerError(f"piece {i + 1}: {p['id']} cannot go in the circuit (single lane, or "
                             "geometry not documented)")
    curved = any(r for _, r, _ in segs)
    turn = (p.get("turn") or it.get("turn", "left")) if curved else None  # some pieces turn one way only
    if turn not in (None, "left", "right"):
        raise AssemblerError(f"piece {i + 1}: turn is 'left' or 'right'")
    border = it.get("border") or {}
    if not isinstance(border, dict) or set(border) - {"left", "right"} or any(
            v not in (None, *BORDERS) for v in border.values()):
        raise AssemblerError(f"piece {i + 1}: border is {{left, right}}: 'strip', 'rail', 'end' or null")
    level = it.get("level", 0)
    if level not in LEVELS or isinstance(level, bool):
        raise AssemblerError(f"piece {i + 1}: level is 0 (floor) or 1 (bridge)")
    sign = 1.0 if turn != "right" else -1.0
    length = sum(seg[0] for seg in segs)
    at = _mark(p, length)
    poses, lane_len, mark, walked, cur = [pose], [0.0, 0.0], None, 0.0, pose
    for seg in segs:
        seg_len, r, a = seg
        # straights need 2 points, except the pit switches: the pit lane bends away along them
        n = max(2, math.ceil(seg_len / STEP_MM)) if r or p["kind"] in ("pit_entry", "pit_exit") or p.get("narrow") or p.get("cross_section") or _sections(p) > 1 else 1
        poses += [_advance(cur, seg, sign, seg_len * k / n) for k in range(1, n + 1)]
        if mark is None and at <= walked + seg_len:
            mark = _advance(cur, seg, sign, at - walked)
        # lane 0 is left of the driving direction: inside a left turn
        lane_len = [lane_len[0] + ((r - sign * half) * a if r else seg_len),
                    lane_len[1] + ((r + sign * half) * a if r else seg_len)]
        walked += seg_len
        cur = poses[-1]
    narrow = p.get("narrow")
    squeeze = [0.0] * len(poses)  # how much a narrowing takes off the road, per sample
    if narrow:
        w, a0, a1 = float(narrow["width_mm"]), float(narrow["from"]), float(narrow["to"])
        us = [j / (len(poses) - 1) for j in range(len(poses))]
        prof = narrow.get("edge_profile")
        squeeze = [2 * edge - _interp(prof, u) if prof else _squeeze(u, a0, a1) * (2 * edge - w) for u in us]
    # it narrows on one side and opens on the other (half of each Carrera set): the road ends one lane further
    # over, and its middle goes there along the piece
    shifts = narrow is not None and narrow.get("out", narrow["side"]) != narrow["side"]
    if shifts:
        sgn = 1.0 if narrow["side"] == "left" else -1.0
        mid = [-sgn * (d / 2 if u <= 0.5 else 2 * edge - w - d / 2) for u, d in zip(us, squeeze)]
        at_ = [(px - o * math.sin(ph), py + o * math.cos(ph), ph) for (px, py, ph), o in zip(poses, mid)]
        poses = [at_[0], *((x1, y1, math.atan2(y2 - y0, x2 - x0)) for (x0, y0, _), (x1, y1, _), (x2, y2, _)
                           in zip(at_, at_[1:], at_[2:])), at_[-1]]
    documented = p.get("lane_lengths_mm") or {}
    lane_len = [float(documented.get("left") or lane_len[0]), float(documented.get("right") or lane_len[1])]

    def side(off: float) -> list[list[float]]:
        return [[round(px - off * math.sin(ph), 1), round(py + off * math.cos(ph), 1)] for px, py, ph in poses]

    def side_at(offs: list[float]) -> list[list[float]]:  # a varying offset, one per sample
        return [[round(px - o * math.sin(ph), 1), round(py + o * math.cos(ph), 1)] for (px, py, ph), o in zip(poses, offs)]

    outline = side(edge) + side(-edge)[::-1]
    slots = [[half] * len(poses), [-half] * len(poses)]  # per lane, its slot's offset from the middle (+ = left)
    edges = None  # [left, right] edge offset per sample, where they are not the usual ±edge
    prof = p.get("cross_section")
    if prof:  # hairpin set: a wider road, its slots closer together: [u, outer edge, outer slot, inner slot, inner edge]
        walked_at = [0.0]
        for (x0, y0, _), (x1, y1, _) in zip(poses, poses[1:]):
            walked_at.append(walked_at[-1] + math.hypot(x1 - x0, y1 - y0))
        out = -sign  # offsets are taken towards the outer side: left (+) in a right turn
        cols = [[out * _interp([[r[0], r[k]] for r in prof], w / walked_at[-1]) for w in walked_at] for k in (1, 2, 3, 4)]
        e_out, l_out, l_in, e_in = cols
        edges = [e_out, e_in] if out > 0 else [e_in, e_out]
        outline = side_at(edges[0]) + side_at(edges[1])[::-1]
        slots = [l_out, l_in] if out > 0 else [l_in, l_out]
    if shifts:  # seen from the middle of the road both edges come in, then both open
        edges = [[edge - d / 2 for d in squeeze], [d / 2 - edge for d in squeeze]]
        outline = side_at(edges[0]) + side_at(edges[1])[::-1]
        ride = [d / (2 * edge - w) for d in squeeze]  # how far across the moving slot is: as the edge, or its own way
        if narrow.get("slot_profile"):
            ride = [_interp(narrow["slot_profile"], min(u, 1 - u)) for u in us]
        moving = [sgn * (half - 2 * half * f) if u <= 0.5 else -sgn * (3 * half - 2 * half * f) for u, f in zip(us, ride)]
        pair = [[(o if u <= 0.5 else -sgn * half) - m for u, o, m in zip(us, moving, mid)],
                [(-sgn * half if u <= 0.5 else o) - m for u, o, m in zip(us, moving, mid)]]
        slots = pair if sgn > 0 else pair[::-1]
    elif narrow:  # one edge comes in; the slot on that side rides along it, the other slot stays straight
        sgn = 1.0 if narrow["side"] == "left" else -1.0
        moved = [sgn * (edge - d) for d in squeeze]            # the narrowed edge; the other one stays
        # how far the moving slot keeps from the moving edge: half a lane, less where the slots stay
        # apart at the narrowest (chicane: slot_gap_mm); they meet when the track is one lane wide
        d_min = w - half - float(narrow.get("slot_gap_mm", 0))
        ride = [sgn * (edge - d - half - (d_min - half) * d / (2 * edge - w)) for d in squeeze]
        stay = [-sgn * half] * len(poses)
        outline = (side_at(moved) + side(-sgn * edge)[::-1]) if sgn > 0 else (side(edge) + side_at(moved)[::-1])
        slots = [ride, stay] if sgn > 0 else [stay, ride]
    lanes_drawn = [side_at(o) for o in slots]

    def band(a: float, b: float) -> list[list[float]]:
        if edges:  # along the piece's own edges, which move
            base = edges[0] if a > 0 else edges[1]
            return side_at([o + a - (edge if a > 0 else -edge) for o in base]) + \
                side_at([o + b - (edge if a > 0 else -edge) for o in base])[::-1]
        return side(a) + side(b)[::-1]

    n_sec, m = _sections(p), len(outline) // 2
    joints = [[outline[j], outline[len(outline) - 1 - j]] for j in
              (round(k * (m - 1) / n_sec) for k in range(1, n_sec))]  # across the road, between sections
    borders = {}
    for name_, sgn in (("left", 1.0), ("right", -1.0)):
        kind = border.get(name_)
        if kind:
            borders[name_] = {"kind": kind, "strip": band(sgn * edge, sgn * (edge + STRIP_MM)),
                              "rail": band(sgn * (edge + STRIP_MM), sgn * (edge + STRIP_MM + RAIL_MM))
                              if kind == "rail" else None}
    drawn = {"piece": p["id"], "kind": p["kind"], "turn": turn, "pose": _pose(pose), "end": _pose(poses[-1]),
             "placed": "at" in it, "loop": None, "lanes_mm": [round(v, 1) for v in lane_len],
             "outline": outline, "lanes": lanes_drawn,
             "borders": borders, "joints": joints, "level": level, "mark": _pose(mark or pose) if p["kind"] in MARKED else None}
    # room to slide on the outside of each slot, per sample: (mm, held by a guardrail)
    m_ = len(poses)
    left_edge, right_edge = outline[:m_], outline[m_:][::-1]
    room: list[list[tuple[float, bool]]] = [[], []]
    for k in range(m_):
        dh = (poses[min(k + 1, m_ - 1)][2] - poses[max(k - 1, 0)][2] + math.pi) % (2 * math.pi) - math.pi
        for ln in (0, 1):
            pt = lanes_drawn[ln][k]
            sides = {"left": math.dist(pt, left_edge[k]), "right": math.dist(pt, right_edge[k])}
            # outside of the turn: a left turn slides off to the right; on a straight the closer edge counts
            out = "right" if dh > 1e-3 else "left" if dh < -1e-3 else min(sides, key=sides.get)
            kind = border.get(out)
            r = sides[out] + (STRIP_MM if kind in ("strip", "rail") else 0.0)
            if narrow and math.dist(left_edge[k], right_edge[k]) < 0.9 * 2 * edge:
                r = max(5.0, r - CAR_WIDTH_MM / 2)  # the road narrows: a slot on a one-lane road has no room beyond the car
            room[ln].append((r, kind == "rail"))
    # distance between the two drawn slots at each sample, and where along the piece (mm)
    gaps = [math.dist(a, b) for a, b in zip(*lanes_drawn)]
    walk = [0.0]
    for (x0, y0, _), (x1, y1, _) in zip(poses, poses[1:]):
        walk.append(walk[-1] + math.hypot(x1 - x0, y1 - y0))
    along = [length * w / walk[-1] for w in walk] if walk[-1] else [0.0] * len(poses)
    merge = ({"left": 0, "right": 1}[narrow["side"]]) if narrow else None  # the slot that rides into the other
    return {"p": p, "poses": poses, "length": length, "lane_len": lane_len, "at": at, "border": border,
            "drawn": drawn, "gaps": gaps, "along": along, "merge": merge, "room": room, "slots": slots}


def _slots_of(p: dict[str, Any], length: float) -> list[dict[str, Any]]:
    """The slot-topology points of a piece (catalog `slots.points`); a catalog without them (older, or a test's)
    gets them from the piece's `changer` / `narrow` fields."""
    if p.get("slots"):
        return list(p["slots"].get("points") or [])
    ident = {"0": "0", "1": "1"}
    ch, narrow = p.get("changer") or {}, p.get("narrow")
    if p.get("swaps_lanes"):  # a crossover: the slots swap sides, no choice
        return [{"kind": "swap", "at": 0.5, "default": {"0": "1", "1": "0"}, "switched": None, "sensor_at": None}]
    if p["kind"] == "changer":
        to = ch.get("to_lane")
        sm = {"1": "0"} if to == "left" else {"0": "1"} if to == "right" else {"0": "1", "1": "0"}
        at = ch.get("switch_at_mm")
        sensor = ch.get("sensor_at_mm")
        return [{"kind": "switch", "at": (at or 0.3 * length) / length, "default": ident, "switched": sm,
                 "sensor_at": (sensor or 0.0) / length, "sensor_estimated": sensor is None}]
    if narrow and narrow.get("side") in ("left", "right"):
        moving, straight = ("0", "1") if narrow["side"] == "left" else ("1", "0")
        return [{"kind": "merge", "at": narrow["from"], "default": {moving: straight, straight: straight},
                 "switched": None, "sensor_at": None},
                {"kind": "switch", "at": narrow["to"], "default": ident, "switched": {straight: moving},
                 "sensor_at": max(0.0, narrow["to"] - NARROW_SENSOR_MM / length), "sensor_estimated": True}]
    return []


def _thin(pts: list[tuple[float, float, bool]], dist: float) -> list[list[Any]]:
    """Keep the samples where the room changes by 3 mm or more or the guardrail flag flips."""
    out: list[list[Any]] = []
    for d, r, h in pts:
        if not out or abs(r - out[-1][1]) >= 3.0 or h != out[-1][2]:
            out.append([round(d / dist, 5) % 1.0, round(r, 1), h])
    return out


def _lanes(raw: dict[str, Any]) -> dict[Any, Any]:
    """A catalog lane map ({"0": "1", ...}) with lanes as 0 / 1 / "pit"."""
    def lane(v: Any) -> Any:
        return v if v == "pit" else int(v)
    return {lane(k): lane(v) for k, v in raw.items()}


def _network(points: list[dict[str, Any]]) -> tuple[list[float], list[str], list[bool], list[dict[str, Any]]]:
    """From the slot network: the lane changers (where a request does something, at their IR sensor), where each
    can send a car (to_left / to_right / both), whether its sensor position is an estimate, and the forced merges."""
    changers, moves, estimated, merges = [], [], [], []
    for sp in sorted(points, key=lambda q: q["at"]):
        if sp["kind"] == "switch" and sp["switched"]:
            to = {v for k, v in sp["switched"].items() if k != v and v in (0, 1)}
            if not to:
                continue
            changers.append(sp["sensor_at"] if sp["sensor_at"] is not None else sp["at"])
            moves.append("both" if to == {0, 1} else "to_left" if to == {0} else "to_right")
            estimated.append(sp["sensor_estimated"])
        elif sp["kind"] == "merge":
            for frm, to in sp["default"].items():
                if frm != to and frm in (0, 1):
                    merges.append({"at": sp["at"], "from_lane": frm, "to_lane": to})
    return changers, moves, estimated, merges


def _single_file(placed: list[dict[str, Any]], order: list[int], nominal: float,
                 width: float = CAR_WIDTH_MM) -> list[dict[str, Any]]:
    """Stretches of the circuit where two cars cannot be side by side: the slots come closer than a car's
    `width`. Each is the run of samples where the slots are closer than they normally are, around at least
    one sample under `width` (so the merging ramp is in). Returns [{"from", "to", "merging_lane"}] in mm
    from the start of the first piece (`from` may be > `to`: it crosses the start); `merging_lane` is the
    slot that rides into the other (0 left, 1 right), None when both close in (the hairpin set)."""
    pts: list[tuple[float, float, int | None]] = []  # (distance, slot gap, merging lane) round the circuit
    dist = 0.0
    for j in order:
        g = placed[j]
        pts += [(dist + a, gap, g["merge"]) for a, gap in zip(g["along"], g["gaps"])]
        dist += g["length"]
    n, zones, i = len(pts), [], 0
    tight = [gap < nominal - 1.0 for _, gap, _ in pts]
    if not any(tight) or all(tight):
        return []
    start = next(k for k in range(n) if not tight[k])  # walk the circuit from a normal sample
    k = 0
    while k < n:
        a = (start + k) % n
        if not tight[a]:
            k += 1
            continue
        run = []
        while k < n and tight[(start + k) % n]:
            run.append((start + k) % n)
            k += 1
        if min(pts[r][1] for r in run) < width:
            lo, hi = pts[run[0]][0], pts[run[-1]][0]
            lane = next((pts[r][2] for r in run if pts[r][2] is not None), None)
            zones.append({"from": lo, "to": hi, "merging_lane": lane})
    return zones


def build(items: Any, cat: dict[str, Any] | None = None, name: str = "") -> dict[str, Any]:
    """Lay the pieces where they are: one placed by hand (`at`) stays there, any other one follows the
    piece before it in the list. Pieces join where a piece's end meets another's start; the circuit
    is the loop through the finish line (the first piece if there is none)."""
    cat = cat or catalog()
    by_id = {p["id"]: p for p in cat["pieces"]}
    half, edge = cat["lane_spacing_mm"] / 2, cat["track_width_mm"] / 2
    if not isinstance(items, list) or len(items) > MAX_PIECES:
        raise AssemblerError(f"pieces: list of at most {MAX_PIECES} pieces")

    placed: list[dict[str, Any]] = []
    pose = (0.0, 0.0, 0.0)
    for i, it in enumerate(items):
        p = by_id.get(it.get("piece")) if isinstance(it, dict) else None
        if p is None:
            raise AssemblerError(f"piece {i + 1}: unknown piece")
        pose = _at(it.get("at"), i) or pose
        placed.append(_place(p, it, i, pose, half, edge))
        pose = placed[-1]["poses"][-1]

    # joins: each piece's end to the closest start of another piece
    nxt: dict[int, int] = {}
    for a, pa in enumerate(placed):
        best = None
        for b, pb in enumerate(placed):
            gap = _joins(pa["poses"][-1], pb["poses"][0]) if b != a else None
            if gap is not None and (best is None or gap < best[0]):
                best = (gap, b)
        if best:
            nxt[a] = best[1]

    # the circuit: from the finish piece (else the first one), along the joins
    first = next((i for i, g in enumerate(placed) if g["p"].get("role") == "finish"), 0) if placed else None
    order: list[int] = []
    if first is not None:
        order = [first]
        while nxt.get(order[-1]) is not None and nxt[order[-1]] not in order:
            order.append(nxt[order[-1]])
    loops = []
    if order and nxt.get(order[-1]) == first and len(order) >= 2:
        loops.append(order)
    seen = set(order)
    for i in range(len(placed)):  # other loops (a second track beside the first, for more lanes)
        if i in seen:
            continue
        walk = [i]
        while nxt.get(walk[-1]) is not None and nxt[walk[-1]] not in walk and nxt[walk[-1]] not in seen:
            walk.append(nxt[walk[-1]])
        seen.update(walk)
        if nxt.get(walk[-1]) == i and len(walk) >= 2:
            loops.append(walk)
    for k, loop in enumerate(loops):
        for j in loop:
            placed[j]["drawn"]["loop"] = k
    starts = {j for j in nxt.values()}
    open_ends = [g["drawn"]["pose"] + ["start"] for j, g in enumerate(placed) if j not in starts] + \
                [g["drawn"]["end"] + ["end"] for j, g in enumerate(placed) if j not in nxt]

    # the circuit's figures, in driving order from the start of its first piece
    dist = 0.0
    lanes = [0.0, 0.0]  # per lane the car starts on (a lane swap crossover moves it to the other one)
    swapped = 0
    center: list[tuple[float, float]] = []
    slots: list[list[float]] = [[], []]  # per lane, its slot's offset from each point of `center` (mm, + = left)
    changers, moves, sectors, runs = [], [], [], []
    switch_points: list[dict[str, Any]] = []  # the slot network: see _network()
    room_pts: list[list[tuple[float, float, bool]]] = [[], []]  # per lane (distance, room mm, held) round the lap
    finish = pit_in = pit_out = pit_from = None
    pit_idx: list[int | None] = [None, None]  # positions in `order` of the pit entry and exit switches
    for k, j in enumerate(order):
        g = placed[j]
        p, length, lane_len = g["p"], g["length"], g["lane_len"]
        for side_, kind in g["border"].items():
            if not kind:
                continue
            last = runs[-1] if runs else None
            if last and last["side"] == side_ and last["kind"] == kind and last["to"] == dist:
                last["to"] = dist + length
            else:
                runs.append({"side": side_, "kind": kind, "from": dist, "to": dist + length})
        center += [(px, py) for px, py, _ in g["poses"][:-1]]
        for ln in (0, 1):
            slots[ln] += g["slots"][ln][:-1]
        at = dist + g["at"]
        role = p.get("role")
        for ln in (0, 1):
            room_pts[ln] += [(dist + a, r, h) for a, (r, h) in zip(g["along"], g["room"][ln])]
        for pt in _slots_of(p, length):  # the slot topology at this piece's switch points
            sensor = pt.get("sensor_at")
            switch_points.append({
                "at": dist + float(pt["at"]) * length, "kind": pt["kind"],
                "default": _lanes(pt["default"]), "switched": _lanes(pt["switched"]) if pt.get("switched") else None,
                "sensor_at": None if sensor is None else dist + float(sensor) * length,
                "sensor_estimated": bool(pt.get("sensor_estimated"))})
        if p["kind"] == "pit_entry" and pit_in is None:
            pit_idx[0], pit_in = k, at
            pit_from = {"left": 0, "right": 1}.get((p.get("changer") or {}).get("from_lane"))
        elif p["kind"] == "pit_exit" and pit_out is None:
            pit_idx[1], pit_out = k, at
        elif role == "finish" and finish is None:
            finish = at
        elif role == "sector":
            sectors.append(at)
        lanes = [lanes[0] + lane_len[swapped], lanes[1] + lane_len[1 - swapped]]
        if p.get("swaps_lanes"):
            swapped = 1 - swapped
        dist += length

    changers, moves, estimated, merges = _network(switch_points)
    head = placed[first]["poses"][0] if order else (0.0, 0.0, 0.0)
    x, y, h = placed[order[-1]]["poses"][-1] if order else head
    gap = math.hypot(x - head[0], y - head[1])
    turn_err = abs((math.degrees(h - head[2]) + 180) % 360 - 180)
    closed = bool(loops) and loops[0] is order
    out: dict[str, Any] = {
        "name": name,
        "pieces": [g["drawn"] for g in placed],
        "order": order,
        "loops": [{"pieces": len(lp), "length_mm": round(sum(placed[j]["length"] for j in lp), 1)} for lp in loops],
        "open_ends": open_ends,
        "length_mm": round(dist, 1),
        "lanes_mm": [round(v, 1) for v in lanes],
        "closure": {"closed": closed, "gap_mm": round(gap, 1), "angle_deg": round(turn_err, 1),
                    "end": [round(x, 1), round(y, 1), round(math.degrees(h) % 360, 1)], "start": _pose(head)},
        "parts": _parts(items, by_id),
        "pit_lane": _pit_lane([placed[j]["poses"] for j in order], *pit_idx, half, edge, cat["lane_spacing_mm"]),
        "geometry": None,
    }
    if closed and len(center) >= 8:
        frac = [round(d / dist, 5) % 1.0 for d in changers]
        fin = finish or 0.0
        zones = _single_file(placed, order, 2 * half)
        out["geometry"] = {
            "name": name,
            "points": [[round(px / 1000, 4), round(py / 1000, 4)] for px, py in center],
            "lane_offset": half / 1000,
            # per lane, its slot's offset from each point (m, + = left): not always ±lane_offset, the slots of a
            # hairpin or of a narrowing come together
            "lane_offsets": [[round(o / 1000, 4) for o in lane] for lane in slots],
            "length_m": [round(v / 1000, 3) for v in lanes],
            "changers": frac,
            # per changer, where a car can go: to_left (lane 0), to_right (lane 1) or both
            "changer_moves": moves,
            # per changer: True when its sensor position is an estimate (the narrowing exit's)
            "changer_estimated": estimated,
            # forced merges (the narrowing's): `at` lap fraction, the lane a car is on and the one it is put on
            "merges": [{"at": round(m["at"] / dist, 5) % 1.0, "from_lane": m["from_lane"], "to_lane": m["to_lane"]}
                       for m in merges],
            # the slot network, in driving order: where a car's lane is decided. `default` = what happens without a
            # lane-change request (identity at a switch; the forced move of a merge or a crossover), `switched` = with
            # it (null = no choice); lanes 0 / 1 / "pit"; `at` and `sensor_at` lap fractions
            # room to slide outside each slot, per lane [[u, room_mm, held], ...] (a point where it changes by 3 mm or
            # more, or where a guardrail starts / ends): the road edge's distance on the outside of the turn (the
            # closer edge on a straight) plus a border strip (110 mm) on that side; held = a guardrail there.
            # `room_ref_mm`: a plain road's outside room plus one border, what the simulator's slip limit is set for
            "room": [_thin(pts, dist) for pts in room_pts],
            "room_ref_mm": round(half + STRIP_MM, 1),
            "switch_points": [{"at": round(sp["at"] / dist, 5) % 1.0, "kind": sp["kind"], "default": sp["default"],
                               "switched": sp["switched"],
                               "sensor_at": None if sp["sensor_at"] is None else round(sp["sensor_at"] / dist, 5) % 1.0,
                               "sensor_estimated": sp["sensor_estimated"]} for sp in switch_points],
            # where two cars cannot be side by side (the slots closer than a car, CAR_WIDTH_MM): [from, to]
            # fractions of the centre line (from > to = across the start), and per zone the slot that
            # rides into the other (0 / 1) or None (both close in)
            "single_file": [[round(z["from"] / dist, 5) % 1.0, round(z["to"] / dist, 5) % 1.0] for z in zones],
            "single_file_merging": [z["merging_lane"] for z in zones],
            "finish": round(fin / dist, 5) % 1.0,
            # Check Lanes (CU sectors 2, 3…), in driving order from the finish line
            "sectors": sorted((round(d / dist, 5) % 1.0 for d in sectors), key=lambda u: (u - fin / dist) % 1.0),
            "pit": [round(pit_in / dist, 5) % 1.0, round(pit_out / dist, 5) % 1.0]
            if pit_in is not None and pit_out is not None else None,
            # the lane the pit entry is taken from (0 left, 1 right): a car must be on it first
            "pit_lane_from": pit_from if pit_in is not None and pit_out is not None else None,
            # side "left" = lane 0's side; fractions of the centre line, like changers
            "borders": [{"side": b["side"], "kind": b["kind"], "from": round(b["from"] / dist, 5) % 1.0,
                         "to": round(b["to"] / dist, 5) % 1.0 or 1.0} for b in runs],
        }
    return out


def _pit_lane(piece_poses: list[list[tuple[float, float, float]]], entry: int | None, exit_: int | None,
              half: float, edge: float, spacing: float) -> dict[str, Any] | None:
    """The pit lane, drawn: it leaves the right lane along the entry switch, runs one lane further out
    (`spacing`) along the pieces between, and comes back along the exit switch. None without both."""
    if entry is None or exit_ is None:
        return None
    order, j = [entry], entry
    while j != exit_ and len(order) <= len(piece_poses):
        j = (j + 1) % len(piece_poses)
        order.append(j)
    lane, outer, inner = [], [], []
    for j in order:
        poses = piece_poses[j]
        last = len(poses) - 1
        for k, (px, py, ph) in enumerate(poses if j == exit_ else poses[:-1]):
            u = k / last
            ease = u * u * (3 - 2 * u)
            w = spacing * (ease if j == entry else 1 - ease if j == exit_ else 1.0)
            for pts, off in ((lane, -(half + w)), (outer, -(edge + w)), (inner, -edge)):
                pts.append([round(px - off * math.sin(ph), 1), round(py + off * math.cos(ph), 1)])
    length = sum(math.dist(a, b) for a, b in zip(lane, lane[1:]))
    return {"lane": lane, "band": inner + outer[::-1], "length_mm": round(length, 1)}


def _parts(items: list[dict[str, Any]], by_id: dict[str, Any]) -> list[dict[str, Any]]:
    """Pieces to buy (Carrera sells no flat crossing: no piece is driven through twice per lap)."""
    return [{"piece": k, "count": v} for k, v in sorted(Counter(it["piece"] for it in items).items())]


def _photo(raw: Any) -> dict[str, Any] | None:
    """The photo laid under the plan: a data URL and its placement (mm, degrees, 0..1)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise AssemblerError("photo: object expected")
    src = raw.get("src")
    if not isinstance(src, str) or not src.startswith("data:image/") or len(src) > MAX_PHOTO:
        raise AssemblerError(f"photo: image data URL of at most {MAX_PHOTO // 1000} kB expected")
    out = {"src": src}
    for key, default in (("x", 0.0), ("y", 0.0), ("width", 3000.0), ("rot", 0.0), ("opacity", 0.5)):
        v = raw.get(key, default)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
            raise AssemblerError(f"photo: {key} must be a number")
        out[key] = float(v)
    out["opacity"] = min(1.0, max(0.0, out["opacity"]))
    return out


class LayoutStore:
    """Assembled layouts, one JSON file each."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def _path(self, name: str) -> Path:
        return self.folder / f"{hashlib.sha1(name.casefold().encode()).hexdigest()[:16]}.json"

    def get(self, name: str) -> dict[str, Any] | None:
        path = self._path(name)
        if not name or not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def list(self) -> list[dict[str, Any]]:
        out = []
        for path in sorted(self.folder.glob("*.json")) if self.folder.is_dir() else []:
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
                name, pieces = str(doc["name"]), list(doc["pieces"])
            except (OSError, ValueError, KeyError, TypeError):
                continue  # not a layout file
            row = {"name": name, "pieces": len(pieces), "lanes_mm": None, "closed": False,
                   "photo": bool(doc.get("photo")), "updated": doc.get("updated"), "broken": False}
            try:
                b = build(pieces, name=name)
                row.update(lanes_mm=b["lanes_mm"], closed=b["closure"]["closed"])
            except (AssemblerError, KeyError, TypeError, ValueError):
                row["broken"] = True  # a piece the catalog no longer has: listed so it can be deleted
            out.append(row)
        return sorted(out, key=lambda d: d["name"].casefold())

    def save(self, name: Any, pieces: Any, photo: Any = None) -> dict[str, Any]:
        name = str(name or "").strip()[:NAME_MAX]
        if not name:
            raise AssemblerError("name: the layout needs a name")
        build(pieces)  # validates the pieces
        doc = {"name": name, "pieces": [{"piece": it["piece"], **{k: it[k] for k in ("turn", "border", "at", "level") if it.get(k)}}
                                        for it in pieces],
               "photo": _photo(photo), "updated": time.strftime("%Y-%m-%dT%H:%M:%S")}
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self._path(name)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        return doc

    def delete(self, name: str) -> bool:
        path = self._path(str(name or ""))
        if path.is_file():
            path.unlink()
            return True
        return False
