"""Full debug log: everything RaceLab receives and sends, to replay a problem afterwards.

One JSON line per entry in `<data_dir>/debug/<start time>.jsonl`:

- `op`: every command (UI, REST, agents): client, arguments, result or error, duration;
- `event`: every event pushed to the clients (laps, log lines, track, bots…);
- `state`: the full state, at most `STATE_HZ` times a second;
- `raw`: every frame to and from the CU (and the controller interface).

Off by default, switched on in Settings and kept across restarts. Long texts (a photo, a
firmware image) are cut to `MAX_TEXT` characters. A file closes at `MAX_FILE` bytes and a new
one starts; only the `KEEP` latest files are kept.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

MAX_TEXT = 2000
MAX_FILE = 50 * 1024 * 1024
KEEP = 10
STATE_HZ = 2.0


def _trim(value: Any) -> Any:
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT else f"{value[:200]}… ({len(value)} chars)"
    if isinstance(value, dict):
        return {k: _trim(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_trim(v) for v in value[:500]] + ([f"… ({len(value)} items)"] if len(value) > 500 else [])
    return value


class DebugLog:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.path: Path | None = None
        self._file = None
        self._state_at = 0.0

    @property
    def on(self) -> bool:
        return self._file is not None

    def start(self) -> None:
        if self._file is None:
            self._open()

    def stop(self) -> None:
        if self._file is not None:
            self._file.close()
        self._file = None

    def status(self) -> dict[str, Any]:
        size = self.path.stat().st_size if self.path and self.path.exists() else 0
        return {"on": self.on, "path": str(self.path) if self.path else None, "bytes": size,
                "folder": str(self.folder)}

    def write(self, kind: str, **data: Any) -> None:
        if self._file is None:
            return
        line = json.dumps({"t": round(time.time(), 4), "kind": kind, **_trim(data)}, ensure_ascii=False, default=str)
        self._file.write(line + "\n")
        if self._file.tell() > MAX_FILE:
            self._open()

    def broadcast(self, msg: dict[str, Any]) -> None:
        """A message sent to the clients (subscribed like one)."""
        kind = msg.get("type")
        if kind == "state":
            now = time.monotonic()
            if now - self._state_at < 1 / STATE_HZ:
                return
            self._state_at = now
            self.write("state", data=msg.get("data"))
        elif kind == "event":
            self.write("event", name=msg.get("name"), data=msg.get("data"))
        else:
            self.write(kind or "other", **{k: v for k, v in msg.items() if k != "type"})

    def _open(self) -> None:
        self.stop()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / f"{time.strftime('%Y%m%d-%H%M%S')}.jsonl"
        self._file = self.path.open("a", encoding="utf-8", buffering=1)  # line-buffered: survives a crash
        for old in sorted(self.folder.glob("*.jsonl"))[:-KEEP]:
            old.unlink(missing_ok=True)
