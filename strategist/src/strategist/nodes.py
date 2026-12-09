"""The track as a chain of nodes: what is coming, for any layout (assembled or generated).

Nodes are the points where the driving situation changes: a lane changer, the start / end of a
single-file zone, the pit entry / exit, a sensor (the finish line, the check-lane sectors) and a tight
corner (curvature above `TIGHT_K`, one node per corner, at its entry). `extract_nodes(geometry)` derives
them from the geometry RaceLab publishes (`changers`, `single_file`, `pit`, `sectors`, `points`,
`length_m`, `finish`): the same code runs in training and live. Positions are lap fractions from the
finish line, like the cars' `s`.

Between two consecutive nodes lies a stretch: its length, how much shorter lane 0 is than lane 1 over
it, the tight corners inside, and whether two cars can be side by side (not in a single-file zone).
`node_features(nodes, s, length)` returns the next K_NODES ahead as a fixed-size vector, zero-padded.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

NODE_TYPES = ("changer", "sf_start", "sf_end", "pit_in", "pit_out", "sensor", "corner")
K_NODES = 4
NODE_FEATS = len(NODE_TYPES) + 5  # one-hot, distance, stretch length, lane advantage, corners, side by side
TIGHT_K = 2.0  # 1/m: a curve tighter than a 0.5 m radius is a tight corner
NODE_DIM = K_NODES * NODE_FEATS
MAX_DIST_M, MAX_STRETCH_M, LANE_ADV_M, MAX_CORNERS = 10.0, 5.0, 1.0, 3.0


@dataclass
class Node:
    u: float  # lap fraction from the finish line
    type: str
    stretch_m: float = 0.0  # from the previous node to this one
    lane_adv_m: float = 0.0  # lane 1 length minus lane 0 length over that stretch (+ = lane 0 shorter)
    corners: int = 0  # tight corners strictly inside it
    side_by_side: bool = True  # two cars can run abreast there


_CACHE: dict[int, tuple[dict, list[Node]]] = {}


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v


def _fractions(values, fin: float) -> list[float]:
    return [(float(v) - fin) % 1.0 for v in values or () if _num(v)]


def extract_nodes(geometry: dict | None) -> list[Node]:
    """The nodes of a geometry in driving order from the line (cached per geometry object)."""
    if not geometry:
        return []
    hit = _CACHE.get(id(geometry))
    if hit is not None and hit[0] is geometry:
        return hit[1]
    nodes = _extract(geometry)
    if len(_CACHE) > 8:
        _CACHE.clear()
    _CACHE[id(geometry)] = (geometry, nodes)
    return nodes


def _extract(geo: dict) -> list[Node]:
    fin = float(geo["finish"]) if _num(geo.get("finish")) else 0.0
    raw: list[tuple[float, str]] = [(0.0, "sensor")]
    raw += [(u, "sensor") for u in _fractions(geo.get("sectors"), fin)]
    raw += [(u, "changer") for u in _fractions(geo.get("changers"), fin)]
    zones = []
    for z in geo.get("single_file") or ():
        if isinstance(z, (list, tuple)) and len(z) == 2 and all(map(_num, z)):
            a, b = (z[0] - fin) % 1.0, (z[1] - fin) % 1.0
            zones.append((a, b))
            raw += [(a, "sf_start"), (b, "sf_end")]
    pit = geo.get("pit")
    if isinstance(pit, (list, tuple)) and len(pit) == 2 and all(map(_num, pit)):
        raw += [((pit[0] - fin) % 1.0, "pit_in"), ((pit[1] - fin) % 1.0, "pit_out")]

    pts, lengths = geo.get("points"), geo.get("length_m")
    lens = list(lengths) if isinstance(lengths, (list, tuple)) and len(lengths) == 2 else None
    lap = float(np.mean(lens)) if lens else (float(lengths) if _num(lengths) else 0.0)
    mid = e0 = e1 = None
    if pts is not None and len(pts) >= 8 and _num(geo.get("lane_offset")):
        p = np.asarray(pts, dtype=float)
        t = np.roll(p, -1, axis=0) - np.roll(p, 1, axis=0)
        t /= np.maximum(np.linalg.norm(t, axis=1, keepdims=True), 1e-12)
        normal = np.stack([-t[:, 1], t[:, 0]], axis=1)
        off = float(geo["lane_offset"])
        centre = np.linalg.norm(np.roll(p, -1, axis=0) - p, axis=1)
        total = centre.sum()
        mid = (np.cumsum(centre) - centre / 2) / total  # lap fraction (path) of each edge's middle
        mid = (mid - fin) % 1.0
        for sign, name in ((1, "e0"), (-1, "e1")):
            q = p + sign * off * normal
            edge = np.linalg.norm(np.roll(q, -1, axis=0) - q, axis=1)
            scale = (lens[0 if sign > 0 else 1] if lens else lap) / edge.sum()
            if name == "e0":
                e0 = edge * scale
            else:
                e1 = edge * scale
        # tight corners: runs of |curvature| > TIGHT_K, a node at each run's entry
        if lap:
            heading = np.arctan2(t[:, 1], t[:, 0])
            dh = (np.roll(heading, -1) - np.roll(heading, 1) + np.pi) % (2 * np.pi) - np.pi
            step = (centre + np.roll(centre, 1)) / 2 * (lap / total)
            kappa = np.abs(dh) / np.maximum(2 * step, 1e-9)
            kappa = np.convolve(np.r_[kappa[-2:], kappa, kappa[:2]], np.ones(5) / 5, mode="valid")
            tight = kappa > TIGHT_K
            if tight.any() and not tight.all():
                start = int(np.argmin(tight))  # a straight sample: walk the circuit from there
                n, k = len(tight), 0
                while k < n:
                    i = (start + k) % n
                    if tight[i]:
                        raw.append((float(mid[i]), "corner"))
                        while k < n and tight[(start + k) % n]:
                            k += 1
                    else:
                        k += 1
    raw.sort()
    nodes = [Node(u, kind) for u, kind in raw]
    corners = [n.u for n in nodes if n.type == "corner"]
    for i, node in enumerate(nodes):
        prev = nodes[i - 1] if len(nodes) > 1 else None
        if prev is None:
            node.stretch_m = lap
            continue
        a, b = prev.u, node.u
        span = (b - a) % 1.0 or 1.0
        node.stretch_m = span * lap
        node.corners = sum(1 for c in corners if 0.0 < (c - a) % 1.0 < span)
        if mid is not None:
            inside = ((mid - a) % 1.0) < span
            node.lane_adv_m = float(e1[inside].sum() - e0[inside].sum())
        node.side_by_side = not any(_between(a, z) for z in zones)  # it starts inside a single-file zone
    return nodes


def _between(u: float, zone: tuple[float, float]) -> bool:
    a, b = zone
    return (a <= u < b) if a <= b else (u >= a or u < b)


def node_features(nodes: list[Node], s: float | None, lap_m: float | None) -> list[float]:
    """The next K_NODES nodes ahead of lap fraction `s`: per node the type one-hot, the distance ahead
    (m / MAX_DIST_M, cap 1.5), and the stretch up to it (length / MAX_STRETCH_M cap 2, lane 0's
    advantage, tight corners / MAX_CORNERS cap 1, side by side 1 / 0). Zero-padded; all zeros when the
    position or the lap length is unknown."""
    out = [0.0] * NODE_DIM
    if not nodes or s is None or not lap_m:
        return out
    ahead = sorted((((n.u - s) % 1.0) or 1.0, i) for i, n in enumerate(nodes))[:K_NODES]
    for k, (frac, i) in enumerate(ahead):
        node = nodes[i]
        base = k * NODE_FEATS
        out[base + NODE_TYPES.index(node.type)] = 1.0
        out[base + 7] = min(frac * lap_m / MAX_DIST_M, 1.5)
        out[base + 8] = min(node.stretch_m / MAX_STRETCH_M, 2.0)
        out[base + 9] = max(-1.0, min(1.0, node.lane_adv_m / LANE_ADV_M))
        out[base + 10] = min(node.corners / MAX_CORNERS, 1.0)
        out[base + 11] = 1.0 if node.side_by_side else 0.0
    return out
