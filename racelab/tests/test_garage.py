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
