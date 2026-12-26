"""The CU over the radio (racelab/radio/cu.py, cu/link.py transport "radio"): the CU link through a fake hub that
relays the `C,` lines to a scripted CU, with losses and delays (firmware/esp32/README.md, "The CU node")."""
import asyncio
import queue
import random
import threading
import time

import pytest
from carreralib import protocol
from carreralib.connection import ConnectionError as CUConnectionError
from carreralib.connection import TimeoutError as CUTimeoutError

from racelab.config import ConnectionConfig, SafetyConfig
from racelab.cu import link as link_mod
from racelab.cu.firmware import parse_hmf
from racelab.cu.link import CTL_REFUSALS, CULink
from racelab.cu.unit import RaceControlUnit
from racelab.events import CuDiag, FirmwareProgress, LinkState, LinkStats, StatusMsg, TimerMsg
from racelab.radio import Radio
from racelab.radio.cu import RadioConnection

from .test_firmware import hw8_image
from .test_link import FakeConnection, FakeCU
from .test_radio import FakeHub, FakeNode, wait_for


class CuNode(FakeNode):
    def __init__(self):
        super().__init__(nid=0)
        self.mac = "cc:68:c7:f8:64:c0"

    def info(self):
        return super().info().replace("imu-node", "cu-node")


class Bootloader:
    """firmware/hw8's, as hexline.c answers: a line is taken once, at its place; its repeat is refused ("E!"),
    the first line again starts over; the last one restarts the CU on the new firmware."""

    def __init__(self, lines: list[bytes], cu: FakeCU):
        self.lines, self.cu, self.n = lines, cu, 0
        self.active = False
        self.taken: list[int] = []  # the line numbers accepted, in order
        self.refused_at: int | None = None  # a line the flash refuses for good (a write error)

    def frame(self, buf: bytes) -> bytes | None:
        if buf[:2] == b"GB":
            self.active = True
            return b"G$"
        if not self.active:
            return None
        if buf[:1] != b"E":
            return b"#"
        line = buf[1:-1]
        if self.n < len(self.lines) and line == self.lines[self.n] and self.n != self.refused_at:
            self.taken.append(self.n)
            self.n += 1
        elif line == self.lines[0] and self.refused_at != 0:
            self.taken.append(0)
            self.n = 1
        else:
            return b"E!$"
        if self.n == len(self.lines):
            self.active, self.cu.version = False, b"8401"  # restarted on the new firmware
        return b"E$"


class CuHub(FakeHub):
    """The hub with the CU node behind it: a `C,` line is one frame for the CU, whose reply comes back in `C,`
    lines (the echoed letter in its own packet, as the real CU node sends it). `loss`: the share of requests,
    and of replies, that the radio drops (each way: 0.3 is half of the exchanges lost); `delay(reply)`: seconds before that reply goes back."""

    def __init__(self, cu: FakeCU, loss=0.0, seed=1):
        super().__init__(CuNode())
        self.cu, self.conn = cu, FakeConnection(cu)
        self.loss, self.rng = loss, random.Random(seed)
        self.boot: Bootloader | None = None
        self.delay = lambda reply: 0.0
        self.free_at = 0.0
        self.c_lines: list[bytes] = []  # every frame sent to the hub, lost or not
        self.gone = False
        self.replies: queue.Queue = queue.Queue()  # (when, lines): the replies on their way, in order
        threading.Thread(target=self._deliver, daemon=True).start()

    def read(self, n=1):
        if self.gone:
            raise OSError("device disconnected")
        return super().read(n)

    def write(self, data: bytes) -> None:
        if self.gone:
            raise OSError("device disconnected")
        if not data.startswith(b"C,"):
            return super().write(data)
        assert data.endswith(b"\n") and data.count(b"\n") == 1
        frame = bytes.fromhex(data[2:].decode())
        assert frame[:1] == b'"' and frame[-1:] == b"$" and len(frame) <= 240
        self.c_lines.append(frame[1:-1])
        if self.rng.random() < self.loss:
            return  # the request never reached the CU
        reply = self.answer(frame[1:-1])
        if reply is None or self.rng.random() < self.loss:
            return  # the CU is silent, or its reply was lost
        parts = [reply[:1], reply[1:]] if len(reply) > 1 else [reply]
        # in order, as on the CU's one serial line: a reply never overtakes the one before it (one thread delivers
        # them all: a Timer each let a delayed one fire after the next, the test of late replies was flaky)
        self.free_at = max(self.free_at + 0.002, time.monotonic() + self.delay(reply))
        self.replies.put((self.free_at, ["C," + p.hex() for p in parts]))

    def _deliver(self):
        while True:
            when, lines = self.replies.get()
            time.sleep(max(0.0, when - time.monotonic()))
            for line in lines:
                self.push(line)

    def answer(self, buf: bytes) -> bytes | None:
        if self.boot is not None and (self.boot.active or buf[:2] == b"GB"):
            return self.boot.frame(buf)
        self.conn.send(buf)
        try:
            reply = self.conn.recv()
        except CUTimeoutError:
            return None
        return reply + b"$" if reply else b"#"


def make_radio(tmp_path, hub) -> Radio:
    r = Radio(tmp_path)
    r.ser, r.port = hub, "/dev/fake-hub"
    r.start()
    assert wait_for(lambda: r.cu_node()["node"] is not None)  # the worker's first O,? lists node 0
    return r


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """make(cu, loss) -> (link, events, hub, radio): a CU link on the radio transport, connected."""
    monkeypatch.setattr(link_mod, "BOOTLOADER_WAIT_S", 0.05)
    monkeypatch.setattr(link_mod, "REBOOT_WAIT_S", 0.1)
    monkeypatch.setattr(link_mod, "RADIO_FWU_TIMEOUT_S", 0.05)
    made = []

    def make(cu, loss=0.0, bot_transport="auto", boot_lines=None):
        hub = CuHub(cu, loss)
        if boot_lines:
            hub.boot = Bootloader(boot_lines, cu)
        radio = make_radio(tmp_path, hub)
        events = []
        cfg = ConnectionConfig(radio_timeout=0.05, reconnect_delay=0.05, bot_transport=bot_transport)
        link = CULink(lambda: RadioConnection(radio, timeout=cfg.radio_timeout), transport="radio", device="ESP32",
                      conn_cfg=cfg, safety=SafetyConfig(heartbeat_ms=200, min_bot_interval_ms=40), emit=events.append)
        made.append((link, radio))
        link.start()
        assert wait_for(lambda: link.state == "connected")
        return link, events, hub, radio

    yield make
    for link, radio in made:
        link.stop()
        radio.stop()


def states(events):
    return [e.state for e in events if isinstance(e, LinkState)]


def test_a_request_is_one_c_line_and_the_reply_is_put_back_together(tmp_path):
    hub = CuHub(FakeCU(version=b"8400"))
    radio = make_radio(tmp_path, hub)
    try:
        conn = RadioConnection(radio, timeout=0.2)
        conn.send(b"0")
        assert hub.writes == [] or "C," not in "".join(hub.writes)  # C lines are not the worker's
        assert hub.c_lines == [b"0"]
        assert conn.recv() == b"08400<"  # came as "0" then "8400<$": two lines
        conn.send(b"?")
        assert conn.recv().startswith(b"?:")
        with pytest.raises(CUTimeoutError):
            conn.recv()
        hub.push("C," + b"?:00".hex())  # half a reply, its end lost
        with pytest.raises(CUTimeoutError):
            conn.recv()
        conn.send(b"0")
        assert conn.recv() == b"08400<"  # the half was dropped, not glued to this one
        with pytest.raises(ValueError):
            conn.send(b"E" + b"0" * 240)
        conn.close()
        assert radio.cu_rx is None and radio.cu_node()["online"]
        radio.ser = None
        with pytest.raises(CUConnectionError, match="hub"):
            RadioConnection(radio)
    finally:
        radio.ser = hub
        radio.stop()


def test_no_connection_until_the_hub_has_heard_the_cu_node(tmp_path):
    r = Radio(tmp_path)
    r.ser = FakeHub(FakeNode())  # not started: nothing listed
    with pytest.raises(CUConnectionError, match="not heard"):
        RadioConnection(r)


def test_polling_lives_with_half_of_the_exchanges_lost(rig):
    cu = FakeCU(bots=False, version=b"8400")
    link, events, hub, radio = rig(cu, loss=0.3)
    assert link.version == "8400" and link.bot_transport == "C"
    events.clear()
    time.sleep(1.5)
    assert states(events) == []  # never lost, never reconnected
    assert cu.opens == 0 and sum(isinstance(e, StatusMsg) for e in events) > 10
    stats = [e for e in events if isinstance(e, LinkStats)]
    assert stats and 20 < stats[-1].loss_pct < 80  # ~51 % of the exchanges (30 % each way), seen by the link
    c = link._count
    assert 0 <= c["sent"] - c["answered"] - c["timeouts"] <= 1 and c["timeouts"] > 5 and c["late"] == 0  # 1: in flight
    assert radio.cu_node()["online"]


@pytest.mark.parametrize("version, then", [(b"8400", b"C"), (b"5337", b"0")])
def test_a_reply_that_comes_late_is_not_taken_for_the_next_one(rig, version, then):
    cu = FakeCU(bots=False, version=version)
    link, events, hub, _ = rig(cu)
    seen = len(hub.c_lines)
    events.clear()
    late = []

    def delay(reply):  # the reply that carries the lap comes after the link gave up on it
        if reply[:1] == b"?" and reply[1:2] != b":" and not late:
            late.append(len(hub.c_lines))
            return 0.12
        return 0.0

    hub.delay = delay
    cu.timers.append((2, 12345, 1))
    assert wait_for(lambda: any(isinstance(e, TimerMsg) for e in events))
    timers = [e for e in events if isinstance(e, TimerMsg)]
    assert [(e.address, e.timestamp) for e in timers] == [(2, 12345)]  # kept, once
    assert late and late[0] > seen
    # after the silent poll, a request of another letter, which no late status can pass for: the C table when
    # the CU has one, else the version
    assert hub.c_lines[late[0]][:1] == then
    assert link._count["late"] >= 1 and link._count["timeouts"] >= 1  # counted (link_info: late, timeouts)
    time.sleep(0.3)
    assert states(events) == [] and link.state == "connected"
    polls = [e for e in events if isinstance(e, StatusMsg)]
    assert len(polls) > 3  # and the polling goes on, in step


def test_a_lone_dollar_is_the_tail_of_a_lost_reply_not_a_refusal(tmp_path):
    # the CU echoes a parameter command's letter at once and its `$` once executed: two radio packets. With the
    # first lost, or dropped at a timeout, the `$` came alone, read as a refusal, and turned the bots off (2026-12-20)
    hub = CuHub(FakeCU(version=b"8400"))
    radio = make_radio(tmp_path, hub)
    try:
        cu = RaceControlUnit(RadioConnection(radio, timeout=0.2), on_message=lambda m: None)
        hub.push("C," + b"$".hex())
        assert cu.poll_message() is not None  # the status, after the stray `$`
        assert cu.count["late"] == 1
    finally:
        radio.stop()


def test_a_c_reply_whose_echo_was_lost_does_not_turn_the_bots_off(rig):
    cu = FakeCU(bots=False, version=b"8400")
    link, events, hub, _ = rig(cu)
    push, lost = hub.push, []

    def lossy(line):  # the packet of one C reply's echoed letter lost: its `$` comes alone
        if line == "C," + b"C".hex() and not lost:
            lost.append(line)
            return
        push(line)

    events.clear()
    hub.push = lossy
    link.resume_bots()
    link.set_bot(1, 0)  # a bot held at 0: its table goes every 150 ms
    assert wait_for(lambda: lost)
    time.sleep(0.3)
    assert link.bots_supported and link.bot_transport == "C" and link.bot_applied()[1] == 0
    assert states(events) == []  # neither "C command rejected" nor a lost link


def test_a_refused_c_table_is_sent_again_only_refusals_in_a_row_turn_the_bots_off(rig, monkeypatch):
    refuse = [1]  # C tables still to refuse: the handshake's, once
    answer = CuHub.answer

    def refusing(self, buf):  # a late `#` meant for an earlier request reads the same, or a C the track's noise garbled
        if buf[:1] == b"C" and refuse[0]:
            refuse[0] -= 1
            return b"#"
        return answer(self, buf)

    monkeypatch.setattr(CuHub, "answer", refusing)
    cu = FakeCU(bots=False, version=b"8400")
    link, events, hub, _ = rig(cu)
    assert link.bots_supported and link.bot_transport == "C"  # the handshake's table, refused once, went again
    events.clear()
    link.resume_bots()
    link.set_bot(1, 0)
    refuse[0] = CTL_REFUSALS - 1  # in the run, as many as it takes short of "this CU refuses C"
    assert wait_for(lambda: not refuse[0])
    time.sleep(0.3)
    assert link.bots_supported and link.bot_applied()[1] == 0 and states(events) == []
    cu.ctl = False  # a CU that refuses every C table: off
    assert wait_for(lambda: link.bots_supported is False)
    assert link.bot_transport is None


def test_the_hub_unplugged_then_plugged_back(rig, monkeypatch):
    monkeypatch.setattr("racelab.radio.SCAN_S", 0.05)
    monkeypatch.setattr("racelab.radio.espressif_ports", lambda: [])
    cu = FakeCU(bots=False, version=b"8400")
    link, events, hub, radio = rig(cu)
    link.set_bot(0, 5)
    assert wait_for(lambda: link.bot_applied()[0] == 5)
    hub.gone = True
    assert wait_for(lambda: link.state == "lost")
    assert wait_for(lambda: radio.ser is None)
    assert any("hub" in (e.error or "") for e in events if isinstance(e, LinkState) and e.state == "lost")
    assert "reconnect" in link.holds  # the bot is held at 0 until the app takes it again
    hub.gone = False
    with radio.lock:
        radio.ser, radio.port = hub, "/dev/fake-hub"
    assert wait_for(lambda: link.state == "connected")
    assert link.version == "8400"


def test_the_cu_switched_off_is_a_lost_link_and_back_when_it_answers_again(rig):
    cu = FakeCU(bots=False, version=b"8400")
    link, events, hub, radio = rig(cu)
    hub.loss = 1.0  # nothing passes: the CU is off, or out of range
    t0 = time.monotonic()
    assert wait_for(lambda: link.state == "lost", 5)
    assert time.monotonic() - t0 > 1.0  # RADIO_LOST_S of silence, not three missed replies
    hub.loss = 0.0
    assert wait_for(lambda: link.state == "connected", 5)


def test_bots_go_through_the_plain_c_table(rig):
    cu = FakeCU(bots=False, version=b"8400")
    link, events, hub, _ = rig(cu, loss=0.3)
    assert link.bot_transport == "C" and not any(f[:1] in (b"E", b"F", b"G") for f in hub.c_lines)
    link.resume_bots()
    link.set_bot(1, 7)
    assert wait_for(lambda: link.bot_applied()[1] == 7)
    n = len(cu.ctl_frames())
    # the heartbeat keeps the table alive through the losses (the app's bot loop keeps asking, as it does)
    assert wait_for(lambda: link.set_bot(1, 7) or len(cu.ctl_frames()) >= n + 3, 3)
    assert cu.ctl_frames()[-1] == link_mod.RaceControlUnit.ctl_frame([None, 7, None, None, None, None])


def test_eight_cars_and_what_the_line_saw_of_them(rig):
    def about(slot):  # the CU's answer to `I`: this many blinks
        return protocol.pack("cc24YC", b"I", b"I", 0, 0, 0, slot, *[0] * 20)

    cu = FakeCU(bots=False, version=b"8402")
    cu.display = 9
    link, events, hub, _ = rig(cu)
    assert wait_for(lambda: link.bot_slots == 8)
    link.resume_bots()
    for slot in range(8):
        link.set_bot(slot, slot + 1)
    assert wait_for(lambda: cu.ctl_frames()[-1:] == [RaceControlUnit.ctl_frame([1, 2, 3, 4, 5, 6, 7, 8])])
    # cars 6, 7 and 8 cross. The answer about the first is lost, the one about the second comes when the link has given
    # up on it, the third car over the line by then: it must not be put down to that one
    answer = hub.answer
    hub.answer = lambda buf: None if (reply := answer(buf)) == about(5) + b"$" else reply
    hub.delay = lambda reply: 0.12 if reply == about(6) + b"$" else 0.0
    for n, slot in enumerate((5, 6, 7)):
        cu.diag = about(slot)
        cu.timers.append((slot, 1000 * slot, 1))
        assert wait_for(lambda: cu.frames.count(b"I") == n + 1)
    assert wait_for(lambda: any(isinstance(e, CuDiag) for e in events))
    time.sleep(0.2)
    assert [(e.data["slot"], e.data["blinks"]) for e in events if isinstance(e, CuDiag)] == [(7, 7)]
    assert [e.address for e in events if isinstance(e, TimerMsg)] == [5, 6, 7] and "lost" not in states(events)


def test_what_the_line_saw_of_a_car_whose_crossing_was_lost_is_not_put_down_to_another(rig):
    cu = FakeCU(bots=False, version=b"8402")
    link, events, hub, _ = rig(cu)
    answer = hub.answer

    def lossy(buf):  # the reply that tells car 7's crossing is lost: the CU will not tell it again
        reply = answer(buf)
        return None if reply and reply.startswith(b"?7") else reply

    hub.answer = lossy
    cu.timers += [(5, 5000, 1), (6, 5040, 1)]
    assert wait_for(lambda: [e.address for e in events if isinstance(e, TimerMsg)] == [5])
    time.sleep(0.3)
    assert not cu.timers and b"I" not in cu.frames  # the CU would speak of car 7


@pytest.mark.parametrize("loss", [0.0, 0.3])
def test_firmware_update_over_the_radio(rig, loss):
    lines = parse_hmf(hw8_image(60)).lines
    cu = FakeCU(bots=False, version=b"8400")
    link, events, hub, _ = rig(cu, loss=loss, boot_lines=lines)
    link.firmware_update(lines)
    assert wait_for(lambda: link.version == "8401" and link.state == "connected", 30)
    stages = [e.stage for e in events if isinstance(e, FirmwareProgress)]
    assert "failed" not in stages and stages[-1] == "reboot"
    assert hub.boot.taken == list(range(len(lines)))  # every line once, in order, whatever was lost
    assert all(len(f) <= 238 for f in hub.c_lines)


def test_a_line_the_cu_refuses_for_good_fails_the_update(rig):
    lines = parse_hmf(hw8_image(60)).lines
    cu = FakeCU(bots=False, version=b"8400")
    link, events, hub, _ = rig(cu, boot_lines=lines)
    hub.boot.refused_at = 20
    link.firmware_update(lines)
    assert wait_for(lambda: any(isinstance(e, FirmwareProgress) and e.stage == "failed" for e in events), 10)
    failed = next(e for e in events if isinstance(e, FirmwareProgress) and e.stage == "failed")
    assert "rejected" in failed.error and "line 22/" in failed.error  # one line later: the next one tells
    assert hub.boot.taken == list(range(20))


def test_recovery_over_the_radio_catches_the_bootloader(rig):
    lines = parse_hmf(hw8_image(60)).lines
    cu = FakeCU(bots=False, version=b"8400")
    link, events, hub, _ = rig(cu, loss=0.3, boot_lines=lines)
    hub.boot.active, hub.boot.n = True, 20  # an update cut at line 20: the CU waits in its bootloader, no version
    assert wait_for(lambda: link.state == "lost", 5)
    link.firmware_update(lines, recovery=True)
    assert wait_for(lambda: link.version == "8401" and link.state == "connected", 30)
    # from line 1 again, whole (a first line whose reply was lost goes again, and the bootloader starts over)
    assert hub.boot.taken[-len(lines):] == list(range(len(lines)))


def test_racelab_connects_by_radio_and_shows_the_cu_node(tmp_path):
    from racelab.__main__ import build_config, parse_args
    from racelab.app import RaceLabApp

    from .test_api import make_config, op, started, stopped

    assert build_config(parse_args(["--radio", "--data-dir", str(tmp_path / "cli")])).connection.transport == "radio"

    async def go():
        cfg = make_config(tmp_path)
        cfg.connection.radio_timeout, cfg.connection.reconnect_delay = 0.1, 0.1
        hub = CuHub(FakeCU(bots=False, version=b"8400"))
        real_init = RaceLabApp.__init__

        def init(self, cfg):  # the hub found before the radio thread starts
            real_init(self, cfg)
            self.radio.ser, self.radio.port = hub, "/dev/fake-hub"

        RaceLabApp.__init__ = init
        try:
            app, client = await started(cfg)
        finally:
            RaceLabApp.__init__ = real_init
        try:
            assert not (await op(client, "cu.connect", transport="wifi"))["ok"]
            r = await op(client, "cu.connect", transport="radio")
            assert r["ok"] and r["result"]["transport"] == "radio" and r["result"]["radio"]["hub"] == "/dev/fake-hub"
            for _ in range(200):
                if app.link_info["state"] == "connected":
                    break
                await asyncio.sleep(0.05)
            link = app.snapshot()["link"]
            assert link["state"] == "connected" and link["version"] == "8400" and link["bot_transport"] == "C"
            assert link["radio"]["online"] and link["radio"]["node"] == "cc:68:c7:f8:64:c0" and link["radio"]["seen_s"] < 3
            assert app.cfg.connection_choice["transport"] == "radio"  # remembered, like any CU choice
            await asyncio.sleep(1.2)
            link = app.snapshot()["link"]  # the counters the range test reads
            assert link["loss_pct"] == 0 and link["timeouts"] == 0 and link["late"] == 0
            assert link["sent"] == link["answered"] > 10 and 0 < link["rtt_p50_ms"] <= link["rtt_p95_ms"]
        finally:
            await stopped(app, client)

    asyncio.run(asyncio.wait_for(go(), 30))
