"""How likely is the place told to be wrong? A small network (5 inputs, 24 wide) in place of rules set by hand.

It learnt on 36 recorded sessions (2026-12-21 and 22) from the place a car told and the place it had (turns and straights of the
laps whose heading closes, the CU's line crossings), only at moments with a live locator. Judged on sessions left out of its
training, 114000 moments: sure and more than 0.5 m wrong 4.6 -> 3.8 % of the time in normal driving; just after a put-back the rules
wait two turns whatever happens and crawl for nothing 56 % of the time, the network 39 %, for 1 % of the time sure of a place more
than 1.5 m wrong (the rules: never). Hence a stricter bar there. On laps of the MPC pilot it was worth nothing measurable in the
simulator (-0.1 s +- 0.3).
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
        self.mean, self.std = np.array(d["mean"]), np.array(d["std"])
        self.threshold, self.after_put_back = float(d["threshold"]), float(d["after_put_back"])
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

    def conf(self, wrong: float, right: float, put_back: bool = False) -> float:
        """The confidence to publish: `right` (that of a place as wrong as this one is when it is not lost) for no doubt at all,
        USED at the threshold (a stricter one until a car put back has done its turns), 0 for a place that is surely wrong.
        Squared, not straight: a lost bot crawls until 0.5, and between the two it crawled for nothing."""
        bar = self.after_put_back if put_back else self.threshold
        if wrong < bar:
            return USED + (1 - (wrong / bar) ** 2) * (max(right, USED) - USED)
        return USED * (1 - wrong) / (1 - bar)
