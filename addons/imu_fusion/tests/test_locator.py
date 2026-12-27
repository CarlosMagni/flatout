"""The particle filter that says where an IMU car is (locator.py): found from the curves alone, found again after
a crash, a silent car stands still, the CU's clock restart, a rebooted node."""

import json
import math
from dataclasses import replace

import numpy as np
import pytest

from imu_fusion.hub import Hub
from imu_fusion.locator import Locator
from imu_fusion.params import Params
from imu_fusion.sources import RawSample
from imu_fusion.speed import Profile
from imu_fusion.trackmap import towed

from .synth import World, raw_sample, run
from .test_estimator import hub_for

pytestmark = pytest.mark.filterwarnings("ignore")

K = 1 / 0.297  # every curve of the home layouts is an R1
# (length m, curvature): right 120, left 120, right hairpin, a long straight, right hairpin, left hairpin, right hairpin
SEGMENTS = [(1.85, 0), (0.62, -K), (0.4, 0), (0.62, K), (1.3, 0), (0.93, -K), (4.0, 0), (0.93, -K), (1.2, 0), (0.93, K),
            (2.2, 0), (0.93, -K), (3.0, 0)]


class Map:
    """What the locator reads of a TrackMap, for a track given as straights and curves."""

    def __init__(self) -> None:
        self.ds = 0.05
        k = np.concatenate([np.full(round(length / self.ds), kap) for length, kap in SEGMENTS])
        self.n, self.L, self.finish, self.off = len(k), len(k) * self.ds, 0.0, 0.0495
        self._k = [k, k / (1 - self.off * k), k / (1 + self.off * k)]  # the centre line, the left slot, the right one
        self._offs, self.changers, self.merges = [np.full(self.n, self.off), np.full(self.n, -self.off)], [], []
        # what the sensor of a car on each slot reads there (per m/s, per (m/s)²)
        self.body = [towed(self._k[j + 1], self.ds * (1 - o * k), params().tow_m) for j, o in enumerate(self._offs)]


class Drive:
    """A car on one slot of that track: slow in the curves, faster on the straights; its gyro, forward and sideways
    acceleration, noisy."""

    def __init__(self, tm: Map, s: float = 0.0, seed: int = 1, lane: int = 0) -> None:
        self.tm, self.s, self.v, self.t, self.rng, self.lane, self.ay = tm, s, 0.0, 0.0, np.random.default_rng(seed), lane, 0.0

    def kap(self, s: float, line: int | None = None) -> float:
        return float(self.tm._k[self.lane + 1 if line is None else line][int(s % self.tm.L / self.tm.ds) % self.tm.n])

    def step(self, dt: float = 0.01) -> tuple[float, float, float]:
        ahead = any(self.kap(self.s + d) for d in (0.0, 0.2, 0.4))
        a = float(np.clip(((1.3 if ahead else 2.8) - self.v) / 0.25, -6.0, 4.0))
        self.v += a * dt
        off = self.tm.off if self.lane == 0 else -self.tm.off
        self.s = (self.s + self.v * dt / (1 - off * self.kap(self.s, 0))) % self.tm.L  # the inside slot is the shorter one
        self.t += dt
        i = int(self.s % self.tm.L / self.tm.ds) % self.tm.n
        yaw, side = self.v * self.tm.body[self.lane][0][i], self.v ** 2 * self.tm.body[self.lane][1][i]
        self.ay = side + self.rng.normal(0, 1.0)
        return self.t, yaw + self.rng.normal(0, 0.03), a + self.rng.normal(0, 0.5)


def params() -> Params:
    """The defaults, tuned on real cars, but for this car's clean accelerometer (a real one says little of the
    speed on a straight: pf_accel_sigma leaves it free; this one is exact)."""
    p = Params()
    p.pf_accel_sigma = 0.5
    return p


def err(loc: Locator, car: Drive) -> float:
    return abs((loc.mean_s - car.s + loc.L / 2) % loc.L - loc.L / 2)


def follow(loc: Locator, car: Drive, seconds: float) -> list[tuple[float, float]]:
    """-> [(error m, sigma m)] at each step."""
    out = []
    for _ in range(round(seconds / 0.01)):
        if loc.step(*car.step(), ay=car.ay):
            out.append((err(loc, car), loc.sigma_s))
    return out


def test_a_car_is_found_from_the_curves_alone_and_followed():
    tm = Map()
    loc, car = Locator(tm, params(), seed=3), Drive(tm, s=7.0)
    assert loc.sigma_s > 3.0  # anywhere on the track
    follow(loc, car, 14.0)  # about a lap and a half, no crossing ever
    rows = follow(loc, car, 14.0)
    e = np.array([r[0] for r in rows])
    print(f"error median {np.median(e):.3f} m, p95 {np.percentile(e, 95):.3f} m")
    assert np.median(e) < 0.15 and np.percentile(e, 95) < 0.6


def test_a_car_put_back_elsewhere_after_a_crash_is_found_again_and_never_sure_of_a_wrong_place():
    tm, p = Map(), params()
    loc, car = Locator(tm, p, seed=4, s=0.0, sigma=0.05), Drive(tm)
    follow(loc, car, 6.0)
    assert err(loc, car) < 0.5
    crash_s = car.s
    car.s, car.v = (crash_s + 7.0) % tm.L, 0.0  # it flew off; somebody puts it back 7 m further, 5 s later
    car.t += 5.0
    loc.gap(5.0, rebooted=True)
    assert loc.sigma_s > p.conf_sigma_lo_m  # it could be anywhere: no confidence
    rows = follow(loc, car, 12.0)
    sure_wrong = np.mean([e > 0.5 and p.conf(s) >= 0.3 for e, s in rows])
    late = np.array([e for e, _ in rows[len(rows) * 2 // 3:]])
    print(f"sure of a wrong place {100 * sure_wrong:.0f} % of the time; error at the end p90 {np.percentile(late, 90):.2f} m")
    assert sure_wrong < 0.1 and np.percentile(late, 90) < 0.5


def moved(shift: float, after: float, seed: int) -> tuple[Locator, Drive]:
    """A car well followed for `after` s, then `shift` m from where it is told with no silence at all."""
    tm = Map()
    loc, car = Locator(tm, params(), seed=seed, s=0.0, sigma=0.05), Drive(tm)
    follow(loc, car, after)
    car.s = (car.s + shift) % tm.L
    return loc, car


def test_a_car_whose_gyro_contradicts_the_map_is_not_sure_of_the_first_turn_that_looks_right():
    """Live 2026-12-22: told in the last turn before it was there, then sure of the hairpin, it ran into the car ahead."""
    for shift, after in ((7.0, 6.0), (-4.0, 6.0)):
        for seed in range(4):
            loc, car = moved(shift, after, seed)
            j0, wrong = loc.jumps, 0
            for _ in range(800):
                loc.step(*car.step(), ay=car.ay)
                wrong += loc.jumps > j0 and not loc.turns_left and loc.p.conf(loc.sigma_s) >= 0.3 and err(loc, car) > 1.5
            assert wrong == 0, (shift, after, seed)
            assert not loc.turns_left and err(loc, car) < 0.3  # found, and believed again


def test_a_car_found_again_close_to_its_last_sure_place_is_believed_without_two_turns():
    loc, car = moved(-1.0, 6.0, 0)
    left = []
    for _ in range(150):  # 1.5 s: the second turn from there is further
        loc.step(*car.step(), ay=car.ay)
        left.append(loc.turns_left)
    assert max(left) == 2 and left[-1] == 0 and err(loc, car) < 0.3


def test_a_short_power_cut_is_a_car_that_coasts_on():
    tm = Map()
    loc, car = Locator(tm, params(), seed=5, s=0.0, sigma=0.05), Drive(tm)
    follow(loc, car, 3.0)
    for _ in range(25):  # a braid bounce: 0.25 s without power, the node restarts
        car.step()
    loc.gap(0.25, rebooted=True)
    rows = follow(loc, car, 3.0)
    assert np.percentile([e for e, _ in rows], 90) < 0.5


def test_a_braid_bounce_hardly_slows_the_car():
    """0.23 s of silence is 0.21 s of a node starting again and 0.02 s without power: not a second of braking."""
    loc = Locator(Map(), params(), seed=5, s=0.0, sigma=0.05)
    loc.v[:] = 3.0
    loc.gap(0.23, rebooted=True)
    assert np.mean(loc.v) == pytest.approx(3.0 - 0.02 * loc.p.coast_decel, abs=0.05)


def test_a_crossing_heard_late_puts_the_car_where_it_has_driven_since():
    tm = Map()
    loc, car = Locator(tm, params(), seed=6), Drive(tm, s=tm.L - 3.0)  # anywhere
    t_cross = None
    for _ in range(400):
        s0 = car.s
        loc.step(*car.step())
        if t_cross is None and car.s < s0:
            t_cross = car.t
        if t_cross is not None and car.t - t_cross >= 1.2:  # the radio delivers it 1.2 s late
            break
    loc.fix(0.0, t_cross, 0.02)
    assert err(loc, car) < 0.25 and loc.sigma_s < 0.3


# ------------------------------------------------------------------ in the hub
@pytest.fixture(scope="module")
def world():
    return World()


def test_a_silent_imu_car_stands_where_it_stopped_until_it_is_seen_again(world):
    hub = hub_for(world)
    run(hub, world, T=6.0)
    car = hub.cars[0]
    t, s = car.imu_t, float(car.x[0])
    for k in range(1, 30):  # 3 s with no sample (over a lap of this track): it has no power, it is not lapping on a speed model
        hub.tick(t + 0.1 * k)
    assert abs(hub.tm.wrap(car.x[0] - s)) < 0.6 and car.x[1] == 0.0 and car.off(t + 3.0)  # it rolled out, then stands
    pos = car.position(t + 3.0)
    assert pos["off"] and abs(hub.tm.wrap(pos["s"] * hub.tm.L - s)) < 0.6
    # ... but a car that crosses the line while its node is silent does drive, without its IMU: the speed model takes over
    hub.crossing(0, 1, t + 3.0)
    assert car.blind and car.loc is None
    hub.tick(t + 3.5)
    assert 0.2 < car.x[0] < 2.0 and not car.off(t + 3.5 + hub.p.imu_lost_s)


def test_a_car_whose_sensor_dies_just_before_the_line_drives_on(world):
    """Live 2026-12-23: a hand-driven car did laps of 9.3, 11.7 and 9.7 s with its chip hung since the line, and was told off for 26 s
    of them: the bots gave way to a wreck that was not there."""
    for on, bot, pad in ((1, False, False), (0, False, False), (1, True, False), (1, False, True)):
        hub = hub_for(world)
        hub.p.mute_line = on
        run(hub, world, T=6.0)
        car = hub.cars[0]
        t = car.imu_t
        if bot:  # (its pilot stops it, told off: there it stands, and the others have to know)
            car.set_throttle(8, t)
            on = 0
        if pad:  # a game pad: its throttle is known, but a person drives, as with a Carrera controller
            hub.set_state({"bots": [{"slot": 0, "active": True, "driver": "manual", "applied": 8, "lane_pending": False}]})
        hub.crossing(0, 1, t + 0.2)
        told = []
        for k in range(1, 30):
            hub.tick(t + 0.1 * k)
            told.append(car.position(t + 0.1 * k))
        assert any(p["off"] for p in told) != bool(on)
        assert not on or told[-1]["conf"] == 0.0 and car.loc is not None  # nobody knows where it is: no car follows it there; its locator waits
        if on:  # ... until it misses its next pass
            late = t + 0.2 + 1.1 * hub.p.overdue_laps * (car.lap_s or hub.tm.L / car.profile.mean())
            hub.tick(late)
            assert not told[-1]["off"] and car.position(late)["off"] and car.position(late)["conf"] == 0.0
            car.lap_s = None  # its first pass: how long a lap takes is worked out from its samples
            json.dumps([car.position(t + 0.3), car.position(late), car.info(late)])  # (a numpy bool: RaceLab was sent no place any more, of any car)


def test_a_car_heard_now_and_then_is_not_told_off_at_each_silence(world):
    """The Ferrari's radio, 2026-12-26: one packet in ten heard, told off 114 times in a race while it drove, 77 s of it with a place that was
    believed. By hand it drives and nobody knows where; a bot told off stops, and has to be seen; and one that tumbled is off all the same."""
    for bot, roll, on in ((False, 0.0, 2), (True, 0.0, 2), (False, 5.0, 2), (False, 0.0, 1)):
        hub = hub_for(world)
        hub.p.mute_line = on
        run(hub, world, T=6.0)
        car, t = hub.cars[0], hub.cars[0].imu_t
        for k in range(1, 21):
            hub.tick(t + 0.1 * k)
        hub.crossing(0, 1, t + 2.0)  # the line sees it in a long silence ...
        assert car.blind
        for k in range(40):  # ... then it is heard for 0.4 s, and no more
            hub.ingest(raw_sample(1, 700 + k, t + 2.5 + 0.01 * k, (0.3 * (-1) ** k, 0.0, 9.8), (roll, 0.0, 0.03), t + 2.5 + 0.01 * k, hub.p))
        car.set_throttle(8 if bot else None, t + 2.9)
        told = [car.position(t + 2.9 + 0.1 * k) for k in range(12, 38) if hub.tick(t + 2.9 + 0.1 * k) is not None]
        assert not car.mute and [p["off"] for p in told[:15]] == [bot or roll > 0 or on < 2] * 15
        if on < 2:  # as it was: off, and no longer after imu_lost_s
            assert not told[-1]["off"]
            continue
        assert bot or (told[-1]["off"] and told[-1]["s"] == told[0]["s"] and told[-1]["why"] == "crash" if roll else told[4]["conf"] == 0.0)


def test_a_car_with_no_imu_whose_crossing_is_overdue_stops_and_is_not_trusted(world):
    hub = hub_for(world)
    for k in range(4):  # laps of 3 s, then nothing: it crashed
        hub.crossing(0, 1, 3.0 * k)
        hub.tick(3.0 * k + 0.1)
    car = hub.cars[0]
    for k in range(1, 40):
        hub.tick(9.0 + 0.1 * k)
    assert not car.overdue(12.9) and car.x[1] > 0.5  # under 1.5 laps late: still driven by the profile
    for k in range(40, 100):
        hub.tick(9.0 + 0.1 * k)
    s = float(car.x[0])
    hub.tick(25.0)
    pos = car.position(25.0)
    assert float(car.x[0]) == s and (pos is None or pos["conf"] == 0.0)


def test_the_lap_profile_counts_one_lap_between_two_crossings_and_ignores_a_stop(world):
    hub = hub_for(world)
    pr = Profile(hub.tm, hub.p)
    lap = hub.tm.L / 2.0
    for k in range(8):
        pr.on_fix(0.0, lap * k)  # laps at 2 m/s
    assert pr.mean() == pytest.approx(2.0, rel=0.05)
    before = list(pr.v)
    pr.on_fix(0.0, lap * 7 + 60.0)  # the car stood for a minute: still one lap, and not one to learn from
    assert pr.v == before
    pr.on_fix(0.0, lap * 7 + 60.0 + 0.2)  # however short the lap, no speed beyond what a car can do
    for _ in range(20):
        pr.on_fix(0.0, pr.last[1] + 0.2)
    assert max(pr.v) <= hub.p.v_max


def test_a_rebooted_node_is_told_from_a_radio_hole(world):
    hub = hub_for(world)
    p, seen = hub.p, []
    emit = hub.emit
    hub.emit = lambda m: (seen.append(m) if m.kind == "restart" else None, emit(m))[1]
    t, seq = 0.0, 0
    for _ in range(100):
        t, seq = t + 0.01, seq + 1
        hub.ingest(raw_sample(1, seq, 500.0 + t, (0, 0, 9.81), (0, 0, 0), t, p))
    t, seq = t + 0.5, seq + 50  # half a second lost on the air: the node's counter and clock went on together
    hub.ingest(raw_sample(1, seq, 500.0 + t, (0, 0, 9.81), (0, 0, 0), t, p))
    assert [(round(m.value, 2), m.sigma) for m in seen] == [(0.5, 0.0)]
    t += 0.3  # a power cut: the counter starts again from 0, the clock from anything
    hub.ingest(RawSample(1, 0, 123456, (0, 0, 8192), (0, 0, 0), t))
    assert [(round(m.value, 2), m.sigma) for m in seen][1:] == [(0.3, 1.0)]
    node = hub.nodes[1]
    assert node.rebooted and node.dt == pytest.approx(0.3)
    hub.ingest(RawSample(1, 1, 133456, (0, 0, 8192), (0, 0, 0), t + 0.01))
    assert not node.rebooted and node.dt == pytest.approx(0.01)
    assert abs(node.clock.to_local(node.t_node, 0.0) - (t + 0.01)) < 0.02  # its new clock is mapped at once


def test_a_sensor_dropout_is_a_car_that_drove_on(world):
    """The sensor stops answering for a second, the node lives on (490 times in 105 minutes on one car, 2026-12-21): its
    clock went on but its counter did not. One packet averages readings from before and after, stamped in between."""
    hub = hub_for(world)
    p, seen, emit = hub.p, [], hub.emit
    hub.emit = lambda m: (seen.append(m), emit(m))[1]
    for i in range(1, 101):
        hub.ingest(raw_sample(1, i, 500.0 + i * 0.01, (0, 0, 9.81), (0, 0, 0), i * 0.01, p))
    n, node = len(seen), hub.nodes[1]
    hub.ingest(raw_sample(1, 101, 501.5, (0, 0, 9.81), (0, 0, 0), 2.03, p))
    assert node.straddle and not node.rebooted and len(seen) == n  # nothing is made of that packet
    hub.ingest(raw_sample(1, 102, 502.04, (0, 0, 9.81), (0, 0, 0), 2.04, p))
    assert [(round(m.value, 2), m.sigma) for m in seen[n:] if m.kind == "restart"] == [(1.04, 0.0)]  # the whole hole, once
    hub.ingest(raw_sample(1, 103, 502.05, (0, 0, 9.81), (0, 0, 0), 2.05, p))
    assert not node.straddle and not node.rebooted and node.gap == pytest.approx(0.01)


def test_the_cu_clock_restart_of_a_new_session_does_not_misplace_the_crossings(world):
    def placed(tell_session: bool) -> list[float]:
        hub, out = hub_for(world), []
        emit = hub.emit
        hub.emit = lambda m: (out.append(m.t) if m.kind == "sector" else None, emit(m))[1]
        for k in range(5):  # a session: the CU's clock is 100 s behind ours
            hub.crossing(0, 1, 100.0 + 3.0 * k + 0.05, cu_ts=3000.0 * k)
        if tell_session:
            hub.session("grid")
        for k in range(4):  # the next one: its clock restarted at 130 and already shows more than the last one did
            hub.crossing(0, 1, 130.0 + 14.0 + 3.0 * k + 0.05, cu_ts=14000.0 + 3000.0 * k)
        return out[5:]

    want = [144.0 + 3.0 * k for k in range(4)]
    assert placed(True) == pytest.approx(want, abs=0.06)
    late = placed(False)  # not told: the first is taken for a crossing heard late, the second shows the restart
    assert late[1:] == pytest.approx(want[1:], abs=0.06) and late[0] < want[0] - 10


@pytest.mark.parametrize("lane", [0, 1])
def test_the_lane_is_found_with_the_place_and_changes_where_the_track_lets_it(lane):
    """The two slots' radii differ by 40 %: a_y / w² tells them apart whatever the speed. Between two curves only a
    changer or a merge changes it."""
    tm, p = Map(), params()
    loc, car = Locator(tm, p, seed=4, s=0.0, sigma=0.05), Drive(tm, lane=lane)
    rows = follow(loc, car, 12.0)
    assert abs(loc.p_lane1 - lane) < 0.1 and err(loc, car) < 0.25 and np.median([e for e, _ in rows]) < 0.15
    tm.merges = [((car.s + 0.3) % tm.L, lane, 1 - lane)]  # a narrowing just ahead: every car leaves it on the other slot
    after = Locator(tm, p, seed=4, s=car.s, sigma=0.05, v=1.5)
    after.lane[:] = lane
    after._roll(np.full(after.n, 0.6))
    assert after.lane.mean() == 1 - lane
    tm.merges, tm.changers = [], [((car.s + 0.3) % tm.L, "both")]
    for asked, share in ((None, p.lane_change_human), (True, p.lane_change_asked), (False, p.lane_change_unasked)):
        one = Locator(tm, p, seed=4, s=car.s, sigma=0.05, v=1.5)
        one.lane[:], one.asked = lane, asked
        one._roll(np.full(one.n, 0.6))
        assert np.mean(one.lane != lane) == pytest.approx(share, abs=0.03)
    one_way = "to_right" if lane == 1 else "to_left"  # it is on that lane already: such a changer cannot move it
    tm.changers = [(tm.changers[0][0], one_way)]
    one = Locator(tm, p, seed=4, s=car.s, sigma=0.05, v=1.5)
    one.lane[:], one.asked = lane, True
    one._roll(np.full(one.n, 0.6))
    assert (one.lane == lane).all()


def test_a_car_silent_for_a_moment_rolls_on_instead_of_reading_as_stopped(world):
    """A braid bounce cuts the node for a quarter of a second while the car drives on. Until the silence is an "off"
    the car is told to go on, a human's at his pace: published as stopped, or as slowing down (live 2026-12-22: 0.7 m/s
    read, throttle 9, no braking for turn 1), a bot gives it throttle. Off, it is where it stops without power."""
    hub = hub_for(world)
    run(hub, world, T=6.0)
    car = hub.cars[0]
    t, s, v = car.imu_t, float(car.x[0]), float(car.x[1])
    assert v > 0.8
    hub.tick(t + 0.35)  # past imu_active_s: no sample, not yet "off"
    pos = car.position(t + 0.35)
    assert min(car.profile.v) - 0.1 < pos["v"] < max(car.profile.v) + 0.1 and not pos["off"]
    assert pos["heard"] == pytest.approx(t + 0.35 - 6.0, abs=0.011) and type(pos["heard"]) is float  # its place is a guess for that long: whoever reads it can tell
    assert 0.2 * v < hub.tm.wrap(car.x[0] - s) < 0.35 * max(car.profile.v)
    hub.tick(t + hub.p.off_silence_s - 0.05)
    assert float(car.P[0, 0]) > 0.6  # ... and less and less sure of it: 0.8 m, give or take, after 0.95 s
    hub.tick(t + hub.p.off_silence_s + 0.2)
    assert hub.tm.wrap(car.x[0] - s) < v * hub.p.boot_s + v * v / (2 * hub.p.coast_decel) + 0.1
    assert car.position(t + hub.p.off_silence_s + 0.2)["v"] == 0.0 and car.off(t + hub.p.off_silence_s + 0.2)


def test_a_car_that_tumbled_is_off_at_once_where_it_was_last_heard(world):
    """Told driving on for 1.1 s, a car that had tumbled out of its slot was 0.9 m from there after half a second, and one was run into (2026-12-26)."""
    def told(roll, **settings):
        hub = hub_for(world)
        hub.p.update(settings)
        run(hub, world, T=6.0)
        car, t = hub.cars[0], hub.cars[0].imu_t
        for k in range(20):
            hub.ingest(raw_sample(1, 600 + k, 6.0 + 0.01 * (k + 1), (0.3 * (-1) ** k, 0.0, 9.8), (roll, 0.0, 0.03), 6.0 + 0.01 * (k + 1), hub.p))
        t, s = car.imu_t, float(car.x[0])
        for k in range(1, 6):
            hub.tick(t + 0.1 * k)
        pos = car.position(t + 0.5)
        return pos["off"], pos.get("why"), hub.tm.wrap(pos["s"] * hub.tm.L - s)
    off, why, far = told(5.0)
    assert off and why == "crash" and abs(far) < 0.35
    assert not told(1.0)[0] and not told(5.0, tumble_s=1.1)[0]  # it may be a braid bounce; the setting


def test_a_sensor_that_starts_again_is_not_a_car_off_the_track(world):
    """An older node takes 1.00 to 1.08 s to start its silent sensor again: 42 of the 79 offs told on the evening of
    2026-12-22, replayed, were that, for an instant."""
    hub = hub_for(world)
    run(hub, world, T=6.0)
    car = hub.cars[0]
    hub.tick(car.imu_t + 1.08)
    assert not car.position(car.imu_t + 1.08)["off"] and car.position(car.imu_t + 1.2)["off"]


@pytest.mark.parametrize("stuck", [(-32768, -32768, -32768), (32767, 0, 8192)])
def test_a_stuck_accelerometer_is_a_silent_sensor_not_a_car_that_stands_or_flies(world, stuck):
    """2026-12-26, twice in the races while its gyro turned: three axes at -32768 for 44 s, the Porsche was told standing on the track, surely,
    and both bots waited for it, 43 s in all; one axis at 32767 for 6 s, it was told at 5 m/s all over the track."""
    def driven(then, **settings):  # `then`: what the accelerometer reads from the 6th second on (None: nothing is heard)
        hub = hub_for(world)
        hub.p.update(settings)
        hear = hub.ingest
        hub.ingest = lambda s: hear(s) if s.rx < 6 else then and hear(replace(s, a=then))
        run(hub, world, T=9.0, fixes=False)
        return hub.cars[0].position(9.0)
    assert driven(stuck) == driven(None) != driven(stuck, acc_stuck=0)  # (0: as it was)


def test_a_car_back_after_a_short_circuit_was_not_put_back_by_hand(world):
    """The CU cuts all the rails for 7 s: 12 times in the race of 2026-12-26 evening. 28 cars of 31 stood within a metre of where they rolled
    out, and each bot crept to its first turn all the same."""
    def back(cut_at, **settings):  # `cut_at`: when the CU cut them, after the car's last sample (None: it did not)
        hub = hub_for(world)
        hub.p.update(settings)
        run(hub, world, T=6.0)
        car = hub.cars[0]
        t, s, v = car.imu_t, float(car.x[0]), float(car.x[1])
        for k in range(1, 69):
            if cut_at is not None and k == round(10 * cut_at) + 1:
                hub.short_circuit(t + 0.1 * k)
            hub.tick(t + 0.1 * k)
        for k in range(20):
            hub.ingest(raw_sample(1, k, 1000 + 0.01 * k, (0.0, 0.0, 9.8), (0.0, 0.0, 0.03), t + 6.9 + 0.01 * k, hub.p))
        return car.loc, hub.tm.wrap(car.loc.mean_s - s) - v * v / (2 * hub.p.coast_decel)
    loc, off = back(0.0)
    assert not loc.turns_left and 0.7 < loc.near < 0.9 and abs(off) < 0.3  # most likely there, not surely
    for cut_at, settings in ((None, {}), (3.0, {}), (0.0, {"cut_stays": 0})):  # a crash, a car already off, as before
        assert back(cut_at, **settings)[0].turns_left == 1


def test_a_car_that_stood_as_the_rails_were_cut_may_have_been_carried_too(world):
    """One car in ten is found elsewhere after a short circuit. Told at once where it stood, with 0.7 to 0.98 (25 returns made up of real pieces of
    2026-12-26), a bot carried 6 m further drove off on that place until its first turn."""
    hub = hub_for(world)
    run(hub, world, T=6.0)
    car = hub.cars[0]
    t = car.imu_t
    for k in range(1, 121):  # it stands, its sensor dead quiet
        hub.ingest(raw_sample(1, 600 + k, t + 0.01 * k, (0.0, 0.0, 9.8), (0.0, 0.0, 0.03), t + 0.01 * k, hub.p))
    t = car.imu_t
    assert car.loc.mean_v == 0.0 and car.loc.near > 0.9
    jumps = car.loc.jumps
    hub.short_circuit(t + 0.1)
    for k in range(1, 69):
        hub.tick(t + 0.1 * k)
    for k in range(20):
        hub.ingest(raw_sample(1, k, 1000 + 0.01 * k, (0.0, 0.0, 9.8), (0.0, 0.0, 0.03), t + 6.9 + 0.01 * k, hub.p))
    assert 0.7 < car.loc.near < 0.9 and car.position(t + 7.1)["conf"] < 0.3  # most likely there, not surely
    assert car.loc.jumps > jumps  # ... and the lap that holds the 7 s of the cut teaches no pace (Car._sector)


def test_a_car_put_back_by_hand_is_not_sure_of_its_place_before_two_turns_or_the_line():
    """One turn and a straight look the same in several places: put back at the end of a U a bot took the straight after
    it for the start straight and accelerated into the next U (live 2026-12-22)."""
    tm, p = Map(), params()
    loc, car = Locator(tm, p, seed=4, s=0.0, sigma=0.05), Drive(tm)
    follow(loc, car, 6.0)
    assert loc.turns_left == 0
    loc.gap(5.0, rebooted=True)
    car.t, car.v = car.t + 5.0, 0.0
    left = [loc.turns_left]
    while loc.turns_left and car.t < 60:
        follow(loc, car, 0.1)
        left.append(loc.turns_left)
    assert left[0] == 2 and 1 in left and left[-1] == 0  # one turn, then another
    loc.gap(5.0, rebooted=True)
    loc.fix(0.0, loc.t, 0.05)
    assert loc.turns_left == 0  # the line says where it is


def test_a_car_that_starts_from_the_grid_crosses_the_line_with_its_real_speed(world):
    """Before its first crossing the locator was fed an acceleration of 0: at the line it read a third of the car's
    speed, and the bot met the first turn believing itself a metre before it (live 2026-12-22)."""
    hub, p, v, t, rng = hub_for(world), hub_for(world).p, 0.0, 0.0, np.random.default_rng(1)
    for i in range(200):
        a = 4.0 if i >= 120 else 0.0  # it stands 1.2 s, then accelerates for 0.8 s
        v, t = v + a * 0.01, t + 0.01
        nx, ny, nz = rng.normal(0, 1.0 if a else 0.02, 3)  # a car that moves shakes
        hub.ingest(raw_sample(1, i, t, (a + nx, ny, 9.81 + nz), (0, 0, 0), t, p))
    hub.crossing(0, 1, t + p.fix_delay_s)
    car = hub.cars[0]
    assert car.locked and car.x[1] > 0.6 * v  # (the accelerometer's filters are ~0.15 s late; 0.43 v without it)


def tm_kap(car):
    return car.tm.kap(car.lane, car.x[0])[0]


def test_the_speed_published_is_the_speed_now_not_the_filters(world):
    """The low-pass on the acceleration is 0.02 to 0.11 s late, more when the car shakes. The place was carried on to
    now, the speed was not: a bot read 1.8 m/s for 1.2 while it braked, late first and then too long (2026-12-22)."""
    hub = hub_for(world)
    p = hub.p
    p.acc_fc_max = p.acc_fc_min  # the filter of a car that shakes a lot: 0.11 s late
    run(hub, world, T=6.0)
    car, node = hub.cars[0], hub.nodes[1]
    t, yaw = car.imu_t + node.filters(p)["ax"].delay, float(car.x[1]) * tm_kap(car)
    v = car.position(t)["v"]
    for i in range(1, 13):  # it brakes at 5 m/s² for 0.12 s
        hub.ingest(raw_sample(1, 600 + i, t + i * 0.01, (-5.0, 0.0, 9.81), (0, 0, yaw), t + i * 0.01, p))
    assert v - car.position(t + 0.12)["v"] > 0.5  # 0.6 m/s, seen as it happens (0.38 when the filter's delay was left in)


def test_a_car_that_went_silent_says_why(world):
    """Out of its slot, standing on a dead spot or its power gone: a silence alone does not tell, its last half second
    does (live 2026-12-22: a stall taught the bot a corner's limit, and crashes read slow taught nothing)."""
    def last(roll, v, seed=3):
        hub = hub_for(world)
        run(hub, world, T=6.0, seed=seed)
        car, p = hub.cars[0], hub.p
        t = car.imu_t + hub.nodes[1].filters(p)["ax"].delay
        for i in range(1, 6):
            hub.ingest(raw_sample(1, 600 + i, t + i * 0.01, (0, 0, 9.81), (roll, 0, 0), t + i * 0.01, p))
        car._v_heard = v
        pos = car.position(t + p.off_silence_s + 0.2)
        assert pos["off"] and "why" not in car.position(t + 0.1)
        return pos["why"]

    assert last(4.0, 2.2) == "crash" and last(0.0, 0.2) == "stall" and last(0.9, 2.5) == "cut"


def test_a_towed_body_turns_late_and_on_a_tighter_circle():
    k = np.r_[np.zeros(100), np.full(400, 1 / 0.2475), np.zeros(300)]  # 2 m of an R1's inner slot, 5 mm samples
    yaw, side = towed(k, np.full(800, 0.005), 0.12)
    assert yaw[100] < 0.1 and yaw[100 + 24] == pytest.approx((1 - math.exp(-1)) / 0.2475, rel=0.06)  # 0.12 m later: 63 %
    assert yaw[480] == pytest.approx(1 / 0.2475, rel=1e-3)
    assert side[480] / yaw[480] ** 2 == pytest.approx(math.sqrt(0.2475 ** 2 - 0.12 ** 2), rel=1e-3)  # 0.216 m, as read
    assert 0 < yaw[520] < yaw[480] and side[520] == 0.0 and abs(yaw[700]) < 1e-3  # out of the curve it straightens
