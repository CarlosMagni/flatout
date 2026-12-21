import base64
import json

from racelab.garage import MAX_PHOTO, GarageStore
from racelab.errors import OpError
import pytest

JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"x" * 40).decode()
CAR = {"name": "Porsche 917", "scale": "1:32", "photo": JPEG, "driver": "Léo", "notes": "front lights out"}


def test_save_list_get_delete(tmp_path):
    g = GarageStore(tmp_path / "garage")
    g.save(CAR)
    g.save({"name": "Ferrari", "scale": "1:24"})
    rows = g.list()
    assert [r["name"] for r in rows] == ["Ferrari", "Porsche 917"]
    assert "photo" not in rows[1] and rows[1]["has_photo"] and not rows[0]["has_photo"]
    assert g.get("porsche 917")["photo"] == JPEG  # case aside
    assert len(list((tmp_path / "garage").glob("*.json"))) == 2
    assert all(len(p.stem) == 16 for p in (tmp_path / "garage").glob("*.json"))  # hash file names
    assert g.delete("PORSCHE 917") and not g.delete("nothing")
    assert [r["name"] for r in g.list()] == ["Ferrari"] and g.get("Porsche 917") is None


def test_rename_replaces_the_old_file(tmp_path):
    g = GarageStore(tmp_path)
    g.save(CAR)
    g.save({**CAR, "name": "Porsche 917K", "replaces": "Porsche 917"})
    assert [r["name"] for r in g.list()] == ["Porsche 917K"]
    g.save({**CAR, "name": "porsche 917k", "replaces": "Porsche 917K"})  # same car, other case: kept
    assert [r["name"] for r in g.list()] == ["porsche 917k"]


@pytest.mark.parametrize("bad", [
    {"name": ""}, {"name": "x" * 25}, {"name": 5}, {"scale": "1:43"}, {"scale": None},
    {"photo": "data:image/png;base64,AAAA"}, {"photo": "http://x/y.jpg"}, {"photo": 12},
    {"photo": "data:image/jpeg;base64,!!!notbase64"},
    {"photo": "data:image/jpeg;base64," + base64.b64encode(b"GIF89a....").decode()},  # not a JPEG
    {"photo": "data:image/jpeg;base64," + "A" * MAX_PHOTO},  # too big
    {"driver": "d" * 25}, {"notes": "n" * 501},
])
def test_refusals(tmp_path, bad):
    g = GarageStore(tmp_path)
    with pytest.raises(OpError):
        g.save({**CAR, **bad})
    assert g.list() == []


def test_garage_ops_and_meta(tmp_path):
    from .test_api import make_config, run, started, stopped
    from .test_records import post

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            assert (await post(client, "garage.list"))["result"] == []
            r = await post(client, "garage.save", **CAR)
            assert r["ok"] and r["result"]["garage"][0]["has_photo"]
            assert not (await post(client, "garage.save", **{**CAR, "scale": "1:18"}))["ok"]
            assert not (await post(client, "garage.get", name="nope"))["ok"]
            assert (await post(client, "garage.get", name="Porsche 917"))["result"]["photo"] == JPEG
            meta = (await post(client, "meta"))["result"]
            assert [c["name"] for c in meta["garage"]] == ["Porsche 917"] and "photo" not in meta["garage"][0]
            assert "garage.save" in {o["op"] for o in (await post(client, "ops.list"))["result"]}
            # a driver's car suggestion is the garage's name: records group by that same name
            r = await post(client, "drivers.update", drivers=[{"slot": 0, "name": "Léo", "car": "porsche 917"}])
            assert r["ok"] and meta["garage"][0]["name"].casefold() == r["result"][0]["car"].casefold()
            assert (await post(client, "garage.delete", name="Porsche 917"))["result"]["garage"] == []
            assert (await post(client, "meta"))["result"]["garage"] == []
        finally:
            await stopped(app, client)

    run(main())


def test_an_addon_section_is_versioned_merged_by_key_and_kept_by_the_page(tmp_path):
    g = GarageStore(tmp_path)
    g.save(CAR)
    first = g.set_section("porsche 917", "physics", {"addon": "imu", "version": "0.1.0", "summary": {"grip": 6.1},
                                                     "data": {"human": {"laps": 3}, "bot": {"laps": 1}}, "state": {"n": 1}})
    assert first["rev"] == 1 and first["addon"] == "imu" and "data" not in first and "state" not in first
    # the add-on writes with the rev it read: a stale one is refused, never merged blindly
    with pytest.raises(OpError, match="stale"):
        g.set_section("Porsche 917", "physics", {"addon": "imu", "base_rev": None, "data": {}})
    with pytest.raises(OpError, match="belongs to the add-on imu"):
        g.set_section("Porsche 917", "physics", {"addon": "other", "base_rev": 1})
    # by top-level key: a bot-only push keeps the human figures; null removes a key; summary / state kept if not sent
    g.set_section("Porsche 917", "physics", {"addon": "imu", "base_rev": 1, "data": {"bot": {"laps": 9}, "old": None}})
    sec = g.section("Porsche 917", "physics")
    assert sec["data"] == {"human": {"laps": 3}, "bot": {"laps": 9}} and sec["rev"] == 2
    assert sec["summary"] == {"grip": 6.1} and sec["state"] == {"n": 1} and sec["updated"][:4].isdigit()
    # the lists show the head only
    row = g.list()[0]
    assert row["sections"]["physics"]["summary"] == {"grip": 6.1} and set(row["sections"]["physics"]) & {"data", "state"} == set()
    # the page saves the car without the sections: they stay, through a rename too
    g.save({**CAR, "notes": "new tyres"})
    g.save({**CAR, "name": "Porsche 917K", "replaces": "Porsche 917"})
    assert g.section("Porsche 917K", "physics")["data"]["bot"] == {"laps": 9} and g.get("Porsche 917") is None


@pytest.mark.parametrize("bad", [
    {"section": "Physics"}, {"section": ""}, {"addon": ""}, {"data": [1]}, {"summary": "x"},
    {"ui_url": "javascript:alert(1)"}, {"state": {"x": "y" * 300_000}},
])
def test_section_refusals(tmp_path, bad):
    g = GarageStore(tmp_path)
    g.save(CAR)
    args = {"addon": "imu", **bad}
    with pytest.raises(OpError):
        g.set_section("Porsche 917", args.pop("section", "physics"), args)
    with pytest.raises(OpError, match="no car"):
        g.set_section("nope", "physics", {"addon": "imu"})
    assert g.section("Porsche 917", "physics") is None


def test_section_ops_report_the_addon_behind_them(tmp_path):
    from .test_api import make_config, run, started, stopped
    from .test_records import post

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            await post(client, "garage.save", **CAR)
            # nothing measured yet: who would measure it (the add-on declaring the section) and whether it can
            none = (await post(client, "garage.physics", name="Porsche 917"))["result"]
            assert none["rev"] is None and none["data"] is None and none["source"]["addon"] == "imu"
            row = (await post(client, "garage.list"))["result"][0]
            assert row["sections"]["physics"]["rev"] is None and row["sections"]["physics"]["source"]["running"] is False
            assert (await post(client, "garage.section", name="Porsche 917", section="other"))["result"] is None
            assert "physics" in next(p for p in (await post(client, "meta"))["result"]["plugins"] if p["id"] == "imu")["garage_sections"]
            assert not (await post(client, "garage.section.set", name="Porsche 917", section="physics", addon="nope"))["ok"]
            r = await post(client, "garage.section.set", name="Porsche 917", section="physics", addon="imu", version="0.1.0",
                           ui_url="http://127.0.0.1:8141/", summary={"grip": 6.1}, data={"human": {"laps": 3}}, state={"n": 1})
            assert r["ok"] and r["result"]["rev"] == 1
            src = r["result"]["source"]
            assert src["addon"] == "imu" and src["name"]["en"] and src["running"] is False and src["on"] is False
            row = (await post(client, "garage.list"))["result"][0]
            assert row["sections"]["physics"]["summary"] == {"grip": 6.1}
            assert set(row["sections"]["physics"]) & {"data", "state", "client"} == set()
            assert set(row["sections"]["physics"]["source"]) == {"addon", "name", "installed", "on", "running"}
            full = (await post(client, "garage.physics", name="porsche 917"))["result"]
            assert full["data"] == {"human": {"laps": 3}} and "state" not in full and full["ui_url"].endswith(":8141/")
            assert (await post(client, "garage.physics", name="Porsche 917", state=True))["result"]["state"] == {"n": 1}
            car = (await post(client, "garage.get", name="Porsche 917"))["result"]
            assert car["photo"] == JPEG and "data" not in car["sections"]["physics"]
            # started by hand: the add-on's connection still there = running
            await app.handle("connector.set", {"name": "IMU", "ui_url": "http://127.0.0.1:8141/"}, "test")  # (WebSocket only)
            await post(client, "garage.section.set", name="Porsche 917", section="physics", addon="imu", base_rev=1,
                       data={"bot": {"laps": 1}})
            row = (await post(client, "meta"))["result"]["garage"][0]
            assert row["sections"]["physics"]["source"]["running"] is True and row["sections"]["physics"]["rev"] == 2
            # the car of each slot is in the state (the add-ons attribute what they measure to it)
            await post(client, "drivers.update", drivers=[{"slot": 0, "car": "Porsche 917"}])
            state = (await post(client, "state"))["result"]
            assert state["cars"][0]["car"] == "Porsche 917"
        finally:
            await stopped(app, client)

    run(main())
