"""The acceptance bench (tools/bench.py): its own truths, on data whose answer is known."""

import json
import sys
from pathlib import Path

import numpy as np
import pytest

from .synth import World, run
from .test_estimator import hub_for
from .test_replay_eval import Recorder

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench as B  # noqa: E402

pytestmark = pytest.mark.filterwarnings("ignore")


def test_the_lane_driven_is_told_from_the_radii_whatever_the_sensors_place_on_the_car():
    rng = np.random.default_rng(0)
    rc, off, r_off, y_off = 0.297, 0.0495, -0.028, 0.012
    ps, true = [], []
    for _ in range(300):
        lane, sign = int(rng.random() < 0.3), int(rng.choice([-1, 1]))
        r = rc - sign * (off if lane == 0 else -off) + r_off - sign * y_off
        ps.append({"R": r + rng.normal(0, 0.01), "sign": sign})
        true.append(lane)
    ps.append({"R": 0.08, "sign": 1})  # a slide
    f = B.lane_fit(ps, rc, off)
    assert abs(f["r_off"] - r_off) < 0.004 and abs(f["y_off"] - y_off) < 0.004
    assert ps.pop()["lane"] is None
    told = [(x["lane"], k) for x, k in zip(ps, true) if x["lane"] is not None]
    assert len(told) > 280 and np.mean([a == b for a, b in told]) > 0.99


def test_a_session_is_measured_from_a_fresh_start(tmp_path, monkeypatch):
    monkeypatch.setattr(B.Physics, "sample", B.Physics.sample)  # (put back after: the bench leaves it out)
    side, half = [{"piece": "straight"}] * 3, [{"piece": "curve-r1-60", "turn": "left"}] * 3
    world = World(pieces=[{"piece": "cu-connecting-section"}, *side, *half, {"piece": "straight"}, *side, *half])
    rec = Recorder(hub_for(world))
    assert rec.set_map(world.meta) is None
    run(rec, world, T=40.0)
    base = str(tmp_path / "20260101-000000-practice")
    Path(base + "-radio.txt").write_text("\n".join(rec.radio) + "\n")
    Path(base + "-events.jsonl").write_text("\n".join(json.dumps(e) for e in rec.events) + "\n")
    level = {1: {"up": np.array([0.0, 0.0, 1.0]), "z": 0.0, "rest": [0.0, 0.0, B.G]}}
    ov = [{"node_slots": {"1": 0}}]
    sheets = {"car": {"schema": 1, "sensor": {"node": 1, "signs": [1] * 6, "up": [0.0, 0.0, 1.0], "z_offset": 0.0, "radius_offset": 0.0}}}
    (r,) = B.session((base, ov, None, world.meta, level, sheets))
    f = B.pool([{**r, "passes": []}])
    assert not r["bad_status"] and f["tilt_off"][0] == 0 and f["used"][0] > 0.8 and f["wrong05"][0] < 0.05
    assert f["entry_med"][1] >= 5 and abs(f["entry_med"][0]) < 0.2
    # the same chip said to be glued 20 degrees off the sheet's vertical: seen
    a = np.array([np.sin(np.radians(20)), 0.0, np.cos(np.radians(20))])
    (r,) = B.session((base, ov, None, world.meta, {1: {"up": a, "z": 0.0, "rest": list(a * B.G)}}, sheets))
    assert B.pool([{**r, "passes": []}])["tilt_bad"][0] == 1.0
