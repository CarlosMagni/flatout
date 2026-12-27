"""CU link: firmware probe, bot throttle, heartbeat, E-STOP, reconnection, shutdown."""

from __future__ import annotations

import threading
import time

import pytest
from carreralib import protocol
from carreralib.connection import Connection, ConnectionError

from racelab.config import ConnectionConfig, SafetyConfig
from racelab.cu.link import CULink
from racelab.cu.unit import RaceControlUnit, parse_message
from racelab.events import BotSent, LinkState, StatusMsg, TimerMsg


class FakeCU:
    """Minimal CU shared between connections (the firmware state survives outages)."""

    def __init__(self, bots=True, version=b"5339", ctl=True, g_misses=0, ble_module=False):
        self.bots = bots
        # the Carrera BLE module (bench 2026-12-14): drops B and C, needs a bare G before any F
        # (else it hangs), stacks F blocks and hands them to the CU as one E line
        self.ble_module = ble_module
        self.stream_open = False
        self.stream: bytes = b""
        self.lines: list[bytes] = []  # E lines the CU received through the module
        self.g_misses = g_misses  # `GB` frames lost before one is answered (hw8 recovery)
        self.version = version
        self.ctl = ctl  # the CU (and its adapter) accepts the C table
        self.frames: list[bytes] = []
        self.times: list[float] = []  # when each frame arrived (monotonic), parallel to `frames`
        self.timers: list[tuple[int, int, int]] = []
        self.lock = threading.Lock()
        self.broken = False
        self.silent = False  # out of reach, and nobody knows yet: what is sent is lost, no reply comes
        self.opens = 0

    def connect(self):
        if self.broken:
            raise ConnectionError("no link")
        self.opens += 1
        return FakeConnection(self)

    def bot_frames(self):
        with self.lock:
            return [f for f in self.frames if f[:1] == b"B"]

    def ctl_frames(self):
        with self.lock:
            return [f for f in self.frames if f[:1] == b"C"]

    def ctl_timed(self):
        with self.lock:
            return [(t, f) for t, f in zip(self.times, self.frames) if f[:1] == b"C"]


class FakeConnection(Connection):
    def __init__(self, cu: FakeCU):
        self.cu = cu
        self.reply: bytes | None = None
        self.dead = False

    def send(self, buf, offset=0, size=None):
        if self.dead or self.cu.broken:
            self.dead = True
            raise ConnectionError("link cut")
        buf = bytes(buf)
        if self.cu.silent:
            self.reply = None
            return time.sleep(0.001)
        with self.cu.lock:
            self.cu.frames.append(buf)
            self.cu.times.append(time.monotonic())
        letter = buf[:1]
        if self.cu.ble_module and letter in (b"B", b"C"):
            self.reply = None            # dropped by the module, without a word
        elif self.cu.ble_module and letter == b"G":
            self.cu.stream_open = True
            self.reply = b"G"
        elif self.cu.ble_module and letter == b"F":
            if not self.cu.stream_open:
                self.cu.broken = True    # the module hangs until a power cycle
                raise ConnectionError("module hung")
            self.cu.stream += buf[2:2 + buf[1]]
            self.reply = b"F"
        elif self.cu.ble_module and letter == b"E":
            with self.cu.lock:
                self.cu.lines.append(self.cu.stream)
            self.cu.stream = b""
            self.reply = b"E"
        elif letter == b"0":
            self.reply = protocol.pack("c4sC", b"0", self.cu.version)
        elif letter == b"?":
            if self.cu.timers:
                adr, ts, sector = self.cu.timers.pop(0)
                self.reply = protocol.pack("cYIYC", b"?", adr + 1, ts, sector)
            else:
                self.reply = protocol.pack("cc8YYYBYC", b"?", b":", *[9] * 8, 0, 5, 0, 6)
        elif letter == b"B":
            self.reply = None if self.cu.bots == "drop" else b"B" if self.cu.bots else b""
        elif letter == b"C":
            self.reply = None if self.cu.ctl == "drop" else b"C" if self.cu.ctl else b""
        elif letter == b"G" and self.cu.g_misses > 0:
            self.cu.g_misses -= 1        # a hung application: silence
        else:
            self.reply = letter
        time.sleep(0.001)

    def recv(self, maxlength=None):
        if self.dead or self.cu.broken:
            self.dead = True
            raise ConnectionError("link cut")
        reply, self.reply = self.reply, None
        if reply is None:
            from carreralib.connection import TimeoutError

            raise TimeoutError("nothing")
        return reply

    def close(self):
        self.dead = True


def wait_for(cond, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def make_link():
    links = []

    def make(cu, bot_transport="B", link_transport="sim", bot_source="auto", **safety):
        """bot_transport "B" by default: most tests here check the bot module's protocol."""
        events = []
        s = SafetyConfig(**{"heartbeat_ms": 200, "min_bot_interval_ms": 40, **safety})
        link = CULink(cu.connect, transport=link_transport, device=None,
                      conn_cfg=ConnectionConfig(timeout=0.2, reconnect_delay=0.05,
                                                bot_transport=bot_transport, bot_source=bot_source),
                      safety=s, emit=events.append)
        link.start()
        links.append(link)
        assert wait_for(lambda: link.state == "connected")
        return link, events

    yield make
    for link in links:
        link.stop()


def test_parse_messages():
    status = parse_message(protocol.pack("cc8YYYBYC", b"?", b":", 1, 2, 3, 4, 5, 6, 7, 8, 3, 5, 0x81, 6))
    assert status.fuel == (1, 2, 3, 4, 5, 6, 7, 8)
    assert status.start == 3 and status.pit[0] and status.pit[7] and not status.pit[1]
    timer = parse_message(protocol.pack("cYIYC", b"?", 3, 226287, 1))
    assert (timer.address, timer.timestamp, timer.sector) == (2, 226287, 1)
    assert parse_message(b"?B") is None
    assert parse_message(b"J") is None


def test_request_routes_spontaneous_messages():
    """A timing message received while waiting for an echo is not lost."""

    class Conn(Connection):
        def __init__(self):
            self.out = [protocol.pack("cYIYC", b"?", 1, 5000, 1), b"T"]

        def send(self, buf, offset=0, size=None):
            pass

        def recv(self, maxlength=None):
            return self.out.pop(0)

    got = []
    cu = RaceControlUnit(Conn(), on_message=got.append)
    assert cu.press(2) == b"T"
    assert got and got[0].timestamp == 5000


def test_forbidden_letters_never_sent():
    cu = RaceControlUnit(FakeConnection(FakeCU()), on_message=lambda m: None)
    for frame in (b"GB", b"E00", b"C1", b"F0"):
        with pytest.raises(ValueError):
            cu.request(frame)


def test_connect_probe_and_release_all(make_link):
    cu = FakeCU()
    link, events = make_link(cu)
    states = [e for e in events if isinstance(e, LinkState)]
    assert states[-1].bots_supported is True and states[-1].version == "5339"
    # B0A probe then reset of the 6 slots, before any poll
    assert cu.bot_frames()[:7] == [b"B0A"] + [b"B%dA" % s for s in range(6)]
    assert wait_for(lambda: any(isinstance(e, StatusMsg) for e in events))


def test_stock_firmware_sends_no_bot_commands(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu)
    assert link.bots_supported is False
    link.set_bot(0, 7)
    time.sleep(0.15)
    assert cu.bot_frames() == [b"B0A"]  # the probe only


def test_throttle_coalescing_and_heartbeat(make_link):
    cu = FakeCU()
    link, _ = make_link(cu)
    base = len(cu.bot_frames())
    for v in range(1, 11):
        link.set_bot(2, v)
        time.sleep(0.004)
    assert wait_for(lambda: cu.bot_frames()[-1:] == [b"B2:"])
    burst = cu.bot_frames()[base:]
    assert len(burst) < 6, burst  # coalesced (≤ 1 send / 40 ms)
    n = len(cu.bot_frames())
    time.sleep(0.45)
    beats = cu.bot_frames()[n:]
    assert beats and set(beats) == {b"B2:"}  # heartbeat 200 ms


def test_lane_one_shot_only_for_bots(make_link):
    cu = FakeCU()
    link, _ = make_link(cu)
    link.lane(4)  # human slot: ignored
    link.set_bot(1, 5)
    link.lane(1)
    assert wait_for(lambda: b"B1L" in cu.bot_frames())
    time.sleep(0.1)
    assert cu.bot_frames().count(b"B1L") == 1
    assert b"B4L" not in cu.bot_frames()


def test_estop_zeroes_first_and_holds(make_link):
    cu = FakeCU()
    link, _ = make_link(cu)
    link.set_bot(0, 9)
    link.set_bot(3, 12)
    assert wait_for(lambda: b"B3<" in cu.bot_frames())
    n = len(cu.frames)
    link.estop()
    assert wait_for(lambda: b"B30" in cu.frames[n:] and b"B00" in cu.frames[n:])
    # at most the poll already in progress goes out before the throttle 0 frames
    after = cu.frames[n:]
    assert after[: after.index(b"B00")].count(b"?") <= 1
    link.set_bot(3, 12)  # refused while the E-STOP is engaged
    time.sleep(0.1)
    assert link.bot_targets()[3] == 0
    link.clear_estop()
    link.set_bot(3, 6)
    assert wait_for(lambda: cu.bot_frames()[-1] == b"B36")


def test_reconnect_forces_zero_then_holds_until_resume(make_link):
    cu = FakeCU()
    link, events = make_link(cu)
    link.set_bot(2, 11)
    assert wait_for(lambda: b"B2;" in cu.bot_frames())
    cu.broken = True
    assert wait_for(lambda: link.state == "lost")
    link.set_bot(2, 11)  # the app insists during the outage
    n = len(cu.frames)
    cu.broken = False
    assert wait_for(lambda: link.state == "connected")
    after = [f for f in cu.frames[n:] if f[:1] == b"B"]
    assert after[:2] == [b"B0A", b"B20"]  # probe then throttle 0 before any resume
    assert cu.opens == 2
    assert "reconnect" in link.holds
    time.sleep(0.1)
    assert b"B2;" not in cu.frames[n:]
    link.resume_bots()
    link.set_bot(2, 8)
    assert wait_for(lambda: cu.bot_frames()[-1] == b"B28")


def test_a_button_is_pressed_now_or_never(make_link):
    """A cut takes up to 3 s to be noticed. What was pressed meanwhile was kept, and went out by itself once the link was
    back: a START that nobody expected any more, a second CODE (a car that drives by itself)."""
    cu = FakeCU()
    link, events = make_link(cu)
    told = []

    def press(button):
        link.press(button, lambda result, error: told.append((button, error is None)))

    press(8)
    assert wait_for(lambda: told == [(8, True)])  # told once the CU has it
    cu.silent = True
    for _ in range(9):  # more than the misses that make a loss: some are still waiting then
        press(1)
    assert wait_for(lambda: link.state != "connected")
    cu.broken = True  # nor is it found any more
    assert wait_for(lambda: any(isinstance(e, LinkState) and e.error == "no link" for e in events))
    press(8)
    link.press(2)  # the race engine asks for no answer
    assert wait_for(lambda: len(told) == 11) and not any(ok for _, ok in told[1:])
    n = len(cu.frames)
    cu.silent = cu.broken = False
    assert wait_for(lambda: link.state == "connected")
    time.sleep(0.1)
    assert [f for f in cu.frames[n:] if f[:1] == b"T"] == []


def test_stop_zeroes_and_releases(make_link):
    cu = FakeCU()
    link, _ = make_link(cu)
    link.set_bot(5, 7)
    assert wait_for(lambda: b"B57" in cu.bot_frames())
    link.stop()
    tail = cu.bot_frames()[-2:]
    assert tail == [b"B50", b"B5A"]
    assert link.unsafe_slots() == []


def test_timer_events_reach_app(make_link):
    cu = FakeCU()
    cu.timers.append((1, 123456, 1))
    link, events = make_link(cu)
    assert wait_for(lambda: any(isinstance(e, TimerMsg) for e in events))
    t = next(e for e in events if isinstance(e, TimerMsg))
    assert (t.address, t.timestamp, t.sector) == (1, 123456, 1)


def test_commands_queue(make_link):
    cu = FakeCU()
    link, _ = make_link(cu)
    link.press(2)
    link.setpos(3, 1)
    link.setlap(12)
    assert wait_for(lambda: any(f[:1] == b"T" for f in cu.frames))
    assert wait_for(lambda: sum(f[:1] == b"J" for f in cu.frames) >= 3)
    with pytest.raises(ValueError):
        link.send_raw(b"GB")
    with pytest.raises(ValueError):
        link.send_raw(b"B07")


# ------------------------------------------------------------ stock C table (no custom firmware)

def ctl_values(frame: bytes):
    """Decode a C frame into (throttles, lanes) like the stock firmware: 0 = controller drives."""
    vals, lanes = [], set()
    for i in range(6):
        t, lane = frame[1 + 2 * i], frame[2 + 2 * i]
        v = ((t - 0x30) & 0xFF) | (0x10 if lane == ord("1") else 0)
        vals.append(None if v == 0 else v & 0x0F)
        if v & 0x10:
            lanes.add(i)
    return vals, lanes


def test_auto_transport_uses_the_stock_c_table_on_v339(make_link):
    cu = FakeCU(bots=False)                       # stock firmware: no B module
    link, events = make_link(cu, bot_transport="auto")
    assert link.bot_transport == "C" and link.bots_supported is True and link.bot_module is False
    state = [e for e in events if isinstance(e, LinkState)][-1]
    assert state.bot_transport == "C" and state.bots_supported
    link.set_bot(2, 9)
    assert wait_for(lambda: cu.ctl_frames() and ctl_values(cu.ctl_frames()[-1])[0][2] == 9)
    vals, _ = ctl_values(cu.ctl_frames()[-1])
    assert vals == [None, None, 9, None, None, None]   # the other slots stay on their controllers
    assert not cu.bot_frames() or all(f == b"B0A" for f in cu.bot_frames())


def test_c_table_heartbeat_hold_lane_release(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto")
    link.set_bot(0, 7)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][0] == 7)
    n = len(cu.ctl_frames())
    time.sleep(0.75)                              # nothing changes: frames keep coming (< 0.75 s expiry)
    assert len(cu.ctl_frames()) - n >= 2
    link.lane(0)
    assert wait_for(lambda: 0 in ctl_values(cu.ctl_frames()[-1])[1])
    assert wait_for(lambda: 0 not in ctl_values(cu.ctl_frames()[-1])[1], timeout=1.0)  # button released
    link.set_bot(0, 0)                            # host-held stop: P, not "00"
    assert wait_for(lambda: cu.ctl_frames()[-1][1:3] == b"P0")
    link.set_bot(0, None)                         # handed back
    assert wait_for(lambda: cu.ctl_frames()[-1][1:13] == b"0" * 12)
    n = len(cu.ctl_frames())
    time.sleep(0.5)
    assert len(cu.ctl_frames()) == n              # no host value: no more frames


def test_c_table_estop_holds_every_bot(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto")
    link.set_bot(1, 12)
    link.set_bot(3, 5)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][1] == 12)
    link.estop()
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0] == [None, 0, None, 0, None, None])


def test_auto_transport_without_c(make_link):
    """C exists from V338 on; older CUs (V336/V337) fall back to the B module, or no bots."""
    link, _ = make_link(FakeCU(bots=True, version=b"5337"), bot_transport="auto")
    assert link.bot_transport == "B"
    link2, _ = make_link(FakeCU(bots=False, version=b"5337"), bot_transport="auto")
    assert link2.bot_transport is None and link2.bots_supported is False


def test_auto_transport_uses_c_on_v338(make_link):
    link, _ = make_link(FakeCU(bots=False, version=b"5338"), bot_transport="auto")
    assert link.bot_transport == "C" and link.bots_supported is True


def test_auto_transport_uses_c_on_the_hw8_custom_firmware(make_link):
    """firmware/hw8 answers 8400+ and implements the C table; the stock hw8 (8339) stays without bots."""
    link, _ = make_link(FakeCU(bots=False, version=b"8400"), bot_transport="auto")
    assert link.bot_transport == "C" and link.bots_supported is True
    link2, _ = make_link(FakeCU(bots=False, version=b"8339"), bot_transport="auto")
    assert link2.bot_transport is None


def test_hw8_recovery_repeats_gb_until_the_bootloader_answers(make_link):
    """A hung firmware/hw8 application never answers: GB is repeated until the bootloader, listening
    after the power cycle, does; only then the lines go out. A hardware 5 recovery sends no GB."""
    from racelab.cu.firmware import parse_hmf

    from .test_firmware import hw8_image

    lines = parse_hmf(hw8_image()).lines
    cu = FakeCU(g_misses=3)
    link, _ = make_link(cu)
    link.firmware_update(lines, recovery=True)
    assert wait_for(lambda: sum(f[:1] == b"E" for f in cu.frames) == len(lines), timeout=10)
    with cu.lock:
        frames = list(cu.frames)
    gb = [i for i, f in enumerate(frames) if f[:2] == b"GB"]
    first_e = next(i for i, f in enumerate(frames) if f[:1] == b"E")
    assert len(gb) == 4 and gb[-1] < first_e


def test_hw8_bots_through_the_ble_module(make_link):
    # firmware/hw8 on the Carrera BLE module: the table goes as G once, then F "A..." + E per frame
    cu = FakeCU(bots="drop", ctl="drop", version=b"8400", ble_module=True)
    link, _ = make_link(cu, bot_transport="auto", link_transport="ble")
    assert link.bot_transport == "E" and link.bots_supported is True
    link.set_bot(2, 7)
    assert wait_for(lambda: any(line[:1] == b"A" and line[3:4] == b"7" for line in cu.lines))
    assert not cu.broken and not cu.ctl_frames()
    frames = [f[:1] for f in cu.frames]
    assert frames.index(b"G") < frames.index(b"F")       # the stream is opened before any F


def test_c_dropped_by_the_ble_module_keeps_the_link(make_link):
    # the Carrera BLE module relays 0 and ? but drops B and C without a word (bench 2026-12-14)
    cu = FakeCU(bots="drop", ctl="drop", version=b"8400")
    link, _ = make_link(cu, bot_transport="auto")
    assert wait_for(lambda: link.state == "connected", timeout=6)
    assert link.bot_transport is None and link.bots_supported is False
    time.sleep(0.3)
    assert link.state == "connected"


def test_c_rejected_falls_back(make_link):
    cu = FakeCU(bots=True, ctl=False)             # e.g. an adapter that filters C
    link, _ = make_link(cu, bot_transport="auto")
    link.set_bot(0, 6)
    assert wait_for(lambda: link.bot_transport == "B")
    assert wait_for(lambda: any(f.startswith(b"B0") and f != b"B0A" for f in cu.bot_frames()))


# ------------------------------------------------------------ hardware test: heartbeat pause, bench

def test_heartbeat_pause_holds_the_idle_refresh_and_expires_by_itself(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto")   # heartbeat 200 ms
    link.set_bot(2, 7)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][2] == 7)
    link.pause_heartbeat(0.6)
    assert link.hb_paused
    n = len(cu.ctl_frames())
    time.sleep(0.45)                                # > 2 heartbeats: no refresh
    assert len(cu.ctl_frames()) == n and link.bot_targets()[2] == 7
    # the pause ends: the bot is zeroed, never resumed at 7
    assert wait_for(lambda: not link.hb_paused and link.bot_targets()[2] == 0, 1.0)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][2] == 0)
    assert all(ctl_values(f)[0][2] in (0, None) for f in cu.ctl_frames()[n:])


def test_heartbeat_pause_is_capped_at_three_seconds(make_link):
    link, _ = make_link(FakeCU(bots=False), bot_transport="auto")
    link.pause_heartbeat(60)
    assert link._bots.hb_pause_until - time.monotonic() <= 3.0
    link.resume_heartbeat()
    assert not link.hb_paused


def test_heartbeat_pause_still_lets_changes_and_estop_through(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto")
    link.set_bot(1, 9)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][1] == 9)
    link.pause_heartbeat(3)
    link.set_bot(1, 0)                              # a change goes out during the pause
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][1] == 0)
    link.set_bot(1, 8)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][1] == 8)
    link.estop()                                    # E-STOP: frame at once, and the pause is gone
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][1] == 0 and not link.hb_paused, 0.5)


def test_heartbeat_pause_cleared_by_link_loss(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto")
    link.set_bot(1, 4)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][1] == 4)
    link.pause_heartbeat(3)
    cu.broken = True
    assert wait_for(lambda: link.state != "connected", 2.0)
    assert not link.hb_paused
    cu.broken = False


def test_heartbeat_pause_refused_on_the_b_transport(make_link):
    link, _ = make_link(FakeCU(), bot_transport="B")
    with pytest.raises(ValueError):
        link.pause_heartbeat(1)
    assert not link.hb_paused


def test_bench_idle_adds_only_all_controllers_frames(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto")
    done = []
    link.bench(25, lambda result, error: done.append((result, error)))
    assert wait_for(lambda: done, 5.0)
    result, error = done[0]
    assert error is None and result["answered"] == 25 and result["c_ack"]["n"] >= 1
    assert cu.ctl_frames() and all(f[1:13] == b"0" * 12 for f in cu.ctl_frames())
    link.bench(5, lambda r, e: None)
    with pytest.raises(RuntimeError):               # one at a time
        link.bench(5, lambda r, e: None)
    link.bench_cancel()


def test_bench_ended_by_a_link_loss(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto")
    done = []
    link.bench(300, lambda result, error: done.append((result, error)))
    cu.broken = True
    assert wait_for(lambda: done, 3.0)
    assert done[0][1] == "link lost"
    cu.broken = False


def test_bench_refused_on_a_closed_link(make_link):
    link, _ = make_link(FakeCU(bots=False), bot_transport="auto")
    link.stop()
    with pytest.raises(ValueError):
        link.bench(5, lambda r, e: None)


def test_a_cu_that_gives_no_version_is_lost_with_a_reason_code():
    """What a CU left in its bootloader looks like: it connects, but never answers the version request."""
    cu = FakeCU()

    class NoVersion(FakeConnection):
        def send(self, buf, offset=0, size=None):
            super().send(buf, offset, size)
            if bytes(buf)[:1] == b"0":
                self.reply = None

    events = []
    link = CULink(lambda: NoVersion(cu), transport="sim", device=None,
                  conn_cfg=ConnectionConfig(timeout=0.2, reconnect_delay=0.05), safety=SafetyConfig(),
                  emit=events.append)
    link.start()
    try:
        assert wait_for(lambda: any(isinstance(e, LinkState) and e.state == "lost" for e in events), 3.0)
    finally:
        link.stop()
    lost = [e for e in events if isinstance(e, LinkState) and e.state == "lost"]
    assert lost[0].error_code == "no_version" and "version" in lost[0].error


# ------------------------------------------------------------ the bot rules, on the wire (B and C)
#
# The same rules hold for the controller interface (test_interface.py) and live in racelab/drive/model.py:
# these tests pin them down from the outside, for both transports of the CU link.

def test_set_bot_clamps_and_validates(make_link):
    cu = FakeCU()
    link, _ = make_link(cu, max_throttle=10)
    link.set_bot(0, 99)                               # above the ceiling
    link.set_bot(1, -4)                               # below 0
    assert link.bot_targets()[:2] == [10, 0]
    assert wait_for(lambda: b"B0:" in cu.bot_frames() and b"B10" in cu.bot_frames())
    link.set_bot(1, None)                             # handed back
    assert link.bot_targets()[1] is None
    for bad in (-1, 6, 7):
        with pytest.raises(ValueError):
            link.set_bot(bad, 1)
        with pytest.raises(ValueError):
            link.lane(bad)


def test_c_set_bot_clamps(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto", max_throttle=10)
    link.set_bot(0, 99)
    link.set_bot(1, -4)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][:2] == [10, 0])
    assert link.bot_targets()[:2] == [10, 0]


@pytest.mark.parametrize("heartbeat_ms, expected_s", [(500, 0.3), (200, 0.2)])
def test_c_heartbeat_is_capped_at_300ms(make_link, heartbeat_ms, expected_s):
    """An unchanged C frame repeats every min([safety] heartbeat_ms, 300 ms): the CU drops the table after ~750 ms."""
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto", heartbeat_ms=heartbeat_ms)
    link.set_bot(0, 5)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][0] == 5)
    time.sleep(1.3)
    times = [t for t, f in cu.ctl_timed() if ctl_values(f)[0][0] == 5]
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert len(gaps) >= 2
    assert min(gaps) >= expected_s - 0.03 and max(gaps) <= expected_s + 0.12, gaps


def test_c_changes_are_coalesced_by_the_min_gap(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto", min_bot_interval_ms=100)
    link.set_bot(2, 1)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][2] == 1)
    base = len(cu.ctl_frames())
    for v in range(2, 12):                            # ten changes in ~50 ms
        link.set_bot(2, v)
        time.sleep(0.005)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][2] == 11)
    burst = cu.ctl_timed()[base - 1:]                 # from the frame before the burst
    assert len(burst) <= 3, burst
    gaps = [b[0] - a[0] for a, b in zip(burst, burst[1:])]
    assert all(g >= 0.09 for g in gaps), gaps


def test_c_lane_press_is_held_for_one_rail_cycle_and_only_for_bots(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto")
    link.set_bot(0, 7)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][0] == 7)
    link.lane(4)                                      # a human slot: ignored
    t_press = time.monotonic()
    link.lane(0)
    assert wait_for(lambda: any(0 in ctl_values(f)[1] for f in cu.ctl_frames()))
    assert wait_for(lambda: not ctl_values(cu.ctl_frames()[-1])[1], 1.0)
    timed = cu.ctl_timed()
    t_on = next(t for t, f in timed if 0 in ctl_values(f)[1])
    t_off = next(t for t, f in timed if t > t_on and not ctl_values(f)[1])
    assert 0.11 <= t_off - t_on <= 0.3                # down 120 ms, from the frame that carries the press
    assert t_on >= t_press                            # (which may wait up to min_bot_interval_ms for its turn)
    assert all(4 not in ctl_values(f)[1] for _, f in timed)


def test_c_lane_press_is_not_lost_to_a_long_min_gap(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto", min_bot_interval_ms=150, heartbeat_ms=1000)
    link.set_bot(0, 7)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][0] == 7)
    link.lane(0)                                      # right behind a frame, the next one is 150 ms away
    assert wait_for(lambda: any(0 in ctl_values(f)[1] for f in cu.ctl_frames()), 1.0)


def test_c_estop_goes_out_at_once_and_holds(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto", min_bot_interval_ms=500)   # only E-STOP may jump this gap
    link.set_bot(1, 12)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][1] == 12)
    n = len(cu.frames)
    link.set_bot(1, 5)
    link.estop()
    assert wait_for(lambda: any(f[:1] == b"C" for f in cu.frames[n:]), 0.15)   # not at the 300/500 ms mark
    after = cu.frames[n:]
    first = next(i for i, f in enumerate(after) if f[:1] == b"C")
    assert after[:first].count(b"?") <= 1             # at most the poll already in progress
    assert ctl_values(after[first])[0] == [None, 0, None, None, None, None]
    assert link.holds == {"estop"}
    link.set_bot(1, 9)                                # refused while the E-STOP is engaged
    time.sleep(0.1)
    assert link.bot_targets()[1] == 0
    link.clear_estop()
    assert link.holds == frozenset()
    link.set_bot(1, 6)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][1] == 6)


def test_c_reconnect_zeroes_the_bots_then_holds_until_resume(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto")
    link.set_bot(2, 11)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][2] == 11)
    cu.broken = True
    assert wait_for(lambda: link.state == "lost")
    assert link.holds == {"reconnect"} and link.bot_targets()[2] == 0
    link.set_bot(2, 11)                               # the app insists during the outage
    n = len(cu.frames)
    cu.broken = False
    assert wait_for(lambda: link.state == "connected")
    time.sleep(0.2)
    after = [f for f in cu.frames[n:] if f[:1] == b"C"]
    assert ctl_values(after[0])[0] == [None, None, 0, None, None, None]    # first frame: 0 for the bot
    assert all(ctl_values(f)[0][2] == 0 for f in after)                    # never resumed at 11
    link.resume_bots()
    link.set_bot(2, 8)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][2] == 8)


@pytest.mark.parametrize("transport", ["B", "auto"])
def test_link_loss_holds_only_when_a_bot_was_active(make_link, transport):
    cu = FakeCU(bots=transport == "B")
    link, _ = make_link(cu, bot_transport=transport)
    cu.broken = True
    assert wait_for(lambda: link.state == "lost")
    assert link.holds == frozenset()                  # nobody was driven: nothing to hold
    cu.broken = False
    assert wait_for(lambda: link.state == "connected")
    link.set_bot(0, 5)
    assert link.bot_targets()[0] == 5


def test_holds_are_independent(make_link):
    cu = FakeCU()
    link, _ = make_link(cu)
    link.set_bot(0, 5)
    link.estop()
    cu.broken = True
    assert wait_for(lambda: link.state == "lost")
    assert link.holds == {"estop", "reconnect"}
    cu.broken = False
    assert wait_for(lambda: link.state == "connected")
    link.resume_bots()                                # lifts the reconnect hold only
    assert link.holds == {"estop"}
    link.clear_estop()
    assert link.holds == frozenset()


def test_c_stop_hands_every_slot_back(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto")
    link.set_bot(5, 7)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][5] == 7)
    link.stop()
    assert cu.ctl_frames()[-1][1:13] == b"0" * 12
    assert link.unsafe_slots() == []


def test_c_stop_can_hold_the_bots_at_zero(make_link):
    cu = FakeCU(bots=False)
    link, _ = make_link(cu, bot_transport="auto", release_on_exit=False)
    link.set_bot(1, 6)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][1] == 6)
    link.stop()
    assert cu.ctl_frames()[-1][1:13] == b"00" + b"P0" + b"0" * 8     # slot 1 held at P0, the rest on their controllers


def test_c_bot_sent_events(make_link):
    """What the recording gets: a BotSent when a slot's value or lane changes, not on every heartbeat
    (the controller interface's rule; the CU link used to record one per slot per C frame)."""
    cu = FakeCU(bots=False)
    link, events = make_link(cu, bot_transport="auto")
    link.set_bot(2, 9)
    assert wait_for(lambda: ctl_values(cu.ctl_frames()[-1])[0][2] == 9)
    time.sleep(0.7)                                   # a few heartbeats (every 200 ms)
    assert len(cu.ctl_frames()) >= 4

    def sent():
        return [(e.slot, e.value, e.lane) for e in events if isinstance(e, BotSent)]

    assert sent() == [(2, 9, False)]
    link.lane(2)
    assert wait_for(lambda: len(sent()) == 3, 1.0)
    assert sent() == [(2, 9, False), (2, 9, True), (2, 9, False)]
    link.estop()
    assert wait_for(lambda: sent()[-1] == (2, 0, False))


def test_bot_source_interface_leaves_the_cu_table_off(make_link):
    # "interface": the CU link stays up but offers no bot path; "cu" and "auto" choose as before
    link, _ = make_link(FakeCU(bots=True, version=b"5338"), bot_transport="auto", bot_source="interface")
    assert link.state == "connected" and link.bot_transport is None and link.bots_supported is False
    link2, _ = make_link(FakeCU(bots=True, version=b"5338"), bot_transport="auto", bot_source="cu")
    assert link2.bot_transport == "C"


def test_hw8_senses_are_read_from_the_status_nibbles():
    """Our hw8 firmware sends nibble k of [shunt, rail] in status bytes 15-16; a stock CU never completes them."""
    from racelab.events import LinkStats
    events = []
    link = CULink(lambda: None, transport="sim", device=None, conn_cfg=ConnectionConfig(),
                  safety=SafetyConfig(), emit=events.append)
    link._publish_stats(1.0)
    assert events[-1].rail_v is None and events[-1].track_a is None
    shunt, rail = 0x01C, 0xB56  # 28 counts ~0.99 A, 2902 counts ~11.75 V
    for k in range(6):
        nib = ((shunt if k < 3 else rail) >> (4 * (k % 3))) & 15
        link._raw("rx", b"?:" + b"0" * 13 + bytes([0x30 + k, 0x30 + nib, 0x30]))
    link._publish_stats(1.0)
    st = events[-1]
    assert isinstance(st, LinkStats) and st.rail_v == 11.75 and st.track_a == 0.99


def test_hw8_lane_sent_once_after_each_finish_line_crossing():
    from carreralib import ControlUnit
    from racelab.events import CuLane
    events = []
    link = CULink(lambda: None, transport="sim", device=None, conn_cfg=ConnectionConfig(),
                  safety=SafetyConfig(), emit=events.append)
    status = lambda k, nib: b"?:" + b"0" * 13 + bytes([0x30 + k, 0x30 + nib, 0x30])
    link._raw("rx", status(6, 0b0010))  # no crossing yet: nothing
    assert not [e for e in events if isinstance(e, CuLane)]
    link._dispatch(ControlUnit.Timer(1, 1000, 1))
    link._dispatch(ControlUnit.Timer(5, 1000, 2))  # a sector crossing: no lane (one sensor there)
    link._raw("rx", status(6, 0b0010))
    link._raw("rx", status(7, 0b0010))
    link._raw("rx", status(6, 0b0000))  # once per crossing
    lanes = [(e.address, e.sensor) for e in events if isinstance(e, CuLane)]
    assert lanes == [(1, 1)]
