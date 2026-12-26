"""The link to the Control Unit: a single thread that owns the connection.

Responsibilities (docs/bot-protocol.md, safety rules):
- connection + automatic reconnection, version read, bot transport (stock C table or B module);
  transports: "ble", "serial", "sim", and "radio" (radio/cu.py; what differs on it: RADIO_* below);
- continuous `?` poll -> StatusMsg / TimerMsg;
- command queue (buttons, position tower, programming);
- bot throttle: coalescing (≤ 1 send per slot per rail cycle), heartbeat,
  priority E-STOP, throttle 0 forced on every reconnection, throttle 0 +
  hand control back on shutdown. The rules are drive/model.py's, shared with the
  controller interfaces; here: how they reach the CU (C table, B module).

All public methods are thread-safe and non-blocking; events are delivered
via `emit` from the I/O thread.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from carreralib import ControlUnit
from carreralib.connection import Connection
from carreralib.connection import ConnectionError as CUConnectionError
from carreralib.connection import TimeoutError as CUTimeoutError

from ..config import ConnectionConfig, SafetyConfig
from ..drive.model import BotModel
from ..events import (
    BOT_SLOTS,
    C_SLOTS,
    EIGHT_CARS,
    BotSent,
    FirmwareProgress,
    LinkState,
    CuDiag,
    CuLane,
    LinkStats,
    RawFrame,
    StatusMsg,
    TimerMsg,
)
from .bench import C_PROBES, Bench
from .firmware import HW8_APP_START, custom_hw8, hmf_first_address
from .unit import FORBIDDEN_LETTERS, CommandRejected, Parsed, RaceControlUnit, parse_diag, parse_message

logger = logging.getLogger(__name__)

_UNKNOWN = object()  # throttle actually applied by the CU is unknown
# C table (stock V339): the CU drops it ~750 ms after the last frame, so resend well before. Each frame
# costs a poll round trip on this shared link (~50 ms over the AppConnect), which is why it is not the
# interface's 100 ms; [safety] heartbeat_ms can only shorten it.
CTL_HEARTBEAT_S = 0.3
# firmware versions with the C table: added in V338, identical in V339 (V336/V337 do not
# dispatch C); checked against the official images, V339 rebuilt in firmware/reconstruction
CTL_FIRMWARES = ("338", "339")
# pause between two polls: a real CU link waits on I/O anyway, a virtual CU answers at once and
# the loop would starve the app; bot commands, E-STOP and queued commands wake it immediately
POLL_PAUSE_S = 0.004
BOOTLOADER_WAIT_S = 2.0  # after `GB`, time for the bootloader to start (carreralib.fw)
# recovery of a CU on firmware/hw8 (8400+): its bootloader listens ~1.2 s after every reset, so
# `GB` is repeated (one try per reply timeout) while the user power-cycles the CU
RECOVERY_CATCH_S = 60.0
REBOOT_WAIT_S = 3.0  # after the last line, before looking for the rebooted CU
# The radio transport (radio/cu.py): it loses exchanges (bench 2026-12-19: none at 1-2 m, 17-71 % at 5-6 m), each
# a timeout. So on it: the link is lost after this long without any reply, not after max_timeouts misses; a late
# reply is never taken for the next request's (_service); what can be asked twice without harm (version, C table,
# GB, an update line) is asked again.
RADIO_LOST_S = 3.0
# A fade there lasts seconds and ends without notice: once lost, the link is asked for again this soon (not after
# [connection] reconnect_delay), with the reply wait it had learnt, so it is back ~0.2 s after the path is. And
# no lap is lost meanwhile when the CU node keeps its journal (radio/journal.py): the crossings then come from the
# journal alone, each once and in order, with the time the node saw them, and the ones in poll replies are skipped.
RADIO_RECONNECT_S = 0.1
# The wait for one reply follows the round trips measured (their 95th centile, over the last 200): this many
# times it, never under the floor nor over [connection] radio_timeout, which is also the wait until 10 are known,
# on every new connection, and again as soon as a reply came late (the wait was too short: measured afresh).
# A wait cut too short only costs late replies (counted, and sorted out in _service), never a wrong one.
RADIO_TIMEOUT_P95S = 2.5
RADIO_TIMEOUT_MIN_S = 0.08
RADIO_TRIES = 4  # handshake requests
# the C table's heartbeat there: a frame costs ~40 ms instead of the AppConnect's, and several in a row can be
# lost before the CU's 750 ms expiry (fake hub, half of the exchanges lost: 1.6 s without a frame at 300 ms)
RADIO_CTL_HEARTBEAT_S = 0.15
RADIO_FWU_TIMEOUT_S = 0.4  # one update line: ~90 bytes at 19200 baud, a page write (~50 ms), the radio both ways
RADIO_FWU_TRIES = 25  # per line: ~10 s of silence ends the update (the CU stays in its bootloader: recovery)
RADIO_FWU_LAST_TRIES = 5  # the last line restarts the CU: no answer to its repeats is what success looks like too
# the C table refused this many times in a row, none acknowledged between them: this CU does not take C. One `#`
# proves nothing: a late refusal meant for an earlier request reads the same, and so does a C letter that noise on
# the CU's serial line garbled into an unknown one
CTL_REFUSALS = 3


class LinkLost(Exception):
    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code  # LinkState.error_code


class FirmwareFlashed(Exception):
    """Image fully sent: the CU reboots, we reconnect."""


class FirmwareFailed(Exception):
    pass


class _FirmwareJob:
    def __init__(self, lines: list[bytes], recovery: bool):
        self.lines = lines
        self.recovery = recovery  # CU already in bootloader: no `GB`, no handshake
        self.abort = threading.Event()


@dataclass
class _Command:
    label: str
    run: Callable[[RaceControlUnit], object]
    on_done: Callable[[object, Exception | None], None] | None = None


class CULink:
    def __init__(
        self,
        opener: Callable[[], Connection],
        *,
        transport: str,
        device: str | None,
        conn_cfg: ConnectionConfig,
        safety: SafetyConfig,
        emit: Callable[[object], None],
    ):
        self._opener = opener
        self._transport = transport
        self._device = device
        self._cfg = conn_cfg
        self._safety = safety
        self._emit = emit

        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        # bots: desired (app, the shared model) / applied (CU)
        self._bots = BotModel(safety, heartbeat_s=min(safety.heartbeat_ms / 1000,
                                                      RADIO_CTL_HEARTBEAT_S if transport == "radio" else CTL_HEARTBEAT_S),
                              min_gap_s=safety.min_bot_interval_ms / 1000, wake=self._wake.set)
        self._sent: list[object] = [_UNKNOWN] * len(C_SLOTS)  # int | None | _UNKNOWN
        self._sent_at = [0.0] * len(C_SLOTS)
        self._last_known: list[int | None] = [None] * len(C_SLOTS)  # last throttle actually acknowledged
        self._bench: Bench | None = None

        self._high: deque[_Command] = deque()
        self._low: deque[_Command] = deque()
        self._job: _FirmwareJob | None = None
        self._rebooting = False

        self.state = "closed"
        self.version: str | None = None
        self.bots_supported: bool | None = None  # software drivers available (C or B)
        self.bot_transport: str | None = None  # "C" | "E" (C through the BLE module) | "B" | None
        self.bot_module: bool | None = None  # the bot firmware module answers B
        self._heard: int | None = None  # the last status's display byte...
        self._display: int | None = None  # ...as taken into account (`eight`), kept through a lost link
        self.trace = False  # raw frames to the console (excluding polls)
        self.trace_polls = False

        self._ever_connected = False
        self._stats = {"rx": 0, "tx": 0, "bot": 0, "lost": 0}
        self._sense_nib: list[int | None] = [None] * 6  # see _raw
        self._lane_wait: set[int] = set()  # cars that crossed the line since their lane nibble last came (_raw)
        self._passed: int | None = None  # the last car told at the line, until the CU is asked what it saw (_ask_diag)
        self._rtt: float | None = None
        self._cu: RaceControlUnit | None = None  # the open connection's
        self._radio = transport == "radio"
        self._timeout = conn_cfg.radio_timeout if self._radio else conn_cfg.timeout  # one reply
        self._count = {"sent": 0, "answered": 0, "timeouts": 0, "late": 0}  # since RaceLab chose this CU
        self._rtts: deque[float] = deque(maxlen=200)
        self._late_seen = 0
        self._ctl_tried: tuple | None = None  # (values, lanes) of the last C frame sent, answered or not
        self._ctl_refusals = 0  # C tables refused in a row (CTL_REFUSALS)

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="cu-link", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 4.0) -> None:
        """Clean stop: throttle 0 (+ hand control back) on the bots, then close."""
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)
            if self._thread.is_alive():
                logger.error("the link thread did not stop in time")

    # ------------------------------------------------------------ API bots

    def set_bot(self, slot: int, value: int | None) -> None:
        """Desired throttle of the slot (0..15), or None to hand control back to the controller."""
        self._bots.set_bot(slot, value)

    def lane(self, slot: int) -> None:
        self._bots.lane(slot)

    def hold_lane(self, slot: int, on: bool) -> None:
        """Keep the slot's lane button down until told otherwise (see BotModel.hold_lane)."""
        self._bots.hold_lane(slot, on)

    def estop(self) -> None:
        """Emergency stop: throttle 0 on all active bots, before any other frame."""
        self._bots.estop()

    def clear_estop(self) -> None:
        self._bots.clear_estop()

    # ------------------------------------------------------------ hardware test (docs/api.md)

    def pause_heartbeat(self, seconds: float) -> None:
        """Hand-back test: stop refreshing the C table for `seconds` (<= 3 s), so that the CU's
        ~750 ms expiry hands the slots back. Only the idle heartbeat is held: a changed frame
        or an E-STOP still goes out. The pause ends by itself; when it does, the active bots are
        zeroed, never resumed at their old throttle."""
        if self.bot_transport not in ("C", "E"):
            raise ValueError("heartbeat pause: only with the C command")
        self._bots.pause_heartbeat(seconds)

    def resume_heartbeat(self) -> None:
        self._bots.resume_heartbeat()

    @property
    def hb_paused(self) -> bool:
        return self._bots.hb_pause_until > time.monotonic()

    def bench(self, n: int, on_done: Callable[[dict, str | None], None]) -> None:
        """Time `n` round trips of the CU poll (see cu/bench.py); `on_done(result, error)` runs in the link thread."""
        with self._lock:
            if self.state != "connected":
                raise ValueError("CU not connected")
            if self._bench is not None:
                raise RuntimeError("a latency test is already running")
            idle = all(t is None for t in self._bots.targets())
            c_target = min(n, C_PROBES) if self.bot_transport in ("C", "E") and idle else 0
            self._bench = Bench(n, c_target, on_done)
        self._wake.set()

    def bench_cancel(self) -> Bench | None:
        """Stop the run (if any) and hand back what it collected."""
        with self._lock:
            bench, self._bench = self._bench, None
        return bench

    def _bench_end(self, error: str | None = None) -> None:
        with self._lock:
            bench, self._bench = self._bench, None
        if bench is not None:
            try:
                bench.on_done(bench.result(), error)
            except Exception:
                logger.exception("bench callback")

    def resume_bots(self) -> None:
        """Lift the hold set on reconnection (the app has acknowledged throttle 0)."""
        self._bots.resume()

    @property
    def holds(self) -> frozenset[str]:
        return self._bots.holds

    @property
    def eight(self) -> bool | None:
        """The CU's eight-car mode, as its last status said; None: it has none (before 8402)."""
        return self._display == EIGHT_CARS if ControlUnit.ctl_slots(self.version) == 8 else None

    @property
    def bot_slots(self) -> int:
        """How many slots the bots can take: more than 6 where the CU's C table drives car 7 (8401), and car 8
        (eight-car mode; an 8402 out of it is an 8401)."""
        if self.bot_transport not in ("C", "E"):
            return len(BOT_SLOTS)
        return 8 if self.eight else min(7, ControlUnit.ctl_slots(self.version))

    def bot_targets(self) -> list[int | None]:
        return self._bots.targets()

    def bot_applied(self) -> list[int | None]:
        with self._lock:
            return [None if v is _UNKNOWN else v for v in self._sent]  # type: ignore[misc]

    # ------------------------------------------------------------ other commands

    def press(self, button: int) -> None:
        self._queue(self._high, f"T{button}", lambda cu: cu.press(button))

    def reset_timer(self) -> None:
        self._queue(self._high, "=", lambda cu: cu.reset())

    def ignore(self, mask: int) -> None:
        self._queue(self._high, f":{mask:02x}", lambda cu: cu.ignore(mask & 0xFF))

    def clrpos(self) -> None:
        self._queue(self._low, "clrpos", lambda cu: cu.clrpos())

    def setpos(self, address: int, position: int) -> None:
        self._queue(self._low, f"pos{address}={position}", lambda cu: cu.setpos(address, position))

    def setlap(self, lap: int) -> None:
        self._queue(self._low, f"lap={lap}", lambda cu: cu.setlap(lap % 256))

    def seteight(self, on: bool) -> None:
        """Throw the CU's eight-car switch; its next status says it (`eight`)."""
        self._queue(self._high, f"eight={on}", lambda cu: cu.seteight(on))

    def setnumber(self, car: int, forget: int | None = None) -> None:
        """The flashed car without a number becomes car `car` (5..8); first, car `forget` forgets its own."""
        if forget is not None:
            self._queue(self._high, f"car {forget} forgets", lambda cu: self._again(lambda: cu.clrnumber(forget)))
        self._queue(self._high, f"you are car {car}", lambda cu: self._again(lambda: cu.setnumber(car)))

    def setword(self, word: int, address: int, value: int, repeat: int = 1,
                on_done: Callable[[object, Exception | None], None] | None = None) -> None:
        """J programming word (car setup: reserved for the Garage panel)."""
        self._queue(self._high, f"J{word}/{address}={value}",
                    lambda cu: cu.setword(word, address, value, repeat), on_done)

    def send_raw(self, frame: bytes,
                 on_done: Callable[[object, Exception | None], None] | None = None) -> None:
        """Diagnostics console: frame without `"`/`$`, forbidden letters refused."""
        if not frame or frame[0] in FORBIDDEN_LETTERS:
            raise ValueError("empty frame or forbidden command (G/E/F/C)")
        if frame[0:1] == b"B":
            raise ValueError("use the bot commands, not the console, for B")
        self._queue(self._high, f"raw {frame!r}", lambda cu: cu.request(frame), on_done)

    # ------------------------------------------------------------ firmware update

    def firmware_update(self, lines: list[bytes], *, recovery: bool = False) -> None:
        """Flash the image (.HMF lines); progress arrives as FirmwareProgress.

        Flashing runs in the link thread, between two cycles: nothing else is
        sent to the CU meanwhile. `recovery`: the CU stayed in its bootloader
        (interrupted flash), so the lines are sent again directly.
        """
        if not lines:
            raise ValueError("empty image")
        with self._lock:
            if self._job is not None:
                raise RuntimeError("an update is already in progress")
            self._job = _FirmwareJob(list(lines), recovery)
        self._wake.set()

    def firmware_abort(self) -> None:
        job = self._job
        if job is not None:
            job.abort.set()

    @property
    def updating(self) -> bool:
        return self._job is not None

    def _queue(self, q: deque[_Command], label: str, run, on_done=None) -> None:
        with self._lock:
            if len(q) > 200:
                raise RuntimeError("CU command queue full")
            q.append(_Command(label, run, on_done))
        self._wake.set()

    def queue_length(self) -> int:
        with self._lock:
            return len(self._high) + len(self._low)

    # ------------------------------------------------------------ thread I/O

    def _set_state(self, state: str, error: str | None = None, error_code: str | None = None) -> None:
        self.state = state
        self._emit(LinkState(state, self._transport, self._device, self.version,
                             self.bots_supported, error, self.bot_transport, self.bot_module, error_code,
                             self.bot_slots, self.eight))

    def _run(self) -> None:
        while not self._stop.is_set():
            pause = self._cfg.reconnect_delay
            self._journal_in()  # a listener hub may bring the crossings while the CU itself cannot be reached
            self._set_state("lost" if self._ever_connected and not self._rebooting else "connecting")
            try:
                conn = self._opener()
            except Exception as e:  # BLE device not found, port missing…
                logger.warning("cannot connect to the CU: %s", e)
                self._set_state("lost" if self._ever_connected else "connecting", str(e))
                self._stop.wait(self._cfg.reconnect_delay)
                continue
            self._sense_nib = [None] * 6  # a new CU: no stale senses
            cu = RaceControlUnit(conn, on_message=self._dispatch, on_raw=self._raw,
                                 response_timeout=self._timeout)
            if not self._radio:
                self._rtts.clear()  # a new connection starts from the full wait
            cu.count, cu.rtts = self._count, self._rtts
            self._cu = cu
            self._radio_wait(cu)  # the radio's wait: what the round trips before the fade taught
            try:
                job = self._job
                if job is not None and job.recovery:
                    self._flash(cu, job)
                else:
                    self._session(cu)
            except FirmwareFlashed:
                self._rebooting = True
                pause = REBOOT_WAIT_S
                self._set_state("connecting")
            except FirmwareFailed as e:
                self._set_state("lost", str(e))
            except (LinkLost, CUConnectionError, CommandRejected, OSError) as e:
                logger.warning("CU link lost: %s", e)
                if self._radio and isinstance(e, LinkLost):
                    pause = min(pause, RADIO_RECONNECT_S)
                self._bots.hold_at_zero()  # throttle 0 and hold until the app takes control again
                with self._lock:
                    self._sent = [_UNKNOWN] * len(C_SLOTS)
                self._set_state("lost", str(e), getattr(e, "code", None))
            except Exception:
                logger.exception("unexpected error in the CU link")
                self._bots.hold_at_zero()
                self._set_state("lost", "internal error (see the log)")
            finally:
                self._bench_end("link lost")
                try:
                    conn.close()
                except Exception:
                    pass
            if not self._stop.is_set():
                self._stop.wait(pause)
        self._set_state("closed")

    def _session(self, cu: RaceControlUnit) -> None:
        self._handshake(cu)
        heard = (time.monotonic(), self._count["answered"])  # radio: when the CU last answered anything
        timeouts = 0
        last_stats = time.monotonic()
        while True:
            if self._stop.is_set():
                self._shutdown(cu)
                return
            if self._job is not None:
                self._flash(cu, self._job)  # raises FirmwareFlashed / FirmwareFailed
            self._journal_in()
            try:
                self._service(cu)
                timeouts = 0
                if self._wake.wait(POLL_PAUSE_S):
                    self._wake.clear()
            except CUTimeoutError as e:
                timeouts += 1
                self._stats["lost"] += 1
                self._passed = None  # the lost reply may have told another car: the CU would now speak of that one (_ask_diag)
                if self._bench is not None:
                    self._bench.lost += 1
                logger.debug("CU timeout (%d): %s", timeouts, e)
                if self._radio:  # a lost exchange is ordinary there: the silence counts, not the misses
                    if self._count["answered"] != heard[1]:
                        heard = (time.monotonic(), self._count["answered"])
                    if time.monotonic() - heard[0] >= RADIO_LOST_S:
                        raise LinkLost(f"no reply for {RADIO_LOST_S:.0f} s") from e
                elif timeouts >= self._cfg.max_timeouts:
                    raise LinkLost(f"{timeouts} missed replies") from e
            now = time.monotonic()
            if now - last_stats >= 1.0:
                self._publish_stats(now - last_stats)
                last_stats = now

    def _again(self, ask: Callable[[], object], tries: int = RADIO_TRIES, refusals: int = 1) -> object:
        """`ask()`; on the radio, asked again when no reply came (only for what can be received twice).
        `refusals`: asked again after a refusal too, until that many came in a row (CTL_REFUSALS)."""
        for n in range(1, refusals):
            try:
                return self._again(ask, tries)
            except CommandRejected:
                logger.warning("refused (%d in a row): asked again", n)
        for _ in range(tries - 1 if self._radio else 0):
            try:
                return ask()
            except CUTimeoutError:
                self._stats["lost"] += 1
        return ask()

    def _handshake(self, cu: RaceControlUnit) -> None:
        """Version, bot transport, and the bots back in a known state (throttle 0), before any poll."""
        try:
            self.version = self._again(cu.version)
        except (CommandRejected, CUTimeoutError) as e:
            raise LinkLost("the CU does not give its version (powered off, or stuck in update mode?)",
                           "no_version") from e
        try:
            module = cu.probe_bots()
        except CUTimeoutError:
            # Hardware-8 (STM32, v8xxx) CUs answer the version and the status but silently
            # ignore unknown commands (no '#' refusal): prove the link is alive with a
            # status poll, then treat the missing B answer as "stock firmware" (no module).
            try:
                self._again(cu.poll_message)
            except (CUTimeoutError, CommandRejected) as e:
                raise LinkLost("the CU does not answer at all (powered off?)") from e
            module = False
            logger.info("the CU answers but ignores B/A (hardware 8?): no bot module")
        transport = self._choose_transport(self.version, module)
        self._rebooting = False
        self._ctl_refusals = 0
        with self._lock:
            self.bot_module = module
            self.bot_transport = transport
            self.bots_supported = transport is not None
        self._bots.set_slots(self.bot_slots)
        self._bots.forget()
        target = self._bots.targets()
        if transport in ("C", "E"):
            # throttle 0 on the app's bots, every other slot on its controller
            frame = self._bots.frame(time.monotonic())
            try:
                if transport == "E":
                    cu.stream_open()
                self._again(lambda: cu.setctl(list(frame.values), stream=transport == "E"), refusals=CTL_REFUSALS)
            except (CommandRejected, CUTimeoutError) as e:
                # an adapter that filters C: it refuses it ('#'), or drops it silently like the Carrera
                # BLE module (AppConnect) does, which only relays the stock commands (bench 2026-12-14).
                # A silent drop must not pass for a dead link: the status poll proves the CU answers.
                if isinstance(e, CUTimeoutError):
                    try:
                        self._again(cu.poll_message)
                    except (CUTimeoutError, CommandRejected) as e2:
                        raise LinkLost("the CU does not answer at all (powered off?)") from e2
                logger.error("the CU (or its adapter) rejects or drops the C command: no C table")
                transport = "B" if module else None
                with self._lock:
                    self.bot_transport = transport
                    self.bots_supported = transport is not None
                self._bots.set_slots(self.bot_slots)
            else:
                self._bots.sent(frame, time.monotonic())
                for slot, value in enumerate(frame.values):
                    self._mark_sent(slot, value)
                if module and not self._ever_connected and self._safety.release_all_on_connect:
                    for slot in BOT_SLOTS:  # a previous B session may have left the module active
                        cu.botrelease(slot)
        if transport == "B":
            # no other frame before the CU is back in a known state:
            # throttle 0 on the app's bots, and (first connection) control handed
            # back on the other slots: a previous crash may have left a bot active.
            release = not self._ever_connected and self._safety.release_all_on_connect
            for slot in BOT_SLOTS:
                if target[slot] is not None:
                    cu.setbot(slot, 0)
                    self._mark_sent(slot, 0)
                else:
                    if release:
                        cu.botrelease(slot)
                    self._mark_sent(slot, None)
        self._ever_connected = True
        self._set_state("connected")

    def _service(self, cu: RaceControlUnit) -> None:
        was, self._display = self.eight, self._heard  # here only: a status may come in while a C frame is on its way
        if self.eight != was:  # the switch was thrown, by whoever
            self._bots.set_slots(self.bot_slots)
            self._set_state("connected")
        # radio: the reply to a request that got none may still be on its way, and the next request of the same
        # letter would take it for its own (then every reply for the one before). So while a letter is in doubt
        # (RaceControlUnit.doubt), no new request of it:
        # - after a silent poll, the next request is the C table when there is one (sent again, which it needs
        #   anyway), else a version request. A late status or lap that turns up goes to the app as it is;
        # - after a silent C frame, the same frame again, as often as it takes: the acknowledgement of either
        #   copy says the CU has this table. C stays in doubt (the other copy's may follow) until a request of
        #   another letter is answered: the poll below. A frame that changed meanwhile waits for that poll.
        # Replies come in order, so once a request is answered nothing older is left.
        doubt = cu.doubt if self._radio else ()
        ctl = self.bot_transport in ("C", "E")
        if ctl and b"C" in doubt:
            if not self._service_ctl(cu, same_as=self._ctl_tried) and b"?" in doubt:
                cu.request(b"0")
        elif b"?" in doubt:
            if not (ctl and self._service_ctl(cu, force=True)):
                cu.request(b"0")
        elif ctl:
            self._service_ctl(cu)
        elif self.bot_transport == "B":
            self._service_bots(cu)
        cmd = None
        with self._lock:
            if self._high:
                cmd = self._high.popleft()
            elif self._low:
                cmd = self._low.popleft()
        if cmd is not None:
            self._run_command(cu, cmd)
        msg = cu.poll_message()
        if cu.last_rtt is not None:
            self._rtt = cu.last_rtt if self._rtt is None else 0.8 * self._rtt + 0.2 * cu.last_rtt
        bench = self._bench
        if bench is not None:
            if cu.last_rtt is not None and len(bench.poll) < bench.n - bench.lost:
                bench.poll.append(cu.last_rtt)
            if bench.finished():
                self._bench_end()
        if msg is not None:
            self._dispatch(msg)
        # no other crossing, no command, no new throttle waits. (Radio: the poll has just been answered, so no older reply
        # to an `I` is on its way)
        if (self._passed is not None and isinstance(msg, ControlUnit.Status)
                and not (self._high or self._low or self._wake.is_set())):
            self._ask_diag(cu)

    def _ask_diag(self, cu: RaceControlUnit) -> None:
        """What the CU measured of the car that has just crossed (`I`), once: a reply that is lost is not asked again."""
        slot, self._passed = self._passed, None
        try:
            data = parse_diag(cu.request(b"I"))
        except CommandRejected:
            return
        if data is not None:
            self._emit(CuDiag({"slot": slot, **data}, time.monotonic()))

    def _service_bots(self, cu: RaceControlUnit) -> None:
        now = time.monotonic()
        heartbeat = self._safety.heartbeat_ms / 1000  # the module's watchdog is 1 s, the C table's 0.75 s
        min_gap = self._bots.min_gap_s
        urgent, lanes, target = self._bots.take()
        with self._lock:
            sent = list(self._sent)
            sent_at = list(self._sent_at)
        if urgent:
            for slot in BOT_SLOTS:
                if target[slot] is not None or sent[slot] not in (None, _UNKNOWN):
                    self._send_bot(cu, slot, 0)
                    sent[slot] = 0
                    sent_at[slot] = now
        for slot in BOT_SLOTS:
            want = target[slot]
            have = sent[slot]
            if want is None:
                if have is not None:
                    self._send_bot(cu, slot, None)
            elif want != have:
                if now - sent_at[slot] >= min_gap or have is _UNKNOWN:
                    self._send_bot(cu, slot, want)
            elif now - sent_at[slot] >= heartbeat:
                self._send_bot(cu, slot, want)
        for slot in lanes:
            if target[slot] is not None:
                try:
                    cu.botlane(slot)
                    self._stats["bot"] += 1
                    self._emit(BotSent(slot, target[slot], lane=True, host_t=time.monotonic()))
                except CommandRejected:
                    logger.warning("lane change refused (slot %d)", slot)

    def _choose_transport(self, version: str | None, module: bool) -> str | None:
        """C on a V338/V339 CU (stock or ours: no custom firmware needed) or on the custom hardware 8
        firmware (8400+, firmware/hw8), else B if the module answers. The stock hardware 8 firmware
        (8339) is mute to C, A and B (probed 2026-10-18)."""
        ctl = bool(version) and ((version[0] == "5" and version[1:4] in CTL_FIRMWARES)
                                 or custom_hw8(version))
        # the Carrera BLE module relays only the stock letters: on it, firmware/hw8 takes the table
        # through the module's F/E stream instead ("E"); a stock V338/V339 has no way around it
        table = "E" if ctl and self._transport == "ble" and custom_hw8(version) else "C"
        if self._cfg.bot_source == "interface":
            return None  # the controller interface drives the bots: no CU table
        pref = self._cfg.bot_transport
        if pref == "C":
            return table if ctl else None
        if pref == "B":
            return "B" if module else None
        return table if ctl else ("B" if module else None)

    def _service_ctl(self, cu: RaceControlUnit, force: bool = False, same_as: tuple | None = None) -> bool:
        """Software drivers through the C table: one frame for every slot. True if one went out.
        `force`: now, changed or not. `same_as`: only if it is still that (values, lanes), sent again."""
        now = time.monotonic()
        bench = self._bench
        frame = self._bots.frame(now, probe=bench is not None and bench.wants_c_probe(),
                                 force=force or same_as is not None)
        if frame is None or (same_as is not None and (frame.values, frame.lanes) != same_as):
            return False
        self._ctl_tried = (frame.values, frame.lanes)
        try:
            cu.setctl(list(frame.values), frame.lanes, stream=self.bot_transport == "E")
        except CommandRejected:
            self._ctl_refusals += 1
            if self._ctl_refusals < CTL_REFUSALS:
                logger.warning("the CU refused the C table (%d in a row): sent again", self._ctl_refusals)
                cu.doubt.add(b"C")  # radio: the same table next (_service), its acknowledgement may still come
                return False
            logger.error("the CU (or its adapter) rejects the C command")
            with self._lock:
                self.bot_transport = "B" if self.bot_module else None
                self.bots_supported = self.bot_transport is not None
                self._sent = [_UNKNOWN] * len(C_SLOTS)
            self._bots.set_slots(self.bot_slots)
            self._set_state("connected", "C command rejected by the CU")
            return False
        self._ctl_refusals = 0
        if same_as is not None:
            cu.doubt.add(b"C")  # the other copy's acknowledgement may still come
        self._bots.sent(frame, now)
        if bench is not None and cu.last_rtt is not None:
            bench.c.append(cu.last_rtt)
        self._stats["bot"] += 1
        for slot, value in enumerate(frame.values):
            if value is not None or frame.prev is None or frame.prev[0][slot] is not None:
                self._mark_sent(slot, value)
        for slot, value, lane in frame.changes():
            self._emit(BotSent(slot, value, lane=lane, host_t=time.monotonic()))
        return True

    def _send_bot(self, cu: RaceControlUnit, slot: int, value: int | None) -> None:
        try:
            if value is None:
                cu.botrelease(slot)
            else:
                cu.setbot(slot, value)
        except CommandRejected:
            logger.error("the CU rejects the B command: firmware without bot module?")
            with self._lock:
                self.bots_supported = False
            self._set_state("connected", "B command rejected by the CU")
            return
        self._stats["bot"] += 1
        self._mark_sent(slot, value)
        self._emit(BotSent(slot, value, host_t=time.monotonic()))

    def _mark_sent(self, slot: int, value: int | None) -> None:
        with self._lock:
            self._sent[slot] = value
            self._last_known[slot] = value
            self._sent_at[slot] = time.monotonic()

    def _run_command(self, cu: RaceControlUnit, cmd: _Command) -> None:
        result, error = None, None
        try:
            result = cmd.run(cu)
        except CommandRejected as e:
            error = e
            logger.warning("command rejected by the CU: %s", cmd.label)
        except ValueError as e:
            error = e
            logger.warning("invalid command %s: %s", cmd.label, e)
        except CUTimeoutError as e:
            error = e
            logger.warning("no response to %s", cmd.label)
        if cmd.on_done is not None:
            try:
                cmd.on_done(result, error)
            except Exception:
                logger.exception("command callback")

    def _shutdown(self, cu: RaceControlUnit) -> None:
        target = self._bots.targets()
        with self._lock:
            active = [s for s in BOT_SLOTS if self._sent[s] is not None or target[s] is not None]
            supported = self.bots_supported
            transport = self.bot_transport
        if not supported:
            return
        if transport in ("C", "E"):
            try:
                self._again(lambda: cu.setctl(list(self._bots.final_frame().values), stream=transport == "E"))
            except Exception:
                logger.warning("could not release the C table (it expires by itself in ~0.75 s)")
            return
        for slot in active:
            try:
                cu.setbot(slot, 0)
                if self._safety.release_on_exit:
                    cu.botrelease(slot)
                self._mark_sent(slot, None if self._safety.release_on_exit else 0)
            except Exception as e:
                logger.error("shutdown: cannot stop bot %d (%s)", slot, e)

    def _flash(self, cu: RaceControlUnit, job: _FirmwareJob) -> None:
        total, done = len(job.lines), 0

        def progress(stage: str, error: str | None = None) -> None:
            self._emit(FirmwareProgress(stage, done, total, error, time.monotonic()))

        try:
            self._set_state("updating")
            progress("prepare")
            with self._lock:
                # nothing from the old session may be sent after the restart
                self._high.clear()
                self._low.clear()
                self._bots.clear()
            if not job.recovery and self.bot_transport in ("C", "E"):
                # rails: no host value during the flash
                self._again(lambda: cu.setctl([None] * 6, stream=self.bot_transport == "E"))
            if not job.recovery and self.bot_module:
                for slot in BOT_SLOTS:  # rails: no active bot during the flash
                    cu.setbot(slot, 0)
                    cu.botrelease(slot)
            cu.firmware_mode = True
            if self._radio:
                cu.firmware_timeout = RADIO_FWU_TIMEOUT_S
            if not job.recovery:
                progress("bootloader")
                # radio: `GB` again if unanswered (the application takes it, or the bootloader it started: both "G$")
                self._again(cu.fwu_start)
                if self._stop.wait(BOOTLOADER_WAIT_S):
                    raise FirmwareFailed("app shut down during the update")
            elif hmf_first_address(job.lines) == HW8_APP_START:
                progress("bootloader")
                self._catch_bootloader(cu, job)
            last, refused = 0.0, False
            for done, line in enumerate(job.lines, 1):
                if job.abort.is_set() or self._stop.is_set():
                    done -= 1
                    raise FirmwareFailed(f"update interrupted at line {done + 1}/{total}")
                if self._radio:
                    refused = self._radio_line(cu, line, last=done == total, refused=refused)
                else:
                    cu.fwu_write(line)
                now = time.monotonic()
                if now - last >= 0.1 or done == total:
                    progress("write")
                    last = now
            progress("reboot")
        except FirmwareFailed as e:
            progress("failed", str(e))
            raise
        except (CommandRejected, CUConnectionError, OSError, ValueError) as e:
            where = f"line {done}/{total}" if done else "entering update mode"
            reason = ("rejected by the CU" if isinstance(e, CommandRejected)
                      else "no response" if isinstance(e, CUTimeoutError) else str(e) or type(e).__name__)
            message = f"failed ({where}): {reason}"
            progress("failed", message)
            raise FirmwareFailed(message) from e
        finally:
            cu.firmware_mode = False
            with self._lock:
                self._job = None
                self._sent = [None] * len(C_SLOTS)  # the CU restarts without bots (or stays in bootloader)
                self._last_known = [None] * len(C_SLOTS)
        self.version, self.bots_supported = None, None
        self.bot_transport, self.bot_module = None, None
        raise FirmwareFlashed()

    def _radio_line(self, cu: RaceControlUnit, line: bytes, *, last: bool, refused: bool) -> bool:
        """One update line over the radio, sent again while nothing answers. True if the CU refused it.

        A line is tied to its place in the image (firmware/hw8/boot/hexline.c decodes it with the count of bytes
        before it), so the bootloader takes it once: when only the reply was lost, the repeat is refused ("E!").
        A refusal at the first try is not the end either (a late reply to the line before reads the same): the
        next line tells which it was (accepted: this one was in; refused at once too, `refused`: a real refusal,
        nothing after it can pass). The last line restarts the CU,
        which no longer answers its repeats: unanswered, it is left to the check of the restarted CU
        (FirmwareUpdate, "verifying")."""
        unanswered = False
        for _ in range(RADIO_FWU_LAST_TRIES if last else RADIO_FWU_TRIES):
            try:
                cu.fwu_write(line)
                return False
            except CUTimeoutError:
                unanswered = True
                self._stats["lost"] += 1
            except CommandRejected:
                if unanswered:
                    return False  # the repeat of a line whose reply was lost
                if refused or last:
                    raise
                return True
        if not last:
            raise CUTimeoutError("no response")
        return False

    def _catch_bootloader(self, cu: RaceControlUnit, job: _FirmwareJob) -> None:
        """Hardware 9 recovery: a hung application never answers `GB`, so keep asking until the
        bootloader does, in its listening window after the power cycle the user does now."""
        deadline = time.monotonic() + RECOVERY_CATCH_S
        logger.warning("recovery: power-cycle the CU now (waiting for its bootloader)")
        while time.monotonic() < deadline:
            if job.abort.is_set() or self._stop.is_set():
                raise FirmwareFailed("update interrupted before the bootloader answered")
            try:
                cu.fwu_catch(self._timeout)
                return
            except (CommandRejected, CUTimeoutError):
                continue
        raise FirmwareFailed("the bootloader did not answer: power-cycle the CU during the recovery")

    def unsafe_slots(self) -> list[int]:
        """Slots whose last throttle acknowledged by the CU was not 0 (link lost at shutdown).

        None with the C table: the CU drops it by itself ~0.75 s after the last frame."""
        with self._lock:
            if self.bot_transport in ("C", "E"):
                return []
            return [s for s in BOT_SLOTS if self._last_known[s] not in (None, 0)]

    def _journal(self):
        """The CU node's journal (radio/journal.py), on the radio transport."""
        return getattr(getattr(self._cu, "_conn", None), "journal", None)

    def _journal_in(self) -> None:
        """The crossings the CU node kept (during a fade, or because a reply was lost), each with the time the
        node saw it; and the CU's status when the node polled it itself."""
        journal = self._journal()
        if journal is None:
            return
        events, status = journal.take()
        for raw, seen in events + ([status] if status else []):
            msg = parse_message(raw)
            if msg is not None:
                self._dispatch(msg, seen)

    def _radio_wait(self, cu: RaceControlUnit) -> None:
        """The wait for one reply on the radio, from the round trips measured (RADIO_TIMEOUT_*)."""
        rtts = sorted(self._rtts)
        if self._radio and len(rtts) >= 10:
            p95 = rtts[int(len(rtts) * 0.95)]
            cu.set_timeout(min(self._timeout, max(RADIO_TIMEOUT_MIN_S, RADIO_TIMEOUT_P95S * p95)))

    def _dispatch(self, msg: Parsed, seen: float | None = None) -> None:
        """`seen`: from the CU node's journal, when the node saw it (host clock)."""
        if seen is None and isinstance(msg, ControlUnit.Timer) and getattr(self._journal(), "active", False):
            return  # a crossing in a poll reply: the journal brings it too, once and in its place
        now = time.monotonic() if seen is None else seen
        self._stats["rx"] += 1
        if isinstance(msg, ControlUnit.Status):
            self._heard = msg.display
            self._emit(StatusMsg(tuple(msg.fuel), msg.start, msg.mode, tuple(msg.pit),
                                 msg.display, now))
        elif isinstance(msg, ControlUnit.Timer):
            self._emit(TimerMsg(msg.address, msg.timestamp, msg.sector, now))
            if msg.sector == 1:
                self._lane_wait.add(msg.address)
                if ControlUnit.ctl_slots(self.version) == 8 and self._transport != "ble":  # its module does not relay `I`
                    self._passed = msg.address

    def _raw(self, direction: str, data: bytes) -> None:
        if direction == "tx":
            self._stats["tx"] += 1
        elif data[:2] == b"?:" and len(data) >= 18 and 0x30 <= data[15] <= 0x37:  # hw8 firmware: nibble k
            k, nib = data[15] - 0x30, data[16] & 15
            if k < 6:
                self._sense_nib[k] = nib  # the track senses
            else:  # k 6-7: each car's lane at its last finish-line crossing, sent once per crossing (CuLane)
                for i in range(4 * (k - 6), min(4 * (k - 6) + 4, 8)):
                    if i in self._lane_wait:
                        self._lane_wait.discard(i)
                        self._emit(CuLane(i, nib >> (i % 4) & 1, time.monotonic()))
        if not self.trace:
            return
        noise = data == b"?" if direction == "tx" else data[:2] == b"?:"
        if noise and not self.trace_polls:
            return
        self._emit(RawFrame(direction, data, time.monotonic()))

    def _publish_stats(self, dt: float) -> None:
        s, self._stats = self._stats, {"rx": 0, "tx": 0, "bot": 0, "lost": 0}
        n = self._sense_nib  # [shunt lo, mid, hi, rail lo, mid, hi]; a stock CU sends "00": never complete
        full = None not in n
        rtts = sorted(self._rtts)
        p50 = round(rtts[len(rtts) // 2] * 1000, 1) if rtts else None
        p95 = round(rtts[int(len(rtts) * 0.95)] * 1000, 1) if rtts else None
        cu = self._cu
        if self._radio and cu is not None:
            if self._count["late"] != self._late_seen:  # replies came after the wait: it was too short
                self._late_seen = self._count["late"]
                self._rtts.clear()
                cu.set_timeout(self._timeout)
            else:
                self._radio_wait(cu)
        self._emit(LinkStats(
            rail_v=round((n[3] | n[4] << 4 | n[5] << 8) * 0.00405, 2) if full else None,
            track_a=round((n[0] | n[1] << 4 | n[2] << 8) * 0.03545, 2) if full else None,
            rtt_ms=None if self._rtt is None else self._rtt * 1000,
            rx_per_s=s["rx"] / dt,
            tx_per_s=s["tx"] / dt,
            bot_tx_per_s=s["bot"] / dt,
            queue=self.queue_length(),
            loss_pct=round(100 * s["lost"] / s["tx"]) if s["tx"] else None,
            **self._count, rtt_p50_ms=p50, rtt_p95_ms=p95,
        ))
