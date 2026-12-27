"""Each car's physics measured while it drives (physics.py) and kept in RaceLab's garage (link.GarageSync)."""

from __future__ import annotations

import asyncio
import json
import math
import random

import numpy as np
import pytest
from racelab.client import RaceLabError

from imu_fusion.hub import Hub
from imu_fusion.link import GarageSync, without_measured
from imu_fusion.params import Params
from imu_fusion.physics import (G, Physics, decay, figures, h_add, h_stats, hist, merge, new_state, pass_figures,
                                seed_state, summary)
from imu_fusion.sources import RawSample

DT = 0.01


class Driver:
    """A node on a car: levelled samples of straights and turns (with the shake of a moving car), silences."""

    def __init__(self, phys: Physics, node: int = 1, slot: int = 0, seed: int = 0) -> None:
        self.p, self.node, self.slot, self.rng = phys, node, slot, random.Random(seed)
        self.t, self.seq, self.tus = 0.0, 0, 0

    def step(self, w: float, ay: float, n: int, noise: float = 0.3) -> None:
        for _ in range(n):
            self.t, self.seq, self.tus = self.t + DT, self.seq + 1, self.tus + 10_000
            g = self.rng.gauss
            a = (g(0, noise), ay + g(0, noise), G + g(0, noise))
            raw = RawSample(self.node, self.seq & 0xFFFF, self.tus & 0xFFFFFFFF, (0, 0, 0), (0, 0, 0), self.t)
            self.p.sample(self.node, raw, self.t, a, (0.0, 0.0, w + g(0, 0.02 * noise)), self.slot, (0.0, 0.0, 1.0))

    def straight(self, s: float = 1.0) -> None:
        self.step(0.0, 0.0, round(s / DT))

    def turn(self, R: float, v: float, deg: float = 180.0) -> None:
        self.step(v / R, v * v / R, round(math.radians(deg) / (v / R) / DT))

    def stand(self, s: float) -> None:
        self.step(0.0, 0.0, round(s / DT), noise=0.005)

    def silence(self, s: float, reboot: bool) -> None:
        self.t += s
        if reboot:  # a node that lost its power: counter and clock start again
            self.seq, self.tus = 0, 12_345
        else:  # the sensor re-initialised, the ESP alive: one sample number on, its clock on by the silence
            self.tus += round(s * 1e6)


def lap(d: Driver, R_in=0.25, R_out=0.35, v=1.4):
    d.straight(0.8)
    d.turn(R_in, v)
    d.straight(0.8)
    d.turn(R_out, v * 1.15)


def test_a_pass_gives_back_the_radius_speed_and_grip_it_was_driven_at():
    t = np.arange(40) * DT
    w = np.full(40, 1.4 / 0.3)
    f = pass_figures(t, w, np.full(40, 1.4 ** 2 / 0.3))
    assert f["R"] == pytest.approx(0.3, rel=1e-6) and f["v"] == pytest.approx(1.4) and f["a_lat"] == pytest.approx(6.533, abs=1e-3)
    assert abs(f["beta_max"]) < 0.01 and f["angle"] == pytest.approx(math.degrees(1.4 / 0.3 * 0.4), rel=0.05)
    assert pass_figures(t[:9], w[:9], w[:9]) is None  # too short
    assert pass_figures(np.r_[t[:20], t[20:] + 0.2], w, w) is None  # a hole in it


def test_live_figures_per_car_and_driver_kind():
    p = Physics()
    p.set_state({"cars": [{"slot": 0, "car": "Audi"}], "driven_by": ["human"]})
    d = Driver(p)
    d.stand(2.0)
    for _ in range(12):
        lap(d)
        p.lap(0, 9100)
    p.set_state({"cars": [{"slot": 0, "car": "Audi"}], "driven_by": ["bot"]})
    for _ in range(5):
        lap(d, v=1.0)
        p.lap(0, 12400)
    d.straight(0.5)  # (a pass is measured once it ends)
    data = figures(p.take()["Audi"])
    h, b = data["human"], data["bot"]
    assert h["curve_passes"] == 24 and b["curve_passes"] == 10 and h["laps"] == 12 and b["laps"] == 5
    assert h["lap_best_s"] == 9.1 and b["lap_median_s"] == pytest.approx(12.4)
    # the tight lane at 1.4 m/s, the wide one at 1.61: speed and grip of each, apart
    assert h["grip_by_radius"]["inner"]["value"] == pytest.approx(1.4 ** 2 / 0.25, rel=0.05)
    assert h["grip_by_radius"]["outer"]["value"] == pytest.approx(1.61 ** 2 / 0.35, rel=0.05)
    assert h["grip_by_radius"]["inner"]["v_median"] == pytest.approx(1.4, rel=0.05)
    assert b["curve_speed_ms"]["value"] == pytest.approx(1.07, rel=0.1) and b["curve_speed_ms"]["value"] < h["curve_speed_ms"]["value"]
    assert h["grip_held_ms2"]["ci95"] is not None and h["grip_held_ms2"]["p95"] >= h["grip_held_ms2"]["value"]
    assert abs(h["slide_beta_deg"]["value"]) < 3 and h["offs"] == 0
    assert data["calibration"]["rest_accel_ms2"] == pytest.approx(G, abs=0.05) and data["calibration"]["scale_ok"]
    assert 0.2 < data["vibration"]["moving_accel_xyz_ms2"][1] < 0.45  # the 0.3 m/s² noise, outside the curves
    assert data["reliability"]["drive_min"] == pytest.approx((12 * 1.6 + 5 * 1.6) / 60 + 0.4, abs=0.15)
    assert summary(data)["basis"] == "human" and p.take() == {}  # taken: what comes next is new


def test_power_cuts_dropouts_and_offs_are_told_apart():
    p = Physics()
    p.set_state({"cars": [{"slot": 0, "car": "Audi"}, {"slot": 1, "car": "BMW"}], "driven_by": ["human", "human"]})
    d = Driver(p)
    d.straight(1.0)
    d.silence(0.5, reboot=True)  # a braid lost the rail half a second: a power cut
    d.straight(1.0)
    d.silence(0.5, reboot=False)  # the sensor re-initialised
    d.straight(1.0)
    d.turn(0.25, 1.6, deg=90)
    d.step(0.0, 0.0, 10)  # out of the slot in the curve: it stops turning, then its node goes dark; put back
    d.silence(1.5, reboot=True)
    d.straight(2.5)
    st = p.take()["Audi"]
    assert st["car"]["cuts"] == 1 and st["car"]["drops"] == 1
    h = st["human"]
    assert h["offs"] == 1 and h["offs_in_curve"] == 1
    assert h_stats(h["a_off"])["value"] == pytest.approx(1.6 ** 2 / 0.25, rel=0.15)
    # the same off while another car's node goes silent too: the track lost its power, nobody left the slot
    q = Physics()
    q.set_state({"cars": [{"slot": 0, "car": "Audi"}, {"slot": 1, "car": "BMW"}], "driven_by": ["human", "human"]})
    a, b = Driver(q, node=1, slot=0), Driver(q, node=2, slot=1, seed=1)
    for _ in range(100):
        a.step(0.0, 0.0, 1)
        b.step(0.0, 0.0, 1)
    a.silence(1.5, reboot=True)
    b.silence(1.5, reboot=True)
    for _ in range(250):
        a.step(0.0, 0.0, 1)
        b.step(0.0, 0.0, 1)
    assert all(s["human"]["offs"] == 0 for s in q.take().values())


SEED = {"car": "Audi", "date": "2026-12-21", "tool": "addons/imu_fusion/tools/car_physics.py", "recordings": ["r1"],
        "calibration": {"rest_accel_ms2": 10.94, "tilt_deg": 10.3},
        "human": {"laps": 156, "lap_best_s": 8.83, "lap_median_s": 11.69, "drive_min": 21.9, "curve_passes": 577,
                  "curve_speed_ms": {"value": 1.19, "ci95": 0.039, "n": 577, "p95": 1.795, "max": 2.494},
                  "grip_held_ms2": {"value": 5.27, "ci95": 0.159, "n": 577, "p95": 9.543, "max": 15.721},
                  "grip_by_radius": {"inner": {"value": 5.339, "ci95": 0.377, "n": 294, "v_median": 1.03},
                                     "outer": {"value": 5.249, "ci95": 0.165, "n": 283, "v_median": 1.364}},
                  "slide_beta_deg": {"value": -1.003, "ci95": 0.089, "n": 577, "p90": 3.379, "share_over_10deg": 0.023},
                  "yaw_oscillation": {"value": 0.144, "ci95": 0.01, "n": 577},
                  "offs": 111, "offs_per_lap": 0.712, "offs_in_curve": 29,
                  "a_lat_before_off_ms2": {"value": 7.123, "ci95": 1.836, "n": 29}},
        "vibration": {"rest_accel_xyz_ms2": [0.014, 0.015, 0.023], "moving_accel_xyz_ms2": [0.96, 0.87, 3.08],
                      "rest_yaw_rad_s": 0.0007, "moving_yaw_rad_s": 0.092},
        "reliability": {"drive_min": 25.6, "power_cuts_per_min": 0.55, "sensor_dropouts_per_min": 0.0, "samples_per_s": 94.4}}


def test_a_car_is_seeded_from_the_tools_file_then_improves_with_driving():
    seed = seed_state(SEED)
    f = figures(seed)["human"]
    for key, tol in (("curve_speed_ms", 0.02), ("grip_held_ms2", 0.06)):
        for k, slack in (("value", 1), ("p95", 3), ("max", 3)):  # the tail's pseudo-values are sparse
            assert f[key][k] == pytest.approx(SEED["human"][key][k], abs=slack * tol)
        assert f[key]["n"] == 577 and f[key]["ci95"] == pytest.approx(SEED["human"][key]["ci95"], abs=0.03)
    assert f["grip_by_radius"]["inner"]["value"] == pytest.approx(5.339, abs=0.06) and f["grip_by_radius"]["outer"]["n"] == 283
    assert f["slide_beta_deg"]["p90"] == pytest.approx(3.379, abs=0.15) and f["slide_beta_deg"]["share_over_10deg"] == pytest.approx(0.023, abs=0.005)
    assert f["a_lat_before_off_ms2"]["value"] == pytest.approx(7.123, abs=0.06)
    assert f["a_lat_before_off_ms2"]["ci95"] == pytest.approx(1.836, rel=0.3)  # the normal of its interval, read back
    assert (f["laps"], f["offs"], f["lap_best_s"]) == (156, 111, 8.83) and f["lap_median_s"] == pytest.approx(11.69, abs=0.02)
    data = figures(seed)
    assert data["reliability"]["power_cuts_per_min"] == 0.55 and data["vibration"]["moving_accel_xyz_ms2"] == [0.96, 0.87, 3.08]
    assert data["calibration"]["rest_accel_ms2"] == 10.94 and data["calibration"]["scale_ok"]  # 11.6 % off g: trusted
    assert data["seed"]["recordings"] == ["r1"] and "bot" not in data
    assert seed_state({"human": {"laps": "x"}}) is None
    # a session more: n adds up, the interval narrows, the median moves towards what was driven
    p = Physics()
    p.set_state({"cars": [{"slot": 0, "car": "Audi"}], "driven_by": ["human"]})
    d = Driver(p)
    for _ in range(300):
        lap(d, R_in=0.3, R_out=0.3, v=1.6)
    d.straight(0.5)
    both = figures(merge(seed, p.take()["Audi"]))["human"]
    assert both["curve_passes"] == 577 + 600 and both["grip_held_ms2"]["n"] == 1177
    assert both["grip_held_ms2"]["ci95"] < f["grip_held_ms2"]["ci95"] and both["grip_held_ms2"]["value"] > 5.5
    # over CAP_PASSES everything known of the kind halves: the rates stay
    big = merge(seed, seed)
    for _ in range(4):
        big = merge(big, big)
    small = decay(big)
    assert figures(small)["human"]["offs_per_lap"] == pytest.approx(figures(big)["human"]["offs_per_lap"])
    assert figures(small)["human"]["curve_passes"] == figures(big)["human"]["curve_passes"] // 2


def test_the_median_interval_shrinks_as_the_square_root_of_the_passes():
    rng = random.Random(3)
    small, big = hist(0.01), hist(0.01)
    for i in range(10_000):
        x = rng.gauss(6.0, 2.0)
        h_add(big, x)
        if i < 2500:
            h_add(small, x)
    a, b = h_stats(small), h_stats(big)
    assert a["ci95"] == pytest.approx(1.96 * 1.2533 * 2.0 / 50, rel=0.25)  # the median's: 1.25 x the mean's
    assert b["ci95"] == pytest.approx(a["ci95"] / 2, rel=0.25) and b["n"] == 10_000


def test_notes_lose_only_the_old_measured_paragraph():
    assert without_measured("Physique mesurée (2026-12-21)\nTour : 8.8 s\nFiabilité : 0.5") == ""
    assert without_measured("front lights out\n\nPhysique mesurée (x)\nTour : 8 s\n\nnew braids") == "front lights out\n\nnew braids"
    assert without_measured("just notes") == "just notes"


class FakeGarage:
    """RaceLab's garage ops, as the add-on uses them."""

    def __init__(self, cars):
        self.cars, self.sections, self.calls = cars, {}, []

    async def request(self, op, **a):
        self.calls.append(op)
        car = next((c for c in self.cars if c.casefold() == a["name"].casefold()), None)
        if car is None:
            raise RaceLabError("no car by this name in the garage")
        if op == "garage.physics":  # as RaceLab answers for a car it has no section of: who would write it
            return dict(self.sections[car]) if car in self.sections else {"addon": "imu", "rev": None, "data": None}
        if op == "garage.section.set":
            old = self.sections.get(car)
            if a.get("base_rev") != (old or {}).get("rev"):
                raise RaceLabError("stale: read it again")
            self.sections[car] = {"rev": (old or {}).get("rev", 0) + 1, "data": a["data"], "state": a["state"],
                                  "summary": a["summary"]}
            return {"rev": self.sections[car]["rev"]}
        if op == "garage.get":
            return {"name": car, "scale": "1:32", "photo": None, "driver": "", "notes": self.cars[car]}
        if op == "garage.save":
            self.cars[car] = a["notes"]
            return {}
        raise AssertionError(op)


def test_the_garage_is_seeded_once_then_each_push_adds_what_was_driven(tmp_path):
    (tmp_path / "Audi.json").write_text(json.dumps(SEED))
    fake = FakeGarage({"Audi": "Physique mesurée (2026-12-21)\nTour : 8.8 s\n\nnew braids", "Ferrari": ""})
    hub = Hub(Params())
    sync = GarageSync(hub, "http://127.0.0.1:8141/", seed_dir=tmp_path)

    async def main():
        await sync.start(fake, ["Audi", "Ferrari"])
        sec = fake.sections["Audi"]
        assert sec["rev"] == 1 and sec["data"]["human"]["curve_passes"] == 577 and sec["summary"]["basis"] == "human"
        assert fake.cars["Audi"] == "new braids"  # the profile left the notes; the rest stays
        assert "Ferrari" not in fake.sections  # nothing known of it: nothing written yet
        await GarageSync(hub, "x", seed_dir=tmp_path).start(fake, ["Audi"])  # a restart: read, never seeded again
        assert fake.sections["Audi"]["rev"] == 1
        hub.physics.set_state({"cars": [{"slot": 0, "car": "Audi"}], "driven_by": ["bot"]})
        d = Driver(hub.physics)
        for _ in range(10):
            lap(d)
        d.straight(0.5)
        fake.sections["Audi"]["rev"] = 7  # someone else wrote it meanwhile: refused, read again, written next time
        await sync.push(fake)
        assert fake.sections["Audi"]["rev"] == 7 and "Audi" in sync.waiting
        await sync.push(fake)
        sec = fake.sections["Audi"]
        assert sec["rev"] == 8 and sec["data"]["bot"]["curve_passes"] == 20 and sec["data"]["human"]["curve_passes"] == 577
        assert not sync.waiting

    asyncio.run(main())


def test_the_connector_seeds_the_garage_on_connect_and_pushes_at_the_end_of_a_session(tmp_path):
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    from imu_fusion.link import Connector
    from .synth import World

    (tmp_path / "Audi.json").write_text(json.dumps(SEED))
    sets = []

    async def ws(request):
        sock = web.WebSocketResponse()
        await sock.prepare(request)
        meta = {"track": World().meta, "drivers": [{"slot": 0, "car": "Audi"}], "garage": [{"name": "Audi"}]}
        await sock.send_json({"type": "hello", "client": "imu", "meta": meta, "state": {}, "log": []})
        async for msg in sock:
            m = msg.json()
            result = None
            if m["op"] == "garage.section.set":
                sets.append(m)
                result = {"rev": len(sets)}
                if len(sets) == 1:  # seeded: a lap of the car, then the session ends
                    await sock.send_json({"type": "event", "name": "lap", "t": 0, "data": {"slot": 0, "ms": 9500}})
                    await sock.send_json({"type": "event", "name": "session", "t": 0, "data": {"state": "finished"}})
            elif m["op"] == "garage.get":
                result = {"name": "Audi", "scale": "1:32", "notes": ""}
            await sock.send_json({"type": "reply", "id": m["id"], "ok": True, "result": result})
        return sock

    async def main():
        app = web.Application()
        app.router.add_get("/ws", ws)
        server = TestServer(app)
        await server.start_server()
        conn = Connector(Hub(Params()), f"http://127.0.0.1:{server.port}", "http://127.0.0.1:8141/")
        conn.garage.seed_dir = tmp_path
        task = asyncio.create_task(conn.run())
        try:
            for _ in range(100):
                if len(sets) >= 2:
                    break
                await asyncio.sleep(0.05)
            first, second = sets[:2]
            assert first["addon"] == "imu" and first["section"] == "physics" and first["base_rev"] is None
            assert first["ui_url"] == "http://127.0.0.1:8141/" and first["data"]["human"]["laps"] == 156
            assert second["base_rev"] == 1 and second["data"]["human"]["laps"] == 157  # the session's lap, added
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)  # its socket closed, or close() waits 10 s
            await server.close()

    asyncio.run(asyncio.wait_for(main(), 20))


def test_the_laps_of_a_game_pad_are_a_persons():
    """2026-12-27: 56 laps of the BMW driven with a PlayStation pad were filed as the bot's."""
    p = Physics()
    cars = [{"slot": i, "car": c} for i, c in enumerate(("Audi", "BMW", "Ferrari", "Porsche"))]
    p.set_state({"cars": cars, "driven_by": ["bot", "bot", "human", "bot"], "who": ["computer", "hand", "carrera", "program"]})
    for slot in range(4):
        p.lap(slot, 9000 + slot)
    got = p.take()
    assert {c: (got[c]["human"]["laps"], got[c]["bot"]["laps"]) for c in got} == {"Audi": (0, 1), "BMW": (1, 0), "Ferrari": (1, 0), "Porsche": (0, 1)}
