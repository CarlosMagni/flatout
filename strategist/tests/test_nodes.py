"""Track nodes: extraction from a geometry (assembled or generated), the stretches, the fixed-size features."""

from __future__ import annotations

import json

import numpy as np
import pytest

from strategist.env import LAYOUTS_DIR, load_layout_geometry
from strategist.nodes import K_NODES, NODE_DIM, NODE_FEATS, NODE_TYPES, extract_nodes, node_features

# a stadium: two straights joined by half circles (counter-clockwise), lane 0 inside; lengths in m
import math

R, STRAIGHT = 0.4, 1.2
PTS = ([[x, 0.0] for x in np.linspace(0, STRAIGHT, 13)[:-1]]
       + [[STRAIGHT + R * math.sin(a), R - R * math.cos(a)] for a in np.linspace(0, math.pi, 25)[:-1]]
       + [[x, 2 * R] for x in np.linspace(STRAIGHT, 0, 13)[:-1]]
       + [[-R * math.sin(a), R + R * math.cos(a)] for a in np.linspace(0, math.pi, 25)[:-1]])
LAP = 2 * STRAIGHT + 2 * math.pi * R
GEO = {"points": PTS, "lane_offset": 0.03, "length_m": [LAP - 2 * math.pi * 0.03, LAP + 2 * math.pi * 0.03],
       "changers": [0.1, 0.6], "pit": [0.85, 0.95], "finish": 0.0, "sectors": [0.45],
       "single_file": [[0.2, 0.3]], "single_file_merging": [0]}


def test_the_nodes_in_driving_order_with_their_stretches():
    nodes = extract_nodes(GEO)
    kinds = [n.type for n in nodes]
    assert [n.u for n in nodes] == sorted(n.u for n in nodes)
    assert kinds.count("corner") == 2 and kinds.count("sf_start") == kinds.count("sf_end") == 1
    for kind in ("changer", "pit_in", "pit_out"):
        assert kind in kinds
    assert kinds[0] == "sensor" and nodes[0].u == 0.0
    assert sum(n.stretch_m for n in nodes) == pytest.approx(sum(GEO["length_m"]) / 2, rel=1e-3)  # they tile the lap
    end = next(n for n in nodes if n.type == "sf_end")
    assert end.side_by_side is False                          # the stretch up to the zone's end is single file
    assert next(n for n in nodes if n.type == "pit_in").side_by_side is True
    # round a left-hand loop lane 0 (inside) is shorter: over the whole lap by 2 x offset x 2 pi
    assert sum(n.lane_adv_m for n in nodes) == pytest.approx(GEO["length_m"][1] - GEO["length_m"][0], rel=1e-2)
    assert sum(n.corners for n in nodes) <= 2


def test_features_are_a_fixed_size_padded_chain():
    nodes = extract_nodes(GEO)
    f = np.array(node_features(nodes, 0.05, LAP)).reshape(K_NODES, NODE_FEATS)
    assert f.shape == (K_NODES, NODE_FEATS) and len(node_features(nodes, 0.05, LAP)) == NODE_DIM
    assert NODE_TYPES[int(np.argmax(f[0][:len(NODE_TYPES)]))] == "changer"   # the 0.1 changer is next
    assert f[0][7] == pytest.approx(0.05 * LAP / 10.0)                          # its distance, normalised
    assert (np.diff(f[:, 7]) >= 0).all()                                        # ordered by distance
    few = extract_nodes({"finish": 0.0, "length_m": 5.0, "changers": [0.5]})     # 2 nodes: padded with zeros
    p = np.array(node_features(few, 0.1, 5.0)).reshape(K_NODES, NODE_FEATS)
    assert p[2:].sum() == 0.0 and p[:2].sum() > 0
    assert sum(node_features([], 0.1, 5.0)) == 0 and sum(node_features(nodes, None, LAP)) == 0


def test_generated_tracks_give_nodes_too():
    from racelab.sim.track import track_for

    seen = set()
    for seed in range(5, 14):
        geo = track_for(seed).geometry()
        nodes = extract_nodes(geo)
        seen |= {n.type for n in nodes}
        assert len(node_features(nodes, 0.2, geo["length_m"][0])) == NODE_DIM
    assert {"changer", "pit_in", "pit_out", "sensor", "corner", "sf_start", "sf_end"} <= seen  # zones included


@pytest.mark.skipif(not list(LAYOUTS_DIR.glob("*.json")), reason="no assembled layout saved on this machine")
def test_an_assembled_layout_has_nodes():
    name = json.loads(next(LAYOUTS_DIR.glob("*.json")).read_text())["name"]
    nodes = extract_nodes(load_layout_geometry(name))
    assert nodes and nodes[0].type == "sensor" and any(n.type == "corner" for n in nodes)
