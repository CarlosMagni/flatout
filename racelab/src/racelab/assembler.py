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
- the borders put along each piece's sides (`"border": {"left": "strip" | "rail", "right": …}`):
  a run-off strip, or a strip with a guardrail that stops a car leaving the slot;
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
STRIP_MM, RAIL_MM = 50.0, 12.0  # border strip width, guardrail thickness (drawing)
BORDERS = ("strip", "rail")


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
    return segs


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
        raise AssemblerError(f"piece {i + 1}: border is {{left, right}}: 'strip', 'rail' or null")
    sign = 1.0 if turn != "right" else -1.0
    length = sum(seg[0] for seg in segs)
    at = _mark(p, length)
    poses, lane_len, mark, walked, cur = [pose], [0.0, 0.0], None, 0.0, pose
    for seg in segs:
        seg_len, r, a = seg
        # straights need 2 points, except the pit switches: the pit lane bends away along them
        n = max(2, math.ceil(seg_len / STEP_MM)) if r or p["kind"] in ("pit_entry", "pit_exit") or p.get("narrow") else 1
        poses += [_advance(cur, seg, sign, seg_len * k / n) for k in range(1, n + 1)]
        if mark is None and at <= walked + seg_len:
            mark = _advance(cur, seg, sign, at - walked)
        # lane 0 is left of the driving direction: inside a left turn
        lane_len = [lane_len[0] + ((r - sign * half) * a if r else seg_len),
                    lane_len[1] + ((r + sign * half) * a if r else seg_len)]
        walked += seg_len
        cur = poses[-1]
    documented = p.get("lane_lengths_mm") or {}
    lane_len = [float(documented.get("left") or lane_len[0]), float(documented.get("right") or lane_len[1])]

    def side(off: float) -> list[list[float]]:
        return [[round(px - off * math.sin(ph), 1), round(py + off * math.cos(ph), 1)] for px, py, ph in poses]

    def side_at(offs: list[float]) -> list[list[float]]:  # a varying offset, one per sample
        return [[round(px - o * math.sin(ph), 1), round(py + o * math.cos(ph), 1)] for (px, py, ph), o in zip(poses, offs)]

    outline, lanes_drawn = side(edge) + side(-edge)[::-1], [side(half), side(-half)]
    narrow = p.get("narrow")
    if narrow:  # the track narrows on one side; its slots merge into one (narrowing) or come closer (chicane)
        sgn = 1.0 if narrow["side"] == "left" else -1.0
        w, a0, a1 = float(narrow["width_mm"]), float(narrow["from"]), float(narrow["to"])
        us = [j / (len(poses) - 1) for j in range(len(poses))]
        prof = narrow.get("edge_profile")
        widths = [_interp(prof, u) if prof else 2 * edge - _squeeze(u, a0, a1) * (2 * edge - w) for u in us]
        moved = [sgn * (-edge + wd) for wd in widths]            # the narrowed edge; the other one stays
        centre = [sgn * (-edge + wd / 2) for wd in widths]        # the middle of what is left
        if "merge_from" in narrow:
            k = [_squeeze(u, float(narrow["merge_from"]), float(narrow["merge_to"])) for u in us]
        else:
            k = [(2 * edge - wd) / (2 * edge - w) for wd in widths]
        gap = float(narrow.get("slot_gap_mm", 0)) / 2

        def merge(lane: float, side_: float) -> list[float]:
            return [lane + kk * (c + side_ * gap - lane) for kk, c in zip(k, centre)]

        outline = (side_at(moved) + side(-sgn * edge)[::-1]) if sgn > 0 else (side(edge) + side_at(moved)[::-1])
        lanes_drawn = [side_at(merge(half, 1.0)), side_at(merge(-half, -1.0))]

    def band(a: float, b: float) -> list[list[float]]:
        return side(a) + side(b)[::-1]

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
             "borders": borders, "mark": _pose(mark or pose) if p["kind"] in MARKED else None}
    return {"p": p, "poses": poses, "length": length, "lane_len": lane_len, "at": at, "border": border,
            "drawn": drawn}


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
    changers, moves, sectors, runs = [], [], [], []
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
        at = dist + g["at"]
        role = p.get("role")
        if p["kind"] == "changer":
            changers.append(at)
            moves.append(MOVES.get((p.get("changer") or {}).get("to_lane"), "both"))
        elif p["kind"] == "pit_entry" and pit_in is None:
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
        out["geometry"] = {
            "name": name,
            "points": [[round(px / 1000, 4), round(py / 1000, 4)] for px, py in center],
            "lane_offset": half / 1000,
            "length_m": [round(v / 1000, 3) for v in lanes],
            "changers": frac,
            # per changer, where a car can go: to_left (lane 0), to_right (lane 1) or both
            "changer_moves": moves,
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
        doc = {"name": name, "pieces": [{"piece": it["piece"], **{k: it[k] for k in ("turn", "border", "at") if it.get(k)}}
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
