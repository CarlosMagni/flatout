"""What a person who races against the bots can count on (2026-12-26): it follows, waits, passes a wreck, doubts and starts again always the same way."""

from __future__ import annotations

import pytest

from racelab_bots.mpc import MPCProfile
from test_corners import GEO
from test_table import at_once, drive, pilot  # noqa: F401  (at_once: a fixture)

L = GEO["length_m"][0]


def other(gap_m, **kw):
    return [{"slot": 1, "s": (0.3 + gap_m / L) % 1.0, "lane": 0, "v": 1.5, "off": False, "conf": 0.93, **kw}]


def order(others=(), v=1.5, **pos):
    """What a new pilot sends after a second at that speed, that far behind."""
    p, u = pilot(), 0
    for k in range(20):
        u = drive(p, 1.0 + 0.05 * k, 0.3, v=v, others=others, **pos)
    return u


def test_a_car_that_drives_ahead_takes_the_throttle_only_once_the_room_to_brake_is_needed(monkeypatch):
    monkeypatch.setattr(MPCProfile, "_plan", lambda *a, **k: pytest.fail("no other pilot takes over"))
    free = order()
    assert free > 3 and order(other(3.0)) == free  # seen from 4 m, and no reason to lift yet
    assert 0 < order(other(0.9)) < free and order(other(0.9), v=2.5) == 0  # close: no more than holds its speed; faster than it: the brake


def test_it_keeps_more_room_behind_a_faster_car():
    """How far behind a car, at its speed, it goes no faster than it: that car may brake, or crash."""
    p = pilot()
    drive(p, 0.0, 0.3)
    k, c = p._sheet["k"], p._sheet["c"]

    def gap(v):
        p._sent = [(0.0, (v - c) / k)]
        return max(g / 50 for g in range(1, 200) if p._ahead(15.0, p._geo, 0, 6.0, v, 5.0, (g / 50, v, 1, 0.28), (), 0.0) <= (v - c) / k + 1e-6)

    assert gap(3.0) > gap(1.5) + 0.2 and gap(1.5) > 0.9


def test_a_wreck_is_waited_for_on_its_lane_passed_slowly_on_the_other_and_forgotten_once_behind():
    free, low = order(), order(other(0.5, lane=1, v=0.0, off=True))
    assert low == 3 and order(other(0.9, v=0.0, off=True)) == 0 and order(other(0.9, lane=0, lane_known=False, v=0.0, off=True)) == 0
    assert order(other(-0.4, v=0.0, off=True)) == order(other(5.0, lane=1, v=0.0, off=True)) == free
