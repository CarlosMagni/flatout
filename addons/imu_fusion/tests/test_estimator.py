import numpy as np
import pytest

from imu_fusion.hub import Hub
from imu_fusion.params import Params

from .synth import World, errs, run

pytestmark = pytest.mark.filterwarnings("ignore")


def hub_for(world):
    p = Params()
    p.fix_jitter_s, p.fix_sigma_m = 0.003, 0.02  # the synthetic crossings carry exact times (the CU's are ~20 ms late and jittery)
    p.pf_accel_sigma = 0.5  # ... and the synthetic accelerometer is exact (a real one says little of the speed on a straight)
    p.min_move_throttle = 0.0  # ... its motor has no dead band (the simulator's moves at any throttle)
    h = Hub(p)
    assert h.set_map(world.meta) is None
    return h


@pytest.fixture(scope="module")
def world():
    return World()


@pytest.mark.parametrize("lane", [0, 1])
def test_imu_tracks_s_and_finds_the_lane(world, lane):
    hub = hub_for(world)
    rows = run(hub, world, lane=lane, T=40.0, request_at=None)
    p95, worst, rms = errs(rows)
    print(f"lane {lane}: s error p95 {p95:.3f} m, max {worst:.3f} m, rms {rms:.3f} m")
    assert p95 < 0.25 and worst < 0.45  # a driver who changes speed at random on the straights, where only the accelerometer speaks
    late = [r for r in rows if r[0] > 20.0]  # the radius vote needs some curves (each lasts half a second here)
    assert np.mean([r[3] == r[2] for r in late]) > 0.95
    assert hub.cars[0].lane_known


def test_gyro_bias_is_learnt_while_standing(world):
    hub = hub_for(world)
    from .synth import raw_sample
    p = hub.p
    for i in range(1000):  # 10 s still, gyro z reads +0.05 rad/s
        hub.ingest(raw_sample(1, i, i * 0.01, (0, 0, 9.80665), (0, 0, 0.05), i * 0.01, p))
    n = hub.nodes[1]
    assert n.still and n.bias[2] == pytest.approx(0.05, abs=0.005)


def test_speed_uncertainty_grows_per_second_not_per_step(world):
    """1 s predicted in 100 steps (an IMU at 100 Hz) or in 10 leaves the same uncertainty, accel_sigma^2 on v. The
    per-step form left it 10x too small at 100 Hz: a car metres off kept sigma_s ~ 1 cm and gated every correction."""
    from imu_fusion.ekf import Car
    hub = hub_for(world)
    P = []
    for n in (10, 100):
        car = Car(0, hub.tm, hub.p)
        car.P = np.zeros((3, 3))
        for k in range(n):
            car._predict(1.0 / n, (k + 1) / n)
        P.append(car.P)
    assert P[1][1, 1] == pytest.approx(hub.p.accel_sigma ** 2, rel=1e-6)
    assert P[1][0, 0] == pytest.approx(P[0][0, 0], rel=0.02) and P[1][1, 1] == pytest.approx(P[0][1, 1], rel=1e-6)


def test_a_crossing_puts_back_a_car_sure_of_a_wrong_s(world):
    """The crossing is the truth: a car metres off but sure of itself (sigma_s 1 cm) goes back to the line, not by its
    small Kalman share of the innovation (on real laps it stayed 10 m off after a crossing)."""
    hub = hub_for(world)
    hub.crossing(0, 1, 10.0)
    hub.tick(19.97)
    car = hub.cars[0]
    car.x[0], car.P = 0.5 * hub.tm.L, np.diag([0.01 ** 2, 0.1 ** 2, 0.01 ** 2])
    hub.crossing(0, 1, 20.0)  # captured at 19.97 (fix_delay_s): the car's own time
    assert abs(hub.tm.wrap(car.x[0])) < 0.01 and car.P[0, 0] ** 0.5 < 0.05


def test_off_on_impact_and_silence(world):
    hub = hub_for(world)
    run(hub, world, T=6.0)
    car = hub.cars[0]
    assert not car.off(hub.nodes[1].last_rx)
    assert car.off(car.imu_t + hub.p.off_silence_s + 0.1)  # no samples: no power
    assert car.off(car.imu_t + 5.0)  # ... for as long as it is silent (the rails feed the node)
    late = car.imu_t + hub.p.off_silence_s + hub.p.silent_forget_s
    assert car._silent_trust(car.imu_t + 0.5) == 1.0 and 0 < car._silent_trust(late - 1.0) < 0.2  # and trusted less and less
    assert car._silent_trust(late + 1.0) == 0.0  # by then it was picked up or moved: nobody waits behind it
    car.throttle = 0  # (a bot's car: told for as long as the session lasts)
    turns, car.loc.turns_left = car.loc.turns_left, 1  # its place was doubtful when it went off: a wreck all the same, told
    assert car.position(car.imu_t + 5.0)["conf"] == 0.25  # above what the others ask (0.2) as long as another (it was 2 s)
    car.loc.turns_left, car.throttle = turns, None
    from .synth import raw_sample
    t = hub.nodes[1].t_node + 0.01  # the next sample (imu_t is the filtered values' time: a little earlier)
    hub.ingest(raw_sample(1, 9999, t, (0, 0, 39.0), (0, 0, 0), t, hub.p))
    assert car.off_impact and not car.off(t)  # a jolt alone is no crash (5 in 6 are not, on real cars): the silence tells
    hub.p.impact_hold_s = 1.0  # ... unless asked for: off for that long
    assert car.off(t)
    t2 = t
    for i in range(int(hub.p.impact_hold_s / 0.01) + 10):  # the samples keep coming: a knock, not a deslot
        t2 += 0.01
        hub.ingest(raw_sample(1, 10000 + i, t2, (0, 0, 9.80665), (0, 0, 0), t2, hub.p))
    assert not car.off(t2)
    hub.crossing(0, 1, t + 1)  # back on the track: a fix clears it
    assert not car.off_impact


def test_no_imu_bot_from_crossings_and_the_motor_model(world):
    hub = hub_for(world)
    rows = run(hub, world, T=40.0, imu=lambda t: False, bot=True, tick=True)
    p95, worst, rms = errs(rows)
    print(f"bot, no IMU, motor model: s error p95 {p95:.3f} m, max {worst:.3f} m, rms {rms:.3f} m")
    assert worst < 0.15
    info = hub.cars[0].info(40.0)["inputs"]
    assert info["model"] == "motor" and not info["imu"] and info["gain"] == pytest.approx(1.1, abs=0.1)  # the lane is unknown: the gain also absorbs the lane length


def test_motor_gain_is_learnt(world):
    hub = hub_for(world)
    rows = run(hub, world, T=60.0, imu=lambda t: False, bot=True, tick=True, speed_setting=5)  # real motor: 74 %
    p95, worst, rms = errs(rows, after=20.0)
    print(f"bot, true gain 0.74: gain {hub.cars[0].motor.g:.2f}, s error p95 {p95:.3f} m, max {worst:.3f} m, rms {rms:.3f} m")
    assert hub.cars[0].motor.g == pytest.approx(0.74, abs=0.08)
    assert worst < 0.3


def test_human_profile_learnt_with_the_imu_carries_on_without_it(world):
    hub = hub_for(world)
    rows = run(hub, world, T=60.0, imu=lambda t: t < 30.0, by_position=True, tick=True)
    p95, worst, rms = errs(rows, after=40.0)  # the IMU stopped at 30 s
    print(f"human, IMU then none (profile): s error p95 {p95:.3f} m, max {worst:.3f} m, rms {rms:.3f} m")
    assert worst < 0.55
    assert hub.cars[0].info(60.0)["inputs"]["model"] == "profile" and not hub.cars[0].info(60.0)["inputs"]["imu"]


def test_human_without_imu_is_dropped_when_the_fixes_stop(world):
    hub = hub_for(world)
    run(hub, world, T=10.0, imu=lambda t: False, tick=True, by_position=True)
    assert hub.tick(10.0) and hub.cars[0].position(10.0)
    assert hub.cars[0].position(10.0 + 60.0) is None


def test_camera_fix_locks_a_car_and_takes_its_lane(world):
    hub = hub_for(world)
    hub.camera([{"slot": 2, "s": 0.25, "lane": 1, "v": 1.5}], 1.0)
    car = hub.cars[2]
    assert car.locked and car.x[0] / hub.tm.L == pytest.approx(0.25)
    assert car.lane == 1 and car.lane_known


def test_what_the_radio_loses_and_what_it_costs_the_position(world):
    """The figures behind the cars' part of docs/superpowers/specs/2026-12-20-radio-transport-design.md: a few
    samples lost here and there cost nothing; a bad spot (35 % lost) costs some centimetres (the EKF it was measured
    with lost the car: over twice the error), and nothing once each packet repeats the two samples before it (35 % of the
    packets lost = 4.3 % of the samples). A fade of 2 s (nothing to repeat) cannot be told from a car without power while
    it lasts: the car is held where it was last heard, then found again within 3 s of its samples coming back."""
    import random

    def p95(lost, by_position=True, gap=None):
        rng = random.Random(2)
        imu = (lambda t: not gap[0] < t <= gap[1]) if gap else (lambda t: rng.random() >= lost)
        return errs(run(hub_for(world), world, T=40.0, imu=imu, tick=True, by_position=by_position))[0]

    clean, few, bad, repeated = p95(0.0), p95(0.03), p95(0.35), p95(0.35 ** 3)
    print(f"s error p95: none lost {clean:.3f} m, 3 % {few:.3f}, 35 % {bad:.3f}, 35 % with 2 repeats {repeated:.3f}")
    assert few < clean + 0.02 and repeated < clean + 0.02 and clean + 0.03 < bad < clean + 0.15
    rows = run(hub_for(world), world, T=40.0, imu=lambda t: not 20.0 < t <= 22.0, tick=True, by_position=True)
    after = float(np.percentile([abs(r[1]) for r in rows if r[0] > 25.0], 95))
    print(f"s error p95 from 3 s after a 2 s fade: {after:.3f} m")
    assert after < clean + 0.05
