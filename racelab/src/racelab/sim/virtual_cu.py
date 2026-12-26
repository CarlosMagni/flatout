"""Virtual CU: carreralib protocol, bot firmware, start sequence, timing and connection."""

from __future__ import annotations

import hashlib
import logging
import random
import threading
import time
from collections import deque

from carreralib import ControlUnit, protocol
from carreralib import connection as cn
from racelab.config import SimConfig
from racelab.events import EIGHT_CARS

from .physics import Car, Human
from .track import Track, default_track, track_for

logger = logging.getLogger(__name__)

TICK_S = 0.005  # period of the physics thread
MAX_SUBSTEP = 0.01  # s, maximum integration step (step() splits longer ones)
MAX_CATCHUP_S = 0.1  # max real time caught up per loop iteration (suspended machine)
VERSION = b"5339"  # hardware 5, firmware 339
EVENT_QUEUE_MAX = 512
NUM_CARS = 6  # drivable slots 0..5 (6 = ghost, 7 = pace car: no simulated car; firmware "8401": 6 is car 7)
SEEN_M = 0.006  # the CU's finish line sees a car's light over this much of the road (a guess, not measured)

BUTTON_PACE, BUTTON_START = 1, 2
GO_DELAY_S = (0.2, 1.2)  # random delay between the 5 lights and lights-out
HOLD_PHASES = frozenset({1, 2, 3, 4, 5, 6, 8})  # cars held by the CU
REBOOT_S = 1.0  # bootloader -> new firmware after the last line


def _args(fmt: str, frame: bytes) -> tuple | None:
    """Decode a frame; checksum is optional on our firmware (wrong or missing: tolerated)."""
    for f in (fmt, fmt.rstrip("C")):
        try:
            return protocol.unpack(f, frame)
        except protocol.ChecksumError:
            logger.debug("wrong checksum ignored: %r", frame)
        except (IndexError, ValueError):
            pass
    return None


BOT_WATCHDOG_S = 13 * 0.075  # firmware watchdog: 13 rail cycles of 75 ms (firmware/bot/bot_mode.c)
CTL_EXPIRE_S = 10 * 0.075  # stock C table: cleared 60 controller words (10 cycles) after the last frame

class Simulator:
    """The virtual CU and the track; the state (firmware, cars) survives reconnections."""

    def __init__(self, cfg: SimConfig, *, realtime: bool = True, track: Track | None = None) -> None:
        self.cfg = cfg
        self.hw8 = cfg.firmware[:1] == "8"  # our hardware 8 firmware (firmware/hw8): the C table, no B module
        self.track = track or (default_track(cfg.grip) if cfg.track_seed is None
                               else track_for(cfg.track_seed, cfg.grip))
        self._lock = threading.RLock()
        rng = random.Random(cfg.seed)
        self._rng = rng
        self.cars = [
            Car(slot, self.track, random.Random(rng.getrandbits(64)),
                fuel_mode=cfg.fuel_mode and slot < 6, pit_lane=cfg.pit_lane and slot < 6, top_speed=cfg.top_speed,
                drift_loss=cfg.drift_loss, slip_limit=cfg.slip_limit, switch_m=cfg.lane_switch_m,
                accel_tau=cfg.accel_tau, marshal_s=cfg.marshal_s,
                drift_room=cfg.drift_room, fuel_laps=cfg.fuel_laps)
            for slot in range(ControlUnit.ctl_slots(cfg.firmware))
        ]
        self._humans = {slot: Human(self.cars[slot], random.Random(rng.getrandbits(64)), cfg.human_skill,
                        self.cars, cfg.car_length_m if cfg.contacts else 0.0)
                        for slot in cfg.humans}
        self._edges = random.Random(cfg.seed)  # what the line's sensor adds to a light's blinks
        self.passage: tuple[int, ...] | None = None  # the last one: address, sensor (lane), blinks, middle, longest, shortest (us)
        self.throw_switch(cfg.eight)
        # "firmware" state (see docs/bot-protocol.md)
        self.bot_mask = 0  # bit addr = slot in bot mode
        self.bot_gas = [0] * 8
        self.lane_pending = 0  # bit addr = lane change armed
        self.bot_fed_at = [0.0] * 8  # simulated time of each slot's last throttle command (watchdog)
        self.contact_log: list[dict] = []  # who hit whom (cfg.contacts), newest last
        self._touching: set[tuple[int, int]] = set()
        self.bot_watchdog_s: float | None = BOT_WATCHDOG_S  # None: no watchdog (low-level tests)
        # stock C table (firmware V339: word_cycle_step reads it instead of the controller)
        self.ctl_table = [0] * len(self.cars)  # low nibble throttle, bit 4 lane button, 0 = no host value
        self.press_log: list[int] = []  # every T press, in order (tests)
        self.ctl_expire_at = 0.0
        # CU
        self.t = 0.0  # simulated time (s); the CU clock is its truncation to ms
        self.phase = 0
        self.pace = False
        self.ignore_mask = 0
        self.tower = {"positions": {}, "lap": 0}
        self._lap_nibbles = [0, 0]
        self._phase_left = 0.0
        self._events: deque[tuple[int, int, int]] = deque(maxlen=EVENT_QUEUE_MAX)
        self._repeat: tuple[int, int, int] | None = None  # event to return a second time
        # bootloader (firmware update): `GB`, `E` lines / `F` blocks
        self.bootloader = False
        self.fwu_block_size: int | None = None  # 18 = behave like BLE
        self.bot_images: set[str] = set()  # line digests of the "bot" images
        self.flashed: dict | None = None  # last image received (tests, UI)
        self._fw_lines: list[bytes] = []
        self._fw_block = bytearray()
        self._reboot_at: float | None = None
        # link
        self._conn: SimConnection | None = None
        self._link_up_at = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if realtime:
            self._thread = threading.Thread(target=self._run, name="racelab-sim", daemon=True)
            self._thread.start()

    # --- public API ---------------------------------------------------------

    def connect(self, timeout: float = 1.0) -> SimConnection:
        """New connection (invalidates the previous one, like BLE)."""
        with self._lock:
            if time.monotonic() < self._link_up_at:
                raise cn.ConnectionError("link cut (simulation)")
            self._conn = SimConnection(self, timeout)
            return self._conn

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(2.0)
        with self._lock:
            self._conn = None

    def drop_link(self, seconds: float) -> None:
        """Cut the active connection and refuse `connect()` for `seconds` (real time)."""
        with self._lock:
            self._conn = None
            self._link_up_at = time.monotonic() + seconds

    def step(self, dt: float) -> None:
        """Advance the physics by `dt` simulated seconds."""
        with self._lock:
            while dt > 1e-9:
                h = min(dt, MAX_SUBSTEP)
                self._substep(h)
                dt -= h

    def snapshot(self) -> dict:
        """Ground truth (physical position as a centerline lap fraction)."""
        with self._lock:
            return {
                "t": round(self.t, 3),
                "phase": self.phase,
                "pace": self.pace,
                "cars": [{
                    "slot": c.slot,
                    "s": round(self.track.fraction(c.lane, c.s), 5) % 1.0,
                    "lane": c.lane,
                    "v": round(c.v, 3),
                    "throttle": c.throttle,
                    "off": c.off,
                    "blocks": c.blocks,  # lanes it is in the way of while off
                    "aside": c.aside if c.off else 0.0,  # where it lies across, in lane gaps (drawing)
                    "pit": c.in_pit,
                    "fuel": round(c.fuel, 2),
                    "controller": self._controller(c),
                    "laps": c.laps,
                    "armed": c.armed,
                    "contacts": {"caused": c.contacts_caused, "taken": c.contacts_taken},
                    "absent": c.absent,
                    **({"number": c.number, "light_us": self._light(c)} if self._flashed(c) else {}),
                } for c in self.cars],
                "contact_log": list(self.contact_log[-20:]),
                "wreck_seen": self.cfg.wreck_seen,  # the bots may be told where a deslotted car lies
                "tower": {"positions": dict(self.tower["positions"]), "lap": self.tower["lap"]},
            }

    def track_geometry(self) -> dict:
        return self.track.geometry()

    # --- physics ------------------------------------------------------------

    def _run(self) -> None:
        last = time.monotonic()
        while not self._stop.wait(TICK_S):
            now = time.monotonic()
            self.step(min(now - last, MAX_CATCHUP_S) * self.cfg.time_scale)
            last = now

    def _substep(self, h: float) -> None:
        self._maybe_reboot()
        self.t += h
        if self.lane_pending:  # the firmware passed on the bit: the car remembers the request
            for car in self.cars:
                car.armed = car.armed or bool(self.lane_pending >> car.slot & 1)
            self.lane_pending = 0
        if any(self.ctl_table) or self.cfg.eight:
            if self.t >= self.ctl_expire_at:  # the stock firmware drops the whole table
                self.ctl_table = [0] * len(self.cars)
            for car in self.cars:
                word = self.ctl_table[car.number - 1] if car.number else 0
                if word & 0x10:  # C lane button held: the car remembers the request
                    car.armed = True
                elif self._flashed(car) and self._controller(car) != "human":
                    car.armed = False  # not a flashed one: a changer reads its light as it passes (_light)
        self._advance_phase(h)

        lanes = [car.lane for car in self.cars]
        raw = [self._raw_throttle(car, h) for car in self.cars]
        if 2 <= self.phase <= 6 and any(t and car.number <= NUM_CARS for car, t in zip(self.cars, raw)):
            self._set_phase(8)  # false start (never car 7's nor 8's)
        hold = self.phase in HOLD_PHASES or self.bootloader  # bootloader: rails cut
        for car, throttle in zip(self.cars, raw):
            back = car.step(h, 0 if hold else throttle, hold=hold, pace=self.pace)
            address = self._line_reads(car) if back is not None else None
            if address is not None and not self.ignore_mask >> address & 1:
                self._events.append((address, self._clock_ms(self.t - back), 1))
        self._pit_queue()
        if self.cfg.contacts:
            self._contacts(lanes)

    def _pit_queue(self) -> None:
        """The pit lane is one slot: a car never gets closer than a car length to the one ahead in it, and only
        refuels at the stop once that one has left (pushed back from it, it stops there again later)."""
        reach = max(self.cfg.car_length_m, 0.2)
        cars = sorted((c for c in self.cars if c.in_pit and not c.absent), key=lambda c: c.s)
        for a, b in zip(cars, cars[1:]):  # a behind b (one lane's arc lengths: the pit lane hangs off one lane)
            if b.s - a.s < reach:
                a.s, a.v = b.s - reach, 0.0
                if a.stop_left > 0 and b.stop_left > 0:  # it took b's place at the stop: not refuelled yet
                    a.stop_left, a.pit_stopped = 0.0, False

    def _contacts(self, lanes: list[int]) -> None:
        """Car-to-car contacts (cfg.contacts): a follower reaching the car ahead in its lane, or a lane
        change into a car alongside. A pair touching is counted once until it separates."""
        reach = self.cfg.car_length_m
        # cars on the road: a slot nobody drives (no human, no bot, no controller, not moving) is not there
        cars = [c for c in self.cars if not c.off and not c.in_pit and not c.absent
                and (c.v > 0 or self._controller(c) != "none")]
        for a in cars:
            if a.lane == lanes[a.slot]:
                continue
            length = self.track.lanes[a.lane].length  # a lane change: who is alongside or just ahead
            for b in cars:
                if b is not a and b.lane == a.lane and abs((b.s - a.s + length / 2) % length - length / 2) < reach:
                    self._hit(a, b, abs(a.v - b.v), "lane")
                    break
        touching = set()
        for a in cars:
            length = self.track.lanes[a.lane].length
            for b in cars:
                if b is a or b.lane != a.lane:
                    continue
                gap = (b.s - a.s) % length  # b ahead of a
                if 0 < gap < reach and a.v > b.v:
                    touching.add((a.slot, b.slot))
                    if (a.slot, b.slot) not in self._touching:
                        self._hit(a, b, a.v - b.v, "rear")
                elif 0 < gap < 1.5 * reach and (a.slot, b.slot) in self._touching:
                    touching.add((a.slot, b.slot))
        # single file: where the slots merge the two lanes are one road, a car in either lane is in the way
        track = self.track
        if track.single_file:
            lap = track.lanes[0].length
            for i, a in enumerate(cars):
                za = track.zone_at(track.fraction(a.lane, a.s))
                if za is None:
                    continue
                for b in cars[i + 1:]:
                    if b.lane == a.lane or track.zone_at(track.fraction(b.lane, b.s)) != za:
                        continue
                    d = ((track.fraction(b.lane, b.s) - track.fraction(a.lane, a.s) + 0.5) % 1.0 - 0.5) * lap
                    key = (min(a.slot, b.slot), max(a.slot, b.slot), "sf")
                    if abs(d) >= reach:
                        continue
                    touching.add(key)
                    if key in self._touching:
                        continue
                    if abs(d) < reach / 2:  # alongside: the car merging into the other is the one that hits
                        merging = track.single_file[za][2]
                        hitter, hit = (a, b) if (a.lane == merging if merging is not None else a.slot > b.slot) else (b, a)
                    else:  # one behind the other: the rear one runs into the front one
                        hitter, hit = (a, b) if d > 0 else (b, a)  # d > 0: b is ahead, so a is the rear one
                    self._hit(hitter, hit, max(hitter.v - hit.v, 0.0), "single_file")
        # a car lying on the road after an off: whoever reaches it in a lane it blocks runs into it and is held
        lap = track.lanes[0].length
        for b in self.cars:
            blocks = b.blocks if b.off and not b.absent and not b.in_pit else []
            if not blocks:
                continue
            ub = track.fraction(b.lane, b.s)
            for a in cars:
                if a.lane not in blocks:
                    continue
                gap = ((ub - track.fraction(a.lane, a.s)) % 1.0) * lap
                if not 0 < gap < reach:
                    continue
                key = (a.slot, b.slot, "debris")
                touching.add(key)
                knocked = any(e["by"] == a.slot and e["hit"] == b.slot and self.t - e["t"] < 1.0
                              for e in self.contact_log[-10:])  # the car that just knocked it off: one contact
                if key not in self._touching and not knocked:
                    self._hit(a, b, a.v, "debris")
                if not a.off:  # held behind it: no creeping through
                    a.v = 0.0
                    a.s = (a.s - max(0.0, 0.9 * reach - gap)) % track.lanes[a.lane].length
        self._touching = touching

    def _hit(self, a: Car, b: Car, closing: float, kind: str) -> None:
        """`a` hits `b`. Gentle: the hitter drops to the other's speed, the other gets a small push.
        Hard (closing speed over cfg.contact_speed): the hit car deslots, the hitter too half of the time."""
        a.contacts_caused += 1
        b.contacts_taken += 1
        hard = closing > self.cfg.contact_speed
        self.contact_log.append({"t": round(self.t, 3), "by": a.slot, "hit": b.slot, "kind": kind,
                                 "closing": round(closing, 2), "hard": hard})
        del self.contact_log[:-200]
        if b.off:  # a car lying on the road: the hitter is stopped by it, or goes off too if it came in hard
            a.contacts_taken += 1  # an obstacle hit it as much as it hit the obstacle (fair learning)
            if hard:
                a.deslot(self._rng)
            else:
                a.v = 0.0
            return
        if not hard:
            a.v = min(a.v, b.v)
            b.v += 0.3 * closing
            return
        for car in (b, a) if self._rng.random() < 0.5 else (b,):
            car.deslot(self._rng)
        if not a.off:
            a.v *= 0.5

    def set_participants(self, slots) -> None:
        """The slots taking part (enabled drivers); the others are not on the road: not driven, no
        contacts, not published. None = everybody."""
        with self._lock:
            for car in self.cars:
                car.absent = (slots is not None and car.slot not in slots
                              or car.slot == 7 and not self.cfg.eight)  # no word for car 8 then

    def _raw_throttle(self, car: Car, h: float) -> int:
        """Throttle requested before the CU hold: bot, otherwise controller (simulated human or nothing)."""
        if car.absent or car.number is None:
            return 0
        ctl = self.ctl_table[car.number - 1]
        if ctl and not self.bot_mask >> car.slot & 1:
            return ctl & 0x0F  # the C value replaces the controller (B, if any, rewrites the word later)
        if self.bot_mask >> car.slot & 1:
            # firmware watchdog (v339-bot.5): no throttle command for ~13 rail cycles -> 0
            if self.bot_watchdog_s is not None and self.t - self.bot_fed_at[car.slot] > self.bot_watchdog_s:
                return 0
            return self.bot_gas[car.slot]
        human = self._humans.get(car.number - 1)
        return human.throttle(h, self.phase) if human else 0

    def host_throttle(self, slot: int) -> int | None:
        """Throttle a host (C table or B module) applies to the slot, None when the controller drives."""
        if self.bot_mask >> slot & 1:
            if self.bot_watchdog_s is not None and self.t - self.bot_fed_at[slot] > self.bot_watchdog_s:
                return 0
            return self.bot_gas[slot]
        if self.ctl_table[slot]:
            return self.ctl_table[slot] & 0x0F
        return None

    def _controller(self, car: Car) -> str:
        if car.number is None:
            return "none"
        if self.bot_mask >> car.slot & 1 or self.ctl_table[car.number - 1]:
            return "bot"
        return "human" if car.number - 1 in self._humans else "none"

    # --- eight cars (firmware "8402", firmware/hw8/docs/eight-cars.md) ----------

    def throw_switch(self, on: bool) -> None:
        """The CU's eight-car switch, which it keeps (cfg.eight). Cars 5 to 8 are then flashed ones: they are changed with it."""
        self.cfg.eight = on
        for car in self.cars[4:]:
            stock = car.slot < 6 and not self.cfg.eight
            car.number, car.armed, car.absent = car.slot + 1, False, car.slot == 7 and not self.cfg.eight
            # the CU counts no fuel for a flashed car. ponytail: it never goes into the pit lane here, a real one may
            car.fuel, car.fuel_mode, car.pit_lane = 15.0, stock and self.cfg.fuel_mode, stock and self.cfg.pit_lane

    def _flashed(self, car: Car) -> bool:
        return self.cfg.eight and car.slot >= 4

    def _light(self, car: Car) -> int | None:
        """How long a blink of the car's infrared light lasts, in us: that says who it is. None: dark, it has no number.

        The flashed cars have the lights of cars 5 and 6, 8 us shorter from one number to the next: 5's while their driver's
        lane button is up (the rails say it is up for car 5, always: a changer lets them go straight), 6's while it is down
        (always down on the rails: it changes their lane)."""
        if car.number is None or not self._flashed(car):
            return car.number and 64 * car.number
        return (384 if car.armed else 320) - 8 * (car.number - 5)

    def _line_reads(self, car: Car) -> int | None:
        """The address the CU gives a car that crosses its line, None if it does not see or does not want it."""
        light = self._light(car)
        if light is None or not self.hw8:
            return light and car.slot
        seen = max(2, min(9, int(SEEN_M / (max(car.v, 0.1) * light * 1e-6))))  # blinks; the first one is never whole
        us = sorted(round(light + self._edges.uniform(-2, 2)) for _ in range(seen - 1))
        middle = us[len(us) // 2]
        address = (middle + 32) // 64 - 1
        self.passage = address, car.lane, seen, middle, us[-1], us[0]
        if not self.cfg.eight or address < 4:
            return address
        return 4 + min(3, max(0, round((64 * (address + 1) - middle) / 8))) if address < 6 else None  # the nearest name

    @staticmethod
    def _clock_ms(t: float) -> int:
        return int(t * 1000) & 0xFFFFFFFF

    # --- start sequence -----------------------------------------------------

    def _set_phase(self, phase: int) -> None:
        self.phase = phase
        self._phase_left = (self._rng.uniform(*GO_DELAY_S) if phase == 6
                            else {7: 0.5, 8: 3.0}.get(phase, 1.0))
        if phase == 2:
            for human in self._humans.values():
                human.countdown()
        elif phase == 7:
            self.ignore_mask = 0  # V339: timing back on at lights out, whatever `:` had set
            for human in self._humans.values():
                human.go()

    def _advance_phase(self, h: float) -> None:
        if self.phase == 0 or self.phase == 1:
            return
        self._phase_left -= h
        if self._phase_left <= 0:
            self._set_phase({7: 0, 8: 1}.get(self.phase, self.phase + 1))

    def _press(self, button: int) -> None:
        self.press_log.append(button)
        if button == BUTTON_START:
            if self.phase in (0, 7):
                self.ignore_mask = 0xFF  # V339: arming ignores every car, the `:` mask is lost
                self._set_phase(1)
            elif self.phase == 1:
                self._set_phase(2)
        elif button == BUTTON_PACE:
            if self.phase == 1:
                # V339: ESC on the start grid puts the lights out and goes back to running, no countdown
                # (firmware/reconstruction/src/state_machine.c, state 24)
                self.ignore_mask = 0
                self._set_phase(0)
            else:
                self.pace = not self.pace

    # --- protocol -----------------------------------------------------------

    def _handle(self, frame: bytes) -> bytes:
        """Response (without `$`) to a request; b"" if the CU would answer `#`."""
        self._maybe_reboot()
        if self.bootloader:
            return self._bootloader_frame(frame)
        letter = frame[:1]
        if letter == b"G":
            if frame[1:2] != b"B":
                return b""
            self._enter_bootloader()
            return b"G"
        if letter == b"0":
            return protocol.pack("c4sC", b"0", self.cfg.firmware.rjust(4, "5").encode())
        if letter == b"?":
            return self._poll()
        if letter == b"I" and len(self.cars) == 8:  # the last light at the line; never a power cut here
            address, sensor, *light = self.passage or (0,) * 6
            numbers = address | sensor << 3, *light, 0, 0, 0
            return protocol.pack("cc24YC", b"I", b"I", *(n >> shift & 15 for n in numbers for shift in (0, 4, 8)))
        if letter == b"B":
            return self._cmd_bot(frame)
        if letter == b"C" and (self.hw8 or self.cfg.firmware in ("338", "339")):  # C appeared in V338
            return self._cmd_ctl(frame)
        ok = {b"J": self._cmd_program, b"T": self._cmd_button,
              b"=": self._cmd_reset, b":": self._cmd_ignore}.get(letter)
        if ok is None:
            logger.debug("unknown command %r", frame)
            return b""
        return letter if ok(frame) else b""

    def _poll(self) -> bytes:
        """Pending timing event (the real CU's duplicates are simulated), otherwise status."""
        if self._repeat is not None:
            event, self._repeat = self._repeat, None
        elif self._events:
            event = self._events.popleft()
            if self.cfg.duplicate_rate and self._rng.random() < self.cfg.duplicate_rate:
                self._repeat = event
        else:
            event = None
        if event is not None:
            slot, ts, sector = event
            return protocol.pack("cYIYC", b"?", slot + 1, ts, sector)

        fuel = [min(15, int(c.fuel)) for c in self.cars[:NUM_CARS]] + [0 if self.hw8 else 15] * 2
        if self.cfg.eight:
            fuel[4:] = [14] * 4
        mode = ((ControlUnit.Status.FUEL_MODE if self.cfg.fuel_mode else 0)
                | (ControlUnit.Status.PIT_LANE_MODE if self.cfg.pit_lane else 0))
        pit = sum(1 << c.slot for c in self.cars if c.in_pit)
        return protocol.pack("cc8YYYBYC", b"?", b":", *fuel, self.phase, mode, pit,
                             EIGHT_CARS if self.cfg.eight else 6)

    def _cmd_bot(self, frame: bytes) -> bytes:
        """`B<addr><v>`: semantics of the B command (docs/bot-protocol.md)."""
        if not self.cfg.bot_firmware or self.hw8:
            return b""  # stock firmware: the CU answers `#`
        if len(frame) < 3:
            return b""
        adr, val = (frame[1] - 0x30) & 0xFF, (frame[2] - 0x30) & 0xFF
        bit = 1 << adr
        if adr >= 8:
            pass
        elif val == 17:  # 'A': hand control back to the controller
            self.bot_mask &= ~bit
            self.lane_pending &= ~bit
        elif val == 28:  # 'L': lane change, refused if the slot is not in bot mode
            if self.bot_mask & bit:
                self.lane_pending |= bit
        elif val <= 15:
            self.bot_gas[adr] = val
            self.bot_fed_at[adr] = self.t
            self.bot_mask |= bit
        return b"B"

    def _cmd_ctl(self, frame: bytes) -> bytes:
        """`C` + 6 × (throttle char, lane char): the stock firmware's host controller table. "8401" takes a 7th
        pair for car 7, "8402" an 8th in its eight-car mode, with the frame's checksum; a shorter table hands them back.

        Value = (throttle char - '0') | 0x10 if the lane char is '1'; 0 = no host value
        (the controller drives). Only bits 0-4 are used by the firmware (`P` = held at 0)."""
        if len(frame) < 13:
            return b""
        table = [0] * len(self.cars)
        whole = frame[-1] == 0x30 | sum(frame[1:-1]) & 15
        for i in range(min((len(frame) - 1) // 2 if whole else 6, 8 if self.cfg.eight else 7, len(table))):
            t, lane = frame[1 + 2 * i], frame[2 + 2 * i]
            table[i] = ((t - 0x30) & 0xFF) | (0x10 if lane == ord("1") else 0)
        self.ctl_table = table
        self.ctl_expire_at = self.t + CTL_EXPIRE_S
        return b"C"

    def _cmd_program(self, frame: bytes) -> bool:
        """`J`: programming word (car settings, position tower, lap counter)."""
        args = _args("cBYYC", frame)
        if args is None:
            return False
        word, address, value = args[1] & 0x1F, args[1] >> 5, args[2]
        if word in (0, 1, 2) and address < (4 if self.cfg.eight else NUM_CARS):
            setattr(self.cars[address], ("speed", "brake", "tank")[word], value)
        elif (word, address) == (22, 7) and len(self.cars) == 8:
            self.throw_switch(value == 1)
        elif (word, address) == (4, 7):  # the flashed cars' numbers: 4-7 "you are car 5-8", 12-15 "car 5-8, forget yours"
            for car in filter(self._flashed, self.cars):
                if value in range(4, 8) and car.number is None:
                    car.number = value + 1
                elif car.number == value - 7 and value >= 12:
                    car.number = None
        elif word == 6:
            if value == 9:  # clrpos
                self.tower["positions"].clear()
            else:
                self.tower["positions"][address] = value
        elif word in (17, 18) and address == 7:
            self._lap_nibbles[word - 17] = value
            self.tower["lap"] = self._lap_nibbles[0] << 4 | self._lap_nibbles[1]
        return True

    def _cmd_button(self, frame: bytes) -> bool:
        args = _args("cYC", frame)
        if args is None:
            return False
        self._press(args[1])
        return True

    def _cmd_reset(self, frame: bytes) -> bool:
        if _args("cYYC", frame) is None:
            return False
        self._events.clear()
        self._repeat = None
        return True

    def _cmd_ignore(self, frame: bytes) -> bool:
        args = _args("cBC", frame)
        if args is None:
            return False
        self.ignore_mask = args[1]
        return True

    # --- bootloader ---------------------------------------------------------

    def _enter_bootloader(self) -> None:
        self.bootloader = True
        self._fw_lines, self._fw_block, self._reboot_at = [], bytearray(), None
        self.bot_mask, self.lane_pending = 0, 0
        self.bot_gas = [0] * 8
        self.ctl_table = [0] * len(self.cars)
        self._events.clear()
        self._repeat = None

    def _bootloader_frame(self, frame: bytes) -> bytes:
        letter = frame[:1]
        if letter == b"F" and len(frame) >= 2:  # BLE block: 'F' + raw length + data
            self._fw_block += frame[2:2 + frame[1]]
            return b"F"
        if letter == b"E":
            # serial: 'E' + line + checksum; BLE: 'E' + checksum after the F blocks
            line = bytes(frame[1:-1]) if len(frame) > 2 else bytes(self._fw_block)
            self._fw_block = bytearray()
            if not line or self._reboot_at is not None:
                return b""
            self._fw_lines.append(line)
            # end of image: the final line is shorter (see the images built in firmware/build/)
            if len(self._fw_lines) > 1 and len(line) < len(self._fw_lines[0]):
                self._reboot_at = time.monotonic() + REBOOT_S
            return b"E"
        return b""  # the bootloader does not speak the race protocol

    def _maybe_reboot(self) -> None:
        if self._reboot_at is None or time.monotonic() < self._reboot_at:
            return
        digest = hashlib.sha256(b"\n".join(self._fw_lines)).hexdigest()
        self.flashed = {"lines": len(self._fw_lines), "digest": digest}
        if self.bot_images:
            self.cfg.bot_firmware = digest in self.bot_images
        self.bootloader, self._reboot_at = False, None
        self.phase, self.ignore_mask = 0, 0
        logger.info("Virtual CU: new firmware (%d lines, bots=%s)",
                    len(self._fw_lines), self.cfg.bot_firmware)

    # --- link ---------------------------------------------------------------

    def _check_link(self, conn: SimConnection) -> None:
        if conn is not self._conn or time.monotonic() < self._link_up_at:
            raise cn.ConnectionError("link cut")

    def _exchange(self, conn: SimConnection, frame: bytes) -> bytes:
        with self._lock:
            self._check_link(conn)
            return self._handle(frame)


class SimConnection(cn.Connection):
    """carreralib connection to the simulator: same responses as `SerialConnection.recv`."""

    @property
    def max_fwu_block_size(self) -> int | None:  # type: ignore[override]
        return self._sim.fwu_block_size

    def __init__(self, sim: Simulator, timeout: float = 1.0) -> None:
        self._sim = sim
        self._timeout = timeout
        self._responses: deque[bytes] = deque()
        self._rng = random.Random()

    def close(self) -> None:
        sim = getattr(self, "_sim", None)
        if sim is not None:
            with sim._lock:
                if sim._conn is self:
                    sim._conn = None

    def send(self, buf, offset=0, size=None) -> None:
        n = len(buf)
        if offset < 0:
            raise ValueError("offset is negative")
        elif n < offset:
            raise ValueError("buffer length < offset")
        elif size is None:
            size = n - offset
        elif size < 0:
            raise ValueError("size is negative")
        elif offset + size > n:
            raise ValueError("buffer length < offset + size")
        self._responses.append(self._sim._exchange(self, bytes(buf[offset:offset + size])))

    def recv(self, maxlength=None) -> bytes:
        sim = self._sim
        with sim._lock:
            sim._check_link(self)
        if not self._responses:
            time.sleep(self._timeout)
            raise cn.TimeoutError("no response from the virtual CU")
        if sim.cfg.latency_ms > 0:
            jitter = sim.cfg.jitter_ms
            time.sleep(max(0.0, sim.cfg.latency_ms + self._rng.uniform(-jitter, jitter)) / 1000)
        with sim._lock:
            sim._check_link(self)  # the link may have dropped while waiting
        res = self._responses.popleft()
        if maxlength is not None and len(res) > maxlength:
            raise cn.BufferTooShort("Buffer too short for data received")
        return res
