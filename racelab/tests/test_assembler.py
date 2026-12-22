import math

import pytest

from racelab.assembler import AssemblerError, LayoutStore, build, catalog
from racelab.track import normalize_geometry

CAT = {
    "track_width_mm": 200, "lane_spacing_mm": 100,
    "pieces": [
        {"id": "s", "kind": "straight", "length_mm": 345},
        {"id": "c", "kind": "curve", "radius_mm": 400, "angle_deg": 30},
        {"id": "lc", "kind": "changer", "length_mm": 345, "changer": {"switch_at_mm": 100}},
        {"id": "lap", "kind": "sensor", "length_mm": 345, "sensor_at_mm": 300, "role": "finish"},
        {"id": "check", "kind": "sensor", "length_mm": 345, "role": "sector"},
        {"id": "lcc", "kind": "changer", "length_mm": 345, "radius_mm": 400, "angle_deg": 30, "turn": "right",
         "changer": {"to_lane": "left"}},
        {"id": "swap", "kind": "crossing", "length_mm": 690, "swaps_lanes": True, "lane_lengths_mm": {"left": 698, "right": 698}},
        {"id": "nogeo", "kind": "other", "length_mm": None},
    ],
}
C, S = {"piece": "c"}, {"piece": "s"}


def oval(first=S, turn="left"):
    curve = {"piece": "c", "turn": turn}
    return [first] + [curve] * 6 + [S] + [curve] * 6


def test_oval_closes_with_lane_lengths():
    b = build(oval(), CAT)
    assert b["closure"]["closed"] and b["closure"]["gap_mm"] < 0.5
    turn = 2 * math.pi
    assert b["lanes_mm"][0] == pytest.approx(690 + turn * 350, abs=0.2)  # lane 0 inside a left turn
    assert b["lanes_mm"][1] == pytest.approx(690 + turn * 450, abs=0.2)
    assert b["parts"] == [{"piece": "c", "count": 12}, {"piece": "s", "count": 2}]


def test_right_hand_loop_puts_lane_0_outside():
    b = build(oval(turn="right"), CAT)
    assert b["closure"]["closed"]
    assert b["lanes_mm"][0] > b["lanes_mm"][1]


def test_open_track_has_no_shape():
    b = build(oval()[:-1], CAT)
    assert not b["closure"]["closed"] and b["geometry"] is None
    assert b["closure"]["gap_mm"] > 100


def test_marks_and_shape_feed_racelab():
    items = oval(first={"piece": "lap"})
    items[7] = {"piece": "lc"}
    b = build(items, CAT)
    geo = b["geometry"]
    total = b["length_mm"]
    assert geo["finish"] == pytest.approx(300 / total, abs=1e-4)
    start_lc = 345 + 6 * 400 * math.pi / 6
    assert geo["changers"] == [pytest.approx(start_lc / total, abs=1e-4)]  # sensor not documented: the piece start
    assert geo["changer_moves"] == ["both"] and geo["sectors"] == []
    assert geo["pit"] is None
    norm = normalize_geometry(geo)
    assert norm["length_m"] == geo["length_m"] and norm["lane_offset"] > 0


def test_changer_acts_at_its_sensor():
    cat = {**CAT, "pieces": CAT["pieces"] + [
        {"id": "lc2", "kind": "changer", "length_mm": 345, "changer": {"sensor_at_mm": 40, "switch_at_mm": 200}},
        {"id": "lc3", "kind": "changer", "length_mm": 345, "changer": {}},
        {"id": "x", "kind": "crossing", "length_mm": 345}]}
    b = build([{"piece": "lc2"}, {"piece": "lc3"}, {"piece": "x"}, {"piece": "x"}], cat)
    assert [p["mark"][0] for p in b["pieces"][:2]] == [40.0, 345.0]  # its sensor; unknown: the piece start
    assert {"piece": "x", "count": 2} in b["parts"]


def test_drawn_piece_outline_and_lanes():
    p = build([S], CAT)["pieces"][0]
    assert p["lanes"][0][0] == [0.0, 50.0] and p["lanes"][1][-1] == [345.0, -50.0]
    assert p["outline"][0] == [0.0, 100.0]


def test_errors():
    with pytest.raises(AssemblerError):
        build([{"piece": "nope"}], CAT)
    with pytest.raises(AssemblerError):
        build([{"piece": "c", "turn": "up"}], CAT)


def test_store_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr("racelab.assembler.catalog", lambda: CAT)
    store = LayoutStore(tmp_path / "layouts")
    assert store.list() == [] and store.get("Salon") is None
    photo = {"src": "data:image/jpeg;base64,AAAA", "x": 10, "width": 2500, "opacity": 3}
    doc = store.save(" Salon ", oval(), photo)
    assert doc["name"] == "Salon" and doc["photo"]["opacity"] == 1.0
    assert store.get("salon")["pieces"][1] == {"piece": "c", "turn": "left"}
    [row] = store.list()
    assert row["closed"] and row["photo"] and row["pieces"] == 14
    with pytest.raises(AssemblerError):
        store.save("x", oval(), {"src": "http://example.com/a.jpg"})
    with pytest.raises(AssemblerError):
        store.save("", oval())
    (tmp_path / "layouts" / "old.json").write_text('{"name": "Old", "pieces": [{"piece": "gone"}]}')
    assert [(r["name"], r["broken"]) for r in store.list()] == [("Old", True), ("Salon", False)]
    assert store.delete("SALON") and [r["name"] for r in store.list()] == ["Old"]


def test_shipped_catalog_is_consistent():
    from racelab.assembler import _segments

    cat = catalog()
    ids = [p["id"] for p in cat["pieces"]]
    assert len(ids) == len(set(ids)) and cat["lane_spacing_mm"] == 99
    for p in cat["pieces"]:
        usable = bool(_segments(p)) and p.get("lanes") != 1
        assert usable or p["kind"] == "other" or p.get("lanes") == 1, p["id"]
        assert p["kind"] != "changer" or p["changer"]["to_lane"] in ("left", "right", "both"), p["id"]
    assert [p["id"] for p in cat["pieces"] if p.get("role") == "finish"][0] == "cu-connecting-section"
    # the starter oval of the editor: CU section, straights, two half turns of R1 60°
    half = [{"piece": "curve-r1-60", "turn": "left"}] * 3
    b = build([{"piece": "cu-connecting-section"}, {"piece": "straight"}, *half,
               {"piece": "straight"}, {"piece": "straight"}, *half])
    assert b["closure"]["closed"] and b["closure"]["gap_mm"] < 0.5
    assert b["lanes_mm"][0] == pytest.approx(4 * 345 + 2 * math.pi * 247.5, abs=0.5)
    assert b["geometry"]["finish"] == pytest.approx(172.5 / b["length_mm"], abs=1e-4)


def test_virtual_track_follows_the_plan():
    from racelab.sim.track import Track

    items = oval(first={"piece": "lap"})
    items[7] = {"piece": "lc"}
    b = build(items, CAT)
    track = Track(plan=b["geometry"])
    assert track.lanes[0].length == pytest.approx(b["lanes_mm"][0] / 1000, rel=2e-3)
    assert track.lanes[1].length == pytest.approx(b["lanes_mm"][1] / 1000, rel=2e-3)
    finish = b["geometry"]["finish"]
    assert track.changers == (pytest.approx((b["geometry"]["changers"][0] - finish) % 1.0),)
    assert track.geometry()["finish"] == 0.0


def test_app_uses_the_assembled_layout(tmp_path, monkeypatch):
    from .test_api import make_config, run, started, stopped
    from .test_records import post

    monkeypatch.setattr("racelab.assembler.catalog", lambda: CAT)

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            default_lap = app.sim.track.lanes[0].length
            r = await post(client, "assembler.save", name="Salon", pieces=oval(first={"piece": "lap"}))
            assert r["ok"] and r["result"]["layouts"][0]["closed"]
            assert not (await post(client, "assembler.save", name="Salon", pieces=[{"piece": "x"}]))["ok"]
            assert (await post(client, "layout.set", name="salon"))["ok"]
            lap = app.sim.track.lanes[0].length  # a new virtual CU, on the plan
            assert lap != pytest.approx(default_lap, rel=0.01)
            assert lap == pytest.approx(build(oval(), CAT)["lanes_mm"][0] / 1000, rel=2e-3)
            r = await post(client, "assembler.get", name="Salon")
            assert r["result"]["build"]["closure"]["closed"]
            assert (await post(client, "assembler.delete", name="Salon"))["ok"]
            assert app.sim.track.lanes[0].length == pytest.approx(default_lap)
        finally:
            await stopped(app, client)

    run(main())


def test_borders_are_drawn_merged_and_published():
    items = oval()
    for i in range(1, 7):  # the first half turn: border on its outer (right) side, guardrail on two pieces
        items[i] = {"piece": "c", "turn": "left", "border": {"right": "rail" if i < 3 else "strip"}}
    b = build(items, CAT)
    assert b["pieces"][1]["borders"]["right"]["rail"] and b["pieces"][4]["borders"]["right"]["rail"] is None
    runs = b["geometry"]["borders"]
    assert [(r["side"], r["kind"]) for r in runs] == [("right", "rail"), ("right", "strip")]
    assert runs[0]["to"] == pytest.approx(runs[1]["from"])
    assert normalize_geometry(b["geometry"])["borders"] == runs
    with pytest.raises(AssemblerError):
        build([{"piece": "s", "border": {"top": "rail"}}], CAT)



def test_real_catalog_kinds_compound_curve_swap_sectors():
    lcc = build([{"piece": "lcc", "turn": "left"}], CAT)["pieces"][0]
    assert lcc["turn"] == "right" and lcc["end"][2] == pytest.approx(330.0)  # fixed turn: 30° right after its lead
    assert lcc["lanes_mm"][0] == pytest.approx(345 + 450 * math.radians(30), abs=0.1)
    items = oval(first={"piece": "lap"})
    items[7] = {"piece": "check"}
    b = build(items, CAT)
    assert b["geometry"]["sectors"] == [pytest.approx((345 + 400 * math.pi + 172.5) / b["length_mm"], abs=1e-4)]
    swap = build([{"piece": "swap"}, {"piece": "s"}], CAT)
    assert swap["lanes_mm"] == [698 + 345, 698 + 345]
    with pytest.raises(AssemblerError):
        build([{"piece": "nogeo"}], CAT)


def test_pit_lane_runs_outside_the_right_lane():
    cat = {**CAT, "pieces": CAT["pieces"] + [
        {"id": "pin", "kind": "pit_entry", "length_mm": 345}, {"id": "pout", "kind": "pit_exit", "length_mm": 345}]}
    items = oval()
    items[0], items[7] = {"piece": "pin"}, {"piece": "pout"}  # entry, a half turn, exit
    pit = build(items, cat)["pit_lane"]
    assert pit["lane"][0] == [0.0, -50.0]  # leaves the right lane at the entry switch
    lane_y = [y for x, y in pit["lane"]]
    assert min(lane_y) < -149  # one lane further out (100 mm) somewhere along the way
    assert build(oval(), CAT)["pit_lane"] is None


def _placed(items, dx=0.0, dy=0.0):
    """The same pieces, each placed by hand where the chain put it (shifted by dx, dy)."""
    b = build(items, CAT)
    return [{**it, "at": {"x": p["pose"][0] + dx, "y": p["pose"][1] + dy, "rot": p["pose"][2]}}
            for it, p in zip(items, b["pieces"])]


def test_pieces_placed_by_hand_join_in_any_order():
    b = build([{"piece": "s", "at": {"x": 1000, "y": 500, "rot": 90}}], CAT)
    assert b["pieces"][0]["pose"] == [1000.0, 500.0, 90.0] and b["pieces"][0]["end"][:2] == [1000.0, 845.0]
    items = _placed(oval(first={"piece": "lap"}))
    chain = build(oval(first={"piece": "lap"}), CAT)
    shuffled = items[5:] + items[:5]  # list order no longer follows the track
    b = build(shuffled, CAT)
    assert b["closure"]["closed"] and b["lanes_mm"] == pytest.approx(chain["lanes_mm"], abs=0.5)
    assert shuffled[b["order"][0]]["piece"] == "lap"  # the circuit starts at the finish line
    assert b["open_ends"] == []


def test_moving_a_piece_opens_the_loop_and_a_second_track_is_another_loop():
    items = _placed(oval(first={"piece": "lap"}))
    items[3] = {**items[3], "at": {"x": 3000, "y": 3000, "rot": 0}}  # dragged away
    b = build(items, CAT)
    assert not b["closure"]["closed"] and b["geometry"] is None
    assert len(b["open_ends"]) == 4  # both ends of the gap, both ends of the moved piece
    # a second oval beside the first (one track width to its right): two loops, the circuit is the first
    beside = _placed(oval(), dy=-200)
    b = build(_placed(oval(first={"piece": "lap"})) + beside, CAT)
    assert [lp["pieces"] for lp in b["loops"]] == [14, 14] and b["closure"]["closed"]
    assert {p["loop"] for p in b["pieces"]} == {0, 1}
    assert b["lanes_mm"] == pytest.approx(build(oval(first={"piece": "lap"}), CAT)["lanes_mm"], abs=0.5)


def test_a_narrowing_squeezes_the_track_and_merges_the_lanes():
    cat = {**CAT, "pieces": CAT["pieces"] + [{"id": "nl", "kind": "other", "length_mm": 1380,
                                             "narrow": {"side": "left", "width_mm": 100, "from": 0.25, "to": 0.75}}]}
    p = build([{"piece": "nl"}], cat)["pieces"][0]
    n = len(p["outline"]) // 2
    left = [y for _, y in p["outline"][:n]]
    assert left[0] == 100 and min(left) == pytest.approx(0, abs=0.5)  # 200 wide -> one lane at the middle
    mid = len(p["lanes"][0]) // 2
    assert p["lanes"][0][mid][1] == p["lanes"][1][mid][1] == pytest.approx(-50, abs=0.5)  # one slot
    assert {y for _, y in p["lanes"][1]} == {-50}  # the other slot stays straight
    assert all(y - ly == pytest.approx(50, abs=0.5) for y, (_, ly) in zip(left, p["lanes"][0]))  # rides the edge
    assert p["lanes"][0][0][1] == 50 and p["lanes"][0][-1][1] == 50
    assert len(p["joints"]) == 3  # sold as 4 sections


def test_a_bridge_piece_is_kept_and_checked():
    b = build([{"piece": "lap", "level": 1}], CAT)
    assert b["pieces"][0]["level"] == 1
    with pytest.raises(AssemblerError):
        build([{"piece": "lap", "level": 2}], CAT)


def test_a_chicane_squeezes_the_track_but_keeps_both_slots():
    cat = {**CAT, "pieces": CAT["pieces"] + [{"id": "ch", "kind": "other", "length_mm": 1035, "narrow": {
        "side": "left", "width_mm": 120, "from": 0.45, "to": 0.55, "slot_gap_mm": 34,
        "edge_profile": [[0, 200], [0.5, 120], [1, 200]]}}]}
    p = build([{"piece": "ch"}], cat)["pieces"][0]
    mid = len(p["lanes"][0]) // 2
    gap = p["lanes"][0][mid][1] - p["lanes"][1][mid][1]
    assert gap == pytest.approx(34, abs=1)  # closer, never merged
    n = len(p["outline"]) // 2
    assert min(y for _, y in p["outline"][:n]) == pytest.approx(20, abs=1)  # left edge at -100 + 120


def test_the_hairpin_widens_the_road_and_brings_the_slots_closer():
    b = build([{"piece": "hairpin-entry", "turn": "right"}, {"piece": "hairpin-r1-60", "turn": "right"},
               {"piece": "hairpin-exit", "turn": "right"}])
    gap = lambda p, k: math.dist(p["lanes"][0][k], p["lanes"][1][k])  # noqa: E731
    entry, mid, exit_ = b["pieces"]
    assert gap(entry, 0) == pytest.approx(99, abs=0.5) and gap(mid, 5) == pytest.approx(37, abs=0.5)
    assert gap(exit_, -1) == pytest.approx(99, abs=0.5)
    n = len(mid["outline"]) // 2
    assert math.dist(mid["outline"][5], mid["outline"][-6]) == pytest.approx(198, abs=1)  # normal width: the wide asphalt is the shoulders
    assert math.dist(entry["outline"][0], entry["outline"][-1]) == pytest.approx(198, abs=0.5)  # joins normal track
    assert exit_["end"][2] == pytest.approx(180, abs=0.1)  # 180 degrees in all
    # right turn: the outer slot (left, lane 0) moves in, far from the outer edge; the inner one barely moves
    assert math.dist(mid["lanes"][0][5], mid["outline"][5]) == pytest.approx(113, abs=1)
    assert math.dist(mid["lanes"][1][5], mid["outline"][-6]) == pytest.approx(48, abs=1)


def test_an_end_piece_is_a_border_kind():
    b = build([{"piece": "lap", "border": {"left": "end"}}], CAT)
    assert b["pieces"][0]["borders"]["left"]["kind"] == "end"


def test_a_road_that_narrows_left_and_opens_right_ends_one_lane_further_right():
    b = build([{"piece": "straight"}, {"piece": "narrow-left-right"}])
    (x0, y0, _), (x1, y1, h) = b["pieces"][1]["pose"], b["pieces"][1]["end"]
    assert (round(x1 - x0), round(y1 - y0), h) == (1380, -99, 0)
    left, right = b["pieces"][1]["lanes"]
    assert left[0][1] == 49.5 and left[-1][1] == pytest.approx(-49.5, abs=0.5)  # the left slot moves over...
    assert max(abs(y + 49.5) for _, y in left[len(left) // 2:]) < 1  # ... before the middle, then runs straight on
    assert max(abs(y + 49.5) for _, y in right[:len(right) // 2]) < 1 and right[-1][1] == pytest.approx(-148.5, abs=0.5)


def test_each_slot_has_its_own_curvature_where_the_slots_come_together():
    from racelab.bots.profiles import curvature
    from racelab.track import normalize_geometry

    r1 = {"piece": "curve-r1-60", "turn": "right"}
    hairpin = [{"piece": p, "turn": "right"} for p in ("hairpin-entry", "hairpin-r1-60", "hairpin-exit")]
    leg = [{"piece": "straight"}, {"piece": "narrow-left-right"}]
    b = build([*leg, *hairpin, *leg[::-1], r1, r1, r1])
    assert b["closure"]["closed"]
    c = curvature(normalize_geometry(b["geometry"]))

    def at(mm):
        return round(mm / b["length_mm"] * c["n"])

    apex = at(5 * 345 + 86.25 + 1.5 * 297 * 1.0472)
    assert 1 / abs(c["lanes"][0][apex]) == pytest.approx(0.283, abs=0.01)  # the outer slot, not 0.3465
    assert 1 / abs(c["lanes"][1][apex]) == pytest.approx(0.246, abs=0.01)
    start = 5 * 345 + 2 * 86.25 + 297 * 3.1416
    kink = [c["lanes"][0][at(start + x)] for x in range(450, 650, 25)]
    assert 0.6 < max(kink) < 1.5  # the left slot's kink, measured +1.1 1/m by the cars' gyros
    assert max(abs(c["lanes"][1][at(start + x)]) for x in range(200, 600, 25)) < 0.1  # the right one runs straight
    plain = curvature(normalize_geometry({**b["geometry"], "lane_offsets": None}))
    assert plain["bends"] == plain["kappa"]  # a map without them: the corners are the centre line's, as before
