"""RaceLab configuration.

Three layers, the last one wins:
1. the defaults in this module;
2. the TOML file (`--config`, else `./racelab.toml`, else
   `~/.racelab/racelab.toml`), see `racelab.example.toml`;
3. the settings changed from the UI (`<data_dir>/settings.json`: drivers,
   session settings, bot profiles, saved drivers, track layout; `eight-cars.json`:
   drivers 7 and 8 while the CU drives eight cars).
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import tomllib
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_COLORS = [
    "#e5383b",  # red
    "#2f80ed",  # blue
    "#f2c94c",  # yellow
    "#27ae60",  # green
    "#f2994a",  # orange
    "#e0e0e0",  # white
    "#9b51e0",  # ghost
    "#828282",  # pace car
]
DRIVEN_BY = ("human", "bot")
DEFAULT_NAMES = [f"Driver {i}" for i in range(1, 7)] + ["Ghost", "Pace car", "Driver 7", "Driver 8"]  # by slot, then eight_drivers


@dataclass
class AppConfig:
    mode: str = "advanced"  # "classic" | "advanced"
    host: str = "127.0.0.1"
    port: int = 8130
    open_browser: bool = True
    data_dir: str = "~/.racelab"
    log_level: str = "info"


BOT_SOURCES = ("auto", "interface", "cu")


@dataclass
class ConnectionConfig:
    transport: str = "none"  # "none" (chosen in the UI) | "ble" | "serial" | "radio" | "sim" | "auto"
    device: str = ""  # BLE address / macOS UUID, or serial port; empty = BLE scan
    timeout: float = 1.0  # max wait for a CU reply (s)
    # the same on the radio transport, where a lost exchange is ordinary and costs this wait (round trip ~35 ms)
    radio_timeout: float = 0.25
    connect_timeout: float = 20.0
    reconnect_delay: float = 1.5
    max_timeouts: int = 3  # missed replies in a row before declaring the link lost
    # how software drivers reach the cars: "auto" = the stock C table on a V339 CU
    # (no custom firmware needed), else the B command of the bot module; "C" / "B" force one
    bot_transport: str = "auto"
    # where the bots' throttle goes: "auto" = the interface when connected, else the CU's own link;
    # "interface" = the controller interface only; "cu" = the CU's link only (C/E/B), interface ignored
    bot_source: str = "auto"


@dataclass
class InterfaceConfig:
    """A controller interface (docs/controller-interface.md): hardware on a controller socket that
    plays the hand controllers, so the bots drive on any CU. Empty port = none, the CU drives them."""

    port: str = ""  # its serial port: USB, USB-serial or Bluetooth serial (e.g. /dev/cu.racelab-wireless)
    baud: int = 115200  # for a real UART; a USB or Bluetooth serial port ignores it


@dataclass
class SafetyConfig:
    # The CU link's pace; a controller interface's is fixed (20 ms between frames, 100 ms heartbeat:
    # docs/controller-interface.md publishes it), and these two cannot go lower (validated below).
    heartbeat_ms: int = 500  # resend of the active bots' throttle: B as is, the C table at most every 300 ms
    min_bot_interval_ms: int = 70  # ≥ 1 rail cycle (75 ms): the CU link coalesces changes
    deadman_ms: int = 600  # API agent silent for longer -> throttle 0
    release_on_exit: bool = True  # on exit: throttle 0 then hand control back (A)
    release_all_on_connect: bool = True  # first connection: A on 0-5 (clean state)
    confirm_throttle_above: int = 12  # the UI asks for confirmation above this
    max_throttle: int = 15  # global bot ceiling


@dataclass
class RaceConfig:
    min_lap_ms: int = 2000  # debounce: closer crossings are ignored
    grid_behind_line: bool = True  # first crossing after the start = lap 0
    auto_countdown: bool = True  # automatic 2nd Start press if the CU stays armed
    finish_timeout_s: float = 30.0  # max wait for stragglers after the flag
    fuel_low: int = 3  # low-fuel alert threshold (0..15)
    session: dict[str, Any] = field(default_factory=dict)  # last session settings


@dataclass
class TowerConfig:
    enabled: bool = True
    min_interval_ms: int = 150  # ~150 ms per programming operation (docs/protocol.md §6)


@dataclass
class ApiConfig:
    enabled: bool = True
    token: str = ""  # if not empty: required (Authorization: Bearer header / ?token=)
    state_hz: float = 10.0  # broadcast rate of the full state
    # Host header names accepted besides IP literals and "localhost" (DNS-rebinding guard)
    allowed_hosts: list[str] = field(default_factory=list)
    # cross-origin pages allowed to use the API/WebSocket, e.g. "http://dash.example:3000"
    allowed_origins: list[str] = field(default_factory=list)


# calibrations of the virtual CU: knobs applied first, a [sim] section's own keys win.
# maison: the user's own track ("Maison (brouillon)", 19 V): humans lap 8.1-9.5 s, the bot 8.6-10.3 s.
SIM_PRESETS: dict[str, dict[str, Any]] = {
    "maison": {"grip": 6.0, "top_speed": 5.2, "drift_loss": 6.0, "slip_limit": 0.2,
               "human_skill": (0.98, 1.12), "lane_switch_m": 1.0, "contacts": True,
               "marshal_s": (6.0, 15.0), "drift_room": True},
}


@dataclass
class SimConfig:
    bot_firmware: bool = True  # False = simulate the stock firmware (no B command)
    firmware: str = "339"  # firmware version the virtual CU reports (C table from 338 on; "8401" = ours, car 7 too)
    eight: bool = False  # firmware "8402": its eight-car mode, with cars 5 to 8 ours too
    humans: list[int] = field(default_factory=lambda: [1, 2])  # slots held by simulated "humans"
    latency_ms: float = 12.0  # simulated BLE round trip
    jitter_ms: float = 6.0
    time_scale: float = 1.0
    seed: int | None = None
    fuel_mode: bool = True
    pit_lane: bool = True
    duplicate_rate: float = 0.02  # the real CU sometimes repeats a timing event
    track_seed: int | None = None  # generated track (sim/track.track_for); None = the default track
    # physics knobs; the defaults are sim/physics.py's and sim/track.py's constants (a test checks it)
    preset: str = ""  # a name of SIM_PRESETS, applied first when it comes from a [sim] section / settings.json
    grip: float = 20.0  # m/s², max lateral acceleration (track.A_MAX)
    top_speed: float = 4.2  # m/s at speed setting 15 (physics.VMAX)
    drift_loss: float = 0.0  # 1/s, speed scrubbed while sliding over the critical speed (physics.DRIFT_LOSS)
    slip_limit: float = 0.08  # m, slip accumulated before leaving the track (physics.SLIP_LIMIT)
    human_skill: tuple[float, float] = (0.88, 0.97)  # simulated humans: share of the critical speed aimed for
    lane_switch_m: float = 0.0  # m of road a lane change takes (S of the lane offset: lower critical speed); 0 = instant
    drift_room: bool = False  # the slip tolerance follows the room outside the slot (borders, the narrowing); needs an assembled layout
    marshal_s: tuple[float, float] = (2.0, 4.0)  # s, time before a deslotted car is put back (physics.MARSHAL_S)
    accel_tau: float = 0.45  # s, acceleration time constant (physics.TAU_ACC): higher = lazier acceleration
    contacts: bool = False  # cars touch: a follower reaching the car ahead, or a lane change into a car
    car_length_m: float = 0.20  # m, a 1:24 car: closer than this in the same lane = contact
    contact_speed: float = 1.0  # m/s closing speed above which a contact deslots the hit car
    fuel_laps: float = 0.0  # laps of this track a full tank lasts at race pace; 0 = 20 laps of the default track
    wreck_seen: bool = True  # the bots are told where a deslotted car lies; false = like the real track: only
    # where it left the track (an accident zone they slow through)


SIM_KNOBS = ("preset", "grip", "top_speed", "drift_loss", "slip_limit", "human_skill", "lane_switch_m",
             "contacts", "car_length_m", "contact_speed", "accel_tau", "marshal_s", "drift_room", "fuel_laps", "wreck_seen")


@dataclass
class DriverConfig:
    slot: int
    name: str
    color: str
    enabled: bool = True
    car: str = ""  # car model, free text
    driven_by: str = "human"  # "human" (a controller) | "bot" (the computer; slots 0..5, advanced mode only)


def default_drivers() -> list[DriverConfig]:
    return [
        DriverConfig(slot=i, name=DEFAULT_NAMES[i], color=DEFAULT_COLORS[i], enabled=i < 6)
        for i in range(8)
    ]


def eight_drivers() -> list[DriverConfig]:
    """Drivers 7 and 8 while the CU drives eight cars, in place of its Ghost and Pace car. Nobody holds them at first:
    no controller reaches these cars, and the computer takes one only when asked."""
    return [DriverConfig(slot=6, name="Driver 7", color=DEFAULT_COLORS[6]), DriverConfig(slot=7, name="Driver 8", color="#2bb3c0")]


@dataclass
class Config:
    app: AppConfig = field(default_factory=AppConfig)
    connection: ConnectionConfig = field(default_factory=ConnectionConfig)
    interface: InterfaceConfig = field(default_factory=InterfaceConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    race: RaceConfig = field(default_factory=RaceConfig)
    tower: TowerConfig = field(default_factory=TowerConfig)
    api: ApiConfig = field(default_factory=ApiConfig)
    sim: SimConfig = field(default_factory=SimConfig)
    drivers: list[DriverConfig] = field(default_factory=default_drivers)
    eight: bool = False  # the CU drives eight cars: `drivers` ends with eight_drivers, `spare` has the Ghost and the Pace car
    spare: list[DriverConfig] = field(default_factory=eight_drivers)
    full_trigger: dict[str, int] = field(default_factory=dict)  # slot ("4".."7") -> throttle 1..15 a full trigger gives, else 15
    bots: dict[str, Any] = field(default_factory=dict)  # profiles per slot ("0".."5")
    # saved drivers ({name, color, car}): who can be put on a controller, kept when not racing
    roster: list[dict[str, str]] = field(default_factory=list)
    # last CU settings programmed per car slot ("0".."5": {"speed", "brake", "fuel"}, 0..15), kept with the settings
    car_settings: dict[str, dict[str, int]] = field(default_factory=dict)
    layout: str = ""  # name of the track layout in use: records are kept per layout
    debug_log: bool = False  # full debug log (debuglog.py), switched in Settings
    # keep each session's radio lines, events and state next to its file (race/trace.py), ~70 MB an hour
    record_telemetry: bool = True
    # which radio hubs also measure the channel (CSI) of the cars' packets for these recordings: "" none, "listener", "both"
    # (~20 MB an hour more for each hub).
    # Only cars that send at 6 Mbit/s or more give one (firmware/esp32/README.md)
    record_channel: str = ""
    record_references: bool = True  # learn reference laps from the people driving (bots/reference.py)
    # per layout (key: name, case aside): {"min_lap_ms", "mode": "time" | "lap"}, a lap faster than
    # that is a wrong one (car put back past the line, sensor fired twice)
    layout_rules: dict[str, dict[str, Any]] = field(default_factory=dict)
    source: str | None = None  # loaded TOML file
    # last CU chosen in the UI ({"transport", "device", "stock"}): only this
    # value is saved, never a command-line option
    connection_choice: dict[str, Any] | None = None
    mode_choice: str | None = None  # last mode chosen in the UI (same: never the command line)
    interface_choice: str | None = None  # interface port chosen in the UI ("" = removed), apart from the CU
    plugins_on: list[str] = field(default_factory=list)  # process plugins switched on in Settings > Extensions (plugins.py)

    @property
    def data_path(self) -> Path:
        return Path(os.path.expanduser(self.app.data_dir))

    @property
    def stock_cars(self) -> int:
        """How many cars take the speed, brake and tank levels the CU gives: ours, from 5 on while it drives eight, do not."""
        return 4 if self.eight else 6

    def use_eight(self, on: bool) -> bool:
        """Drivers 7 and 8 as the CU has these cars. True if that changed them."""
        if on == self.eight:
            return False
        self.eight = on
        self.drivers[6:], self.spare = self.spare, self.drivers[6:]
        return True

    def to_dict(self) -> dict[str, Any]:
        d = dataclasses.asdict(self)
        d.pop("source", None)
        d.pop("connection_choice", None)
        d.pop("mode_choice", None)
        d.pop("interface_choice", None)
        return d


def check_layout_rule(rule: Any) -> dict[str, Any]:
    """A layout's too-fast lap rule, checked: {"min_lap_ms": 500..600000, "mode": "time" | "lap"}."""
    if not isinstance(rule, dict) or rule.get("mode") not in ("time", "lap"):
        raise ConfigError("too-fast lap rule: mode 'time' or 'lap' expected")
    ms = rule.get("min_lap_ms")
    if not isinstance(ms, int) or isinstance(ms, bool) or not 500 <= ms <= 600_000:
        raise ConfigError("too-fast lap rule: min_lap_ms between 500 and 600000")
    return {"min_lap_ms": ms, "mode": rule["mode"]}


class ConfigError(ValueError):
    pass


def _merge_section(obj: Any, values: dict[str, Any], where: str) -> None:
    names = {f.name: f for f in dataclasses.fields(obj)}
    for key, value in values.items():
        if key not in names:
            raise ConfigError(f"unknown key [{where}] {key}")
        current = getattr(obj, key)
        if key in ("human_skill", "marshal_s"):
            if (not isinstance(value, (list, tuple)) or len(value) != 2
                    or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)):
                raise ConfigError(f"[{where}] {key} must be two numbers")
            value = (float(value[0]), float(value[1]))
        elif isinstance(current, bool) and not isinstance(value, bool):
            raise ConfigError(f"[{where}] {key} must be true/false")
        if isinstance(current, (int, float)) and not isinstance(current, bool):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ConfigError(f"[{where}] {key} must be a number")
            value = type(current)(value) if isinstance(current, float) else value
        setattr(obj, key, value)


def _merge_drivers(drivers: list[DriverConfig], value: Any, last_bot: int) -> None:
    by_slot = {d.slot: d for d in drivers}
    for item in value:
        slot = int(item.get("slot", -1))
        if slot not in by_slot:
            raise ConfigError(f"[[drivers]] invalid slot: {slot}")
        if item.get("driven_by", "human") not in DRIVEN_BY or (item.get("driven_by") == "bot" and slot > last_bot):
            raise ConfigError(f"drivers.{slot}: driven_by is human, or bot on slots 0..{last_bot}")
        _merge_section(by_slot[slot], item, f"drivers.{slot}")


def _merge(cfg: Config, data: dict[str, Any]) -> None:
    for key, value in data.items():
        if key == "drivers":
            _merge_drivers(cfg.drivers, value, 5)
        elif key == "bots":
            cfg.bots.update({str(k): v for k, v in value.items()})
        elif key == "roster":
            if not isinstance(value, list) or not all(
                    isinstance(p, dict) and isinstance(p.get("name"), str) for p in value):
                raise ConfigError("invalid saved drivers")
            cfg.roster = [{"name": p["name"], "color": str(p.get("color", "")), "car": str(p.get("car", ""))}
                          for p in value]
        elif key == "layout":
            if not isinstance(value, str):
                raise ConfigError(f"invalid track layout: {value!r}")
            cfg.layout = value
        elif key == "car_settings":
            if not isinstance(value, dict):
                raise ConfigError("invalid car_settings")
            cfg.car_settings = {
                str(k): {f: int(v[f]) for f in ("speed", "brake", "fuel") if isinstance(v.get(f), int) and 0 <= v[f] <= 15}
                for k, v in value.items() if isinstance(v, dict)}
        elif key == "layout_rules":
            if not isinstance(value, dict):
                raise ConfigError("invalid layout_rules")
            cfg.layout_rules = {str(k): check_layout_rule(v) for k, v in value.items()}
        elif key == "debug_log":
            if not isinstance(value, bool):
                raise ConfigError(f"invalid debug_log: {value!r}")
            cfg.debug_log = value
        elif key == "bot_source":
            if value not in BOT_SOURCES:
                raise ConfigError(f"invalid bot_source: {value!r}")
            cfg.connection.bot_source = value
        elif key in ("plugins_on", "addons_on"):  # addons_on: its name before the plugins
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ConfigError(f"invalid {key}: {value!r}")
            cfg.plugins_on = list(value)
        elif key == "record_telemetry":
            if not isinstance(value, bool):
                raise ConfigError(f"invalid record_telemetry: {value!r}")
            cfg.record_telemetry = value
        elif key == "record_channel":
            if value not in ("", "listener", "both"):
                raise ConfigError(f"invalid record_channel: {value!r}")
            cfg.record_channel = value
        elif key == "record_references":
            if not isinstance(value, bool):
                raise ConfigError(f"invalid record_references: {value!r}")
            cfg.record_references = value
        elif key == "connection_choice":
            if value:
                apply_connection_choice(cfg, value)
        elif key in ("interface_choice", "pico_choice"):  # pico_choice: its first name, before 0.2
            if not isinstance(value, str):
                raise ConfigError(f"invalid saved interface port: {value!r}")
            cfg.interface.port = cfg.interface_choice = value
        elif key == "mode_choice":
            if value not in ("classic", "advanced"):
                raise ConfigError(f"invalid saved mode: {value!r}")
            cfg.app.mode = cfg.mode_choice = value
        elif key == "sim" and isinstance(value, dict) and value.get("preset"):
            name = value["preset"]
            if name not in SIM_PRESETS:
                raise ConfigError(f"[sim] unknown preset {name!r} ({', '.join(SIM_PRESETS)})")
            _merge_section(cfg.sim, SIM_PRESETS[name], "sim")
            _merge_section(cfg.sim, value, "sim")
        elif hasattr(cfg, key) and dataclasses.is_dataclass(getattr(cfg, key)):
            _merge_section(getattr(cfg, key), value, key)
        else:
            raise ConfigError(f"unknown section [{key}]")


def validate(cfg: Config) -> None:
    if cfg.app.mode not in ("classic", "advanced"):
        raise ConfigError("[app] mode must be 'classic' or 'advanced'")
    if cfg.connection.transport not in ("none", "auto", "ble", "serial", "radio", "sim"):
        raise ConfigError("[connection] transport: none | auto | ble | serial | radio | sim")
    if cfg.connection.radio_timeout < 0.05:
        raise ConfigError("[connection] radio_timeout: at least 0.05 s")
    if cfg.connection.bot_transport not in ("auto", "C", "B"):
        raise ConfigError("[connection] bot_transport: auto | C | B")
    if cfg.connection.bot_source not in BOT_SOURCES:
        raise ConfigError("[connection] bot_source: auto | interface | cu")
    if not 300 <= cfg.interface.baud <= 4_000_000:
        raise ConfigError("[interface] baud: a serial rate, e.g. 115200")
    if not 0 <= cfg.safety.max_throttle <= 15:
        raise ConfigError("[safety] max_throttle must be between 0 and 15")
    if cfg.safety.heartbeat_ms < 100:
        raise ConfigError("[safety] heartbeat_ms too low (min 100)")
    if cfg.safety.min_bot_interval_ms < 20:
        raise ConfigError("[safety] min_bot_interval_ms too low (min 20)")
    for key in ("allowed_hosts", "allowed_origins"):
        value = getattr(cfg.api, key)
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"[api] {key} must be a list of strings")
    sim = cfg.sim
    if not (sim.grip > 0 and sim.top_speed > 0 and sim.slip_limit > 0 and sim.drift_loss >= 0
            and sim.lane_switch_m >= 0):
        raise ConfigError("[sim] grip, top_speed, slip_limit > 0; drift_loss, lane_switch_m >= 0")
    if not 0 < sim.human_skill[0] <= sim.human_skill[1]:
        raise ConfigError("[sim] human_skill: two numbers, low <= high")
    if sim.eight and sim.firmware < "8402":
        raise ConfigError('[sim] eight: with firmware = "8402"')
    for slot in cfg.sim.humans:
        if slot not in range(6):
            raise ConfigError("[sim] humans: slots 0..5")


def apply_connection_choice(cfg: Config, choice: dict[str, Any]) -> None:
    transport = choice.get("transport")
    if transport not in ("none", "ble", "serial", "radio", "sim"):
        raise ConfigError(f"invalid saved CU: {transport!r}")
    cfg.connection.transport = transport
    cfg.connection.device = str(choice.get("device") or "")
    if transport == "sim":
        cfg.sim.bot_firmware = not choice.get("stock", False)
    cfg.connection_choice = {"transport": transport, "device": cfg.connection.device,
                             "stock": bool(choice.get("stock", False))}


def find_config_file(explicit: str | None = None) -> Path | None:
    if explicit:
        p = Path(os.path.expanduser(explicit))
        if not p.is_file():
            raise ConfigError(f"config file not found: {p}")
        return p
    for p in (Path("racelab.toml"), Path("~/.racelab/racelab.toml").expanduser()):
        if p.is_file():
            return p
    return None


def load_config(path: str | None = None, *, overrides: bool = True,
                data_dir: str | None = None) -> Config:
    cfg = Config()
    file = find_config_file(path)
    if file is not None:
        with open(file, "rb") as f:
            _merge(cfg, tomllib.load(f))
        cfg.source = str(file)
    if data_dir:
        cfg.app.data_dir = data_dir  # before reading settings.json, which lives there
    if overrides:
        settings = cfg.data_path / "settings.json"
        if settings.is_file():
            try:
                _merge(cfg, json.loads(settings.read_text(encoding="utf-8")))
            except (ValueError, ConfigError) as e:
                logger.warning("settings.json ignored (%s)", e)
        if (eight := cfg.data_path / "eight-cars.json").is_file():
            try:
                data = json.loads(eight.read_text(encoding="utf-8"))
                _merge_drivers(cfg.spare, data["drivers"], 7)
                cfg.full_trigger = {str(k): int(v) for k, v in data.get("full_trigger", {}).items() if 1 <= int(v) <= 15}
            except (ValueError, KeyError, TypeError, AttributeError) as e:  # ConfigError is a ValueError
                logger.warning("eight-cars.json ignored (%s)", e)
    validate(cfg)
    return cfg


def save_overrides(cfg: Config, by_hand: Collection[int] = ()) -> Path:
    """Persist what the UI can change (drivers, session, bots, saved drivers, layout)."""
    data = {
        # car 7's "bot" is not kept: a RaceLab from before it refuses the whole file for it. Nor that of the cars
        # people drive (`by_hand`): the computer would have them after a restart
        "drivers": [dataclasses.asdict(d) | ({"driven_by": "human"} if d.slot >= 6 or d.slot in by_hand else {})
                    for d in cfg.drivers],
        "race": {"session": cfg.race.session},
        "bots": cfg.bots,
        "roster": cfg.roster,
        "layout": cfg.layout,
        "debug_log": cfg.debug_log,
        "bot_source": cfg.connection.bot_source,
        "record_references": cfg.record_references,
        "record_telemetry": cfg.record_telemetry,
        # only when it is set: a RaceLab from before that finds a key it does not know ignores the whole file
        **({"record_channel": cfg.record_channel} if cfg.record_channel else {}),
        "layout_rules": cfg.layout_rules,
        "plugins_on": cfg.plugins_on,
    }
    if cfg.eight:
        # this file keeps the Ghost and the Pace car, for when the CU is switched back and for a RaceLab from before
        # the eight cars. That one refuses the whole file for a "bot" there or for a key it does not know: drivers 7 and
        # 8 are in a file of their own, which it never opens
        data["drivers"][6:] = [dataclasses.asdict(d) | {"driven_by": "human"} for d in cfg.spare]
        _write_json(cfg.data_path / "eight-cars.json",
                    {"drivers": [dataclasses.asdict(d) | ({"driven_by": "human"} if d.slot in by_hand else {}) for d in cfg.drivers[6:]],
                     "full_trigger": cfg.full_trigger})
    sim_default = SimConfig()
    sim = {k: getattr(cfg.sim, k) for k in SIM_KNOBS if getattr(cfg.sim, k) != getattr(sim_default, k)}
    if sim:
        data["sim"] = sim
    if cfg.car_settings:
        data["car_settings"] = cfg.car_settings
    if cfg.interface_choice is not None:
        data["interface_choice"] = cfg.interface_choice
    if cfg.connection_choice:
        data["connection_choice"] = cfg.connection_choice
    if cfg.mode_choice:
        data["mode_choice"] = cfg.mode_choice
    return _write_json(cfg.data_path / "settings.json", data)


def _write_json(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return path
