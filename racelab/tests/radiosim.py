"""A radio that fades, on the computer (docs/superpowers/specs/2026-12-20-radio-transport-design.md).

The firmware's own transport code (firmware/esp32/lib: cu_journal.h, imu_link.h, built here into a shared library
from tests/host_shim.c) and RaceLab's (radio/journal.py, radio._Merge), around a channel that loses packets in
bursts: Gilbert-Elliott fades that last seconds, as measured on the track on 2026-12-19/20, not only random drops.
Time is simulated, in 1 ms steps: 20 s of fade take a moment.

    python racelab/tests/radiosim.py        # the tables of the design document

What is modelled, and what is not:
- a path between two antennas is good or faded; a fade is somebody near one of its two ends. A fade near the
  sender (the CU node's antenna in its case, a hand on a car) is shared by every hub; a fade near a hub is its own;
- unicast packets (the CU link) are retried by the radio (TRIES attempts, all inside the same fade state); a
  listener hears each attempt on its own path; broadcast packets (the cars) go once;
- the CU answers a poll after 12 ms with its oldest crossing, or its status; it keeps 16 crossings, the oldest
  goes (firmware/hw8/app/laps.c);
- the host polls like RaceLab's CU link: one request in flight, 80 ms for its reply, the next one 4 ms after.
  The real link (C table, handshake, link lost after 3 s) is in test_radio_fade.py, in real time;
- not modelled: collisions between the cars' packets, the hub's USB, a CU that restarts.
"""

from __future__ import annotations

import ctypes
import heapq
import random
import shutil
import subprocess
import tempfile
from collections import deque
from pathlib import Path

from carreralib import protocol

from racelab.radio import _Merge
from racelab.radio.journal import Journal

ESP32 = Path(__file__).resolve().parents[2] / "firmware" / "esp32"
TRIES = 5  # of the radio, for a unicast packet (an assumption: Espressif does not document ESP-NOW's count)
HOP_MS = 5  # the hub's USB and the radio, one way
CU_MS = 12  # a poll and its reply on the CU's 19200 baud line
_lib = None


def lib() -> ctypes.CDLL | None:
    """The firmware's libraries as a shared library, or None without a C compiler."""
    global _lib
    if _lib is None:
        cc = shutil.which("cc") or shutil.which("gcc")
        if cc is None:
            return None
        out = Path(tempfile.mkdtemp(prefix="radiosim")) / "shim.so"
        subprocess.run([cc, "-shared", "-fPIC", "-O1", f"-I{ESP32}/lib/cu_link", f"-I{ESP32}/lib/imu_link",
                        str(ESP32 / "tests" / "host_shim.c"), "-o", str(out)], check=True)
        _lib = ctypes.CDLL(str(out))
    return _lib


# ---------------------------------------------------------------- the channel

class Fade:
    """Good or faded, by the millisecond: lasting `bad_s` on average, `good_s` apart (exponential), or as scripted
    (`script`: (start, end) in seconds)."""

    def __init__(self, rng: random.Random, good_s: float = 0.0, bad_s: float = 0.0, script: tuple = ()):
        self.rng, self.script, self.bad = rng, script, False
        self.p_in = 1 / (1000 * good_s) if good_s else 0.0
        self.p_out = 1 / (1000 * bad_s) if bad_s else 1.0

    def step(self, ms: int) -> None:
        if self.script:
            self.bad = any(a * 1000 <= ms < b * 1000 for a, b in self.script)
        elif self.rng.random() < (self.p_out if self.bad else self.p_in):
            self.bad = not self.bad


class Path_:
    """A path between two antennas: faded when any of its fades is. `p_good` / `p_bad`: the share of packets lost
    in each state; `burst_ms`: inside a fade the losses come in runs of this length on average (0: each packet on
    its own)."""

    def __init__(self, rng: random.Random, *fades: Fade, p_good: float = 0.01, p_bad: float = 1.0, burst_ms: float = 0):
        self.rng, self.fades, self.p_good, self.p_bad = rng, fades, p_good, p_bad
        self.burst_ms, self.dead = burst_ms, False

    def step(self) -> None:  # once a millisecond, after its fades
        if self.burst_ms:  # a run of losses inside the fade: on for burst_ms, so that p_bad of the time is lost
            p = 1 / self.burst_ms
            self.dead = self.rng.random() >= p if self.dead else self.rng.random() < p * self.p_bad / (1 - self.p_bad)

    def lost(self) -> bool:
        if not any(f.bad for f in self.fades):
            return self.rng.random() < self.p_good
        return self.dead if self.burst_ms else self.rng.random() < self.p_bad


def unicast(main: Path_, listener: Path_ | None) -> tuple[bool, bool]:
    """A unicast packet to the main hub, retried until acknowledged: (the hub got it, the listener heard it)."""
    heard = False
    for _ in range(TRIES):
        heard = heard or (listener is not None and not listener.lost())
        if not main.lost():
            return True, heard
    return False, heard


# ---------------------------------------------------------------- the CU link

class SimCU:
    QUEUE = 16

    def __init__(self) -> None:
        self.events: deque[tuple[int, int]] = deque()
        self.crossed: list[tuple[int, int]] = []  # every crossing: (car, CU time)
        self.overflowed = 0

    def cross(self, car: int, ms: int) -> None:
        if len(self.events) == self.QUEUE:
            self.events.popleft()
            self.overflowed += 1
        self.events.append((car, ms))
        self.crossed.append((car, ms))

    def poll(self) -> bytes:
        if self.events:
            car, ms = self.events.popleft()
            return protocol.pack("cYIYC", b"?", car + 1, ms, 1) + b"$"
        return protocol.pack("cc8YYYBYC", b"?", b":", *[9] * 8, 0, 5, 0, 6) + b"$"


class SimCuNode:
    """cu_node/src/main.cpp's loop around the firmware's journal: the bridge, the sniffer, the polls of its own
    while the hub is silent, the journal packets. `journal=False`: the node of before (a plain bridge)."""

    def __init__(self, cu: SimCU, journal: bool = True, session: int = 0x4A31):
        self.cu, self.c, self.journal = cu, lib(), journal
        self.j = ctypes.create_string_buffer(self.c.shim_cuj_size())
        self.c.shim_cuj_init(self.j, session)
        self.session, self.seq = 0x77AA, 0
        self.to_cu: deque[bytes] = deque()
        self.reply: tuple[int, bytes, bool] | None = None  # (when it has all come, the bytes, the reply to our own poll)
        self.hub_ms = -10 ** 6
        self.own_polls = 0

    def from_hub(self, pkt: bytes, now: int) -> None:
        if pkt[0] == 0xC8:
            if not self.journal or not self.c.shim_cuj_on_ack(self.j, pkt, len(pkt), now):
                return
        else:
            self.to_cu.append(pkt[5:])
            self.c.shim_cuj_to_cu(self.j, pkt[5:], len(pkt) - 5)
        self.hub_ms = now
        self.c.shim_cuj_hub_heard(self.j)

    def tick(self, now: int) -> list[bytes]:
        """The packets to send to the hub now."""
        out, c, j = [], self.c, self.j
        if self.reply is not None and now >= self.reply[0]:
            _, data, ours = self.reply
            self.reply = None
            if self.journal:
                for b in data:
                    c.shim_cuj_sniff(j, b, now)
            if not ours:
                out.append(bytes([0xC7]) + self.session.to_bytes(2, "little") + self.seq.to_bytes(2, "little") + data)
                self.seq = (self.seq + 1) & 0xFFFF
        if now - self.hub_ms > 1000:
            self.to_cu.clear()  # HUB_SILENT_MS
        polling = self.journal and c.shim_cuj_poll_due(j, now, self.hub_ms)
        if self.reply is None and self.to_cu:
            assert self.to_cu.popleft() == b'"?$'
            self.reply = (now + CU_MS, self.cu.poll(), False)
        elif self.reply is None and polling:
            c.shim_cuj_polled(j, now)
            self.own_polls += 1
            self.reply = (now + CU_MS, self.cu.poll(), True)
        if self.journal and c.shim_cuj_send_due(j, now):
            pkt = ctypes.create_string_buffer(250)
            n = c.shim_cuj_pack(j, pkt, now)
            out.append(pkt.raw[:n])
        return out


class SimHost:
    """RaceLab's side: the poll loop, the real Journal, the CU packets taken once whichever hub brought them."""

    TIMEOUT_MS, PAUSE_MS = 80, 4

    def __init__(self) -> None:
        self.out: list[bytes] = []  # packets for the CU node, through the main hub
        self.journal = Journal(self.out.append)
        self.session, self.seq = 0x1234, 0
        self.waiting: int | None = None
        self.next_poll = 0
        self.sent = self.answered = self.timeouts = 0
        self.answered_at: list[int] = []
        self.laps: list[tuple[int, int, int]] = []  # (car, CU time, when RaceLab had it)
        self.last: tuple[int, int] | None = None
        self.via_listener = 0
        self._lines = 0

    def tick(self, now: int) -> None:
        if now % 1000 == 0:
            self.journal.hello(self._lines > 0)
            self._lines = 0
        if self.waiting is not None and now - self.waiting >= self.TIMEOUT_MS:
            self.waiting, self.timeouts = None, self.timeouts + 1
        if self.waiting is None and now >= self.next_poll:
            self.out.append(bytes([0xC7]) + self.session.to_bytes(2, "little") + self.seq.to_bytes(2, "little") + b'"?$')
            self.seq, self.sent, self.waiting = (self.seq + 1) & 0xFFFF, self.sent + 1, now

    def from_hub(self, pkt: bytes, now: int, hub: int) -> None:
        if pkt[0] == 0xC8:
            before = self.journal.count["events"]
            self.journal.packet(pkt, now / 1000)
            if hub and self.journal.count["events"] > before:
                self.via_listener += self.journal.count["events"] - before
            for raw, _ in self.journal.take()[0]:
                self._lap(raw, now)
            return
        tag = (int.from_bytes(pkt[1:3], "little"), int.from_bytes(pkt[3:5], "little"))
        if self.last is not None and self.last[0] == tag[0] and (self.last[1] - tag[1]) & 0xFFFF < 0x8000:
            return  # radio/__init__.py's rule for the S, / C, lines
        self.last, self._lines = tag, self._lines + 1
        if self.waiting is None:
            return  # late: RaceLab's link sorts these out; here a late crossing is simply kept
        self.waiting, self.next_poll, self.answered = None, now + self.PAUSE_MS, self.answered + 1
        self.answered_at.append(now)
        if pkt[6:7] != b":" and not self.journal.active:
            self._lap(pkt[5:-1], now)

    def _lap(self, raw: bytes, now: int) -> None:
        address, timestamp, _ = protocol.unpack("xYIYC", raw)
        self.laps.append((address - 1, timestamp, now))


def cu_run(seconds: float, main: Path_, listener: Path_ | None = None, *, journal: bool = True, cars: int = 6,
           lap_s: tuple[float, float] = (3.5, 5.0), seed: int = 1, fades: tuple = ()) -> dict:
    """The CU link for `seconds`, `cars` cars lapping. `fades`: every Fade of the paths (stepped each ms)."""
    rng = random.Random(seed)
    cu = SimCU()
    node, host = SimCuNode(cu, journal), SimHost()
    air: list[tuple[int, int, int, bytes]] = []  # (when, order, to: 0 node / 1 host from the hub / 2 from the listener, packet)
    order = 0
    crossing = [int(1000 * rng.uniform(0, lap_s[1])) for _ in range(cars)]
    for now in range(int(seconds * 1000)):
        for f in fades:
            f.step(now)
        main.step()
        if listener is not None:
            listener.step()
        for car in range(cars):
            if now >= crossing[car]:
                cu.cross(car, now)
                crossing[car] = now + int(1000 * rng.uniform(*lap_s))
        while air and air[0][0] <= now:
            _, _, to, pkt = heapq.heappop(air)
            node.from_hub(pkt, now) if to == 0 else host.from_hub(pkt, now, to - 1)
        host.tick(now)
        for pkt in host.out:
            if unicast(main, None)[0]:
                order += 1
                heapq.heappush(air, (now + HOP_MS, order, 0, pkt))
        host.out.clear()
        for pkt in node.tick(now):
            got, heard = unicast(main, listener)
            for to, ok in ((1, got), (2, heard)):
                if ok:
                    order += 1
                    heapq.heappush(air, (now + HOP_MS, order, to, pkt))
    crossed = cu.crossed[:-cars]  # the very last ones may still be on their way
    got = {(car, ms) for car, ms, _ in host.laps}
    delay = sorted(at - ms for car, ms, at in host.laps)
    return {
        "crossings": len(crossed), "lost": sum(1 for c in crossed if c not in got),
        "in_order": [l[:2] for l in host.laps] == sorted({l[:2] for l in host.laps}, key=lambda l: l[1]),
        "twice": len(host.laps) - len(got), "cu_overflowed": cu.overflowed,
        "exchanges_lost_pct": round(100 * (1 - host.answered / max(1, host.sent)), 1),
        "delay_p50_ms": delay[len(delay) // 2] if delay else None, "delay_max_ms": delay[-1] if delay else None,
        "via_listener": host.via_listener, "own_polls": node.own_polls,
        "host": host, "node": node,
    }


def recovery_ms(result: dict, fade_end_s: float) -> tuple[int | None, int | None]:
    """After a fade that ended at `fade_end_s`: ms until the first answered poll, and until every crossing from
    before the fade's end had reached RaceLab."""
    end = int(fade_end_s * 1000)
    host = result["host"]
    first = next((t - end for t in host.answered_at if t >= end), None)
    before = [at for _, ms, at in host.laps if ms < end]
    return first, (max(before) - end if before else None)


# ---------------------------------------------------------------- the cars

def car_run(seconds: float, paths: list[Path_], k: int, fades: tuple = (), node: int = 3) -> dict:
    """A car's 100 packets a second, each with the `k` samples before it, heard by one hub per path; the hubs'
    samples merged as RaceLab does. -> the share of samples lost, the gaps."""
    c = lib()
    tx = ctypes.create_string_buffer(c.shim_iml_tx_size())
    rx = [ctypes.create_string_buffer(c.shim_iml_rx_size()) for _ in paths]
    pkt, out, lost = ctypes.create_string_buffer(64), (ctypes.c_uint32 * 8)(), ctypes.c_int()
    values = (ctypes.c_int16 * 6)(1, 2, 3, 4, 5, 6)
    merge, got, firsts = _Merge(), [], [0] * len(paths)
    n = int(seconds * 100)
    for now in range(n * 10):
        for f in fades:
            f.step(now)
        for p in paths:
            p.step()
        if now % 10:
            continue
        i = now // 10
        size = c.shim_iml_pack(tx, pkt, node, (65000 + i) & 0xFFFF, 5_000_000 + 10_000 * i, values, k)
        for h, p in enumerate(paths):
            if p.lost():
                continue
            for s in range(c.shim_iml_unpack(rx[h], pkt, size, out, ctypes.byref(lost))):
                if merge.take(node, out[2 * s], out[2 * s + 1]):
                    got.append((out[2 * s + 1] - 5_000_000) // 10_000)
                    firsts[h] += 1
    assert got == sorted(set(got)), "a sample twice, or out of order"
    gaps = [b - a - 1 for a, b in zip([-1] + got, got + [n]) if b - a > 1]
    return {"sent": n, "lost_pct": round(100 * (1 - len(got) / n), 2), "longest_gap_ms": 10 * max(gaps, default=0),
            "gaps_over_300ms": sum(1 for g in gaps if g >= 30), "by_hub": firsts}


def airtime_pct(k: int, cars: int = 1) -> float:
    """The share of the channel a car's packets take at 1 Mbit/s: 192 us of preamble, then 8 us a byte for the
    802.11 header (24), ESP-NOW's (15), the payload and the checksum (4); 100 packets a second."""
    return round(cars * 100 * (192 + 8 * (24 + 15 + 20 + 14 * k + 4)) / 10_000, 1)


# ---------------------------------------------------------------- scenarios

def two_hubs(rng: random.Random, shared: float, good_s: float, bad_s: float, seed: int = 0, **path) -> tuple[Path_, Path_, tuple]:
    """The paths of one sender to the main hub and to a listener. `shared`: the share of the fades that sit near
    the sender (both hubs lose it); the rest are near one hub (the other one still hears). The fades are drawn
    from `seed`, apart from the losses."""
    f = [random.Random(seed + i) for i in range(3)]
    near_sender = Fade(f[0], good_s / shared, bad_s) if shared else Fade(f[0])
    own = [Fade(f[1 + i], good_s / (1 - shared), bad_s) if shared < 1 else Fade(f[1 + i]) for i in range(2)]
    return (Path_(rng, near_sender, own[0], **path), Path_(rng, near_sender, own[1], **path), (near_sender, *own))


def report() -> None:  # the design document's tables
    print("CU link, a 20 s fade (from 10 s to 30 s of a 45 s run), 6 cars lapping in 3.5-5 s")
    print(f"{'':34}{'crossings':>10}{'lost':>6}{'CU queue':>9}{'first reply':>12}{'all laps in':>12}{'live':>6}")
    for name, journal, listen in (("today (bridge only)", False, False), ("journal", True, False),
                                  ("journal + listener", True, True)):
        rng = random.Random(7)
        fade = Fade(rng, script=((10, 30),))
        r = cu_run(45, Path_(rng, fade), Path_(rng) if listen else None, journal=journal, fades=(fade,))
        first, drained = recovery_ms(r, 30)
        print(f"{name:34}{r['crossings']:>10}{r['lost']:>6}{r['cu_overflowed']:>9}{first:>9} ms{drained:>9} ms"
              f"{r['via_listener']:>6}")
    print("\nCU link, somebody moving for 3.5 min (fades of 5 s on average, every 45 s; 90 % of the packets lost inside)")
    print(f"{'':52}{'exch. lost':>10}{'crossings':>10}{'lost':>6}{'twice':>6}{'lap delay p50 / max':>22}")
    for shared in (0.5, 0.0):
        where = "half of the fades near the CU" if shared else "every fade near a hub"
        for name, journal, listen in (("today (bridge only)", False, False), ("journal", True, False),
                                      ("journal + listener", True, True)):
            main, listener, fades = two_hubs(random.Random(1), shared, 45, 5, seed=22, p_bad=0.9)
            r = cu_run(210, main, listener if listen else None, journal=journal, fades=fades, seed=3)
            print(f"{where + ': ' + name:52}{r['exchanges_lost_pct']:>8} %{r['crossings']:>10}{r['lost']:>6}{r['twice']:>6}"
                  f"{r['delay_p50_ms']:>12} / {r['delay_max_ms']} ms")
    print("\nA car's samples lost over 10 min, % (longest gap), by samples repeated per packet (k)")
    cases = (("3 % lost, each packet on its own", dict(p_good=0.03), None),
             ("fades of 8 s every 40 s, 35 % lost inside, each on its own", dict(p_bad=0.35), (40, 8)),
             ("the same, lost in runs of 40 ms", dict(p_bad=0.35, burst_ms=40), (40, 8)),
             ("fades of 2 s every 30 s, everything lost inside", dict(p_bad=1.0), (30, 2)))
    print(f"{'':60}" + "".join(f"{'k=' + str(k):>16}" for k in range(4)) + f"{'k=2 + listener (fades shared 50 % / own)':>42}")
    for name, path, fade in cases:
        row = f"{name:60}"
        for k in range(4):
            rng = random.Random(5)
            f = Fade(random.Random(9), *fade) if fade else Fade(rng)
            r = car_run(600, [Path_(rng, f, **path)], k, (f,))
            row += f"{r['lost_pct']:>7} ({r['longest_gap_ms']:>4} ms)"
        for shared in (0.5, 0.0):
            rng = random.Random(5)
            a, b, fades = two_hubs(rng, shared, *fade, seed=9, **path) if fade else (Path_(rng, **path), Path_(rng, **path), ())
            r = car_run(600, [a, b], 2, fades)
            row += f"{r['lost_pct']:>7} ({r['longest_gap_ms']:>4} ms)"
        print(row)
    print("\nAirtime of the cars' packets at 1 Mbit/s, % of the channel: "
          + ", ".join(f"k={k}: {airtime_pct(k)} per car, {airtime_pct(k, 4)} for 4, {airtime_pct(k, 8)} for 8"
                      for k in range(4)))


if __name__ == "__main__":
    report()
