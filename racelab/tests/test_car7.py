"""Car 7 (slot 6, rail address 6): driven like the six others when the CU answers 8401 or more, the ghost otherwise."""

from __future__ import annotations

import json

import pytest
from carreralib import ControlUnit, protocol

from racelab.bots.manager import BotManager
from racelab.config import SafetyConfig, load_config
from racelab.cu.unit import RaceControlUnit
from racelab.events import LinkState

from .test_api import make_config, op, run, started, stopped, wait_until
from .test_bots import Clock, FakeLink, snap
from .test_link import FakeCU, make_link, wait_for  # noqa: F401  (make_link: the fixture)
from .test_sim import make_cu, make_sim
from .test_sim import run as advance


def slots_told(events) -> int:
    """What the link last said of how many slots the CU drives."""
    return next(e.bot_slots for e in reversed(events) if isinstance(e, LinkState))


def pair(frame: bytes, slot: int = 6) -> bytes:
    """The slot's two characters in a C frame (car 7's place holds the checksum alone in a frame of six)."""
    return frame[1 + 2 * slot:3 + 2 * slot]


# ------------------------------------------------------------ on the wire

def test_a_cu_from_8401_on_gets_a_seventh_value(make_link):  # noqa: F811
    cu = FakeCU(bots=False, version=b"8401")
    link, events = make_link(cu, bot_transport="auto")
    assert link.bot_slots == 7 and wait_for(lambda: slots_told(events) == 7)
    link.set_bot(6, 9)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1]) == b"90")
    assert cu.ctl_frames()[-1][1:13] == b"0" * 12                       # the others stay on their controllers
    assert link.bot_targets()[6] == 9 and wait_for(lambda: link.bot_applied()[6] == 9)
    link.lane(6)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1]) == b"91")
    assert wait_for(lambda: pair(cu.ctl_frames()[-1]) == b"90")         # the button is released again
    n = len(cu.ctl_frames())
    assert wait_for(lambda: len(cu.ctl_frames()) >= n + 2, 1.0)         # repeated before the CU's 750 ms
    link.set_bot(6, None)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1]) == b"00")


def test_stop_and_a_lost_link_cover_car_7(make_link):  # noqa: F811
    cu = FakeCU(bots=False, version=b"8401")
    link, _ = make_link(cu, bot_transport="auto")
    link.set_bot(6, 12)
    link.set_bot(1, 8)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1]) == b"<0")
    link.estop()
    assert wait_for(lambda: pair(cu.ctl_frames()[-1]) == b"P0" and pair(cu.ctl_frames()[-1], 1) == b"P0")
    link.set_bot(6, 12)
    assert link.bot_targets()[6] == 0
    link.clear_estop()
    link.set_bot(6, 12)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1]) == b"<0")
    cu.broken = True
    assert wait_for(lambda: link.state != "connected")
    n = len(cu.ctl_frames())
    cu.broken = False
    assert wait_for(lambda: link.state == "connected" and len(cu.ctl_frames()) > n)
    assert {pair(f) for f in cu.ctl_frames()[n:]} == {b"P0"}            # held until the app takes it again


@pytest.mark.parametrize("version", [b"5339", b"8400"])
def test_no_other_cu_ever_gets_seven_values(make_link, version):  # noqa: F811
    cu = FakeCU(bots=False, version=version)
    link, _ = make_link(cu, bot_transport="auto")
    assert link.bot_slots == 6 and len(link.bot_targets()) == 6
    for call in (lambda: link.set_bot(6, 5), lambda: link.lane(6)):
        with pytest.raises(ValueError):
            call()
    link.set_bot(5, 7)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1], 5) == b"70")
    link.estop()
    assert wait_for(lambda: pair(cu.ctl_frames()[-1], 5) == b"P0")
    assert {len(f) for f in cu.ctl_frames()} == {14}
    unit = RaceControlUnit(cu.connect(), on_message=lambda m: None)
    for stream in (False, True):
        with pytest.raises(ValueError, match="8401"):                   # whoever asks for it
            unit.setctl([None] * 6 + [9], stream=stream)


def test_the_bluetooth_module_carries_it_in_the_place_of_the_pad(make_link):  # noqa: F811
    cu = FakeCU(bots="drop", ctl="drop", version=b"8401", ble_module=True)
    link, _ = make_link(cu, bot_transport="auto", link_transport="ble")
    assert link.bot_transport == "E" and link.bot_slots == 7
    link.set_bot(6, 7)
    assert wait_for(lambda: cu.lines and cu.lines[-1] == b"A0000007")
    assert {len(line) for line in cu.lines} == {8}
    assert RaceControlUnit.stream_frame([7] + [None] * 5) == b"A7000000"   # six values: the frame of before


def test_a_cu_that_loses_it_leaves_car_7_undriven(make_link):  # noqa: F811
    cu = FakeCU(bots=False, version=b"8401")
    link, events = make_link(cu, bot_transport="auto")
    link.set_bot(6, 9)
    link.set_bot(0, 5)
    assert wait_for(lambda: pair(cu.ctl_frames()[-1]) == b"90")
    cu.broken = True                                                    # flashed back to 8400 meanwhile
    assert wait_for(lambda: link.state != "connected")
    cu.version, cu.broken, n = b"8400", False, len(cu.ctl_frames())
    assert wait_for(lambda: link.state == "connected" and len(cu.ctl_frames()) > n)
    assert wait_for(lambda: slots_told(events) == 6)
    assert {len(f) for f in cu.ctl_frames()[n:]} == {14} and link.bot_targets() == [0] + [None] * 5
    cu2 = FakeCU(bots=False, version=b"8401")                           # the C table refused: no car 7 either
    link2, events2 = make_link(cu2, bot_transport="auto")
    cu2.ctl = False
    link2.set_bot(6, 9)
    assert wait_for(lambda: link2.bot_transport is None)
    assert wait_for(lambda: slots_told(events2) == 6)


# ------------------------------------------------------------ the bot manager

def managed(slots: int):
    link, clock = FakeLink(), Clock()
    bots = BotManager(link, SafetyConfig(), clock=clock)
    bots.load_profiles({"6": {"kind": "constant", "value": 8, "ramp_s": 0}})         # read before any CU is known
    bots.on_link(LinkState("connected", "sim", bots_supported=True, bot_slots=slots))
    return bots, link, clock


def test_the_manager_follows_the_cu():
    bots, link, _ = managed(6)
    with pytest.raises(ValueError, match=r"0\.\.5"):
        bots.take(6, "manual")
    assert [b["slot"] for b in bots.snapshot()] == list(range(6)) and link.sent == {}
    bots, link, _ = managed(7)
    bots.take(6, "manual")
    bots.set_manual(6, 9)
    bots.lane(6)
    bots.tick(snap("idle"))
    assert link.sent == {6: 9} and link.lanes == [6] and [b["slot"] for b in bots.snapshot()] == list(range(7))
    bots.estop()
    bots.tick(snap("idle"))
    assert link.estopped and link.sent[6] == 0
    bots.on_link(LinkState("connected", "sim", bots_supported=True))    # another CU: the ghost again
    bots.tick(snap("idle"))
    assert bots.slots[6].driver is None and link.sent == {6: 0} and len(bots.snapshot()) == 6


def test_car_7_has_no_tank_and_no_human():
    bots, link, _ = managed(7)
    bots.take(6, "profile")
    state = snap(cars=[{"slot": 6, "fuel": 0}, {"slot": 5, "fuel": 0}])
    state["cu"]["fuel_mode"] = True
    bots.take(5, "profile")
    bots.tick(state)
    empty = {b["slot"]: b["fuel_empty"] for b in bots.snapshot()}
    assert empty[5] is True and empty[6] is False and link.sent[6] == 8   # the CU says 0 for address 6, always
    kept = []
    bots._keep_held = kept.append
    bots.release(6)
    bots.release(5)
    for slot in (5, 6):
        bots.on_engine_event("lap", {"slot": slot, "lap": 1, "ms": 9000})
    assert kept == [5]                                                  # a ghost's laps teach nothing about its car


# ------------------------------------------------------------ the virtual CU, and the whole app on it

def test_the_virtual_8401():
    sim = make_sim(firmware="8401", pit_lane=True)
    cu = make_cu(sim)
    assert cu.version() == "8401" and cu.setbot(0, 5) == b""             # no bot module on it
    assert cu.poll().fuel == (15,) * 6 + (0, 0)
    assert cu.setctl([None] * 6 + [8], lanes=[6]) == b"C"
    assert sim.host_throttle(6) == 8
    assert max(s["cars"][6]["v"] for s in advance(sim, 0.7)) > 0.5 and sim.cars[6].armed
    for _ in advance(sim, 0.2):                                         # 750 ms without a frame: throttle 0
        pass
    assert sim.host_throttle(6) is None and sim.cars[6].throttle == 0
    cu.setctl([None] * 6 + [8])
    cu.setctl([3] + [None] * 5)                                         # six values hand it back
    assert sim.host_throttle(6) is None and sim.host_throttle(0) == 3
    frame = ControlUnit.ctl_frame([None] * 6 + [8])
    cu.request(frame[:-1] + bytes([frame[-1] ^ 1]))                     # a wrong checksum: car 7 is not driven
    assert sim.host_throttle(6) is None
    for button in (2, 2):
        cu.press(button)
    phases = set()
    for _ in range(14):                                                 # its trigger held during the lights: no false start
        cu.setctl([None] * 6 + [15])
        for s in advance(sim, 0.5):
            phases.add(s["phase"])
            assert s["phase"] in (0, 7) or s["cars"][6]["throttle"] == 0
    assert 7 in phases and 8 not in phases and sim.cars[6].throttle == 15


def test_the_other_virtual_cus_have_six_cars():
    for firmware, version in (("339", "5339"), ("337", "5337"), ("8400", "8400")):
        sim = make_sim(firmware=firmware)
        assert make_cu(sim).version() == version and len(sim.cars) == 6
        sim._handle(ControlUnit.ctl_frame([None] * 6 + [8]))            # a seventh value is not read
        assert sim.host_throttle(5) is None


def test_car_7_is_driven_from_the_app(tmp_path):
    async def main():
        cfg = make_config(tmp_path)
        cfg.sim.firmware, cfg.sim.time_scale = "8401", 2.0  # faster, the C table would expire between two frames
        app, client = await started(cfg)
        try:
            state = await (await client.get("/api/state")).json()
            assert state["link"]["bot_slots"] == 7 and state["driven_by"][6] == "human" and len(state["bots"]) == 7
            r = await op(client, "bot.take", slot=6, driver="manual")
            assert r["ok"] is False and r["code"] == "slot_human"
            assert (await op(client, "drivers.update", drivers=[{"slot": 6, "enabled": True, "driven_by": "bot"}]))["ok"]
            assert (await op(client, "bot.take", slot=6, driver="manual"))["ok"]
            for _ in range(12):
                await op(client, "bot.throttle", slot=6, value=9)       # as the fader does: again before the dead man
                assert await wait_until(lambda: app.sim.host_throttle(6) == 9, 1.0)
                if await wait_until(lambda: any(f["slot"] == 6 and f["laps"] for f in app.engine.snapshot()["free"]), 1.0):
                    break
            else:
                raise AssertionError("car 7 made no lap")
            await op(client, "bot.lane", slot=6)
            assert await wait_until(lambda: app.sim.ctl_table[6] & 0x10)
            await op(client, "estop")
            assert await wait_until(lambda: app.sim.host_throttle(6) == 0)
            await op(client, "estop.clear")
            # a RaceLab from before car 7 refuses the whole settings file for a bot on slot 6: never written
            saved = json.loads((tmp_path / "settings.json").read_text())["drivers"][6]
            assert saved["driven_by"] == "human" and saved["enabled"] is True
            load_config(None, data_dir=str(tmp_path))
            # another CU: the ghost again, whatever was chosen, and its row can still be edited
            app.cfg.sim.firmware = "339"
            assert (await op(client, "cu.connect", transport="sim"))["ok"]
            assert await wait_until(lambda: app.link_info["state"] == "connected")
            state = await (await client.get("/api/state")).json()
            assert state["link"]["bot_slots"] == 6 and state["driven_by"][6] == "human" and len(state["bots"]) == 6
            assert (await op(client, "drivers.update", drivers=[{"slot": 6, "name": "Fantôme"}]))["ok"]
            r = await op(client, "drivers.update", drivers=[{"slot": 6, "driven_by": "bot"}])
            assert r["ok"] is False and "1..6" in r["error"]
        finally:
            await stopped(app, client)

    run(main())
