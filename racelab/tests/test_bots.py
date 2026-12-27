"""BotManager: safety gates (lights, session, E-STOP, dead-man, reconnection) and profiles."""

from __future__ import annotations

import pytest

from racelab.bots.manager import BotManager
from racelab.bots.profiles import ConstantProfile, Context, MapProfile, TargetLapProfile, default_profile, profile_from_dict
from racelab.config import SafetyConfig
from racelab.events import LinkState


class FakeLink:
    def __init__(self):
        self.sent: dict[int, int | None] = {}
        self.lanes: list[int] = []
        self.estopped = False
        self.resumed = 0

    def set_bot(self, slot, value):
        self.sent[slot] = value

    def lane(self, slot):
        self.lanes.append(slot)

    def estop(self):
        self.estopped = True

    def clear_estop(self):
        self.estopped = False

    def resume_bots(self):
        self.resumed += 1


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def snap(state="running", phase=0, cars=None):
    return {"session": {"state": state}, "cu": {"phase": phase}, "cars": cars or []}


@pytest.fixture
def env():
    link, clock = FakeLink(), Clock()
    bots = BotManager(link, SafetyConfig(deadman_ms=500, max_throttle=13), clock=clock)
    bots.on_link(LinkState("connected", "sim", bots_supported=True))
    return bots, link, clock


def test_manual_throttle_and_cap(env):
    bots, link, _ = env
    bots.take(0, "manual")
    bots.set_manual(0, 9)
    bots.tick(snap())
    assert link.sent[0] == 9
    bots.set_manual(0, 15)
    assert link.sent[0] == 13  # max_throttle ceiling
    with pytest.raises(ValueError):
        bots.set_manual(0, 16)
    bots.release(0)
    assert link.sent[0] is None


def test_lights_gate_everyone(env):
    bots, link, _ = env
    bots.take(1, "manual")
    bots.set_manual(1, 8)
    for phase in (1, 3, 6, 8):
        bots.tick(snap("starting", phase))
        assert link.sent[1] == 0 and bots.slots[1].gate == "lights"
    bots.tick(snap("running", 7))
    assert link.sent[1] == 8


def test_profile_only_runs_in_session(env):
    bots, link, clock = env
    bots.set_profile(2, {"kind": "constant", "value": 7, "ramp_s": 0})
    bots.take(2, "profile")
    bots.tick(snap("grid"))
    assert link.sent[2] == 0 and bots.slots[2].gate == "session"
    bots.tick(snap("running"))
    assert link.sent[2] == 7
    bots.tick(snap("running", cars=[{"slot": 2, "finished": True}]))
    assert link.sent[2] == 0 and bots.slots[2].gate == "finished"


def test_api_deadman_and_agent_loss(env):
    bots, link, clock = env
    bots.api_claim(3, "rl")
    with pytest.raises(ValueError):
        bots.api_claim(3, "other")
    bots.api_action(3, "rl", throttle=10)
    bots.tick(snap())
    assert link.sent[3] == 10
    clock.t += 0.6  # more than 500 ms without an action
    bots.tick(snap())
    assert link.sent[3] == 0 and bots.slots[3].gate == "deadman"
    bots.api_action(3, "rl", throttle=6)
    bots.tick(snap())
    assert link.sent[3] == 6
    with pytest.raises(ValueError):
        bots.api_action(3, "intruder", throttle=15)
    bots.agent_gone("rl")
    bots.tick(snap())
    assert link.sent[3] == 0 and bots.slots[3].driver == "api"


def test_api_free_drives_outside_session(env):
    bots, link, _ = env
    bots.api_claim(4, "bench", free=True)
    bots.api_action(4, "bench", throttle=5)
    bots.tick(snap("idle"))
    assert link.sent[4] == 5


def test_estop(env):
    bots, link, _ = env
    bots.take(0, "manual")
    bots.set_manual(0, 9)
    bots.estop()
    assert link.estopped
    bots.tick(snap())
    assert link.sent[0] == 0 and bots.slots[0].manual == 0
    bots.clear_estop()
    bots.tick(snap())
    assert link.sent[0] == 0  # no automatic throttle resume
    bots.set_manual(0, 4)
    assert link.sent[0] == 4


def test_reconnect_resets_throttle_before_resume(env):
    bots, link, _ = env
    bots.take(0, "manual")
    bots.set_manual(0, 9)
    bots.tick(snap())
    bots.on_link(LinkState("lost", "sim"))
    bots.tick(snap())
    assert link.sent[0] == 0 and bots.slots[0].gate == "link"
    bots.on_link(LinkState("connected", "sim", bots_supported=True))
    bots.tick(snap())
    assert link.resumed == 1
    assert bots.slots[0].manual == 0 and link.sent[0] == 0


def test_classic_mode_refuses_bots(env):
    bots, _, _ = env
    bots.enabled = False
    with pytest.raises(ValueError):
        bots.take(0, "manual")


def test_stock_firmware_refuses_bots(env):
    bots, _, _ = env
    bots.on_link(LinkState("connected", "sim", bots_supported=False))
    with pytest.raises(ValueError):
        bots.take(0, "manual")


def test_target_lap_profile_converges():
    p = TargetLapProfile(target_ms=6000, start=8, ramp_s=0)
    ctx = Context(now=0, since_cross_s=1.0, laps=0)
    p.output(ctx)
    p.on_lap(1, 7000, False)  # too slow -> more throttle
    assert p.output(ctx) == 9
    p.on_lap(2, 5000, False)  # too fast -> less
    assert p.output(ctx) == 8
    p.on_lap(3, 9000, True)  # neutralized lap: ignored
    assert p.output(ctx) == 8


def test_target_lap_profile_learns_a_ceiling():
    """Unreachable target: the bot does not run away, it learns the throttle the track can take."""
    p = TargetLapProfile(target_ms=4000, start=10, ramp_s=0, max_step=1.0, recover_laps=3)
    ctx = Context(now=0, since_cross_s=1.0, laps=0)
    p.output(ctx)
    p.on_lap(1, 6500, False)  # clean but slow: +1
    assert p.output(ctx) == 11
    p.on_lap(2, 9200, False)  # crash (> 1.25 × 6.5 s): ceiling 10
    assert p.output(ctx) == 10
    for lap in range(3, 5):
        p.on_lap(lap, 6600, False)  # too slow, but capped
        assert p.output(ctx) == 10
    p.on_lap(5, 6600, False)  # 3 clean laps: the ceiling goes back up by half a notch (10.5)
    assert p.output(ctx) == 11  # the bot tries the next notch up
    p.on_lap(6, 9000, False)  # new crash: ceiling 9.5
    assert p.output(ctx) == 10


def test_map_profile_follows_lap_fraction():
    p = MapProfile(points=[[0, 12], [0.5, 5]], ref_lap_ms=6000, ramp_s=0)
    assert p.output(Context(now=0, since_cross_s=1.0, laps=1)) == 12
    assert p.output(Context(now=0, since_cross_s=4.0, laps=1)) == 5
    assert p.output(Context(now=0, since_cross_s=9.0, laps=1)) == 5  # > 1.3 laps: cautious


def test_profile_lane_every_and_ramp(env):
    bots, link, clock = env
    bots.set_profile(5, {"kind": "constant", "value": 10, "ramp_s": 1.0, "lane_every": 2})
    bots.take(5, "profile")
    bots.tick(snap())
    assert link.sent[5] == 5  # start of the ramp: the lowest throttle that moves a car, never 1-4
    clock.t += 0.5
    bots.tick(snap())
    assert link.sent[5] == 8
    clock.t += 1
    bots.tick(snap())
    assert link.sent[5] == 10
    bots.on_engine_event("lap", {"slot": 5, "lap": 2, "ms": 6000})
    bots.tick(snap())
    assert link.lanes == [5]


def test_profile_from_dict_validation():
    with pytest.raises(ValueError):
        profile_from_dict({"kind": "nope"})
    with pytest.raises(ValueError):
        profile_from_dict({"kind": "constant", "values": 3})
    assert profile_from_dict({"kind": "rival", "rival_slot": 2}).to_dict()["rival_slot"] == 2


def test_estop_drops_api_claims(env):
    bots, link, _ = env
    bots.api_claim(2, "rl")
    bots.api_action(2, "rl", throttle=8)
    bots.estop()
    bots.clear_estop()
    with pytest.raises(ValueError):
        bots.api_action(2, "rl", throttle=8)  # must claim again with bot.claim
    bots.api_claim(2, "rl")
    bots.api_action(2, "rl", throttle=8)
    bots.tick(snap())
    assert link.sent[2] == 8


def test_empty_tank_laps_do_not_teach_profiles(env):
    bots, link, clock = env
    bots.set_profile(0, {"kind": "target", "target_ms": 6000, "start": 8, "ramp_s": 0})
    bots.take(0, "profile")
    empty = snap(cars=[{"slot": 0, "fuel": 0}])
    empty["cu"]["fuel_mode"] = True
    bots.tick(empty)
    bots.on_engine_event("lap", {"slot": 0, "lap": 1, "ms": 18000})
    bots.tick(empty)
    assert link.sent[0] == 8  # no runaway on an empty-tank lap
    assert bots.snapshot()[0]["fuel_empty"] is True


def test_the_profiles_see_every_position_field_and_never_a_car_on_the_other_road(env):
    bots, _link, clock = env
    bots.set_profile(0, {"kind": "constant"})
    bots.take(0, "profile")
    seen = []
    slot = next(s for s in bots.slots if s.slot == 0)
    slot.profile.output = lambda ctx: seen.append(ctx) or 0
    cars = [{"slot": 0, "pit": False}, {"slot": 1, "pit": True}, {"slot": 2, "pit": False}]
    pos = {"source": "sim", "age_ms": 0, "stale": False,
           "cars": [{"slot": k, "s": 0.1 * k, "lane": 1, "v": 0.0, "off": k == 2, "blocks": [0], "hit": 1, "conf": 0.9}
                    for k in range(3)]}
    bots.tick(snap(cars=cars), pos)
    ctx = seen[-1]
    assert [o["slot"] for o in ctx.others] == [2]  # the car refuelling in the pit lane is not on our road
    assert ctx.others[0]["blocks"] == [0] and ctx.pos["hit"] == 1 and ctx.pos["conf"] == 0.9
    cars[0]["pit"] = True  # now we are in the pit lane: only the cars in it count
    bots.tick(snap(cars=cars), pos)
    assert [o["slot"] for o in seen[-1].others] == [1]


def seen_by_a_bot(env):
    """A bot on slot 0 and what it is given of the car of slot 1: told(...) -> the car as the bot sees it."""
    bots, _link, clock = env
    bots.set_profile(0, {"kind": "constant"})
    bots.take(0, "profile")
    seen = []
    bots.slots[0].profile.output = lambda ctx: seen.append(ctx) or 0

    def told(phase=0, since=None, **car):
        clock.t += 0.05
        cars = [{"slot": 0, "laps": 3}, {"slot": 1, "laps": 3, "since_cross_ms": since}]
        bots.tick(snap(cars=cars, phase=phase), {"source": "imu", "age_ms": 0, "stale": False, "cars": [
            {"slot": 0, "s": 0.1, "lane": 0, "v": 1.0, "off": False, "conf": 0.9},
            {"slot": 1, "lane": 0, "lane_known": True, "v": 0.0, "off": False, "conf": 0.9, **car}]}, {"points": [[0, 0]], "length_m": 20.0})
        return next((o for o in seen[-1].others if o["slot"] == 1), None)

    def crash(conf=0.9, **kw):
        for i in range(40):  # driving, then heard for the last time at s = 0.30, lane 1
            told(s=0.20 + i * 0.1 / 39, v=1.0, lane=1, conf=conf)
        for i in range(22):  # silent: its motor takes it on
            told(s=0.30 + i * 0.004, v=1.5, conf=max(0.1, conf - 0.03 * i), **kw)
        return told(s=0.36, off=True, why="crash", conf=min(conf, 0.33), **kw)

    return bots, told, crash


def test_a_car_that_went_off_lies_where_it_was_last_heard_until_it_is_heard_again(env):
    """Live 2026-12-26: told driving on for 1.1 s, then off up to 2 m from where it lay, less and less sure: the bots drove into it."""
    bots, told, crash = seen_by_a_bot(env)
    crash()
    for i in range(230):  # 11.5 s, the flag in between
        if i == 200:
            bots.on_engine_event("session", {"state": "finishing"})
        o = told(s=0.36, off=True, why="crash", conf=max(0.0, 0.33 - i * 0.002))
        assert (o["s"], o["lane"], o["off"]) == (pytest.approx(0.30, abs=0.003), 1, True) and o["conf"] >= 0.3 and not o["doubt"]
    for _ in range(40):
        o = told(s=0.36, off=True, why="crash", conf=0.0)
    assert o["doubt"] and o["conf"] == 0.0 and o["s"] == pytest.approx(0.30, abs=0.003)  # after 12 s nobody waits any more, but it may still lie there
    for _ in range(300):
        o = told(s=0.36, off=True, why="crash", conf=0.0)
    assert o["s"] == 0.36 and not o.get("doubt")  # taken away for good
    told(s=0.2, v=1.0)
    assert crash(conf=0.1)["s"] == 0.36  # nobody knew where it was
    told(s=0.2, v=1.0)
    o = crash(conf=0.4)
    assert o["doubt"] and o["conf"] == 0.0 and o["s"] == pytest.approx(0.30, abs=0.003)  # nobody was sure of where it was: to be passed slowly
    told(s=0.2, v=1.0)
    crash()
    bots.on_engine_event("session", {"state": "paused"})
    assert told(s=0.36, off=True, why="crash", conf=0.3)["s"] == 0.36  # hands were at every car
    # off, no reason told, and it moves: the CU saw it at the line, it drives with a silent sensor
    told(s=0.4, v=2.0)
    assert told(s=0.5, v=2.0, off=True, conf=0.7)["off"] is False and told(s=0.5, v=0.0, off=True, conf=0.7)["off"] is True
    told(s=0.2, v=1.0)
    bots._safety.wreck_s = 0  # as before
    assert crash()["s"] == 0.36 and told(s=0.5, v=2.0, off=True, conf=0.7)["off"] is True


def test_a_place_that_says_how_long_ago_the_car_was_heard_leaves_nothing_to_guess(env):
    """Told off 0.4 s after its last sample, it lies where it was 0.4 s ago, not 1.1: 1.4 m further, at 2 m/s."""
    _bots, told, _crash = seen_by_a_bot(env)
    for i in range(41):
        told(s=0.10 + 0.005 * i, v=2.0, heard=0.0)
    for i in range(1, 8):
        told(s=0.30 + 0.005 * i, v=2.0, heard=0.05 * i)
    assert told(s=0.34, off=True, why="crash", heard=0.4)["s"] == pytest.approx(0.30, abs=0.006)  # (to a tick)


def test_the_hand_that_puts_a_car_back_has_a_moment(env):
    """The bot that waited for the wreck was let go by its first sample: told metres away, unsure, the car still stood there 0.6 s (2026-12-26, 47 put back)."""
    _bots, told, crash = seen_by_a_bot(env)
    away = dict(s=0.55, conf=0.0)
    crash()
    held = [told(**away) for _ in range(28)]  # 1.4 s: heard again, and told anywhere
    assert all(o["off"] and o["s"] == pytest.approx(0.30, abs=0.003) for o in held)
    for _ in range(4):
        o = told(**away)
    assert not o["off"] and o["s"] == 0.55 and o["doubt"]  # after 1.5 s: as it is told
    crash()
    told(**away)
    assert not told(**{**away, "v": 1.0})["off"]  # it drives off: nobody waits
    crash()
    told(**away)
    assert told(s=0.31, conf=0.5)["s"] == 0.31  # surely told again
    crash()
    told(**away)
    assert not told(**away, since=300)["off"]  # the CU saw it cross the line


def test_a_cut_of_the_rails_is_no_crash(env):
    """Every car falls silent at once and is told off 1.1 s later, the CU says why 3 s later: remembered as wrecks, the bots stood for them once the power was back."""
    _bots, told, crash = seen_by_a_bot(env)
    crash()
    for _ in range(40):
        told(s=0.36, off=True, why="cut", conf=0.3)
    for _ in range(80):
        told(s=0.36, off=True, why="cut", conf=0.2, phase=10)
    assert told(s=0.36, off=True, why="cut", conf=0.1)["s"] == 0.36  # as it is told
    told(s=0.2, v=1.0)
    crash()
    for _ in range(80):  # one that had crashed 4 s before still lies there
        told(s=0.36, off=True, why="crash", conf=0.3)
    for _ in range(80):
        told(s=0.36, off=True, why="crash", conf=0.2, phase=10)
    assert told(s=0.36, off=True, why="crash", conf=0.1)["s"] == pytest.approx(0.30, abs=0.003)


def test_a_car_that_stands_is_doubted_only_if_it_was_believed(env):
    _bots, told, _crash = seen_by_a_bot(env)
    for _ in range(320):
        o = told(s=0.4, conf=0.1)
    assert not o.get("doubt")  # never believed: a car without a sensor, told standing through a whole race (2026-12-26)
    for _ in range(1200):  # one minute
        o = told(s=0.4)
    assert not o.get("doubt") and o["conf"] == 0.9  # parked there: it is waited for as long as it stands
    assert told(s=0.4, conf=0.1)["doubt"]
    for _ in range(320):
        o = told(s=0.4, conf=0.1)
    assert not o.get("doubt")  # 16 s later: nobody


def test_a_saved_profile_of_a_missing_extension_is_kept_untouched(env):
    bots, _link, _clock = env
    saved = {"kind": "some_extension_kind", "x": 1}
    bots.load_profiles({"0": saved, "1": {"kind": "constant", "value": 4}})
    assert bots.slots[0].profile.kind == default_profile().kind  # it drives with the default meanwhile
    assert bots.dump_profiles()["0"] == saved and bots.dump_profiles()["1"]["value"] == 4
    bots.set_profile(0, {"kind": "constant", "value": 2})  # changed by hand: that one is saved
    assert bots.dump_profiles()["0"]["value"] == 2


def test_a_trigger_first_squeezed_during_a_stop_is_seen_empty_before_it_counts(env):
    bots, link, _ = env
    bots.estop()
    bots.take(0, "manual")
    bots.set_manual(0, 15, "ui", lane=False)
    bots.clear_estop()
    bots.set_manual(0, 15, "ui", lane=False)  # still held as the STOP is lifted
    bots.tick(snap())
    assert link.sent[0] == 0
    bots.set_manual(0, 0, "ui", lane=False)
    bots.set_manual(0, 15, "ui", lane=False)
    assert link.sent[0] == 13  # max_throttle


def test_the_manual_slider_has_a_dead_man_and_follows_its_client(env):
    bots, link, clock = env
    bots.take(0, "manual")
    bots.tick(snap(), None)
    bots.set_manual(0, 9, "tablet")
    bots.tick(snap(), None)
    assert link.sent[0] == 9
    clock.t += 1.0; bots.tick(snap(), None)
    assert link.sent[0] == 9                    # refreshed within 1.5 s: still driving
    clock.t += 1.0; bots.tick(snap(), None)
    assert link.sent[0] == 0 and bots.slots[0].manual == 0  # silent: stopped, and stays stopped
    bots.set_manual(0, 7, "tablet")
    bots.tick(snap(), None)
    bots.agent_gone("tablet")                   # the tablet's connection drops
    assert link.sent[0] == 0


def test_a_short_circuit_stops_the_bots(env):
    bots, link, _clock = env
    bots.take(0, "manual")
    bots.set_manual(0, 9)
    bots.tick(snap(phase=10), None)
    assert link.sent[0] == 0 and bots.slots[0].gate == "short"


# ------------------------------------------------------------------ the throttle that moves a car


def test_a_throttle_under_the_moving_threshold_is_never_sent():
    """A real car does not drive under about 5: 1-4 only brake it (and keep the motor humming). Every profile
    sends 0 or at least `min_move`; `min_move` 0 = a car that moves at any throttle (the simulator)."""
    from racelab.bots.profiles import ConstantProfile, moving

    assert [moving(v, 5.0) for v in (0, 1, 2.4, 2.5, 4, 4.6, 5, 9, 15.7)] == [0, 0, 0, 5, 5, 5, 5, 9, 15]
    assert moving(3, 5.0, rising=True) == 5 and moving(3, 5.0, rising=False) == 0  # going up: start to move; down: brake
    assert [moving(v, 0.0) for v in (1, 3, 4)] == [1, 3, 4]
    at = lambda t: Context(now=t, since_cross_s=None, laps=0)  # noqa: E731
    for value in range(16):
        p = ConstantProfile(value=value, ramp_s=1.0)
        outs = [p.output(at(0.1 * k)) for k in range(15)]
        assert not any(0 < o < 5 for o in outs) and outs[-1] == (value if value >= 5 else 5 if value >= 3 else 0)
    assert ConstantProfile(value=3, ramp_s=0, min_move=0).output(at(0.0)) == 3


def test_a_lane_request_goes_out_while_the_bot_brakes_and_the_button_is_held_until_the_changer_is_passed(env):
    """0 is a bot's brake, used in every corner: a request must not wait for the next non-zero throttle. And on a
    real link the button stays down while the profile says so (a changer only acts with the car over its sensor)."""
    bots, link, _clock = env
    held: list[tuple[int, bool]] = []
    link.hold_lane = lambda slot, on: held.append((slot, on))

    class Braking(ConstantProfile):
        asks, holding = 1, True

        def take_lane_request(self):
            self.asks, due = 0, bool(self.asks)
            return due

        def lane_held(self):
            return self.holding

    from racelab.bots.profiles import ConstantProfile as _C  # noqa: F401
    bots.take(0, "profile")
    p = bots.slots[0].profile = Braking(value=0)
    bots.tick(snap())
    assert link.sent[0] == 0 and link.lanes == [0] and held[-1] == (0, True)
    bots.tick(snap())
    assert link.lanes == [0] and held[-1] == (0, True) and bots.snapshot()[0]["lane_pending"]
    p.holding = False  # the changer is behind
    bots.tick(snap())
    assert held[-1] == (0, False)


def test_the_lane_button_of_a_person_driving_is_down_as_long_as_they_hold_it(env):
    """A changer reads the button while the car passes (177 changes in 181 held, 0 in 13 tapped 0.12 s): it stays down in
    every frame, throttle or not, and is let go by the message without it, the dead man, STOP, the lights, a client that
    leaves and the car's hand-back."""
    bots, link, clock = env
    held: dict[int, bool] = {}
    link.hold_lane = held.__setitem__
    drive = lambda value, lane: bots.set_manual(0, value, "ui-1", lane)  # noqa: E731

    def tick(state=None):
        bots.tick(state or snap())
        return held[0]

    bots.take(0, "manual")
    assert not tick()
    drive(0, True)                                   # at rest too: the CU's Code, a car waiting on a changer
    assert held[0] and link.lanes == [0]             # and one press, for a tap let go before the next frame
    for _ in range(40):
        clock.t += 0.5
        drive(7, True)                               # the page says it again: nothing new
        assert tick() and link.lanes == [0] and bots.snapshot()[0]["lane_pending"]
    drive(7, False)
    assert not held[0] and link.sent[0] == 7         # let go: at once, the throttle stays
    drive(7, True)
    assert held[0] and link.lanes == [0, 0]
    bots.set_manual(0, 7, "ui-1")                    # a message without it (the fader)
    assert not held[0]

    def again():
        bots.set_manual(0, 0, "ui-1", False)
        drive(0, True)
        assert tick()

    again()
    clock.t += 1.4
    assert tick()
    clock.t += 0.2                                   # a frozen page, at throttle 0
    assert not tick() and not tick()
    again()
    assert not tick(snap("starting", 3)) and tick(snap("running", 7))   # the lights, then still held
    bots.agent_gone("ui-2")
    assert tick() and bots.snapshot()[0]["manual_by"] == "ui-1"
    bots.agent_gone("ui-1")
    assert not tick() and bots.snapshot()[0]["manual_by"] is None
    again()
    bots.estop()
    drive(9, True)                                   # a page that does not know yet: not kept for after
    assert not tick()
    bots.clear_estop()
    assert not tick() and link.sent[0] == 0          # nor down again by itself after STOP
    again()
    bots.release(0)
    bots.take(0, "manual")
    assert not tick()
    del link.hold_lane                               # no CU chosen: a link without it
    drive(5, True)
    bots.tick(snap())
    assert link.sent[0] == 5


def test_after_a_cut_a_players_hand_has_to_be_seen_empty_and_a_second_screen_is_refused(env):
    """The page learns of a cut (dead man, STOP, link back) after the server: what it still says meanwhile moves no car.
    The slider and scripts, which say no lane button, start again at once, from the value they ask for."""
    bots, link, clock = env

    def silent():
        clock.t += 1.6

    def stopped():
        bots.estop()
        bots.clear_estop()

    def outage():
        bots.on_link(LinkState("lost", "ble", bots_supported=True))
        bots.on_link(LinkState("connected", "ble", bots_supported=True))

    for cut in (silent, stopped, outage):
        bots.take(0, "manual")
        bots.set_manual(0, 9, "ui-1", False)
        cut()
        bots.tick(snap())
        bots.set_manual(0, 9, "ui-1", True)                      # still squeezed
        bots.tick(snap())
        assert link.sent[0] == 0 and bots.snapshot()[0]["manual"] == 0, cut.__name__
        bots.set_manual(0, 0, "ui-1", False)                     # seen empty
        bots.set_manual(0, 9, "ui-1", False)
        assert link.sent[0] == 9, cut.__name__
        cut()
        bots.tick(snap())
        bots.set_manual(0, 4, "ui-1")                            # the slider
        assert link.sent[0] == 4, cut.__name__
    with pytest.raises(ValueError, match="another screen"):
        bots.set_manual(0, 9, "ui-2", False)
    assert link.sent[0] == 4
    bots.agent_gone("ui-1")                                      # that one closed: free
    bots.set_manual(0, 9, "ui-2", False)
    assert link.sent[0] == 9


def test_the_speeds_a_human_holds_in_the_corners_are_kept_for_the_bots_of_that_car(tmp_path):
    """bots/cardata.py: a human's clean passes give, per corner, the speed that holds there; it lands in the
    (layout, car) file the bots load, told by place on the lap."""
    import math

    from racelab.bots.cardata import CarWatch, merge_held
    from racelab.bots.learned import LearnedStore

    pts = [(0.5 + 0.4 * math.cos(a), 0.5 + 0.25 * math.sin(a) * (1 + 0.6 * math.cos(a) ** 2))
           for a in (2 * math.pi * k / 200 for k in range(200))]
    geo = {"points": pts, "length_m": 6.0, "finish": 0.0}
    w = CarWatch()
    for lap in range(4):
        for k in range(300):
            s = k / 300
            off = lap == 3 and 0.2 < s < 0.3  # the last lap: it leaves the track in one corner
            w.observe(2, {"s": s, "v": 1.5 + 0.5 * math.cos(4 * math.pi * s) + 0.01 * lap, "off": off, "conf": 0.9}, geo)
    held = w.held(2)
    assert 2 <= len(held) <= 4 and all(0 <= u < 1 and 0.9 < v < 2.1 for u, v in held)
    merged = merge_held([[held[0][0] + 0.002, 9.0], [0.123, 1.0]], held)  # the same corner told twice: the latest speed
    assert w.held(1) == [] and merged == sorted([*held, [0.123, 1.0]])
    for k in range(600):  # two laps at a speed no car holds in those curves: misread, not kept
        w.observe(2, {"s": k / 300 % 1.0, "v": 4.5, "conf": 0.9}, geo)
    assert w.held(2) == held
    w.observe(2, {"s": 0.5, "v": 1.0, "conf": 0.1}, geo)  # a doubtful position teaches nothing
    assert w.held(2) == held

    link, clock = FakeLink(), Clock()
    bots = BotManager(link, SafetyConfig(deadman_ms=500, max_throttle=13), clock=clock)
    bots.store, bots.layout, bots.car_of = LearnedStore(tmp_path), (lambda: "Home"), (lambda slot: "Audi")
    bots._watch = w
    bots.on_engine_event("lap", {"slot": 2, "lap": 4, "ms": 9000})
    assert bots.store.load("Home", "Audi")["profile"]["held_at"] == sorted(held)


def test_a_car_driven_with_a_game_pad_shows_its_corners_like_any_persons(env):
    bots, _link, clock = env
    seen = []
    bots._watch.observe = lambda slot, pos, geometry: pos and seen.append(slot)
    bots.take(1, "manual")
    bots.take(2, "profile")
    clock.t += 0.05
    bots.tick(snap(cars=[{"slot": i, "laps": 3} for i in range(3)]), {"source": "imu", "age_ms": 0, "stale": False, "cars": [
        {"slot": i, "s": 0.2 + i / 10, "lane": 0, "v": 1.0, "off": False, "conf": 0.9} for i in range(3)]}, {"points": [[0, 0]], "length_m": 20.0})
    assert seen == [0, 1]  # a Carrera controller, a game pad; not the bot
    kept = []
    bots._keep_held = kept.append
    for slot in range(3):
        bots.on_engine_event("lap", {"slot": slot, "lap": 4, "ms": 9000})
    assert kept == [0, 1]


def test_a_pilot_is_told_when_its_car_is_a_real_one(tmp_path):
    """The layouts of the virtual CU are "sim:<name>": anything else is a real track, whose cars do not have the
    simulator's motor. The pilot is told at each session start and when its profile is set."""
    from racelab.bots.learned import LearnedStore

    told = []

    class Pilot(ConstantProfile):
        def real_car(self, on):
            told.append(on)

    for layout, expected in (("sim:oval", []), ("Home", [True])):
        told.clear()
        bots = BotManager(FakeLink(), SafetyConfig(deadman_ms=500, max_throttle=13), clock=Clock())
        bots.store, bots.layout, bots.car_of = LearnedStore(tmp_path), (lambda name=layout: name), (lambda slot: "Audi")
        bots.slots[0].profile = Pilot()
        bots.take(0, "profile")
        bots.on_engine_event("session", {"state": "grid"})
        assert told == expected * len(told) and bool(told) == bool(expected)


def test_a_pilot_gets_what_the_garage_holds_of_its_car_on_a_real_track_only(tmp_path):
    """The sections add-ons contributed to the slot's garage car go to the pilot as they are (the manager reads
    none of them); on the virtual CU's layouts the car is the simulator's: nothing."""
    from racelab.bots.learned import LearnedStore

    got = []

    class Pilot(ConstantProfile):
        def car_sections(self, sections):
            got.append(sections)

    garage = {"Audi": {"physics": {"addon": "imu", "data": {"x": 1}}}}
    for layout, expected in (("sim:oval", {}), ("Home", garage["Audi"])):
        got.clear()
        bots = BotManager(FakeLink(), SafetyConfig(deadman_ms=500, max_throttle=13), clock=Clock())
        bots.store, bots.layout, bots.car_of = LearnedStore(tmp_path), (lambda name=layout: name), (lambda slot: "Audi")
        bots.car_sections = garage.get
        bots.slots[0].profile = Pilot()
        bots.take(0, "profile")
        assert got and all(g == expected for g in got)
