"""The RaceLab connector: map + crossings + state in, `track.positions` (20 Hz) and the card out; each car's
measured physics to RaceLab's garage (`GarageSync`)."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.metadata
import json
import logging
import time
from pathlib import Path

from racelab import calibration
from racelab.client import Event, RaceLabClient, RaceLabError

from . import params as params_mod
from .hub import Hub
from .physics import SCHEMA, decay, figures, merge, new_state, seed_state, summary
from .sources import SAME_CLOCK_S, RaceLabSource

log = logging.getLogger(__name__)
ADDON = "imu"  # this add-on's plugin id (plugin.json): the garage shows its name and whether it runs
SECTION = "physics"
PUSH_S = 180.0  # the cars' physics go to the garage this often while driving, and at the end of each session
SEED_DIR = params_mod.PATH.parents[1] / "cars" / "physics"  # tools/car_physics.py's files, the first state of a car
MEASURED = "Physique mesurée"  # the notes paragraph the profile lived in before it had a garage section


def without_measured(notes: str) -> str:
    """A car's notes without the paragraph (to the next blank line) that held its measured physics."""
    return "\n\n".join(p for p in notes.split("\n\n") if not p.lstrip().startswith(MEASURED)).strip()


class GarageSync:
    """Each car's physics state between this add-on and RaceLab's garage (section "physics"): read once per car
    (seeded from SEED_DIR if the garage has none: once, then the car's notes lose their old paragraph), then what is
    measured is added to it and written back with the rev it was read at. A refused write (stale: someone else wrote)
    reads the section again; what was measured waits for the next push."""

    def __init__(self, hub: Hub, ui_url: str, seed_dir: Path = SEED_DIR) -> None:
        self.hub, self.ui_url, self.seed_dir = hub, ui_url, seed_dir
        self.base: dict[str, tuple[dict, int | None]] = {}  # car (case aside) -> (state stored, its rev)
        self.waiting: dict[str, dict] = {}  # car -> measured, not stored yet
        self.lock = asyncio.Lock()
        try:
            self.version = importlib.metadata.version("imu-fusion")
        except importlib.metadata.PackageNotFoundError:
            self.version = ""

    async def start(self, c: RaceLabClient, cars: list[str]) -> None:
        """Every garage car: its physics read, or seeded and written now."""
        async with self.lock:
            for car in cars:
                with contextlib.suppress(RaceLabError, TimeoutError):
                    if await self._load(c, car):
                        await self._write(c, car)

    async def push(self, c: RaceLabClient) -> None:
        async with self.lock:
            for car, d in self.hub.physics.take().items():
                self.waiting[car] = merge(self.waiting.get(car) or new_state(), d)
            for car in list(self.waiting):
                try:
                    if car.casefold() not in self.base:
                        await self._load(c, car)
                    await self._write(c, car)
                except RaceLabError as e:  # not in the garage (yet), stale, an old RaceLab: kept for the next push
                    log.info("physics of %s not stored: %s", car, e)

    async def _load(self, c: RaceLabClient, car: str) -> bool:
        """-> True when the car was seeded (to be written at once)."""
        sec = await c.request("garage.physics", name=car, state=True)
        state = (sec or {}).get("state")
        if isinstance(state, dict) and state.get("schema") == SCHEMA:
            self.base[car.casefold()] = (state, sec["rev"])
            return False
        seed = None
        path = next((p for p in self.seed_dir.glob("*.json") if p.stem.casefold() == car.casefold()), None)
        if (sec or {}).get("rev") is None and path is not None:  # never written: seeded (once)
            with contextlib.suppress(OSError, ValueError):
                seed = seed_state(json.loads(path.read_text(encoding="utf-8")))
        self.base[car.casefold()] = (seed or new_state(), (sec or {}).get("rev"))
        return seed is not None

    async def _write(self, c: RaceLabClient, car: str) -> None:
        key = car.casefold()
        base, rev = self.base[key]
        state = decay(merge(base, self.waiting.get(car) or new_state()))
        data = {"human": None, "bot": None, **figures(state)}  # a kind without passes: none stored either
        try:
            head = await c.request("garage.section.set", name=car, section=SECTION, addon=ADDON, version=self.version,
                                   ui_url=self.ui_url, base_rev=rev, summary=summary(data), data=data, state=state)
        except RaceLabError as e:
            if str(e).startswith("stale"):
                self.base.pop(key, None)
            raise
        self.base[key] = (state, head["rev"])
        self.waiting.pop(car, None)
        if rev is None and base.get("seed"):  # just seeded: the notes no longer hold the profile
            doc = await c.request("garage.get", name=car)
            notes = without_measured(doc.get("notes") or "")
            if notes != (doc.get("notes") or ""):
                await c.request("garage.save", name=doc["name"], scale=doc["scale"], photo=doc.get("photo"),
                                driver=doc.get("driver"), notes=notes)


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
        self.garage = GarageSync(hub, ui_url)
        self._c: RaceLabClient | None = None
        self._tasks: set[asyncio.Task] = set()

    def _bg(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def flush(self) -> None:
        """What was measured, to the garage now (the add-on is stopping)."""
        if self._c is not None and not self._c.closed:
            await self.garage.push(self._c)

    def status_line(self) -> str:
        if self.hub.tm is None:
            return "waiting for the map"
        cars, now = self.hub.cars.values(), time.monotonic()
        heard = f", {sum(1 for c in cars if c.ear is not None)} by ear" if self.hub.model is not None else ""  # (ear.py)
        return f"{sum(1 for c in cars if c.locked)} cars, {sum(1 for c in cars if c.imu_active(now))} with IMU{heard}"

    async def _sheets(self, c: RaceLabClient) -> None:
        """Every garage car's calibration sheet, to the hub."""
        sheets = {}
        try:
            for car in await c.request("garage.list"):
                if (car["sections"].get(calibration.SECTION) or {}).get("rev") is not None:
                    sheets[car["name"]] = (await c.request("garage.section", name=car["name"], section=calibration.SECTION))["data"]
        except (RaceLabError, TimeoutError) as e:  # the sheets in use stay
            log.warning("calibration sheets not read: %s", e)
            return
        self.hub.use_sheets(sheets)

    async def run(self) -> None:
        while True:
            try:
                await self._session()
            except (ConnectionError, OSError, TimeoutError, RaceLabError) as e:
                self.state, self.error = "disconnected", str(e)
            except Exception as e:  # a fault of ours: told, and started again; ended here, no car had a place any more, and nothing said so
                log.exception("the connection to RaceLab starts again")
                self.state, self.error = "disconnected", f"{type(e).__name__}: {e}"
            await asyncio.sleep(2)

    async def _session(self) -> None:
        hub = self.hub
        c = await RaceLabClient.connect(self.url, agent="imu", state_hz=20.0, token=self.token)
        self._c = c
        try:
            self.state, self.error = "connected", hub.set_map((c.meta or {}).get("track"))
            meta = c.meta or {}
            hub.physics.use_drivers(meta.get("drivers") or [])
            self._bg(self._sheets(c))
            self._bg(self.garage.start(c, [g["name"] for g in meta.get("garage") or [] if isinstance(g, dict) and g.get("name")]))

            def on_event(ev: Event) -> None:
                if ev.name == "crossing" and "slot" in ev.data:
                    now = time.monotonic()
                    t = ev.t if abs(ev.t - now) < SAME_CLOCK_S else now  # same machine, same clock; else arrival time
                    hub.crossing(ev.data["slot"], ev.data.get("sector", 1), t, ev.data.get("cu_ts"))
                elif ev.name == "cu_lane" and "slot" in ev.data:
                    hub.cu_lane(ev.data["slot"], ev.data.get("sensor", 0))
                elif ev.name == "short_circuit":
                    now = time.monotonic()
                    hub.short_circuit(ev.t if abs(ev.t - now) < SAME_CLOCK_S else now)
                elif ev.name == "session":
                    hub.session(ev.data.get("state"))
                    if ev.data.get("state") == "grid":  # a sheet may have been measured since
                        self._bg(self._sheets(c))
                    if ev.data.get("state") in ("finished", "idle"):  # a session ended: its physics to the garage
                        self._bg(self.garage.push(c))
                elif ev.name == "lap" and "slot" in ev.data:
                    hub.physics.lap(ev.data["slot"], ev.data.get("ms"))
                elif ev.name == "track":
                    self.error = hub.set_map((ev.data or {}).get("geometry"))

            c.on_event("*", on_event)
            if self.lines is not None:
                c.on_event("radio.lines", lambda ev: self.lines.feed(ev.data.get("lines") or []))
                await c.request("subscribe", radio=True)
            await c.set_connector(self.name, self.ui_url, self.status_line())
            period, last_card = 1.0 / hub.p.publish_hz, time.monotonic()
            last_push = last_card
            while not c.closed:
                now = time.monotonic()
                if now - last_push > PUSH_S:
                    last_push = now
                    self._bg(self.garage.push(c))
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
            self._c = None
            await c.close()
