"""A car's calibration sheet (garage section "calibration"): the facts that do not change while it drives, measured
once from recorded sessions, then read by every part of RaceLab and written by none of them (docs/calibration.md)."""

from __future__ import annotations

import math
from typing import Any

SECTION, SCHEMA = "calibration", 1
# key -> (lowest, highest) believable value; a part with a value outside is refused whole: a car with half a motor is
# worse than one that is told "to calibrate"
MOTOR = {"k": (0.02, 1.5), "c": (-3.0, 6.0), "tau_acc": (0.05, 5.0), "tau_coast": (0.05, 20.0), "b0": (0.1, 15.0),
         "b1": (0.0, 10.0), "drag": (0.0, 3.0), "min_move": (1, 10), "latency_s": (0.0, 0.5)}
# m/s²: the most a car gains when its sheet has no `push_max`: past that the wheels slip, whatever `k`, `c` and `tau_acc` say (they give 6
# to 8 at throttle 12 to 15 and 2 m/s; the four cars did 3.8 to 4.1, 140 pushes, 2026-12-22 evening and 23)
PUSH_MAX = 4.0
SENSOR = {"z_offset": (-10.0, 10.0), "radius_offset": (-0.15, 0.15)}
CORNER_STEP_M = 0.05  # between two speeds of a corner of the sheet


def _num(x: Any, lo: float, hi: float) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and lo <= x <= hi


def _data(sections: Any) -> dict[str, Any]:
    d = ((sections or {}).get(SECTION) or {}).get("data") if isinstance(sections, dict) else None
    return d if isinstance(d, dict) and d.get("schema") == SCHEMA else {}


def motor(sections: Any) -> dict[str, Any] | None:
    """The motor part of a garage car's sections, valid and complete, or None (to calibrate)."""
    m = _data(sections).get("motor")
    if not isinstance(m, dict) or any(not _num(m.get(k), *r) for k, r in MOTOR.items()):
        return None
    if any(m.get(k) is not None and not _num(m[k], *r) for k, r in {"breakaway": (1, 15), "push_max": (1, 20)}.items()):
        return None
    return m


def sensor(sections: Any) -> dict[str, Any] | None:
    """The sensor part: node, axis signs, vertical (unit vector) and offsets, or None (to calibrate)."""
    s = _data(sections).get("sensor")
    if not isinstance(s, dict) or not _num(s.get("node"), 1, 255) or any(not _num(s.get(k, 0.0), *r) for k, r in SENSOR.items()):
        return None
    up, signs = s.get("up"), s.get("signs")
    if not isinstance(up, list) or len(up) != 3 or not all(_num(x, -1.01, 1.01) for x in up) or up[2] <= 0.2:
        return None
    if abs(math.sqrt(sum(x * x for x in up)) - 1.0) > 0.02 or not isinstance(signs, list) or len(signs) != 6 or any(x not in (1, -1) for x in signs):
        return None
    return s


def corners(sections: Any) -> dict[str, Any] | None:
    """The corners part: on one track (`length_m`), per corner and lane, the speeds this car's drivers held there again and
    again, every CORNER_STEP_M from `from_m` (m after the finish line). None: not measured, or one of them not believable."""
    c = _data(sections).get("corners")
    if not isinstance(c, dict) or not _num(c.get("length_m"), 1, 500) or not isinstance(c.get("held"), list):
        return None
    for h in c["held"]:
        if not isinstance(h, dict) or h.get("lane") not in (0, 1) or not _num(h.get("from_m"), 0, c["length_m"]) or (
                not isinstance(h.get("v"), list) or not h["v"] or any(not _num(v, 0.3, 6.0) for v in h["v"])):
            return None
    return c


def summary(data: dict[str, Any]) -> dict[str, Any]:
    """The section's head, for the Garage: which parts are measured, and when."""
    parts = {"sensor": sensor, "motor": motor}
    return {k: (data[k].get("date") if f({SECTION: {"data": data}}) else None) for k, f in parts.items()}
