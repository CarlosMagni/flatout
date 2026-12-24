"""tools/ready.py and tools/check.py: what must make them say no (the simulated run is not tried here)."""
import json
import shutil
import socket
import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[2] / "tools"))
import check  # noqa: E402
import ready  # noqa: E402


def car(data: Path, name: str, node: int) -> None:
    sheet = {"name": name, "sections": {"calibration": {"data": {"sensor": {"node": node}}}}}
    (data / "garage" / f"{name}.json").write_text(json.dumps(sheet))


def test_bad_settings_a_sensor_on_two_cars_and_a_broken_image_are_said(tmp_path):
    (tmp_path / "garage").mkdir()
    (tmp_path / "settings.json").write_text(json.dumps({"drivers": [{"slot": 0, "name": "J", "car": "A"},
                                                                    {"slot": 1, "name": "C", "car": "B"}]}))
    car(tmp_path, "A", 1)
    car(tmp_path, "B", 2)
    ok, text, cfg = ready.check_settings(tmp_path)
    assert ok, text
    assert ready.check_garage(tmp_path, cfg)[0]
    car(tmp_path, "B", 1)
    ok, text = ready.check_garage(tmp_path, cfg)
    assert not ok and "capteur 1 sur deux voitures" in text
    car(tmp_path, "B", 3)  # the sensor of the car on place 2 is now node 3: the panel puts it on place 3
    ok, text = ready.check_garage(tmp_path, cfg)
    assert not ok and "capteur 3 (B)" in text
    (tmp_path / "radio" / "images").mkdir(parents=True)
    (tmp_path / "radio" / "images" / "cut.bin").write_bytes(b"\xe9\x00")
    ok, text = ready.check_images(tmp_path)
    assert not ok and "cut.bin illisible" in text
    (tmp_path / "settings.json").write_text('{"drivers": [')
    ok, text, _ = ready.check_settings(tmp_path)
    assert not ok and "settings.json" in text


def test_a_network_of_another_track_is_said(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps({"drivers": [{"slot": 0, "name": "J", "car": "A"}]}))
    cfg = ready.check_settings(tmp_path)[2]
    assert ready.check_network(tmp_path, cfg)[0]  # none: the grid alone, nothing to say no to
    (tmp_path / "addons" / "imu_fusion").mkdir(parents=True)
    (tmp_path / "addons" / "imu_fusion" / "w.npz").write_bytes(b"x")
    ok, text = ready.check_network(tmp_path, cfg)
    assert not ok and "w.npz" in text


@pytest.mark.skipif(shutil.which("lsof") is None, reason="no lsof")
def test_a_held_port_names_its_process():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        ok, text = ready.check_ports([port])
        assert not ok and f"{port} tenu par le processus" in text
    assert ready.check_ports([port])[0]


def test_changed_files_pick_the_tests_that_import_or_name_them():
    nobody = "nobody." + "names_it"  # written whole here, this file would name it
    tests, unseen = check.affected(["addons/imu_fusion/src/imu_fusion/grid.py", "tools/ready.py", nobody])
    assert {"addons/imu_fusion/tests/test_grid.py", "racelab/tests/test_ready.py"} <= tests
    assert "racelab/tests/test_track.py" not in tests and unseen == [nobody]
