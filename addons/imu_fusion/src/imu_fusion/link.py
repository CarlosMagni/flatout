"""The RaceLab connector: map + crossings + state in, `track.positions` (20 Hz) and the card out."""

from __future__ import annotations

import asyncio
import logging
import time

from racelab.client import Event, RaceLabClient, RaceLabError

from .hub import Hub
from .sources import RaceLabSource

log = logging.getLogger(__name__)


def ws_url(url: str) -> str:
    """http://127.0.0.1:8130 -> ws://127.0.0.1:8130/ws (a ws:// URL is kept)."""
    if url.startswith(("ws://", "wss://")):
        return url
    return url.replace("https://", "wss://").replace("http://", "ws://").rstrip("/") + "/ws"


class Connector:
    def __init__(self, hub: Hub, url: str, ui_url: str, token: str | None = None, name: str = "IMU",
                 lines: RaceLabSource | None = None) -> None:
        self.hub, self.url, self.ui_url, self.token, self.name = hub, ws_url(url), ui_url, token, name
        self.lines = lines  # the IMU receiver's lines, from RaceLab's radio network
        self.state = "connecting"
        self.error: str | None = None

    def status_line(self) -> str:
        if self.hub.tm is None:
            return "waiting for the map"
        cars, now = self.hub.cars.values(), time.monotonic()
        return f"{sum(1 for c in cars if c.locked)} cars, {sum(1 for c in cars if c.imu_active(now))} with IMU"

    async def run(self) -> None:
        while True:
            try:
                await self._session()
            except (ConnectionError, OSError, TimeoutError, RaceLabError) as e:
                self.state, self.error = "disconnected", str(e)
            await asyncio.sleep(2)

    async def _session(self) -> None:
        hub = self.hub
        c = await RaceLabClient.connect(self.url, agent="imu", state_hz=20.0, token=self.token)
        try:
            self.state, self.error = "connected", hub.set_map((c.meta or {}).get("track"))

            def on_event(ev: Event) -> None:
                if ev.name == "crossing" and "slot" in ev.data:
                    now = time.monotonic()
                    t = ev.t if abs(ev.t - now) < 2.0 else now  # same machine, same clock; else arrival time
                    hub.crossing(ev.data["slot"], ev.data.get("sector", 1), t, ev.data.get("cu_ts"))
                elif ev.name == "cu_lane" and "slot" in ev.data:
                    hub.cu_lane(ev.data["slot"], ev.data.get("sensor", 0))
                elif ev.name == "session":
                    hub.session(ev.data.get("state"))
                elif ev.name == "track":
                    self.error = hub.set_map((ev.data or {}).get("geometry"))

            c.on_event("*", on_event)
            if self.lines is not None:
                c.on_event("radio.lines", lambda ev: self.lines.feed(ev.data.get("lines") or []))
                await c.request("subscribe", radio=True)
            await c.set_connector(self.name, self.ui_url, self.status_line())
            period, last_card = 1.0 / hub.p.publish_hz, time.monotonic()
            while not c.closed:
                now = time.monotonic()
                hub.set_state(c.state)
                cars = hub.tick(now)
                if cars:
                    try:
                        await c.send_positions(cars)
                        self.error = None
                    except RaceLabError as e:  # e.g. the virtual CU owns the track
                        self.error = str(e)
                if now - last_card > 2.0:
                    last_card = now
                    await c.set_connector(self.name, self.ui_url, self.status_line())
                await asyncio.sleep(max(0.0, period - (time.monotonic() - now)))
            raise ConnectionError("RaceLab connection closed")
        finally:
            await c.close()
