"""The CU's eight-car mode (8402 on, firmware/hw8/docs/eight-cars.md): cars 5 to 8 are ours, and 7 and 8 drivers like the
others."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from carreralib import ControlUnit, protocol

from racelab.__main__ import build_config, parse_args
from racelab.cu.unit import parse_diag
from racelab.config import Config, ConfigError, load_config, validate
from racelab.events import CuDiag, LinkState

from .test_api import make_config, op, run, started, stopped, wait_until
from .test_bots import snap
from .test_car7 import managed, pair, slots_told
from .test_engine import Harness
from .test_link import FakeConnection, FakeCU, make_link, wait_for  # noqa: F401  (make_link: the fixture)
from .test_sim import drain_timers, make_cu, make_sim, poll_status
from .test_sim import run as advance


def eight_told(events):
    """What the link last said of the CU's eight-car mode."""
    return next(e.eight for e in reversed(events) if isinstance(e, LinkState))


def fake(display=9, version=b"8402", **kw) -> FakeCU:
    cu = FakeCU(**{"bots": False, "version": version, **kw})
    cu.display = display
    return cu


# ------------------------------------------------------------ on the wire

def test_an_8402_has_an_eighth_car_only_in_its_eight_car_mode(make_link):  # noqa: F811
    cu = fake(display=8)
    link, events = make_link(cu, bot_transport="auto")
    assert (link.eight, link.bot_slots) == (False, 7) and len(link.bot_targets()) == 7
    link.set_bot(0, 5)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1], 0) == b"50")
    with pytest.raises(ValueError):
        link.set_bot(7, 9)
    n = len(cu.ctl_frames())
    link.seteight(True)
    assert wait_for(lambda: slots_told(events) == 8 and eight_told(events) is True)
    link.set_bot(7, 9)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1], 7) == b"90")
    assert len(cu.ctl_frames()[-1]) == 18 and wait_for(lambda: link.bot_applied()[7] == 9)
    link.lane(7)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1], 7) == b"91")
    assert wait_for(lambda: pair(cu.ctl_frames()[-1], 7) == b"90")
    cu.display = 8                                                      # its switch thrown by somebody else
    assert wait_for(lambda: slots_told(events) == 7 and eight_told(events) is False)
    link.set_bot(6, 4)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1]) == b"40" and len(cu.ctl_frames()[-1]) == 16)
    assert {pair(f, 0) for f in cu.ctl_frames()[n:]} == {b"50"}         # the others drove on through both changes


def test_a_status_that_comes_in_while_the_first_frame_is_on_its_way(make_link):  # noqa: F811
    cu, connect = fake(), FakeCU.connect
    status = [protocol.pack("cc8YYYBYC", b"?", b":", *[9] * 8, 0, 5, 0, 9)]

    def connect_chatty():
        conn = connect(cu)
        recv = conn.recv
        conn.recv = lambda maxlength=None: status.pop() if status and conn.reply == b"C" else recv(maxlength)
        return conn

    cu.connect = connect_chatty
    link, events = make_link(cu, bot_transport="auto")
    assert not status and wait_for(lambda: slots_told(events) == 8)
    link.set_bot(7, 9)                                                  # what was told is what it takes
    assert wait_for(lambda: pair(cu.ctl_frames()[-1], 7) == b"90")


@pytest.mark.parametrize("version, slots", [(b"5339", 6), (b"8339", 6), (b"8400", 6), (b"8401", 7)])
def test_no_other_cu_is_ever_taken_for_one(make_link, version, slots):  # noqa: F811
    cu = fake(version=version)                                          # whatever its display byte says
    link, events = make_link(cu, bot_transport="auto")
    n = len(events)
    assert wait_for(lambda: len(events) > n + 5)
    assert link.eight is None and eight_told(events) is None
    assert link.bot_slots == (slots if link.bot_transport else 6)
    link.estop()
    link.seteight(True)
    assert wait_for(lambda: link.queue_length() == 0)
    assert not [f for f in cu.frames if f[:1] == b"J"] and max(map(len, cu.ctl_frames() or [b""])) <= 2 * slots + 2


def test_stop_and_a_lost_link_cover_the_eight(make_link):  # noqa: F811
    cu = fake()
    link, events = make_link(cu, bot_transport="auto")
    assert wait_for(lambda: slots_told(events) == 8)
    for slot in range(8):
        link.set_bot(slot, 8 + slot % 4)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1], 7) == b";0")
    link.estop()
    assert wait_for(lambda: cu.ctl_frames()[-1][1:17] == b"P0" * 8)
    link.set_bot(7, 12)
    assert link.bot_targets() == [0] * 8
    link.clear_estop()
    link.set_bot(7, 12)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1], 7) == b"<0")
    cu.broken = True
    assert wait_for(lambda: link.state != "connected")
    n, m = len(cu.ctl_frames()), len(events)
    cu.broken = False
    assert wait_for(lambda: link.state == "connected" and len(cu.ctl_frames()) > n)
    assert {f[1:17] for f in cu.ctl_frames()[n:]} == {b"P0" * 8}        # held until the app takes them again
    # said at once, before the CU's first status: told seven, the app would hand car 8 back and lose who drove it
    assert {e.bot_slots for e in events[m:] if isinstance(e, LinkState)} == {8}


def test_the_bluetooth_module_carries_eight(make_link):  # noqa: F811
    cu = fake(bots="drop", ctl="drop", ble_module=True)
    link, events = make_link(cu, bot_transport="auto", link_transport="ble")
    assert link.bot_transport == "E" and wait_for(lambda: slots_told(events) == 8)
    link.set_bot(7, 7)
    assert wait_for(lambda: cu.lines and cu.lines[-1] == b"A00000007")
    assert max(map(len, cu.lines)) == 9                                 # the module takes 12


DIAG = b"II3007100018019?00000000006"                                       # the example of docs/protocol.md 3.4


def test_what_the_line_saw_is_asked_after_a_crossing(make_link):  # noqa: F811
    cu = fake()
    cu.diag = DIAG
    link, events = make_link(cu, bot_transport="auto")
    link.set_bot(0, 5)
    assert wait_for(lambda: slots_told(events) == 8)
    time.sleep(0.1)
    assert not [f for f in cu.frames if f == b"I"]
    cu.timers += [(3, 5000, 1), (5, 5040, 1), (6, 5060, 2)]             # two cars at the line, one at a Check Lane
    assert wait_for(lambda: [e for e in events if isinstance(e, CuDiag)])
    time.sleep(0.1)
    (diag,) = [e.data for e in events if isinstance(e, CuDiag)]         # once, when no crossing waits any more
    assert diag == {"slot": 5, "address": 3, "sensor": 0, "blinks": 23, "middle_us": 256, "high_us": 264, "low_us": 249, "cut": None}
    assert [f for f in cu.frames if f == b"I"] == [b"I"]


def test_a_new_throttle_goes_before_that(make_link, monkeypatch):  # noqa: F811
    cu = fake()
    cu.diag = DIAG
    link, events = make_link(cu, bot_transport="auto")
    link.set_bot(0, 5)
    assert wait_for(lambda: link.bot_applied()[0] == 5)
    recv = FakeConnection.recv

    def asked_meanwhile(conn, *args):  # a throttle for car 1 while the poll that follows the crossing is on its way
        if cu.frames[-1] == b"?" and link._passed is not None:
            link.set_bot(0, 9)
        return recv(conn, *args)

    monkeypatch.setattr(FakeConnection, "recv", asked_meanwhile)
    cu.timers.append((5, 5000, 1))
    assert wait_for(lambda: ControlUnit.ctl_frame([9, *[None] * 7]) in cu.frames)
    assert b"I" not in cu.frames
    monkeypatch.undo()
    assert wait_for(lambda: b"I" in cu.frames)


def test_a_cu_that_says_nothing_of_it_costs_nothing(make_link):  # noqa: F811
    for version, diag, asked in ((b"8402", None, 3), (b"8402", b"", 3), (b"8402", b"II9", 3), (b"8401", None, 0)):
        cu = fake(version=version)
        cu.diag = diag                                                  # silent, refused, the letter alone
        link, events = make_link(cu, bot_transport="auto")
        for n in range(3):
            cu.timers.append((4, 5000 + 3000 * n, 1))
            time.sleep(0.25)
        assert [f for f in cu.frames if f == b"I"] == [b"I"] * asked
        assert link.state == "connected" and cu.opens == 1 and not [e for e in events if isinstance(e, CuDiag)]
        link.stop()


def test_the_numbers_of_a_power_cut():
    body = b"I" + b"=00" + b"600" + b"041" + b"241" + b">31" + b"200" + b"0?0" + b"832"
    frame = b"I" + body + bytes([0x30 | sum(body) & 15])
    assert parse_diag(frame) == {"address": 5, "sensor": 1, "blinks": 6, "middle_us": 320, "high_us": 322, "low_us": 318,
                                 "cut": {"rule": "hard_limit", "peak_a": round(240 * 0.03545, 2), "ms": 5680}}
    assert parse_diag(frame[:-1] + bytes([frame[-1] ^ 1])) is None and parse_diag(b"II9") is None


# ------------------------------------------------------------ the bot manager

def test_the_manager_drives_the_eighth_like_the_others():
    bots, link, clock = managed(8)
    bots.take(7, "manual")
    bots.set_manual(7, 9, "page")
    bots.tick(snap("idle"))
    assert link.sent[7] == 9 and [b["slot"] for b in bots.snapshot()] == list(range(8))
    bots.agent_gone("page")                                             # its page closed
    assert link.sent[7] == 0
    bots.set_manual(7, 9, "page")
    clock.t += 1.6                                                      # its page silent
    bots.tick(snap("idle"))
    assert link.sent[7] == 0
    bots.set_manual(7, 9, "page")
    bots.estop()
    bots.tick(snap("idle"))
    assert link.estopped and link.sent[7] == 0


def test_cars_5_to_8_have_no_tank_in_that_mode():
    bots, link, _ = managed(8)
    bots.on_link(LinkState("connected", "sim", bots_supported=True, bot_slots=8, eight=True))
    for slot in range(8):
        bots.take(slot, "profile")
    state = snap(cars=[{"slot": slot, "fuel": 0} for slot in range(8)])
    state["cu"]["fuel_mode"] = True
    bots.tick(state)
    assert [b["fuel_empty"] for b in bots.snapshot()] == [True] * 4 + [False] * 4


def test_a_full_trigger_can_be_made_gentler():
    bots, link, _ = managed(8)
    bots.on_link(LinkState("connected", "sim", bots_supported=True, bot_slots=8, eight=True))
    bots.full_trigger = {"6": 8}
    given = {}
    for slot in (5, 6):
        bots.take(slot, "manual")
        given[slot] = [bots.set_manual(slot, v) or link.sent[slot] for v in (0, 1, 7, 15)]
    assert given == {5: [0, 1, 7, 15], 6: [0, 1, 4, 8]}                  # a finger on the trigger always gives something
    bots.set_profile(6, {"kind": "constant", "value": 12, "ramp_s": 0})
    bots.take(6, "profile")
    bots.tick(snap())
    assert link.sent[6] == 12                                           # the computer has its own levels
    bots.on_link(LinkState("connected", "sim", bots_supported=True, bot_slots=7, eight=False))
    bots.take(6, "manual")
    bots.set_manual(6, 15)
    assert link.sent[6] == 15                                           # out of the mode, that number is another car


def test_the_race_shows_no_tank_for_them():
    h = Harness(8)
    h.status(0, at=1.0, fuel=(9,) * 8, display=8)
    assert [h.car(i)["fuel"] for i in range(8)] == [9] * 6 + [None] * 2
    h.status(0, at=2.0, fuel=(9, 9, 9, 9, 0, 0, 0, 0), display=9)
    assert [h.car(i)["fuel"] for i in range(8)] == [9] * 4 + [None] * 4 and not h.named("fuel_low")


def test_one_number_twice_at_the_line_is_two_cars():
    h = Harness(8)
    h.status(0, at=0.0, display=9)
    h.cross(6, 10_000)
    h.cross(6, 10_300)                                                  # one car seen twice: the CU itself counts it once
    h.cross(5, 10_900)
    h.cross(6, 12_400)
    assert not h.named("same_number")
    h.cross(6, 13_600)                                                  # free driving: no session needed
    assert h.named("same_number") == [{"slot": 6, "ms": 1200}]
    h.cross(6, 22_000)
    h.cross(6, 23_300)                                                  # the next lap: said once in 30 s
    h.cross(7, 24_000)
    h.cross(7, 25_000)                                                  # another number: at once
    assert [d["slot"] for d in h.named("same_number")] == [6, 7]
    h.configure(type="practice")
    h.cross(6, 60_000)
    h.cross(6, 61_000)                                                  # put down on the grid by hand
    assert len(h.named("same_number")) == 2
    h.plain_start(62.0)
    h.cross(6, 70_000)
    h.cross(6, 71_000)
    assert h.named("same_number")[2:] == [{"slot": 6, "ms": 1000}] and h.car(6)["laps"] == 0
    # a stock car's number, and any other mode: nothing said
    h.cross(3, 80_000)
    h.cross(3, 81_000)
    h.status(0, at=81.0, display=8)
    h.cross(4, 82_000)
    h.cross(4, 83_000)
    assert len(h.named("same_number")) == 3


# ------------------------------------------------------------ the virtual CU

def eight(**kw):
    sim = make_sim(firmware="8402", eight=True, **kw)
    return sim, make_cu(sim)


def drive(sim, cu, seconds, throttles, lanes=()):
    """Drive for that long, the C table sent again before it expires; the line crossings."""
    seen = []
    for _ in range(round(seconds / 0.5)):
        cu.setctl(throttles, lanes)
        for _ in advance(sim, 0.5):
            seen += drain_timers(cu)
    return seen


def test_the_virtual_8402_and_its_switch(tmp_path):
    sim = make_sim(firmware="8402", pit_lane=True)
    cu = make_cu(sim)
    assert cu.version() == "8402" and poll_status(cu).display == 6
    cu.setctl([None] * 7 + [8])                                         # out of the mode there is no car 8
    assert sim.host_throttle(7) is None and sim.cars[7].absent
    cu.seteight(True)
    assert poll_status(cu).display == ControlUnit.Status.EIGHT_CARS and not sim.cars[7].absent
    cu.setctl([None] * 7 + [8], lanes=[7])
    assert sim.host_throttle(7) == 8 and poll_status(cu).fuel == (15,) * 4 + (14,) * 4
    cu.setctl([None] * 6 + [8])                                         # seven values hand car 8 back
    assert sim.host_throttle(7) is None and sim.host_throttle(6) == 8
    cu.seteight(False)
    sim.set_participants(set(range(8)))                                 # its driver switched on: there is still no such car
    assert poll_status(cu).display == 6 and sim.cars[7].absent and not sim.cars[6].absent
    old = make_sim(firmware="8401")
    make_cu(old)._ControlUnit__connection.send(b"J6?117")               # a word it does not know
    assert not old.cfg.eight
    cfg = Config()
    cfg.sim.eight = True
    with pytest.raises(ConfigError, match="8402"):
        validate(cfg)
    cfg = build_config(parse_args(["--sim", "--eight-cars", "--data-dir", str(tmp_path)]))
    assert cfg.sim.firmware == "8402" and cfg.sim.eight and validate(cfg) is None


def test_the_line_names_the_flashed_cars_by_their_light():
    sim, cu = eight(fuel_mode=False)
    for button in (False, True):
        lights = set()
        for car in sim.cars[4:]:
            car.armed = button
            lights.add(sim._light(car))
            for v in (0.3, 3.0, 6.0):
                car.v = v
                assert sim._line_reads(car) == car.slot                 # named right, at any speed it can be read
                assert sim.passage[0] == (5 if button else 4)           # the shared light, as a changer sees it
        assert lights == ({384, 376, 368, 360} if button else {320, 312, 304, 296})
    assert [sim._line_reads(car) for car in sim.cars[:4]] == [0, 1, 2, 3]
    laps = drive(sim, cu, 14, [7] * 8)
    assert {e.address for e in laps} == set(range(8))


def test_a_changer_reads_a_flashed_car_s_button_as_it_passes():
    """Held through the changer it changes the car's lane; let go before, it does not (177 in 181 and 5 in 178, measured)."""
    for held, changes in ((True, True), (False, False)):
        sim, cu = eight(fuel_mode=False)
        car, start = sim.cars[7], sim.cars[7].lane
        car.s = car.track.lanes[start].changer_s[0] - 1.0
        cu.setctl([None] * 7 + [8], lanes=[7])
        for s in advance(sim, 0.3):                                     # 0.3 s of button, well before the changer
            assert s["cars"][7]["light_us"] == 360 and s["cars"][7]["lane"] == start
        drive(sim, cu, 2.0, [None] * 7 + [8], lanes=[7] if held else [])
        assert (car.lane != start) is changes


def test_a_flashed_car_takes_a_number_only_when_it_has_none():
    sim, cu = eight(fuel_mode=False)
    cu.setnumber(5)                                                     # every car has one: nobody takes it
    assert [c.number for c in sim.cars] == list(range(1, 9))
    cu.clrnumber(7)
    assert sim.cars[6].number is None and sim._light(sim.cars[6]) is None
    assert {e.address for e in drive(sim, cu, 14, [7] * 8)} == set(range(8)) - {6}   # it stands still, dark
    assert sim.cars[6].v == 0
    cu.setnumber(8)                                                     # the wrong one: two cars with one number
    assert [c.number for c in sim.cars[4:]] == [5, 6, 8, 8]
    laps = drive(sim, cu, 14, [None] * 7 + [7])
    assert {e.address for e in laps} == {7} and sim.cars[6].laps and sim.cars[7].laps
    cu.clrnumber(8)
    cu.setnumber(7)
    assert [c.number for c in sim.cars[4:]] == [5, 6, 7, 7]


def test_no_false_start_for_cars_7_and_8():
    for slot, phase in ((5, 8), (6, 2), (7, 2)):
        sim, cu = eight()
        cu.press(2)
        cu.press(2)
        assert sim.phase == 2
        cu.setctl([15 if i == slot else None for i in range(8)])
        sim.step(0.05)
        assert sim.phase == phase and sim.cars[slot].throttle == 0


# ------------------------------------------------------------ the whole app on it

def config(tmp_path, eight=False):
    cfg = make_config(tmp_path)
    cfg.sim.firmware, cfg.sim.eight, cfg.sim.time_scale = "8402", eight, 2.0  # faster, the C table would expire between two frames
    return cfg


def rows(app):
    return [(d.name, d.enabled, d.driven_by) for d in app.cfg.drivers[6:]]


GHOSTS = [("Fantôme", False, "human"), ("Pace car", False, "human")]


def test_the_switch_changes_drivers_7_and_8_and_gives_them_back(tmp_path):
    async def main():
        app, client = await started(config(tmp_path))
        told = []
        app.subscribe(lambda msg: told.append(msg.get("name")))
        try:
            assert app.link_info["eight"] is False and app.link_info["bot_slots"] == 7
            await op(client, "drivers.update", drivers=[{"slot": 6, "name": "Fantôme"}])
            assert rows(app) == GHOSTS
            keys = set(json.loads((tmp_path / "settings.json").read_text()))
            await op(client, "drivers.update", drivers=[{"slot": 0, "driven_by": "bot"}])
            await op(client, "bot.take", slot=0, driver="manual")
            assert (await op(client, "cu.eight", on=True))["ok"]
            assert app.bots.slots[0].driver == "manual"                 # a person's car stays theirs
            assert app.link_info["eight"] is True and app.link_info["bot_slots"] == 8 and "connection" in told
            assert rows(app) == [("Driver 7", True, "human"), ("Driver 8", True, "human")]
            meta = await (await client.get("/api/meta")).json()
            assert [d["name"] for d in meta["drivers"][6:]] == ["Driver 7", "Driver 8"] and meta["roster"] == []
            r = await op(client, "drivers.update", drivers=[{"slot": 7, "name": "Zoé", "driven_by": "bot"}])
            assert (await op(client, "car.full_trigger", slot=7, throttle=9))["ok"]
            for bad in ({"slot": 3, "throttle": 9}, {"slot": 7, "throttle": 0}, {"slot": 7}):
                assert (await op(client, "car.full_trigger", **bad))["ok"] is False
            assert r["ok"] and app.bots.slots[7].driver == "profile" and [p["name"] for p in app.cfg.roster] == ["Zoé"]

            # what is saved: nothing a RaceLab from before the eight cars would refuse, nor lose
            saved = json.loads((tmp_path / "settings.json").read_text())
            assert [(d["name"], d["enabled"], d["driven_by"]) for d in saved["drivers"][6:]] == GHOSTS
            assert set(saved) == keys

            # not in the middle of a session
            await op(client, "race.setup", settings={"type": "practice"})
            await op(client, "race.start")
            r = await op(client, "cu.eight", on=False)
            assert r["ok"] is False and "session" in r["error"] and app.sim.cfg.eight
            await op(client, "race.stop")

            assert (await op(client, "cu.eight", on=False))["ok"]
            assert rows(app) == GHOSTS and app.link_info["bot_slots"] == 7 and app.bots.slots[7].driver is None
            assert (await op(client, "car.full_trigger", slot=7, throttle=9))["ok"] is False
            app.sim.throw_switch(True)                                  # by the CU's own menu
            assert await wait_until(lambda: rows(app)[1] == ("Zoé", True, "bot") and app.bots.slots[7].driver == "profile")
            await op(client, "cu.connect", transport="none")            # no CU
            assert rows(app) == GHOSTS and app.link_info["eight"] is None
            app.cfg.sim.firmware, app.cfg.sim.eight = "339", False      # another one
            await op(client, "cu.connect", transport="sim")
            assert await wait_until(lambda: app.link_info["state"] == "connected") and app.link_info["eight"] is None
            assert (await op(client, "cu.eight", on=True))["ok"] is False
        finally:
            await stopped(app, client)

        # RaceLab started again, the CU still in the mode: who drives them was kept
        cfg, kept = config(tmp_path, eight=True), load_config(None, data_dir=str(tmp_path))
        cfg.drivers, cfg.spare, cfg.full_trigger = kept.drivers, kept.spare, kept.full_trigger
        app, client = await started(cfg)
        try:
            assert await wait_until(lambda: app.bots.slots[7].driver == "profile")
            assert rows(app) == [("Driver 7", True, "human"), ("Zoé", True, "bot")]
            assert [b["full_trigger"] for b in app.snapshot()["bots"]] == [15] * 7 + [9]
        finally:
            await stopped(app, client)

    run(main())


def test_car_8_driven_by_hand_is_not_left_to_the_computer(tmp_path):
    async def main():
        app, client = await started(config(tmp_path, eight=True))
        try:
            assert await wait_until(lambda: app.link_info["eight"])
            await op(client, "drivers.update", drivers=[{"slot": s, "driven_by": "bot"} for s in (6, 7)])
            await op(client, "bot.take", slot=7, driver="manual")
            saved = json.loads((tmp_path / "eight-cars.json").read_text())["drivers"]
            assert [d["driven_by"] for d in saved] == ["bot", "human"]
        finally:
            await stopped(app, client)

    run(main())


def test_a_race_of_eight_on_the_virtual_cu(tmp_path):
    async def main():
        app, client = await started(config(tmp_path, eight=True))
        try:
            assert await wait_until(lambda: app.link_info["eight"])
            await op(client, "drivers.update", drivers=[{"slot": s, "driven_by": "bot"} for s in range(8)])
            for s in range(8):
                app.bots.set_profile(s, {"kind": "constant", "value": 7, "ramp_s": 0})
            await op(client, "race.setup", settings={"type": "practice"})  # no start lights: a driver left off is never timed
            await op(client, "race.start")
            assert await wait_until(lambda: len({lap["slot"] for lap in app.engine.laps()}) == 8, 20)
            assert app.sim.ignore_mask == 0
            await op(client, "estop")
            assert await wait_until(lambda: [app.sim.host_throttle(s) for s in range(8)] == [0] * 8)
            await op(client, "race.stop")
            # what the line saw of each is in the recorded session: the two shared lights, 8 us from one number to the next
            session = await (await client.get(f"/api/sessions/{app.recorder.list()[0]['id']}")).json()
            seen = [e["data"] for e in session["events"] if e["name"] == "cu_diag"]
            assert all(d["blinks"] >= 2 and d["cut"] is None for d in seen)
            light = [64, 128, 192, 256, 320, 312, 304, 296]             # (two cars at once: the last one told, its light or the other's)
            assert len({d["slot"] for d in seen if abs(d["middle_us"] - light[d["slot"]]) <= 2 and d["address"] == min(d["slot"], 4)}) >= 6
        finally:
            await stopped(app, client)

    run(main())


def test_a_number_is_given_to_the_car_that_has_none(tmp_path):
    async def main():
        app, client = await started(config(tmp_path, eight=True))

        def numbers():
            return [c.number for c in app.sim.cars[4:]]

        try:
            assert await wait_until(lambda: app.link_info["eight"])
            for bad in ({"number": 4}, {"number": 9}, {"number": "seven"}, {}, {"number": 7, "was": 3}):
                assert (await op(client, "car.number", **bad))["ok"] is False
            assert (await op(client, "car.number", number=5.0))["ok"]   # they all have one: nobody listens
            assert await wait_until(lambda: app.link.queue_length() == 0)
            await asyncio.sleep(0.1)
            app.sim.cars[7].number = None                               # just out of the workshop
            assert (await op(client, "car.number", number=8))["ok"]
            assert await wait_until(lambda: numbers() == [5, 6, 7, 8])
            app.sim.cars[6].number = None
            app.sim.cars[7].number = 7
            assert (await op(client, "car.number", number=8, was=7))["ok"]   # the forget word first: it takes it, and so
            assert await wait_until(lambda: numbers() == [5, 6, 8, 8])       # does the other one without: one car at a time
            await op(client, "race.setup", settings={"type": "practice"})
            await op(client, "race.start")
            assert "session" in (await op(client, "car.number", number=6))["error"]
            await op(client, "race.stop")
            await op(client, "cu.eight", on=False)
            assert "eight cars first" in (await op(client, "car.number", number=6))["error"]
        finally:
            await stopped(app, client)

    run(main())


def test_two_cars_given_the_same_number_are_told(tmp_path):
    async def main():
        app, client = await started(config(tmp_path, eight=True))
        try:
            assert await wait_until(lambda: app.link_info["eight"])
            await op(client, "drivers.update", drivers=[{"slot": 7, "driven_by": "bot"}])
            app.bots.set_profile(7, {"kind": "constant", "value": 7, "ramp_s": 0})
            app.sim.cars[6].number = 8                                  # car 7 was told "you are car 8" by mistake
            await op(client, "race.setup", settings={"type": "practice"})
            await op(client, "race.start")                              # both leave the hand on one trigger, 0.25 m apart
            app.sim.cars[6].s -= 3.0
            assert await wait_until(lambda: any(e.get("key") == "same_number" for e in app.log), 15)
            assert next(e for e in app.log if e.get("key") == "same_number")["params"]["car"] == 8
        finally:
            await stopped(app, client)

    run(main())


def test_a_page_that_closes_lets_go_of_car_8(tmp_path):
    async def main():
        app, client = await started(config(tmp_path, eight=True))
        try:
            assert await wait_until(lambda: app.link_info["eight"])
            await op(client, "drivers.update", drivers=[{"slot": 7, "driven_by": "bot"}])
            await op(client, "bot.take", slot=7, driver="manual")
            ws = await client.ws_connect("/ws")
            await ws.send_json({"id": 1, "op": "bot.throttle", "slot": 7, "value": 9})
            assert await wait_until(lambda: app.sim.host_throttle(7) == 9, 1.0)
            await ws.close()
            assert await wait_until(lambda: app.sim.host_throttle(7) == 0, 1.0)  # before the dead man's 1.5 s
        finally:
            await stopped(app, client)

    run(main())


def test_the_cu_s_levels_do_not_reach_the_flashed_cars(tmp_path):
    async def main():
        cfg = config(tmp_path, eight=True)
        cfg.car_settings = {"3": {"speed": 4}, "4": {"speed": 4}}       # car 5's: of the Carrera car that had this number
        app, client = await started(cfg)
        try:
            assert await wait_until(lambda: app.link_info["eight"])
            assert (await op(client, "car.program", slot=3, speed=5))["ok"]
            r = await op(client, "car.program", slot=4, speed=5)
            assert r["ok"] is False and "1..4" in r["error"]
            assert await wait_until(lambda: app.sim.cars[3].speed == 5) and app.sim.cars[4].speed == 15
            speeds = {c["slot"]: c["settings"]["speed"] for c in app.snapshot()["cars"]}
            assert speeds[3] == 5 and speeds[4] is None
        finally:
            await stopped(app, client)

    run(main())
