"""The bots extension's side of racelab/tests/test_reference.py."""

from __future__ import annotations
import statistics
import pytest
from racelab_bots.brain import PILOTS, pilots_meta
from racelab_bots.copy_pilot import speed_at
from racelab.bots.profiles import profile_from_dict
from racelab.bots.reference import BINS
from tests.test_api import run
from test_brain import Race, brain_ctx, brain_profile
from tests.test_sim import make_sim
from tests.test_reference import drive_human, store_in


def test_copy_meta_and_validation():
    meta = {m["name"]: m for m in pilots_meta()}["copy"]
    assert meta["available"] and meta["label_key"] == "pilot.copy.label" and meta["defaults"]["factor"] == 0.95
    assert {p["key"] for p in meta["params"]} == {"reference", "factor", "lookahead_m", "kp", "ki"}
    assert meta["needs"] == ["positions", "speed", "map", "reference"]
    assert meta["defaults"]["reference"] == "best" and meta["defaults"]["gain"] == 8.0  # the target pace's own
    pilot = PILOTS["copy"].make()
    pilot.output(brain_ctx())
    assert pilot.to_dict()["gain"] == 8.0 and pilot.k_speed > 0  # learning its speed gain leaves it alone
    d = profile_from_dict(brain_profile(pilot="copy", pilot_params={"reference": "alice", "factor": 1.0})).to_dict()
    assert d["pilot_params"]["reference"] == "alice" and profile_from_dict(d).to_dict() == d
    for bad in ({"factor": 0.5}, {"factor": 1.2}, {"lookahead_m": -1}, {"kp": 6}, {"ki": "x"}, {"ki": True},
                {"reference": ""}, {"reference": 3}, {"nope": 1}):
        with pytest.raises(ValueError):
            profile_from_dict(brain_profile(pilot="copy", pilot_params=bad))


def test_copy_reaches_the_reference_speed_on_the_virtual_cu(tmp_path):
    store = store_in(tmp_path)
    for _, profile in drive_human(slot=0, seconds=30):  # a person drives lane 0; the copy runs lane 0 too
        if profile:
            store.offer("Alice", profile)
    ref = store.get("best")
    assert ref and ref["lane"] == 0
    factor = 1.0
    race = Race(brain_profile(pilot="copy", pilot_params={"reference": "alice", "factor": factor}),
                fuel_mode=False, pit_lane=False)
    race.bots.references = store.get
    seen = []
    tick = race.tick

    def watch():
        car = race.sim.snapshot()["cars"][0]
        seen.append((race.sim.t, car["s"], car["v"], car["off"]))
        tick()

    race.tick = watch
    race.run(lambda r: r.laps >= 7)
    last_laps = race.lap_ms[-3:]
    assert all(abs(ms - ref["ms"]) < 0.1 * ref["ms"] for ms in last_laps), (last_laps, ref["ms"])  # same lap time, +-10 %
    t_from = race.sim.t - sum(last_laps) / 1000
    errors = [abs(v - factor * speed_at(ref["v"], s)) / (factor * speed_at(ref["v"], s))
              for t, s, v, off in seen if t >= t_from]
    assert statistics.mean(errors) < 0.10, statistics.mean(errors)  # the speed follows the reference
    assert not any(off for *_, off in seen)  # and the car stays on the track
    assert race.brain["intent_key"] == "brain.intent.copy" and race.brain["pilot_why"] is None
    assert race.bots.slots[0].profile.source == "map"


def test_copy_says_what_is_missing_and_falls_back_to_the_pace():
    geo = make_sim().track_geometry()
    ref = {"v": [2.0] * BINS, "ms": 6000, "lane": 0}
    pos = {"slot": 0, "s": 0.3, "lane": 0, "v": 2.0, "off": False, "age_ms": 0}
    ok = {"pos": pos, "geometry": geo, "refs": lambda key: ref}
    cases = [
        ("brain.why.positions", {**ok, "pos": None}),
        ("brain.why.speed", {**ok, "pos": {**pos, "v": None}}),
        ("brain.why.map", {**ok, "geometry": None}),
        ("brain.why.length", {**ok, "geometry": {**geo, "length_m": None}}),
        ("brain.why.reference", {**ok, "refs": None}),
        ("brain.why.reference", {**ok, "refs": lambda key: None}),  # a driver key nobody recorded
    ]
    for reason, kw in cases:
        pilot = PILOTS["copy"].make(ramp_s=0)
        assert pilot.output(brain_ctx(**kw)) == 8  # the target pace's start throttle: it still drives
        assert pilot.source == "pace" and pilot.why == reason, reason
    pilot = PILOTS["copy"].make(ramp_s=0)
    pilot.output(brain_ctx(**ok))
    assert pilot.source == "map" and pilot.why is None
    # inside the brain: the intent says why, and the status carries it for the panel
    brain = profile_from_dict(brain_profile(pilot="copy", pilot_params={"ramp_s": 0}))
    brain.output(brain_ctx(**cases[4][1]))
    status = brain.status
    assert status["pilot_why"] == "brain.why.reference" and status["intent_key"] == "brain.intent.pace"
    assert status["intent_args"] == {"why": "brain.why.reference"}
    brain.output(brain_ctx(**ok))
    assert brain.status["pilot_why"] is None and brain.status["intent_key"] == "brain.intent.copy"


def test_the_corners_pilot_exposes_what_it_learnt():
    r = Race(brain_profile(), fuel_mode=False, pit_lane=False)
    assert r.brain["learned"] is None or r.brain["learned"]["faster"] == 0
    r.run(lambda r: r.laps >= 3)
    learned = r.brain["learned"]
    assert learned["corners"] > 0 and learned["faster"] > 0 and set(learned) == {"corners", "faster", "slower", "unsure", "global"}
    assert Race(brain_profile(pilot="target")).brain["learned"] is None  # nothing to show
