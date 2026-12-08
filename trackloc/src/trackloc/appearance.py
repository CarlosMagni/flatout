"""Appearance signature of a car: a small hue/saturation histogram of its pixels.

Used by the roll call (`identify`) and the garage photos (`photo_signature`) to know each car's look; the
tracker uses it to break a tie of an ambiguous CU crossing and to name a car that is clearly closer to one
slot than to the others (`nearest`). A signature is a tuple of `SIG_BINS` floats summing to 1.

- coloured pixels (S >= 45, V >= 45): hue (16 bins, circular, smoothed so a bin edge does not matter)
  x saturation (2 bins);
- grey / white / black pixels have no usable hue: they go to 4 brightness bins instead.

The module top is standard library (the tracker imports `distance` and `blend`); numpy and OpenCV
are imported only by `signature()`.
"""

from __future__ import annotations

import math
from typing import Any

HUE_BINS, SAT_BINS, GREY_BINS = 16, 2, 4
SIG_BINS = HUE_BINS * SAT_BINS + GREY_BINS
MIN_PIXELS = 30  # fewer car pixels than this: no signature (a glimpse of a car says nothing)

Signature = tuple[float, ...]


def distance(a: Signature, b: Signature) -> float:
    """Bhattacharyya distance in [0, 1]: 0 = same colours, 1 = nothing in common."""
    bc = sum(math.sqrt(x * y) for x, y in zip(a, b))
    return math.sqrt(max(0.0, 1.0 - bc))


def nearest(sig: Signature, known: dict[int, Signature], max_d: float, margin: float) -> int | None:
    """The slot of `known` whose signature is at most `max_d` from `sig` and closer than every other by `margin`;
    None when no slot is close enough or two are too alike to tell (the CU crossings decide then)."""
    ranked = sorted((distance(sig, k), slot) for slot, k in known.items())
    if not ranked or ranked[0][0] > max_d:
        return None
    return ranked[0][1] if len(ranked) == 1 or ranked[1][0] - ranked[0][0] >= margin else None


def alike(known: dict[int, Signature], margin: float) -> list[tuple[int, int, float]]:
    """Pairs of slots whose cars look too much alike (closer than `margin`) for their colours to tell them apart."""
    slots = sorted(known)
    return [(a, b, distance(known[a], known[b])) for i, a in enumerate(slots) for b in slots[i + 1:]
            if distance(known[a], known[b]) < margin]


def blend(old: Signature | None, new: Signature, w: float = 0.1) -> Signature:
    """Running average (a track keeps the signature of its own detections)."""
    return new if old is None else tuple((1 - w) * o + w * n for o, n in zip(old, new))


def signature(image: Any, mask: Any, box: tuple[int, int, int, int], mask_scale: float = 1.0) -> Signature | None:
    """Signature of the car pixels inside `box` = (x0, y0, x1, y1) of the BGR `image`: those where `mask`
    (the foreground, at `mask_scale` x the image resolution) is set. None if there are too few."""
    import cv2
    import numpy as np

    h, w = image.shape[:2]
    x0, y0 = max(0, int(box[0])), max(0, int(box[1]))
    x1, y1 = min(w, int(math.ceil(box[2]))), min(h, int(math.ceil(box[3])))
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    m = mask[int(y0 * mask_scale):max(int(y1 * mask_scale), int(y0 * mask_scale) + 1),
             int(x0 * mask_scale):max(int(x1 * mask_scale), int(x0 * mask_scale) + 1)]
    if mask_scale != 1.0 or m.shape[:2] != (y1 - y0, x1 - x0):
        m = cv2.resize(m, (x1 - x0, y1 - y0), interpolation=cv2.INTER_NEAREST)
    hsv = cv2.cvtColor(image[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    px = hsv[m > 0].astype(np.int32)
    if len(px) < MIN_PIXELS:
        return None
    hue, sat, val = px[:, 0], px[:, 1], px[:, 2]
    colour = (sat >= 45) & (val >= 45)
    hist = np.zeros((HUE_BINS, SAT_BINS), np.float64)
    hb = np.minimum(hue[colour] * HUE_BINS // 180, HUE_BINS - 1)
    sb = (sat[colour] >= 150).astype(np.int32)
    np.add.at(hist, (hb, sb), 1.0)
    hist = 0.25 * np.roll(hist, 1, 0) + 0.5 * hist + 0.25 * np.roll(hist, -1, 0)  # circular hue smoothing
    grey = np.bincount(np.minimum(val[~colour] * GREY_BINS // 256, GREY_BINS - 1), minlength=GREY_BINS).astype(np.float64)
    out = np.concatenate([hist.ravel(), grey])
    return tuple(float(v) for v in out / out.sum())


def photo_signature(data_url: str, *, bg_sat: int = 60, bg_tol: int = 40, min_car: float = 0.15) -> Signature | None:
    """Signature of a garage photo (a JPEG data URL cropped to the car). The photo's own pixels are the car's;
    a near-uniform, low-saturation border (the grey track around the car) is dropped as background: pixels
    within `bg_tol` (BGR distance) of the border's median colour. Kept whole when the border is not like that
    (a tight crop) or when less than `min_car` of the picture would remain."""
    import base64

    import cv2
    import numpy as np

    try:
        img = cv2.imdecode(np.frombuffer(base64.b64decode(data_url.split(",", 1)[1]), np.uint8), cv2.IMREAD_COLOR)
    except (IndexError, ValueError):
        return None
    if img is None:
        return None
    k = 200 / max(img.shape[:2])
    if k < 1:
        img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    h, w = img.shape[:2]
    mask = np.full((h, w), 255, np.uint8)
    m = max(1, int(0.06 * min(h, w)))
    ring = np.ones((h, w), bool)
    ring[m:h - m, m:w - m] = False
    edge = img[ring].astype(np.float32)
    bg = np.median(edge, axis=0)
    sat = cv2.cvtColor(bg.reshape(1, 1, 3).astype(np.uint8), cv2.COLOR_BGR2HSV)[0, 0, 1]
    if sat <= bg_sat and np.mean(np.linalg.norm(edge - bg, axis=1) <= bg_tol) >= 0.9:  # a plain grey border
        car = np.linalg.norm(img.astype(np.float32) - bg, axis=2) > bg_tol
        if car.mean() >= min_car:
            mask = car.astype(np.uint8) * 255
    return signature(img, mask, (0, 0, w, h))
