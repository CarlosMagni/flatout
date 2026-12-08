"""RaceLab's garage as colours: each driver's car, found by the `car` name in `meta.drivers`, gets the
signature of its photo (`appearance.photo_signature`), so the tracker knows the cars of the humans from the
start, without a roll call. The roll call's own signatures replace these for the cars it identifies."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from racelab.race.records import name_key

from .appearance import Signature, alike, photo_signature


@dataclass
class GarageReport:
    signatures: dict[int, Signature] = field(default_factory=dict)  # slot -> colours of its car
    cars: dict[int, str] = field(default_factory=dict)  # slot -> the garage car used
    skipped: dict[int, str] = field(default_factory=dict)  # slot -> why it has none (no such car, no photo, unreadable)
    ambiguous: list[tuple[int, int, float]] = field(default_factory=list)  # slots whose cars look too much alike

    def lines(self) -> list[str]:
        out = [f"slot {s + 1}: {self.cars[s]} (from the garage photo)" for s in sorted(self.signatures)]
        out += [f"slot {s + 1}: no colours: {why}" for s, why in sorted(self.skipped.items())]
        out += [f"AMBIGUOUS: the cars of slots {a + 1} and {b + 1} look alike (colour distance {d:.2f}): "
                "their colours will not name them, the CU crossings decide" for a, b, d in self.ambiguous]
        return out


def garage_signatures(drivers: list[dict[str, Any]], garage: dict[str, str], margin: float) -> GarageReport:
    """`drivers`: `meta.drivers`; `garage`: {car name: photo data URL} of the cars that have one. Only the enabled
    drivers with a car name count; `margin` is the tracker's `sig_margin`."""
    rep = GarageReport()
    photos = {name_key(n): (n, p) for n, p in garage.items()}
    for d in drivers:
        slot, car = int(d["slot"]), str(d.get("car") or "").strip()
        if not d.get("enabled") or not car:
            continue
        found = photos.get(name_key(car))
        if found is None:
            rep.skipped[slot] = f"{car!r} has no photo in the garage"
            continue
        sig = photo_signature(found[1])
        if sig is None:
            rep.skipped[slot] = f"the photo of {found[0]!r} cannot be read or shows too few pixels"
            continue
        rep.signatures[slot], rep.cars[slot] = sig, found[0]
    rep.ambiguous = alike(rep.signatures, margin)
    return rep
