"""Tolerant ControlUnit: robust request/response + routing of spontaneous messages.

`carreralib.ControlUnit.request` waits for a response that starts with the
letter sent and discards the rest. Here, any status or timing message
received while waiting is decoded and handed to the link instead of being
lost, a `#` / empty response is an explicit refusal, and the wait is bounded.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable

from carreralib import ControlUnit, protocol
from carreralib.connection import Connection, TimeoutError

logger = logging.getLogger(__name__)

# Letters the app must never emit as raw requests (docs/protocol.md §8):
# G = bootloader, E/F = firmware update blocks (allowed in update mode only),
# C = controller table, only through setctl() (strictly built frame).
FORBIDDEN_LETTERS = frozenset(b"GEFC")
FIRMWARE_LETTERS = frozenset(b"GEF")
FIRMWARE_TIMEOUT_S = 5.0  # like carreralib.fw: the bootloader can be slow to answer

Parsed = ControlUnit.Status | ControlUnit.Timer


class CommandRejected(Exception):
    """The CU answered `#` (unknown command, e.g. `B` on stock firmware)."""


def parse_message(res: bytes) -> Parsed | None:
    """Decode a `?:` status or a `?<addr>…` timing event (see ControlUnit.poll)."""
    try:
        if res.startswith(b"?:"):
            try:
                parts = protocol.unpack("2x8YYYBYC", res)
            except protocol.ChecksumError:
                # recent CUs add two unknown bytes
                parts = protocol.unpack("2x8YYYBYxxC", res)
            fuel, (start, mode, pitmask, display) = parts[:8], parts[8:]
            pit = tuple(pitmask & (1 << n) != 0 for n in range(8))
            return ControlUnit.Status(tuple(fuel), start, mode, pit, display)
        if res.startswith(b"?") and len(res) >= 11:
            address, timestamp, sector = protocol.unpack("xYIYC", res)
            if 1 <= address <= 8:
                return ControlUnit.Timer(address - 1, timestamp, sector)
    except (protocol.ChecksumError, IndexError, ValueError):
        logger.debug("unreadable message %r", res)
    return None


CUT_RULES = (None, "limit", "hard_limit", "collapse")


def parse_diag(res: bytes) -> dict | None:
    """The answer to `I` of our hw8 firmware, 8402 on (docs/protocol.md): 8 numbers of 3 nibbles, low first. None: another
    answer (V339 and 8401 send the letter alone)."""
    if len(res) != 27:
        return None
    try:
        nibbles = protocol.unpack("2x24YC", res)
    except protocol.ChecksumError:
        return None
    n = [a | b << 4 | c << 8 for a, b, c in zip(nibbles[::3], nibbles[1::3], nibbles[2::3])]
    return {
        # the light the line saw last: the address it reads as (4 and 5 are the lights cars 5 to 8 share), the sensor
        # (0 = A, 1 = B), how many blinks; the middle, longest and shortest of the eight after the first, in us
        "address": n[0] & 7, "sensor": n[0] >> 3 & 1, "blinks": n[1], "middle_us": n[2], "high_us": n[3], "low_us": n[4],
        # the last cut of the short-circuit protection; the current is uncalibrated, as LinkStats.track_a
        "cut": {"rule": CUT_RULES[n[5]], "peak_a": round(n[6] * 0.03545, 2), "ms": n[7] * 10} if n[5] in (1, 2, 3) else None,
    }


class RaceControlUnit(ControlUnit):
    """carreralib ControlUnit + tolerant requests + bot commands."""

    def __init__(self, conn: Connection, *, on_message: Callable[[Parsed], None],
                 on_raw: Callable[[str, bytes], None] | None = None,
                 response_timeout: float = 1.0):
        super().__init__(conn)
        self._conn = conn
        self._on_message = on_message
        self._on_raw = on_raw or (lambda direction, data: None)
        self._response_timeout = response_timeout
        self.last_rtt: float | None = None
        self.firmware_mode = False  # update in progress: G/E/F allowed
        self.firmware_timeout = FIRMWARE_TIMEOUT_S  # wait for one reply in update mode
        # the link's own, handed to each connection's unit: requests sent / answered / left without a reply, replies
        # that were not the awaited one (the CU never speaks unasked: the late reply to an earlier request), and
        # the round trips of the answered ones (s)
        self.count = {"sent": 0, "answered": 0, "timeouts": 0, "late": 0}
        self.rtts: deque[float] = deque(maxlen=200)
        # letters of the requests left without a reply since the last answered one: their replies may still come,
        # and a new request of the same letter would take one for its own (cu/link.py, radio)
        self.doubt: set[bytes] = set()

    def set_timeout(self, seconds: float) -> None:
        """The wait for one reply, on a connection whose own wait can follow (the radio's)."""
        self._response_timeout = self._conn.timeout = seconds

    def setctl(self, throttles, lanes=(), *, stream=False):
        """`C` frame: host values for controllers 0..5, and cars 7 and 8 on a CU that has them (carreralib ctl_frame).

        `stream`: the same table for firmware/hw8 through the Carrera BLE module, which drops `C`
        (it relays only the stock letters): an `F` block "A" + one char per address, then `E`, which
        the module turns into one `E` line for the CU. Needs `stream_open` first on the connection.
        """
        self._checkslots(len(throttles))
        if not stream:
            return self.request(self.ctl_frame(throttles, lanes), _ctl=True)
        data = self.stream_frame(throttles, lanes)
        f = b"F" + bytes([len(data)]) + data
        self._on_raw("tx", f)
        self._conn.send(f)        # no wait: its "F" ack is skipped by the E request below, one
        return self.request(protocol.pack("cC", b"E"), _ctl=True)   # exchange for both (bench 2026-12-14)

    @staticmethod
    def stream_frame(throttles, lanes=()):
        """firmware/hw8's compact C table (app/protocol.c, case 'E'): "A", then per address '0' +
        value (throttle 0..15, + 16 lane button down, + 32 host-held throttle 0, like C's 'P'; '0'
        alone: no host value); without car 7, a pad: 8 bytes, 9 with car 8, under the module's 12-byte F limit."""
        if not 6 <= len(throttles) <= 8:
            raise ValueError("the table needs 6 values (addresses 0..5), 7 or 8")
        data = bytearray(b"A")
        for address, value in enumerate(throttles):
            if value is None:
                data.append(ord("0"))
                continue
            if value < 0 or value > 15:
                raise ValueError("Throttle value out of range")
            data.append(ord("0") + (value or 32) + (16 if address in lanes else 0))
        return bytes(data.ljust(8, b"0"))

    def stream_open(self):
        """Bare `G`: opens the Carrera BLE module's F/E stream (an F before it hangs the module until
        a power cycle, bench 2026-12-14). firmware/hw8 leaves the race alone on a bare G."""
        return self.request(b"G", _ctl=True)

    def fwu_catch(self, timeout: float) -> None:
        """`GB` with a short wait: recovery of a CU on firmware/hw8 (8400+), whose bootloader
        only listens ~1.2 s after a reset. Raises TimeoutError or CommandRejected if missed."""
        self.request(protocol.pack("ccC", b"G", b"B"), timeout=timeout)

    def request(self, buf, maxlength=None, *, _ctl=False, timeout: float | None = None):
        """Send `buf` and return the response that starts with its letter.

        Raises CommandRejected on `#` / empty response, TimeoutError if nothing
        usable arrives before the deadline.
        """
        allowed = (self.firmware_mode and buf[0] in FIRMWARE_LETTERS) or (_ctl and buf[0:1] in (b"C", b"G", b"F", b"E"))
        if buf[0] in FORBIDDEN_LETTERS and not allowed:
            raise ValueError(f"command forbidden from the app: {buf[:1]!r}")
        letter = buf[0:1]
        t0 = time.monotonic()
        if timeout is None:
            timeout = self.firmware_timeout if self.firmware_mode else self._response_timeout
        deadline = t0 + timeout
        self._on_raw("tx", bytes(buf))
        self._conn.send(buf)
        self.count["sent"] += 1

        def answered(res):
            self.doubt.clear()  # replies come in order: nothing older than this one is still on its way
            self.last_rtt = time.monotonic() - t0
            self.rtts.append(self.last_rtt)
            self.count["answered"] += 1
            return res

        while True:
            try:
                res = bytes(self._conn.recv(maxlength))
            except TimeoutError:
                if self.firmware_mode and time.monotonic() < deadline:
                    continue  # wait longer for the response, resending nothing
                self.count["timeouts"] += 1
                self.doubt.add(bytes(letter))
                raise
            self._on_raw("rx", res)
            if not res or res == b"#" or (self.firmware_mode and b"!" in res):
                # firmware/hw8's bootloader echoes the letter at once, so a refused frame ends "!$"
                # (read "E!" on serial, "?!" over BLE) instead of a lone "#"
                self.count["answered"] += 1
                raise CommandRejected(letter.decode(errors="replace"))
            msg = parse_message(res)
            if msg is not None:
                if letter == b"?":
                    return answered(res)
                self.count["late"] += 1
                self._on_message(msg)  # the reply to an earlier poll: a status or a lap, kept
            elif res.startswith(letter):
                return answered(res)
            elif res == b"?" + letter:
                # BLE: a "B$" echo is returned as "?B" by BLEConnection.recv
                return answered(letter)
            else:
                self.count["late"] += 1
                logger.debug("unexpected response to %r: %r", buf, res)
            if time.monotonic() > deadline:
                self.count["timeouts"] += 1
                self.doubt.add(bytes(letter))
                raise TimeoutError(f"no response to {buf!r}")

    def poll_message(self) -> Parsed | None:
        res = self.request(b"?")
        return parse_message(res)

    def probe_bots(self) -> bool:
        """Does the firmware know the B command? (`B0A` = hand control back to slot 0: no effect.)

        Only an explicit refusal (`#`) means "stock firmware"; no response is
        retried, then treated as a failing link.
        """
        for _ in range(3):
            try:
                self.botrelease(0)
                return True
            except CommandRejected:
                return False
            except TimeoutError:
                continue
        raise TimeoutError("the CU does not answer the bot module probe")
