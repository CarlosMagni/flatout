import numpy as np

from trackloc.flashlat import FlashLatency, measure


def test_median_delay_from_frames_and_flashes():
    # 30 fps frames; the screen turns white at 1.0, 2.0, 3.0 s and black at 1.5, 2.5, 3.5 s; the camera shows each
    # change 120 ms later
    flashes = [(t, w) for k in range(3) for t, w in ((1.0 + k, True), (1.5 + k, False))]
    frames = []
    for i in range(150):
        t = i / 30
        shown = [w for t0, w in flashes if t0 + 0.12 <= t]
        frames.append((t, 200.0 if shown and shown[-1] else 20.0))
    r = measure(frames, flashes)
    assert 120 <= r["ms"] <= 160 and r["n"] == 6


def test_flashes_not_in_the_picture():
    flashes = [(1.0 + k / 2, k % 2 == 0) for k in range(6)]
    assert measure([(i / 30, 50.0) for i in range(150)], flashes) == {"error": "not_seen"}
    assert measure([], flashes) == {"error": "too_short"}


def test_probe_only_records_while_active():
    p = FlashLatency()
    p.frame(0.0, np.zeros((16, 16, 3), np.uint8))
    p.start()
    p.frame(0.1, np.full((16, 16, 3), 255, np.uint8))
    assert p._frames == [(0.1, 255.0)]
    assert p.stop() == {"error": "too_short"} and not p.active
