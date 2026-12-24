"""Simulated cars (dynamics, breakaway, fuel, pit lane) and "human" drivers."""

from __future__ import annotations

import math
import random

from .track import LAP_LENGTH, Lane, Track

VMAX = 4.2  # m/s at full speed (speed setting 15)
SPEED_MIN_SCALE = 0.55  # programmed max speed: 55 % (setting 0) .. 100 % (setting 15)
TAU_ACC = 0.45  # s, acceleration time constant
TAU_BRAKE = 0.30  # s, lifting off / braking (brake 15; brake 0 = 2× softer)
TAU_HOLD = 0.08  # s, car held by the CU (lights, pause) or slowed at the pit entry
PACE_SCALE = 0.40  # speed ceiling in pace car mode

SLIP_LIMIT = 0.08  # m, accumulated slip before leaving the track
SLIP_DECAY = 0.10  # m/s, slip recovers when the car is under the critical speed
DRIFT_LOSS = 0.0  # 1/s, speed lost while sliding over the critical speed (0 = none: the default sim)
MARSHAL_S = (2.0, 4.0)  # s, time before being put back on track

FUEL_MAX = 15.0
FUEL_LAPS = 20  # a full tank = 20 laps at race pace
RACE_PACE = 0.75  # average throttle (fraction) at race pace
FUEL_PER_M = FUEL_MAX / (FUEL_LAPS * LAP_LENGTH * RACE_PACE)  # per meter, at full throttle
EMPTY_SCALE = 0.35  # max speed without fuel

PIT_SPEED = 0.9  # m/s, pit lane speed limit
PIT_STOP_S = 2.5  # s, stop in the middle of the zone (refueling)
PIT_FUEL = 3  # a human pits below this level

GRID_GAP = 0.25  # m between two cars on the grid (behind the line)

# Human drivers
JUMP_START_PROB = 0.002  # probability of a false start, per human and per start
MISTAKE_RATE = 0.0005  # probability of a mistake per decision (20 Hz) when a corner approaches
LANE_CHANGE_PROB = 0.2  # probability of changing lane at each changer
SKILL = (0.88, 0.97)  # share of the critical speed aimed for in corners
REACTION_S = (0.15, 0.45)  # reaction delay to the lights
CONTROL_DT = 0.05  # s, decision period
# where a deslotted car ends up (out of the road / lying in its lane / across both lanes): a bend throws it
# outwards, so from the inner lane it often lands across the outer one
LIE_P = {"inner": (0.2, 0.3, 0.5), "outer": (0.6, 0.35, 0.05), "straight": (0.4, 0.45, 0.15)}
LIE_TURN = 0.02  # lane offset x curvature below this: a straight
FOLLOW_RANGE_M = 1.2  # contacts on: a human watches the car ahead this far
ZONE_LOOK_M = 1.5  # a human looks this far ahead for a single-file zone
FOLLOW_GAIN = 2.0  # 1/s, how hard it closes or opens the gap
FOLLOW_MISJUDGE = 0.004  # per decision while close: a misjudged gap (the lane check: 10x as rare)


class Car:
    """A car on the track. `s` = arc length (m) along its lane."""

    def __init__(self, slot: int, track: Track, rng: random.Random, *,
                 fuel_mode: bool, pit_lane: bool, top_speed: float | None = None,
                 drift_loss: float | None = None, slip_limit: float | None = None,
                 switch_m: float = 0.0, accel_tau: float | None = None,
                 marshal_s: tuple[float, float] | None = None, drift_room: bool = False,
                 fuel_laps: float = 0.0) -> None:
        # None = the module constant (the defaults); the Simulator passes its SimConfig's knobs
        self.top_speed = VMAX if top_speed is None else top_speed
        self.drift_loss = DRIFT_LOSS if drift_loss is None else drift_loss
        self.slip_limit = SLIP_LIMIT if slip_limit is None else slip_limit
        # lane change as an S of the lane offset over `switch_m` of road (0 = instant, the default sim)
        self.switch_m = switch_m
        self.accel_tau = TAU_ACC if accel_tau is None else accel_tau
        self.marshal_s = MARSHAL_S if marshal_s is None else tuple(marshal_s)
        self.drift_room = drift_room  # the slip tolerance follows the room outside the slot (assembled plans)
        # a full tank lasts `fuel_laps` laps of this track at race pace (0 = FUEL_LAPS of the default track)
        self.fuel_per_m = (FUEL_MAX / (fuel_laps * track.lanes[0].length * RACE_PACE)) if fuel_laps > 0 else FUEL_PER_M
        self.absent = False  # not taking part (disabled driver): not driven, not on the road
        self.switch_left = 0.0  # m of a narrowing's merge S still ahead (a changer is taken flat out)
        self.contacts_caused = self.contacts_taken = 0  # car-to-car contacts (Simulator, `contacts` on)
        self.slot = slot
        self.number: int | None = slot + 1  # whose word on the rails it obeys; a flashed car (virtual_cu.py) may have none
        self.track = track
        self.rng = rng
        self.fuel_mode = fuel_mode
        self.pit_lane = pit_lane
        self.lane = slot % 2
        self.s = track.lanes[self.lane].length - 0.2 - GRID_GAP * slot  # grid behind the line
        self.v = 0.0
        self.throttle = 0  # throttle actually applied
        self.laps = 0  # line crossings
        self.armed = False  # lane change requested
        self.off = False  # off track
        self.off_left = 0.0
        # while off: "out" (off the road: set by hand, a car taken off), "lane" (lying in its lane), "both" (across)
        self.lie = "out"
        self.aside = -1.2  # while off: where it lies across, in lane gaps towards the other lane (0 = its lane)
        self.slip = 0.0
        self.fuel = FUEL_MAX
        self.in_pit = False
        self.pit_stopped = False  # the stop of this visit is done
        self.stop_left = 0.0
        self.speed = self.brake = self.tank = 15  # J settings (words 0, 1, 2)

    def vmax(self) -> float:
        v = self.top_speed * (SPEED_MIN_SCALE + (1 - SPEED_MIN_SCALE) * self.speed / 15)
        return v * EMPTY_SCALE if self.fuel_mode and self.fuel <= 0 else v

    def step(self, dt: float, throttle: int, *, hold: bool = False, pace: bool = False) -> float | None:
        """Advance by `dt` s with throttle `throttle` (0..15).

        Returns the time (s) elapsed since the finish line was crossed if the
        car crossed it during this step, else None.
        """
        self.throttle = throttle
        if self.off:
            self.off_left -= dt
            self.off = self.off_left > 0
            return None
        if self.stop_left > 0:  # pit stop: refueling
            self.stop_left = max(0.0, self.stop_left - dt)
            self.fuel = FUEL_MAX if self.stop_left == 0 else min(FUEL_MAX, self.fuel + FUEL_MAX / PIT_STOP_S * dt)
            return None
        if self.v == 0.0 and throttle == 0:
            return None

        # first-order dynamics towards the target speed
        vmax = self.vmax() * (PACE_SCALE if pace else 1.0)
        target = vmax * throttle / 15
        if self.in_pit:
            target = min(target, PIT_SPEED)
        if hold or (self.in_pit and self.v > PIT_SPEED):
            tau = TAU_HOLD
        elif target >= self.v:
            tau = self.accel_tau
        else:
            tau = TAU_BRAKE / (0.5 + 0.5 * self.brake / 15)
        self.v += (target - self.v) * min(1.0, dt / tau)
        if self.v < 1e-3 and target == 0:
            self.v = 0.0
            return None

        ds = self.v * dt
        if self.fuel_mode:
            self.fuel = max(0.0, self.fuel - self.fuel_per_m * throttle / 15 * ds * (2 - self.tank / 15))
        track = self.track
        length = track.lanes[self.lane].length
        s_old = self.s
        self.s += ds

        crossed = None
        if self.s >= length:  # finish line
            self.s -= length
            s_old = 0.0
            crossed = self.s / self.v
            self.laps += 1
        self._events(s_old)
        if self.in_pit:
            return crossed

        # critical speed: breakaway if exceeded for too long
        idx = track.locate(self.lane, self.s)
        vc = track.lanes[self.lane].vc[idx]
        merging = self.switch_left > 0
        if merging:  # a narrowing's merge: the S adds curvature to the road's; it may drift there, never deslots
            self.switch_left -= ds
            vc = min(vc, self.switch_vc(vc))
        if self.v > vc:
            lane = track.lanes[self.lane]
            f, held = 1.0, False
            if self.drift_room and lane.slip_f is not None:
                f, held = lane.slip_f[idx], lane.held[idx]
            self.slip += (self.v - vc) * dt
            # a sliding car scrubs speed, three times as hard against a guardrail, which also keeps it on
            self.v -= self.drift_loss * (3.0 if held else 1.0) * (self.v - vc) * dt
            if held or merging:
                self.slip = min(self.slip, 0.99 * self.slip_limit * f)
            elif self.slip > self.slip_limit * f:
                self.deslot(self.rng)
        else:
            self.slip = max(0.0, self.slip - SLIP_DECAY * dt)
        return crossed

    def deslot(self, rng: random.Random) -> None:
        """Off the track, until the marshal puts it back; where it lands is drawn (LIE_P)."""
        turn = self.track.lanes[self.lane].turn
        t = turn[self.track.locate(self.lane, self.s)] if turn else 0.0
        bend = "inner" if t > LIE_TURN else "outer" if t < -LIE_TURN else "straight"
        self.lie = rng.choices(("out", "lane", "both"), LIE_P[bend])[0]
        # outwards = across the other lane from the inner lane, away from it from the outer one
        self.aside = {"out": 2.0 if bend == "inner" else -1.2, "lane": 0.0, "both": 0.5}[self.lie]
        self.off, self.off_left = True, self.marshal_time(rng)
        self.v = self.slip = 0.0

    @property
    def blocks(self) -> list[int]:
        """The lanes this car is in the way of while it lies off the track (in a single-file zone the
        lanes are one road: lying in it blocks both)."""
        if not self.off or self.lie == "out":
            return []
        track = self.track
        if self.lie == "both" or (track.single_file and track.zone_at(track.fraction(self.lane, self.s)) is not None):
            return [0, 1]
        return [self.lane]

    def marshal_time(self, rng: random.Random) -> float:
        """Time before this car is put back on the track; a deslot in a single-file zone takes the upper part
        of the range (a slot to be cleared among cars)."""
        lo, hi = self.marshal_s
        if self.track.single_file and self.track.zone_at(self.track.fraction(self.lane, self.s)) is not None:
            lo = (lo + hi) / 2
        return rng.uniform(lo, hi)

    def _can_switch(self, k: int) -> bool:
        """Changer k lets a car on this lane through to the other one (a one-way changer: to_left / to_right)."""
        moves = self.track.moves
        move = moves[k] if k < len(moves) else "both"
        return move == "both" or (move == "to_left" and self.lane == 1) or (move == "to_right" and self.lane == 0)

    def switch_vc(self, vc: float = 99.0) -> float:
        """Critical speed while switching lane: the lane offset D follows a cosine S over `switch_m`,
        peak curvature D·π²/(2·L²), added to the road's (vc² = grip / curvature)."""
        if not self.switch_m:
            return vc
        k_sw = 2 * self.track.lane_offset * math.pi ** 2 / (2 * self.switch_m ** 2)
        return min(vc, math.sqrt(self.track.grip / (self.track.grip / vc ** 2 + k_sw)))

    def _events(self, s_old: float) -> None:
        """Lane changers, pit lane entry/stop/exit between `s_old` and `self.s`."""
        lane = self.track.lanes[self.lane]
        s = self.s
        if not self.in_pit:  # a forced merge (the narrowing's): the slot ends, the car is put on the other one
            for m_s, moved, kind in lane.forced_s:
                if self.lane in moved and s_old < m_s <= s:
                    u = self.track.fraction(self.lane, s)
                    self.lane = moved[self.lane]
                    self.s = self.track.arc(self.lane, u)
                    if kind == "merge" and not self.track.slots:  # a merge is an S of the slot (where the plan does
                        # not draw the slots itself); a crossover is a flat swap
                        self.switch_left = self.switch_m
                    lane, s = self.track.lanes[self.lane], self.s
                    break
        if self.in_pit:
            if not self.pit_stopped and s_old < lane.pit_stop <= s:
                self.s, self.v = lane.pit_stop, 0.0
                self.stop_left, self.pit_stopped = PIT_STOP_S, True
            elif s_old < lane.pit_out <= s:
                self.in_pit = self.pit_stopped = False
        elif self.armed:
            if (self.pit_lane and s_old < lane.pit_in <= s
                    and self.track.pit_from in (None, self.lane)):  # the pit entry is taken from one lane
                self.in_pit, self.armed = True, False
            elif any(s_old < c <= s and self._can_switch(k) for k, c in enumerate(lane.changer_s)):
                u = self.track.fraction(self.lane, s)
                self.lane = 1 - self.lane
                self.s = self.track.arc(self.lane, u)
                self.armed = False  # the guide pivots, the body barely follows: flat out, no S to slow for


class Human:
    """Simulated driver: anticipates corners, obeys the lights, changes lane, pits."""

    def __init__(self, car: Car, rng: random.Random, skill: tuple[float, float] | None = None,
                 cars: list[Car] | None = None, car_length: float = 0.0) -> None:
        self.car = car
        self.cars = cars or []  # the field, when contacts are on: follow, don't ram
        self.car_length = car_length
        self.blind_left = 0.0  # a misjudged gap: no following for a moment
        self.rng = rng
        self.skill = rng.uniform(*(SKILL if skill is None else skill))
        self.wait = 0.0  # reaction at the start
        self.jump_left: float | None = None  # scheduled false start
        self.mistake_left = 0.0
        self._acc = 0.0
        self._last = 0
        self._rolled: tuple[int, int] | None = None  # last changer rolled for

    def countdown(self) -> None:
        """Countdown start: randomly decide on a possible false start."""
        self.jump_left = self.rng.uniform(0.3, 4.0) if self.rng.random() < JUMP_START_PROB else None

    def go(self) -> None:
        """Lights out: reaction time before moving off."""
        self.jump_left = None
        self.wait = self.rng.uniform(*REACTION_S)
        self._last = 0

    def throttle(self, dt: float, phase: int) -> int:
        if 2 <= phase <= 6:
            if self.jump_left is not None:
                self.jump_left -= dt
                if self.jump_left <= 0:
                    return 8
            return 0
        if phase not in (0, 7):
            return 0
        if self.wait > 0:
            self.wait -= dt
            return 0
        self._acc += dt
        if self._acc >= CONTROL_DT:
            self._acc -= CONTROL_DT
            self._last = self._decide()
        return self._last

    def _decide(self) -> int:
        car, rng = self.car, self.rng
        track = car.track
        lane = track.lanes[car.lane]
        vmax = car.vmax()

        # minimum critical speed over ~0.5 s of road ahead
        i = track.locate(car.lane, car.s)
        count = max(1, int((0.5 * car.v + 0.25) * track.n / lane.length))
        window = lane.vc[i:i + count] + lane.vc[:max(0, i + count - track.n)]
        vc_ahead = min(window)
        if car.switch_m and car.armed and any(0 < c - car.s < 0.3 + 0.5 * car.v for c in lane.changer_s):
            vc_ahead = min(vc_ahead, car.switch_vc())  # a lane change coming: slow for the switch
        target = min(vmax, self.skill * vc_ahead)

        if self.car_length:
            target = min(target, self._follow_speed(car))
        throttle = 15 * target / vmax + rng.gauss(0, 0.35)
        if vc_ahead < 0.8 * vmax and self.mistake_left <= 0 and rng.random() < MISTAKE_RATE:
            self.mistake_left = rng.uniform(0.4, 1.0)  # missed braking
        if self.mistake_left > 0:
            self.mistake_left -= CONTROL_DT
            throttle += 5

        self._plan_lane(car, lane)
        return max(0, min(15, round(throttle)))

    def _follow_speed(self, car: Car) -> float:
        """Speed that keeps clear of the car ahead in our lane (it brakes when close); now and then
        a human misjudges the gap and does not."""
        if self.blind_left > 0:
            self.blind_left -= CONTROL_DT
            return 99.0
        track = car.track
        length = track.lanes[car.lane].length
        lap = track.lanes[0].length
        u = track.fraction(car.lane, car.s)
        # in or just before a single-file zone a car ahead in the OTHER lane is in the way too
        zone = bool(track.single_file) and track.zone_near(u, ZONE_LOOK_M / lap)
        for other in self.cars:
            if other is car or other.in_pit or other.absent:
                continue
            if other.off:  # a car lying in our lane (or across both): a stopped car ahead
                if car.lane not in other.blocks:
                    continue
                gap = ((track.fraction(other.lane, other.s) - u) % 1.0) * lap
            elif other.lane == car.lane:
                gap = (other.s - car.s) % length
            elif zone and track.zone_at(track.fraction(other.lane, other.s)) is not None:
                gap = ((track.fraction(other.lane, other.s) - u) % 1.0) * lap
                if gap == 0.0 and other.slot < car.slot:
                    gap = 1e-6  # a tie: the lower slot is ahead
            else:
                continue
            if gap < FOLLOW_RANGE_M:
                if self.rng.random() < FOLLOW_MISJUDGE:
                    self.blind_left = self.rng.uniform(0.3, 0.8)
                    return 99.0
                return max(0.0, other.v + FOLLOW_GAIN * (gap - 2 * self.car_length))
        return 99.0

    def _lane_free(self, car: Car, changer: float) -> bool:
        """No car in the other lane alongside (or just behind and faster) at the changer."""
        other_lane = 1 - car.lane
        length = car.track.lanes[other_lane].length
        u = car.track.fraction(car.lane, changer)
        at = car.track.arc(other_lane, u)
        for other in self.cars:
            if other is car or other.lane != other_lane or other.off:
                continue
            d = (other.s - at + length / 2) % length - length / 2  # signed, + = ahead of the changer
            if -2.5 * self.car_length - 0.3 * max(other.v - car.v, 0) < d < 2.5 * self.car_length:
                return False
        return True

    def _plan_lane(self, car: Car, lane: Lane) -> None:
        """Set the lane change request: pits if the tank is low, otherwise random."""
        if car.in_pit or car.armed:
            return
        if car.pit_lane and car.fuel < PIT_FUEL and 0 < lane.pit_in - car.s < 1.5:
            car.armed = True
            return
        for k, changer in enumerate(lane.changer_s):
            if 0 < changer - car.s < 1.0 and self._rolled != (car.laps, k):
                self._rolled = (car.laps, k)
                car.armed = self.rng.random() < LANE_CHANGE_PROB
                if car.armed and self.car_length and self.rng.random() >= FOLLOW_MISJUDGE * 10 \
                        and not self._lane_free(car, changer):
                    car.armed = False  # somebody alongside in the other lane: stay
