import pytest

pytest.importorskip("mcp")

from racelab import mcp_server

from .test_api import make_config, run, started, stopped


def test_the_mcp_tools_read_and_drive_racelab(tmp_path, monkeypatch):
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            monkeypatch.setattr(mcp_server, "URL", str(client.make_url("")).rstrip("/"))
            loop = __import__("asyncio").get_running_loop()
            call = lambda fn, *a: loop.run_in_executor(None, fn, *a)  # urllib blocks: off the server's loop
            ops = (await call(mcp_server.racelab_ops))["result"]
            assert {"race.setup", "estop", "bot.profile", "ops.list"} <= {o["op"] for o in ops}
            assert next(o for o in ops if o["op"] == "ops.list")["doc"].startswith("Every command")
            state = await call(mcp_server.racelab_state)
            assert "session" in state
            r = await call(mcp_server.racelab_op, "layout.set", {"name": "Salon"})
            assert r["ok"] and r["result"] == "Salon"
            assert not (await call(mcp_server.racelab_op, "nope", None))["ok"]
            assert (await call(mcp_server.racelab_meta))["layout"] == "Salon"
            watched = await mcp_server.racelab_watch(1.0)
            assert watched["state"] is not None and isinstance(watched["events"], list)
            assert "WebSocket" in mcp_server.racelab_docs()
        finally:
            await stopped(app, client)

    run(main())


def test_unreachable_racelab_says_so(monkeypatch):
    monkeypatch.setattr(mcp_server, "URL", "http://127.0.0.1:9")
    r = mcp_server.racelab_state()
    assert not r["ok"] and "unreachable" in r["error"]


def test_an_add_on_is_reached_through_its_connector_card(tmp_path, monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    async def main():
        addon = web.Application()
        addon.add_routes([web.get("/api/status", lambda r: web.json_response({"nodes": 3}))])
        addon_server = TestServer(addon, host="127.0.0.1")
        await addon_server.start_server()
        app, client = await started(make_config(tmp_path))
        try:
            monkeypatch.setattr(mcp_server, "URL", str(client.make_url("")).rstrip("/"))
            # a connector card lives as long as its add-on's WebSocket: set it as one would
            app._connectors["imu"] = {"name": "IMU", "status": "ok", "ui_url": str(addon_server.make_url("/"))}
            loop = __import__("asyncio").get_running_loop()
            r = await loop.run_in_executor(None, mcp_server.racelab_connector, "IMU")
            assert r == {"nodes": 3}
            r = await loop.run_in_executor(None, mcp_server.racelab_connector, "nope")
            assert not r["ok"] and "IMU" in r["error"]
        finally:
            await stopped(app, client)
            await addon_server.close()

    run(main())
