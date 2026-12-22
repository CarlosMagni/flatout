"""The doubt network (doubt.py): what it says of plain cases, and that it changes nothing until it is asked for."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from imu_fusion.doubt import NEAR_M, USED, Doubt

from .test_estimator import hub_for, run, world  # noqa: F401  (world: a fixture)


def loc(spread, turns=0, fit=1.0, s=5.0, L=19.5, n=400):
    x = (s + spread * np.random.default_rng(0).standard_normal(n)) % L
    return SimpleNamespace(s=x, mean_s=s, L=L, w=np.full(n, 1 / n), sigma_s=spread, turns_left=turns, fit=fit)


def test_it_trusts_a_tight_place_and_not_one_that_is_anywhere():
    d = Doubt()
    tight, wide = d(loc(0.05), 0.0), d(loc(4.0, turns=2), 0.0)
    assert tight[0] < 0.05 < 0.5 < wide[0] and tight[1] < 0.3
    assert d(loc(0.05, s=0.02), 0.0)[0] < 0.05  # astride the finish line
    assert d(loc(0.05, turns=2), 0.0)[0] < d.threshold and NEAR_M == 0.5


def test_the_confidence_falls_with_the_doubt_and_is_the_bots_limit_at_the_threshold():
    d = Doubt()
    c = [d.conf(p, 0.95) for p in (0.0, 0.1, d.threshold, 0.6, 1.0)]
    assert d.after_put_back < d.threshold and d.conf(0.15, 0.95, put_back=True) < USED < d.conf(0.15, 0.95)
    assert c[0] == 0.95 and abs(c[2] - USED) < 1e-9 and c[4] == 0.0 and all(a > b for a, b in zip(c, c[1:]))


def test_it_is_told_but_not_used_until_asked_for(world):  # noqa: F811
    hub = hub_for(world)
    run(hub, world, T=8.0)
    car, now = hub.cars[0], hub.nodes[1].last_rx
    assert 0 <= car.info(now)["doubt"] <= 1
    before, known = car.position(now)["conf"], car.level_known
    hub.p.doubt_net, car.level_known = 1, True  # (this simulated chip never stood still to be levelled)
    wrong, spread = car.doubt()
    assert car.position(now)["conf"] == round(min(Doubt().conf(wrong, hub.p.conf(spread), bool(car.loc.turns_left)), 1.0), 3)
    hub.p.doubt_net, car.level_known = 0, known
    assert car.position(now)["conf"] == before
