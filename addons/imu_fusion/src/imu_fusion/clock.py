"""Source clock -> the add-on's clock, learnt online: no setting for the user."""

from __future__ import annotations

from collections import deque


class ClockMap:
    """The minimum over a sliding window of (arrival - source time) = clock offset + the smallest transport delay.
    It follows drift (old samples leave the window) and restarts of the source clock (a long run of far-off samples)."""

    def __init__(self) -> None:
        self.q: deque[tuple[float, float]] = deque()  # (arrival, d), d increasing: a monotonic minimum queue
        self.far = 0

    def observe(self, src_t: float, arrival: float, window_s: float, reset_s: float = 2.0) -> None:
        d = arrival - src_t
        if self.q and d - self.q[0][1] > reset_s:
            self.far += 1
            if self.far < 5:
                return
            self.q.clear()
        self.far = 0
        while self.q and self.q[-1][1] >= d:
            self.q.pop()
        self.q.append((arrival, d))
        while self.q[0][0] < arrival - window_s:
            self.q.popleft()

    def to_local(self, src_t: float, latency_s: float) -> float:
        """Capture time on the add-on's clock; `latency_s` is the smallest delay the minimum still contains."""
        return src_t + self.q[0][1] - latency_s
