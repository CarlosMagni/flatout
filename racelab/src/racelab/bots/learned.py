"""What a bot learned about a track with a car, kept between sessions.

One small JSON file per (layout, car) in <data dir>/bots/learned/<layout>__<car>.json, written
atomically: {layout, car, saved (epoch), profile: the pilot's `export_learned()`}. The pilot decays
its confidence by the time since `saved` when it reloads (bots/profiles.py); limits are kept.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _safe(text: str) -> str:
    return re.sub(r"[^\w.-]+", "_", text.strip().casefold()).strip("_")[:40] or "default"


class LearnedStore:
    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)

    def path(self, layout: str, car: str) -> Path:
        return self.folder / f"{_safe(layout)}__{_safe(car)}.json"

    def load(self, layout: str, car: str) -> dict[str, Any] | None:
        try:
            doc = json.loads(self.path(layout, car).read_text(encoding="utf-8"))
            return doc if isinstance(doc, dict) and isinstance(doc.get("profile"), dict) else None
        except (OSError, ValueError):
            return None

    def save(self, layout: str, car: str, profile: dict[str, Any], *, now: float | None = None) -> None:
        doc = {"layout": layout, "car": car, "saved": time.time() if now is None else now, "profile": profile}
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.folder, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f, separators=(",", ":"))
            os.replace(tmp, self.path(layout, car))
        except OSError:
            logger.warning("learned corners not saved", exc_info=True)

    def forget(self, layout: str, car: str) -> bool:
        try:
            self.path(layout, car).unlink()
            return True
        except OSError:
            return False
