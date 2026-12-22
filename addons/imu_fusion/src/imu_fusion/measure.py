"""The common interface: every localisation source turns what it sees into `Measurement`s and gives them
to the hub (`hub.emit`); the EKF consumes them by `kind` and knows nothing about who produced them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

# kind        value                                             unit    sigma (std dev of the value)
KINDS = {
    "pos": "s along the centre line from the finish line",    # m, m
    "sector": "a CU line crossing: 0 = finish line (T0), k>=1 = the map's k-th Check Lane",  # index, m
    "speed": "speed",                                         # m/s, m/s
    "yaw": "yaw rate, gyro z, bias already removed",          # rad/s, rad/s
    "ay": "lateral acceleration",                             # m/s², m/s²
    "accel": "forward acceleration, moves v between measurements (also marks the IMU alive); sigma: its fast noise right now",  # m/s²
    "dspeed": "change of speed since the last record (a speed model's feed-forward)",  # m/s
    "lane": "lane seen, 0 or 1 (a vote, sigma unused)",
    "off": "off the track, 0 or 1 (sigma unused)",
    "restart": "the IMU samples are back after `value` seconds without any; sigma 1 = the node rebooted (it had no power), 0 = it kept its clock",
}


@dataclass(frozen=True, slots=True)
class Measurement:
    slot: int
    t: float        # the add-on's clock (time.monotonic) at which it is true, not when it arrived
    kind: str       # a key of KINDS
    value: float
    sigma: float    # standard deviation of `value`, in its own unit
    source: str     # the emitting Source's name
    rx: float | None = None  # when it reached the add-on (its clock; default: now), for the per-source delay
    raw: tuple[float, float] | None = None  # the sample itself: "accel": (time, m/s²) before the low-pass and its delay, "yaw": (time, roll / pitch rate rad/s, sideways acceleration m/s²)


class Source(Protocol):
    """An input of the hub. Build it with the hub, `hub.add(source)` starts it; it calls `hub.emit(m)`."""

    name: str
    stale_s: float  # no record for this long = "stale" on the page

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def health(self) -> dict[str, Any]: ...  # source-specific extras for the page / status
