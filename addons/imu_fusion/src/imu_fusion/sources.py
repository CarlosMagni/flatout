"""Receivers: each yields raw samples (node, seq, t_us, raw accel / gyro counts) with the arrival time.

- `SerialSource`: the receiver's USB line protocol (SPEC §2), pyserial imported on use;
- `RaceLabSource`: the same lines, handed over by RaceLab, which owns the receiver's port (its radio network);
- `BleSource`: nodes used directly over BLE (SPEC §1), `bleak` imported on use;
- `ReplaySource`: a recorded file (the lines `SerialSource(record=...)` writes).
"""

from __future__ import annotations

import asyncio
import logging
import struct
import threading
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

MAGIC = 0xA5
STRUCT = struct.Struct("<BBHI3h3h")  # 20 bytes, SPEC §1
BLE_CHAR = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"
BLE_PREFIX = "racelab-imu-"
SAME_CLOCK_S = 10.0  # RaceLab's hours within this of ours: the same machine's clock. They are kept, however late they are read


class SourceUnavailable(Exception):
    """An optional dependency is missing (message says which extra to install)."""


@dataclass(frozen=True, slots=True)
class RawSample:
    node: int
    seq: int
    t_us: int
    a: tuple[int, int, int]
    g: tuple[int, int, int]
    rx: float = 0.0  # host time.monotonic() on arrival


def parse_serial_line(line: str, rx: float = 0.0) -> RawSample | None:
    """`I,<id>,<seq>,<t_us>,<ax>,<ay>,<az>,<gx>,<gy>,<gz>`; anything else (H, #, junk) -> None."""
    if not line.startswith("I,"):
        return None
    try:
        f = [int(x) for x in line[2:].split(",")]
    except ValueError:
        return None
    if len(f) != 9 or not 0 <= f[1] <= 0xFFFF or not 0 <= f[2] <= 0xFFFFFFFF:
        return None
    return RawSample(f[0], f[1], f[2], (f[3], f[4], f[5]), (f[6], f[7], f[8]), rx)


def parse_health(line: str) -> dict[str, int] | None:
    """`H,<receiver_t_us>,<packets_last_s>,<lost_last_s>`."""
    if not line.startswith("H,"):
        return None
    try:
        t, n, lost = (int(x) for x in line[2:].split(","))
    except ValueError:
        return None
    return {"t_us": t, "packets_s": n, "lost_s": lost}


def decode_ble(data: bytes, rx: float = 0.0) -> RawSample | None:
    """The 20-byte struct of SPEC §1 (also the ESP-NOW payload)."""
    if len(data) != STRUCT.size:
        return None
    m, node, seq, t_us, ax, ay, az, gx, gy, gz = STRUCT.unpack(data)
    return RawSample(node, seq, t_us, (ax, ay, az), (gx, gy, gz), rx) if m == MAGIC else None


def encode_ble(s: RawSample) -> bytes:
    return STRUCT.pack(MAGIC, s.node, s.seq, s.t_us, *s.a, *s.g)


class SerialSource:
    def __init__(self, port: str, baud: int = 921600, record: str | None = None) -> None:
        self.port, self.baud, self.record = port, baud, record
        self.health: dict[str, int] = {}

    async def samples(self) -> AsyncIterator[RawSample]:
        try:
            import serial
        except ImportError:
            raise SourceUnavailable("pyserial is not installed: pip install 'imu-fusion[serial]'") from None
        ser = serial.Serial(self.port, self.baud, timeout=0.5, exclusive=True)  # RaceLab reading it: fail, not share
        loop, q, stop = asyncio.get_running_loop(), asyncio.Queue(), threading.Event()
        rec = open(self.record, "a", buffering=1) if self.record else None  # noqa: SIM115

        def reader() -> None:
            while not stop.is_set():
                try:
                    raw = ser.readline()
                except Exception as e:  # port unplugged
                    loop.call_soon_threadsafe(q.put_nowait, e)
                    return
                if raw:
                    loop.call_soon_threadsafe(q.put_nowait, (time.monotonic(), raw.decode(errors="replace").strip()))

        threading.Thread(target=reader, name="imu-serial", daemon=True).start()
        try:
            while True:
                item = await q.get()
                if isinstance(item, Exception):
                    raise item
                rx, line = item
                if rec and line[:2] in ("I,", "H,"):
                    rec.write(f"{rx:.4f} {line}\n")
                h = parse_health(line)
                if h:
                    self.health = h
                s = parse_serial_line(line, rx)
                if s:
                    yield s
        finally:
            stop.set()
            ser.close()
            if rec:
                rec.close()


class RaceLabSource:
    """The receiver's lines as RaceLab hands them over: RaceLab owns the hub's serial port (its radio network) and
    sends its `I,` / `H,` lines to the connector (`subscribe {radio: true}`, `radio.lines` events), which calls
    `feed()`. The arrival stamps are RaceLab's: same machine, same clock (else the arrival here)."""

    def __init__(self) -> None:
        self.health: dict[str, int] = {}
        self.q: asyncio.Queue[tuple[float, str]] = asyncio.Queue(maxsize=5000)

    def feed(self, lines: list[list[Any]]) -> None:
        now = time.monotonic()
        for rx, line in lines:
            try:
                self.q.put_nowait((rx if isinstance(rx, (int, float)) and abs(rx - now) < SAME_CLOCK_S else now, str(line)))
            except asyncio.QueueFull:
                return  # nobody reads them: drop

    async def samples(self) -> AsyncIterator[RawSample]:
        while True:
            rx, line = await self.q.get()
            h = parse_health(line)
            if h:
                self.health = h
            s = parse_serial_line(line, rx)
            if s:
                yield s


class ReplaySource:
    """Replays a recorded file at `speed` x real time (0 = as fast as possible). Lines are
    `[<rx_seconds> ]I,...`: without the prefix (a raw dump) the node clock paces it."""

    def __init__(self, path: str, speed: float = 1.0) -> None:
        self.path, self.speed = path, speed
        self.health: dict[str, int] = {}

    async def samples(self) -> AsyncIterator[RawSample]:
        t0 = k0 = None
        with open(self.path) as fh:
            for line in fh:
                head, _, rest = line.strip().partition(" ")
                key = None
                if rest:
                    try:
                        key, line = float(head), rest
                    except ValueError:
                        line = head + " " + rest
                else:
                    line = head
                h = parse_health(line)
                if h:
                    self.health = h
                s = parse_serial_line(line)
                if s is None:
                    continue
                key = s.t_us / 1e6 if key is None else key
                if self.speed > 0:
                    t0, k0 = (time.monotonic(), key) if t0 is None else (t0, k0)
                    wait = t0 + (key - k0) / self.speed - time.monotonic()
                    await asyncio.sleep(max(0.0, wait))
                else:
                    await asyncio.sleep(0)
                yield RawSample(s.node, s.seq, s.t_us, s.a, s.g, time.monotonic())


class BleSource:
    """Every `racelab-imu-<id>` in range, notified at 100 Hz; reconnects by itself."""

    def __init__(self, scan_s: float = 5.0) -> None:
        self.scan_s = scan_s
        self.health: dict[str, int] = {}

    async def samples(self) -> AsyncIterator[RawSample]:
        try:
            from bleak import BleakClient, BleakScanner
        except ImportError:
            raise SourceUnavailable("bleak is not installed: pip install 'imu-fusion[ble]'") from None
        q: asyncio.Queue[RawSample] = asyncio.Queue()
        tasks: dict[str, asyncio.Task[Any]] = {}

        def on_data(_h: Any, data: bytearray) -> None:
            s = decode_ble(bytes(data), time.monotonic())
            if s:
                q.put_nowait(s)

        async def link(dev: Any) -> None:
            while True:
                try:
                    async with BleakClient(dev) as c:
                        await c.start_notify(BLE_CHAR, on_data)
                        while c.is_connected:
                            await asyncio.sleep(1)
                except Exception as e:
                    log.warning("BLE %s: %s", dev.name, e)
                await asyncio.sleep(2)

        async def scan() -> None:
            while True:
                try:
                    for d in await BleakScanner.discover(timeout=self.scan_s):
                        if (d.name or "").startswith(BLE_PREFIX) and d.address not in tasks:
                            tasks[d.address] = asyncio.create_task(link(d))
                except Exception as e:
                    log.warning("BLE scan: %s", e)
                    await asyncio.sleep(self.scan_s)

        tasks["scan"] = asyncio.create_task(scan())
        try:
            while True:
                yield await q.get()
        finally:
            for t in tasks.values():
                t.cancel()
