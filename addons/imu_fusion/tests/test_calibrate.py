"""The sheet measured from recordings (calibrate.py), and the settings file."""

import json
import math

import numpy as np
import pytest

from imu_fusion import params
from imu_fusion.calibrate import ACC, GYR, bases, samples, sensor
from imu_fusion.inputs import G
from racelab import calibration

RNG = np.random.default_rng(1)


def drive(up, z0, flip=1, stands=10, hole=False):
    """Raw counts of a car that stands, then turns left at 2 m/s (6 rad/s), `stands` times. `flip` -1: chip turned round."""
    up, s = np.array(up) / np.linalg.norm(up), np.array([flip, flip, 1])
    rows, t = [], 0.0
    for k in range(stands):
        for i in range(400):
            turning = i >= 250
            a = up * G + [0, 0, z0] + RNG.normal(0, 1.5 if turning else 0.02, 3) + ([0, 12.0, 0] if turning else [0, 0, 0])
            t += 0.01
            rows.append((t, len(rows), t * 1e6, *(a * s / G * ACC), 0, 0, 344 * GYR if turning else 0.0))
    return np.array(rows)


@pytest.mark.parametrize("flip", [1, -1])
def test_the_vertical_the_offset_and_the_way_the_chip_is_turned_are_measured(flip):
    s = sensor(4, [drive([-0.18, -0.02, 0.98], 1.16, flip)])
    assert s["signs"] == [flip, flip, 1] * 2 and s["z_offset"] == pytest.approx(1.16, abs=0.1) and s["stands"] == 10
    assert math.degrees(math.acos(s["up"][2])) == pytest.approx(10.5, abs=0.4) and s["spread_deg"] < 1
    assert calibration.sensor({"calibration": {"data": {"schema": 1, "sensor": s}}}) == s


def test_too_little_to_tell_is_refused():
    with pytest.raises(ValueError, match="stood still 3 times"):
        sensor(4, [drive([0, 0, 1], 0, stands=3)])
    with pytest.raises(ValueError, match="disagree"):
        sensor(4, [drive([0, 0, 1], 0), drive([0.3, 0, 1], 0)])


def test_a_session_is_read_from_any_of_its_files(tmp_path):
    b = tmp_path / "20261222-135915-practice"
    (tmp_path / f"{b.name}-radio.txt").write_text("1.0 [12.5, 'I,4,7,1000,1,2,3,4,5,6']\n1.0 [12.6, 'I,2,7,1000,1,2,3,4,5,6']\njunk\n1.0 [12.7, 'I,4,8']\n")
    assert bases([f"{b}-radio.txt.gz", f"{b}.json", f"{b}-state.jsonl"]) == [str(b)]
    assert samples(str(b), 4).tolist() == [[12.5, 7, 1000, 1, 2, 3, 4, 5, 6]]


def test_only_what_was_changed_is_saved_and_a_setting_that_is_gone_costs_the_others_nothing(tmp_path):
    f, p = tmp_path / "imu_fusion.json", params.Params()
    p.update({"off_silence_s": 1.5, "node_slots": {"3": 3}})
    params.save(p, f)
    assert json.loads(f.read_text()) == {"off_silence_s": 1.5, "node_slots": {"3": 3}}
    f.write_text(json.dumps({"mounts": {"1": [0, 0, 1]}, "off_silence_s": 1.5}))
    assert params.load(f).off_silence_s == 1.5


def test_the_motor_and_the_sensor_are_written_apart_and_neither_erases_the_other(tmp_path):
    from imu_fusion.calibrate import write
    from racelab import calibration
    from racelab.garage import GarageStore

    g = GarageStore(tmp_path)
    g.save({"name": "Audi", "scale": "1:24"})
    g.set_section("Audi", "physics", {"addon": "imu", "base_rev": None, "data": {"a": 1}, "summary": {}})
    write("Audi", {"schema": calibration.SCHEMA, "sensor": {
        "node": 4, "signs": [1] * 6, "up": [-0.1945, -0.014, 0.9808], "z_offset": 1.16, "radius_offset": 0.0, "stands": 65,
        "spread_deg": 0.6, "date": "2026-12-21"}}, tmp_path)
    write("Audi", {"schema": calibration.SCHEMA, "motor": {
        "k": 0.381, "c": 0.253, "tau_acc": 0.423, "tau_coast": 0.381, "b0": 2.388, "b1": 1.679, "drag": 0.357, "min_move": 3,
        "breakaway": 5, "latency_s": 0.05, "samples": 21442, "error_ms": 0.294, "date": "2026-12-22"}}, tmp_path)
    sec = GarageStore(tmp_path).section("Audi", calibration.SECTION)
    assert sec["data"]["sensor"]["node"] == 4 and sec["data"]["motor"]["k"] == 0.381
    assert sec["summary"] == {"sensor": "2026-12-21", "motor": "2026-12-22"}
    assert GarageStore(tmp_path).section("Audi", "physics")["data"] == {"a": 1}


def test_what_the_forward_acceleration_misses_is_measured_from_the_long_turns():
    """A car lapping two half turns at changing speeds; its sensor reads 0.2 m/s² low, and 0.03 w² high."""
    from imu_fusion.calibrate import forward

    v, s, rows, dt = 1.0, 0.0, [], 0.01
    slot, half, straight = 0.2475, 0.2475 * math.pi, 2.0
    for i in range(60000):
        turning = s % (half + straight) < half
        lap = int(s // (half + straight))
        goal = 1.0 + 0.4 * math.sin(lap) if turning or s % (half + straight) > half + straight - 0.6 else 2.4
        acc = float(np.clip((goal - v) / 0.1, -4, 3))
        w = v / slot if turning else 0.0
        a = np.array([acc - 0.2 + 0.03 * w * w, w * w * 0.215, G]) + RNG.normal(0, 0.3, 3)
        rows.append((i * dt, i, i * dt * 1e6, *(a / G * ACC), 0, 0, math.degrees(w) * GYR))
        v, s = v + acc * dt, s + v * dt
    x = forward({"up": [0, 0, 1], "signs": [1] * 6, "z_offset": 0.0}, [np.array(rows)])
    assert x["ax_bias"] == pytest.approx(0.2, abs=0.05) and x["ax_turn"] == pytest.approx(0.03, abs=0.01) and x["ax_n"] > 80
    assert forward({"up": [0, 0, 1], "signs": [1] * 6, "z_offset": 0.0}, [np.array(rows[:3000])])["ax_bias"] == 0.0  # too little to tell
