"""The calibration sheet as every reader gets it: whole and believable, or not at all."""

import copy

import pytest

from racelab import calibration as C

DATA = {"schema": 1,
        "sensor": {"node": 4, "signs": [1] * 6, "up": [-0.1836, -0.0166, 0.9829], "z_offset": 1.16, "date": "2026-12-22"},
        "motor": {"k": 0.4, "c": 1.2, "tau_acc": 1.1, "tau_coast": 1.5, "b0": 3.7, "b1": 1.3, "drag": 0.35, "min_move": 3,
                  "breakaway": 8, "latency_s": 0.1, "date": "2026-12-22"}}


def sections(**change):
    d = copy.deepcopy(DATA)
    for path, v in change.items():
        part, key = path.split("__")
        d[part][key] = v
    return {"calibration": {"addon": "imu", "rev": 1, "data": d}, "physics": {}}


def test_a_whole_sheet_is_read():
    assert C.motor(sections()) == DATA["motor"] and C.sensor(sections()) == DATA["sensor"]
    assert C.summary(DATA) == {"sensor": "2026-12-22", "motor": "2026-12-22"}
    assert C.summary({"schema": 1, "sensor": DATA["sensor"]}) == {"sensor": "2026-12-22", "motor": None}


@pytest.mark.parametrize("bad", [{"motor__k": None}, {"motor__b0": 0.0}, {"motor__tau_acc": float("nan")}, {"motor__breakaway": 99}, {"motor__push_max": 0},
                                 {"sensor__up": [0, 0, 2]}, {"sensor__up": [0, 0, -1]}, {"sensor__signs": [1, 0, 1, 1, 1, 1]},
                                 {"sensor__node": None}, {"sensor__z_offset": "x"}])
def test_a_part_with_one_wrong_value_is_refused_and_the_other_kept(bad):
    s = sections(**bad)
    assert (C.motor(s) is None) == next(iter(bad)).startswith("motor") and (C.sensor(s) is None) == next(iter(bad)).startswith("sensor")


@pytest.mark.parametrize("none", [None, {}, {"calibration": None}, {"calibration": {"data": {}}}, {"calibration": {"data": {**DATA, "schema": 9}}}, []])
def test_no_sheet(none):
    assert C.motor(none) is None and C.sensor(none) is None and C.corners(none) is None


def test_the_corners_part_is_read_whole_or_not_at_all():
    held = {"lane": 1, "from_m": 1.88, "v": [2.1, 1.9], "n": 40}
    read = lambda **change: C.corners({"calibration": {"data": {**DATA, "corners": {"length_m": 19.5, "held": [held, {**held, **change}]}}}})  # noqa: E731
    assert read()["held"] == [held, held]
    for bad in ({"lane": 2}, {"from_m": 20.0}, {"v": []}, {"v": [2.1, None]}, {"v": [2.1, 9.0]}, {"v": 2.1}):
        assert read(**bad) is None
