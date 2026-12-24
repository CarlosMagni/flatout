"""The CU's eight-car mode (8402 on, firmware/hw8/docs/eight-cars.md): cars 5 to 8 are ours, and 7 and 8 drivers like the
others."""

from __future__ import annotations

import pytest
from carreralib import protocol

from racelab.events import LinkState

from .test_bots import snap
from .test_car7 import managed, pair, slots_told
from .test_engine import Harness
from .test_link import FakeCU, make_link, wait_for  # noqa: F401  (make_link: the fixture)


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


def test_the_race_shows_no_tank_for_them():
    h = Harness(8)
    h.status(0, at=1.0, fuel=(9,) * 8, display=8)
    assert [h.car(i)["fuel"] for i in range(8)] == [9] * 6 + [None] * 2
    h.status(0, at=2.0, fuel=(9, 9, 9, 9, 0, 0, 0, 0), display=9)
    assert [h.car(i)["fuel"] for i in range(8)] == [9] * 4 + [None] * 4 and not h.named("fuel_low")
