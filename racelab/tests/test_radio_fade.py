"""Radio fades that last seconds (docs/superpowers/specs/2026-12-20-radio-transport-design.md): no lap lost, the
link back at once, the cars' samples repeated, a second hub that listens.

Two harnesses, both around the firmware's own C code (radiosim.lib(): firmware/esp32/lib built for the computer):
- radiosim.py, simulated time, burst losses (Gilbert-Elliott): the figures of the design document;
- here, in real time: RaceLab's real CU link and radio reader, on a fake hub whose CU node keeps the journal.
"""
import ctypes
import queue
import random
import threading
import time

import pytest

from racelab.config import ConnectionConfig, SafetyConfig
from racelab.cu.link import CULink
from racelab.events import LinkState, StatusMsg, TimerMsg
from racelab.radio import Radio
from racelab.radio.cu import RadioConnection

from . import radiosim
from .radiosim import Fade, Path_, car_run, cu_run, recovery_ms, two_hubs
from .test_link import FakeCU
from .test_radio import FakeHub, FakeNode, wait_for
from .test_radio_cu import CuHub, make_radio

pytestmark = pytest.mark.skipif(radiosim.lib() is None, reason="no C compiler: the firmware's code cannot be built")


# ---------------------------------------------------------------- simulated time, burst losses

def fade_20s(journal: bool, listener: bool = False) -> dict:
    rng = random.Random(7)
    fade = Fade(rng, script=((10, 30),))
    r = cu_run(45, Path_(rng, fade), Path_(rng) if listener else None, journal=journal, fades=(fade,))
    r["first_reply_ms"], r["laps_in_ms"] = recovery_ms(r, 30)
    return r


def test_a_20_s_fade_of_the_cu_link_loses_laps_today_and_none_with_the_journal():
    today, journal = fade_20s(False), fade_20s(True)
    assert today["crossings"] == journal["crossings"] > 40
    # today: the CU's 16 places overflow during the fade (the CU node only relays)
    assert today["cu_overflowed"] > 5 and today["lost"] == today["cu_overflowed"]
    # the journal: the node polled the CU itself all along, every crossing reaches RaceLab once, in order
    assert journal["lost"] == 0 and journal["twice"] == 0 and journal["in_order"] and journal["cu_overflowed"] == 0
    assert journal["own_polls"] > 150  # ~10 a second for 20 s
    # and the link is back within a poll's wait of the path: the first reply, then every lap of the fade
    assert journal["first_reply_ms"] <= 100 and journal["laps_in_ms"] <= 150


def test_with_a_listener_the_laps_of_a_fade_come_while_it_lasts():
    r = fade_20s(True, listener=True)
    assert r["lost"] == 0 and r["twice"] == 0 and r["in_order"]
    laps = [(ms, at) for _, ms, at in r["host"].laps if 10_500 < ms < 29_000]
    assert len(laps) > 20 and r["via_listener"] >= len(laps)  # more than one journal packet holds: they take turns
    assert max(at - ms for ms, at in laps) < 700  # each within the node's resend period, not at the fade's end


@pytest.mark.parametrize("shared", [0.5, 0.0])
def test_partial_fades_lose_laps_today_never_with_the_journal(shared):
    """Somebody moving for 3.5 min: fades of ~5 s where 90 % of the packets are lost. The requests that get
    through make the CU give its crossings; today the replies that do not are laps lost."""
    out = {}
    for name, journal, listen in (("today", False, False), ("journal", True, False), ("listener", True, True)):
        main, listener, fades = two_hubs(random.Random(1), shared, 45, 5, seed=22, p_bad=0.9)
        out[name] = cu_run(210, main, listener if listen else None, journal=journal, fades=fades, seed=3)
    assert out["today"]["lost"] > 10
    for name in ("journal", "listener"):
        assert out[name]["lost"] == 0 and out[name]["twice"] == 0 and out[name]["in_order"], name
    assert out["listener"]["delay_max_ms"] < out["journal"]["delay_max_ms"]  # the listener brings them sooner
    assert out["listener"]["exchanges_lost_pct"] < out["journal"]["exchanges_lost_pct"]  # and some replies


def test_a_cars_lost_packets_cost_nothing_when_each_carries_the_two_before():
    def lost(k, **path):
        rng = random.Random(5)
        fade = Fade(random.Random(9), 40, 8)
        return car_run(300, [Path_(rng, fade, **path)], k, (fade,))["lost_pct"]

    # ordinary losses (3 % of the packets, each on its own): gone
    assert lost(0, p_good=0.03, p_bad=0.03) > 2.5 and lost(2, p_good=0.03, p_bad=0.03) < 0.02
    # a bad spot (35 % lost for seconds): ten times fewer when the losses are independent...
    assert lost(2, p_bad=0.35) < lost(0, p_bad=0.35) / 8
    # ... and still less than half gone when they come in runs of 40 ms: redundancy does not bridge a burst
    assert lost(2, p_bad=0.35, burst_ms=40) > lost(0, p_bad=0.35, burst_ms=40) / 2


def test_a_listener_fills_what_the_main_hub_missed_unless_the_fade_is_at_the_car():
    def lost(shared, hubs):
        a, b, fades = two_hubs(random.Random(5), shared, 30, 2, seed=9, p_bad=1.0)
        return car_run(600, [a, b][:hubs], 2, fades)

    own_1, own_2, shared_2 = lost(0.0, 1), lost(0.0, 2), lost(1.0, 2)
    assert own_2["lost_pct"] < own_1["lost_pct"] / 3 and own_2["by_hub"][1] > 0  # fades near a hub: the other hears
    assert shared_2["lost_pct"] > 3  # fades at the car: nobody hears, a second hub changes nothing


# ---------------------------------------------------------------- real time: RaceLab's link on a fake hub

class JournalHub(CuHub):
    """CuHub whose CU node keeps the journal (the firmware's cu_journal.h, as cu_node/src/main.cpp drives it),
    with a switch that cuts the radio both ways (`faded`) and a CU queue of 16 crossings like the real one."""

    def __init__(self, cu, journal=True):
        super().__init__(cu)
        self.c, self.journal, self.faded = radiosim.lib(), journal, False
        self.j = ctypes.create_string_buffer(self.c.shim_cuj_size())
        self.c.shim_cuj_init(self.j, 0x5A17)
        self.node_lock = threading.RLock()
        self.t0, self.hub_ms, self.seq, self.own_polls = time.monotonic(), -10 ** 6, 0, 0
        self.crossed: list[tuple[int, int, float]] = []
        self.stop = threading.Event()
        threading.Thread(target=self._node, daemon=True).start()

    def ms(self) -> int:
        return int((time.monotonic() - self.t0) * 1000)

    def cross(self, car: int, ts: int) -> None:
        with self.node_lock:
            if len(self.cu.timers) == 16:
                self.cu.timers.pop(0)  # firmware/hw8/app/laps.c: the oldest goes
            self.cu.timers.append((car, ts, 1))
            self.crossed.append((car, ts, time.monotonic()))

    def write(self, data: bytes) -> None:
        if data[:2] in (b"C,", b"J,"):
            if self.faded:
                return  # never reached the node
            with self.node_lock:
                self.hub_ms = self.ms()
                self.c.shim_cuj_hub_heard(self.j)
                if data[:2] == b"J,":
                    pkt = bytes.fromhex(data[2:].decode())
                    if self.journal:
                        self.c.shim_cuj_on_ack(self.j, pkt, len(pkt), self.ms())
                    return
        super().write(data)

    def answer(self, buf: bytes):
        with self.node_lock:
            return super().answer(buf)

    def push(self, text: str) -> None:
        if text.startswith("C,"):  # the CU's bytes through the node: read by the journal, then sent, or lost
            with self.node_lock:
                if self.journal:
                    for b in bytes.fromhex(text[2:]):
                        self.c.shim_cuj_sniff(self.j, b, self.ms())
                self.seq += 1
                tag = f"S,5a17{self.seq & 0xFFFF:04x}"
            if self.faded:
                return
            super().push(tag)
        super().push(text)

    def _node(self) -> None:
        pkt = ctypes.create_string_buffer(250)
        while not self.stop.wait(0.005):
            if not self.journal:
                continue
            with self.node_lock:
                now = self.ms()
                if self.c.shim_cuj_poll_due(self.j, now, self.hub_ms):
                    self.c.shim_cuj_polled(self.j, now)
                    self.own_polls += 1
                    for b in (super().answer(b"?") or b""):
                        self.c.shim_cuj_sniff(self.j, b, now)
                n = self.c.shim_cuj_pack(self.j, pkt, now) if self.c.shim_cuj_send_due(self.j, now) else 0
            if n and not self.faded:
                super().push("J," + pkt.raw[:n].hex())


@pytest.fixture
def fading(tmp_path):
    made = []

    def make(journal=True):
        cu = FakeCU(bots=False, version=b"8400")
        hub = JournalHub(cu, journal)
        radio = make_radio(tmp_path, hub)
        events = []
        cfg = ConnectionConfig(radio_timeout=0.25, reconnect_delay=1.5)  # the real ones
        link = CULink(lambda: RadioConnection(radio, timeout=cfg.radio_timeout), transport="radio", device="ESP32",
                      conn_cfg=cfg, safety=SafetyConfig(heartbeat_ms=200, min_bot_interval_ms=40), emit=events.append)
        made.append((link, radio, hub))
        link.start()
        assert wait_for(lambda: link.state == "connected")
        return link, events, hub, radio

    yield make
    for link, radio, hub in made:
        hub.stop.set()
        link.stop()
        radio.stop()


def fade(hub, events, link, seconds=4.5, every=0.09):
    """A fade of `seconds` with a crossing every `every` s (more than the CU's 16 places hold) -> (the laps RaceLab
    got, seconds from the end of the fade to the link connected again, and to the last lap of the fade in)."""
    for i in range(3):
        hub.cross(i, 1000 + i)
    assert wait_for(lambda: sum(isinstance(e, TimerMsg) for e in events) == 3)
    hub.faded = True
    end = time.monotonic() + seconds
    n = 0
    while time.monotonic() < end:
        hub.cross(n % 6, 10_000 + 90 * n)
        n += 1
        time.sleep(every)
    assert wait_for(lambda: link.state == "lost", 1)  # 3 s without a reply
    hub.faded = False
    back = time.monotonic()
    assert wait_for(lambda: link.state == "connected", 3)
    connected = time.monotonic() - back
    hub.cross(0, 99_000)  # one more, after the fade
    assert wait_for(lambda: any(isinstance(e, TimerMsg) and e.timestamp == 99_000 for e in events), 3)
    laps = [e for e in events if isinstance(e, TimerMsg)]
    return laps, connected, n


def test_racelabs_link_loses_no_lap_across_a_fade_and_is_back_at_once(fading):
    link, events, hub, radio = fading()
    assert wait_for(lambda: radio.journal.active)
    laps, connected, n = fade(hub, events, link)
    assert n > 40 and hub.own_polls > 20
    # every crossing, once, in the CU's order: the 3 before, those of the fade, the one after
    assert [(e.address, e.timestamp) for e in laps] == [(c, ts) for c, ts, _ in hub.crossed]
    # each with the time the node saw it, not the time it reached RaceLab: the node polls the CU itself once the hub
    # has been silent for 300 ms, then every 100 ms, and at once while the CU has more
    when = {(c, ts): t for c, ts, t in hub.crossed}
    late = [e.host_t - when[e.address, e.timestamp] for e in laps]
    assert -0.05 < min(late) and max(late) < 0.5
    # back ~0.2 s after the path (not after reconnect_delay = 1.5 s and a full-length wait)
    assert connected < 0.6, connected
    assert [e.state for e in events if isinstance(e, LinkState)][-2:] == ["lost", "connected"]
    assert radio.state()["hub"]["journal"]["active"] and radio.journal.count["missed"] == 0
    print(f"link connected again {connected * 1000:.0f} ms after the fade, {n} crossings during it, none lost")


def test_the_same_fade_on_a_node_without_the_journal_loses_the_laps_the_cu_could_not_keep(fading):
    link, events, hub, radio = fading(journal=False)
    time.sleep(1.2)
    assert not radio.journal.active  # the hello is never answered: the crossings come in the poll replies
    laps, _, n = fade(hub, events, link)
    got = [(e.address, e.timestamp) for e in laps]
    assert len(set(got)) == len(got) and len(got) == 3 + 16 + 1  # the CU kept the last 16 of the fade
    assert n - 16 > 20  # the others are gone


# ---------------------------------------------------------------- real time: the listener's lines merged

def test_the_listeners_lines_are_merged_with_the_hubs(tmp_path):
    hub, listener, notes = FakeHub(FakeNode()), FakeHub(FakeNode()), []
    r = Radio(tmp_path, notify=lambda name, data: notes.append((name, data)))
    r.forward = True
    r.ser, r.port, r.listener, r.listener_port = hub, "/dev/fake-hub", listener, "/dev/fake-listener"
    r.start()
    try:
        def i_line(seq):
            return f"I,1,{seq},{1000 + seq * 10000},1,2,3,4,5,6"

        # the hub misses 3 and 4, the listener 1; each sample once, in order, whoever brought it
        for seq in (0, 1, 2, 5, 6):
            hub.push(i_line(seq))
            if seq != 1:
                listener.push(i_line(seq))
            if seq == 2:
                listener.push(i_line(3))
                listener.push(i_line(4))
                time.sleep(0.15)
            time.sleep(0.05)
        hub.push("Q,1,5,0,2,0")
        listener.push("Q,1,6,0,1,-61")
        listener.push("L,1,6,1")
        assert wait_for(lambda: r.state()["hub"]["listener"] and len(r.state()["devices"][0]["hubs"]) == 2)
        got = [int(line.split(",")[2]) for _, line in r.take_lines() if line.startswith("I,")]
        assert got == [0, 1, 2, 3, 4, 5, 6]
        st = r.state()
        assert st["hub"]["listener"] == {"port": "/dev/fake-listener", "packets_s": 6}
        hubs = st["devices"][0]["hubs"]
        assert hubs["main"]["lost_s"] == 2 and hubs["listener"]["rssi"] == -61 and hubs["main"]["rssi"] is None
        assert r.streams[1].lost == 0 and r.taken[1, 1].n + sum(n for n, _ in r.taken[1, 1].hist) >= 2  # 3 and 4 at least

        # how strongly each hub heard a packet: both kept, each with its hub. A car whose sensor does not answer still counts:
        # its numbers 7 and 8 are no losses, and nobody takes them for samples
        listener.push("R,1,6,-61")
        hub.push("N,1,7,71000")
        hub.push("R,1,7,-70")
        listener.push("N,1,7,71000")
        listener.push("N,1,8,81000")
        listener.push("V,1,90000,41.5,12")  # its vitals, and the channel of a packet
        listener.push("P,1,8,-61,11," + "0a" * 128)
        assert wait_for(lambda: len([1 for _, line in r.lines if line[0] in "RNVP"]) == 6)
        time.sleep(0.1)
        got = [line for _, line in r.take_lines() if line[0] in "RNVP"]
        assert sorted(got) == ["N,1,7,71000", "N,1,8,81000", "P,1,1,8,-61,11," + "0a" * 128, "R,0,1,7,-70",
                               "R,1,1,6,-61", "V,1,1,90000,41.5,12"]
        assert r.streams[1].lost == 0 and r.streams[1].seq == 8
        assert r.streams[1].n + sum(n for n, _ in r.streams[1].hist) == 7  # the samples 0 to 6

        # the CU's packets: numbered by their S line, each taken once, never one older than the last taken
        r.cu_rx = rx = queue.Queue()
        hub.push("S,0abc0001")
        hub.push("C,3f")  # "?" from the hub
        listener.push("S,0abc0001")
        listener.push("C,3f")  # the listener's copy
        listener.push("S,0abc0002")
        listener.push("C,3a")  # ":" that only the listener heard
        time.sleep(0.2)
        hub.push("S,0abc0003")
        hub.push("C,24")
        listener.push("C,ff")  # not numbered, from a listener: cannot be told from a copy
        assert wait_for(lambda: rx.qsize() == 3)
        time.sleep(0.1)
        assert [rx.get_nowait() for _ in range(3)] == [b"?", b":", b"$"] and rx.empty()

        # unplugged: the hub carries on alone, and says so
        listener.read = lambda n=1: (_ for _ in ()).throw(OSError("gone"))
        assert wait_for(lambda: ("radio.listener", {"port": None, "lost": "/dev/fake-listener"}) in notes)
        hub.push(i_line(9))
        assert wait_for(lambda: r.streams[1].seq == 9) and r.state()["hub"]["listener"] is None
    finally:
        r.stop()


def test_the_journal_takes_each_crossing_once_whatever_comes(tmp_path):
    from racelab.radio.journal import Journal

    def packet(session, base, first, events, status=b""):
        recs = b"".join(e + (5).to_bytes(2, "little") for e in events)
        return (bytes([0xC8, 1, 1, bool(status)]) + session.to_bytes(2, "little") + base.to_bytes(2, "little")
                + first.to_bytes(2, "little") + bytes([len(events), len(status)]) + recs + status)

    acks = []
    j = Journal(acks.append)
    ev = [b"?%d0000000010" % i for i in range(1, 9)]
    j.hello(True)
    assert acks.pop() == bytes([0xC8, 2, 1, 1, 0, 0, 0, 0]) and not j.active
    j.packet(packet(7, 40, 40, ev[:2]), 100.0)  # first contact: from the node's oldest
    assert j.active and acks.pop() == bytes([0xC8, 2, 1, 0, 7, 0, 42, 0])
    j.packet(packet(7, 40, 40, ev[:3]), 100.1)  # the ack was lost: the same again and one more
    j.packet(packet(7, 40, 44, ev[4:6]), 100.2)  # a later turn before its time (through a listener): not yet
    assert j.next == 43 and j.count["repeats"] == 4
    j.packet(packet(7, 40, 43, ev[3:6]), 100.3)
    j.packet(packet(7, 40, 40, [], b"?:status"), 100.4)  # the node polls the CU itself: its status
    events, status = j.take()
    assert [e for e, _ in events] == ev[:6] and events[0][1] == pytest.approx(99.95) and status == (b"?:status", 100.4)
    assert j.polling and j.take() == ([], None)
    j.packet(packet(7, 50, 50, ev[6:7]), 101.0)  # the node let 4 go (more than it keeps): counted, not waited for
    assert j.count["missed"] == 4 and j.next == 51
    j.packet(packet(9, 0, 0, ev[7:8]), 102.0)  # the node restarted: a new numbering
    assert j.session == 9 and j.next == 1 and [e for e, _ in j.take()[0]] == ev[6:8]
    j.packet(b"\xc8\x01\x01\x00\x09\x00\x00\x00\x00\x00\x05\x00", 103.0)  # a count its length does not hold: dropped
    assert j.count["packets"] == 7
    j.hello(True)  # answered just before
    for _ in range(5):  # the CU answers, the node no longer does: back to the poll replies
        assert j.active
        j.hello(True)
    assert not j.active
