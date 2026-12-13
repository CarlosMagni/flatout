import json

from racelab.config import load_config

from .test_api import make_config, op, run, started, stopped
from .test_records import post


def test_full_debug_log_records_ops_events_and_frames(tmp_path, monkeypatch):
    from .test_assembler import CAT

    monkeypatch.setattr("racelab.assembler.catalog", lambda: CAT)

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            st = (await op(client, "debug.set", on=True))["result"]
            assert st["on"] and st["path"].startswith(str(tmp_path / "debug"))
            await post(client, "layout.set", name="Salon")
            assert not (await op(client, "nope"))["ok"]
            await post(client, "assembler.save", name="x", pieces=[], photo={"src": "data:image/png;base64," + "A" * 5000})
            for _ in range(50):  # a few CU frames
                await __import__("asyncio").sleep(0.02)
            await op(client, "debug.set", on=False)
        finally:
            await stopped(app, client)
        lines = [json.loads(x) for x in open(st["path"], encoding="utf-8")]
        kinds = {x["kind"] for x in lines}
        assert {"op", "event", "raw"} <= kinds
        ops = {x["op"]: x for x in lines if x["kind"] == "op"}
        assert ops["layout.set"]["ok"] and ops["layout.set"]["args"] == {"name": "Salon"}
        assert not ops["nope"]["ok"] and "unknown command" in ops["nope"]["error"]
        assert len(json.dumps(ops["assembler.save"]["args"])) < 1000  # the photo is cut
        assert load_config(None, data_dir=str(tmp_path)).debug_log is False  # switched off again

    run(main())


def test_debug_log_survives_a_restart(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))
        await op(client, "debug.set", on=True)
        await stopped(app, client)
        assert load_config(None, data_dir=str(tmp_path)).debug_log
        cfg = make_config(tmp_path)
        cfg.debug_log = True  # as read back from settings.json
        app, client = await started(cfg)
        try:
            assert (await op(client, "debug.status"))["result"]["on"]
        finally:
            await stopped(app, client)

    run(main())


def test_bots_source_op_validates_applies_and_persists(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            assert app.link_info["bot_source"] == "auto"
            assert not (await op(client, "bots.source", source="nope"))["ok"]
            r = await op(client, "bots.source", source="cu")
            assert r["ok"] and r["result"]["source"] == "cu" and app.link_info["bot_source"] == "cu"
        finally:
            await stopped(app, client)
        assert load_config(None, data_dir=str(tmp_path)).connection.bot_source == "cu"

    run(main())
