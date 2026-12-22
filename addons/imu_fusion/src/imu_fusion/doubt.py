"""How likely is the place told to be wrong? A small network (5 inputs, 24 wide) in place of rules set by hand.

It learnt on 34 recorded sessions (2026-12-21 and 22) from the place the car told and the place it had (the turns of laps whose
heading closes, the CU's own line crossings). Two sessions were kept apart and looked at once: at the line, sure and more than
0.5 m wrong 9.6 -> 4.9 % of the time. Replayed over all the sessions, crawling although the place is right: 6.5 -> 3.2 % of the time
in the turns, no change at the line; crawling in all 26.5 -> 24.2 % of the driving. Most of the crawling left is a place really lost.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

NEAR_M = 0.5  # what "wrong" means, and how far around the place the hypotheses that agree with it are
USED = 0.3  # the confidence from which the bots drive on a place


class Doubt:
    def __init__(self, path: Path = Path(__file__).with_name("doubt.json")) -> None:
        d = json.loads(path.read_text())
        self.mean, self.std, self.threshold = np.array(d["mean"]), np.array(d["std"]), float(d["threshold"])
        self.layers = [(np.array(w), np.array(b)) for w, b in d["layers"]]

    def __call__(self, loc, yaw: float) -> tuple[float, float]:
        """(chance that the place is more than NEAR_M wrong, how wrong it is (m) when it is not)"""
        off = np.abs((loc.s - loc.mean_s + loc.L / 2) % loc.L - loc.L / 2)
        x = np.array([math.log(loc.sigma_s + 0.01), loc.turns_left, loc.fit, float(loc.w @ (off < NEAR_M)), abs(yaw)])
        x = np.clip((x - self.mean) / self.std, -5, 5)
        for w, b in self.layers[:-1]:
            x = np.tanh(w @ x + b)
        lost, spread = self.layers[-1][0] @ x + self.layers[-1][1]
        return 1 / (1 + math.exp(-lost)), math.exp(min(0.0, max(-4.0, spread)))

    def conf(self, wrong: float, right: float) -> float:
        """The confidence to publish: `right` (that of a place as wrong as this one is when it is not lost) for no doubt at all,
        USED at the threshold (as often sure and wrong, on the free sessions, as the rules were), 0 for a place that is surely wrong.
        Squared, not straight: a lost bot crawls until 0.5, and between the two it crawled for nothing."""
        if wrong < self.threshold:
            return USED + (1 - (wrong / self.threshold) ** 2) * (max(right, USED) - USED)
        return USED * (1 - wrong) / (1 - self.threshold)
