"""Messages exchanged between the CU link (I/O thread) and the app (asyncio loop).

The CU link only transports: it converts CU responses into typed messages,
timestamped on reception (`host_t` = time.monotonic()). All the logic (laps,
standings, bots) lives on the app side.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Bits of the status `mode` field (see carreralib ControlUnit.Status)
FUEL_MODE = 0x1
REAL_MODE = 0x2
PIT_LANE_MODE = 0x4
LAP_COUNTER_MODE = 0x8
EIGHT_CARS = 9  # its `display` field while the CU drives eight cars (LinkState.eight)

# CU buttons (T command)
BUTTON_PACE = 1
BUTTON_START = 2
BUTTON_SPEED = 5
BUTTON_BRAKE = 6
BUTTON_FUEL = 7
BUTTON_CODE = 8

BOT_SLOTS = range(6)  # addresses drivable by the B command (firmware v1)
C_SLOTS = range(8)  # by the C table: cars 7 and 8 only on a CU that has them (LinkState.bot_slots)
ALL_SLOTS = range(8)  # 0-5 controllers, 6 ghost (autonomous car), 7 pace car


@dataclass(frozen=True)
class StatusMsg:
    """CU status (':' response to the poll)."""

    fuel: tuple[int, ...]  # 8 levels 0..15
    start: int  # raw start phase (see lights_for_phase)
    mode: int  # bits FUEL_MODE | REAL_MODE | PIT_LANE_MODE | LAP_COUNTER_MODE
    pit: tuple[bool, ...]  # 8 booleans "in the pit lane"
    display: int  # 6 or 8 drivers, or EIGHT_CARS
    host_t: float


@dataclass(frozen=True)
class CuLane:
    """Which finish-line sensor saw a car at its last crossing (our hw8 firmware only: status nibbles 6-7).

    The CU track has one sensor per lane; which lane of the map is sensor A depends on how the track is laid, so
    the consumers map it (the position merger learns it). Sent once after each finish-line crossing."""

    address: int  # 0..7
    sensor: int  # 0 = A, 1 = B
    host_t: float


@dataclass(frozen=True)
class CuDiag:
    """What the CU measured of the last car at its line and of its last power cut (`I`, our hw8 firmware from 8402 on;
    cu/unit.py parse_diag), asked once after a crossing: how long the line sees a light, what the rails carry."""

    data: dict
    host_t: float


@dataclass(frozen=True)
class TimerMsg:
    """Finish-line crossing (sector 1) or Check Lane crossing (sectors 2-3)."""

    address: int  # 0..7
    timestamp: int  # CU clock, ms, 32 bits
    sector: int  # 1..3
    host_t: float


@dataclass(frozen=True)
class LinkState:
    """Link state, emitted on every transition."""

    state: str  # "connecting" | "connected" | "updating" | "lost" | "closed"
    transport: str  # "ble" | "serial" | "radio" | "sim"
    device: str | None = None
    version: str | None = None  # ex. "5339"
    bots_supported: bool | None = None  # software drivers available (C or B); None = not probed yet
    error: str | None = None
    bot_transport: str | None = None  # "C" (stock controller table) | "B" (bot module) | None
    bot_module: bool | None = None  # the bot firmware module answers B
    error_code: str | None = None  # "no_version": the CU answers but gives no version (stuck in update mode?)
    bot_slots: int = 6  # how many slots the bots can take on this CU: 7 from version 8401 on, 8 in its eight-car mode
    eight: bool | None = None  # the CU's eight-car mode (8402 on); None: it has none


@dataclass(frozen=True)
class InterfaceState:
    """A controller interface (racelab/drive/): on every transition, and on each feedback line."""

    kind: str  # "serial", or a plugin's own kind
    state: str  # "connecting" (never opened yet) | "connected" | "lost" | "closed"
    device: str | None = None
    error: str | None = None
    info: dict = field(default_factory=dict)  # the device's last feedback (key=value), if it gives any


@dataclass(frozen=True)
class LinkStats:
    """Periodic link statistics (≈ 1 Hz)."""

    rtt_ms: float | None  # average round trip of a request
    rx_per_s: float  # responses received per second
    tx_per_s: float  # frames sent per second
    bot_tx_per_s: float  # of which B commands
    queue: int  # queued commands
    # our hw8 firmware (8400+) only: the raw track senses it spreads over the status bytes 15-16, one nibble a
    # reply (firmware/hw8/app/protocol.c). None on any other CU. Both uncalibrated (firmware/hw8/include/board.h)
    rail_v: float | None = None  # rail voltage, ~4.05 mV per count (bench 2026-12-14, +-3 %)
    track_a: float | None = None  # track current, 35.45 mA per count computed, not measured
    loss_pct: float | None = None  # requests left without a reply, % of those sent in the period
    # since this CU was chosen: requests sent, answered, left without a reply; replies that came after their
    # request was given up (kept if a status or a lap, else dropped). Round trips of the last 200 answered.
    sent: int = 0
    answered: int = 0
    timeouts: int = 0
    late: int = 0
    rtt_p50_ms: float | None = None
    rtt_p95_ms: float | None = None


@dataclass(frozen=True)
class BotSent:
    """A throttle (or hand-back, or lane press) actually put on the wire: a B command acknowledged by
    the CU, or what a C frame changed for the slot, on the CU link or a controller interface
    (for the UI/telemetry, and the session recording)."""

    slot: int
    value: int | None  # throttle 0..15, None = handed back to the controller
    lane: bool = False
    host_t: float = 0.0


@dataclass(frozen=True)
class FirmwareProgress:
    """Progress of a CU firmware update (emitted by the link)."""

    stage: str  # "prepare" | "bootloader" | "write" | "reboot" | "failed"
    done: int  # lines written
    total: int
    error: str | None = None
    host_t: float = 0.0


@dataclass(frozen=True)
class RawFrame:
    """Raw trace for the diagnostics console (direction, bytes)."""

    direction: str  # "tx" | "rx"
    data: bytes
    host_t: float
    note: str = field(default="")


def lights_for_phase(phase: int) -> tuple[int, bool]:
    """Lights on (0..5) and blinking for a raw start phase.

    carreralib interpretation (tested on a real CU):
    0 = race / idle (off), 1 = start armed (5 reds),
    2..6 = countdown (1..5 lights), 7 = lights out = GO,
    8..9 = false start (blinking).
    """
    if phase == 1:
        return 5, False
    if 2 <= phase <= 6:
        return phase - 1, False
    if phase >= 8:
        return 5, True
    return 0, False
