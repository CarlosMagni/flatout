"""Bot learning: persistence per (layout, car), level, automatic risk, lane changers as corners,
the car's CU settings."""

from __future__ import annotations

import pytest

from racelab.bots.learned import LearnedStore
from racelab.bots.manager import BotManager
from racelab_bots.mpc import MPCProfile
from racelab.bots.profiles import Context, profile_from_dict
from racelab_bots.corners import CornersProfile
from racelab.config import SafetyConfig
from racelab.events import LinkState

from tests.test_bots import Clock, FakeLink, snap
from test_corners import FRESH, GEO, at_corner, laps_through, use_once


def learned_profile(**kw):
    p = CornersProfile(ramp_s=0, f_max=1.5, **kw)
    use_once(p)
    laps_through(p, 1, 9.0, 3)
    p.output(Context(now=9.0, since_cross_s=None, laps=0, pos=at_corner(p, 2, v=5.0, off=True), geometry=GEO))
    return p


# ------------------------------------------------------------------ persistence


def test_learned_corners_are_saved_and_reloaded_with_their_confidence_decayed(tmp_path):
    p = learned_profile()
    data = p.export_learned()
    store = LearnedStore(tmp_path)
    store.save("My Track", "Ferrari 512", data, now=1000.0)
    assert [f.name for f in tmp_path.iterdir()] == ["my_track__ferrari_512.json"]  # atomic: no .tmp left
    doc = store.load("My Track", "Ferrari 512")
    assert store.load("My Track", "Porsche") is None and store.load("Other", "Ferrari 512") is None
    q = CornersProfile(ramp_s=0, f_max=1.5)
    q.reset()
    q.import_learned(doc["profile"], saved=doc["saved"], now=doc["saved"] + 7 * 86400)  # a week later
    use_once(q)
    for key in p._f:
        assert q._f[key] == pytest.approx(p._f[key], abs=1e-3)  # limits kept
        assert q._conf[key] == pytest.approx(p._conf[key] / 2, abs=2e-3)  # confidence halved
    assert q._crash[(0, 2)] == pytest.approx(5.0) or q._crash[(0, 2)] == pytest.approx(p._crash[(0, 2)])
    assert q._ncrash[(0, 2)] == 1 and q._gdone


def test_one_night_decays_a_little_and_another_track_is_not_reused():
    p = learned_profile()
    data = p.export_learned()
    q = CornersProfile(ramp_s=0)
    q.import_learned(data, saved=0.0001 + 1, now=1 + 10 * 3600)
    use_once(q)
    assert q._conf[(0, 1)] == pytest.approx(p._conf[(0, 1)] * 0.5 ** (10 / 168), abs=2e-3)
    r = CornersProfile(ramp_s=0)
    r.import_learned({**data, "ncorners": data["ncorners"] + 1}, saved=1.0, now=2.0)
    use_once(r)
    assert not r._f


def test_the_motor_model_is_saved_too():
    p = MPCProfile(a_lat=10)
    p.reset()
    p.gain, p._lat, p._sxy, p._sxx = 1.2, 0.2, 3.0, 2.0
    data = p.export_learned()
    q = MPCProfile(a_lat=10)
    q.import_learned(data, saved=1.0, now=1.0)
    q.output(Context(now=1.0, since_cross_s=None, laps=0, pos=FRESH, geometry=GEO))
    assert q.gain == pytest.approx(1.2, abs=0.05) and q.latency_est == 0.2


@pytest.fixture
def env(tmp_path):
    link, clock = FakeLink(), Clock()
    bots = BotManager(link, SafetyConfig(), clock=clock)
    bots.store = LearnedStore(tmp_path)
    bots.layout = lambda: "Basement"
    bots.car_of = lambda slot: "Mini"
    bots.on_link(LinkState("connected", "sim", bots_supported=True))
    return bots, link, clock


def brain_profile(**pilot_params):
    return {"kind": "brain", "pilot": "corners", "pilot_params": {"f_max": 1.5, **pilot_params}}


def test_the_manager_saves_each_lap_reloads_on_take_and_forgets(env, tmp_path):
    bots, _, _ = env
    bots.set_profile(0, brain_profile())
    bots.take(0, "profile")
    model = bots.slots[0].profile._model
    use_once(model)
    laps_through(model, 1, 9.0, 3)
    bots.on_engine_event("lap", {"slot": 0, "lap": 1, "ms": 6000})
    assert len(list(tmp_path.glob("basement__mini.json"))) == 1
    assert bots.learned(0)["stored"]["profile"]["corners"][0]["c"] == 1
    bots.release(0)
    bots.set_profile(0, brain_profile())  # a fresh profile: nothing learned
    bots.take(0, "profile")  # same layout, same car: it comes back
    fresh = bots.slots[0].profile._model
    use_once(fresh)
    assert fresh._f[(0, 1)] > 1.0
    assert bots.forget(0) == {"removed": True}
    assert bots.learned(0)["stored"] is None and not bots.slots[0].profile._model._f
    bots.car_of = lambda slot: "Other car"  # another car has its own file
    assert bots.learned(0)["stored"] is None


RESETS = {"estop": lambda bots: bots.estop(),
          "new session": lambda bots: bots.on_engine_event("session", {"state": "grid"}),
          "link back": lambda bots: [bots.on_link(LinkState(x, "sim", bots_supported=True)) for x in ("lost", "connected")]}


@pytest.mark.parametrize("reset", RESETS.values(), ids=RESETS)
@pytest.mark.parametrize("why", ["crash", "stall"])
def test_what_threw_the_car_out_is_learnt_once_though_the_bots_are_reset_while_it_lies_there(env, why, reset):
    """2026-12-26: E-STOP 4 s after the BMW's crash in the first corner. Counted again, its limit went 1.11, 1.02, 0.84, and was saved."""
    bots, _, clock = env
    bots.set_profile(0, brain_profile())
    bots.take(0, "profile")
    model = bots.slots[0].profile._model
    use_once(model)
    laps_through(model, 2, 9.0, 3)
    where = at_corner(model, 1) if why == "crash" else {**FRESH, "s": (GEO["changers"][0] + 0.01 - model._geo["finish"]) % 1.0}

    def lies(off, ticks=1):
        for _ in range(ticks):
            clock.t += 0.05
            car = {**where, "slot": 0, "v": 0.0 if off else 2.0, "off": off, "why": why if off else None}
            bots.tick(snap(cars=[{"slot": 0, "laps": 3}]), {"age_ms": 0, "cars": [car]}, GEO)
        learnt = model.export_learned()
        return learnt["switch_more"], [(c["lane"], c["c"], c["f"], c["crash"], c["n"]) for c in learnt["corners"]]

    before = lies(False, 40)
    once = lies(True, 40)
    assert once != before
    reset(bots)
    assert lies(True, 40) == once
    lies(False, 40)  # put back and driving again: the next one counts
    assert lies(True) != once


def test_without_a_layout_name_nothing_is_stored(env, tmp_path):
    bots, _, _ = env
    bots.layout = lambda: ""
    bots.set_profile(0, brain_profile())
    bots.take(0, "profile")
    use_once(bots.slots[0].profile._model)
    bots.on_engine_event("lap", {"slot": 0, "lap": 1, "ms": 6000})
    assert not list(tmp_path.iterdir()) and bots.learned(0)["stored"] is None


# ------------------------------------------------------------------ level


def test_level_scales_the_target_speeds_and_is_validated():
    for bad in (0.4, 1.1, True, "x"):
        with pytest.raises(ValueError):
            CornersProfile(level=bad)
    pos = {**FRESH, "v": 0.5}
    full, half = CornersProfile(ramp_s=0), CornersProfile(ramp_s=0, level=0.5)
    ctx = Context(now=1.0, since_cross_s=None, laps=0, pos=pos, geometry=GEO)
    assert full.output(ctx) > half.output(ctx)  # slow car: the full-level bot asks for more throttle
    pos = {**FRESH, "v": 4.0, "s": 0.0}  # fast car: the low-level bot lifts
    ctx = Context(now=1.0, since_cross_s=None, laps=0, pos=pos, geometry=GEO)
    assert CornersProfile(ramp_s=0).output(ctx) > CornersProfile(ramp_s=0, level=0.5).output(ctx)


def test_a_weak_bot_gets_seeded_human_imperfections_a_strong_one_none():
    ctx = lambda slot: Context(now=1.0, since_cross_s=None, laps=0, pos=FRESH, geometry=GEO, slot=slot)  # noqa: E731
    delays = lambda p, slot: (p.output(ctx(slot)), p._react)[1]  # noqa: E731
    strong = CornersProfile(level=1.0)
    assert delays(strong, 0) == 0.0 and strong._bo == 0.0
    weak, twin, other = (CornersProfile(level=0.6) for _ in range(3))
    a, b, c = delays(weak, 0), delays(twin, 0), delays(other, 3)
    assert a > 0.1 and a == b and a != c  # slower reaction, same seed + slot = same bot
    assert 0 < abs(weak._bo) <= 0.08  # a few cm of braking point


def test_level_is_a_live_param_of_the_brain(env):
    bots, _, _ = env
    bots.set_profile(0, brain_profile())
    bots.take(0, "profile")
    assert bots.set_params(0, {"level": 0.7}) == {"level": 0.7}
    assert bots.slots[0].profile._model.level == 0.7
    with pytest.raises(ValueError):
        bots.set_params(0, {"level": 1.5})
    assert profile_from_dict({"kind": "brain", "pilot": "corners", "pilot_params": {"level": 0.8}}).pilot_params["level"] == 0.8


# ------------------------------------------------------------------ risk


def mpc_ctx(**kw):
    return Context(now=5.0, since_cross_s=None, laps=1, pos=FRESH, geometry=GEO, **kw)


def test_risk_is_automatic_by_default_and_a_number_overrides_it():
    assert MPCProfile().risk == "auto"
    p = MPCProfile(risk=0.9)
    p.output(mpc_ctx())
    assert p.risk_now == 0.9
    with pytest.raises(ValueError):
        MPCProfile(risk="bold")


def auto(p, **kw):
    p.output(mpc_ctx(**kw))
    return p.risk_now


def test_auto_risk_follows_confidence_and_the_race_situation():
    base = MPCProfile()
    unsure = auto(base)
    for c in range(len(base._spans)):
        base._conf[(0, c)] = 1.0
    sure = auto(base)
    assert sure > unsure  # confident corners: bolder
    close = auto(base, others=[{"slot": 1, "s": FRESH["s"] + 1.0 / 18, "lane": 0, "v": 2.0}])
    assert close > sure  # a car close ahead
    lead = auto(base, position=1, others=[{"slot": 1, "s": (FRESH["s"] + 0.5) % 1, "lane": 0, "v": 2.0}])
    assert lead < sure  # leading comfortably: calmer
    base._crash_t = 5.0
    assert auto(base) < sure - 0.1  # right after a crash of its own (a little, and not for long)
    base._crash_t = -100.0
    assert auto(base) == pytest.approx(sure)  # and it comes back


def test_brain_takes_auto_or_a_number_for_risk(env):
    bots, _, _ = env
    bots.set_profile(0, {"kind": "brain", "pilot": "mpc"})
    bots.take(0, "profile")
    assert bots.set_params(0, {"risk": 0.3}) == {"risk": 0.3}
    assert bots.set_params(0, {"risk": "auto"}) == {"risk": "auto"}
    with pytest.raises(ValueError):
        bots.set_params(0, {"risk": 2})


# ------------------------------------------------------------------ lane changers


def before_changer(p, k=0, back=0.5, v=4.0):
    """A car at top speed `back` m before changer `k`, tables built."""
    geo = p._geo
    ci = p._chg[k]
    i = int(ci - back / geo["ds"])
    return {"s": (i / geo["n"] - geo["finish"]) % 1.0, "lane": 0, "v": v, "off": False, "age_ms": 0}


def test_a_lane_change_at_full_straight_speed_is_slowed_down():
    plain, armed = CornersProfile(ramp_s=0), CornersProfile(ramp_s=0)
    use_once(plain)
    use_once(armed)
    pos = before_changer(armed)
    ctx = Context(now=1.0, since_cross_s=None, laps=0, pos=pos, geometry=GEO)
    armed.arm_lane()
    assert armed.output(ctx) < plain.output(ctx)
    assert armed._arm is not None  # and the changer is now watched


def test_the_planner_slows_for_the_changer_too():
    plain, armed = MPCProfile(ramp_s=0), MPCProfile(ramp_s=0)
    use_once(plain)
    use_once(armed)
    pos = before_changer(armed, back=1.5)
    at = lambda k: Context(now=1.0 + 0.05 * k, since_cross_s=None, laps=0, pos=pos, geometry=GEO)  # noqa: E731
    armed.arm_lane()  # over a few decisions: the throttle is squeezed on, not jumped to
    assert sum(armed.output(at(k)) for k in range(8)) < sum(plain.output(at(k)) for k in range(8))


def test_a_crash_at_a_changer_lowers_that_changers_limit_not_a_corners():
    p = CornersProfile(ramp_s=0)
    use_once(p)
    p.arm_lane()
    ci = p._chg[0]
    pos = {**before_changer(p, back=0.1), "v": 3.5}
    p.output(Context(now=1.0, since_cross_s=None, laps=0, pos=pos, geometry=GEO))
    geo = p._geo
    inside = {**pos, "off": True, "s": (ci / geo["n"] - geo["finish"]) % 1.0}
    p.output(Context(now=1.1, since_cross_s=None, laps=0, pos=inside, geometry=GEO))
    key = (0, -1)
    assert p._crash[key] == pytest.approx(3.5) and p._ncrash[key] == 1
    assert p._f[key] < 1.0 and p._f[key] * p._chg_ref <= 0.97 * 3.5 + 1e-9
    assert p._conf[key] < 0.2
    assert [k for k in p._f] == [key]  # no corner was blamed
    assert p._arm is None


def test_a_clean_lane_change_teaches_the_changer_and_the_manager_arms_the_pilot(env):
    bots, _, _ = env
    bots.set_profile(0, brain_profile())
    bots.take(0, "profile")
    model = bots.slots[0].profile._model
    bots.lane(0)
    assert model._arm_req is True
    use_once(model)
    pos = before_changer(model)
    model.output(Context(now=1.0, since_cross_s=None, laps=0, pos=pos, geometry=GEO))
    assert model._arm == 0
    geo = model._geo
    for t, back in enumerate((0.0, -0.5, -1.2, -2.0)):  # drives through at the limit, then out
        i = int(model._chg[0] - back / geo["ds"])
        v = model._chg_limit(0, 0) * 0.95
        model.output(Context(now=2.0 + t * 0.1, since_cross_s=None, laps=0, geometry=GEO,
                             pos={"s": (i / geo["n"] - geo["finish"]) % 1.0, "lane": 0, "v": v, "off": False, "age_ms": 0}))
    assert model._arm is None and model._f[(0, -1)] > 1.0


# ------------------------------------------------------------------ the car's CU settings


def test_cu_settings_scale_the_motor_priors_and_missing_ones_change_nothing():
    base = CornersProfile()
    for ctx_settings in (None, {}, {"speed": None}, {"speed": "x", "brake": 99}):
        base._set_sig = None
        base._settings(Context(now=0, since_cross_s=None, laps=0, settings=ctx_settings))
        assert (base._vm, base._tb) == (base.v_max, base.tau_brake)
    base._settings(Context(now=0, since_cross_s=None, laps=0, settings={"speed": 15, "brake": 15, "fuel": 3}))
    assert base._vm == pytest.approx(base.v_max * 1.15) and base._tb == pytest.approx(base.tau_brake * 0.75)
    base._settings(Context(now=0, since_cross_s=None, laps=0, settings={"speed": 0, "brake": 0}))
    assert base._vm < base.v_max and base._tb > base.tau_brake


def test_the_manager_passes_the_car_settings_to_the_pilot(env):
    bots, _, _ = env
    bots.set_profile(0, brain_profile())
    bots.take(0, "profile")
    cars = [{"slot": 0, "settings": {"speed": 15, "brake": 0, "fuel": 8}}]
    bots.tick(snap(cars=cars), positions={"cars": [{"slot": 0, "s": 0.05, "lane": 0, "v": 3.0}], "age_ms": 0}, geometry=GEO)
    assert bots.slots[0].profile._model._vm == pytest.approx(4.2 * 1.15)
