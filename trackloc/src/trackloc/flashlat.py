"""Camera latency, measured on the screen: the page flashes black and white while the camera films it.

The page tells the server the moment it paints each flash (`flash`); the camera feed gives each frame's brightness
with its arrival time (`frame`). The latency of one flash is the arrival of the first frame past the middle
brightness after it; the result is their median. It covers the whole chain the tracker sees: the screen showing
the change (up to one display frame after the paint), exposure, encoding, the link, the capture: everything until
the frame reaches trackloc.
"""

from __future__ import annotations

import statistics
import threading
from typing import Any


class FlashLatency:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.active = False
        self._frames: list[tuple[float, float]] = []  # (arrival, mean brightness)
        self._flashes: list[tuple[float, bool]] = []  # (paint time, white?)

    def start(self) -> None:
        with self._lock:
            self.active, self._frames, self._flashes = True, [], []

    def frame(self, now: float, image: Any) -> None:
        """From the capture thread, every frame: cheap (one pixel in 8 each way)."""
        if self.active:
            b = float(image[::8, ::8].mean())
            with self._lock:
                self._frames.append((now, b))

    def flash(self, now: float, white: bool) -> None:
        with self._lock:
            self._flashes.append((now, white))

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self.active = False
            return measure(self._frames, self._flashes)


def measure(frames: list[tuple[float, float]], flashes: list[tuple[float, bool]]) -> dict[str, Any]:
    """{ms, n, min_ms, max_ms} from the frames and flashes, or {error} when the camera never saw the flashes."""
    if len(frames) < 10 or len(flashes) < 4:
        return {"error": "too_short"}
    levels = sorted(b for _, b in frames)
    lo, hi = levels[len(levels) // 10], levels[len(levels) * 9 // 10]
    if hi - lo < 8:  # out of 255 (the screen may fill a small part of the picture): flashes not seen
        return {"error": "not_seen"}
    mid = (lo + hi) / 2
    lat = []
    for i, (t0, white) in enumerate(flashes):
        t_next = flashes[i + 1][0] if i + 1 < len(flashes) else t0 + 1.0
        for t, b in frames:
            if t <= t0:
                continue
            if t >= t_next:
                break
            if (b > mid) == white:
                lat.append(t - t0)
                break
    if len(lat) < len(flashes) // 2:
        return {"error": "not_seen"}
    ms = [x * 1000 for x in lat]
    return {"ms": round(statistics.median(ms)), "n": len(ms), "min_ms": round(min(ms)), "max_ms": round(max(ms))}
