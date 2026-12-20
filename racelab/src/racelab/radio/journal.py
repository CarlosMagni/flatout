"""The host's side of the CU node's journal (firmware/esp32/lib/cu_link/cu_journal.h; design:
docs/superpowers/specs/2026-12-20-radio-transport-design.md).

The CU node keeps every crossing the CU reports, numbered, until the host acknowledges it, and sends the ones not
yet acknowledged in journal packets (the hubs' `J,` lines). Here: each crossing taken once, in order, whichever hub
brought the packet and however often; the ack sent back (a `J,` line to the main hub); a hello once a second, which
tells the node a host that knows the journal is there (it then also polls the CU itself while the hub is silent).
A node without the journal never answers the hello: `active` stays False and the crossings come in the poll
replies, as before.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable

log = logging.getLogger(__name__)

MAGIC, JOURNAL, ACK, VERSION = 0xC8, 1, 2, 1
HDR, REC, EVENT = 12, 14, 12
HELLOS_UNANSWERED = 5  # with the CU answering: the node no longer has the journal (another firmware)


class Journal:
    def __init__(self, send: Callable[[bytes], None]):
        self.send = send  # an ack packet to the CU node
        self.lock = threading.Lock()
        self.session: int | None = None  # the node's, once it answered
        self.next = 0  # the number of the next crossing expected
        self.events: deque[tuple[bytes, float]] = deque(maxlen=1024)  # (the CU's message, host time the node saw it)
        self.status: tuple[bytes, float] | None = None  # the CU's status while the node polls it itself
        self.polling = False  # the node is polling the CU itself: the hub's requests do not reach it
        self.count = {"packets": 0, "events": 0, "repeats": 0, "missed": 0, "stale": 0}
        self._answered = False
        self._silent = 0

    @property
    def active(self) -> bool:
        return self.session is not None

    def reset(self) -> None:
        """The node may come back with another firmware (an update): believe nothing until it answers again."""
        with self.lock:
            self.session, self._silent = None, 0

    def packet(self, pkt: bytes, now: float) -> None:
        """A journal packet, from any hub, at host time `now`."""
        if len(pkt) < HDR or pkt[0] != MAGIC or pkt[1] != JOURNAL:
            return
        session, base = int.from_bytes(pkt[4:6], "little"), int.from_bytes(pkt[6:8], "little")
        first = int.from_bytes(pkt[8:10], "little")  # of this packet: base, or further on (the packets take turns)
        count, status_n = pkt[10], pkt[11]
        if len(pkt) != HDR + REC * count + status_n:
            return
        with self.lock:
            self._answered = True
            self.count["packets"] += 1
            self.polling = bool(pkt[3] & 1)
            if session != self.session:  # first contact, or the node restarted: its numbering starts here
                self.session, self.next = session, base
            ahead = (base - self.next) & 0xFFFF
            if 0 < ahead < 0x8000:  # the node let go of crossings never acknowledged (more than it keeps)
                self.count["missed"] += ahead
                self.next = base
            for i in range(count):
                if (first + i) & 0xFFFF != self.next:
                    self.count["repeats"] += 1
                    continue
                rec = pkt[HDR + REC * i:HDR + REC * (i + 1)]
                age = int.from_bytes(rec[EVENT:], "little")
                self.next = (self.next + 1) & 0xFFFF
                if age == 0xFFFF:  # kept for more than 10 minutes with no host: another day's race
                    self.count["stale"] += 1
                    continue
                self.events.append((bytes(rec[:EVENT]), now - 0.01 * age))
                self.count["events"] += 1
            if status_n:
                self.status = (bytes(pkt[len(pkt) - status_n:]), now)
            session, nxt = self.session, self.next
        if count:
            self._ack(session, nxt, reply=False)

    def hello(self, cu_answering: bool) -> None:
        """Once a second while the CU link is in use. `cu_answering`: the CU's bytes came since the last hello."""
        with self.lock:
            if self.session is not None:
                self._silent = 0 if self._answered or not cu_answering else self._silent + 1
                if self._silent >= HELLOS_UNANSWERED:
                    log.warning("the CU node no longer answers the journal: crossings from the poll replies again")
                    self.session = None
            self._answered = False
            session, nxt = self.session or 0, self.next
        self._ack(session, nxt, reply=True)

    def _ack(self, session: int, nxt: int, reply: bool) -> None:
        self.send(bytes([MAGIC, ACK, VERSION, int(reply)]) + session.to_bytes(2, "little") + nxt.to_bytes(2, "little"))

    def take(self) -> tuple[list[tuple[bytes, float]], tuple[bytes, float] | None]:
        """(the crossings since the last call, in order; the CU's status if the node sent a new one)."""
        with self.lock:
            events, status = list(self.events), self.status
            self.events.clear()
            self.status = None
        return events, status
