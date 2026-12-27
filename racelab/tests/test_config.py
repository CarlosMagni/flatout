"""Configuration: TOML + UI settings (settings.json)."""

from __future__ import annotations

import pytest

from racelab.__main__ import build_config, parse_args
from racelab.config import ConfigError, load_config, save_overrides


def test_overrides_roundtrip_in_custom_data_dir(tmp_path):
    cfg = load_config(overrides=False, data_dir=str(tmp_path))
    cfg.drivers[0].name = "Carlos"
    cfg.bots = {"0": {"kind": "target", "target_ms": 6500}}
    save_overrides(cfg)
    # --data-dir must read the settings back where they were written
    again = build_config(parse_args(["--sim", "--data-dir", str(tmp_path)]))
    assert again.drivers[0].name == "Carlos"
    assert again.bots["0"]["target_ms"] == 6500


def test_toml_validation(tmp_path):
    bad = tmp_path / "bad.toml"
    for line in ("max_throttle = 20", "wreck_s = -1", "wreck_s = nan"):
        bad.write_text(f"[safety]\n{line}\n")
        with pytest.raises(ConfigError):
            load_config(str(bad), overrides=False)
    typo = tmp_path / "typo.toml"
    typo.write_text('[app]\nmdoe = "classic"\n')
    with pytest.raises(ConfigError):
        load_config(str(typo), overrides=False)
    ok = tmp_path / "ok.toml"
    ok.write_text('[app]\nmode = "classic"\n[sim]\nhumans = [0]\n[[drivers]]\nslot = 2\nname = "Julie"\n')
    cfg = load_config(str(ok), overrides=False)
    assert cfg.app.mode == "classic" and cfg.sim.humans == [0] and cfg.drivers[2].name == "Julie"


def test_sim_defaults_match_the_constants_and_preset_loads(tmp_path):
    from racelab.config import SIM_PRESETS, SimConfig
    from racelab.sim import physics, track
    sim = SimConfig()
    assert (sim.grip, sim.top_speed, sim.drift_loss, sim.slip_limit) == (
        track.A_MAX, physics.VMAX, physics.DRIFT_LOSS, physics.SLIP_LIMIT)
    assert tuple(sim.human_skill) == physics.SKILL
    (tmp_path / "settings.json").write_text('{"sim": {"preset": "maison", "grip": 7.5}}')
    cfg = load_config(overrides=True, data_dir=str(tmp_path))
    assert cfg.sim.grip == 7.5 and cfg.sim.top_speed == SIM_PRESETS["maison"]["top_speed"]  # own keys win
    assert cfg.sim.human_skill == (0.98, 1.12)
    save_overrides(cfg)
    assert load_config(data_dir=str(tmp_path)).sim == cfg.sim
    (tmp_path / "settings.json").write_text('{"sim": {"preset": "nope"}}')
    assert load_config(data_dir=str(tmp_path)).sim == SimConfig()  # a bad file is ignored


def test_car_settings_are_saved(tmp_path):
    cfg = load_config(overrides=False, data_dir=str(tmp_path))
    cfg.car_settings = {"2": {"speed": 9, "brake": 15}}
    save_overrides(cfg)
    assert load_config(data_dir=str(tmp_path)).car_settings == {"2": {"speed": 9, "brake": 15}}


def test_marshal_time_knob_and_the_maison_preset(tmp_path):
    import random

    from racelab.config import SimConfig
    from racelab.sim import Simulator, physics
    assert SimConfig().marshal_s == physics.MARSHAL_S
    (tmp_path / "settings.json").write_text('{"sim": {"preset": "maison"}}')
    sim = load_config(data_dir=str(tmp_path)).sim
    assert sim.marshal_s == (6.0, 15.0)
    car = Simulator(sim, realtime=False).cars[0]
    assert car.marshal_s == (6.0, 15.0)
    assert all(6.0 <= car.marshal_time(random.Random(k)) <= 15.0 for k in range(20))


def test_an_option_left_off_is_not_in_the_saved_settings(tmp_path):
    """A RaceLab from before that finds a key it does not know ignores the whole file: the drivers, the bots, all of it."""
    cfg = load_config(None, data_dir=str(tmp_path))
    assert "record_channel" not in save_overrides(cfg).read_text()
    cfg.record_channel = "listener"
    save_overrides(cfg)
    assert load_config(None, data_dir=str(tmp_path)).record_channel == "listener"
