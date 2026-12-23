"""Everything a session said, kept for offline tuning (IMU fusion, bots), next to its session file.

For session `<id>`, in the sessions folder, gzipped like `<id>-radio.txt.gz`:

- `<id>-radio.txt`: `<host wall time> [<rx monotonic time>, '<hub line>']`, every line the radio hubs forwarded
  (IMU `I,` samples ~100 Hz a car, `N,` numbers without a sample, H/Q/L health), and, with the hub it is from
  (0 the hub, 1 the listener) after the letter, how strongly each packet was heard (`R,`), each car's vitals once a second
  (`V,`) and the channel of its packets if record_channel asks for it (`P,`): the hub's lines of firmware/esp32/README.md;
- `<id>-events.jsonl`: `{"wall", "mono", "t", "name", "data"}`, every RaceLab event (crossing, lap, cu_lane, pit,
  session, bot, estop, link, bot_tx ...);
- `<id>-state.jsonl`: `{"wall", "mono", "cars", "session", "driven_by", "positions", "bots", "link", "estop",
  "radio"}` at 10 Hz (`radio`: the devices and their hello info, once a second).

Same line formats as the external recorder of 2026-12-20, so addons/imu_fusion/tools/replay_eval.py reads them
after `gunzip -k` (base = `<sessions>/<id>`). Callers only format a string and queue it; one thread compresses and
writes, flushes (a gzip sync flush: readable up to there if RaceLab dies) every FLUSH_S, and drops what comes in
when it cannot keep up. About 70 MB an hour with 4 cars, 110 with their channel at both hubs; a session stops recording radio and state at MAX_BYTES
(events go on: they are tiny).
"""

from __future__ import annotations

import gzip
import json
import logging
import queue
import threading
import time
from pathlib import Path
from typing import Any, Iterable

logger = logging.getLogger(__name__)

FLUSH_S = 1.0
STATE_S = 0.1
RADIO_STATE_S = 1.0
MAX_BYTES = 400 * 1024 * 1024  # compressed, per session: ~6 h with 4 cars
MAX_QUEUE = 200_000  # lines waiting for the writer: past it (stuck disk) new ones are dropped
KINDS = ("radio.txt", "events.jsonl", "state.jsonl")


class SessionTrace:
    def __init__(self, directory: Path, *, max_bytes: int = MAX_BYTES, flush_s: float = FLUSH_S) -> None:
        self._dir = Path(directory)
        self._max_bytes = max_bytes
        self._flush_s = flush_s
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._last_state = 0.0
        self._last_radio = 0.0
        self.active = False

    def begin(self, session_id: str) -> None:
        self.end()
        self._dir.mkdir(parents=True, exist_ok=True)
        self._q = queue.SimpleQueue()
        self._last_state = self._last_radio = 0.0
        self.active = True
        self._thread = threading.Thread(target=self._run, args=(self._q, session_id), name="racelab-trace", daemon=True)
        self._thread.start()

    def end(self) -> None:
        """Stop and wait for the writer to have written everything (a second at most)."""
        if self._thread is None:
            return
        self.active = False
        self._q.put(None)
        self._thread.join(10)
        self._thread = None

    # -- producers (event loop): format, queue, never block
    def _put(self, kind: int, text: str) -> None:
        if self.active and self._q.qsize() < MAX_QUEUE:
            self._q.put((kind, text))

    def radio(self, lines: Iterable[Any]) -> None:
        wall = time.time()
        self._put(0, "".join(f"{wall:.4f} {list(ln)}\n" for ln in lines))

    def event(self, name: str, data: Any, t: float) -> None:
        self._put(1, json.dumps({"wall": time.time(), "mono": time.monotonic(), "t": t, "name": name, "data": data},
                                default=str) + "\n")

    def state_due(self, now: float) -> bool:
        return self.active and now - self._last_state >= STATE_S

    def state(self, snap: dict[str, Any], now: float) -> None:
        """`snap`: the app's snapshot. Key order matters to replay_eval (`mono` first, `bots` early)."""
        self._last_state = now
        link = snap.get("link") or {}
        doc = {"wall": time.time(), "mono": now, "cars": snap.get("cars"), "session": snap.get("session"),
               "driven_by": snap.get("driven_by"), "positions": snap.get("positions"), "bots": snap.get("bots"),
               "link": {k: link.get(k) for k in ("state", "transport", "loss_pct", "rtt_p50_ms", "rtt_p95_ms",
                                                   "timeouts", "bot_transport")},
               "estop": snap.get("estop")}
        if now - self._last_radio >= RADIO_STATE_S:
            self._last_radio = now
            doc["radio"] = snap.get("radio")
        self._put(2, json.dumps(doc, default=str) + "\n")

    # -- writer thread
    def _run(self, q: queue.SimpleQueue, session_id: str) -> None:
        files = []
        try:
            for kind in KINDS:
                raw = open(self._dir / f"{session_id}-{kind}.gz", "ab")  # append: a reused id keeps both
                files.append((raw, gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=3)))
        except OSError:
            logger.exception("session trace: cannot open files")
            for raw, _ in files:
                raw.close()
            self._drain(q)
            return
        full = False
        next_flush = time.monotonic() + self._flush_s
        try:
            while True:
                try:
                    item = q.get(timeout=self._flush_s)
                except queue.Empty:
                    item = ()
                if item is None:
                    break
                if item and (not full or item[0] == 1):
                    files[item[0]][1].write(item[1].encode("utf-8"))
                if time.monotonic() >= next_flush:
                    next_flush = time.monotonic() + self._flush_s
                    for raw, gz in files:
                        gz.flush()
                        raw.flush()
                    if not full and sum(raw.tell() for raw, _ in files) > self._max_bytes:
                        full = True
                        logger.warning("session trace: %s MB reached, radio and state no longer recorded",
                                       self._max_bytes // 2**20)
        except OSError:
            logger.exception("session trace: write failed, recording stopped")
            self.active = False
            self._drain(q)
        finally:
            for raw, gz in files:
                try:
                    gz.close()
                    raw.close()
                except OSError:
                    pass

    @staticmethod
    def _drain(q: queue.SimpleQueue) -> None:
        while q.get() is not None:
            pass
