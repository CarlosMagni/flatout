"""The RaceLab adapter: the ONLY module of trackloc that talks to RaceLab.

It turns RaceLab into the three seams of the pipeline:

- inputs: RaceLab events and state become plain dicts on the host clock (`start_inputs`):
  `crossing` {t, slot, sector, cu_ts} (`t` = the server's `time.monotonic()` when it emitted the
  event: same machine, same clock) and `throttle` {t, slot, applied} (on every change of the
  throttle the CU applies to a bot);
- sink: `set_track(geometry)` and `publish(t, cars)` map to `track.set` / `track.positions`;
- control (for `map` and the `identify` roll call): claim / act / unclaim / estop, the session and `status()`,
  for `drive.DiscoveryDriver` and `identify.RollCall`.

Built on `racelab.client.SyncClient` (a background thread owns the connection), so every method
can be called from any thread. Dependency direction: trackloc imports RaceLab, never the reverse.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from racelab.client import DEFAULT_URL, Event, RaceLabError, SyncClient

__all__ = ["RaceLabLink", "DEFAULT_URL", "RaceLabError"]


logger = logging.getLogger(__name__)


class RaceLabLink:
    def __init__(self, url: str = DEFAULT_URL, name: str = "camera", token: str | None = None,
                 fusion_url: str | None = None) -> None:
        # fusion_url (e.g. http://127.0.0.1:8140/camera): the positions go to a fusion add-on as one
        # measurement among others; it publishes the fused positions, and RaceLab keeps its own map
        self.fusion_url = fusion_url
        self._was_human: set[int] = set()  # slots set to bot only for a claim
        self._fusion_err = 0.0
        self.url, self.name, self.token = url, name, token
        self.client: SyncClient | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._applied: dict[int, int | None] = {}
        self._unsub: list[Callable[[], None]] = []
        self.raw: Callable[[str, str, Any, float | None], None] | None = None  # recorder hook for raw data

    def connect(self) -> RaceLabLink:
        self.client = SyncClient.connect(self.url, agent=self.name, state_hz=20.0, token=self.token)
        return self

    def close(self) -> None:
        self._stop.set()
        for u in self._unsub:
            u()
        if self.client is not None:
            self.client.close()
        if self._thread:
            self._thread.join(3)

    # ------------------------------------------------------------------ inputs

    def start_inputs(self, put: Callable[[dict[str, Any]], None]) -> None:
        """Push `crossing` and `throttle` dicts to `put` (must return fast)."""
        assert self.client is not None
        client = self.client

        def on_event(ev: Event) -> None:
            if self.raw:
                self.raw("event", ev.name, ev.data, ev.t)
            if ev.name == "crossing" and "cu_ts" in ev.data:
                put({"type": "crossing", "t": ev.t, "slot": ev.data["slot"], "sector": ev.data.get("sector", 1),
                     "cu_ts": ev.data["cu_ts"]})

        self._unsub.append(client.on_event("*", on_event))

        def states() -> None:
            while not self._stop.is_set():
                try:
                    st = client.wait_state(timeout=2.0)
                except TimeoutError:
                    continue
                except ConnectionError:
                    return
                if self.raw:
                    self.raw("state", "state", _slim(st), st.get("t"))
                for bot in st.get("bots") or []:
                    slot, applied = bot["slot"], bot.get("applied") if bot.get("active") else None
                    if applied != self._applied.get(slot):  # unknown = a human holds the controller (None)
                        put({"type": "throttle", "t": st.get("t", 0.0), "slot": slot, "applied": applied})
                    self._applied[slot] = applied

        self._thread = threading.Thread(target=states, name="trackloc-state", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------------ sink

    def set_track(self, geometry: dict[str, Any]) -> None:
        assert self.client is not None
        if self.fusion_url:
            return  # the fusion add-on publishes, against RaceLab's own (assembled) map
        self.client.set_track(geometry)

    def publish(self, t: float, cars: list[dict[str, Any]]) -> None:
        assert self.client is not None
        if not self.fusion_url:  # RaceLab publishes the fields it knows: the time stamps are for the fusion
            self.client.send_positions([{k: v for k, v in c.items() if k not in ("t", "cu_ts")} for c in cars])
            return
        body: dict[str, Any] = {"cars": cars}
        if cars and all("t" in c for c in cars):
            body["t"] = max(c["t"] for c in cars)
            # the fusion add-on places the fix in time from its age when sent (no shared clock needed)
            body["age_ms"] = round(max(0.0, time.monotonic() - body["t"]) * 1000, 1)
        req = urllib.request.Request(self.fusion_url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(req, timeout=0.2).close()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if time.monotonic() - self._fusion_err > 5:  # say it, not 30 times a second
                self._fusion_err = time.monotonic()
                logger.warning("fusion add-on unreachable at %s: %s", self.fusion_url, e)

    def clear_track(self) -> None:
        if self.client is not None and not self.client.closed:
            self.client.clear_track()

    # ------------------------------------------------------------------ the drawn circuit

    def track_plan(self) -> dict[str, Any] | None:
        """The circuit drawn in RaceLab's track editor (`meta.track`, source "layout": normalised shape, `length_m`,
        `lane_offset`, finish, changers...), or None: no layout assembled, a virtual CU, or a shape a connector declared."""
        assert self.client is not None
        track = self.client.request("meta").get("track")
        return track if track and track.get("source") == "layout" else None

    # ------------------------------------------------------------------ garage

    def garage(self) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """(`meta.drivers`, {car name: photo data URL}) from RaceLab's garage: `garage.list`, then `garage.get`
        for each car that has a photo."""
        assert self.client is not None
        drivers = self.client.request("meta").get("drivers") or []
        photos = {}
        for car in self.client.request("garage.list"):
            if car.get("has_photo"):
                photos[car["name"]] = self.client.request("garage.get", name=car["name"]).get("photo") or ""
        return drivers, photos

    # ------------------------------------------------------------------ control (map)

    def ensure_session(self) -> bool:
        """Make sure crossings count: they are only reported while a session is running. Starts a
        practice session if none is; returns True if it did (so `stop_session` ends it)."""
        assert self.client is not None
        state = self.client.state.get("session", {}).get("state", "idle")
        if state in ("running", "finishing", "paused"):
            return False
        if state not in ("idle", "grid", "finished"):
            raise RaceLabError(f"a session is in state {state!r}: end it first")
        self.client.setup(type="practice")
        self.client.start()
        return True

    def stop_session(self) -> None:
        assert self.client is not None
        self.client.stop()
        self._hand_back()

    def claim(self, slot: int, free: bool = False) -> None:
        """`free=True`: allowed to drive outside a session (the roll call, which refuses while one runs).
        RaceLab only lets software drive a slot set to bot (`driven_by`): a human slot is set to bot
        for the claim and handed back as human by `unclaim`."""
        assert self.client is not None
        state = self.client.request("state") or {}
        if (state.get("driven_by") or ["human"] * 8)[slot] != "bot":
            self.client.request("drivers.update", drivers=[{"slot": slot, "driven_by": "bot"}])
            self._was_human.add(slot)
        self.client.claim(slot, free)

    def status(self) -> dict[str, Any]:
        """What a roll call checks before it moves a car, from the last state RaceLab sent:
        `session` (idle, grid, running, ...), `estop` (bool), `link` (CU link state), `mode`."""
        assert self.client is not None
        st = self.client.state
        return {"session": st.get("session", {}).get("state", "idle"), "estop": bool(st.get("estop")),
                "link": st.get("link", {}).get("state"), "mode": st.get("mode")}

    def act(self, slot: int, throttle: int | None = None, lane: bool = False) -> None:
        assert self.client is not None
        self.client.act(slot, throttle, lane)

    def unclaim(self, slot: int) -> None:
        assert self.client is not None
        self.client.unclaim(slot)
        self._hand_back()

    def _hand_back(self) -> None:
        """Slots set to bot only for a claim go back to their controller (once no session runs:
        RaceLab locks who drives what during one; stop_session tries again). Never under E-STOP: the
        slot then stays a bot at throttle 0, handing it back is a human decision (bot-protocol.md)."""
        if self._was_human and (self.client.request("state") or {}).get("estop"):
            return
        for slot in sorted(self._was_human):
            try:
                self.client.request("drivers.update", drivers=[{"slot": slot, "driven_by": "human"}])
                self._was_human.discard(slot)
            except RaceLabError:
                pass

    def estop(self) -> None:
        assert self.client is not None
        self.client.estop()


def _slim(state: dict[str, Any]) -> dict[str, Any]:
    """The part of a state snapshot worth recording (positions of other connectors excluded)."""
    return {"t": state.get("t"), "session": {k: state.get("session", {}).get(k) for k in ("state", "type", "id")},
            "estop": state.get("estop"), "link": {k: state.get("link", {}).get(k) for k in ("state", "transport")},
            "bots": [{k: b.get(k) for k in ("slot", "active", "driver", "throttle", "requested", "applied", "gate", "agent")}
                     for b in state.get("bots") or []],
            "cars": [{k: c.get(k) for k in ("slot", "laps", "last_ms", "best_ms", "since_cross_ms", "controller")}
                     for c in state.get("cars") or []],
            "positions": state.get("positions")}
