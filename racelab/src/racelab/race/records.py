"""All-time records: the best lap per track layout of each driver and of each car, read from the
recorded sessions.

A lap counts when a person drove it: not a neutralized lap, not a car the computer drove, not a
driver left on a default name ("Driver 3"), not an AI training session. Sessions on the virtual
CU and on a real one never mix (`sim`). Drivers (and cars) are matched by name, ignoring case and
spaces around it: renaming a driver starts a new line of records.

A wrong lap (a car put back past the line, a sensor that fired twice) can be struck off: its
(session, slot, lap) goes to `records-excluded.json` next to the sessions folder and is skipped.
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


def excluded_path(directory: Path) -> Path:
    return Path(directory).parent / "records-excluded.json"


def excluded(directory: Path) -> set[tuple[str, int, int]]:
    """The struck-off laps: (session, slot, lap)."""
    try:
        rows = json.loads(excluded_path(directory).read_text(encoding="utf-8"))
        return {(str(r["session"]), int(r["slot"]), int(r["lap"])) for r in rows}
    except FileNotFoundError:
        return set()
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("records-excluded.json unreadable: nothing struck off")
        return set()


def exclude(directory: Path, session: str, slot: int, lap: int, note: dict[str, Any] | None = None) -> None:
    """Strike a lap off the records (kept in the session file: only the records skip it)."""
    path = excluded_path(directory)
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rows = []
    if (str(session), int(slot), int(lap)) not in {(str(r["session"]), int(r["slot"]), int(r["lap"])) for r in rows}:
        rows.append({"session": str(session), "slot": int(slot), "lap": int(lap), **(note or {})})
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def records(directory: Path, *, sim: bool, by: str = "driver") -> dict[str, list[dict[str, Any]]]:
    """{layout: [best lap per driver (by="driver") or per car (by="car"), fastest first]}; "" is the
    layout of sessions without one. Laps without a car name have no car record.

    Every session file is read on each call: fine for a home track's few hundred sessions, a
    cache keyed on the files' mtime is the next step if it ever gets slow."""
    best: dict[tuple[str, str], dict[str, Any]] = {}
    skip = excluded(directory)
    for path in sorted(Path(directory).glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            for lap in _human_laps(doc, sim=sim):
                who = name_key(lap["car"] if by == "car" else lap["name"])
                if not who or (str(lap["session"]), lap["slot"], lap["lap"]) in skip:
                    continue
                key = (lap["layout"], who)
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
            "slot": slot, "lap": lap.get("lap"),
        }
