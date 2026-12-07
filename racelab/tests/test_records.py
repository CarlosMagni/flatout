"""All-time records (race/records.py): which laps count, and the saved drivers and layout."""

from __future__ import annotations

import json

from racelab.config import Config, load_config, save_overrides
from racelab.race.records import records

from .test_api import make_config, op, run, started, stopped


def session(path, sid, laps, *, drivers=None, layout="Grand 8", transport="ble", mode="classic",
            kind="race", bot_slots=(), ended=True):
    drivers = drivers or [{"slot": 0, "name": "Léo", "color": "#e5383b", "car": "Ferrari"},
                          {"slot": 1, "name": "Papa", "color": "#2f80ed", "car": ""}]
    meta = {"id": sid, "type": kind, "mode": mode, "drivers": drivers, "layout": layout,
            "link": {"transport": transport}, "started": 1_790_000_000}
    lap_dicts = [{"slot": s, "lap": i + 1, "ms": ms, "neutralized": n} for i, (s, ms, n) in enumerate(laps)]
    results = {"laps": lap_dicts, "drivers": drivers, "layout": layout}
    if bot_slots is not None:  # None: a session recorded before the bots' slots were
        results["bot_slots"] = list(bot_slots)
    doc = {"meta": meta, "events": [{"t": 0, "name": "lap", "data": d} for d in lap_dicts],
           "results": results if ended else None}
    (path / f"{sid}.json").write_text(json.dumps(doc), encoding="utf-8")


def test_records_keep_the_laps_people_drove(tmp_path):
    session(tmp_path, "a", [(0, 7000, False), (0, 6500, False), (1, 8000, False)])
    session(tmp_path, "b", [(0, 6900, False), (1, 7500, False)], drivers=[
        {"slot": 0, "name": " léo ", "color": "#000000", "car": ""},        # same driver: case, spaces
        {"slot": 1, "name": "Papa", "color": "#2f80ed", "car": ""}])
    session(tmp_path, "neutral", [(0, 5000, True)])                          # neutralized lap
    session(tmp_path, "bot", [(1, 5000, False)], mode="advanced", bot_slots=[1])  # the computer drove
    session(tmp_path, "old-bots", [(0, 5000, False)], mode="advanced", bot_slots=None)  # unknown: skipped
    session(tmp_path, "training", [(0, 5000, False)], kind="training")
    session(tmp_path, "sim", [(0, 5000, False)], transport="sim")
    session(tmp_path, "default", [(0, 5000, False)], drivers=[{"slot": 0, "name": "Driver 1", "color": "#e5383b"}])
    session(tmp_path, "other-track", [(0, 9000, False)], layout="Ovale")
    session(tmp_path, "no-track", [(1, 9500, False)], layout="")
    session(tmp_path, "crashed", [(1, 7100, False)], ended=False)            # app closed: laps from the events
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")

    best = records(tmp_path, sim=False)
    assert set(best) == {"Grand 8", "Ovale", ""}
    assert [(r["name"], r["ms"], r["session"]) for r in best["Grand 8"]] == [("Léo", 6500, "a"), ("Papa", 7100, "crashed")]
    assert best["Grand 8"][0]["car"] == "Ferrari"
    assert [r["ms"] for r in best["Ovale"]] == [9000] and [r["name"] for r in best[""]] == ["Papa"]
    assert [r["ms"] for r in records(tmp_path, sim=True)["Grand 8"]] == [5000]  # the virtual CU's own


async def post(client, op_name, **args):  # test_api.op() takes `name` for itself
    r = await client.post(f"/api/{op_name}", json=args, headers={"X-Agent": "test"})
    return await r.json()


def test_saved_drivers_and_layout_survive_a_restart(tmp_path):
    cfg = Config()
    cfg.app.data_dir = str(tmp_path)
    cfg.roster = [{"name": "Léo", "color": "#e5383b", "car": "Ferrari"}]
    cfg.layout = "Grand 8"
    save_overrides(cfg)
    again = load_config(None, data_dir=str(tmp_path))
    assert again.roster == cfg.roster and again.layout == "Grand 8"


def test_drivers_are_remembered_and_locked_during_a_race(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path, mode="classic"))
        try:
            r = await op(client, "drivers.update", drivers=[{"slot": 0, "name": "Léo", "color": "#123456"},
                                                            {"slot": 1, "name": "Papa"}])
            assert r["ok"]
            r = await op(client, "drivers.update", drivers=[{"slot": 0, "name": "LÉO", "color": "#654321"}])
            assert [p["name"] for p in app.cfg.roster] == ["LÉO", "Papa"]  # one profile, the latest spelling
            assert (await post(client, "layout.set", name="  Grand 8 "))["result"] == "Grand 8"
            await op(client, "race.setup", settings={"type": "practice"})
            await op(client, "race.start")
            r = await op(client, "drivers.update", drivers=[{"slot": 0, "name": "Papa"}])
            assert not r["ok"] and r["code"] == "session"
            assert not (await post(client, "layout.set", name="Ovale"))["ok"]
            r = await post(client, "roster.remove", name="papa")
            assert [p["name"] for p in r["result"]] == ["LÉO"]
            r = await op(client, "records.get")
            assert r["result"]["layout"] == "Grand 8" and "Grand 8" in r["result"]["layouts"]
        finally:
            await stopped(app, client)

    run(main())


def test_the_latest_qualifying_gives_its_order(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    drivers = [{"slot": 0, "name": "Léo", "color": "#e5383b", "car": "Ferrari"},
               {"slot": 1, "name": "Papa", "color": "#2f80ed", "car": "BMW"}]
    def write(sid, kind, classification, started):
        doc = {"meta": {"id": sid, "type": kind, "title": kind, "started": started, "drivers": drivers},
               "events": [], "results": {"classification": classification, "drivers": drivers}}
        (sessions / f"{sid}.json").write_text(json.dumps(doc), encoding="utf-8")
    write("20261201-140000-qualifying", "qualifying", [{"slot": 0, "name": "Léo", "best_ms": 6100},
                                                      {"slot": 1, "name": "Papa", "best_ms": 6000}], 1)
    write("20261201-150000-qualifying", "qualifying", [{"slot": 1, "name": "Papa", "best_ms": 6200},
                                                      {"slot": 0, "name": "Léo", "best_ms": 6300}], 2)
    write("20261201-160000-race", "race", [{"slot": 0, "name": "Léo", "best_ms": 6000}], 3)

    async def main():
        app, client = await started(make_config(tmp_path, mode="classic"))
        try:
            last = (await op(client, "qualifying.last"))["result"]
            assert last["session"] == "20261201-150000-qualifying"  # the latest qualifying, not the race after it
            assert [(d["name"], d["car"], d["best_ms"]) for d in last["order"]] == [("Papa", "BMW", 6200), ("Léo", "Ferrari", 6300)]
            r = await op(client, "race.setup", settings={"type": "race", "laps": 3, "grid": [1, 0],
                                                         "grid_from": last["session"]})
            assert r["ok"] and app.cfg.race.session["grid"] is None  # not the next session's default
            cars = (await (await client.get("/api/state")).json())["cars"]
            assert [c["slot"] for c in cars if c["grid"]] == [1, 0]
        finally:
            await stopped(app, client)

    run(main())


def test_records_per_car_and_struck_off_laps(tmp_path):
    from racelab.race.records import exclude

    folder = tmp_path / "sessions"
    folder.mkdir()
    drivers = [{"slot": 0, "name": "Léo", "color": "#e5383b", "car": "Porsche 911"},
               {"slot": 1, "name": "Papa", "color": "#2f80ed", "car": " porsche 911 "},
               {"slot": 2, "name": "Zoé", "color": "#27ae60", "car": ""}]
    session(folder, "s1", [(0, 7000, False), (1, 6800, False), (2, 6000, False), (0, 3000, False)], drivers=drivers)
    cars = records(folder, sim=False, by="car")["Grand 8"]
    assert [(r["car"], r["name"], r["ms"]) for r in cars] == [("Porsche 911", "Léo", 3000)]  # one car, no-car laps skipped
    exclude(folder, "s1", 0, 4, {"ms": 3000})  # the 3.000 was a car put back past the line
    cars = records(folder, sim=False, by="car")["Grand 8"]
    assert [(r["name"], r["ms"]) for r in cars] == [("Papa", 6800)]
    assert [(r["name"], r["ms"]) for r in records(folder, sim=False)["Grand 8"]] == [("Zoé", 6000), ("Papa", 6800), ("Léo", 7000)]


def test_layout_too_fast_rule_and_record_strike_ops(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path, mode="classic"))
        try:
            assert not (await post(client, "layout.rule", min_lap_ms=3000, mode="time"))["ok"]  # no layout yet
            await post(client, "layout.set", name="Grand 8")
            r = await post(client, "layout.rule", min_lap_ms=3000, mode="lap")
            assert r["result"] == {"min_lap_ms": 3000, "mode": "lap"} and app.engine.too_fast == (3000, "lap")
            assert not (await post(client, "layout.rule", min_lap_ms=10, mode="lap"))["ok"]
            await post(client, "layout.set", name="Ovale")
            assert app.engine.too_fast is None
            await post(client, "layout.set", name="grand 8")
            assert app.engine.too_fast == (3000, "lap")
            assert (await op(client, "meta"))["result"]["layout_rule"]["mode"] == "lap"
            assert not (await post(client, "records.exclude", session="../settings", slot=0, lap=1))["ok"]
            assert (await post(client, "layout.rule", rule=None))["result"] is None
        finally:
            await stopped(app, client)
        assert load_config(None, data_dir=str(tmp_path)).layout_rules == {}

    run(main())
