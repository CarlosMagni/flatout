"""The pilots on a model of a real car (tools/closed_loop.py): what the virtual CU does not have, and what the
first sessions on a real track showed the bots could not cope with."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from racelab_bots.mpc import REAL_CAR, MPCProfile
from racelab.bots.profiles import Context, pos_sigma

from test_corners import GEO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import closed_loop as C  # noqa: E402


def pilot(real: bool = True, **kw) -> MPCProfile:
    p = MPCProfile(a_lat=10, cap=15, **kw)
    p.real_car(real)
    return p


def test_a_real_car_is_driven_without_stopping_crawling_or_leaving_the_track():
    """Its motor brakes hard on a lift (to a stop), drives at k u + c, coasts when the throttle is only eased, needs
    more than min_move to start, and its position drifts on the straights. With the virtual CU's first-order motor
    in its head the pilot lifted and stood, crawled into the corners and never used the straights."""
    new = C.run(GEO, pilot(), laps=14, seed=1)
    old = C.run(GEO, pilot(real=False), laps=14, seed=1)
    a, b = new.summary(), old.summary()
    print("measured motor:", a, "\nfirst-order motor:", b)
    assert a["stops_per_lap"] == 0 and a["stalls_per_lap"] == 0 and a["offs_per_lap"] <= 0.15
    # with the wrong motor in its head it brakes for its corners too late or too long (it used to stand and crawl, now
    # that standing costs it leaves the track)
    assert b["offs_per_lap"] > 0.5 or a["late_median_s"] < 0.95 * b["late_median_s"]
    assert max(new.laps[3:]) < 1.25 * a["late_median_s"]  # settled after three laps


def test_a_brake_level_changed_in_the_garage_is_noticed_within_a_few_lifts():
    """Not told (the settings unknown): the lift braking is re-estimated from each lift. Told: the model of that
    level is taken, or the one in hand scaled as a first guess; the old one is kept for when it comes back."""
    p = pilot()
    soft = {"b0": 1.3, "b1": 0.5}
    res = C.run(GEO, p, laps=16, seed=2, changes={6: (soft, None)})  # half the braking after lap 6, nobody says
    assert p._car["b0"] < 0.75 * REAL_CAR["b0"]  # it noticed
    late = sorted(res.laps[10:])
    assert max(res.laps[12:]) < 1.3 * late[len(late) // 2]  # and drives clean laps again
    q = pilot()
    ctx = lambda brake: Context(now=0.0, since_cross_s=None, laps=0, geometry=GEO, settings={"speed": 10, "brake": brake},  # noqa: E731
                                pos={"s": 0.3, "lane": 0, "v": 1.0, "off": False, "age_ms": 0})
    q.output(ctx(10))
    b10 = q._car["b0"]
    q._car["b0"] = b10 + 0.4  # learnt at this level
    q.output(ctx(2))
    assert q._car_key == "10/2" and q._car["b0"] < 0.85 * (b10 + 0.4)  # a softer brake: a first guess, scaled
    q.output(ctx(10))
    assert q._car_key == "10/10" and q._car["b0"] == pytest.approx(b10 + 0.4, abs=1e-3)  # back: what was learnt there
    doc = q.export_learned()
    assert set(doc["cars"]) >= {"10/10", "10/2"} and doc["car_key"] == "10/10"
    r = MPCProfile(a_lat=10)
    r.import_learned(doc)
    assert r._car is not None and r._car["b0"] == pytest.approx(b10 + 0.4, abs=1e-3)


def test_a_standing_car_does_not_teach_that_the_throttle_gives_no_speed():
    """Before it breaks away, and in the second between leaving the track and being told "off", a real car shows
    speed 0 under a driving throttle. Taken into the top-speed gain it halved it: more throttle everywhere, more offs."""
    p = pilot()
    at = lambda t, v: Context(now=t, since_cross_s=None, laps=0, geometry=GEO,  # noqa: E731
                              pos={"s": 0.3, "lane": 0, "v": v, "off": False, "age_ms": 0})
    p.output(at(0.0, 1.5))
    for k in range(1, 60):
        p._sent.append((0.05 * k - 0.02, 9.0))
        p._estimate(0.0, 0.05 * k, False)
    assert p.gain == pytest.approx(1.0)


def test_unsure_of_its_place_it_keeps_going_on_the_straight_and_brakes_where_the_corner_may_begin():
    """No stop on a long straight because the position is doubtful; closer to a corner a doubtful place brakes earlier
    than a sure one (POS_AHEAD 0.5: with 0, live 2026-12-22, a bot 0.8 m late in its head never braked for the U)."""
    def first(conf, back_m):
        p = pilot()
        p.output(Context(now=0.0, since_cross_s=None, laps=0, geometry=GEO, pos={"s": 0.0, "lane": 0, "v": 1.0, "off": False, "age_ms": 0}))
        n, L = len(p._near), p._geo["length"]
        i = next(k for k in range(n) if p._near[k] < 0 and p._near[(k + 1) % n] >= 0 and all(p._near[(k - d) % n] < 0 for d in range(40)))
        s = ((i / n - p._geo["finish"]) % 1.0 - back_m / L) % 1.0  # back_m before a corner, on its straight
        out = [p.output(Context(now=1.0 + 0.05 * k, since_cross_s=None, laps=0, geometry=GEO,
                                pos={"s": s, "lane": 0, "v": 2.6, "off": False, "age_ms": 0, "conf": conf})) for k in range(4)]
        return out
    assert pos_sigma(0.3) == pytest.approx(1.05) and pos_sigma(None) == 0.0
    far = first(0.5, 1.9)
    assert min(far) >= 5  # 1.9 m before the corner, hardly knowing where: it drives on, it does not stop
    sure, unsure = first(1.0, 0.75), first(0.5, 0.75)
    assert sum(unsure) < sum(sure)


def physics(p95: float, crash: float, passes: int = 600, offs: int = 26, scale_ok: bool = True) -> dict:
    """A garage car's "physics" section, as the IMU add-on writes it (the figures the pilot reads)."""
    return {"physics": {"addon": "imu", "data": {"schema": 1, "calibration": {"scale_ok": scale_ok}, "human": {
        "curve_passes": passes, "grip_held_ms2": {"value": 0.5 * p95, "p95": p95},
        "a_lat_before_off_ms2": {"value": crash, "n": offs}}}}}


# measured on the real cars 2026-12-21 (p95 of the grip held in the curve passes, median grip before an off, m/s²)
FERRARI, AUDI = physics(12.28, 13.28, 945, 26), physics(9.54, 7.12, 577, 29)


def test_a_car_seeded_with_its_own_measured_grip_stays_on_the_track():
    """The garage's measured physics of the car sets the pilot's grip prior (0.85 x the p95 of its curve passes: its
    accelerations are known to 15 %) and the ceiling of its learning (1.15 x the grip it leaves the track at, never under
    that p95). The Audi holds less than the Ferrari: on a model of it (the closed loop's car, grip scaled as measured)
    the seeded pilot starts under its limit instead of learning it by leaving the track."""
    def runs(sections) -> tuple[float, float]:
        out = []
        for seed in (1, 2, 3):  # (one seed alone said the opposite 2 to 3 times in 10, whatever the pilot)
            p = pilot()
            p.car_sections(sections)
            out.append(C.run(GEO, p, car=C.Car(grip=11.0 * 9.54 / 12.28), laps=12, seed=seed).summary())
        return sum(r["offs_per_lap"] for r in out) / 3, sum(r["late_median_s"] for r in out) / 3

    seeded = pilot()
    seeded.car_sections(AUDI)
    assert seeded._a == pytest.approx(0.85 * 9.54) and seeded._a * seeded._hi() ** 2 == pytest.approx(1.15 * 9.54, rel=1e-3)
    (offs, lap), (offs0, lap0) = runs(AUDI), runs({})
    print("Audi seeded:", offs, lap, "\nAudi with the default grip:", offs0, lap0)
    assert offs < offs0 / 3 and lap < 1.05 * lap0  # it stays on, no slower to speak of


def test_a_measurement_only_ever_makes_the_pilot_more_careful():
    """Known to 15 %, a measured grip over the settings' does not raise them: the Ferrari's (0.85 x 12.3 = 10.4 against
    the default 10) leaves its pilot exactly as it was (raised, it left the track 14 times in 200 closed-loop laps
    against once). An accelerometer whose scale is off (the accel at rest far from g), or too few passes: no seed."""
    p = pilot()
    p.car_sections(FERRARI)
    assert p._seed == (10.0, 1.2) and p._a == 10.0 and p._hi() == 1.2
    q = pilot()
    a, b = C.run(GEO, p, laps=3, seed=4), C.run(GEO, q, laps=3, seed=4)
    assert a.sent == b.sent
    for sections in ({}, physics(9.54, 7.12, scale_ok=False), physics(9.54, 7.12, passes=20), {"physics": {"data": {}}}):
        r = pilot()
        r.car_sections(sections)
        assert r._seed is None and r._a == 10


def test_the_laps_of_a_bot_do_not_become_the_grip_of_its_car():
    """The figures of the Audi, 2026-12-26 in the evening: its bots had passed 1577 corners at the pace their pilot allows, its
    drivers 1519. Nobody touched a setting, and the next start would have taken 6.7 m/s² instead of 8.4 for its grip."""
    audi = physics(9.85, 7.0, 1519, 97)
    audi["physics"]["data"]["bot"] = physics(7.85, 7.1, 1577, 59)["physics"]["data"]["human"]
    p, before = pilot(), pilot(grip_by_hand=False)
    p.car_sections(audi)
    before.car_sections(audi)
    assert p._a == pytest.approx(0.85 * 9.85, abs=1e-3) and before._a == pytest.approx(0.85 * 7.85, abs=1e-3)
    audi["physics"]["data"]["human"]["curve_passes"] = 20  # hardly driven by hand: the bots' is better than nothing
    p.car_sections(audi)
    assert p._a == pytest.approx(0.85 * 7.85, abs=1e-3)


def test_what_was_learnt_keeps_its_speeds_under_the_measured_prior():
    """The learnt corner factors are of the prior they were learnt under (saved with them): under the measured one
    they give the same speeds, except over the measured ceiling (the grip the car leaves the track at). A corner the
    bot has proven (sure, never crashed at) keeps its limit over it: the car's figure is an aggregate of every corner,
    weaker evidence than clean passes in this one."""
    p = pilot()
    p.output(Context(now=0.0, since_cross_s=None, laps=0, geometry=GEO, pos={"s": 0.3, "lane": 0, "v": 1.0, "off": False, "age_ms": 0}))
    p._set_f((0, 0), 1.0)
    p._set_f((0, 1), 1.2)
    p._set_f((1, 1), 1.2)
    p._conf[(1, 1)] = 0.97
    doc = p.export_learned()
    assert doc["a_lat"] == 10
    q = pilot()
    q.car_sections(AUDI)
    q.import_learned(doc)
    q.output(Context(now=0.0, since_cross_s=None, laps=0, geometry=GEO, pos={"s": 0.3, "lane": 0, "v": 1.0, "off": False, "age_ms": 0}))
    grip = lambda r, k: r._a * r._f[k] ** 2  # noqa: E731
    assert grip(q, (0, 0)) == pytest.approx(10.0, rel=1e-3)  # 10 m/s² learnt: the same, under a prior of 8.1
    assert grip(q, (0, 1)) == pytest.approx(1.15 * 9.54, rel=1e-3)  # 14.4 learnt: capped at the Audi's ceiling
    assert grip(q, (1, 1)) == pytest.approx(14.4, rel=1e-3)  # 14.4 learnt and proven: kept
    for _ in range(5):
        q._good((1, 1))  # ... and no higher than what it proved
        q._good((0, 1))
    assert grip(q, (1, 1)) == pytest.approx(14.4, rel=1e-3) and grip(q, (0, 1)) == pytest.approx(1.15 * 9.54, rel=1e-3)


def test_a_car_that_does_not_know_its_place_keeps_rolling_slowly():
    """Its lowest throttle that drives was computed as 0 ("moving(1, 5)"): a lost car was braked to a stop, kicked at
    10, braked again, and stalled on the switches (0.05 to 0.18 stalls a lap in the closed loop)."""
    p, sent = pilot(), []
    for k in range(60):
        v = 1.0 if k < 30 else 2.4  # slow enough, then too fast
        pos = {"s": 0.3, "v": v, "lane": 1, "conf": 0.1, "age_ms": 20, "off": False}
        sent.append(p.output(Context(now=1 + k * 0.05, since_cross_s=None, laps=1, pos=pos, geometry=GEO)))
    assert set(sent[:30]) == {5}
    assert 0 in sent[31:] and not any(a == b == 0 for a, b in zip(sent, sent[1:]))  # dabs of the brake, never a stop


def test_a_car_never_parks_before_a_corner_it_believes_too_slow_to_drive():
    """After offs its limit may come under the speed of the lowest throttle: standing before the corner was then the
    cheapest plan, lap after lap. The corner has to be driven anyway."""
    p = pilot()
    C.run(GEO, p, laps=2, lane=1, seed=1, fusion=C.Fusion(sigma0=0, grow=0, v_noise=0))
    n, fin, t, parked = len(p._near), p._geo["finish"], 1000.0, []
    for c, span in enumerate(p._spans):
        for d in (0.05, 0.1, 0.3, 0.5):  # standing this far before the corner
            for k in range(len(p._spans)):
                p._f[(1, k)], p._conf[(1, k)] = 0.5, 0.0
            p._prof, p._keep, p._mu, p._last_out, p._kick_t = [None, None], None, None, 0, None
            p._cc.clear()
            t += 5.0
            pos = {"s": ((span.start - round(d / p._geo["ds"])) / n - fin) % 1.0, "v": 0.0, "lane": 1, "conf": 0.95,
                   "age_ms": 0, "off": False}
            u = [p.output(Context(now=t + k * 0.05, since_cross_s=None, laps=3, pos=pos, geometry=GEO))
                 for k in range(4)]  # (before the 0.25 s after which a standing car is kicked whatever the plan says)
            if 0 in u[1:]:
                parked.append((c, d))
    assert not parked  # (10 of these 28 places without the cost of standing)


def test_a_changer_in_a_corner_is_not_asked_more_speed_than_the_corner_holds():
    """Live 2026-12-22: stalls on other switches had raised the speed asked over all of them to 1.3 m/s, about what T1 (a
    corner on a changer) holds. Every way through it cost, braking before it did not: the bot cut there and nearly stood."""
    p, lows = pilot(f_max=1.0), []
    p.output(Context(now=0.0, since_cross_s=None, laps=0, geometry=GEO, pos={"s": 0.3, "lane": 0, "v": 1.0, "off": False, "age_ms": 0}))
    geo = {**GEO, "changers": [p._spans[0].start / len(p._near)]}
    p = pilot(f_max=1.0)  # (its corners hold 1.4 to 2 m/s, whatever it learns)
    p._sw_more = 0.5  # five stalls elsewhere
    C.run(geo, p, laps=4, lane=0, seed=1, fusion=C.Fusion(sigma0=0, grow=0, v_noise=0),
          on_tick=lambda t, s, v, u, pos: lows.append(v) if t > 5 else None)
    assert min(lows) > 0.8


def test_a_car_told_to_stand_is_never_kicked():
    """The kick starts a car that should drive and does not. With "moving(1, 5)" = 0 it also kicked one whose order was
    0: held before a car that went off, where a marshal's hand may be."""
    p = pilot()
    p._breakaway = 8
    pos = {"s": 0.3, "v": 0.0, "lane": 1, "conf": 0.95, "age_ms": 0, "off": False}
    for k in range(40):  # 2 s
        ctx = Context(now=1 + k * 0.05, since_cross_s=None, laps=3, pos=pos, geometry=GEO)
        assert p._breakaway_kick(ctx, 0, 5) == 0
    assert p._breakaway_kick(ctx, 5, 5) >= 8  # told to drive: started at the throttle it needs


def test_a_bot_capped_under_the_breakaway_it_learnt_still_starts():
    """A breakaway of 12 learnt with a cap of 15, then a cap of 10: no throttle allowed could start the car in the
    planner's model, so standing was as good as any plan."""
    for cap, level in ((10, 1.0), (12, 0.9)):
        p = MPCProfile(a_lat=10, cap=cap, level=level)
        p.real_car(True)
        p._breakaway = 12
        r = C.run(GEO, p, laps=2, seed=1, max_s=60)
        assert len(r.laps) == 2, (cap, level)

