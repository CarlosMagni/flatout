"""Measures a car's calibration sheet (docs/calibration.md) from recorded sessions, and stores it in the Garage.

    python -m imu_fusion.calibrate --car Audi --node 4 ~/.racelab/sessions/20261222-*        # shows it
    python -m imu_fusion.calibrate --car Audi --node 4 ~/.racelab/sessions/20261222-* --write

The sensor part comes from the moments the car stood dead quiet on the track (its chip then reads gravity alone) and
from its curves (which way the chip is turned). Too few of them: refused, and the sheet keeps what it had."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
import zlib
from pathlib import Path
from typing import Any

import numpy as np

from racelab import calibration

from .inputs import G
from .params import PATH

ACC, GYR = 8192.0, 65.5  # the node's ranges, counts per g and per deg/s
QUIET, STAND = 0.25, 80  # m/s² of fast noise under which a car stands; samples in a row that make a stand (0.8 s)
MIN_STANDS, MAX_SPREAD = 8, 3.0  # fewer stands, or stands that disagree by more degrees: no sheet


def lines(path: Path):
    """A text file, or its gzip, also one cut short (a session still being written)."""
    if path.exists():
        yield from path.open("rb")
        return
    d, buf = zlib.decompressobj(31), b""
    with open(f"{path}.gz", "rb") as f:
        while chunk := f.read(1 << 22):
            *out, buf = (buf + d.decompress(chunk)).split(b"\n")
            yield from out


def bases(paths: list[str]) -> list[str]:
    """Sessions from any of their files: .../20261222-135915-practice"""
    return sorted({re.sub(r"(-(radio\.txt|events\.jsonl|state\.jsonl)(\.gz)?|\.json)$", "", str(Path(p).expanduser())) for p in paths})


def samples(base: str, node: int) -> np.ndarray:
    """[(rx, seq, t_us, ax, ay, az, gx, gy, gz)] of a node, raw counts."""
    mark, out = b"'I,%d," % node, []
    for ln in lines(Path(base + "-radio.txt")):
        i = ln.find(mark)
        if i >= 0:
            v = ln[i + len(mark):ln.find(b"'", i + 1)].split(b",")
            if len(v) == 8:
                try:
                    out.append((float(ln[ln.index(b"[") + 1:ln.index(b",")]), *map(int, v)))
                except ValueError:
                    continue
    return np.array(out, dtype=float).reshape(-1, 9)


def stands(rows: np.ndarray) -> list[np.ndarray]:
    """The median acceleration (m/s², chip axes) of each moment the car stood dead quiet."""
    a, g, t = rows[:, 3:6] / ACC * G, np.radians(rows[:, 6:9] / GYR), rows[:, 0]
    if len(a) < STAND:
        return []
    d2 = np.r_[9.0, 9.0, np.abs(np.diff(a, 2, axis=0)).max(1)]
    quiet = (np.convolve(d2, np.ones(60) / 60, "same") < QUIET) & (np.abs(g).max(1) < 0.12)
    out, i = [], 0
    while i < len(quiet):
        j = i
        while j + 1 < len(quiet) and quiet[i] and quiet[j + 1] and t[j + 1] - t[j] < 0.05:
            j += 1
        if quiet[i] and j - i > STAND:
            out.append(np.median(a[i:j + 1], 0))
        i = j + 1
    return out


def sensor(node: int, sessions: list[np.ndarray]) -> dict[str, Any]:
    """The sensor part of the sheet; ValueError if the recordings do not tell."""
    rest = np.array([s for rows in sessions for s in stands(rows)]).reshape(-1, 3)
    if len(rest) < MIN_STANDS:
        raise ValueError(f"sensor: the car stood still {len(rest)} times, {MIN_STANDS} needed")
    med = np.median(rest, 0)
    sz = 1 if med[2] > 0 else -1
    # a curve's sideways acceleration is v w: of the yaw rate's sign when y points to the car's left
    curves = np.concatenate([rows[np.abs(rows[:, 8]) / GYR > 150] for rows in sessions])
    turn = np.sign(curves[:, 4] - med[1] / G * ACC) * np.sign(curves[:, 8]) * sz
    if len(turn) < 300 or abs(turn.mean()) < 0.5:
        raise ValueError(f"sensor: {len(turn)} samples in curves do not tell which way the chip is turned")
    sy = 1 if turn.mean() > 0 else -1
    signs = [sy * sz, sy, sz]  # a chip is turned, never mirrored
    v = rest * signs
    h2 = float((np.median(v, 0)[:2] ** 2).sum())
    if h2 > (0.6 * G) ** 2:
        raise ValueError("sensor: the chip is tilted by over 37 degrees")
    z0 = float(np.median(v, 0)[2] - math.sqrt(G * G - h2))  # x and y are right (the curves' radii say so), z is off
    u = v - [0, 0, z0]
    u /= np.linalg.norm(u, axis=1)[:, None]
    up = np.median(u, 0)
    up /= np.linalg.norm(up)
    spread = float(np.percentile(np.degrees(np.arccos(np.clip(u @ up, -1, 1))), 90))
    if spread > MAX_SPREAD:
        raise ValueError(f"sensor: the stands disagree by {spread:.1f} degrees (a loose chip, or a car put down askew)")
    return {"node": node, "signs": signs * 2, "up": [round(float(x), 4) for x in up], "z_offset": round(z0, 2),
            "radius_offset": 0.0, "stands": len(rest), "spread_deg": round(spread, 1), "date": time.strftime("%Y-%m-%d")}


def write(car: str, data: dict[str, Any], folder: Path = PATH.parents[1] / "garage") -> None:
    """The sheet's parts, to the Garage's file (RaceLab closed: two writers would lose each other's work)."""
    from racelab.garage import GarageStore

    g = GarageStore(folder)
    old = g.section(car, calibration.SECTION) or {}
    whole = {**(old.get("data") or {}), **data}
    g.set_section(car, calibration.SECTION, {"addon": "imu", "base_rev": old.get("rev"), "data": data, "summary": calibration.summary(whole)})


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m imu_fusion.calibrate", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sessions", nargs="+", help="recorded sessions (any of their files)")
    ap.add_argument("--car", required=True, help="its name in the Garage")
    ap.add_argument("--node", type=int, required=True, help="the radio number of its sensor")
    ap.add_argument("--write", action="store_true", help="store it in the Garage (RaceLab closed)")
    a = ap.parse_args()
    data: dict[str, Any] = {"schema": calibration.SCHEMA}
    try:
        data["sensor"] = sensor(a.node, [r for b in bases(a.sessions) if len(r := samples(b, a.node))])
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    print(json.dumps(data, indent=1))
    if a.write:
        write(a.car, data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
