"""The connector against a fake RaceLab (WebSocket hello / state / events / replies), and the add-on's own API."""

import asyncio
import json
import time

import numpy as np
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from imu_fusion.hub import Hub
from imu_fusion.link import Connector, ws_url
from imu_fusion.params import Params
from imu_fusion.web import make_app

from .synth import World


SHEET = {"schema": 1, "sensor": {"node": 4, "signs": [1] * 6, "up": [0.0, 0.0, 1.0], "z_offset": 0.2, "date": "2026-12-22"}}


class FakeRaceLab:
    """Speaks the part of docs/api.md the add-on uses; records what it is sent."""

    def __init__(self, meta):
        self.meta, self.ops, self.agent = meta, [], None
        self.crossings = [(0, 1), (1, 1)]  # sent once connected: slot, sector

    async def ws(self, request):
        self.agent = request.query.get("agent")
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        state = {"bots": [{"slot": 0, "active": True, "applied": 6, "requested": 6, "lane_pending": False}]}
        await ws.send_json({"type": "hello", "client": "imu", "meta": {"track": self.meta}, "state": state, "log": []})
        async for msg in ws:
            m = msg.json()
            self.ops.append(m)
            result = ([{"name": "Audi", "sections": {"calibration": {"rev": 3}}}, {"name": "BMW", "sections": {}}] if m["op"] == "garage.list"
                      else {"rev": 3, "data": SHEET} if m["op"] == "garage.section" else None)
            await ws.send_json({"type": "reply", "id": m["id"], "ok": True, "result": result})
            if m["op"] == "connector.set" and not any(o["op"] == "track.positions" for o in self.ops):
                for slot, sector in self.crossings:
                    await ws.send_json({"type": "event", "name": "crossing", "t": time.monotonic(),
                                        "data": {"slot": slot, "sector": sector, "cu_ts": 1}})
                await ws.send_json({"type": "event", "name": "short_circuit", "t": time.monotonic(), "data": {"phase": 10}})
        return ws


def test_connector_publishes_positions_and_the_card():
    async def main():
        world = World()
        fake = FakeRaceLab(world.meta)
        app = web.Application()
        app.router.add_get("/ws", fake.ws)
        server = TestServer(app)
        await server.start_server()
        hub = Hub(Params())
        conn = Connector(hub, f"http://127.0.0.1:{server.port}", "http://127.0.0.1:8140/")
        task = asyncio.create_task(conn.run())
        try:
            for _ in range(200):
                if any(o["op"] == "track.positions" and {c["slot"] for c in o["cars"]} == {0, 1} for o in fake.ops):
                    break
                await asyncio.sleep(0.05)
            ops = {o["op"] for o in fake.ops}
            assert fake.agent == "imu" and ops == {"connector.set", "track.positions", "garage.list", "garage.section"}
            assert hub.sheet_of(4) == {**SHEET["sensor"], "motor": None}  # the cars' calibration sheets, read from the garage
            card = next(o for o in fake.ops if o["op"] == "connector.set")
            assert card["name"] == "IMU" and card["ui_url"] == "http://127.0.0.1:8140/" and len(card["status"]) <= 80
            pos = [o for o in fake.ops if o["op"] == "track.positions"][-1]["cars"]
            assert {c["slot"] for c in pos} == {0, 1}
            for c in pos:  # RaceLab's format: s a lap fraction from the line, lane 0/1 when known, v m/s, off bool
                assert set(c) - {"lane"} == {"slot", "s", "v", "off", "conf"}
                assert 0 <= c["conf"] <= 1 and 0 <= c["s"] < 1 and c.get("lane", 0) in (0, 1) and c["v"] >= 0 and c["off"] is False
            bot = next(c for c in pos if c["slot"] == 0)  # told by state.bots: driven by the motor model, so it moves
            assert hub.cars[0].info(time.monotonic())["inputs"]["model"] == "motor"
            assert bot["v"] > 0.2
            assert all(abs(c.cut_t - time.monotonic()) < 10.0 for c in hub.cars.values())  # RaceLab's short_circuit reached every car
            n = len([o for o in fake.ops if o["op"] == "track.positions"])
            await asyncio.sleep(0.5)  # ~20 Hz
            assert 5 <= len([o for o in fake.ops if o["op"] == "track.positions"]) - n <= 14
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)  # its socket closed, or close() waits 10 s
            await server.close()
    asyncio.run(asyncio.wait_for(main(), 20))


def test_a_fault_of_its_own_does_not_end_the_positions_for_good(caplog):
    """On 2026-12-24 one value that JSON refuses ended the task that publishes, its page still saying "connected"."""
    async def main():
        fake = FakeRaceLab(World().meta)
        app = web.Application()
        app.router.add_get("/ws", fake.ws)
        server = TestServer(app)
        await server.start_server()
        hub, told = Hub(Params()), lambda: sum(o["op"] == "track.positions" for o in fake.ops)
        conn, tick, bad = Connector(hub, f"http://127.0.0.1:{server.port}", "http://127.0.0.1:8140/"), hub.tick, [np.bool_(True)]
        hub.tick = lambda now: [{**p, "off": bad.pop() if bad else False} for p in tick(now)]
        task = asyncio.create_task(conn.run())
        try:
            for _ in range(200):
                if told() > 3:
                    break
                await asyncio.sleep(0.05)
            assert not bad and told() > 3 and conn.state == "connected" and "not JSON serializable" in caplog.text
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await server.close()
    asyncio.run(asyncio.wait_for(main(), 20))


def test_ws_url():
    assert ws_url("http://127.0.0.1:8130") == "ws://127.0.0.1:8130/ws"
    assert ws_url("https://pit.example/") == "wss://pit.example/ws" and ws_url("ws://h:1/ws") == "ws://h:1/ws"


def test_own_api(tmp_path, monkeypatch):
    async def main():
        hub = Hub(Params())
        hub.set_map(World().meta)
        client = TestClient(TestServer(make_app(hub, save=False)))
        await client.start_server()
        try:
            assert "IMU fusion" in await (await client.get("/")).text()
            st = await (await client.get("/api/status")).json()
            assert st["map"]["length_m"] > 3 and st["nodes"] == [] and st["cars"] == []
            assert {s["name"] for s in st["sources"]} == {"cu", "camera", "imu", "model"} and all(s["state"] == "idle" for s in st["sources"])
            r = await client.post("/api/params", json={"fix_sigma_m": 0.05, "node_slots": {"2": 4}})
            assert r.status == 200 and hub.p.fix_sigma_m == 0.05 and hub.p.node_slots == {"2": 4}
            for bad in ({"nope": 1}, {"fix_sigma_m": "x"}, {"publish_hz": 0}, {"axis_signs": {"1": [1, 1]}}):
                r = await client.post("/api/params", json=bad)
                assert r.status == 400
            assert hub.p.fix_sigma_m == 0.05
            r = await client.post("/camera", json={"cars": [{"slot": 1, "s": 0.5, "lane": 1, "v": 1.2}]})
            assert r.status == 200
            st = await (await client.get("/api/status")).json()
            car = st["cars"][0]
            assert car["slot"] == 1 and car["locked"] and car["lane"] == 1 and car["inputs"]["camera_age_s"] is not None
            assert 0 < car["conf"] < 1 and next(s for s in st["sources"] if s["name"] == "camera")["state"] == "ok"
            assert (await client.post("/camera", json={"cars": [{"s": 0.5}]})).status == 400
            # a foreign web page (Origin) or a rebinding Host is refused
            assert (await client.post("/api/params", json={}, headers={"Origin": "http://evil.example"})).status == 403
            assert (await client.get("/api/status", headers={"Host": "evil.example"})).status == 403
        finally:
            await client.close()
    asyncio.run(asyncio.wait_for(main(), 20))


def test_the_same_map_told_again_keeps_the_cars_and_another_one_does_not():
    """RaceLab's connection that comes back tells the map again: a car that stands is still known, or it would wait for a push."""
    hub = Hub(Params())
    assert hub.set_map(World().meta) is None
    car = hub.car(1)
    assert hub.set_map(json.loads(json.dumps(World().meta))) is None and hub.cars == {1: car}
    assert hub.set_map({**World().meta, "finish": 0.3}) is None and hub.cars == {}
    hub.car(1)
    assert hub.set_map(None) is None and hub.tm is None and hub.cars == {}


def test_params_roundtrip_through_the_file(tmp_path):
    from imu_fusion import params as pm
    path = tmp_path / "imu_fusion.json"
    p = Params()
    p.update({"gyro_sigma": 0.05, "axis_signs": {"1": [1, -1, 1, 1, 1, -1]}})
    pm.save(p, path)
    q = pm.load(path)
    assert q.gyro_sigma == 0.05 and q.signs(1) == [1, -1, 1, 1, 1, -1] and q.signs(2) == [1] * 6
    assert pm.load(tmp_path / "missing.json") == Params()
