"""The core, no I/O: the sources' measurements (measure.py) -> one EKF per car -> positions with a confidence."""

from __future__ import annotations

import math
import statistics
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from racelab import calibration

from .calib import Calib
from .ear import Ear, Model, find
from .ekf import Car
from .inputs import G, CameraSource, CuSource, ImuSource, Node, SpeedModelSource  # noqa: F401  (G, Node re-exported)
from .measure import Measurement, Source
from .params import Params
from .physics import Physics
from .sources import RawSample
from .trackmap import TrackMap


class Hub:
    def __init__(self, params: Params, clock: Callable[[], float] = time.monotonic, weights: Path | None = None) -> None:
        """`weights`: the folder of the networks taught on this RaceLab's tracks (ear.py), None: none."""
        self.p, self.clock, self.weights = params, clock, weights
        self.model: Model | None = None  # the one of the track in use
        self._geometry: dict[str, Any] | None = None  # ... as RaceLab told it
        self.tm: TrackMap | None = None
        self.cars: dict[int, Car] = {}
        self.cu_lane_score = 0  # see cu_lane
        self.throttle: dict[int, int | None] = {}
        self.health: dict[str, int] = {}
        self.advance_hooks: list[Callable[..., None]] = []
        self.acc: dict[str, float] = {}  # learnt source accuracy, see Car.factor
        self.sector_off: dict[int, float] = {}  # learnt sensor offset per sector, m
        self.calib = Calib(self)
        self.sheets: dict[str, dict[str, Any]] = {}  # garage car (case aside) -> the sensor part of its calibration sheet
        self.physics = Physics()  # each car's grip, slides, vibration, reliability, measured as it drives
        self._load: deque[tuple[float, float, bool, int]] = deque()  # (wall time, seconds spent, a measurement?, replays)
        self.sources: dict[str, Source] = {}
        self.stats: dict[str, dict[str, Any]] = {}  # per source: records, outliers gated, last record (add-on clock)
        for s in (CuSource(self), CameraSource(self), ImuSource(self), SpeedModelSource(self)):
            self.add(s)

    def add(self, source: Source) -> None:
        """Register (replacing a source of the same name) and start a source."""
        if source.name in self.sources:
            self.sources[source.name].stop()
        self.sources[source.name] = source
        self.stats.setdefault(source.name, {"n": 0, "gated": 0, "last": None, "delay": deque(maxlen=64)})
        source.start()

    def stop(self) -> None:
        for s in self.sources.values():
            s.stop()

    def emit(self, m: Measurement) -> None:
        """Every source's way in."""
        car = self.car(m.slot)
        if car is None:
            return
        raw = m
        if m.kind == "pos":
            m = self.calib.correct(m)  # the source's learnt lag and bias
        st = self.stats.setdefault(m.source, {"n": 0, "gated": 0, "last": None, "delay": deque(maxlen=64)})
        if not car.replaying:
            st["n"] += 1
            st["last"] = self.clock()
            st["delay"].append((self.clock() if m.rx is None else m.rx) - raw.t)
        t0, r0, top = time.perf_counter(), car.replays, not car._depth and not car.replaying
        st["gated"] += car.apply(m)
        if top:  # not the speed model's records, produced inside an advance
            self._note(time.perf_counter() - t0, True, car.replays - r0)
        if m.kind == "sector" and not m.value and car.ear is not None:
            car.ear.crossing(self.clock() if m.rx is None else m.rx, m.t)
        if m.kind == "sector" and (s := self.tm.fix_s(int(m.value))) is not None:
            self.calib.on_sector(m.slot, int(m.value), m.t, s, float(car.x[1]))

    def _note(self, dur: float, meas: bool, replays: int = 0) -> None:
        now = self.clock()
        self._load.append((now, dur, meas, replays))
        while self._load and self._load[0][0] < now - 5.0:
            self._load.popleft()

    def load(self) -> dict:
        """The filter's own cost over the last 5 s: share of one core, time per measurement (mean / max), replays per second."""
        now = self.clock()
        rows = [r for r in self._load if r[0] >= now - 5.0]
        d = [r[1] for r in rows if r[2]]
        return {"cpu_share": round(sum(r[1] for r in rows) / 5.0, 4), "latency_ms_mean": round(1000 * sum(d) / len(d), 3) if d else None,
                "latency_ms_max": round(1000 * max(d), 3) if d else None, "replays_s": round(sum(r[3] for r in rows) / 5.0, 2),
                "records_s": round(len(d) / 5.0, 1)}

    @property
    def nodes(self) -> dict[int, Any]:
        return self.sources["imu"].nodes

    def use_sheets(self, sheets: dict[str, dict[str, Any]]) -> None:
        """The garage cars' calibration sheets ({car: {"sensor": {...}, ...}}), also to the nodes already heard."""
        parts = {str(car).strip().casefold(): {calibration.SECTION: {"data": d}} for car, d in sheets.items()}
        self.sheets = {car: {**s, "motor": calibration.motor(x)} for car, x in parts.items() if (s := calibration.sensor(x))}
        for i, node in self.nodes.items():
            node.use_sheet(self.sheet_of(i))

    def sheet_of(self, node: int) -> dict[str, Any] | None:
        return next((s for s in self.sheets.values() if s["node"] == node), None)

    def slot_of(self, node: int) -> int | None:
        """The slot of a node: its car's (the sheet says which car it is glued in, RaceLab who drives it), else the setting's."""
        car = next((c for c, s in self.sheets.items() if s["node"] == node), None)
        if car is not None:
            slot = next((i for i, c in sorted(self.physics.car_of.items()) if c.casefold() == car), None)
            if slot is not None:
                return slot
        slot = self.p.node_slots.get(str(node))
        # a car left on the rails that nobody drives does not speak for the one that took its slot, and has its own sensor
        return None if car is not None and self.physics.car_of.get(slot, "").casefold() in self.sheets else slot

    def set_map(self, geometry: dict[str, Any] | None) -> str | None:
        """New assembled map (`meta.track`, or a `track` event): cars start over. Returns an error text. The map in use told again (the
        connection to RaceLab came back) changes nothing: a car that stood would have no place until somebody pushed it."""
        if geometry and self.tm is not None and geometry == self._geometry:
            return None
        self._geometry = geometry
        self.cars, self.sector_off = {}, {}
        self.cu_lane_score = 0  # which lane is the CU's sensor A depends on how the track is laid: learnt again
        self.calib.reset()
        try:
            self.tm = TrackMap(geometry) if geometry else None
        except (ValueError, KeyError, TypeError) as e:
            self.tm, err = None, str(e)
            return err
        finally:
            self.model = find(self.weights, self.tm) if self.weights is not None and self.tm is not None else None
        return None

    def car(self, slot: int) -> Car | None:
        if self.tm is None:
            return None
        if slot not in self.cars:
            c = self.cars[slot] = Car(slot, self.tm, self.p, self.advance_hooks, self.acc, self.sector_off)
            c.set_throttle(self.throttle.get(slot))
            self._tune(c)
        return self.cars[slot]

    def _tune(self, car: Car) -> None:
        """This car's ear: on a track and a car the network learnt, whose sheet says how its sensor sits."""
        name = self.physics.car_of.get(car.slot, "").casefold()
        if not self.p.ear or self.model is None or name not in self.model.cars or name not in self.sheets:
            car.ear = None
        elif car.ear is None or car.ear.car != name:
            car.ear = Ear(self.model, name, self.tm.L)
            car.ear.order(-math.inf, car.throttle)

    def set_state(self, state: dict[str, Any]) -> None:
        """RaceLab's state: what each bot is told (the speed model's input, the lane requests)."""
        now = self.clock()
        self.physics.set_state(state)
        for b in state.get("bots") or []:
            slot = b["slot"]
            if b.get("active"):
                thr = b.get("applied") if b.get("applied") is not None else b.get("requested")
            else:
                thr = None
            self.throttle[slot] = thr
            car = self.cars.get(slot)
            if car:
                car.set_throttle(thr, now, by_hand=b.get("driver") == "manual")  # (a game pad's)
                car.set_lane_request(bool(b.get("lane_pending")) and thr is not None, now)

    # thin entry points for the connector / web / tests; the sources do the work
    def crossing(self, slot: int, sector: int, t: float, cu_ts: float | None = None) -> None:
        """A CU crossing (CU sector numbering: 1 = finish line) that reached us at `t`, with the CU's `cu_ts` (ms) if known."""
        self.sources["cu"].crossing(slot, sector, t, cu_ts)

    def session(self, state: str | None) -> None:
        """RaceLab's session changed state. On "grid" (a start) the CU's clock restarts from 0: without this the first
        crossings of the session would be placed with the old session's clock, seconds away from where they happened."""
        if state == "grid":
            self.sources["cu"].restart()

    def short_circuit(self, t: float) -> None:
        """The CU cut the rails, all of them, at `t` (told up to 7 s late, if its own link went first)."""
        for c in self.cars.values():
            c.cut_t = t

    def cu_lane(self, slot: int, sensor: int) -> None:
        """The CU's finish-line sensor (0 = A, 1 = B: one per lane) that saw `slot` at its last crossing.

        Which map lane is sensor A is set (`cu_sensor_a_lane`) or learnt: each crossing of a car whose lane the IMU or
        the camera already knows scores A = lane 0 or A = lane 1; 3 crossings ahead decide. Then each crossing sets
        the car's lane, IMU or not."""
        c = self.car(slot)
        if c is None:
            return
        a_lane = self.p.cu_sensor_a_lane
        if a_lane not in (0, 1):
            if c.lane_known:
                self.cu_lane_score += 1 if sensor == c.lane else -1
            if abs(self.cu_lane_score) < 3:
                return
            a_lane = 0 if self.cu_lane_score > 0 else 1
        c._vote(sensor ^ a_lane, self.p.lane_vote_cu)

    @property
    def cu_sensor_a(self) -> int | None:
        """The map lane of the CU's sensor A, if set or learnt yet."""
        if self.p.cu_sensor_a_lane in (0, 1):
            return self.p.cu_sensor_a_lane
        return None if abs(self.cu_lane_score) < 3 else (0 if self.cu_lane_score > 0 else 1)

    def camera(self, cars: list[dict[str, Any]], t: float, age_s: float = 0.0) -> None:
        self.sources["camera"].fixes(cars, t, age_s)

    def ingest(self, raw: RawSample) -> None:
        self.sources["imu"].ingest(raw)

    def tick(self, now: float) -> list[dict]:
        """Cars without a live IMU are advanced by the clock; returns the positions to publish."""
        out, t0 = [], time.perf_counter()
        for car in self.cars.values():
            self._tune(car)
            if car.ear is not None:
                car.ear.listen(now)
            if not car.imu_active(now):
                car.tick(now)
            pos = car.position(now)
            if pos:
                out.append(pos)
        self._note(time.perf_counter() - t0, False)
        return out

    def source_info(self, now: float) -> list[dict]:
        out = []
        for name, s in self.sources.items():
            st = self.stats[name]
            age = None if st["last"] is None else round(self.clock() - st["last"], 2)
            state = "idle" if age is None else "stale" if age > s.stale_s else "ok"
            delay = round(1000 * statistics.median(st["delay"])) if st["delay"] else None
            acc = " ".join(f"{k.split('.', 1)[1]} x{max(self.p.acc_min, min(self.p.acc_max, v ** 0.5)):.2f}"
                           for k, v in sorted(self.acc.items()) if k.startswith(name + "."))
            out.append({"name": name, "state": state, "n": st["n"], "gated": st["gated"], "age_s": age, "delay_ms": delay,
                        "accuracy": acc, "calibration": self.calib.describe(name, self.sector_off if name == "cu" else None),
                        **s.health()})
        return out

    def status(self, now: float) -> dict:
        return {"map": None if self.tm is None else {"length_m": round(self.tm.L, 3), "sectors": len(self.tm.sectors),
                                                      "changers": len(self.tm.changers)},
                "ear": None if self.model is None else {"file": self.model.path.name, "cars": sorted(self.model.cars)},
                "sources": self.source_info(now), "load": self.load(),
                "nodes": [n.info(now, self.slot_of(i)) for i, n in sorted(self.nodes.items())],
                "cars": [c.info(now) for _, c in sorted(self.cars.items())], "receiver": self.health}
