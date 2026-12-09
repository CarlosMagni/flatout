"""Reference laps learnt from the people driving (bots/reference.py), the "copy" pilot that follows one
(bots/copy_pilot.py) and the ops of the AI panel (ai.references, ai.reference.delete, ai.record)."""

from __future__ import annotations

import statistics

import pytest

from racelab.bots.brain import PILOTS, pilots_meta
from racelab.bots.copy_pilot import speed_at
from racelab.bots.profiles import profile_from_dict
from racelab.bots.reference import BINS, ReferenceRecorder, ReferenceStore
from racelab.config import load_config

from .test_api import make_config, op, run, started, stopped, wait_until
from .test_brain import Race, brain_ctx, brain_profile
from .test_sim import make_sim

SIM_VMAX = 4.2


def scripted_human(sim, slot):
    """A person at the fader: 85 % of the critical speed of the road a metre ahead, P-corrected."""
    car, track = sim.cars[slot], sim.track
    lane = track.lanes[car.lane]
    n = len(lane.vc)
    i = track.locate(car.lane, car.s)
    vc = min(lane.vc[(i + k) % n] for k in range(int(1.0 / (lane.length / n)) + 1))
    target = min(SIM_VMAX, 0.85 * vc)
    return max(0, min(15, round(15 * target / SIM_VMAX + 2 * (target - car.v))))


def drive_human(slot=0, seconds=40, lap_first=False):
    """The virtual CU with a scripted human on `slot`, its positions fed to a recorder like the app
    does, and a lap event at each crossing: [(lap ms, profile or None)]. `lap_first`: the event comes
    before the positions show the car past the line (it can be either way round on a real track)."""
    sim = make_sim()
    car, rec, out = sim.cars[slot], ReferenceRecorder(), []
    last, laps = None, 0
    for _ in range(round(seconds / 0.05)):
        sim.ctl_expire_at = 1e9  # the C table replaces the controller: a scripted one
        sim.ctl_table[slot] = scripted_human(sim, slot)
        sim.step(0.05)
        cars = [c for c in sim.snapshot()["cars"] if c["slot"] == slot]
        if lap_first and car.laps > laps and last is not None:
            ms = round((sim.t - last) * 1000)
            out.append((ms, rec.on_lap(slot, ms, False)))
            rec.feed(cars)
        else:
            rec.feed(cars)
            if car.laps > laps and last is not None:
                ms = round((sim.t - last) * 1000)
                out.append((ms, rec.on_lap(slot, ms, False)))
        if car.laps > laps:
            laps, last = car.laps, sim.t
    return out


def store_in(tmp_path, layout="Grand 8"):
    return ReferenceStore(tmp_path / "ai" / "references", lambda: layout)


# ------------------------------------------------------------------ recording


@pytest.mark.parametrize("lap_first", [False, True])
def test_a_reference_is_recorded_from_a_sim_session(tmp_path, lap_first):
    laps = drive_human(slot=1, lap_first=lap_first)
    assert len(laps) >= 5 and all(p is not None for _, p in laps)
    ms, profile = laps[2]
    assert len(profile["v"]) == BINS and profile["lane"] == 1 and profile["ms"] == ms
    assert 5500 < ms < 7000 and 1.5 < min(profile["v"]) < 2.6 and 3.4 < max(profile["v"]) <= SIM_VMAX  # corners and straights
    store = store_in(tmp_path)
    assert store.offer("  Alice ", profile) and store.get("alice")["driver"] == "Alice"
    files = list((tmp_path / "ai" / "references").glob("*/*.json"))
    assert len(files) == 1 and files[0].parent.parent == tmp_path / "ai" / "references"
    assert [(r["driver"], r["key"], r["ms"]) for r in store.list()] == [("Alice", "alice", ms)]


def test_the_best_lap_replaces_a_slower_one_and_survives_a_restart(tmp_path):
    (a, pa), (b, pb), (c, pc) = [x for x in drive_human(slot=1, seconds=30) if x[1]][:3]
    pa, pb, pc = dict(pa, ms=6400), dict(pb, ms=6200), dict(pc, ms=6300)
    store = store_in(tmp_path)
    assert store.offer("Alice", pa) and store.offer("alice", pb) and not store.offer("ALICE", pc)  # slower: refused
    assert store.get("alice")["ms"] == 6200 and len(store.list()) == 1  # one reference per driver
    assert store.offer("Bob", dict(pa, ms=7000))
    assert store.get("best")["driver"] == "alice" and [r["driver"] for r in store.list()] == ["alice", "Bob"]  # latest spelling
    again = store_in(tmp_path)  # a new process reads the files
    assert [(r["driver"], r["ms"]) for r in again.list()] == [("alice", 6200), ("Bob", 7000)]
    assert store_in(tmp_path, "Ovale").list() == [] and store_in(tmp_path, "").get("best") is None  # per layout
    assert again.delete("ALICE") and not again.delete("alice") and store_in(tmp_path).get("alice") is None
    assert again.get("best")["driver"] == "Bob"


def test_a_lap_that_teaches_nothing_is_not_a_reference():
    rec = ReferenceRecorder()
    lap = [{"slot": 0, "s": i / 100, "v": 2.0, "lane": 0, "off": False} for i in range(100)]
    for c in lap:
        rec.feed([c])
    assert rec.on_lap(0, 6000, True) is None  # neutralized (too fast laps are too)
    for c in lap:
        rec.feed([c])
    assert rec.on_lap(0, 6000, False) is not None  # the same trace, clean
    for c in [*lap[:50], {**lap[50], "off": True}, *lap[51:]]:
        rec.feed([c])
    assert rec.on_lap(0, 6000, False) is None  # went off track
    for c in lap[:40] + lap[60:]:
        rec.feed([c])
    assert rec.on_lap(0, 6000, False) is None  # positions lost for 20 % of the lap
    for c in [{**c, "v": None} for c in lap]:
        rec.feed([c])
    assert rec.on_lap(0, 6000, False) is None  # no speed published
    for c in lap:
        rec.feed([c], skip={0})  # the computer drives this slot
    assert rec.on_lap(0, 6000, False) is None


def test_the_laps_bots_drive_are_never_recorded(tmp_path):
    async def main():
        cfg = make_config(tmp_path, mode="advanced")
        cfg.sim.humans, cfg.sim.time_scale = [1], 6
        app, client = await started(cfg)
        try:
            await op(client, "drivers.update", drivers=[{"slot": 0, "name": "Bob", "driven_by": "bot"}, {"slot": 1, "name": "Alice"}])
            assert (await op(client, "bot.take", slot=0, driver="profile"))["ok"]  # a bot: constant throttle
            await op(client, "race.setup", settings={"type": "practice"})
            await op(client, "race.start")
            assert await wait_until(lambda: app.refs.list(), 25)
            assert await wait_until(lambda: app.engine.snapshot()["cars"][0]["laps"] >= 3, 25)  # Bob did clean laps too
            assert [r["driver"] for r in app.refs.list()] == ["Alice"]
            # the same through the glue: a default name and a computer's slot are refused, a person is kept
            app.refs.delete("alice")
            for slot, name in ((0, "Bob"), (2, "Driver 3")):
                app.ref_rec.feed([{"slot": slot, "s": i / 100, "v": 2.0, "lane": 0} for i in range(100)])
                app.cfg.drivers[slot].name = name
                app._learn_lap({"slot": slot, "lap": 2, "ms": 6000})
            assert app.refs.list() == []
        finally:
            await stopped(app, client)

    run(main())


# ------------------------------------------------------------------ the ops


def test_the_ai_ops_and_the_recording_setting(tmp_path):
    async def main():
        cfg = make_config(tmp_path, mode="advanced")
        cfg.sim.humans, cfg.sim.time_scale = [1], 6
        app, client = await started(cfg)
        try:
            r = (await op(client, "ai.references"))["result"]
            assert r == {"layout": "", "record": True, "references": []}
            await op(client, "drivers.update", drivers=[{"slot": 1, "name": "Alice"}])
            await op(client, "race.setup", settings={"type": "practice"})
            await op(client, "race.start")
            assert await wait_until(lambda: app.refs.list(), 25)  # recorded by the running app
            r = (await op(client, "ai.references"))["result"]
            [row] = r["references"]
            assert row["driver"] == "Alice" and row["key"] == "alice" and 5500 < row["ms"] < 7000 and row["date"]
            assert "v" not in row  # the list is light: no profile
            assert (await op(client, "ai.record", on=False))["result"]["record"] is False
            assert load_config(None, data_dir=str(tmp_path)).record_references is False  # saved like the other settings
            assert not app._learning()
            await op(client, "race.stop")
            bad = await op(client, "ai.reference.delete", driver="nobody")
            assert not bad["ok"] and "no reference" in bad["error"]
            assert (await op(client, "ai.reference.delete", driver="ALICE"))["result"]["references"] == []
            assert (await op(client, "ai.record", on=True))["result"]["record"] is True
            assert load_config(None, data_dir=str(tmp_path)).record_references is True
            meta = (await op(client, "meta"))["result"]
            assert {p["name"] for p in meta["pilots"]} >= {"copy"}
        finally:
            await stopped(app, client)

    run(main())


# ------------------------------------------------------------------ the copy pilot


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
