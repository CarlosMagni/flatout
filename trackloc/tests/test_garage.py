"""RaceLab's garage as colours: cars from their photos map to the right slots, alike cars are ambiguous, and the
tracker names a car by its colours only when they are clearly one slot's."""

from __future__ import annotations

import pytest

pytest.importorskip("cv2")

from trackloc.appearance import distance  # noqa: E402
from trackloc.garage import garage_signatures  # noqa: E402
from trackloc.tracker import Detection, Tracker, TrackerConfig, TrackerMap  # noqa: E402

from test_appearance import photo, sig  # noqa: E402

RED, BLUE, YELLOW, RED2 = (40, 40, 215), (215, 120, 30), (30, 205, 225), (46, 44, 205)
DRIVERS = [{"slot": 0, "car": "Ferrari", "enabled": True}, {"slot": 1, "car": "porsche ", "enabled": True},
           {"slot": 2, "car": "", "enabled": True}, {"slot": 3, "car": "Ferrari", "enabled": False},
           {"slot": 4, "car": "Mini", "enabled": True}]
GARAGE = {"Ferrari": photo(RED), "Porsche": photo(BLUE, seed=1), "Mini": "data:image/jpeg;base64,AAAA"}


def test_cars_map_to_their_slots_through_the_driver_car_names():
    rep = garage_signatures(DRIVERS, GARAGE, 0.12)
    assert rep.cars == {0: "Ferrari", 1: "Porsche"}  # case and spaces aside; disabled and car-less drivers skipped
    assert distance(rep.signatures[0], sig(RED)) < 0.25 and distance(rep.signatures[1], sig(BLUE)) < 0.25
    assert 4 in rep.skipped and not rep.ambiguous
    assert garage_signatures([{"slot": 5, "car": "Lotus", "enabled": True}], GARAGE, 0.12).skipped[5].endswith("garage")


def test_two_alike_cars_are_reported_ambiguous():
    rep = garage_signatures([{"slot": 0, "car": "A", "enabled": True}, {"slot": 1, "car": "B", "enabled": True},
                             {"slot": 2, "car": "C", "enabled": True}],
                            {"A": photo(RED), "B": photo(RED2, seed=2), "C": photo(YELLOW)}, 0.12)
    assert [(a, b) for a, b, _ in rep.ambiguous] == [(0, 1)]
    assert any("AMBIGUOUS" in line and "slots 1 and 2" in line for line in rep.lines())


LENGTH = 10.0


def _tracker(sigs):
    tr = Tracker(TrackerMap(length=LENGTH), TrackerConfig())
    for slot, s in sigs.items():
        tr.set_signature(slot, s)
    return tr


def _run(tr, cars, frames=14):
    for i in range(frames):
        t = 0.05 * (i + 1)
        tr.update(t, [Detection(t, lane, x, area=100, sig=s) for x, lane, s in cars])


def test_the_tracker_names_a_car_by_its_garage_colours_from_the_start():
    rep = garage_signatures(DRIVERS, GARAGE, 0.12)
    tr = _tracker(rep.signatures)
    _run(tr, [(2.0, 0, sig(BLUE)), (6.0, 1, sig(RED))])
    assert {round(t.x): t.slot for t in tr.tracks} == {2: 1, 6: 0} and tr.stats["sig_named"] == 2


def test_alike_cars_and_unknown_cars_are_left_to_the_cu():
    tr = _tracker({0: sig(RED), 1: sig(RED2)})
    _run(tr, [(2.0, 0, sig(RED)), (6.0, 1, sig(RED2))])
    assert all(t.slot is None for t in tr.tracks) and tr.stats["sig_named"] == 0
    tr = _tracker({0: sig(RED), 1: sig(BLUE)})
    _run(tr, [(2.0, 0, sig(YELLOW))])  # a guest car, like none of the garage cars
    assert all(t.slot is None for t in tr.tracks)
