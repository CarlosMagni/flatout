"""RaceLabApp: wires together the CU link, the race engine, the bots and the API.

Everything that is not CU I/O runs in the asyncio loop: the link thread's
messages are brought back into it with `call_soon_threadsafe`.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import importlib
import inspect
import logging
import re
import subprocess
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from . import __version__, update
from .bots.learned import LearnedStore
from .bots.manager import MANUAL_DEADMAN_S, BotManager
from .bots.reference import ReferenceRecorder, ReferenceStore
from .bots.profiles import PROFILE_LABELS, PROFILES, load_extensions
from .config import BOT_SOURCES, DEFAULT_NAMES, DRIVEN_BY, Config, ConfigError, apply_connection_choice, check_layout_rule, save_overrides
from .cu.firmware import FirmwareLibrary, FirmwareUpdate, ImageError, build_images, can_build, image_fits, missing_images
from .cu.link import CULink
from .drive import ControllerInterface, SerialInterface, bluetooth, interface_ports
from .events import (
    BOT_SLOTS,
    BUTTON_BRAKE,
    BUTTON_CODE,
    BUTTON_FUEL,
    BUTTON_PACE,
    BUTTON_SPEED,
    BUTTON_START,
    C_SLOTS,
    BotSent,
    FirmwareProgress,
    LinkState,
    CuLane,
    LinkStats,
    InterfaceState,
    RawFrame,
    StatusMsg,
    TimerMsg,
)
from .errors import OpError
from .hwtest import HwTestBench
from .race.engine import RaceEngine
from .race.modes import SESSION_TYPES, SessionSettings
from .race.recorder import SessionRecorder
from .race.trace import SessionTrace
from .race.records import exclude, name_key, records
from .race.tower import TowerManager
from .debuglog import DebugLog
from .plugin_api import PluginAPI
from .plugins import PluginRunner, discover as discover_plugins
from .radio import Radio
from .radio.ota import OtaError
from .tts import Tts
from .assembler import AssemblerError, LayoutStore, build as build_layout, catalog as piece_catalog
from .garage import GarageStore, section_head
from .track import TrackError, TrackFeed, normalize_geometry

logger = logging.getLogger(__name__)

TICK_S = 0.05
PAGE_GONE_S = 10.0  # the page of a car driven by hand is closed for this long: not being loaded again, the car is its controller's
BUTTONS = {
    "pace": BUTTON_PACE, "start": BUTTON_START, "speed": BUTTON_SPEED,
    "brake": BUTTON_BRAKE, "fuel": BUTTON_FUEL, "code": BUTTON_CODE,
}
IDLE_STATES = ("idle", "grid", "finished")
# who drives a car, in one word (`state.who`, `car.drive`)
WHO = {"carrera": None, "hand": "manual", "computer": "profile", "program": "api", "nobody": None}  # -> the bot slot's driver
# car programming (J word, command = word number): docs/protocol.md §3
CAR_WORDS = {"speed": 0, "brake": 1, "fuel": 2}
# the car live on the track: set a level with the CU keys (hardware 8 ignores the J word).
# The manual: one press opens the display (shows the level), each further press steps it
# (levels 1..10, upward, 10 wraps to 1), START validates and writes the car.
LIVE_LEVELS = 10
LIVE_PRESS_GAP_S = 0.5  # between two simulated CU key presses (car setup): 0.25 s risked a missed press; tune here
LIVE_FIELDS = ("speed", "brake", "fuel")


def live_walk_steps(level: int, current: int) -> int:
    """Key presses to walk the level ring (1..10) from `current` up to `level`."""
    if not 1 <= level <= LIVE_LEVELS or not 1 <= current <= LIVE_LEVELS:
        raise ValueError("level and current: 1..10")
    return (level - current) % LIVE_LEVELS
# during a flash, only these commands go through (reads + flash control)
FIRMWARE_SAFE_OPS = frozenset({
    "state", "meta", "log", "laps", "results", "sessions.list", "sessions.get", "records.get", "qualifying.last",
    "firmware.images", "firmware.status", "firmware.abort", "firmware.build_status", "cu.scan", "interface.scan", "interface.bt_scan",
    "track.set", "track.positions", "track.clear", "connector.set", "connector.clear",
    "debug.set", "debug.status", "radio.devices",
})
FIRMWARE_CONFIRM = "FLASH"
UPDATE_ERRORS = (OSError, RuntimeError, ValueError, subprocess.SubprocessError)  # offline, no git, GitHub down...
UPDATE_EVERY_S = 6 * 3600  # an app left running checks again this often
CODE_ID = update.code_id()  # the code this process loaded (commit or VERSION), read once at import
MAX_VOICE_TEXT = 200  # voice.say
CONNECTOR_LIMITS = {"name": 40, "ui_url": 300, "status": 80}


class _IdleLink:
    """Link when no CU is chosen: sends nothing, refuses whatever would have to go out."""

    state = "idle"
    version = None
    bots_supported = None
    updating = False
    holds = frozenset()
    trace = trace_polls = False

    def start(self) -> None: ...
    def stop(self, timeout: float = 0) -> None: ...
    def set_bot(self, slot, value) -> None: ...
    def lane(self, slot) -> None: ...
    def estop(self) -> None: ...
    def clear_estop(self) -> None: ...
    def resume_bots(self) -> None: ...
    def press(self, button, on_done=None) -> None: ...
    def reset_timer(self) -> None: ...
    def ignore(self, mask) -> None: ...
    def clrpos(self) -> None: ...
    def setpos(self, address, position) -> None: ...
    def setlap(self, lap) -> None: ...
    def bot_targets(self): return [None] * 6
    def bot_applied(self): return [None] * 6
    def unsafe_slots(self): return []
    def firmware_abort(self) -> None: ...
    def resume_heartbeat(self) -> None: ...
    def bench_cancel(self): return None
    bot_transport = None
    hb_paused = False

    def _refuse(self, *args, **kwargs):
        raise ValueError("no CU chosen: choose one in System → Connection")

    setword = send_raw = firmware_update = pause_heartbeat = bench = _refuse


class _DriveProxy:
    """What the bots see: the controller interface when one is set, else the CU link (C or B)."""

    def __init__(self, app: "RaceLabApp"):
        self._app = app

    def __getattr__(self, name: str):
        return getattr(self._app.interface or self._app.link, name)


class _LinkProxy:
    """What the engine and the tower see: always the current CU link."""

    def __init__(self, app: "RaceLabApp"):
        self._app = app

    def __getattr__(self, name: str):
        return getattr(self._app.link, name)


Broadcast = Callable[[dict[str, Any]], None]


class RaceLabApp:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.preferred_mode = cfg.app.mode  # what the user wants
        self.mode = "classic"  # what is in effect: advanced only with the bot firmware
        self.started_at = time.time()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.sim = None
        self._listeners: set[Broadcast] = set()
        self._raw_listeners: set[Broadcast] = set()
        self._ticker: asyncio.Task | None = None
        self.log: deque[dict[str, Any]] = deque(maxlen=200)
        self.link_info: dict[str, Any] = {
            "state": "connecting", "transport": cfg.connection.transport, "device": None,
            "version": None, "bots_supported": None, "bot_transport": None, "bot_module": None,
            "error": None, "rtt_ms": None, "rx_per_s": 0.0, "tx_per_s": 0.0, "bot_tx_per_s": 0.0, "queue": 0,
            # the controller interface (racelab/drive/), when one drives the bots instead of the CU
            "interface": None, "interface_kind": None, "interface_device": None, "interface_error": None,
            "interface_info": {}, "bot_source": cfg.connection.bot_source,
            "bot_slots": 6,  # slots the bots can take: 7 where the CU's C table drives car 7 too
        }
        self._cu_bots: tuple[bool | None, str | None, int] = (None, None, 6)  # what the CU link itself offers

        self._link_gen = 0
        self._iface_gen = 0
        self.link: Any = _IdleLink()
        self.interface: ControllerInterface | None = None
        self.request_quit: Callable[[], None] | None = None  # set by the launcher
        self.restart = False  # the launcher starts RaceLab again once it has stopped (after an update)
        # the last update check; `step` while an update runs (download, install, restart); `failed`: why the last one did not
        # work, `as_before`: the version of before is back
        self.update_info: dict[str, Any] | None = None
        self._updating: asyncio.Task[str] | None = None
        self.page_seen = False  # a page has connected since the launch (__main__.open_if_alone)
        self.clients: set[str] = set()  # the pages and agents connected now, by name (api/server.py)
        self.layouts = LayoutStore(cfg.data_path / "layouts")  # the track assembler's saved layouts
        self.garage = GarageStore(cfg.data_path / "garage")  # the cars, with their photos
        self._layout_plan, self._layout_geo = self._assembled_geometry()
        self._build_link()
        self._build_interface()
        self.cu = _LinkProxy(self)
        self.drive = _DriveProxy(self)
        self.tower = TowerManager(self.cu, enabled=cfg.tower.enabled,
                                  min_interval_s=cfg.tower.min_interval_ms / 1000)
        self.engine = RaceEngine(cfg.drivers, cfg.race, self.cu, tower=self.tower,
                                 on_event=self._on_engine_event)
        self.engine.too_fast = self._too_fast()
        load_extensions()  # the race brain, its pilots and their learning (addons/bots), when installed
        self.bots = BotManager(self.drive, cfg.safety, on_event=self._on_bot_event)
        self.bots.enabled = False
        self.bots.load_profiles(cfg.bots)
        # reference laps learnt from the people driving; the virtual CU's never mix with a real track's
        self.refs = ReferenceStore(cfg.data_path / "ai" / "references",
                                   lambda: ("sim:" if self.sim is not None else "") + self.cfg.layout)
        self.ref_rec = ReferenceRecorder()
        self.bots.references = self.refs.get
        self.bots.store = LearnedStore(cfg.data_path / "bots" / "learned")
        self.bots.layout = lambda: ("sim:" if self.sim is not None else "") + self.cfg.layout
        self.bots.car_of = lambda slot: next((d.car for d in self.cfg.drivers if d.slot == slot), "")
        self.bots.car_sections = lambda car: (self.garage.get(car) or {}).get("sections")  # what add-ons measured of it
        self.recorder = SessionRecorder(cfg.data_path / "sessions")
        self.trace = SessionTrace(cfg.data_path / "sessions")  # radio, events and state of the session (race/trace.py)
        self._trace_off: Callable[[], None] | None = None
        self._running = False  # between start() and stop(): a free trace may run outside sessions
        self._recording = False
        self._bot_slots: set[int] = set()  # slots the computer drove during the recorded session
        self.plugins = PluginRunner(discover_plugins(), cfg.data_path / "plugins", cfg.app.port, cfg.api.token or "",
                                    data_dir=cfg.data_path)
        self.tts = Tts(cfg.data_path)  # the natural voice (tts.py), optional
        self.ops = dict(self._ops)  # + the ops the python plugins register
        self.long_ops = set(LONG_OPS)
        self.plugin_apis: dict[str, PluginAPI] = {}
        self._plugin_broken: set[tuple[str, str]] = set()  # state / meta keys that raised once (logged once, then skipped)
        self._register_plugins()
        self.firmware_lib = FirmwareLibrary(cfg.data_path / "firmware")
        self.fw = FirmwareUpdate(self.firmware_lib, self._flash_cu, self._log, self._event)
        self.fw_build: dict[str, Any] = {"state": "idle", "log": ""}
        # the ESP32 radio network (radio/): the hub on USB, the cars' IMU nodes, later the CU's own
        self.radio = Radio(cfg.data_path / "radio", exclude=self._ports_in_use, notify=self._from_radio)
        self.radio.measure = {"listener": {1}, "both": {0, 1}}.get(cfg.record_channel, set())
        self.radio_build: dict[str, Any] = {"state": "idle", "log": ""}
        self._radio_listeners: set[Broadcast] = set()  # the IMU lines' subscribers (subscribe {radio: true})
        if self.sim is not None:
            self.sim.bot_images = self.firmware_lib.bot_line_digests()
        self.track_feed = TrackFeed()
        self._connectors: dict[str, dict[str, Any]] = {}  # agent name -> card (one per connection)
        self.hwtest = HwTestBench(self.cu, self.bots, self._hw_preconditions, safety=cfg.safety,
                                  folder=cfg.data_path / "hardware-tests", log=self._log, event=self._event)
        self.debug = DebugLog(cfg.data_path / "debug")  # full debug log (Settings), off by default
        self._debug_subs: list[Callable[[], None]] = []
        self.console_polls = False  # the System console asked for the polls too (console.trace)
        if cfg.debug_log:
            self._debug_switch(True)

    # ------------------------------------------------------------ transport

    def _build_link(self) -> None:
        """Create the link (and the virtual CU) from cfg.connection; does not start it."""
        self._link_gen += 1
        gen = self._link_gen
        transport, device, opener = self._make_opener()
        self.link_info.update(
            state="idle" if opener is None else "connecting", transport=transport, device=device,
            version=None, bots_supported=None, bot_transport=None, bot_module=None, error=None,
            rtt_ms=None)
        self._cu_bots = (None, None, 6)
        if opener is None:
            self.link = _IdleLink()
            return
        self.link = CULink(opener, transport=transport, device=device,
                           conn_cfg=self.cfg.connection, safety=self.cfg.safety,
                           emit=lambda msg: self._from_link(msg, gen))

    def _link(self) -> dict[str, Any]:
        """link_info as the clients get it; on the radio transport, with the hub and the CU node (`radio`)."""
        info = dict(self.link_info)
        if info["transport"] == "radio":
            info["radio"] = self.radio.cu_node()
        return info

    def _build_interface(self) -> None:
        """The controller interface from cfg.interface, if any (docs/controller-interface.md); does
        not start it. Next to a real CU only: the virtual CU drives its own cars."""
        self._iface_gen += 1
        gen = self._iface_gen
        port = self.cfg.interface.port
        on = bool(port) and self.link_info["transport"] in ("ble", "serial", "radio") \
            and self.cfg.connection.bot_source != "cu"  # "cu": the interface is ignored for bots
        self.interface = SerialInterface(
            port, self.cfg.safety, emit=lambda msg: self._from_link(msg, gen, "interface"),
            baud=self.cfg.interface.baud) if on else None
        self.link_info.update(interface="connecting" if on else None, interface_kind="serial" if on else None,
                              interface_device=port or None, interface_error=None, interface_info={})
        self._sync_bots_info()

    def _sync_bots_info(self) -> None:
        """Bots available, and how: through the controller interface when one is set, else the CU's own."""
        if self.interface is not None:
            self.link_info.update(bots_supported=True, bot_transport="I", bot_slots=6)
        else:
            self.link_info.update(zip(("bots_supported", "bot_transport", "bot_slots"), self._cu_bots))

    def _tell_bots(self, st: LinkState) -> None:
        by_hand = self._by_hand()
        self.bots.on_link(st)
        for d in self.cfg.drivers:
            if d.slot in by_hand - self._by_hand():  # car 7, on another CU: not the computer's once this one is back
                d.driven_by = "human"

    def _bots_link_changed(self) -> None:
        self._tell_bots(LinkState(self.link_info["state"], self.link_info["transport"] or "none",
                                  bots_supported=self.link_info["bots_supported"], bot_slots=self.link_info["bot_slots"]))
        self._apply_mode()
        self._sync_driven_by()

    def _make_opener(self):
        c = self.cfg.connection
        if c.transport == "none":
            return "none", None, None
        if c.transport == "sim":
            from .sim import Simulator

            from .sim.track import Track

            # the layout in use was assembled: the virtual CU drives on that plan
            self.sim = Simulator(self.cfg.sim, track=Track(plan=self._layout_plan, grip=self.cfg.sim.grip) if self._layout_plan else None)
            for slot, saved in self.cfg.car_settings.items():  # the cars keep what was programmed
                if slot.isdigit() and int(slot) < len(self.sim.cars):
                    for key, attr in (("speed", "speed"), ("brake", "brake"), ("fuel", "tank")):
                        if key in saved:
                            setattr(self.sim.cars[int(slot)], attr, saved[key])
            return "sim", "Virtual CU", self.sim.connect
        if c.transport == "serial":
            if not c.device:
                raise ValueError("[connection] device: serial port required (e.g. /dev/tty.usbserial-… or COM3)")
            from carreralib.serial import SerialConnection

            return "serial", c.device, lambda: SerialConnection(c.device, timeout=c.timeout)
        if c.transport == "radio":
            from .radio.cu import RadioConnection

            # through the hub's port, which self.radio owns (created after this, used once the link runs)
            return "radio", "ESP32", lambda: RadioConnection(self.radio, timeout=c.radio_timeout)
        from carreralib.ble import BLEConnection

        from .cu import blescan

        def open_ble():
            blescan.ensure_available()  # otherwise CoreBluetooth could kill the server
            address = c.device or blescan.first_cu()
            self.link_info["device"] = address
            return BLEConnection(address, timeout=c.timeout, connect_timeout=c.connect_timeout)

        if c.transport == "auto" and c.device and len(c.device.split(":")) != 6 \
                and len(c.device.split("-")) != 5:
            from carreralib.serial import SerialConnection

            return "serial", c.device, lambda: SerialConnection(c.device, timeout=c.timeout)
        return "ble", c.device or None, open_ble

    async def set_connection(self, transport: str, device: str = "", *, stock: bool = False) -> None:
        """Switch CU on the fly: bots stopped and handed back on the old one, then a new connection."""
        if transport not in ("none", "ble", "serial", "radio", "sim"):
            raise OpError("connection: none, ble, serial, radio or sim")
        if transport == "serial" and not device:
            raise OpError("serial port required")
        self._check_relink("changing CU")
        await self._relink(lambda: apply_connection_choice(
            self.cfg, {"transport": transport, "device": device, "stock": stock}))
        label = {"none": "none", "ble": "Bluetooth AppConnect", "serial": f"serial {device}", "radio": "radio (ESP32)",
                 "sim": "virtual CU" + (" (stock firmware)" if stock else "")}[transport]
        self._log("info", f"CU selected: {label}",
                  "cu_selected." + transport + ("_stock" if transport == "sim" and stock else ""), device=device)
        if self.sim is not None and self.track_feed.clear():
            self._log("info", "Connector track replaced by the virtual CU's", "track_replaced_sim")
        self._event("connection", {"transport": transport, "device": device or None})
        self._event("track", self.track_info())
        self._event("link", self._link())

    async def set_interface(self, port: str) -> None:
        """Choose (or remove, "") the controller interface's port. Only the interface restarts: the
        CU link carries on."""
        self._check_relink("changing the controller interface")
        self._hand_back()
        await self._stop_interface()
        self.cfg.interface.port = self.cfg.interface_choice = port
        self._build_interface()
        self._bots_link_changed()
        if self.interface is not None:
            self.interface.start()
        self._save()
        if port:
            self._log("info", f"Controller interface: {port}", "interface_set", port=port)
        else:
            self._log("info", "Controller interface removed", "interface_removed")
        self._event("link", self._link())

    async def _stop_interface(self) -> None:
        old, self.interface = self.interface, None
        self._iface_gen += 1  # nothing from the old interface is listened to anymore
        if old is not None:
            await asyncio.get_running_loop().run_in_executor(None, old.stop)

    def _check_relink(self, what: str) -> None:
        if self.engine.state not in IDLE_STATES:
            raise OpError(f"end the session before {what}")
        if self.fw.busy:
            raise OpError("firmware update in progress")

    async def _relink(self, apply: Callable[[], None]) -> None:
        """Bots stopped and handed back on the old link, `apply` the new settings, new link."""
        self._hand_back()
        old_link, old_sim = self.link, self.sim
        self._link_gen += 1  # nothing from the old link is listened to anymore
        await self._stop_interface()
        await asyncio.get_running_loop().run_in_executor(None, old_link.stop)
        if old_sim is not None:
            old_sim.close()
        self.sim = None
        apply()
        self._build_link()
        self._build_interface()  # on a real CU only
        if self.sim is not None:
            self.sim.bot_images = self.firmware_lib.bot_line_digests()
        self._bots_link_changed()
        self.link.trace = bool(self._raw_listeners)
        self.link.trace_polls = self.console_polls or self.debug.on  # the full debug log keeps every frame
        self.link.start()
        if self.interface is not None:
            self.interface.start()
        self._save()

    # ------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.link.start()
        if self.interface is not None:
            self.interface.start()
        self._ticker = asyncio.create_task(self._tick_loop(), name="racelab-tick")
        self.radio.on_lines = self._radio_lines_ready
        self.radio.start()
        self._running = True
        self._trace_free()  # from launch: nothing driven outside a session is lost
        self._log("info", f"RaceLab {__version__} — {self._mode_label()} mode",
                  f"started.{self._mode_label()}", version=__version__)
        for pid in self.cfg.plugins_on:  # switched on last time
            if pid in self.plugins.manifests:
                try:
                    self._start_plugin(pid)
                except OpError:
                    pass  # logged; the switch stays on, its row says why

    async def stop(self) -> None:
        self._running = False
        if self._ticker:
            self._ticker.cancel()
        if self._recording:
            self._end_recording()
        self._trace_stop()
        await self._stop_interface()  # its release frame first
        await asyncio.get_running_loop().run_in_executor(None, self.link.stop)
        unsafe = self.link.unsafe_slots()
        if unsafe:
            logger.error("WARNING: link lost, the CU may still hold a throttle on slots %s", unsafe)
        if self.sim is not None:
            self.sim.close()
        await asyncio.get_running_loop().run_in_executor(None, self.plugins.stop_all)
        await asyncio.get_running_loop().run_in_executor(None, self.radio.stop)
        self._debug_switch(False)

    # ------------------------------------------------------------ subscriptions

    def subscribe(self, fn: Broadcast, *, raw: bool = False) -> Callable[[], None]:
        target = self._raw_listeners if raw else self._listeners
        target.add(fn)
        if raw:
            self.link.trace = True
        return lambda: self._unsubscribe(fn, raw)

    def _unsubscribe(self, fn: Broadcast, raw: bool) -> None:
        (self._raw_listeners if raw else self._listeners).discard(fn)
        if raw and not self._raw_listeners:
            self.link.trace = False

    def _broadcast(self, msg: dict[str, Any], *, raw: bool = False) -> None:
        for fn in list(self._raw_listeners if raw else self._listeners):
            try:
                fn(msg)
            except Exception:
                logger.exception("broadcast")

    def _event(self, name: str, data: dict[str, Any]) -> None:
        if self.trace.active:
            self.trace.event(name, data, time.monotonic())
        self._broadcast({"type": "event", "name": name, "data": data, "t": time.monotonic()})

    def _log(self, level: str, text: str, key: str | None = None, /, **params: Any) -> None:
        """`text` (English) goes to the log file and the API; `key` + `params` let the UI show
        the entry in its own language ("srv.<key>" in web/js/i18n.js, `text` when it has no such key)."""
        entry = {"t": time.time(), "level": level, "text": text}
        if key:
            entry.update(key=key, params=params)
        self.log.append(entry)
        getattr(logger, "warning" if level == "warn" else level, logger.info)(text)
        self._event("log", entry)

    # ------------------------------------------------------------ inputs

    def _from_link(self, msg: object, gen: int, source: str = "link") -> None:
        loop = self.loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._on_link_msg, msg, gen, source)
            except RuntimeError:
                pass  # loop shutting down

    def _on_link_msg(self, msg: object, gen: int | None = None, source: str = "link") -> None:
        if gen is not None and gen != (self._iface_gen if source == "interface" else self._link_gen):
            return  # message from a replaced link or interface
        if isinstance(msg, StatusMsg):
            self.engine.on_status(msg)
        elif isinstance(msg, TimerMsg):
            self.engine.on_timer(msg)
        elif isinstance(msg, CuLane):
            self._event("cu_lane", {"slot": msg.address, "sensor": msg.sensor})
        elif isinstance(msg, FirmwareProgress):
            self.fw.on_progress(msg)
        elif isinstance(msg, LinkState):
            prev = self.link_info["state"]
            self._cu_bots = (msg.bots_supported, msg.bot_transport, msg.bot_slots)
            self.link_info.update(state=msg.state, version=msg.version, error=msg.error, bot_module=msg.bot_module)
            self._sync_bots_info()
            if msg.device:
                self.link_info["device"] = msg.device
            if self.interface is not None:
                self.interface.on_cu_link(msg.state)  # the CU lost: the race is blind, throttle 0 and hold
                msg = dataclasses.replace(msg, bots_supported=True, bot_transport="I", bot_slots=6)
            self._tell_bots(msg)
            self._apply_mode()
            self._sync_driven_by()
            self.fw.on_link(msg)
            if msg.state != prev:
                self._link_log(msg)
            self._event("link", self._link())
        elif isinstance(msg, InterfaceState):
            was = self.link_info["interface"]
            self.link_info.update(interface=msg.state, interface_error=msg.error, interface_info=msg.info)
            if msg.state != was:
                if msg.state == "lost":
                    self._log("warn", f"Controller interface lost: {msg.error} — bots held at 0, reconnecting…",
                              "interface_lost", error=msg.error)
                elif msg.state == "connected":
                    self._log("info", f"Controller interface connected ({msg.device})", "interface_connected",
                              device=msg.device)
                    if was == "lost":
                        self.bots.outage()  # docs/bot-protocol.md §1: throttle 0 before resuming
            self._event("link", self._link())
        elif isinstance(msg, LinkStats):
            self.link_info.update(dataclasses.asdict(msg))
        elif isinstance(msg, BotSent):
            if self._recording:
                self.recorder.record("bot_tx", {"slot": msg.slot, "value": msg.value,
                                                "lane": msg.lane}, msg.host_t)
            if self.trace.active:
                self.trace.event("bot_tx", {"slot": msg.slot, "value": msg.value, "lane": msg.lane}, msg.host_t)
        elif isinstance(msg, RawFrame):
            data = msg.data.decode("latin-1")
            poll = data == "?" if msg.direction == "tx" else data.startswith("?:")
            self._broadcast({"type": "raw", "dir": msg.direction, "data": data, "t": msg.host_t, "poll": poll}, raw=True)

    def _link_log(self, msg: LinkState) -> None:
        if msg.state == "connected":
            if self.cfg.connection.bot_source == "interface" and self.interface is None:
                # forced to the controller interface, none set: the box is missing, not the CU's ability
                self._log("info", f"CU connected ({self.link_info['transport']}, v{msg.version}) — bots wait for "
                          "the controller interface (none set)", "cu_connected.no_iface",
                          transport=self.link_info["transport"], version=msg.version)
                return
            how = {"C": "bots ready (the CU as it is, no firmware update needed)",
                   "E": "bots ready (through the Carrera Bluetooth module, ~8 updates/s)",
                   "B": "bots ready (bot firmware module)",
                   "I": "bots through the controller interface"}.get(
                msg.bot_transport, "bots unavailable on this CU")
            self._log("info", f"CU connected ({self.link_info['transport']}, v{msg.version}) — {how}",
                      "cu_connected." + (msg.bot_transport if msg.bot_transport in ("C", "E", "B", "I") else "none"),
                      transport=self.link_info["transport"], version=msg.version)
            if self.preferred_mode == "advanced" and msg.bots_supported is False:
                self._log("warn", "Bots unavailable on this CU: normal mode", "bots_unavailable")
        elif msg.state == "lost":
            if msg.error:
                self._log("warn", f"CU link lost: {msg.error} — reconnecting…", "cu_lost_error", error=msg.error)
            else:
                self._log("warn", "CU link lost — reconnecting…", "cu_lost")
        elif msg.state == "updating":
            self._log("warn", "Firmware update: do not power off the CU or the AppConnect", "fw_updating")

    def _on_engine_event(self, name: str, data: dict[str, Any]) -> None:
        self.bots.on_engine_event(name, data)
        if name == "lap" and self._learning():
            self._learn_lap(data)
        if name == "session":
            if data["state"] == "grid":
                self._let_gone(0.0)
                self._begin_recording()
            elif data["state"] == "finished" and self._recording:
                self._end_recording()
            if data["state"] in ("idle", "finished"):
                for d in self.cfg.drivers[:self.link_info["bot_slots"]]:
                    if self.who(d.slot) == "nobody":  # its player left during the session
                        self._give_back(d)
        if self._recording:
            self.recorder.record(name, data, time.monotonic())
        if name == "false_start":
            self._log("warn", "False start!", "false_start")
        elif name == "short_circuit":
            self._log("warn", f"Short circuit: the CU cut the track (phase {data['phase']})", "short_circuit",
                      phase=data["phase"])
        elif name == "finish" and data.get("position") == 1:
            self._log("info", f"Winner: {self._name(data['slot'])}", "winner",
                      name=self._name(data["slot"]), slot=data["slot"])
        elif name == "elimination":
            self._log("info", f"Eliminated: {self._name(data['slot'])}", "eliminated",
                      name=self._name(data["slot"]), slot=data["slot"])
        self._event(name, data)

    def _on_bot_event(self, name: str, data: dict[str, Any]) -> None:
        if name == "bot" and data.get("driver") != "manual" and self._recording:
            self._bot_slots.add(data["slot"])  # the fader is a person driving, the rest is the computer
        if name == "agent_lost" and data.get("reason") == "estop":
            self._log("warn", f"E-STOP: agent {data['agent']} must call bot.claim again (slot {data['slot'] + 1})",
                      "agent_estop", agent=data["agent"], car=data["slot"] + 1)
        elif name == "agent_lost":
            self._log("warn", f"Agent {data['agent']} disconnected: slot {data['slot'] + 1} at throttle 0",
                      "agent_lost", agent=data["agent"], car=data["slot"] + 1)
        elif name == "bots_reset":
            self._log("warn", "Reconnection: bot throttle reset to 0", "bots_reset")
        self._event(name, data)

    def _begin_recording(self) -> None:
        if self._recording:
            self._end_recording()
        session = self.engine.snapshot()["session"]
        self.recorder.begin({
            "id": session.get("id"),
            "type": session.get("type"),
            "title": session.get("title"),
            "session": self.engine.settings.to_dict(),
            "mode": self.mode,
            "drivers": [dataclasses.asdict(d) for d in self.cfg.drivers],
            "layout": self.cfg.layout,
            "link": {k: self.link_info.get(k) for k in ("transport", "version", "bots_supported",
                                                         "bot_transport", "bot_module")},
            "started": time.time(),
        })
        self._recording = True
        self._bot_slots = set(self.bots.computer_slots())
        if self.cfg.record_telemetry and session.get("id"):
            self._trace_start(session["id"])

    def _trace_start(self, trace_id: str) -> None:
        """Record radio lines, events and state under `trace_id` (race/trace.py), ending the trace before."""
        self._trace_stop()
        self.trace.begin(trace_id)
        self._trace_off = self.subscribe_radio(lambda msg: self.trace.radio(msg["data"]["lines"]))

    def _trace_stop(self) -> None:
        if self._trace_off is not None:
            self._trace_off()
            self._trace_off = None
        self.trace.end()

    def _trace_free(self) -> None:
        """Outside sessions too: free driving, people playing between sessions, a bot tried alone. Everything is
        recorded under `free-<time>` until the next session takes over (record_telemetry)."""
        if self.cfg.record_telemetry and not self._recording:
            self._trace_start("free-" + time.strftime("%Y%m%d-%H%M%S"))

    def _end_recording(self) -> None:
        self._recording = False
        self._trace_stop()
        try:
            # drivers and layout again: they may have changed between `grid` and the start;
            # the bots' slots let the records keep only the laps people drove
            self.recorder.end({**self.engine.results(),
                               "drivers": [dataclasses.asdict(d) for d in self.cfg.drivers],
                               "layout": self.cfg.layout, "bot_slots": sorted(self._bot_slots)})
        except Exception:
            logger.exception("session recording")
        if self._running:
            self._trace_free()

    async def _tick_loop(self) -> None:
        # the state goes out on every tick (20 Hz max); each WS client filters at its own rate
        while True:
            now = time.monotonic()
            try:
                self.engine.tick(now)  # also advances the position tower
                self.fw.tick(now)
                positions, geometry = self._track_inputs()
                self._let_gone(PAGE_GONE_S)
                if self.mode == "advanced":
                    self.bots.tick(self.engine.snapshot(), positions, geometry)
                if self._learning() and positions and not positions.get("stale"):
                    self.ref_rec.feed(positions["cars"], self.bots.computer_slots())
                trace_due = self.trace.state_due(now)
                if self._listeners or trace_due:
                    snap = self.snapshot()
                    if trace_due:
                        self.trace.state(snap, now)
                    if self._listeners:
                        self._broadcast({"type": "state", "data": snap})
            except Exception:
                logger.exception("tick")
            await asyncio.sleep(TICK_S)

    # ------------------------------------------------------------ reference laps

    def _learning(self) -> bool:
        """Reference laps are recorded while a session that people race runs (not an AI training one)."""
        return (self.cfg.record_references and self.engine.state in ("running", "finishing")
                and self.engine.settings.type != "training")

    def _learn_lap(self, lap: dict[str, Any]) -> None:
        slot = lap["slot"]
        profile = self.ref_rec.on_lap(slot, lap["ms"], bool(lap.get("neutralized")))
        name = next((d.name.strip() for d in self.cfg.drivers if d.slot == slot), "")
        if profile and name and name not in DEFAULT_NAMES and slot not in self.bots.computer_slots():
            try:
                if self.refs.offer(name, profile):
                    self._log("info", f"Reference lap saved: {name}, {lap['ms']} ms", "reference_saved",
                              name=name, ms=lap["ms"])
            except OSError as e:
                logger.warning("reference lap not saved: %s", e)

    # ------------------------------------------------------------ state

    def snapshot(self) -> dict[str, Any]:
        snap = self.engine.snapshot()
        snap["t"] = time.monotonic()
        snap["mode"] = self.mode
        snap["mode_preferred"] = self.preferred_mode
        snap["advanced_unavailable"] = self.advanced_unavailable()
        snap["link"] = self._link()
        snap["estop"] = self.bots.estopped
        snap["driven_by"] = [self.driven_by(d.slot) for d in self.cfg.drivers]  # per slot, as in effect
        snap["who"] = [self.who(slot) for slot in range(self.link_info["bot_slots"])]  # one word per car, in both modes
        snap["firmware"] = self.fw.status()
        snap["firmware_build"] = self._fw_build_info()
        snap["hwtest"] = self.hwtest.snapshot()
        snap["hwtest_why"] = self.hwtest.why()
        snap["update"] = self.update_info
        snap["radio"] = self._radio_state()
        if self.mode == "advanced":
            snap["bots"] = self.bots.snapshot(self.drive.bot_applied())
            by_slot = {b["slot"]: b for b in snap["bots"]}
            for car in snap["cars"]:
                bot = by_slot.get(car["slot"])
                car["controller"] = {"api": "api", "profile": "bot"}.get(bot["driver"] if bot else None, "human")
        else:
            snap["bots"] = []
            for car in snap["cars"]:
                car["controller"] = "human"
        model = {d.slot: d.car for d in self.cfg.drivers}
        for car in snap["cars"]:  # the CU settings last programmed (0..15), None = never
            saved = self.cfg.car_settings.get(str(car["slot"]), {})
            car["settings"] = {k: saved.get(k) for k in CAR_WORDS}
            car["car"] = model.get(car["slot"]) or ""  # the garage car on the slot (drivers config)
        snap["connectors"] = self.connectors()
        snap["voice"] = self.tts.status()  # install progress shows here, like the plugins'
        snap["plugins"] = self.plugins_state()
        # the add-ons' former name and shape (camera / imu), kept for API clients
        snap["addons"] = [{"name": p["id"], **{k: p[k] for k in ("installed", "installing", "on", "running", "error")}}
                          for p in snap["plugins"] if self.plugins.manifests[p["id"]].process]
        snap.update(self._plugin_parts("state"))
        snap["positions"] = None
        if self.sim is not None:
            self._sync_participants()
            snap["sim"] = self.sim.snapshot()
            snap["positions"] = self._sim_positions(snap["sim"])
        else:
            snap["positions"] = self.track_feed.snapshot()
        return snap

    @staticmethod
    def _sim_positions(sim_snap: dict[str, Any]) -> dict[str, Any]:
        return {
            "source": "sim", "age_ms": 0, "stale": False,
            "cars": [{"slot": c["slot"], "s": c["s"], "lane": c["lane"], "v": c["v"], "off": c["off"],
                      "hit": c["contacts"]["taken"],  # contacts suffered: a pilot does not blame the corner for a hit
                      **({"aside": c["aside"]} if c["off"] else {}),  # where it lies (drawn), and for the bots
                      **({"blocks": c["blocks"]} if c["off"] and sim_snap.get("wreck_seen", True) else {})}
                     for c in sim_snap["cars"] if not c.get("absent")],  # a disabled driver's car is not on the road
        }

    def _sync_participants(self) -> None:
        if self.sim is not None:
            self.sim.set_participants({d.slot for d in self.cfg.drivers if d.enabled})

    def _track_inputs(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """(positions, track shape) for the software drivers: the virtual CU's or the connector's."""
        if self.sim is not None:
            self._sync_participants()
            return self._sim_positions(self.sim.snapshot()), self.sim.track_geometry()
        return self.track_feed.snapshot(), self.track_feed.geometry or self._layout_geo

    def meta(self) -> dict[str, Any]:
        return {
            "version": __version__,
            "code": CODE_ID,  # the launcher compares it: an older RaceLab still running is restarted (__main__)
            "mode": self.mode,
            "session_types": {k: v for k, v in SESSION_TYPES.items() if k not in self._off_session_types()},
            "session": self.engine.settings.to_dict(),
            "profiles": {k: {"label": PROFILE_LABELS[k], "defaults": PROFILES[k]().to_dict()}
                         for k in PROFILES},
            "extensions": {"bots": "bots" in load_extensions()},
            "plugins": [m.texts(self.plugins.installed[pid] and not self.plugin_failed(pid))
                        for pid, m in self.plugins.manifests.items()],  # idempotent; shown read-only in System
            "buttons": list(BUTTONS),
            "drivers": [dataclasses.asdict(d) for d in self.cfg.drivers],
            "roster": self.cfg.roster,
            "garage": self.garage_list(),  # the cars without their photos (`garage.get` has them)
            "layout": self.cfg.layout,
            "layout_rule": self.cfg.layout_rules.get(name_key(self.cfg.layout)),
            "safety": dataclasses.asdict(self.cfg.safety),
            "api": {"state_hz": self.cfg.api.state_hz, "auth": bool(self.cfg.api.token)},
            "track": self.track_geometry(),
            "firmware_confirm": FIRMWARE_CONFIRM,
            "hwtest": self.hwtest.limits(),
            "config_file": self.cfg.source,
            "data_dir": str(self.cfg.data_path),
            **self._plugin_parts("meta"),
        }

    def _name(self, slot: int) -> str:
        for d in self.cfg.drivers:
            if d.slot == slot:
                return d.name
        return f"#{slot + 1}"

    def _mode_label(self) -> str:
        # what the UI calls the modes: "classic" is shown as normal, "advanced" as with bots
        return "bots" if self.mode == "advanced" else "normal"

    # ------------------------------------------------------------ commands

    async def handle(self, op: str, args: dict[str, Any], client: str) -> Any:
        """Single entry point for commands (UI, REST, agents)."""
        t0 = time.monotonic()
        try:
            result = await self._handle(op, args, client)
        except OpError as e:
            self.debug.write("op", client=client, op=op, args=args, ok=False, error=str(e),
                             ms=round((time.monotonic() - t0) * 1000, 2))
            raise
        self.debug.write("op", client=client, op=op, args=args, ok=True, result=result,
                         ms=round((time.monotonic() - t0) * 1000, 2))
        return result

    async def _handle(self, op: str, args: dict[str, Any], client: str) -> Any:
        fn = self.ops.get(op)
        if fn is None:
            raise OpError(f"unknown command: {op}")
        # a plugin's ops (bot.profile...) answer "<id> is off" themselves
        if op.startswith(("bot.", "console.")) and op in self._ops and self.mode != "advanced":
            raise OpError("available in advanced mode only")
        if self.fw.busy and op not in FIRMWARE_SAFE_OPS:
            raise OpError("firmware update in progress: wait until it finishes")
        if op.startswith("bot.") or op == "car.drive":
            self.hwtest.protect(args)
        try:
            result = fn(self, args, client)
            if asyncio.iscoroutine(result):
                result = await result
            return result
        except OpError:
            raise
        except (ValueError, KeyError, TypeError) as e:
            raise OpError(_describe(e)) from None

    def client_gone(self, client: str) -> None:
        self.bots.agent_gone(client)
        if self._connectors.pop(client, None) is not None:
            self._log("info", f"Connector \"{client}\" disconnected: card removed", "connector_gone", client=client)
            self._event("connectors", {"connectors": self.connectors()})
        if self.track_feed.clear(client):
            self._log("info", f"Track connector \"{client}\" disconnected: map removed", "track_connector_gone",
                      client=client)
            self._event("track", self.track_info())

    # connector card: a name, a status and a link to the connector's own page (never rendered here)
    def connectors(self) -> list[dict[str, Any]]:
        return [{"agent": agent, **card} for agent, card in self._connectors.items()]

    def _op_connector_set(self, args, client):
        card: dict[str, Any] = {}
        for key, limit in CONNECTOR_LIMITS.items():
            value = args.get(key)
            if value is None and key != "name":
                card[key] = None
                continue
            if not isinstance(value, str):
                raise OpError(f"{key} must be text")
            value = value.strip()
            if key == "name" and not value:
                raise OpError("name must not be empty")
            if len(value) > limit:
                raise OpError(f"{key} is too long (max {limit} characters)")
            if value and any(ord(c) < 32 or ord(c) == 127 for c in value):
                raise OpError(f"{key} must not contain control characters")
            card[key] = value or None
        if card["ui_url"]:
            url = urlsplit(card["ui_url"])
            if url.scheme.lower() not in ("http", "https") or not url.hostname or any(c.isspace() for c in card["ui_url"]):
                raise OpError("ui_url must be an http or https URL")
        self._connectors[client] = card
        self._event("connectors", {"connectors": self.connectors()})
        return {"agent": client, **card}

    def _op_connector_clear(self, args, client):
        if self._connectors.pop(client, None) is not None:
            self._event("connectors", {"connectors": self.connectors()})

    # track: shape + positions (virtual CU or connector)
    def track_geometry(self) -> dict[str, Any] | None:
        if self.sim is not None:
            return {**self.sim.track_geometry(), "source": "sim", "name": "Virtual CU"}
        if self.track_feed.geometry:
            return {**self.track_feed.geometry, "source": self.track_feed.owner}
        # no connector: the assembled plan of the layout in use (its shape, lengths and changers)
        return {**self._layout_geo, "source": "layout"} if self._layout_geo else None

    def track_info(self) -> dict[str, Any]:
        return {"geometry": self.track_geometry()}

    def _feed_guard(self) -> None:
        if self.sim is not None:
            raise OpError("the virtual CU already provides the track and the positions")

    def _op_track_set(self, args, client):
        self._feed_guard()
        geometry = args.get("geometry", args)
        try:
            self.track_feed.set_geometry(client, geometry)
        except TrackError as e:
            raise OpError(str(e)) from None
        points = len(self.track_feed.geometry["points"])
        self._log("info", f"Track provided by \"{client}\" ({points} points)", "track_provided",
                  client=client, points=points)
        self._event("track", self.track_info())
        return self.track_geometry()

    def _op_track_positions(self, args, client):
        self._feed_guard()
        try:
            self.track_feed.set_positions(client, args.get("cars"))
        except TrackError as e:
            raise OpError(str(e)) from None

    def _op_track_clear(self, args, client):
        if self.track_feed.clear(client):
            self._event("track", self.track_info())

    # race.*
    def _op_setup(self, args, client):
        settings = SessionSettings.from_dict(args.get("settings", args))
        off = self._off_session_types()
        if settings.type in off:
            raise OpError(f"this session type needs the {off[settings.type]} plugin, which is off" if off[settings.type]
                          else "this session type needs a plugin that is not installed or failed to load")
        self.engine.configure(settings)
        if settings.type == "rival":
            self._setup_rival(settings)
        # a grid is for one race, not the next session's default
        self.cfg.race.session = {**settings.to_dict(), "grid": None, "grid_from": None}
        self._save()
        return self.engine.snapshot()["session"]

    def _setup_rival(self, settings: SessionSettings) -> None:
        for s in self.bots.slots:
            if s.driver == "profile" and s.profile.kind == "rival":
                p = s.profile.to_dict()
                p.update(rival_slot=settings.rival_slot if settings.rival_slot is not None else 0,
                         margin_pct=settings.rival_margin_pct)
                self.bots.set_profile(s.slot, p)

    def _op_start(self, args, client):
        if self.link_info["transport"] == "none":
            raise OpError("no CU chosen: choose one before starting")
        self._require_link()
        self.engine.start()
        self._bot_slots = set(self.bots.computer_slots())  # who has the cars now: they may have changed hands on the grid

    def _op_pause(self, args, client):
        self.engine.pause()

    def _op_resume(self, args, client):
        self._require_link()
        self.engine.resume()

    def _op_stop(self, args, client):
        self.engine.stop()

    async def _op_press(self, args, client):
        button = args["button"]
        if button not in BUTTONS:
            raise OpError(f"unknown button: {button}")
        self._require_link()
        error = (await self._answer(lambda done: self.link.press(BUTTONS[button], done)))[1]
        if error is not None:  # a link may be gone for 3 s before it is known: a button that was lost is not said to be pressed
            raise OpError("no response from the CU", "no_answer")

    async def _answer(self, send: Callable[[Callable], None]) -> tuple[Any, Exception | None]:
        """What the CU answers to a command queued by `send(on_done)`: (result, error)."""
        future: asyncio.Future = self.loop.create_future()

        def done(result, error):
            self.loop.call_soon_threadsafe(
                lambda: future.done() or future.set_result((result, error)))

        send(done)
        try:
            return await asyncio.wait_for(future, 3.0)
        except asyncio.TimeoutError:
            raise OpError("no response from the CU", "no_answer") from None

    def _require_link(self) -> None:
        """During a cut a button cannot reach the CU, and must not later: a race that starts with nobody expecting it, two
        CODE at once (a car that drives by itself)."""
        if self.link_info["state"] != "connected":
            raise OpError("the connection to the CU is lost", "link")

    # drivers
    def _op_drivers(self, args, client):
        if self.engine.state not in IDLE_STATES:
            # a car's laps belong to the driver on its controller: no swapping in the middle of a race
            raise OpError("end the session before changing the drivers", "session")
        by_slot = {d.slot: d for d in self.cfg.drivers}
        for item in args["drivers"]:
            d = by_slot[int(item["slot"])]
            who = item.get("driven_by", "human")
            if who not in DRIVEN_BY or (who == "bot" and d.slot >= self.link_info["bot_slots"]):
                raise OpError(f"driven_by: human, or bot on slots 1..{self.link_info['bot_slots']}")
            for key in ("name", "color", "enabled", "car", "driven_by"):
                if key in item:
                    setattr(d, key, item[key])
            d.name = str(d.name).strip()[:24] or f"Driver {d.slot + 1}"
            if not (isinstance(d.color, str) and d.color.startswith("#") and len(d.color) == 7):
                raise OpError("color: #rrggbb format expected")
        self.engine.set_drivers(self.cfg.drivers)
        for d in self.cfg.drivers:
            if d.slot < 6 and d.name not in DEFAULT_NAMES:
                self._remember_driver(d.name, d.color, d.car)
        self._save()
        self._sync_driven_by()
        return [dataclasses.asdict(d) for d in self.cfg.drivers]

    def driven_by(self, slot: int) -> str:
        """Who drives the slot, as in effect: the saved choice in advanced mode, always a human in classic
        (and on car 7 when the CU does not drive it)."""
        d = next((d for d in self.cfg.drivers if d.slot == slot), None)
        return ("bot" if d and d.driven_by == "bot" and self.mode == "advanced" and slot < self.link_info["bot_slots"]
                else "human")

    def _sync_driven_by(self) -> None:
        """The bot manager follows `driven_by` (the one setting): a bot slot is taken with its saved profile,
        a human one released. Only in advanced mode with the CU connected (it takes bots, as `bot.take` checks); never during a firmware
        update or a hardware test, which drive the slots themselves."""
        if self.mode != "advanced" or self.link_info["state"] != "connected" or self.fw.busy or self.hwtest.busy:
            return
        for d in self.cfg.drivers[:self.link_info["bot_slots"]]:
            driven = self.bots.slots[d.slot].driver is not None
            want = d.driven_by == "bot" and d.enabled  # a disabled driver is not timed: no bot there
            try:
                if want and not driven:
                    self.bots.take(d.slot, "profile")
                elif driven and not want:
                    if d.slot in self._by_hand():
                        d.driven_by = "human"  # switched on again, it is not the computer's either
                    self.bots.release(d.slot)
            except ValueError as e:
                logger.warning("slot %d: %s", d.slot + 1, e)

    def _remember_driver(self, name: str, color: str, car: str) -> None:
        """Add or update a saved driver (matched by name, case aside)."""
        entry = {"name": name, "color": color, "car": car}
        for i, p in enumerate(self.cfg.roster):
            if name_key(p["name"]) == name_key(name):
                self.cfg.roster[i] = entry
                return
        self.cfg.roster.append(entry)

    def _op_roster_remove(self, args, client):
        """Forget a saved driver; the controllers and the recorded sessions are left as they are."""
        key = name_key(str(args["name"]))
        self.cfg.roster = [p for p in self.cfg.roster if name_key(p["name"]) != key]
        self._save()
        return self.cfg.roster

    # garage
    def _source(self, sec: dict[str, Any]) -> dict[str, Any]:
        """The add-on behind a car's section, now: its name, whether it is installed, on and running (started by
        RaceLab, or by hand: the connection that last wrote the section is still there)."""
        pid = sec.get("addon")
        m = self.plugins.manifests.get(pid)
        if m is None:
            return {"addon": pid, "name": None, "installed": False, "on": False, "running": False}
        on = self.plugin_on(pid)
        running = self.plugins.running(pid) or (m.kind == "python" and on) or sec.get("client") in self._connectors
        return {"addon": pid, "name": m.name, "installed": bool(self.plugins.installed.get(pid)), "on": on,
                "running": bool(running)}

    def _declared(self) -> dict[str, str]:
        """Section -> the add-on that writes it (its manifest's `garage_sections`; the first one if several)."""
        out: dict[str, str] = {}
        for pid, m in self.plugins.manifests.items():
            for sec in m.garage_sections:
                out.setdefault(sec, pid)
        return out

    def _absent(self, pid: str) -> dict[str, Any]:
        """A section an add-on would write and has not (yet): its add-on's status (installed? running?)."""
        return {"addon": pid, "rev": None, "updated": None, "summary": None, "source": self._source({"addon": pid})}

    def _with_sources(self, sections: dict[str, Any] | None) -> dict[str, Any]:
        out = {k: {**self._absent(pid)} for k, pid in self._declared().items()}
        return {**out, **{k: {**section_head(v), "source": self._source(v)} for k, v in (sections or {}).items()}}

    def garage_list(self) -> list[dict[str, Any]]:
        return [{**row, "sections": self._with_sources(row["sections"])} for row in self.garage.list()]

    def _op_garage_get(self, args, client):
        """A car of the garage with its photo (a JPEG data URL) and the heads of its add-on sections."""
        doc = self.garage.get(args.get("name"))
        if doc is None:
            raise OpError("no car by this name in the garage")
        return {**doc, "sections": self._with_sources(doc.get("sections"))}

    def _op_garage_section(self, args, client):
        """An add-on's section of a car in full (`data`), with its source; `state: true` adds the add-on's own
        running statistics. `section` defaults to "physics"."""
        if self.garage.get(args.get("name")) is None:
            raise OpError("no car by this name in the garage")
        name = args.get("section", "physics")
        sec = self.garage.section(args.get("name"), name)
        if sec is None:  # none yet: who would write it, and whether it can (null: no add-on writes such a section)
            pid = self._declared().get(name)
            return {**self._absent(pid), "data": None} if pid else None
        out = {**section_head(sec), "data": sec.get("data") or {}, "source": self._source(sec)}
        if args.get("state"):
            out["state"] = sec.get("state")
        return out

    def _op_garage_physics(self, args, client):
        """A car's measured physics (the "physics" section, see garage.section): `name`, `state?`. None measured yet:
        `rev` null, `data` null, with the add-on that would measure it (`source`)."""
        return self._op_garage_section({**args, "section": "physics"}, client)

    def _op_garage_section_set(self, args, client):
        """An add-on writes its section of a car: `name`, `section`, `addon` (its plugin id), `base_rev` (the rev it
        last read; none for a new section), `version?`, `ui_url?`, `summary?`, `data?` (merged by top-level key,
        null removes one), `state?`. A stale `base_rev` is refused."""
        if args.get("addon") not in self.plugins.manifests:
            raise OpError(f"addon: one of {', '.join(self.plugins.manifests)}")
        head = self.garage.set_section(args.get("name"), args.get("section"), args, client)
        return {**head, "source": self._source({**head, "client": client})}

    def _op_garage_save(self, args, client):
        """Add or change a car: `name` (24 chars max), `scale` ("1:24"|"1:32"), `photo` (JPEG data URL, 900 kB max, optional), `driver`, `notes`; `replaces` = the car's old name when renaming. What add-ons measured of it is kept."""
        doc = self.garage.save(args)
        return {"name": doc["name"], "garage": self.garage_list()}

    def _op_garage_delete(self, args, client):
        """Remove a car from the garage."""
        self.garage.delete(args.get("name"))
        return {"garage": self.garage_list()}

    async def _op_layout_set(self, args, client):
        if self.engine.state not in IDLE_STATES:
            raise OpError("end the session before changing the track layout", "session")
        self.cfg.layout = str(args.get("name") or "").strip()[:40]
        self.engine.too_fast = self._too_fast()
        self._save()
        await self._layout_changed()
        return self.cfg.layout

    def _too_fast(self) -> tuple[int, str] | None:
        rule = self.cfg.layout_rules.get(name_key(self.cfg.layout))
        return (rule["min_lap_ms"], rule["mode"]) if rule else None

    def _op_layout_rule(self, args, client):
        """The too-fast lap rule of the layout in use: {min_lap_ms, mode: "time" | "lap"}, or
        {rule: null} to remove it. "time": such a lap counts, its time does not; "lap": ignored."""
        if self.engine.state not in IDLE_STATES:
            raise OpError("end the session before changing the track's rules", "session")
        if not self.cfg.layout:
            raise OpError("name the track layout first")
        key = name_key(self.cfg.layout)
        if "rule" in args and args["rule"] is None:
            self.cfg.layout_rules.pop(key, None)
        else:
            try:
                self.cfg.layout_rules[key] = check_layout_rule({"min_lap_ms": args.get("min_lap_ms"), "mode": args.get("mode")})
            except ConfigError as e:
                raise OpError(str(e)) from None
        self.engine.too_fast = self._too_fast()
        self._save()
        return self.cfg.layout_rules.get(key)

    def _op_ops_list(self, args, client):
        """Every command RaceLab takes, with the first paragraph of its description (agents, MCP)."""
        return [{"op": name, "doc": " ".join((inspect.getdoc(fn) or "").split("\n\n")[0].split())}
                for name, fn in sorted(self.ops.items())]

    # full debug log (debuglog.py): every command, event, state and CU frame, to a file
    def _debug_switch(self, on: bool) -> None:
        if on and not self.debug.on:
            self.debug.start()
            self._debug_subs = [self.subscribe(self.debug.broadcast), self.subscribe(self.debug.broadcast, raw=True)]
            self.link.trace_polls = True
            self._log("info", f"Full debug log on: {self.debug.path}", "debug_on", path=str(self.debug.path))
        elif not on and self.debug.on:
            self._log("info", f"Full debug log off: {self.debug.path}", "debug_off", path=str(self.debug.path))
            for off in self._debug_subs:
                off()
            self._debug_subs = []
            self.link.trace_polls = self.console_polls
            self.debug.stop()

    def _op_debug_set(self, args, client):
        self.cfg.debug_log = bool(args.get("on"))
        self._debug_switch(self.cfg.debug_log)
        self._save()
        return self.debug.status()

    async def _op_bots_source(self, args, client):
        source = args.get("source")
        if source not in BOT_SOURCES:
            raise OpError("source: auto | interface | cu")
        self._check_relink("changing the bots' source")
        # the link re-chooses its transport and the interface starts or stops: a reconnect, as for the CU
        await self._relink(lambda: (setattr(self.cfg.connection, "bot_source", source),
                                    self.link_info.update(bot_source=source)))
        self._log("info", f"Bots source: {source}", "bots_source", source=source)
        self._event("link", self._link())
        return {"source": source, "bot_transport": self.link_info["bot_transport"]}

    # track assembler: layouts built from catalog pieces (assembler.py)
    def _assembled_geometry(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """(plan in metres, RaceLab shape) of the layout in use, if it was assembled and closes."""
        doc = self.layouts.get(self.cfg.layout)
        try:
            geo = build_layout(doc["pieces"], name=doc["name"])["geometry"] if doc else None
            return (geo, normalize_geometry(geo)) if geo else (None, None)
        except (AssemblerError, TrackError, KeyError, TypeError, OSError, ValueError) as e:
            self._log("warn", f"Assembled layout \"{self.cfg.layout}\" not usable: {e}", "layout_unusable",
                      layout=self.cfg.layout, error=str(e))
            return None, None

    async def _layout_changed(self) -> None:
        old = self._layout_plan
        self._layout_plan, self._layout_geo = self._assembled_geometry()
        if self.sim is not None and self._layout_plan != old and self.engine.state in IDLE_STATES and not self.fw.busy:
            await self._relink(lambda: None)  # a new virtual CU on the new plan
        self._event("track", self.track_info())

    async def _op_assembler_save(self, args, client):
        try:
            doc = self.layouts.save(args.get("name"), args.get("pieces"), args.get("photo"))
        except AssemblerError as e:
            raise OpError(str(e)) from None
        if doc["name"].casefold() == self.cfg.layout.casefold():
            await self._layout_changed()
        return {"name": doc["name"], "layouts": self.layouts.list()}

    def _op_assembler_get(self, args, client):
        doc = self.layouts.get(str(args.get("name") or ""))
        if doc is None:
            raise OpError("no assembled layout by this name")
        try:
            return {**doc, "build": build_layout(doc["pieces"], name=doc["name"])}
        except AssemblerError as e:
            raise OpError(str(e)) from None

    def _op_assembler_build(self, args, client):
        try:
            return build_layout(args.get("pieces"), name=str(args.get("name") or "")[:40])
        except AssemblerError as e:
            raise OpError(str(e)) from None

    async def _op_assembler_delete(self, args, client):
        name = str(args.get("name") or "")
        if self.layouts.delete(name) and name.casefold() == self.cfg.layout.casefold():
            await self._layout_changed()
        return {"layouts": self.layouts.list()}

    def _op_last_qualifying(self, args, client):
        """The latest recorded qualifying: its drivers in their final order (None if there is none)."""
        for summary in self.recorder.list():  # most recent first
            if summary["type"] != "qualifying":
                continue
            doc = self.recorder.load(summary["id"])
            results = doc.get("results") or {}
            drivers = {d["slot"]: d for d in results.get("drivers") or doc["meta"].get("drivers") or []}
            order = [{"name": drivers.get(c["slot"], c).get("name") or c["name"],
                      "car": drivers.get(c["slot"], {}).get("car") or "",
                      "color": c.get("color"), "best_ms": c.get("best_ms")}
                     for c in results.get("classification") or [] if c.get("best_ms")]
            if order:
                return {"session": summary["id"], "started": summary["started"], "title": summary["title"],
                        "order": order}
        return None

    def _op_records(self, args, client):
        """Best lap per driver and layout; the virtual CU's sessions only when it is the CU in use."""
        folder, sim = self.cfg.data_path / "sessions", self.link_info["transport"] == "sim"
        best = records(folder, sim=sim)
        cars = records(folder, sim=sim, by="car")
        layouts = sorted(set(best) | ({self.cfg.layout} if self.cfg.layout else set()), key=str.casefold)
        return {"layout": self.cfg.layout, "layouts": layouts, "records": best, "cars": cars}

    def _op_records_exclude(self, args, client):
        """Strike a wrong lap off the records (sensor fired twice, car put back past the line)."""
        session, slot, lap = str(args["session"]), int(args["slot"]), int(args["lap"])
        if not re.fullmatch(r"[0-9A-Za-z_-]{1,80}", session) or not (self.cfg.data_path / "sessions" / f"{session}.json").is_file():
            raise OpError("no recorded session by this id")
        exclude(self.cfg.data_path / "sessions", session, slot, lap,
                {k: args[k] for k in ("name", "car", "ms", "layout") if k in args})
        self._log("info", f"Lap struck off the records: session {session}, car {slot + 1}, lap {lap}",
                  "record_excluded", session=session, car=slot + 1, lap=lap)
        return self._op_records({}, client)

    # who drives a car
    def who(self, slot: int) -> str:
        """Who drives the car, in one word: `carrera` its Carrera controller, `hand` a person through a page (game pad,
        keyboard, slider: `bots[].manual_by`), `computer`, `program` an API agent, `nobody` it stands, its player gone
        (or it is car 7, which no Carrera controller reaches)."""
        s = self.bots.slots[slot]
        if s.driver is None:
            if self.preferred_mode == "advanced" and self.link_info["state"] != "connected" and self._bots_why() in (None, "wait") and any(
                    d.slot == slot and d.enabled and d.driven_by == "bot" for d in self.cfg.drivers):
                return "computer"  # it has the car as soon as the CU answers (_sync_driven_by)
            return "carrera" if slot in BOT_SLOTS else "nobody"
        if s.driver == "manual" and s.manual_by is None:
            return "nobody"
        return {"manual": "hand", "profile": "computer", "api": "program"}[s.driver]

    def _op_car_drive(self, args, client):
        """Say who drives a car, in one word; all that goes with it is done in one go, the car at throttle 0. `carrera`: its
        Carrera controller. `hand`: a person, through the page that asks (game pad, keyboard, slider), which then sends
        `bot.throttle`. `computer`, `program` (an API agent: `bot.claim`). `nobody`: the person driving leaves the car, to its
        Carrera controller, at the end of the session if one runs: it stands until then.

        Refused, with a code: a car that the computer or a program drives is given to a hand only with `sure`; one driven
        through another page, never (`held`; `was`: the name this page had before its connection broke). During a session
        nobody takes a car from its Carrera controller, nor gives it back (`session`)."""
        slot, who = int(args["slot"]), args["who"]
        if who not in WHO:
            raise OpError(f"who: one of {', '.join(WHO)}")
        if slot not in range(self.link_info["bot_slots"]):
            raise OpError(f"this CU does not drive car {slot + 1}", "no_such_car", car=slot + 1)
        d = next(d for d in self.cfg.drivers if d.slot == slot)
        s, now, idle = self.bots.slots[slot], self.who(slot), self.engine.state in IDLE_STATES
        held = now == "hand" and s.manual_by not in (client, args.get("was"))
        if held and who != "carrera":
            raise OpError(f"car {slot + 1} is driven from another screen", "held", car=slot + 1)
        if who == "nobody":
            if s.driver == "manual":
                self._give_back(d) if idle else self.bots.take(slot, "manual")
        elif who == "carrera":
            if s.driver is not None and not idle:
                raise OpError(f"car {slot + 1} goes back to its Carrera controller after the session", "session", car=slot + 1)
            self._give_back(d)
            self._switch_on(d, idle)
        else:
            self._check_drivable(d, idle)
            if who == "hand" and now in ("computer", "program") and args.get("sure") is not True:
                raise OpError(f"the {now} drives car {slot + 1}: ask first", "sure", car=slot + 1, who=now)
            if self.mode != "advanced":
                for other in self.cfg.drivers:  # as it was with the bots off: this must start nobody else's car
                    other.driven_by = "human"
                self.preferred_mode = self.cfg.mode_choice = "advanced"
                self._apply_mode()
            self._switch_on(d, idle)
            d.driven_by = "bot"
            if s.driver != WHO[who] or (who == "hand" and s.manual_by != client):
                self.bots.take(slot, WHO[who])
            if who == "hand" and s.manual_by != client:
                self.bots.set_manual(slot, 0, client, False)
        self._save()
        return {"t": time.monotonic(), "who": self.who(slot)}  # a state older than `t` does not know it yet

    def _check_drivable(self, d: DriverConfig, idle: bool) -> None:
        """Can RaceLab take this car now, from whoever has it? Refuses with the reason, before anything is changed."""
        if (why := self._bots_why()) is not None:
            raise OpError(f"RaceLab cannot drive the cars: {self.advanced_unavailable()}", why)
        if self.link_info["state"] != "connected":
            raise OpError("the connection to the CU is lost", "link")
        if not idle and self.bots.slots[d.slot].driver is None:
            raise OpError(f"car {d.slot + 1} stays with its Carrera controller until the end of the session", "session", car=d.slot + 1)
        if not idle and not d.enabled:
            raise OpError(f"car {d.slot + 1} is switched off for this session", "slot_disabled", name=d.name, car=d.slot + 1)

    def _switch_on(self, d: DriverConfig, idle: bool) -> None:
        if idle and not d.enabled:
            d.enabled = True
            self.engine.set_drivers(self.cfg.drivers)

    def _give_back(self, d: DriverConfig) -> None:
        """The car to its Carrera controller, and not to the computer the next time the bots are taken back."""
        d.driven_by = "human"
        if self.bots.slots[d.slot].driver is not None:
            self.bots.release(d.slot)

    def _let_gone(self, after_s: float) -> None:
        """The cars left by a hand whose client is no longer connected: a page closed, or a script that sent commands over
        REST, which holds a car only while it speaks. The car is nobody's then, and outside a session its Carrera
        controller's `after_s` later."""
        if self.hwtest.busy:
            return  # it drives a car in nobody's name
        for d in self.cfg.drivers[:self.link_info["bot_slots"]]:
            s = self.bots.slots[d.slot]
            if s.driver != "manual" or s.last_by in self.clients:
                continue
            quiet = time.monotonic() - s.manual_t
            if s.manual_by is not None and quiet >= MANUAL_DEADMAN_S:
                s.let_go(cut=True)
                s.manual_by = None
            if s.manual_by is None and quiet >= after_s and self.engine.state in IDLE_STATES:
                self._give_back(d)
                self._save()

    # bots (advanced mode)
    def _require_enabled(self, slot: int) -> None:
        # the CU excludes disabled drivers from timing: a bot would drive there without being counted
        for d in self.cfg.drivers:
            if d.slot == slot and not d.enabled:
                raise OpError(f"{d.name} (slot {slot + 1}) is disabled: enable it in Session → Drivers",
                              "slot_disabled", name=d.name, car=slot + 1)

    def _require_bot(self, slot: int) -> None:
        """A car is the computer's only when its slot is set to "bot" (`drivers.update driven_by`)."""
        if slot in range(self.link_info["bot_slots"]) and self.driven_by(slot) != "bot":
            raise OpError(f"slot {slot + 1} is driven by a human: set it to bot first "
                          "(car.drive, or the car's card on the Race page)", "slot_human", car=slot + 1)

    def _require_free(self, slot: int, client: str) -> None:
        """No car is taken out of a person's hand by a program or another page."""
        if slot in range(self.link_info["bot_slots"]) and self.bots.slots[slot].manual_by not in (None, client):
            raise OpError(f"a person is driving car {slot + 1}", "held", car=slot + 1)

    def _op_bot_take(self, args, client):
        """Pick how a bot slot is driven: `profile` (the computer), `manual` (the fader) or `api` (a program)."""
        slot = int(args["slot"])
        self._require_bot(slot)
        self._require_enabled(slot)
        self._require_free(slot, client)
        self.bots.take(slot, args.get("driver", "manual"))
        self._save()

    def _op_bot_release(self, args, client):
        """Hand the slot back to its controller: it is set to human, which is locked during a session."""
        self._op_drivers({"drivers": [{"slot": int(args["slot"]), "driven_by": "human"}]}, client)

    def _op_bot_throttle(self, args, client):
        """What the person driving holds: `value`, the throttle, and `lane`, the lane button. `hold: false` when their page is
        no longer the one in front: the car is anybody's until they are back."""
        slot = int(args["slot"])
        self.bots.set_manual(slot, args["value"], client, args["lane"] is True if "lane" in args else None)
        if args.get("hold") is False:
            self.bots.slots[slot].manual_by = None

    def _op_bot_lane(self, args, client):
        self.bots.lane(int(args["slot"]))

    def _op_bot_claim(self, args, client):
        slot = int(args["slot"])
        self._require_bot(slot)
        self._require_enabled(slot)
        self._require_free(slot, client)
        self.bots.api_claim(slot, client, free=bool(args.get("free", False)))
        self._save()  # whose it is once nobody drives it: _by_hand

    def _op_bot_act(self, args, client):
        actions = args.get("actions") or [args]
        for a in actions:
            self.bots.api_action(int(a["slot"]), client, a.get("throttle"), bool(a.get("lane")))

    def _op_episode_reset(self, args, client):
        slot = int(args["slot"])
        owner = self.bots.slots[slot].agent if slot in C_SLOTS else None
        if owner not in (None, client):
            raise OpError(f"slot {slot} driven by agent {owner}")
        return self.engine.reset_episode(slot)

    def _op_bot_unclaim(self, args, client):
        """The car as it was before the claim: the computer's, else it stands until somebody takes it."""
        self.bots.api_release(int(args["slot"]), client)
        self._save()

    def _op_estop(self, args, client):
        self.bots.estop()
        self._log("warn", "E-STOP: throttle 0 on all bots", "estop")

    def _op_estop_clear(self, args, client):
        self.bots.clear_estop()
        self._log("info", "E-STOP cleared", "estop_cleared")

    # app
    def advanced_unavailable(self) -> str | None:
        """Why advanced mode is impossible right now (None = possible)."""
        info = self.link_info
        if info["transport"] == "none":
            return "no CU chosen"
        if self.cfg.connection.bot_source == "interface" and self.interface is None:
            return "the bots source is the controller interface, but none is set"
        if info["bots_supported"] is True:
            return None
        if info["bots_supported"] is False:
            return f"this CU (firmware {info.get('version') or '?'}) cannot take software drivers"
        return "CU not verified yet: wait for the connection"

    def _bots_why(self) -> str | None:
        """The same in one word, for the pages: no_cu | no_iface | old_cu | wait."""
        if self.advanced_unavailable() is None:
            return None
        return ("no_cu" if self.link_info["transport"] == "none"
                else "no_iface" if self.cfg.connection.bot_source == "interface" and self.interface is None
                else "old_cu" if self.link_info["bots_supported"] is False else "wait")

    def _apply_mode(self) -> None:
        """Effective mode = preference, except advanced when the CU cannot take software drivers."""
        reason = self.advanced_unavailable()
        mode = "advanced" if self.preferred_mode == "advanced" and reason is None else "classic"
        if mode == self.mode:
            return
        if mode == "classic":
            self._hand_back()
        self.mode = mode
        self.bots.enabled = mode == "advanced"
        if mode == "advanced":
            self._log("info", "Bots on", "bots_on")
        elif (self.preferred_mode == "advanced" and self.link_info["bots_supported"] is False
              and not (self.cfg.connection.bot_source == "interface" and self.interface is None)):
            # bots_supported is False: the reason is always "this CU cannot take software drivers"
            self._log("warn", f"Normal mode: {reason}", "normal_forced", version=self.link_info.get("version") or "?")
        self._event("mode", {"mode": mode, "preferred": self.preferred_mode})

    def _op_mode(self, args, client):
        mode = args["mode"]
        if mode not in ("classic", "advanced"):
            raise OpError("mode: classic or advanced")
        if self.engine.state not in IDLE_STATES:
            raise OpError("end the session before changing mode")
        if mode == "advanced":
            reason = self.advanced_unavailable()
            if reason:
                raise OpError(f"advanced mode impossible: {reason}")
        self.preferred_mode = mode
        self.cfg.mode_choice = mode
        self._save()
        self._apply_mode()
        self._sync_driven_by()
        if mode == self.mode == "classic":  # turning bots on already logs "Bots on"
            self._log("info", "Normal mode", "normal_mode")
        return self.mode

    def _op_car_program(self, args, client):
        if self.engine.state not in IDLE_STATES:
            raise OpError("car setup is not possible during a session")
        slot = int(args["slot"])
        if slot not in range(6):
            raise OpError("car: slot 1..6")
        done = []
        for key, word in CAR_WORDS.items():
            if key in args and args[key] is not None:
                value = int(args[key])
                if not 0 <= value <= 15:
                    raise OpError(f"{key}: 0..15")
                self.link.setword(word, slot, value, repeat=2)
                done.append(key)
                self._remember_car(slot, key, value)
        if not done:
            raise OpError("nothing to program (speed, brake, fuel)")
        settings = ", ".join(f"{k}={args[k]}" for k in done)
        self._log("info", f"Car {slot + 1} programmed: {settings}", "car_programmed", car=slot + 1, settings=settings)

    def _remember_car(self, slot: int, key: str, value: int) -> None:
        """Keep the last programmed speed/brake/fuel of a car (0..15), saved with the settings."""
        self.cfg.car_settings.setdefault(str(slot), {})[key] = value
        self._save()

    async def _op_car_program_live(self, args, client):
        """Set the level of the car ON the track by simulating the CU keys (works on
        hardware 8, where the J word is ignored): one press opens the level display, one
        press per step, START validates and writes the car."""
        if self.engine.state not in IDLE_STATES:
            raise OpError("car setup is not possible during a session")
        field = str(args.get("field", "speed"))
        if field not in LIVE_FIELDS:
            raise OpError("field: speed, brake or fuel")
        try:
            level = int(args["level"])
            current = int(args.get("current", level))
            steps = live_walk_steps(level, current)
        except KeyError:
            raise OpError("level is required (1..10)") from None
        except (TypeError, ValueError):
            raise OpError("level and current: 1..10") from None
        button = BUTTONS[field]
        self.link.press(button)  # open the level display (no step)
        await asyncio.sleep(LIVE_PRESS_GAP_S)
        for _ in range(steps):
            self.link.press(button)
            await asyncio.sleep(LIVE_PRESS_GAP_S)
        self.link.press(BUTTONS["start"])  # validate + transmit to the car on the track
        if "slot" in args and int(args["slot"]) in range(6):  # which car is on the track: the level (1..10) kept on the 0..15 scale
            self._remember_car(int(args["slot"]), field, round((level - 1) * 15 / (LIVE_LEVELS - 1)))
        self._log("info", f"Live program: {field} {current} -> {level} ({steps} steps + START)", "live_program",
                  field=field, current=current, target=level, steps=steps)

    def _op_tower_reset(self, args, client):
        self.tower.clear()

    async def _op_console(self, args, client):
        frame = str(args["frame"]).strip().strip('"').rstrip("$").encode("latin-1")
        try:
            result, error = await self._answer(lambda done: self.link.send_raw(frame, done))
        except ValueError as e:
            raise OpError(str(e)) from None
        if error is not None:
            raise OpError(f"{type(error).__name__}: {error}")
        return result.decode("latin-1") if isinstance(result, bytes) else result

    def _op_trace(self, args, client):
        self.console_polls = bool(args.get("polls", False))
        self.link.trace_polls = self.console_polls or self.debug.on

    def _op_laps(self, args, client):
        slot = args.get("slot")
        return self.engine.laps(None if slot is None else int(slot))

    def _op_results(self, args, client):
        return self.engine.results()

    def _op_sessions(self, args, client):
        return self.recorder.list()

    def _op_session_get(self, args, client):
        # not `id`: reserved for WebSocket request/reply correlation
        return self.recorder.load(str(args["session_id"]))

    def _op_log(self, args, client):
        return list(self.log)

    def _op_sim_drop(self, args, client):
        if self.sim is None:
            raise OpError("available only with the virtual CU")
        seconds = float(args.get("seconds", 3.0))
        self.sim.drop_link(seconds)
        self._log("warn", f"Virtual CU: simulated link drop ({seconds:.0f} s)", "sim_drop", seconds=f"{seconds:.0f}")

    def _op_fw_images(self, args, client):
        """The images this CU takes (hardware 5 / 8, see image_fits); all of them when the CU's version is
        unknown (recovery) or with {"all": true}. Each carries `fits` (None: version unknown)."""
        version = self.link_info.get("version")
        infos = [{**i.info(), "fits": image_fits(i.hardware, version)} for i in self.firmware_lib.images()]
        return infos if args.get("all") is True else [i for i in infos if i["fits"] is not False]

    def _op_fw_status(self, args, client):
        return self.fw.status()

    # firmware (DFU): the update itself is cu/firmware.py FirmwareUpdate
    def _flash_cu(self, lines: list[bytes], recovery: bool) -> None:
        self._hand_back()  # the update takes the CU: the bots let go of it first
        self.link.firmware_update(lines, recovery=recovery)

    def _op_fw_flash(self, args, client):
        if str(args.get("confirm", "")).strip().upper() != FIRMWARE_CONFIRM:
            raise OpError(f"missing confirmation: type {FIRMWARE_CONFIRM}")
        if self.engine.state not in IDLE_STATES:
            raise OpError("end the session before updating the firmware")
        self.fw.start(str(args["image"]), recovery=bool(args.get("recovery", False)),
                      link_state=self.link_info["state"], version=self.link_info.get("version"))
        return self.fw.status()

    def _fw_build_info(self) -> dict[str, Any]:
        return {**self.fw_build, "available": can_build(), "missing": missing_images()}

    def _op_fw_build_status(self, args, client):
        return self._fw_build_info()

    def _op_fw_build(self, args, client):
        """Build the firmware images from source in the background (firmware/build.py)."""
        if self.fw.busy:
            raise OpError("firmware update in progress")
        if self.fw_build["state"] == "building":
            raise OpError("the images are already being built")
        if not can_build():
            raise OpError("firmware sources not found: run RaceLab from a checkout of the repository")
        self.fw_build = {"state": "building", "log": ""}
        self._event("firmware_build", self._fw_build_info())
        asyncio.get_running_loop().create_task(self._run_fw_build(), name="racelab-fw-build")
        return self._fw_build_info()

    async def _run_fw_build(self) -> None:
        ok, log = await asyncio.get_running_loop().run_in_executor(None, build_images)
        self.fw_build = {"state": "done" if ok else "failed", "log": log[-3000:]}
        if self.sim is not None:
            self.sim.bot_images = self.firmware_lib.bot_line_digests()
        self._event("firmware_build", self._fw_build_info())

    def _op_fw_abort(self, args, client):
        if self.fw.state != "running":
            raise OpError("no update in progress")
        self.link.firmware_abort()

    def add_firmware(self, data: bytes, name: str) -> dict[str, Any]:
        try:
            image = self.firmware_lib.add(data, name)
        except ImageError as e:
            raise OpError(str(e)) from None
        self._log("info", f"Firmware image imported: {image.name} ({len(image.lines)} lines)", "fw_imported",
                  name=image.name, lines=len(image.lines))
        return image.info()

    # ------------------------------------------------------------ radio network (radio/)

    def _ports_in_use(self) -> set[str]:
        """Serial ports the radio must leave alone (called from its thread): the CU's, the controller interface's."""
        c = self.cfg.connection
        return {p for p in (c.device if c.transport == "serial" else "", self.cfg.interface.port) if p}

    def _from_radio(self, name: str, data: dict[str, Any]) -> None:
        loop = self.loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._radio_note, name, data)
            except RuntimeError:
                pass  # loop shutting down

    def _radio_note(self, name: str, data: dict[str, Any]) -> None:
        self._event(name, data)
        if name == "radio.hub":
            if data.get("port"):
                self._log("info", f"Radio hub found on {data['port']}", "radio_hub", port=data["port"])
            else:
                self._log("warn", f"Radio hub lost ({data.get('lost')}): looking for it again", "radio_hub_lost",
                          port=data.get("lost"))
        elif name == "radio.update" and data.get("stage") == "done":
            self._log("info", f"Radio node {data['node']} updated ({data.get('built')})", "radio_updated",
                      node=data["node"], built=data.get("built") or "")
        elif name == "radio.update" and data.get("stage") == "failed":
            self._log("warn", f"Radio node {data['node']}: update failed: {data.get('error')}", "radio_update_failed",
                      node=data["node"], error=data.get("error") or "")

    def subscribe_radio(self, fn: Broadcast) -> Callable[[], None]:
        """The hub's IMU lines (`radio.lines` events, [[rx, line], ...]) for this listener only: the imu add-on."""
        self._radio_listeners.add(fn)
        self.radio.forward = True

        def off() -> None:
            self._radio_listeners.discard(fn)
            self.radio.forward = bool(self._radio_listeners)
            if not self.radio.forward:
                self.radio.take_lines()  # not handed, much later, to the next subscriber
        return off

    def _radio_lines_ready(self) -> None:
        """The radio thread has the first line of a batch: send what came in 20 ms later (50 messages/s at most)."""
        loop = self.loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(loop.call_later, 0.02, self._flush_radio)
            except RuntimeError:
                pass

    def _flush_radio(self) -> None:
        lines = self.radio.take_lines()
        if lines:
            msg = {"type": "event", "name": "radio.lines", "data": {"lines": lines}, "t": time.monotonic()}
            for fn in list(self._radio_listeners):
                try:
                    fn(msg)
                except Exception:
                    logger.exception("radio lines")

    def _radio_state(self) -> dict[str, Any]:
        state, glued = self.radio.state(), self.garage.nodes()
        slots = {(d.car or "").casefold(): d.slot for d in reversed(self.cfg.drivers)}
        for d in state["devices"]:  # the car it is glued in, if a sheet says so and someone drives it; else car n (radio/)
            d["slot"] = slots.get(glued.get(d["node"], "").casefold() or None, d["slot"])
        return {**state, "build": self.radio_build}

    def _op_radio_devices(self, args, client):
        """The radio hub and every node it hears, the updates under way, the images (radio/)."""
        return {**self._radio_state(), "images": [i.info() for i in self.radio.images.list()]}

    def _op_radio_update(self, args, client):
        """Update a node over the radio (`node`, `image` id, default: the newest of its kind); returns at once."""
        if self.engine.state not in IDLE_STATES:
            raise OpError("end the session before updating a device: it stops sending meanwhile", "session")
        image = args.get("image")
        if image is not None and not isinstance(image, str):
            raise OpError("image: an image id (radio.devices)")
        return self.radio.update(args["node"], image)

    async def _op_radio_set(self, args, client):
        """Renumber a node (`number`) or set its radio power (`tx_power`, dBm): kept in the node."""
        if args.get("number") is not None and self.engine.state not in IDLE_STATES:
            raise OpError("end the session before renumbering a device: its car would change mid-race", "session")
        fut = self.radio.change(args["node"], new_id=args.get("number"), tx_power=args.get("tx_power"))
        try:
            mac = await asyncio.wrap_future(fut)
        except OtaError as e:
            raise OpError(str(e)) from None
        return next((d for d in self.radio.state()["devices"] if d["mac"] == mac), None)

    def _op_radio_build(self, args, client):
        """Build the node firmwares from source with PlatformIO, in the background (radio/images.py)."""
        if self.radio_build["state"] == "building":
            raise OpError("the node images are already being built")
        if not self.radio.buildable:
            raise OpError("PlatformIO or the node sources not found: import a .bin instead")
        self.radio_build = {"state": "building", "log": ""}
        self._event("radio.build", self.radio_build)
        asyncio.get_running_loop().create_task(self._run_radio_build(), name="racelab-radio-build")
        return self.radio_build

    async def _run_radio_build(self) -> None:
        ok, out = await asyncio.get_running_loop().run_in_executor(None, self.radio.images.build)
        self.radio_build = {"state": "done" if ok else "failed", "log": out[-3000:]}
        self._event("radio.build", self.radio_build)

    def add_radio_image(self, data: bytes, name: str) -> dict[str, Any]:
        try:
            image = self.radio.images.add(data, name)
        except OtaError as e:
            raise OpError(str(e)) from None
        self._log("info", f"Radio node image imported: {image.name} ({image.role}, {image.built})", "radio_image",
                  name=image.name, role=image.role)
        return image.info()

    # ------------------------------------------------------------ hardware test (hwtest.py)

    def _hw_preconditions(self, scope: str, slot: int | None) -> None:
        """What the hardware test bench needs of the app: refuses with the reason's code (the checks
        come in the order the System page words them; the scopes are in hwtest.py)."""
        info = self.link_info
        if info["state"] != "connected":
            raise OpError("CU not connected", "link")
        if scope == "link":
            return
        if scope != "run" and info["bots_supported"] is not True:
            raise OpError("this CU cannot take software drivers (bots)", "bots")
        if self.engine.state not in IDLE_STATES:
            raise OpError("a session is running: end it before a hardware test", "session")
        if scope == "run":
            return
        if self.mode != "advanced":
            raise OpError("switch to With bots first (top bar)", "mode")
        if self.bots.estopped:
            raise OpError("E-STOP engaged: clear it first", "estop")
        if scope == "handback" and info["bot_transport"] != "C":
            raise OpError("this test is about the C command: this CU is driven another way", "transport")
        if slot is not None:
            self._require_enabled(slot)

    async def _op_link_bench(self, args, client):
        result = await self.hwtest.latency(args)
        return {**result, "transport": self.link_info["transport"], "bot_transport": self.link_info["bot_transport"]}

    def _op_test_report(self, args, client):
        return self.hwtest.save_report(args.get("report"), {
            "racelab": __version__, "mode": self.mode,
            "link": {k: self.link_info.get(k) for k in ("state", "transport", "version", "bots_supported",
                                                         "bot_transport", "bot_module", "rtt_ms")},
            "safety": dataclasses.asdict(self.cfg.safety)})

    # connection and application
    async def _op_cu_connect(self, args, client):
        await self.set_connection(str(args.get("transport", "")), str(args.get("device") or ""),
                                  stock=bool(args.get("stock", False)))
        return self._link()

    async def _op_cu_scan(self, args, client):
        timeout = min(15.0, max(2.0, float(args.get("timeout", 5.0))))
        return await asyncio.get_running_loop().run_in_executor(None, scan_devices, timeout)

    async def _op_interface_scan(self, args, client):
        try:
            ports = await asyncio.get_running_loop().run_in_executor(None, interface_ports)
        except Exception as e:  # pyserial missing or system error
            raise OpError(f"serial ports: {e}") from None
        return {"ports": ports, "current": self.cfg.interface.port or None,
                "pairing": bluetooth.blueutil() is not None}

    async def _op_interface_bt_scan(self, args, client):
        try:
            devices = await asyncio.get_running_loop().run_in_executor(None, bluetooth.devices)
        except Exception as e:  # blueutil missing, Bluetooth off or not allowed
            raise OpError(f"Bluetooth search: {e}") from None
        return {"devices": devices}

    async def _op_interface_pair(self, args, client):
        """Pair a classic Bluetooth serial module (HC-05) from RaceLab, then use its port."""
        address, name = args.get("address"), args.get("name") or ""
        if not isinstance(address, str) or not 11 <= len(address) <= 17 or not isinstance(name, str):
            raise OpError("address: a Bluetooth address is expected")
        self._check_relink("changing the controller interface")
        try:
            port = await asyncio.get_running_loop().run_in_executor(None, bluetooth.pair, address, name[:60])
        except Exception as e:
            raise OpError(f"pairing {name or address}: {e}") from None
        await self.set_interface(port)  # logs the new port
        return self._link()

    async def _op_interface_set(self, args, client):
        port = args.get("port") or ""
        if not isinstance(port, str) or len(port) > 200:
            raise OpError("port: a serial port path is expected")
        await self.set_interface(port)
        return self._link()

    async def check_updates(self) -> None:
        """From launch (__main__), then every UPDATE_EVERY_S: a newer RaceLab is announced once in the
        log, and shown on every page (snapshot `update`) until installed. Silent when it cannot tell."""
        announced = None
        if failed := update.settled():
            self._update_failed(**failed)
        while True:
            try:
                info = await asyncio.get_running_loop().run_in_executor(None, update.check)
            except UPDATE_ERRORS as e:  # said, not hidden: else the page would read "checking…" forever
                info = {"error": str(e) or type(e).__name__, "available": False}
            if info["available"] and info["latest"] != announced:
                announced = info["latest"]
                self._log("info", "A new RaceLab version is available: System → Updates", "update_available")
            if self._updating is None or self._updating.done():
                self.update_info = {**info, **{k: v for k, v in (self.update_info or {}).items() if k in ("failed", "as_before")}}
            await asyncio.sleep(UPDATE_EVERY_S)

    def _update_failed(self, reason: str, back: bool) -> None:
        self.update_info = {"available": True, **(self.update_info or {}), "step": None, "failed": reason, "as_before": back}
        self._log("error", f"The update did not work: {reason}", "update_failed", error=reason)

    async def _op_update_check(self, args, client):
        try:
            info = await self.loop.run_in_executor(None, update.check)
        except UPDATE_ERRORS as e:
            raise OpError(f"cannot check for updates: {e}") from None
        if self._updating is None or self._updating.done():
            self.update_info = info
        return info

    async def _op_update_apply(self, args, client):
        """The page that asked may go away (closed, reloaded): the update goes on, and every page follows it in the state."""
        if self._updating is None or self._updating.done():
            self._check_updatable()
            self._updating = self.loop.create_task(self._update())
            self._updating.add_done_callback(lambda t: t.cancelled() or t.exception())  # said by _update_failed
        return {"version": await asyncio.shield(self._updating)}

    def _check_updatable(self) -> None:
        if self.request_quit is None:
            raise OpError("updating from the interface is unavailable")
        if self.engine.state not in IDLE_STATES:
            raise OpError("end the session before updating")
        if self.fw.busy:
            raise OpError("firmware update in progress")

    async def _update(self) -> str:
        def step(name: str) -> None:
            if not self._running:  # Quit during the download, whose thread lives on: nothing is replaced behind the next launch
                raise RuntimeError("RaceLab was closed during the download")
            self.update_info = {**(self.update_info or {}), "step": name, "failed": None}

        self._log("info", "Updating RaceLab…", "update_start")
        step("download")
        self._hand_back()  # the CU is let go first, cleanly, not after minutes of download
        await self._stop_interface()
        await self.loop.run_in_executor(None, self.link.stop)
        try:
            sha = await self.loop.run_in_executor(None, update.apply, step)
        except Exception as e:  # whatever it is: said, and the CU taken back
            reason = str(e) or type(e).__name__
            self._update_failed(reason, getattr(e, "back", True))
            await self._relink(lambda: None)  # still the old version: back on the CU
            raise OpError(f"update failed: {reason}") from None
        step("restart")
        self._log("info", f"Updated to {sha[:7]}: restarting", "update_done", version=sha[:7])
        self.restart = True
        self.loop.call_later(0.5, self.request_quit)  # time for the reply to go out
        return sha

    def _op_voice_status(self, args, client):
        """The natural voice (Piper): `{available, installed, voice, installing, stage, done, total, error}`."""
        return self.tts.status()

    async def _op_voice_say(self, args, client):
        """`text` (1-200 characters) as speech: `{wav}`, a base64 WAV (French natural voice, cached on disk)."""
        text = args.get("text")
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= MAX_VOICE_TEXT or len(text) > MAX_VOICE_TEXT:
            raise OpError(f"text: a string of 1 to {MAX_VOICE_TEXT} characters")
        if not self.tts.available:
            raise OpError("the natural voice is not installed")
        try:
            wav = await self.loop.run_in_executor(None, self.tts.say, text)
        except (RuntimeError, ValueError, OSError) as e:
            raise OpError(f"voice: {e}") from None
        return {"wav": base64.b64encode(wav).decode("ascii")}

    def _op_voice_install(self, args, client):
        """Installs the natural voice: piper-tts with pip if missing, then the French model (about 90 MB), in the
        background; progress in the state's `voice`. Only when asked, never automatic."""
        if self.tts.install_state["installing"]:
            return self.tts.status()
        if self.tts.available:
            return self.tts.status()
        self.tts.install_state.update(installing=True, stage="package", done=0, total=0, error=None)  # the reply says so
        self.loop.create_task(self._install_voice())
        return self.tts.status()

    async def _install_voice(self) -> None:
        self._log("info", "Installing the natural voice", "voice_installing")
        try:
            await self.loop.run_in_executor(None, self.tts.install)
        except RuntimeError as e:
            self._log("warn", f"Natural voice not installed: {e}", "voice_failed", error=str(e))
            return
        self._log("info", "Natural voice installed", "voice_installed")

    def _op_quit(self, args, client):
        if self.request_quit is None:
            raise OpError("quitting from the interface is unavailable")
        if self.fw.busy:
            raise OpError("firmware update in progress: cannot quit now")
        self._log("info", "Quit requested from the interface", "quit")
        self.loop.call_later(0.3, self.request_quit)  # time for the reply to go out

    # plugins (plugins.py): installed the first time they are switched on. Process plugins: programs
    # RaceLab starts and stops. Python plugins: imported at startup, so installing one restarts RaceLab.
    # ponytail: the bots plugin's switch is the mode, special-cased by id until phase 2's register(api)
    def plugins_state(self) -> list[dict[str, Any]]:
        busy = self.engine.state not in IDLE_STATES
        out = self.plugins.snapshot(self.cfg.plugins_on)
        for p in out:
            m = self.plugins.manifests[p["id"]]
            p["on"] = self.plugin_on(p["id"])
            p["why"] = None
            if "bots_cu" in m.requires:
                p["why"] = "busy" if busy else self._bots_why()
        return out

    def plugin_failed(self, pid: str) -> bool:
        """An installed python plugin whose import or register(api) failed: no screens, never on."""
        return (self.plugins.manifests[pid].kind == "python" and pid in self.plugins.install_errors
                and pid not in self.plugin_apis)

    def plugin_on(self, pid: str) -> bool:
        if self.plugin_failed(pid):
            return False
        if pid == "bots":  # an old mode_choice cannot show bots on that are not installed
            return self.mode == "advanced" and self.plugins.installed[pid]
        return pid in self.cfg.plugins_on

    def _register_plugins(self) -> None:
        """Each installed python plugin's `register(api)`, once, enabled or not. One that fails is logged,
        its row shows why, and RaceLab runs without it."""
        for pid, m in self.plugins.manifests.items():
            if not m.python or not self.plugins.installed[pid]:
                continue
            try:
                register = getattr(importlib.import_module(m.python), "register", None)
                if register is None:  # nothing to add
                    continue
                api = PluginAPI(self, pid)
                register(api)
                if clash := set(api.ops) & set(self.ops):
                    raise ValueError(f"ops already taken: {', '.join(sorted(clash))}")
                if unknown := set(api.types) - set(SESSION_TYPES):
                    raise ValueError(f"unknown session types: {', '.join(sorted(unknown))}")
            except Exception as e:  # trusted code, but a broken plugin never takes the app down
                self._log("warn", f"Plugin {pid} not loaded: {e}", "plugin_failed", name=pid, error=str(e))
                self.plugins.install_errors[pid] = str(e)
                continue
            self.ops.update(api.ops)
            self.long_ops |= api.long_ops
            self.plugin_apis[pid] = api

    def _plugin_parts(self, kind: str) -> dict[str, Any]:
        """The state or meta keys of the plugins that are on (a key that raises is skipped, logged once)."""
        out = {}
        for api in self.plugin_apis.values():
            if not api.on:
                continue
            for key, fn in (api.states if kind == "state" else api.metas).items():
                try:
                    out[key] = fn()
                except Exception:
                    if (kind, key) not in self._plugin_broken:
                        self._plugin_broken.add((kind, key))
                        logger.exception("plugin %s: %s %s", api.id, kind, key)
        return out

    def _off_session_types(self) -> dict[str, str | None]:
        """Session type -> the plugin that brings it, while that plugin is off; None for a plugin's type
        (`advanced_only`: rival, training) that no loaded plugin brings."""
        claimed = {t for api in self.plugin_apis.values() for t in api.types}
        off: dict[str, str | None] = {t: None for t, v in SESSION_TYPES.items() if v["advanced_only"] and t not in claimed}
        return off | {t: api.id for api in self.plugin_apis.values() if not api.on for t in api.types}

    def _start_plugin(self, pid: str) -> None:
        try:
            self.plugins.start(pid)
            self._log("info", f"Plugin {pid} started", "addon_on", name=pid)
        except (OSError, RuntimeError) as e:
            self._log("warn", f"Plugin {pid} not started: {e}", "addon_failed", name=pid, error=str(e))
            raise OpError(f"{pid}: {e}") from e

    def _op_plugin_set(self, args, client):
        pid = args.get("plugin")  # not "id": the request's own id on the WebSocket
        if pid not in self.plugins.manifests:
            raise OpError(f"plugin: one of {', '.join(self.plugins.manifests)}")
        on = bool(args.get("on"))
        python = self.plugins.manifests[pid].kind == "python"
        if on and not self.plugins.installed[pid]:
            if python:
                if self.request_quit is None:
                    raise OpError("installing this plugin needs a restart, unavailable here")
                if pid == "bots" and (self.engine.state not in IDLE_STATES or self.advanced_unavailable()):
                    raise OpError(f"bots unavailable: {self.advanced_unavailable() or 'end the session first'}")
            # first time: install it in the background (a minute or more), then switch it on
            if pid not in self.plugins.installing:
                self.plugins.installing.add(pid)  # at once, so the reply already says "downloading"
                self.loop.create_task(self._install_plugin(pid))
            return self.plugins_state()
        if pid == "bots":
            self._op_mode({"mode": "advanced" if on else "classic"}, client)
        elif on:
            self._start_plugin(pid)
            self._remember_plugin(pid, True)
        else:
            self.plugins.stop(pid)
            self.plugins.install_errors.pop(pid, None)
            self._log("info", f"Plugin {pid} stopped", "addon_off", name=pid)
            self._remember_plugin(pid, False)
        return self.plugins_state()

    def _op_addon_set(self, args, client):
        """`addon.set {addon, on}`: the former name of plugin.set, for the process plugins."""
        pid = args.get("addon")
        if pid not in self.plugins.manifests or not self.plugins.manifests[pid].process:
            raise OpError("addon: camera or imu")
        self._op_plugin_set({"plugin": pid, "on": args.get("on")}, client)
        return self.snapshot()["addons"]

    async def _install_plugin(self, pid: str) -> None:
        self._log("info", f"Installing plugin {pid}", "addon_installing", name=pid)
        try:
            await self.loop.run_in_executor(None, self.plugins.install, pid)
        except RuntimeError as e:
            self._log("warn", f"Plugin {pid} not installed: {e}", "addon_failed", name=pid, error=str(e))
            return
        if self.plugins.manifests[pid].kind == "python":
            if pid == "bots":
                self.preferred_mode = self.cfg.mode_choice = "advanced"
            else:
                self.cfg.plugins_on = [n for n in self.cfg.plugins_on if n != pid] + [pid]
            self._save()
            # never in the middle of a race or a CU firmware flash: wait until both are over
            while self.engine.state not in IDLE_STATES or self.fw.busy:
                await asyncio.sleep(1)
            self._log("info", f"Plugin {pid} installed: restarting", "plugin_restart", name=pid)
            self.restart = True
            self.loop.call_later(0.5, self.request_quit)  # the page reconnects to the new process
            return
        try:
            self._start_plugin(pid)
        except OpError:
            return  # logged
        self._remember_plugin(pid, True)

    def _remember_plugin(self, pid: str, on: bool) -> None:
        self.cfg.plugins_on = [n for n in self.cfg.plugins_on if n != pid] + ([pid] if on else [])
        self._save()

    def _by_hand(self) -> set[int]:
        """The bot slots a person drives (fader, pad, keyboard) or that a program has, the computer's lent to one aside. The
        setting is not theirs to leave behind: a car taken by a child's pad would drive by itself at the next start."""
        return {s.slot for s in self.bots.slots if s.driver == "manual" or (s.driver == "api" and s.lent != "profile")}

    def _hand_back(self) -> None:
        """Every car to its controller; for good those that a person drove, whatever takes the bots back afterwards."""
        by_hand = self._by_hand()
        for d in self.cfg.drivers:
            if d.slot in by_hand:
                d.driven_by = "human"
        self.bots.release_all()

    def _save(self) -> None:
        try:
            save_overrides(self.cfg, self._by_hand())
        except OSError as e:
            logger.warning("settings not saved: %s", e)

    _ops: dict[str, Callable[..., Any | Awaitable[Any]]] = {
        "state": lambda self, a, c: self.snapshot(),
        "meta": lambda self, a, c: self.meta(),
        "race.setup": _op_setup,
        "race.start": _op_start,
        "race.pause": _op_pause,
        "race.resume": _op_resume,
        "race.stop": _op_stop,
        "cu.press": _op_press,
        "drivers.update": _op_drivers,
        "roster.remove": _op_roster_remove,
        "garage.list": lambda self, a, c: self.garage_list(),
        "garage.get": _op_garage_get,
        "garage.section": _op_garage_section,
        "garage.physics": _op_garage_physics,
        "garage.section.set": _op_garage_section_set,
        "garage.save": _op_garage_save,
        "garage.delete": _op_garage_delete,
        "layout.set": _op_layout_set,
        "layout.rule": _op_layout_rule,
        "debug.set": _op_debug_set,
        "addon.set": _op_addon_set,
        "plugin.set": _op_plugin_set,
        "voice.status": _op_voice_status,
        "voice.say": _op_voice_say,
        "voice.install": _op_voice_install,
        "bots.source": _op_bots_source,
        "ops.list": _op_ops_list,
        "debug.status": lambda self, a, c: self.debug.status(),
        "assembler.catalog": lambda self, a, c: piece_catalog(),
        "assembler.list": lambda self, a, c: {"layout": self.cfg.layout, "layouts": self.layouts.list()},
        "assembler.get": _op_assembler_get,
        "assembler.build": _op_assembler_build,
        "assembler.save": _op_assembler_save,
        "assembler.delete": _op_assembler_delete,
        "records.get": _op_records,
        "records.exclude": _op_records_exclude,
        "qualifying.last": _op_last_qualifying,
        "car.drive": _op_car_drive,
        "bot.take": _op_bot_take,
        "bot.release": _op_bot_release,
        "bot.throttle": _op_bot_throttle,
        "bot.lane": _op_bot_lane,
        "bot.learned": lambda self, a, c: self.bots.learned(int(a["slot"])),
        "bot.forget": lambda self, a, c: self.bots.forget(int(a["slot"])),
        "bot.claim": _op_bot_claim,
        "bot.act": _op_bot_act,
        "bot.unclaim": _op_bot_unclaim,
        "episode.reset": _op_episode_reset,
        "estop": _op_estop,
        "estop.clear": _op_estop_clear,
        "mode.set": _op_mode,
        "car.program": _op_car_program,
        "car.program_live": _op_car_program_live,
        "tower.reset": _op_tower_reset,
        "console.send": _op_console,
        "console.trace": _op_trace,
        "laps": _op_laps,
        "results": _op_results,
        "sessions.list": _op_sessions,
        "sessions.get": _op_session_get,
        "log": _op_log,
        "sim.drop_link": _op_sim_drop,
        "connector.set": _op_connector_set,
        "connector.clear": _op_connector_clear,
        "track.set": _op_track_set,
        "track.positions": _op_track_positions,
        "track.clear": _op_track_clear,
        "cu.connect": _op_cu_connect,
        "cu.scan": _op_cu_scan,
        "interface.scan": _op_interface_scan,
        "interface.set": _op_interface_set,
        "interface.bt_scan": _op_interface_bt_scan,
        "interface.pair": _op_interface_pair,
        "app.quit": _op_quit,
        "update.check": _op_update_check,
        "update.apply": _op_update_apply,
        "firmware.images": _op_fw_images,
        "firmware.status": _op_fw_status,
        "firmware.flash": _op_fw_flash,
        "firmware.abort": _op_fw_abort,
        "firmware.build": _op_fw_build,
        "firmware.build_status": _op_fw_build_status,
        "radio.devices": _op_radio_devices,
        "radio.update": _op_radio_update,
        "radio.set": _op_radio_set,
        "radio.build": _op_radio_build,
        "link.bench": _op_link_bench,
        "test.pulse": lambda self, a, c: self.hwtest.pulse(a),
        "test.lane": lambda self, a, c: self.hwtest.lane(a),
        "test.handback": lambda self, a, c: self.hwtest.handback(a),
        "test.report": _op_test_report,
    }


# The ops that wait (seconds): the WebSocket answers them in the background so that STOP, sent by
# the same client meanwhile, is never queued behind them. Every coroutine op is one, so a new one
# cannot be forgotten; the hardware tests return their awaitable from plain lambdas.
LONG_OPS = frozenset({"test.pulse", "test.lane", "test.handback"}) | frozenset(
    name for name, fn in RaceLabApp._ops.items() if inspect.iscoroutinefunction(fn))


def _describe(e: Exception) -> str:
    if isinstance(e, KeyError):
        return f"missing parameter: {e.args[0]}"
    return str(e)


def scan_devices(timeout: float = 5.0) -> dict[str, Any]:
    """AppConnect units visible over Bluetooth + serial ports (thread outside the asyncio loop)."""
    found: list[dict[str, str]] = []
    errors: list[str] = []
    try:
        from serial.tools.list_ports import comports

        for port in comports():
            # only USB-serial adapters (virtual Bluetooth ports have no VID)
            if port.vid is None or "Bluetooth" in port.device:
                continue
            found.append({"transport": "serial", "device": port.device,
                          "label": port.description if port.description not in (None, "n/a") else port.device})
    except Exception as e:  # pyserial missing or system error
        errors.append(f"serial ports: {e}")
    from .cu import blescan

    devices, error = blescan.scan(timeout)  # separate process: see cu/blescan.py
    found += [{"transport": "ble", "device": d["address"], "label": d["name"]} for d in devices]
    if error:
        errors.append(error)
    return {"devices": found, "errors": errors}
