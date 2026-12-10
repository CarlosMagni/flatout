"""Per-car IMU filtering (vibration.py): it adapts to how much each car shakes."""

from __future__ import annotations

import math
import random

import pytest

from imu_fusion.vibration import AdaptiveLowPass

from .synth import World, raw_sample
from .test_estimator import hub_for

DT = 0.01


def feed(f, signal, noise, T=6.0, seed=1):
    rng, out = random.Random(seed), []
    for i in range(int(T / DT)):
        t = i * DT
        out.append((t, signal(t), f(signal(t) + rng.gauss(0, noise), DT)))
    return out


def test_a_shaky_car_is_smoothed_more_and_its_imu_counts_for_less():
    smooth = AdaptiveLowPass(4, 15, 0.02)
    shaky = AdaptiveLowPass(4, 15, 0.02)
    feed(smooth, lambda t: 2 * math.sin(2 * math.pi * 1.5 * t), 0.005)
    rows = feed(shaky, lambda t: 2 * math.sin(2 * math.pi * 1.5 * t), 0.2)
    assert smooth.fc == pytest.approx(15) and shaky.fc < 6  # little delay for the smooth one
    assert smooth.noise < 0.01 and shaky.noise == pytest.approx(0.2, rel=0.2)  # (a fast 1.5 Hz yaw adds ~0.002)
    assert shaky.out_noise < 0.4 * shaky.noise  # most of the vibration is gone ...
    # ... and the 1.5 Hz signal is still there once the filter's delay is given back
    err = [abs(y - 2 * math.sin(2 * math.pi * 1.5 * (t - shaky.delay))) for t, _s, y in rows[300:]]
    assert max(err) < 0.25


def test_a_fast_corner_entry_is_not_taken_for_vibration():
    f = AdaptiveLowPass(4, 15, 0.02)
    # a corner every second: the yaw rate rises to 6 rad/s in 0.07 s (the guide turning in), holds, falls back
    def yaw(t):
        u = t % 1.0
        return 6 * min(1.0, max(0.0, (u - 0.3) / 0.07), max(0.0, (0.87 - u) / 0.07))
    feed(f, yaw, 0.0)
    assert f.noise < 0.02 and f.fc > 12  # the steps cost a little, nothing like a shaky car


def test_a_car_that_always_shakes_does_not_set_off_its_crash_detection_but_a_jolt_does():
    hub = hub_for(World())
    p, rng, t = hub.p, random.Random(3), 0.0
    for i in range(600):  # 6 s of a rough car: 3 m/s² of vibration on every axis (spikes over 10 m/s²)
        t = i * DT
        a = (rng.gauss(0, 3), rng.gauss(0, 3), 9.80665 + rng.gauss(0, 3))
        hub.ingest(raw_sample(1, i, t, a, (0, 0, 0), t, p))
    car = hub.cars[0]
    assert not car.off_impact
    t += DT
    hub.ingest(raw_sample(1, 600, t, (35.0, 0, 9.80665), (0, 0, 0), t, p))  # it hits something
    assert car.off_impact
