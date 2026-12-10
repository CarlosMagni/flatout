"""Per-car IMU filtering that adapts to how much each car shakes.

Each car vibrates its own way (motor, wheels, worn braids, the rail joints every 345 mm: ~12 Hz at
4 m/s); what the fusion needs is slow (a corner sets in over 0.1-0.2 s: under 5 Hz). The node sends
lightly filtered samples (500 Hz averaged to 100 Hz); here, per car and per signal:

- a 2nd-order Butterworth low-pass whose cut-off follows the noise it sees, set so that what passes stays
  near a target noise, within [fc_min, fc_max]. A smooth car keeps a high cut-off (little delay), a shaky
  one gets more smoothing;
- the car's vibration level comes from the second difference of the samples (x[n] - 2 x[n-1] + x[n-2]):
  zero for a signal that moves smoothly (even a fast corner entry is a ramp over ~10 samples), only fast
  noise survives. Its mean absolute value, averaged over a few seconds, gives the noise RMS (white noise:
  E|d2| = sqrt(6) sigma sqrt(2/pi)); the input minus the output (a high-pass) is what is removed, and a crash
  shows there as a jolt;
- the delay the filter adds (its group delay) is given back, so the fusion places the value in time;
- the noise left after filtering is the measurement's extra sigma: a shaky car's IMU counts for less.
"""

from __future__ import annotations

import math

ENBW = 1.11  # equivalent noise bandwidth of a 2nd-order Butterworth, in units of its cut-off
DELAY = math.sqrt(2) / (2 * math.pi)  # its group delay at low frequency, in units of 1 / cut-off (s)
D2_MAD = math.sqrt(6) * math.sqrt(2 / math.pi)  # E|x[n] - 2x[n-1] + x[n-2]| / sigma for white noise


class AdaptiveLowPass:
    def __init__(self, fc_min: float, fc_max: float, target: float, fs: float = 100.0, tau_s: float = 2.0) -> None:
        self.fc_min, self.fc_max, self.target, self.fs, self.tau_s = fc_min, fc_max, target, fs, tau_s
        self.fc = fc_max
        self.mad = 0.0  # EWMA of |second difference|
        self.x1: float | None = None
        self.x2: float | None = None
        self.r = 0.0  # the last residual (the high-passed input)
        self.y: float | None = None
        self._coef(fc_max)

    def _coef(self, fc: float) -> None:
        self.fc = fc
        k = math.tan(math.pi * min(fc, 0.45 * self.fs) / self.fs)
        q = 1 / math.sqrt(2)
        norm = 1 / (1 + k / q + k * k)
        self.b0 = k * k * norm
        self.b1, self.b2 = 2 * self.b0, self.b0
        self.a1 = 2 * (k * k - 1) * norm
        self.a2 = (1 - k / q + k * k) * norm

    def reset(self, x: float) -> None:
        """Start (or restart after a gap) at `x` as if it had always been there: no start-up transient."""
        self.y = x
        self.z1 = x * (1 - self.b0)
        self.z2 = x * (self.b2 - self.a2)

    def __call__(self, x: float, dt: float) -> float:
        if self.y is None or dt > 0.2:  # first sample, or the node was silent: no memory of before
            self.reset(x)
            self.r, self.x1, self.x2 = 0.0, x, None
            return x
        y = self.b0 * x + self.z1
        self.z1 = self.b1 * x - self.a1 * y + self.z2
        self.z2 = self.b2 * x - self.a2 * y
        self.y = y
        self.r = x - y  # what the low-pass removed (a high-pass of the input)
        if self.x2 is not None:
            self.mad += min(1.0, dt / self.tau_s) * (abs(x - 2 * self.x1 + self.x2) - self.mad)
        self.x1, self.x2 = x, self.x1
        fc = max(self.fc_min, min(self.fc_max, self.fs / 2 * (self.target / max(self.noise, 1e-9)) ** 2))
        if abs(fc - self.fc) > 0.05 * self.fc:
            self._coef(fc)
        return y

    @property
    def noise(self) -> float:
        """RMS of the input's fast noise (the car's vibration in this signal)."""
        return self.mad / D2_MAD

    @property
    def out_noise(self) -> float:
        """RMS of the noise that still passes the low-pass."""
        return self.noise * math.sqrt(min(1.0, ENBW * self.fc / (self.fs / 2)))

    @property
    def delay(self) -> float:
        return DELAY / self.fc
