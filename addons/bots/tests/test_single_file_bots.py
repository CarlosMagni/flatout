"""The bots extension's side of racelab/tests/test_single_file.py."""

from __future__ import annotations
from racelab_bots.mpc import MPCProfile
from racelab.bots.profiles import Context
from racelab.sim.track import Track
from tests.test_single_file import layout


def test_mpc_counts_the_car_ahead_in_either_lane_in_a_zone_and_ties_go_to_the_lower_slot():
    g = layout()["geometry"]
    pilot = MPCProfile(a_lat=10)
    track = Track(plan=g, grip=6.0)
    a, b, _ = track.single_file[0]
    s = a + 0.01  # physical fractions of the positions feed (from the finish)

    def leader(other_lane, other_s, slot=1, me=0, **extra):
        ctx = Context(now=1.0, since_cross_s=None, laps=0, geometry=g, slot=me,
                      pos={"s": s, "lane": 0, "v": 3.0, "off": False, "age_ms": 0},
                      others=[{"slot": slot, "s": other_s, "lane": other_lane, "v": 1.0, "off": False, **extra}])
        pilot.output(ctx)
        return pilot._leader(ctx, pilot._geo, 0, s)

    ahead = s + 0.15 / g["length_m"][0]
    assert leader(1, ahead) is not None          # in the zone: the other lane's car counts
    assert leader(1, (a - 0.2) % 1.0) is None    # not in the zone, other lane: no
    assert leader(1, (s - 0.5 / g["length_m"][0]) % 1.0) is None  # behind: never a leader
    assert leader(1, s, slot=1, me=2) is not None and leader(1, s, slot=3, me=2) is None  # tie: lower slot ahead
    assert leader(1, ahead, age_ms=900) is None  # stale: no phantom car


def test_the_brain_does_not_change_lane_into_a_zone():
    from racelab_bots import brain

    view = {"length": 15.0, "single_file": [(0.30, 0.40)]}
    assert brain.BrainProfile._ends_single_file(view, 0.29) is True    # the switch lands inside (1 m = 0.067 lap)
    assert brain.BrainProfile._ends_single_file(view, 0.20) is False
    assert brain.BrainProfile._ends_single_file(view, 0.35) is True


def test_the_brain_only_asks_for_a_lane_change_a_one_way_changer_takes():
    from racelab_bots import brain

    view = {"moves": ["to_left", "both"], "lane": 0}
    assert brain.BrainProfile._lets_through(view, 0) is False   # to_left: only the right lane's cars go
    assert brain.BrainProfile._lets_through({**view, "lane": 1}, 0) is True
    assert brain.BrainProfile._lets_through(view, 1) is True
