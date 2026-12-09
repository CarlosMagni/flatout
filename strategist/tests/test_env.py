"""The headless environment: action layout, a race to the end, determinism, spacing, risk."""

from __future__ import annotations

import json

import pytest

from strategist.env import LAYOUTS_DIR, N_ACTIONS, RaceEnv, action_parts, default_action


def _layout_name() -> str:
    return json.loads(next(LAYOUTS_DIR.glob("*.json")).read_text())["name"]

CORNERS = {"kind": "brain", "pilot": "corners", "lane": {"policy": "keep"},
           "pit": {"policy": "off", "min_laps": 5}}


def test_action_layout():
    assert N_ACTIONS == 12 and default_action() == 1
    assert [action_parts(a) for a in (0, 1, 2, 3, 6, 11)] == [
        (0, 0, 0.0), (0, 0, 0.5), (0, 0, 1.0), (0, 1, 0.0), (1, 0, 0.0), (1, 1, 1.0)]


def test_a_race_runs_to_the_end():
    info = RaceEnv(CORNERS, seed=3, laps=4, opponents=2).run_episode()
    assert info["laps"] == 4 and not info["truncated"]
    assert 1 <= info["position"] <= 3 and info["race_ms"] > 0
    assert info["dry"] is False


def test_same_seed_same_race():
    a = RaceEnv(CORNERS, seed=11, laps=3, opponents=2).run_episode()
    b = RaceEnv(CORNERS, seed=11, laps=3, opponents=2).run_episode()
    assert (a["position"], a["laps"], a["race_ms"]) == (b["position"], b["laps"], b["race_ms"])


def test_two_seeds_give_valid_races():
    a = RaceEnv(CORNERS, seed=11, laps=3, opponents=2).run_episode()
    b = RaceEnv(CORNERS, seed=12, laps=3, opponents=2).run_episode()
    assert a["laps"] == b["laps"] == 3
    assert 1 <= a["position"] <= 3 and 1 <= b["position"] <= 3


def test_pit_requests_are_spaced_by_min_laps():
    env = RaceEnv(CORNERS, seed=7, laps=8, opponents=1, pit_lane=True)
    env.car.fuel = 2.0  # a human would already be pitting
    obs = env.observe()
    info = {}
    for _ in range(3):
        obs, _r, term, trunc, info = env.step(6 + 3 + 1)  # change lane + pit + risk 0.5
        if term or trunc:
            break
    assert info["pit_requests"] == 1  # min_laps = 5: a single request over three laps


def test_the_live_risk_is_applied_in_place():
    env = RaceEnv(seed=1, laps=1, opponents=1)  # default profile: brain + mpc
    env.step(2)  # risk level 1.0
    assert env.supports_risk and env.profile._model.risk == 1.0
    assert env.profile.pilot_params["risk"] == 1.0


def test_a_generated_track_per_seed():
    from racelab.sim.track import track_for
    a = RaceEnv(CORNERS, seed=5, laps=1, opponents=1, track_per_seed=True)
    assert a.sim.track is track_for(5)            # the episode seed picks the track (cached)
    b = RaceEnv(CORNERS, seed=6, laps=1, opponents=1, track_per_seed=True)
    assert b.sim.track is not a.sim.track         # another seed, another layout
    c = RaceEnv(CORNERS, seed=5, laps=1, opponents=1, track_per_seed=True)
    assert c.sim.track is a.sim.track             # deterministic
    d = RaceEnv(CORNERS, seed=5, laps=1, opponents=1)
    assert d.sim.track.geometry()["length_m"][0] == 18.0   # the default track untouched


@pytest.mark.skipif(not list(LAYOUTS_DIR.glob("*.json")), reason="no assembled layout saved on this machine")
def test_calibrated_layout_randomised_physics_and_per_changer_decisions():
    import numpy as np
    from strategist.observation import OBS_DIM
    kw = dict(layout=_layout_name(), preset="maison", randomize=True, randomize_cu=True, opponents=2, laps=3)
    a, b = RaceEnv(CORNERS, seed=3, **kw), RaceEnv(CORNERS, seed=4, **kw)
    assert a.physics["grip"] != b.physics["grip"] and 4.2 <= a.physics["grip"] <= 7.8   # 6 ± 30 %
    assert a.sim.track.grip == a.physics["grip"] and a.sim.track.lanes[0].changer_s
    plain = RaceEnv(CORNERS, seed=3, per_changer=False, **kw)
    changer = RaceEnv(CORNERS, seed=3, per_changer=True, **kw)
    n = {"plain": 0, "changer": 0}
    plain.run_episode(lambda o, e: n.__setitem__("plain", n["plain"] + 1) or 1)
    info = changer.run_episode(lambda o, e: n.__setitem__("changer", n["changer"] + 1) or 1)
    assert n["changer"] > 2 * n["plain"] and info["laps"] == 3        # a decision per changer + one per lap
    assert changer.observe().shape == (OBS_DIM,) and np.isfinite(changer.observe()).all()


def test_fuel_off_never_pits():
    env = RaceEnv(CORNERS, seed=7, laps=4, opponents=1, fuel_mode=False)
    info = env.run_episode(lambda o, e: 6 + 3 + 1)  # always asks for a pit
    assert info["pit_requests"] == 0 and info["stops"] == 0


def test_old_checkpoint_is_padded(tmp_path):
    import numpy as np
    from strategist.policy import NumpyPolicy, init_params
    p = init_params()
    p["W1"] = p["W1"][:20]
    old = NumpyPolicy(p)
    assert old.p["W1"].shape[0] > 20 and not old.p["W1"][20:].any()
    old.meta["per_changer"] = 1
    old.save(tmp_path / "p.npz")
    assert NumpyPolicy.load(tmp_path / "p.npz").meta == {"per_changer": 1}


def test_contacts_cost_reward_and_are_counted():
    a, b = (RaceEnv(CORNERS, seed=9, laps=2, opponents=1, preset={"contacts": True}) for _ in range(2))
    assert a.sim.cfg.contacts
    b.car.contacts_caused, b.car.contacts_taken = 1, 2  # as if we had hit one car and been hit twice
    _o, ra, *_ = a.step(1)
    _o, rb, _t, _tr, info = b.step(1)
    assert abs((ra - rb) - (0.3 + 2 * 0.05)) < 1e-6
    assert info["contacts"] == 1 and info["hit"] == 2
