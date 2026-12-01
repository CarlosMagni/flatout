"""All-time records: each driver's best lap per track layout, read from the recorded sessions.

A lap counts when a person drove it: not a neutralized lap, not a car the computer drove, not a
driver left on a default name ("Driver 3"), not an AI training session. Sessions on the virtual
CU and on a real one never mix (`sim`). Drivers are matched by name, ignoring case and spaces
around it: renaming a driver starts a new line of records.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from ..config import DEFAULT_NAMES

logger = logging.getLogger(__name__)


def name_key(name: str) -> str:
    return name.strip().casefold()


def records(directory: Path, *, sim: bool) -> dict[str, list[dict[str, Any]]]:
    """{layout: [best lap per driver, fastest first]}; "" is the layout of sessions without one.

    Every session file is read on each call: fine for a home track's few hundred sessions, a
    cache keyed on the files' mtime is the next step if it ever gets slow."""
    best: dict[tuple[str, str], dict[str, Any]] = {}
    for path in sorted(Path(directory).glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            for lap in _human_laps(doc, sim=sim):
                key = (lap["layout"], name_key(lap["name"]))
                if key not in best or lap["ms"] < best[key]["ms"]:
                    best[key] = lap
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            logger.warning("session file ignored for the records: %s", path)
    out: dict[str, list[dict[str, Any]]] = {}
    for (layout, _), lap in best.items():
        out.setdefault(layout, []).append(lap)
    for laps in out.values():
        laps.sort(key=lambda r: r["ms"])
    return out


def _human_laps(doc: dict[str, Any], *, sim: bool):
    meta = doc["meta"]
    results = doc.get("results") or {}
    if ((meta.get("link") or {}).get("transport") == "sim") != sim or meta.get("type") == "training":
        return
    bot_slots = results.get("bot_slots")
    if bot_slots is None and meta.get("mode") == "advanced":
        return  # recorded before the bots' slots were: no way to tell a bot's lap from a person's
    bots = set(bot_slots or [])
    # the drivers and layout at the end win: those at `grid` may have changed before the start
    drivers = {d["slot"]: d for d in results.get("drivers") or meta.get("drivers") or []}
    layout = results.get("layout", meta.get("layout")) or ""
    if "laps" in results:
        laps = results["laps"]
    else:  # a session that never ended (app closed): its laps are in the events
        laps = [e["data"] for e in doc.get("events") or [] if e.get("name") == "lap"]
    for lap in laps:
        slot, ms = lap.get("slot"), lap.get("ms")
        driver = drivers.get(slot)
        if not driver or slot in bots or lap.get("neutralized") or not isinstance(ms, int) or ms <= 0:
            continue
        name = str(driver.get("name") or "").strip()
        if not name or name in DEFAULT_NAMES:
            continue
        yield {
            "name": name, "ms": ms, "color": driver.get("color"), "car": driver.get("car") or "",
            "layout": layout, "session": meta.get("id"), "started": meta.get("started"),
        }
