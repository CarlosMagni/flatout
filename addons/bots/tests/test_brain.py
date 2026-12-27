"""Race brain (profile kind "brain"): pilot + lane planner + pit planner + arbiter.

The behaviour tests run the BotManager on the virtual CU's physics, ticked at 20 Hz on the simulated
clock (lane requests reach the car one tick late); the failure paths go through the manager's
gates and guard, like test_corners.py."""

from __future__ import annotations

import sys
import types

import pytest

from racelab_bots import brain
from racelab_bots.brain import PILOTS, BrainProfile, Pilot, load_pilot, pilots_meta
from racelab.bots.manager import BotManager
from racelab.bots.profiles import PROFILE_LABELS, ConstantProfile, Context, profile_from_dict
from racelab.bots.profiles import PROFILES
from racelab.config import SafetyConfig
from racelab.events import LinkState

from tests.test_bots import Clock, FakeLink
from tests.test_sim import make_cu, make_sim

CHANGERS = (0.385, 0.60)  # the virtual track's (sim/track.py)
PIT_IN, PIT_OUT = 0.87, 0.97


class SimLink:
    """The manager's link, straight into the virtual CU's bot firmware (B commands). A lane request
    reaches the car `delay` ticks late, like the real link and Bluetooth."""

    def __init__(self, cu, delay=1):
        self.cu, self.delay = cu, delay
        self.queue: list[list[int]] = []
        self.estopped = False

    def set_bot(self, slot, value):
        if value is None:
            self.cu.botrelease(slot)
        else:
            self.cu.setbot(slot, value)

    def lane(self, slot):
        self.queue.append([self.delay, slot])

    def flush(self):
        for item in list(self.queue):
            item[0] -= 1
            if item[0] < 0:
                self.cu.botlane(item[1])
                self.queue.remove(item)

    def estop(self):
        self.estopped = True

    def clear_estop(self):
        self.estopped = False

    def resume_bots(self):
        pass


class Race:
    """A BotManager driving the virtual CU. The engine's cars[] / cu / session and the positions are
    built from the simulator's ground truth; slot 0 runs `profile`."""

    def __init__(self, profile, *, fuel_mode=True, pit_lane=True, laps_target=None, tank=15, fuel=15.0,
                 lane=None, publish=(0,), delay=1):
        self.sim = make_sim(fuel_mode=fuel_mode, pit_lane=pit_lane)
        self.link = SimLink(make_cu(self.sim), delay)
        self.bots = BotManager(self.link, SafetyConfig(deadman_ms=500, max_throttle=15), clock=lambda: self.sim.t)
        self.bots.on_link(LinkState("connected", "sim", bots_supported=True))
        self.bots.set_profile(0, profile)
        self.bots.take(0, "profile")
        self.car = self.sim.cars[0]
        self.car.tank, self.car.fuel = tank, fuel
        if lane is not None:
            self.car.lane = lane
        self.publish, self.laps_target, self.state = publish, laps_target, "running"
        self.stale = False
        self.geo = self.sim.track_geometry()
        self.laps, self.crossings, self.last_cross = 0, 0, None
        self.requests: list[dict] = []  # {t, s, pit, lap}
        self.flips: list[dict] = []  # lane changes: {t, s, to}
        self.visits: list[dict] = []  # pit visits: {lap, fuel_in, fuel_out, t_in, t_out}
        self.lap_ms: list[int] = []
        self.min_fuel = self.car.fuel

    @property
    def brain(self) -> dict:
        return self.bots.snapshot()[0]["brain"]

    def tick(self):
        snap = self.sim.snapshot()
        cars = [{"slot": c["slot"], "laps": self.laps if c["slot"] == 0 else 0,
                 "fuel": min(15, int(self.sim.cars[c["slot"]].fuel)), "pit": c["pit"]} for c in snap["cars"]]
        engine = {"session": {"state": self.state, "laps": self.laps_target, "remaining_s": None},
                  "cu": {"phase": 0, "fuel_mode": self.sim.cfg.fuel_mode, "pit_lane": self.sim.cfg.pit_lane},
                  "cars": cars}
        positions = {"source": "sim", "age_ms": 0, "stale": self.stale,
                     "cars": [{k: c[k] for k in ("slot", "s", "lane", "v", "off")}
                              for c in snap["cars"] if c["slot"] in self.publish]}
        asked = len(self.link.queue)
        self.bots.tick(engine, positions, self.geo)
        if len(self.link.queue) > asked:
            self.requests.append({"t": self.sim.t, "s": snap["cars"][0]["s"], "pit": self.car.in_pit,
                                  "lap": self.laps})
        self.link.flush()
        lane, pit = self.car.lane, self.car.in_pit
        self.sim.step(0.05)
        self.min_fuel = min(self.min_fuel, self.car.fuel)
        if self.car.lane != lane:
            self.flips.append({"t": self.sim.t, "s": self.sim.snapshot()["cars"][0]["s"], "to": self.car.lane})
        if self.car.in_pit and not pit:
            self.visits.append({"lap": self.laps, "fuel_in": self.car.fuel, "t_in": self.sim.t})
        elif pit and not self.car.in_pit:
            self.visits[-1].update(fuel_out=self.car.fuel, t_out=self.sim.t)
        if self.car.laps > self.crossings:  # the first crossing (from the grid) is the reference
            self.crossings = self.car.laps
            if self.last_cross is not None:
                self.laps += 1
                self.lap_ms.append(round((self.sim.t - self.last_cross) * 1000))
                self.bots.on_engine_event("lap", {"slot": 0, "lap": self.laps, "ms": self.lap_ms[-1],
                                                  "neutralized": False})
            self.last_cross = self.sim.t

    def run(self, until, max_s=900.0):
        while not until(self):
            assert self.sim.t < max_s, "the race did not get there"
            self.tick()
        return self


def brain_profile(lane=None, pit=None, **kw):
    return {"kind": "brain", "lane": lane or {}, "pit": pit or {"policy": "off"}, **kw}


def near_changer(s, tol=0.02):
    return any(abs(s - c) < tol for c in CHANGERS)


# ------------------------------------------------------------------ schema, registry


def test_profile_round_trip_and_validation():
    assert PROFILES["brain"] is BrainProfile and PROFILE_LABELS["brain"] == "Race brain"
    p = profile_from_dict(brain_profile({"policy": "alternate", "every": 2},
                                        {"policy": "auto", "reserve_laps": 3, "zone": [0.8, 0.95]},
                                        pilot_params={"cap": 7}))
    d = p.to_dict()
    assert d["kind"] == "brain" and d["pilot"] == "corners" and d["pilot_params"]["cap"] == 7
    assert d["lane"]["every"] == 2 and d["lane"]["d_max_m"] == 2.0 and d["pit"]["zone"] == [0.8, 0.95]
    assert profile_from_dict(d).to_dict() == d  # full round trip
    assert profile_from_dict({"kind": "brain"}).to_dict()["pit"]["policy"] == "auto"
    for bad in ({"pilot": "nope"}, {"pilot_params": {"nope": 1}}, {"pilot_params": {"cap": 99}},
                {"lane": {"policy": "random"}}, {"lane": {"every": 0}}, {"lane": {"every": 1.5}},
                {"lane": {"d_min_m": 2.0, "d_max_m": 1.0}}, {"lane": {"nope": 1}}, {"lane": []},
                {"pit": {"policy": "sometimes"}}, {"pit": {"reserve_laps": float("nan")}},
                {"pit": {"throttle": 0}}, {"pit": {"throttle": True}}, {"pit": {"zone": [0.9, 0.9]}},
                {"pit": {"zone": [0.9]}}, {"pit": {"lane": True}}, {"pit": {"lane": 2}}, {"nope": 1}):
        with pytest.raises(ValueError):
            profile_from_dict({"kind": "brain", **bad})


def test_pilot_registry_in_meta_and_a_new_pilot_plugs_in(monkeypatch):
    meta = {m["name"]: m for m in pilots_meta()}
    assert list(meta) == ["corners", "target", "mpc", "copy", "net", "table"] and meta["mpc"]["available"]  # numpy is a dependency
    assert meta["corners"]["available"] and meta["corners"]["label_key"] == "profile.corners.label"
    assert meta["corners"]["defaults"]["cap"] == 12 and {p["key"] for p in meta["corners"]["params"]} >= {"cap"}
    assert meta["target"]["defaults"]["target_ms"] == 6000 and meta["target"]["reason"] is None
    # the hook: one registry entry, nothing else to change
    monkeypatch.setitem(PILOTS, "steady", Pilot(ConstantProfile, "Steady", "pilot.steady.label",
                                                ({"key": "value", "label_key": "profile.throttle", "min": 0, "max": 15},)))
    p = profile_from_dict(brain_profile(pilot="steady", pilot_params={"value": 6, "ramp_s": 0}))
    assert p.output(brain_ctx()) == 6 and [m["name"] for m in pilots_meta()][-1] == "steady"
    # a pilot in its own module: the module exposes PILOT, the registry line loads it
    module = types.ModuleType("racelab_bots.pilot_fake")
    module.PILOT = Pilot(ConstantProfile, "Fake", "pilot.fake.label")
    monkeypatch.setitem(sys.modules, "racelab_bots.pilot_fake", module)
    assert load_pilot("pilot_fake") is module.PILOT
    # a pilot whose module cannot load is listed, not available, with the reason
    monkeypatch.setitem(PILOTS, "mpc", load_pilot("pilot_that_does_not_exist"))
    mpc = {m["name"]: m for m in pilots_meta()}["mpc"]
    assert mpc["available"] is False and "pilot_that_does_not_exist" in mpc["reason"]
    with pytest.raises(ValueError, match="unavailable"):
        profile_from_dict(brain_profile(pilot="mpc"))


# ------------------------------------------------------------------ lane planner on the sim


def test_alternate_changes_lane_at_the_next_changer_one_request_each():
    r = Race(brain_profile({"policy": "alternate"}), pit_lane=False).run(lambda r: r.laps >= 6)
    assert len(r.flips) >= 5 and all(near_changer(f["s"]) for f in r.flips)
    assert [f["to"] for f in r.flips[:4]] == [1, 0, 1, 0]  # one change per lap, back and forth
    assert len(r.requests) == len(r.flips)  # one request per lane change, none wasted
    for q, f in zip(r.requests, r.flips):  # each one between d_min and d_max before its changer
        assert q["t"] < f["t"] and 0.5 < (f["s"] - q["s"]) % 1.0 * 18 <= 2.1


def test_one_changer_on_the_map_still_gets_one_request_per_pass():
    """A map with a single changer (the brain does not know the second one): every pass gets its
    request, not only the first one."""
    r = Race(brain_profile({"policy": "alternate"}), pit_lane=False)
    r.geo = {**r.geo, "changers": [CHANGERS[0]]}
    r.run(lambda r: r.laps >= 5)
    assert len(r.requests) == len(r.flips) == 4 and all(abs(f["s"] - CHANGERS[0]) < 0.02 for f in r.flips)


def test_alternate_with_the_pit_lane_on_never_asks_before_the_pit_entry():
    r = Race(brain_profile({"policy": "alternate"})).run(lambda r: r.laps >= 6)
    assert not r.visits and len(r.flips) >= 5  # the pit entry never took a lane request
    assert all(not PIT_IN - 0.2 < q["s"] < PIT_IN for q in r.requests)


def test_a_bot_stops_behind_a_parked_car_in_its_lane():
    """The pilots' top-priority rule: a stopped car ahead within 1 m in our lane means a full stop (the lane
    change at the next changer is out of the request window by then), and the bot never touches it."""
    r = Race(brain_profile({"policy": "overtake"}), pit_lane=False, publish=(0, 3))
    r.sim.cars[3].lane, r.sim.cars[3].s = 0, r.sim.track.arc(0, 0.30)  # parked before the first changer
    r.run(lambda r: r.sim.t > 40)
    gap = r.sim.cars[3].s - r.car.s
    assert r.car.v < 0.05 and 0.2 < gap < 1.3 and not r.car.off
    assert r.car.laps <= 1  # it waits there (the first line crossing is the grid start) until the car leaves

def test_fastest_settles_on_the_shorter_lane():
    """Constant throttle (target pilot pinned at 8): only the lane length differs, lane 1 is ~4 % longer."""
    pinned = {"start": 8, "min_value": 8, "max_value": 8, "ramp_s": 0}
    for start in (0, 1):
        r = Race(brain_profile({"policy": "fastest"}, pilot="target", pilot_params=pinned),
                 pit_lane=False, lane=start).run(lambda r: r.laps >= 10)
        assert r.car.lane == 0 and len(r.flips) <= 2  # timed both lanes once, then stayed


# ------------------------------------------------------------------ overtake, synthetic positions


def positions(*cars, stale=False, age_ms=0):
    return {"source": "test", "age_ms": age_ms, "stale": stale,
            "cars": [{"slot": c[0], "s": c[1], "lane": c[2], "v": c[3], "off": False} for c in cars]}


def geo():
    return make_sim().track_geometry()


@pytest.fixture
def env():
    link, clock = FakeLink(), Clock()
    bots = BotManager(link, SafetyConfig(deadman_ms=500, max_throttle=15), clock=clock)
    bots.on_link(LinkState("connected", "sim", bots_supported=True))
    return bots, link, clock


def drive(bots, profile):
    """Slot 0 on `profile`; a brain's pilot starts without its ramp (the clock stands still here)."""
    if profile["kind"] == "brain":
        profile = {**profile, "pilot_params": {"ramp_s": 0, **profile.get("pilot_params", {})}}
    bots.set_profile(0, profile)
    bots.take(0, "profile")


def engine(state="running", fuel=15, pit=False, fuel_mode=True, pit_lane=True, laps=3):
    return {"session": {"state": state, "laps": None, "remaining_s": None},
            "cu": {"phase": 0, "fuel_mode": fuel_mode, "pit_lane": pit_lane},
            # the session's participants: bots ignore cars that are not (disabled drivers parked on the grid)
            "cars": [{"slot": 0, "laps": laps, "fuel": fuel, "pit": pit}]
                    + [{"slot": k, "laps": laps, "fuel": 15, "pit": False} for k in (1, 2, 3, 4, 5)]}


ME = (0, 0.30, 0, 3.0)  # 1.53 m before the first changer, in the request window at 3 m/s


def test_overtake_asks_behind_a_slower_car_only_when_the_other_lane_is_free(env):
    bots, link, _ = env
    drive(bots, brain_profile({"policy": "overtake"}))
    g = geo()
    bots.tick(engine(), positions(ME, (2, 0.33, 0, 1.0)), g)  # 0.54 m ahead, slower, same lane
    assert link.lanes == [0]
    b = bots.snapshot()[0]["brain"]
    assert b["intent_key"] == "brain.intent.overtake" and b["intent_args"] == {"slot": 2} and b["next"] == "lane"
    bots.tick(engine(), positions(ME, (2, 0.33, 0, 1.0)), g)
    assert link.lanes == [0]  # one request per changer
    # same, but a car alongside on the other lane: no request, and it says why
    drive(bots, brain_profile({"policy": "overtake"}))
    link.lanes.clear()
    bots.tick(engine(), positions(ME, (2, 0.33, 0, 1.0), (4, 0.305, 1, 3.0)), g)
    assert link.lanes == [] and bots.snapshot()[0]["brain"]["intent_args"]["why"] == "brain.why.occupied"
    # ... nor beside one whose lane is not known (told as 0: it may be the one we would go to)
    drive(bots, brain_profile({"policy": "overtake"}))
    feed = positions(ME, (2, 0.33, 0, 1.0), (4, 0.305, 0, 3.0))
    feed["cars"][-1]["lane_known"] = False
    bots.tick(engine(), feed, g)
    assert link.lanes == [] and bots.snapshot()[0]["brain"]["intent_args"]["why"] == "brain.why.occupied"
    # a car that is not slower, or too far, or in the other lane, is not a reason to change
    for other in ((2, 0.33, 0, 3.0), (2, 0.40, 0, 1.0), (2, 0.33, 1, 1.0)):
        drive(bots, brain_profile({"policy": "overtake"}))
        bots.tick(engine(), positions(ME, other), g)
        assert link.lanes == []


def test_a_changer_to_avoid_is_driven_straight_on_and_the_others_still_overtake():
    """Live 2026-12-27: the Audi crossed over at 12.07 m to pass a car, stopped on the piece with no current and stood there two minutes."""
    def changed(avoid):
        r = Race(brain_profile({"policy": "alternate", "avoid_m": avoid}), pit_lane=False)
        r.run(lambda r: r.laps >= 6)
        return r
    view, _ = BrainProfile(lane={"policy": "overtake"})._view(ctx := brain_ctx(geometry=make_sim().track_geometry(), pos={"s": 0.1, "lane": 0, "v": 1.0}))
    first, length = view["changers"][0], view["length"]
    left, _ = BrainProfile(lane={"policy": "overtake", "avoid_m": [first * length + 0.1]})._view(ctx)
    assert left["changers"] == view["changers"][1:] and len(left["moves"]) == len(left["changers"])
    none, _ = BrainProfile(lane={"policy": "overtake", "avoid_m": [c * length for c in view["changers"]]})._view(ctx)
    assert none["changers"] == []
    changed([c * length for c in view["changers"]])  # with none left it drives on, and never fails
    for bad in (3, ["a"], [-1], [None]):
        with pytest.raises(ValueError):
            BrainProfile(lane={"avoid_m": bad})
    assert "avoid_m" not in BrainProfile().to_dict()["lane"]  # an older RaceLab still reads the settings
    assert BrainProfile(lane={"avoid_m": [12.07]}).to_dict()["lane"]["avoid_m"] == [12.07]


def test_overtake_asks_when_held_back_at_the_speed_of_the_car_ahead(env):
    """Live 2026-12-22: 1.2 m behind the BMW and at its speed, the Audi never asked to pass it."""
    bots, link, _ = env
    for v, asked in ((ME[3], [0]), (ME[3] + 1, [])):  # at our speed; running away
        drive(bots, brain_profile({"policy": "overtake"}, pilot="mpc"))
        link.lanes.clear()
        bots.tick(engine(), positions(ME, (2, 0.367, 0, v)), geo())
        assert link.lanes == asked


def requests(env, *others, me=None, **own):
    """What the overtaking bot asks for in one tick, 1.5 m before a changer."""
    bots, link, _ = env
    drive(bots, brain_profile({"policy": "overtake"}, pilot="mpc"))
    link.lanes.clear()
    feed = positions(me or ME, *others)
    feed["cars"][0].update(own)
    bots.tick(engine(), feed, geo())
    return link.lanes[:]


def test_no_lane_change_from_a_lane_or_a_place_not_known(env):
    """Live 2026-12-22: 62 of 119 requests went out with the lane not known (told as 0), 35 with the place lost."""
    ahead = (2, 0.33, 0, 1.0)
    assert requests(env, ahead) == [0]
    assert requests(env, ahead, lane_known=False) == [] and requests(env, ahead, conf=0.25) == []


def test_overtake_needs_more_road_on_the_other_lane(env):
    v, m = ME[3], 1 / geo()["length_m"][0]
    held = (2, ME[1] + 1.0 * m, 0, v)
    assert requests(env, held, (3, ME[1] + 1.1 * m, 1, v)) == []  # a car on each lane: it changed at every changer
    assert requests(env, held, (3, ME[1] + 1.8 * m, 1, v)) == [0]


def test_a_bot_that_passes_does_not_go_back_behind_the_car_on_the_quicker_lane(env, monkeypatch):
    monkeypatch.setattr(BrainProfile, "_stretch_best", lambda self, ctx, view: 0)  # lane 0 is the quicker one here
    me, m = (0, ME[1], 1, ME[3]), 1 / geo()["length_m"][1]
    assert requests(env, me=me) == [0]
    for v in (ME[3], ME[3] + 1):  # it leaves every corner before us, so it is often quicker for a moment
        assert requests(env, (2, ME[1] + 1.2 * m, 0, v), me=me) == []


def test_no_lane_change_beside_a_car_whose_place_is_doubtful(env):
    ahead, m = (2, 0.33, 0, 1.0), 1 / geo()["length_m"][0]
    beside = positions(ME, ahead, (3, ME[1] - 0.7 * m, 1, ME[3]))["cars"][-1]
    for conf, asked in ((0.9, [0]), (0.25, [])):
        bots, link, _ = env
        drive(bots, brain_profile({"policy": "overtake"}, pilot="mpc"))
        link.lanes.clear()
        feed = positions(ME, ahead)
        feed["cars"].append({**beside, "conf": conf})
        bots.tick(engine(), feed, geo())
        assert link.lanes == asked


def test_a_car_that_nobody_can_place_is_not_overtaken(env):
    """2026-12-26: a fifth car without a sensor, told standing on the track at confidence 0, made both bots change lane at every lap."""
    bots, link, _ = env
    for conf, asked in ((0.3, [0]), (0.1, [])):
        drive(bots, brain_profile({"policy": "overtake"}, pilot="mpc"))
        link.lanes.clear()
        feed = positions(ME, (2, 0.33, 0, 0.0))
        feed["cars"][-1]["conf"] = conf
        bots.tick(engine(), feed, geo())
        assert link.lanes == asked


def test_one_request_per_changer_with_old_positions(env):
    """A connector feed 300 ms old: the window uses where the car is now, and the same changer is
    never asked for twice while the car closes in on it."""
    bots, link, _ = env
    drive(bots, brain_profile({"policy": "overtake"}))
    g = geo()
    for s in (0.24, 0.26, 0.28, 0.30, 0.32, 0.34):  # 2.6 m .. 0.8 m before the changer, as seen
        bots.tick(engine(), positions((0, s, 0, 3.0), (2, s + 0.03, 0, 1.0), age_ms=300), g)
    assert link.lanes == [0]


def test_requests_wait_for_the_window_before_the_changer(env):
    bots, link, _ = env
    drive(bots, brain_profile({"policy": "overtake"}))
    g = geo()
    for s, asked in ((0.20, False), (0.37, False), (0.30, True)):  # 3.3 m: too early; 0.27 m: too late
        bots.tick(engine(), positions((0, s, 0, 3.0), (2, s + 0.03, 0, 1.0)), g)
        assert bool(link.lanes) is asked


# ------------------------------------------------------------------ pit planner on the sim


def test_auto_pit_long_run_never_runs_dry():
    """Double consumption (tank word 0): about 11 laps a tank, 30 laps = 2 or 3 stops."""
    r = Race(brain_profile(pit={"policy": "auto"}), tank=0).run(lambda r: r.laps >= 30)
    assert len(r.visits) >= 2 and r.min_fuel > 0.5  # pitted in time, never empty
    for v in r.visits:
        assert v["fuel_in"] < 5 and v["fuel_out"] > 14.9  # low when it went in, full when it came out
    assert all(b["lap"] - a["lap"] >= 5 for a, b in zip(r.visits, r.visits[1:]))  # min_laps
    assert r.lap_ms[-1] < 1.3 * min(r.lap_ms)  # still lapping at pace after the stops
    assert not any(q["pit"] for q in r.requests)  # never a request from the pit lane
    assert r.brain["fuel_per_lap"] == pytest.approx(1.3, abs=0.25)


def test_auto_pit_skips_the_end_of_a_race_and_still_finishes():
    """The first stop would come at the 9th lap (as above): a 9-lap race (last lap) and a 10-lap race
    (enough fuel to finish) are run without stopping and without running dry; 12 laps need it."""
    for laps, stops in ((9, 0), (10, 0), (12, 1)):
        r = Race(brain_profile(pit={"policy": "auto"}), tank=0, laps_target=laps).run(lambda r: r.laps >= laps)
        assert len(r.visits) == stops and r.min_fuel > 0.3, laps


def test_auto_pit_rules_last_laps_and_min_laps():
    """Short of fuel either way (2 units, 3 per lap): the last lap and a recent stop still say no."""
    p = BrainProfile(pit={"policy": "auto", "reserve_laps": 2, "last_laps": 1, "min_laps": 5})
    p._per_lap, p._fuel = 3.0, 2
    at = lambda **kw: brain_ctx(laps=20, **kw)  # noqa: E731
    assert p._pit_due(at()) and p._pit_due(at(session_laps=32))  # no end in sight, 12 laps to go
    assert not p._pit_due(at(session_laps=21))  # the last lap: never, even if it cannot finish
    p._last_pit_lap = 16
    assert not p._pit_due(at())  # 4 laps after a stop: not again yet
    p._last_pit_lap = 15
    assert p._pit_due(at())  # 5 laps after
    p._per_lap, p._fuel, p._last_pit_lap = 1.0, 2, None
    assert not p._pit_due(at(session_laps=22)) and p._pit_due(at(session_laps=23))  # enough to finish, or not


def test_pit_now_stops_at_the_next_pit_entry_once():
    r = Race(brain_profile(pit={"policy": "now"}), fuel=9.0).run(lambda r: r.laps >= 4)
    assert len(r.visits) == 1 and r.visits[0]["lap"] == 0 and r.visits[0]["fuel_out"] > 14.9
    assert r.brain["next"] is None


def test_pit_request_button_is_timed_by_the_brain():
    r = Race(brain_profile(pit={"policy": "auto"}), fuel=12.0).run(lambda r: r.laps >= 1)
    assert not r.visits
    r.bots.brain_request(0, "pit")
    r.run(lambda r: r.visits and "t_out" in r.visits[-1])
    pit_ask = [q for q in r.requests if PIT_IN - 0.15 < q["s"] < PIT_IN]
    assert len(pit_ask) == 1 and r.visits[0]["fuel_out"] > 14.9
    r.run(lambda r: r.laps >= 4)
    assert len(r.visits) == 1  # a one-shot


def test_lane_request_button_changes_lane_once():
    r = Race(brain_profile(), pit_lane=False).run(lambda r: r.laps >= 1)
    r.bots.brain_request(0, "lane")
    r.run(lambda r: r.laps >= 4)
    assert len(r.flips) == 1 and near_changer(r.flips[0]["s"]) and len(r.requests) == 1


@pytest.mark.parametrize("side, flips", [(0, 0), (1, 1)])
def test_a_pit_entry_on_one_lane_wins_over_the_lane_planner(side, flips):
    """`pit.lane`: the car gets to the pit side and stays there, even when `alternate` wants the
    other lane at the last changer before the entry (one changer on the map: no second chance)."""
    r = Race(brain_profile({"policy": "alternate"}, {"policy": "auto", "lane": side}), fuel=12.0)
    r.geo = {**r.geo, "changers": [CHANGERS[0]]}
    r.run(lambda r: r.laps >= 1)  # on lane 0 at the line: alternate now wants lane 1
    r.bots.brain_request(0, "pit")
    before = len(r.flips)
    r.run(lambda r: r.visits or r.laps >= 3)
    assert r.visits and r.visits[0]["lap"] == 1  # the stop is on this lap, it does not slip
    assert len(r.flips) - before == flips and r.car.lane == side


@pytest.mark.parametrize("fuel_mode, pit_lane, why", [(False, True, "brain.why.fuel_mode"),
                                                       (True, False, "brain.why.pit_lane")])
def test_no_pit_without_the_cu_fuel_mode_and_pit_lane(fuel_mode, pit_lane, why):
    r = Race(brain_profile(pit={"policy": "now"}), fuel_mode=fuel_mode, pit_lane=pit_lane, fuel=9.0)
    r.run(lambda r: r.laps >= 2)
    assert not r.visits and r.brain["pit_why"] == why and r.brain["intent_args"]["why"] == why


def test_pit_zone_override_without_a_pit_on_the_map():
    r = Race(brain_profile(pit={"policy": "now", "zone": [PIT_IN, PIT_OUT]}), fuel=9.0)
    r.geo = {**r.geo, "pit": None}  # a connector that sends no pit zone (a camera)
    r.run(lambda r: r.laps >= 2)
    assert len(r.visits) == 1
    r = Race(brain_profile(pit={"policy": "now"}), fuel=9.0)
    r.geo = {**r.geo, "pit": None}
    r.run(lambda r: r.laps >= 2)
    assert not r.visits and r.brain["pit_why"] == "brain.why.pit_zone"


def test_a_car_put_back_on_the_track_with_the_pit_flag_still_up_races_on(env):
    """The CU lowers its pit flag at the pit exit only: a car lifted out of the pit lane by hand kept the pit throttle, and
    it and the cars on the track did not see each other."""
    bots, link, clock = env
    drive(bots, brain_profile(None, {"policy": "auto", "throttle": 4}, pilot="corners"))
    g, away = geo(), (PIT_OUT + 0.25) % 1.0

    def seen(n, s, *others):
        out = []
        for _ in range(n):
            clock.t += 0.05
            bots.tick(engine(pit=True), positions((0, s, 0, 1.0), *others), g)
            out.append(bots.slots[0].output)
        return out

    assert max(seen(40, (PIT_IN + 0.01) % 1.0)) <= 5  # in the pits: the pit throttle (4, or the least that moves)
    out = seen(80, away)
    assert max(out[:25]) <= 5 and max(out[35:]) > 5  # out of them for 1.5 s: it races
    assert seen(1, away, (2, away + 0.03, 0, 0.0)) == [0]  # ... and stops for a car standing on the track


# ------------------------------------------------------------------ without positions


def test_stale_positions_disable_lane_and_pit_moves_and_the_pilot_falls_back(env):
    bots, link, clock = env
    drive(bots, brain_profile({"policy": "alternate"}, {"policy": "now"},
                              pilot_params={"start": 8, "ramp_s": 0, "cap": 12}))
    g = geo()
    bots.tick(engine(), positions(ME), g)
    bots.on_engine_event("lap", {"slot": 0, "lap": 4, "ms": 6000})  # alternate: a change is due
    clock.t += 1.5  # past the corners pilot's hold on its last throttle
    for feed in (None, positions(ME, stale=True), positions(ME, age_ms=900), positions((3, 0.3, 0, 3.0))):
        for s in (0.30, 0.78):  # in the changer's window, then in the pit entry's
            for c in (feed or {}).get("cars", []):
                c["s"] = s
            bots.tick(engine(), feed, g)
            assert link.lanes == [] and link.sent[0] == 8  # the corners pilot falls back to its pace
            b = bots.snapshot()[0]["brain"]
            assert b["intent_args"]["why"] == "brain.why.positions" and b["next"] == "pit"
    bots.tick(engine(), positions((0, 0.30, 0, None)), g)  # positions without a speed: no timing either
    assert link.lanes == [] and bots.snapshot()[0]["brain"]["lane_why"] == "brain.why.speed"
    bots.tick(engine(), positions(ME), g)  # the positions are back: the planned change goes out
    assert link.lanes == [0] and bots.snapshot()[0]["drive"] == "map"


def test_without_a_map_in_metres_it_says_why(env):
    bots, link, _ = env
    drive(bots, brain_profile({"policy": "alternate"}))
    bots.tick(engine(), positions(ME), {**geo(), "length_m": None})
    assert bots.snapshot()[0]["brain"]["lane_why"] == "brain.why.length"
    bots.tick(engine(), positions(ME), {**geo(), "changers": []})
    assert bots.snapshot()[0]["brain"]["lane_why"] == "brain.why.changers"
    bots.tick(engine(), positions(ME), None)
    assert bots.snapshot()[0]["brain"]["lane_why"] == "brain.why.map" and link.lanes == []


def test_blind_in_the_pit_lane_stops_then_leaves(env):
    """No position inside the pit lane (a camera that does not see it): the CU's pit flag drives it."""
    bots, link, clock = env
    drive(bots, brain_profile(pit={"policy": "auto", "throttle": 6}, pilot_params={"start": 8, "ramp_s": 0}))
    bots.tick(engine(pit=True, fuel=3), None, geo())
    assert link.sent[0] == 6  # in the pit lane: capped
    clock.t += brain.PIT_BLIND_STOP_S
    for fuel in (3, 6, 15):
        bots.tick(engine(pit=True, fuel=fuel), None, geo())
        assert link.sent[0] == (0 if fuel < 15 else 6)  # stopped until the tank is full, then out
    bots.tick(engine(pit=False, fuel=15), None, geo())
    assert link.sent[0] == 8 and link.lanes == []


# ------------------------------------------------------------------ safety


def until_state(name):
    return {
        "lane planned": lambda r: r.brain["next"] == "lane",
        "pit planned": lambda r: r.brain["next"] == "pit",
        "pit lane": lambda r: r.brain["intent_key"] == "brain.intent.pit_lane" and not r.visits[-1].get("t_out")
        and r.car.stop_left == 0 and r.car.v > 0,
        "refuelling": lambda r: r.brain["intent_key"] == "brain.intent.refuel",
    }[name]


GATES = {
    "estop": lambda r: r.bots.estop(),
    "link": lambda r: r.bots.on_link(LinkState("lost", "sim")),
    "session": lambda r: setattr(r, "state", "paused"),
}


@pytest.mark.parametrize("gate", list(GATES))
@pytest.mark.parametrize("state", ["lane planned", "pit planned", "pit lane", "refuelling"])
def test_gates_force_zero_in_every_brain_state(state, gate):
    r = Race(brain_profile({"policy": "alternate"}, {"policy": "now"}), fuel=9.0)
    r.run(until_state(state))
    GATES[gate](r)
    asked = len(r.requests)
    for _ in range(10):
        r.tick()
        assert r.bots.slots[0].output == 0 and r.sim.bot_gas[0] == 0 and r.bots.slots[0].gate == gate
    assert len(r.requests) == asked  # and no lane request either
    if gate == "estop":  # cleared by hand: it drives again, out of the pits and on
        r.bots.clear_estop()
        r.run(lambda r: r.laps >= 3)
        assert r.car.fuel > 0.5 and not r.car.in_pit


def test_a_pilot_failure_stops_the_car(env, monkeypatch):
    bots, link, _ = env
    drive(bots, brain_profile(pilot_params={"start": 8, "ramp_s": 0}))
    bots.tick(engine(), positions(ME), geo())
    assert link.sent[0] > 0
    monkeypatch.setattr(type(bots.slots[0].profile._model), "output", lambda self, ctx: 1 / 0)
    bots.tick(engine(), positions(ME), geo())
    assert link.sent[0] == 0  # the manager's guard


def test_a_planner_failure_leaves_the_pilot_alone(env, monkeypatch):
    bots, link, _ = env
    drive(bots, brain_profile({"policy": "alternate"}, {"policy": "now", "throttle": 6},
                              pilot_params={"start": 8, "ramp_s": 0}))
    g = geo()
    bots.on_engine_event("lap", {"slot": 0, "lap": 4, "ms": 6000})
    monkeypatch.setattr(BrainProfile, "_arbiter", lambda self, ctx, value: 1 / 0)
    bots.tick(engine(), None, g)
    assert link.sent[0] == 8 and link.lanes == []  # the pilot drives, nothing else is asked for
    assert bots.snapshot()[0]["brain"]["intent_args"]["why"] == "brain.why.error"
    bots.tick(engine(pit=True, fuel=3), None, g)
    assert link.sent[0] == 6  # in the pit lane the pilot is still capped


# ------------------------------------------------------------------ reading


def test_snapshot_fields():
    r = Race(brain_profile({"policy": "alternate"}, {"policy": "auto"}), tank=0).run(lambda r: r.laps >= 3)
    b = r.brain
    assert set(b) >= {"intent_key", "intent_args", "lane_policy", "pit_policy", "next", "fuel_per_lap"}
    assert (b["lane_policy"], b["pit_policy"], b["pilot"]) == ("alternate", "auto", "corners")
    assert b["fuel_per_lap"] > 0 and r.bots.snapshot()[0]["drive"] == "map"
    c = b["confidence"]  # live, for the UI: the corner ahead, the position driven on, the boldness
    assert 0 <= c["corner"] <= 1 and c["position"] == 1.0 and 0 <= c["risk"] <= 1
    r.run(lambda r: r.brain["next"] == "lane")
    assert r.brain["intent_key"] == "brain.intent.alternate" and r.brain["intent_args"] == {"n": 1}
    r.run(lambda r: r.brain["next"] == "pit")
    assert r.brain["intent_key"] == "brain.intent.pit" and r.brain["intent_args"]["fuel"] <= 4
    r.bots.set_profile(1, {"kind": "constant"})
    assert r.bots.snapshot()[1]["brain"] is None  # another kind of profile


def test_brain_request_only_for_a_brain(env):
    bots, _, _ = env
    with pytest.raises(ValueError, match="race brain"):
        bots.brain_request(0, "pit")  # not a bot
    drive(bots, {"kind": "constant", "value": 5})
    with pytest.raises(ValueError, match="race brain"):
        bots.brain_request(0, "pit")
    drive(bots, brain_profile())
    with pytest.raises(ValueError):
        bots.brain_request(0, "nope")


def brain_ctx(**kw):
    from racelab.bots.profiles import Context

    return Context(**{"now": 1.0, "since_cross_s": None, "laps": 0, **kw})


# ------------------------------------------------------------------ live params (bot.params)

def test_live_params_risk_applies_in_place_and_keeps_the_learned_state():
    """The RL strategist changes the MPC's risk between two laps: no profile rebuild, no loss."""
    r = Race(brain_profile(pilot="mpc", pilot_params={"risk": 0.5}))
    r.run(lambda r: r.laps >= 1)
    prof = r.bots.slots[0].profile
    grip = dict(prof._model._f)
    assert r.bots.set_params(0, {"risk": 0.9}) == {"risk": 0.9}
    assert prof._model.risk == 0.9 and dict(prof._model._f) == grip
    assert prof.pilot_params["risk"] == 0.9
    for bad in ({"risk": 2}, {"risk": -1}, {"risk": True}, {"risk": "high"}, {"nope": 1}):
        with pytest.raises(ValueError):
            r.bots.set_params(0, bad)
    assert prof._model.risk == 0.9  # a refused update changes nothing


def test_live_params_are_refused_without_a_brain_or_a_risk():
    with pytest.raises(ValueError):
        Race(brain_profile()).bots.set_params(0, {"risk": 1.0})   # corners pilot: no live risk
    c = Race(brain_profile(pilot="mpc"))
    c.bots.take(0, "manual")
    with pytest.raises(ValueError):
        c.bots.set_params(0, {"risk": 1.0})                        # not a profile driver


@pytest.mark.parametrize("side, flips", [(0, 0), (1, 1)])
def test_the_track_map_tells_which_lane_the_pit_entry_is_taken_from(side, flips):
    """No `pit.lane` set: the map's `pit_lane_from` (an assembled plan) does the same job."""
    r = Race(brain_profile({"policy": "alternate"}, {"policy": "auto"}), fuel=12.0)
    r.geo = {**r.geo, "changers": [CHANGERS[0]], "pit_lane_from": side}
    r.run(lambda r: r.laps >= 1)
    r.bots.brain_request(0, "pit")
    before = len(r.flips)
    r.run(lambda r: r.visits or r.laps >= 3)
    assert r.visits and len(r.flips) - before == flips and r.car.lane == side


# ------------------------------------------------------------------ pit stop on a layout with a narrowing before the pit entry


def _narrowing_then_pit_layout():
    from racelab.assembler import build
    from racelab.sim.track import Track

    curve = {"piece": "curve-r1-60", "turn": "left"}
    items = ([{"piece": "cu-connecting-section"}, {"piece": "narrow-right"}, {"piece": "pit-entry"},
              {"piece": "pit-exit"}] + [curve] * 3 + [{"piece": "straight"}] * 7 + [curve] * 3)
    return Track(plan=build(items)["geometry"], grip=6.0)


def test_a_bot_that_wants_a_stop_reaches_the_pit_lane_through_the_narrowing():
    """The narrowing forces every car onto one lane and its exit goes straight unless armed; the pit entry
    is taken from the right lane: the brain arms at the exit, then asks for the pit (within 2 laps)."""
    r = Race(brain_profile({"policy": "keep"}, pit={"policy": "now"}), laps_target=4)
    track = _narrowing_then_pit_layout()
    r.sim.track = track
    for car in r.sim.cars:
        car.track = track
        car.s = track.lanes[car.lane].length - 0.2
    r.geo = r.sim.track_geometry()
    assert track.pit_from == 1 and track.moves == ["to_right"]
    r.run(lambda r: r.visits or r.laps >= 3)
    assert r.visits and r.visits[0]["lap"] <= 2  # a stop made, within 2 laps


def test_fastest_chooses_per_stretch_and_does_not_oscillate():
    from racelab_bots.brain import _stretch_lengths

    r = Race(brain_profile({"policy": "fastest"}), pit_lane=False, laps_target=8)
    track = _narrowing_then_pit_layout()
    r.sim.track = track
    for car in r.sim.cars:
        car.track = track
        car.s = track.lanes[car.lane].length - 0.2
    r.geo = geo = r.sim.track_geometry()
    # the stretches tile the lap: their per-lane lengths add up to the lanes' lengths
    stops = sorted({*geo["changers"], *(m["at"] for m in geo["merges"])})
    parts = [_stretch_lengths(geo, a, b, 0.0) for a, b in zip(stops, stops[1:] + [stops[0]])]
    assert abs(sum(p[0] for p in parts) - geo["length_m"][0]) < 0.05 and abs(sum(p[1] for p in parts) - geo["length_m"][1]) < 0.05
    r.run(lambda r: r.laps >= 7)
    assert len(r.flips) <= 2 * 7                      # at most one change per changer pass (one changer here)
    assert not r.car.off
    after = [f["t"] for f in r.flips][2:]
    gaps = [b - a for a, b in zip(after, after[1:])]
    assert not gaps or min(gaps) > 3.0                # no flip-flop: changes are a lap apart, not back to back


def test_pit_stops_off_means_never():
    """Not at an empty tank, not when asked by the button: "off" never wants the pit lane."""
    r = Race(brain_profile(pit={"policy": "off"}), tank=0, fuel=3.0)
    with pytest.raises(ValueError):
        r.bots.brain_request(0, "pit")
    r.run(lambda r: r.laps >= 6)
    assert not r.visits and not any(q["pit"] for q in r.requests)
    assert r.brain["intent_key"] != "brain.intent.pit" and r.brain["pit_policy"] == "off"


def test_a_pit_now_that_misses_the_entry_is_not_chased_at_every_lap():
    """The entry could not be taken (the request did not act): the one-shot is given up after two laps."""
    r = Race(brain_profile(pit={"policy": "auto"}), fuel=12.0).run(lambda r: r.laps >= 1)
    r.link.lane = lambda slot: None  # a link whose lane button does nothing
    r.bots.brain_request(0, "pit")
    r.run(lambda r: r.laps >= 2)
    assert r.brain["intent_key"] == "brain.intent.pit"
    r.run(lambda r: r.laps >= 5)
    assert r.brain["intent_key"] != "brain.intent.pit" and not r.visits


def test_laps_with_a_stop_do_not_inflate_the_fuel_per_lap():
    """The tank follows the throttle, not the distance: a lap spent standing (a crash, a wait behind a car) burns
    fuel for nothing. Counted in the fuel per lap it made `auto` want a stop at every lap with the tank half full."""
    from racelab.bots.profiles import Context
    p = brain.BrainProfile(pilot="target", pit={"policy": "auto"})
    at = lambda fuel, laps: Context(now=10.0 * laps, since_cross_s=0.0, laps=laps, fuel=fuel, fuel_mode=True, pit_lane=True)  # noqa: E731
    fuel = 15
    for lap in range(1, 9):
        slow = lap in (4, 6)  # two laps with a long stop: 3 units gone each
        fuel -= 3 if slow else (lap % 2)  # else half a unit a lap
        p.output(at(fuel, lap))
        p.on_lap(lap, 60000 if slow else 10000, False)
    assert p.status["fuel_per_lap"] == pytest.approx(0.5, abs=0.2)
    assert fuel == 5 and not p._pit_due(at(fuel, 8))  # a third of a tank at half a unit a lap: no stop wanted


def test_a_lane_that_ends_in_the_other_must_be_worth_the_crossing():
    """10 % shorter, but it ends in the other: the car crosses a rail there and goes silent every other time."""
    view = {"changers": [0.5], "s": 0.4, "length": 10.0, "forced": [(0.8, {1: 0})], "zone": None, "lane": 0, "single_file": [], "moves": ["both"]}
    ctx = types.SimpleNamespace(geometry={"finish": 0.0})
    real, brain._stretch_lengths = brain._stretch_lengths, lambda *a: [2.94, 2.63]
    try:
        for merge_s, here, best in ((0.0, 0, 1), (0.4, 0, 0), (0.4, 1, 0)):
            p = profile_from_dict(brain_profile({"policy": "fastest", "merge_s": merge_s}))
            assert p._stretch_best(ctx, {**view, "lane": here}) == best
            for lane, s in ((0, 1.62), (1, 1.50)):  # ... and once the clock knows both
                p._seg_times[(0.5, lane)] = [s, s]
            assert p._stretch_best(ctx, {**view, "lane": here}) == best
    finally:
        brain._stretch_lengths = real


def test_the_map_of_a_real_track_tells_the_lane_that_ends_too():
    """RaceLab gives a real track's bots a map with its merges and no switch_points: `merge_s` did nothing there."""
    import math

    from racelab.bots.profiles import Context
    from racelab.track import normalize_geometry
    n = 40
    drawn = {"points": [[math.cos(2 * math.pi * k / n), math.sin(2 * math.pi * k / n)] for k in range(n)], "length_m": [6.4, 6.2],
             "changers": [0.2], "merges": [{"at": 0.4, "from_lane": 1, "to_lane": 0}],
             "switch_points": [{"at": 0.4, "kind": "merge", "default": {"0": 0, "1": 0}}]}
    real, p = normalize_geometry(drawn), profile_from_dict(brain_profile({"policy": "fastest"}))
    assert "switch_points" not in real
    for geometry in (drawn, real):
        view, _ = p._view(Context(now=0.0, since_cross_s=None, laps=1, geometry=geometry, pos={"s": 0.1, "lane": 1, "v": 1.0}))
        assert view["forced"] == [(0.4, {1: 0})]


def test_a_slightly_shorter_lane_is_not_worth_a_change():
    """The shorter path is the inside of the corners: only one clearly shorter is worth a change, before the clock says."""
    from racelab_bots.brain import SHORTER_PCT

    p = profile_from_dict(brain_profile({"policy": "fastest"}))
    view = {"changers": [0.5], "s": 0.4, "length": 10.0, "forced": [], "zone": None, "lane": 0, "single_file": [], "moves": ["both"]}
    ctx = types.SimpleNamespace(geometry={"finish": 0.0})
    for shorter, best in ((SHORTER_PCT - 2, 0), (SHORTER_PCT + 2, 1)):
        real, brain._stretch_lengths = brain._stretch_lengths, lambda *a, x=shorter: [1 + x / 100, 1.0]
        try:
            assert p._stretch_best(ctx, view) == best
        finally:
            brain._stretch_lengths = real


def test_the_lane_button_stays_down_past_the_changer_and_not_into_the_next_switch_point():
    """Live 2026-12-22: let go where the car was told to pass the changer, up to 0.5 m before it did, 130 requests in 300 came too early."""
    g = geo()
    length, at = g["length_m"][0], CHANGERS[0]
    # its speed; where the pit entry follows; where the button is still down, and up again 0.2 m further
    for v, entry_m, down_m, lane, told_pits in ((1.0, None, 0.5, {}, True), (3.0, None, 0.5, {}, True), (1.0, 0.84, 0.25, {}, True), (3.0, 0.84, -0.05, {}, True), (3.0, 0.84, -0.05, {}, False), (1.0, None, -0.05, {"past_m": 0}, True)):
        pit = {"policy": "off"} if entry_m is None else {"policy": "auto", "zone": [(at + entry_m / length) % 1.0, 0.95]}
        p = profile_from_dict(brain_profile({"policy": "overtake", **lane}, pit, pilot_params={"ramp_s": 0}))

        def told(m, t):
            s = at + m / length
            p.output(Context(now=t, since_cross_s=None, laps=3, geometry=g, pit_lane=told_pits, fuel_mode=True, fuel=15,
                             pos={"s": s % 1.0, "lane": 0, "v": v, "off": False, "age_ms": 0},
                             others=[{"slot": 2, "s": (s + 0.6 / length) % 1.0, "lane": 0, "v": 0.5, "off": False}]))

        told(-1.5, 1.0)
        assert p.take_lane_request() and p.lane_held()
        told(down_m, 1.6)
        assert p.lane_held()
        told(down_m + 0.2, 1.7)
        assert not p.lane_held()
