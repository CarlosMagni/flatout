"""The sources: each one implements `measure.Source` and emits `Measurement`s to the hub.

- `CuSource`: RaceLab's line crossings (T0 = sector 0);  - `CameraSource`: trackloc's `POST /camera`;
- `ImuSource`: IMU nodes (raw samples from a transport in sources.py) -> yaw, a_y, a_x, impact;
- `SpeedModelSource`: the bot's motor model / the human's lap-time profile -> speed.
"""

from __future__ import annotations

import asyncio
import logging
import math
import statistics
import time
from collections import deque
from typing import Any

from .clock import ClockMap
from .measure import Measurement
from .params import Params
from .sources import RawSample, SourceUnavailable
from .vibration import D2_MAD, AdaptiveLowPass

log = logging.getLogger(__name__)
G = 9.80665


def _rotation_to_z(u: tuple) -> tuple:
    """Rotation matrix (rows) turning the unit vector u onto +z by the shortest way (Rodrigues)."""
    vx, vy, c = u[1], -u[0], u[2]  # v = u x z
    if c < -0.999:
        return ((1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, -1.0))  # upside down: half turn about x
    f = 1.0 / (1.0 + c)
    return ((1.0 - vy * vy * f, vx * vy * f, vy),
            (vx * vy * f, 1.0 - vx * vx * f, -vx),
            (-vy, vx, 1.0 - (vx * vx + vy * vy) * f))


def _apply(r: tuple, x) -> tuple:
    return tuple(sum(r[i][j] * x[j] for j in range(3)) for i in range(3))

LEVEL_JUMP_DEG, LEVEL_JUMP_S = 8.0, 5.0  # a chip does not move on its car: another vertical is believed after this long only
WOKE_N, WOKE_X, WOKE_Z, WOKE_G = 60, 3.5, 2.4, 2.0  # samples; m/s² forward, upward, and in all: see Node._zeroed


class Node:
    """One IMU node: raw -> SI with its axis signs, gyro bias learnt while the car stands still,
    node clock -> host clock, link statistics."""

    def __init__(self, node: int) -> None:
        self.node = node
        self.sheet: dict[str, Any] | None = None  # the car's calibration sheet (its `sensor` part), see use_sheet
        self.seen_up, self.seen_n = (0.0, 0.0, 0.0), 0  # the vertical seen at rest: checked against the sheet, never used
        self.bias = [0.0, 0.0, 0.0]
        self.up = (0.0, 0.0, 1.0)  # gravity direction in the chip's axes, learnt while the car stands still
        self.rot = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))  # chip -> level car axes
        self.last_seq: int | None = None
        self.lost = self.n = 0
        self.rx: deque[float] = deque()
        self.wraps, self.t_prev, self.clock = 0, 0, ClockMap()
        self.still_t = 0.0
        self.still = False
        # the chip's z offset (m/s²): some chips read far off 1 g at rest on z alone (the BMW's: 14.5 m/s², its
        # curve radii match the other cars', so x / y are right). Learnt while the car is quiet, else it is never seen
        # standing (|a| off 1 g) and learns no gyro bias nor level.
        self.zoff, self.quiet_t = 0.0, 0.0
        # what its accelerometer was found to read too much after its last start; its first samples, until that is known
        self.zero: tuple | None = None
        self._woke: list[tuple[float, tuple]] | None = None
        self.gyro = [0.0, 0.0, 0.0]
        self.last_rx: float | None = None
        self.t_node = 0.0
        self.dt = 0.0
        self.gap, self.rebooted = 0.0, False  # this sample: the silence before it (s), and whether the node restarted in it
        # the sensor alone dropped out (its supply or a wire): the node's clock went on, so the car had power and drove on.
        # Its first packet back is half from before and stamped in the middle of the hole: `straddle`, not to be used.
        self.straddle, self._owed, self._held = False, 0.0, 0.0
        # how much the acceleration shakes right now (m/s², over ~0.1 s); `_shake_s`: for how long it has been measured
        # since the last hole (under 0.1 s it is not known yet: reported as shaking)
        self.shake, self._shake, self._shake_s, self._a1, self._a2 = 9.9, 0.0, 0.0, None, None
        self._f: dict[str, AdaptiveLowPass] = {}
        self._f_key: tuple | None = None

    def use_sheet(self, sheet: dict[str, Any] | None) -> None:
        """What was measured of this chip once for all: its vertical and z offset (None: learnt as it stands)."""
        if sheet == self.sheet:
            return
        self.sheet, self.seen_up, self.seen_n = sheet, (0.0, 0.0, 0.0), 0
        self.up, self.zoff = (0.0, 0.0, 1.0), 0.0
        self.zero, self._woke = None, []
        if sheet:
            self.zoff = float(sheet.get("z_offset") or 0.0)
            self.up = tuple(sheet["up"])
        self.rot = _rotation_to_z(self.up)

    @property
    def level_known(self) -> bool:
        """Its vertical is known: by the sheet, or learnt since it stood once. Before that a tilted chip reads a part
        of gravity as acceleration."""
        return self.sheet is not None or self.up != (0.0, 0.0, 1.0)

    @property
    def off_sheet_deg(self) -> float | None:
        """How far the vertical seen at rest is from the sheet's (degrees), once the car stood 3 s in all."""
        if not self.sheet or self.seen_n < 300:
            return None
        n = math.sqrt(sum(x * x for x in self.seen_up)) or 1.0
        return math.degrees(math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(self.seen_up, self.up)) / n))))

    def filters(self, p: Params) -> dict[str, AdaptiveLowPass]:
        """This car's low-passes (yaw rate, accel x / y / z), rebuilt when their parameters change."""
        key = (p.imu_hz, p.yaw_fc_min, p.yaw_fc_max, p.yaw_noise, p.acc_fc_min, p.acc_fc_max, p.acc_noise, p.vib_tau_s)
        if key != self._f_key:
            self._f_key = key
            acc = (p.acc_fc_min, p.acc_fc_max, p.acc_noise, p.imu_hz, p.vib_tau_s)
            self._f = {"gz": AdaptiveLowPass(p.yaw_fc_min, p.yaw_fc_max, p.yaw_noise, p.imu_hz, p.vib_tau_s),
                       "ax": AdaptiveLowPass(*acc), "ay": AdaptiveLowPass(*acc), "az": AdaptiveLowPass(*acc)}
        return self._f

    def convert(self, s: RawSample, p: Params, throttle_zero: bool | None) -> tuple[float, tuple, tuple]:
        """-> (capture time on the add-on's clock, accel m/s², gyro rad/s minus the learnt bias). `throttle_zero`: the
        slot's throttle is known to be 0 (True), known non-zero (False) or unknown (None)."""
        wrapped = s.t_us < self.t_prev - 2 ** 31
        dt = (s.t_us - self.t_prev) % 2 ** 32 / 1e6 if self.n else 0.0
        # the node is powered by the rails: a power cut restarts it (its clock starts from anything, seq from 0).
        # Seen as: its sample counter and its clock no longer agree on the time since the last sample.
        self.gap = s.rx - self.last_rx if self.last_rx is not None else 0.0
        dseq = ((s.seq - self.last_seq) & 0xFFFF) / p.imu_hz if self.last_seq is not None else dt
        odd = self.n > 0 and abs(dseq - dt) > max(0.05, 0.05 * dt)
        # a restarted node's clock starts from a random value: one that moved by no more than the silence never stopped
        dropout = odd and dseq <= dt + 0.05 and dt <= self.gap + self._owed + 0.1
        self.rebooted = odd and not dropout
        if odd:
            self.zero, self._woke = None, []
        self._owed = max(0.0, self._owed + self.gap - dt) if dropout else 0.0
        self.gap, self._held = self.gap + self._held, 0.0
        self.straddle = dropout and self._owed > 0.1
        if self.straddle:
            self._held = self.gap  # told with the next sample
        if self.rebooted:
            dt, self.wraps, self.clock, self.still_t = max(self.gap, 0.0), 0, ClockMap(), 0.0
        self.dt = dt
        self.t_prev = s.t_us
        if wrapped and not self.rebooted:
            self.wraps += 1
        self.t_node = (s.t_us + self.wraps * 2 ** 32) / 1e6
        self.clock.observe(self.t_node, s.rx, p.clock_window_s)
        if self.last_seq is not None and not self.rebooted:
            gap = (s.seq - self.last_seq) & 0xFFFF
            if 1 < gap < 1000:
                self.lost += gap - 1
        self.last_seq, self.n, self.last_rx = s.seq, self.n + 1, s.rx
        self.rx.append(s.rx)
        while self.rx and s.rx - self.rx[0] > 1.0:
            self.rx.popleft()
        sg = self.sheet["signs"] if self.sheet else p.signs(s.node)
        a = tuple(sg[i] * s.a[i] / p.accel_lsb * G for i in range(3))
        graw = [sg[3 + i] * s.g[i] / p.gyro_lsb * math.pi / 180 for i in range(3)]
        self.gyro = graw
        quiet = (throttle_zero is not False and math.sqrt(sum(x * x for x in graw)) < p.still_gyro_rad_s
                 and self.shake < p.still_vib_ms2)
        self.quiet_t = self.quiet_t + dt if quiet and dt < 0.1 else 0.0  # (a hole is not time spent standing)
        h2 = a[0] ** 2 + a[1] ** 2
        if not self.sheet and self.quiet_t >= p.still_min_s and h2 < G * G and (
                self.zoff or abs(math.sqrt(h2 + (a[2] - self.zoff) ** 2) - G) > p.still_accel_ms2):
            target = a[2] - math.sqrt(G * G - h2)  # only learnt when 1 g is out of reach: a chip near 1 g keeps 0
            self.zoff += (target - self.zoff) * (1.0 if not self.zoff else min(1.0, dt / p.bias_tau_s))
        a = (a[0], a[1], a[2] - self.zoff)
        if self.sheet and p.acc_zero_s:
            a = self._zeroed(a, p.acc_zero_s)
        # dead quiet too: a car that brakes on a straight does not turn either, and |a| of 1 g and a braking of 5 m/s² is
        # 11. Taken for standing (until 2026-12-22), its braking became its vertical: 29 degrees for a chip at 10, a
        # third of gravity read as acceleration, and a car that stood was told at 4.6 m/s
        still = (throttle_zero is not False and math.sqrt(sum(x * x for x in graw)) < p.still_gyro_rad_s
                 and abs(math.sqrt(sum(x * x for x in a)) - G) < p.still_accel_ms2 and self.shake < p.still_vib_ms2)
        self.still_t = self.still_t + dt if still and dt < 0.1 else 0.0  # ... nor its first sample a vertical to learn at once
        self.still = self.still_t >= p.still_min_s
        if self.still:
            k = min(1.0, dt / p.bias_tau_s)
            self.bias = [b + (g - b) * k for b, g in zip(self.bias, graw)]
            if self.sheet:  # known: only looked at (a chip that came unstuck shows)
                self.seen_n += 1
                w = 1.0 / min(self.seen_n, 3000)
                self.seen_up = tuple(u + (x - u) * w for u, x in zip(self.seen_up, a))
        if self.still and not self.sheet:
            first = self.up == (0.0, 0.0, 1.0)
            tilt = math.degrees(math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(a, self.up)) / math.sqrt(sum(x * x for x in a))))))
            if first or tilt < LEVEL_JUMP_DEG or self.still_t > LEVEL_JUMP_S:  # (else: held, or lying, after an off)
                self.level(a, 1.0 if self.still_t - dt < p.still_min_s and first else k)
        # the fast noise of the raw acceleration over the last ~0.1 s (second difference, as vibration.py): a standing
        # car is dead quiet, a moving one never is (motor, wheels, rail joints)
        if self._a2 is not None and 0 < dt < 0.05:
            d2 = max(abs(x - 2 * y + z) for x, y, z in zip(a, self._a1, self._a2)) / D2_MAD
            self._shake += min(1.0, dt / 0.1) * (d2 - self._shake) if self._shake_s else d2
            self._shake_s += dt
        elif dt >= 0.05:
            self._shake_s, self._a1 = 0.0, None
        self.shake = self._shake if self._shake_s >= 0.1 else 9.9
        self._a1, self._a2 = a, self._a1
        g = tuple(g - b for g, b in zip(graw, self.bias))
        return self.clock.to_local(self.t_node, p.link_latency_s), _apply(self.rot, a), _apply(self.rot, g)

    def _zeroed(self, a: tuple, look_s: float) -> tuple:
        """The acceleration without what the chip reads too much. Its zero can be off by 1 or 2 g until it starts again: the Porsche's by
        [-18, 0, 0] m/s² from a start on, or by [4, -11, -3], 120 s of 2026-12-26 in all. Looked for after each start only, by the median of the first
        `look_s` against the sheet's vertical: far from it forward or upward (sideways alone it may be a turn), and not 1 g long (or it is the car
        that lies askew). Of 3579 starts of five days that lasted as long, 47 said so, right each of the 35 times that could be checked; no other
        came over three quarters of both. A zero that moves later, in mid-drive (at least four times in those days), is not seen before the next start."""
        if self._woke is not None:
            self._woke.append((self.t_node, a))
            if self.t_node - self._woke[0][0] < look_s:
                return a
            m = [statistics.median(x) for x in zip(*(x for _, x in self._woke))]
            off = tuple(x - G * u for x, u in zip(m, self.up))
            fwd, _, high = _apply(self.rot, off)  # (as the car is, not as its chip leans)
            if (len(self._woke) >= WOKE_N and (abs(fwd) > WOKE_X or abs(high) > WOKE_Z)
                    and abs(math.sqrt(sum(x * x for x in m)) - G) > WOKE_G):
                self.zero = off
            self._woke = None
        return a if self.zero is None else tuple(x - z for x, z in zip(a, self.zero))

    def level(self, a: tuple, k: float) -> None:
        """Standing car: its gravity is the vertical. However the chip sits (tilted on its mount), accel and gyro
        are turned so that z is up and x stays as close as it can to the chip's x (the car's forward)."""
        n = math.sqrt(sum(x * x for x in a))
        u = [b + (x / n - b) * k for b, x in zip(self.up, a)]
        n = math.sqrt(sum(x * x for x in u))
        self.up = tuple(x / n for x in u)
        self.rot = _rotation_to_z(self.up)

    def info(self, now: float, slot: int | None) -> dict:
        return {"node": self.node, "slot": slot, "rate_hz": len(self.rx), "lost": self.lost, "n": self.n,
                "age_s": None if self.last_rx is None else round(now - self.last_rx, 2),
                "gyro": [round(g, 3) for g in self.gyro], "bias": [round(b, 4) for b in self.bias],
                "tilt_deg": round(math.degrees(math.acos(max(-1.0, min(1.0, self.up[2])))), 1),
                "zero": self.zero and [round(x, 1) for x in self.zero], "still": self.still, "sheet": bool(self.sheet), "off_sheet_deg": None if self.off_sheet_deg is None else round(self.off_sheet_deg, 1),
                **self._vib()}

    def _vib(self) -> dict:
        """How much this car shakes (RMS of the fast noise in its yaw rate and accelerations) and the cut-offs it got."""
        f = self._f
        if not f:
            return {}
        return {"vib_yaw": round(f["gz"].noise, 3), "vib_acc": round(max(f[k].noise for k in ("ax", "ay", "az")), 2),
                "fc_yaw": round(f["gz"].fc, 1), "fc_acc": round(f["ay"].fc, 1)}


class _Base:
    stale_s = 5.0

    def __init__(self, hub: Any) -> None:
        self.hub = hub

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def health(self) -> dict[str, Any]:
        return {}


class CuSource(_Base):
    """A CU crossing. CU sector 1 is the finish line = our sector 0 (T0), 2 / 3 = the map's Check Lanes."""

    name, stale_s = "cu", 60.0

    def __init__(self, hub: Any) -> None:
        super().__init__(hub)
        self.clock, self.last_ts, self._far = ClockMap(), None, None

    def restart(self) -> None:
        """The CU's clock starts again from 0 (RaceLab starts a session): the offset is learnt anew."""
        self.clock, self.last_ts, self._far = ClockMap(), None, None

    def crossing(self, slot: int, cu_sector: int, arrival: float, cu_ts: float | None = None) -> None:
        """`arrival`: when the event reached us (add-on clock); `cu_ts`: the CU's own timestamp in ms, if the event has one.
        Capture time = cu_ts mapped through the learnt CU clock offset; without it, arrival minus the usual delay."""
        p = self.hub.p
        if cu_ts is None:
            t = arrival - p.fix_delay_s
        else:
            d = arrival - cu_ts / 1000.0
            if self.last_ts is not None and cu_ts < self.last_ts - 1000:  # the CU's clock restarts with each session
                self.restart()
            elif self.clock.q and d - self.clock.q[0][1] > 2.0:
                # far later than the clock says: a crossing heard late (the radio's journal after a fade), or the
                # clock restarted and landed on a later time than the last one. Two in a row the same amount off
                # = a restart; the first one alone is taken as late.
                if self._far is not None and abs(d - self._far) < 0.5:
                    self.restart()
                else:
                    self._far = d
            else:
                self._far = None
            self.last_ts = cu_ts
            self.clock.observe(cu_ts / 1000.0, arrival, p.cu_clock_window_s)
            t = self.clock.to_local(cu_ts / 1000.0, p.fix_delay_s)
        self.hub.emit(Measurement(slot, t, "sector", cu_sector - 1, p.fix_sigma_m, self.name, arrival))


class CameraSource(_Base):
    """trackloc's positions (`s` a lap fraction, lane?, v?, off?)."""

    name, stale_s = "camera", 2.0

    def fixes(self, cars: list[dict[str, Any]], arrival: float, age_s: float = 0.0) -> None:
        """`age_s`: how old the frame was when the poster sent it (its own measure, no shared clock needed)."""
        p, tm, t = self.hub.p, self.hub.tm, arrival - max(0.0, age_s)
        if tm is None:
            return
        for c in cars:
            slot, emit = int(c["slot"]), self.hub.emit
            emit(Measurement(slot, t, "pos", (float(c["s"]) % 1.0) * tm.L, p.camera_sigma_m, self.name, arrival))
            if c.get("v") is not None:
                emit(Measurement(slot, t, "speed", float(c["v"]), p.camera_v_sigma, self.name, arrival))
            if c.get("lane") in (0, 1):
                emit(Measurement(slot, t, "lane", c["lane"], 0.0, self.name, arrival))
            if c.get("off") is not None:
                emit(Measurement(slot, t, "off", float(bool(c["off"])), 0.0, self.name, arrival))


class SpeedModelSource(_Base):
    """The speed between fixes: a bot's motor model (driven by its throttle) or a human's lap-time profile.
    Called by each car after it predicts (`hub.advance_hooks`); the model state itself (Motor / Profile) lives on the Car."""

    name, stale_s = "model", 1.0

    def start(self) -> None:
        self.hub.advance_hooks.append(self.on_advance)

    def stop(self) -> None:
        if self.on_advance in self.hub.advance_hooks:
            self.hub.advance_hooks.remove(self.on_advance)

    def on_advance(self, car: Any, dt: float, s_old: float, imu: bool) -> None:
        p, x = self.hub.p, car.x
        if car.throttle is not None:
            if not car._bot:
                car.motor.v, car._bot = float(x[1]), True
            v_old = car.motor.v
            ref, sig = car.motor.step(dt, car.throttle, car.ratio()), p.model_sigma_bot
            dv = ref - v_old
        else:
            car._bot = False
            ref, sig = car.profile.at(x[0]), p.model_sigma_human
            dv = ref - car.profile.at(s_old)
        if car.located:
            return  # the locator has the speed; it takes the model's as a weak pull itself
        if not imu:  # no accelerometer: the model says how the speed moves, then its level is a measurement
            self.hub.emit(Measurement(car.slot, car.t, "dspeed", dv, 0.0, self.name, car.t))
        self.hub.emit(Measurement(car.slot, car.t, "speed", ref, sig * math.sqrt(max(1.0, p.model_tau_s / dt)), self.name, car.t))

    def health(self) -> dict[str, Any]:
        return {"bots": sum(1 for c in self.hub.cars.values() if c.throttle is not None)}


class ImuSource(_Base):
    """IMU nodes. `transport` is a receiver from sources.py (`samples()` async iterator + `health`); without
    one, `ingest(raw)` can still be called directly."""

    name, stale_s = "imu", 1.0

    def __init__(self, hub: Any, transport: Any = None) -> None:
        super().__init__(hub)
        self.transport, self.nodes, self.error = transport, {}, None
        self._task: asyncio.Task[Any] | None = None

    def start(self) -> None:
        if self.transport is not None:
            self._task = asyncio.get_running_loop().create_task(self._pump())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()

    async def _pump(self) -> None:
        try:
            async for s in self.transport.samples():
                try:
                    self.ingest(s)
                except Exception:  # one car's trouble: it is looked for again from nothing, the others go on
                    log.exception("node %s: a sample could not be used", s.node)
                    if (car := self.hub.cars.get(self.hub.slot_of(s.node))) is not None:
                        car.loc = None
        except SourceUnavailable as e:
            self.error = str(e)
            log.error("%s", e)
        except Exception as e:
            self.error = f"stopped: {e}"
            log.error("source stopped: %s", e)
        else:
            log.info("source finished")

    def ingest(self, raw: RawSample) -> None:
        hub, p = self.hub, self.hub.p
        if p.acc_stuck and (max(raw.a) == 32767 or min(raw.a) == -32768):
            return  # the mean of 5 readings at the end of the range: a knock, 10 ms, or an accelerometer that is stuck, for seconds. Silent is what it is
        node = self.nodes.get(raw.node)
        if node is None:
            node = self.nodes[raw.node] = Node(raw.node)
            node.use_sheet(hub.sheet_of(raw.node))
        slot = hub.slot_of(raw.node)
        thr = hub.throttle.get(slot) if slot is not None else None
        t, a, g = node.convert(raw, p, None if thr is None else thr == 0)
        hub.physics.sample(raw.node, raw, t, a, g, slot, node.up)  # the car's physics (physics.py)
        if slot is None or node.straddle:
            return
        emit, n = hub.emit, self.name
        if (car := hub.car(slot)) is not None:
            car.level_known = node.level_known
            car.motor_sheet = (node.sheet or {}).get("motor")
            if car.ear is not None:
                car.ear.sample(raw.rx, a, g, node.rebooted)
        f, dt = node.filters(p), node.dt
        if node.gap > 0.1:
            emit(Measurement(slot, t, "restart", node.gap, float(node.rebooted), n, raw.rx))
        yaw, ax, _, _ = f["gz"](g[2], dt), f["ax"](a[0], dt), f["ay"](a[1], dt), f["az"](a[2], dt)
        # a crash is a jolt: the high-passed acceleration (gravity and the car's own moves removed) far above
        # both a floor and this car's usual vibration
        jolt = math.sqrt(sum(f[k].r ** 2 for k in ("ax", "ay", "az")))
        if jolt > max(p.impact_ms2, p.impact_k * max(f[k].noise for k in ("ax", "ay", "az"))):
            emit(Measurement(slot, t, "off", 1.0, 0.0, n, raw.rx))
        # filtered values, placed back in time by the filter's delay; the noise it leaves lowers their weight
        emit(Measurement(slot, t - f["ax"].delay, "accel", ax, node.shake, n, raw.rx, (t, a[0])))
        emit(Measurement(slot, t - f["gz"].delay, "yaw", yaw, math.hypot(p.gyro_sigma, f["gz"].out_noise), n, raw.rx,
                         (t, math.hypot(g[0], g[1]), a[1])))

    def health(self) -> dict[str, Any]:
        now = time.monotonic()
        h = {"nodes": len(self.nodes), "node_age_s": min((n.info(now, None)["age_s"] for n in self.nodes.values()), default=None)}
        if self.error:
            h["error"] = self.error
        return h
