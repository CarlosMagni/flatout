# RaceLab — architecture and contracts

This document is the contract between the modules. Any change to an
interface described here is made here first.

## Overview

```
             I/O thread                                  asyncio loop (20 Hz)
┌──────────────────────────────┐   events    ┌──────────────────────────────────────────┐
│ CULink (cu/link.py)          │ ──────────► │ RaceLabApp (app.py)                      │
│  └ RaceControlUnit (cu/unit) │             │  ├ RaceEngine (race/engine.py)           │
│     └ carreralib Connection  │ ◄────────── │  │   └ TowerManager (race/tower.py)      │
│        ├ BLEConnection       │  commands   │  ├ BotManager (bots/manager.py)          │
│        ├ SerialConnection    │ thread-safe │  ├ SessionRecorder (race/recorder.py)    │
│        └ SimConnection ──────┼──┐          │  └ ApiServer (api/server.py) ── WS/REST  │
└──────────────────────────────┘  │          └──────────────────────────────────────────┘
                                  │                         ▲            ▲
                     ┌────────────▼──────────┐              │            │
                     │ Simulator (sim/)      │          web UI (web/)  RL agents
                     │ virtual CU + track    │                         (client/)
                     └───────────────────────┘
```

- **A single thread talks to the CU** (`CULink`). It owns the carreralib
  connection, polls with `?`, sends queued commands with priorities, and handles
  reconnection, firmware probing, heartbeat and the bot watchdog. The bot rules
  themselves (clamping, E-STOP, holds, lane presses, when a frame goes out) are
  `BotModel`'s (`drive/model.py`), the same code the controller interfaces run.
- **All the logic lives in the asyncio loop**: race engine, bots, API. It
  receives the messages of `racelab/events.py` through
  `loop.call_soon_threadsafe`.
- **The simulator is a real `carreralib.connection.Connection`**: with
  `--sim`, the whole path (carreralib → link → engine → API → UI) is exercised
  exactly as with a real CU.

## Core and plugins

The core is what a family needs to run a race and what a car needs to stay safe: the engine, the link, the
bot manager (gate, dead man, E-STOP, the driving ops `bot.take` / `release` / `throttle` / `lane` / `claim` /
`act` / `unclaim`), the simple profiles, the learned store, the reference laps, the STOP button. A plugin
(`plugin.json`, see [api.md](api.md#writing-a-plugin)) adds the rest and only shows while it is on:

- python side: `register(api)` ([`plugin_api.py`](../racelab/src/racelab/plugin_api.py)) adds ops, state and meta
  keys and session types, registered once by `RaceLabApp._register_plugins()` for installed plugins; a plugin
  that fails to register is skipped and its row shows the error;
- front side: an ES module served at `/plugins/<id>/<path>` fills slots of the core screens
  (`race.panels`, `settings.under.<id>`, `system.panels`);
- the bots plugin (`addons/bots`) is the example: the race brain and its pilots, ops `bot.profile`, `bot.brain`,
  `bot.params`, `ai.references`, `ai.reference.delete`, `ai.record`, meta `pilots`, the rival and training
  sessions, the profile drawer and the words about what the computer does (`bots.profile`).

**Who drives each car** is the core's, on or off: one word per car (`state.who`), one command that changes it with all
that goes with it (`car.drive`, `RaceLabApp._op_car_drive`). `web/js/input.js` reads every hand, the pads, the keyboards and
the on-screen slider, and sends what their players hold: all that stops a car driven by hand is there, once, for the three
of them. It also decides, without the DOM, what a pad without a car is offered (`decide`); both are tested in node
(`tests/test_players.py`). `web/js/driving.js` gives and takes cars and puts a car's state in words. `web/js/views/`:
`hello.js` (the sheet a pad moves), `cars.js` (the cards of the Race page), `car.js` (the sheet of a car, what to look at
when it does not move, its coding guide). A player exists in the page only once the server gave it the car, and is dropped
as soon as the state says somebody else has it. On the server a hand is a client (`bots[].manual_by`): a page closed, or a
script over REST that went silent, no longer holds its car, which goes back to its Carrera controller
(`RaceLabApp._let_gone`). Nothing takes a car out of a hand but that hand and, between two sessions, its Carrera controller.

The ESP32 radio network (the hub on USB, the cars' IMU nodes, the CU's own node) is hardware management
and belongs to the core, not to a plugin: the CU link goes through it too (transport `radio`). The imu plugin ("Tracking without a
camera") is one user of it: a position source that gets the hub's IMU lines from RaceLab.

## App modes

Advanced mode is the switch **Driving by RaceLab** in Settings → Extensions; the first car given to a game pad, the
computer or a program (`car.drive`) switches it on, every other car staying on its Carrera controller.

| | Classic (off) | Advanced (on) |
|---|---|---|
| CU | any | one that takes software drivers: stock V338/V339 (`C`) or the bot firmware module (`B`, probed at startup) |
| Sessions | practice, qualifying, race, endurance, elimination | + rival, training |
| Software drivers (`C` / `B`) | never sent (except the probe / reset) | yes, 6 slots |
| Agent API (RL) | read-only | read + drive |
| Raw console | no | yes (letters G/E/F/C/B are refused; the bots have their own commands) |

The link picks the transport (`[connection] bot_transport`, default `auto`): `C` when
the CU's version is `?338` or `?339`, otherwise `B` if the module answers, otherwise none.
It falls back the same way if the CU rejects `C`. Both feed the same per-slot model
(`set_bot` / lane / release), so nothing above the link knows which one is used.

A **controller interface** (`racelab/drive/`, [controller-interface.md](controller-interface.md))
takes the bots instead when one is set (`[interface] port`, next to a real CU): hardware on a
controller socket that plays the controllers, for CUs with neither `C` nor `B`. The bot
manager talks to a proxy, `app.drive`, which is the interface when there is one and the CU
link otherwise; both answer the same calls (`set_bot`, `lane`, `estop`, `clear_estop`,
`resume_bots`). `ControllerInterface` runs its own thread, never waiting on the CU's polls,
and takes the bot model and the safety rules from `BotModel`. A subclass only implements
`open`, `send`, `poll` and `close`: `SerialInterface` speaks the documented wire protocol
over any serial port, with the device's report lines as diagnostics and heartbeat.

### The bot model (`racelab/drive/model.py`)

One `BotModel` per owner (`CULink`, `ControllerInterface`), so the safety rules cannot drift
between the two ways to the cars:

- a slot is a bot (throttle 0..15, clamped to `[safety] max_throttle`) or `None`, handed back
  to its controller;
- **E-STOP** and the **"reconnect" hold** force 0 and refuse any other throttle until lifted
  (`clear_estop()`, `resume_bots()`: independent). An E-STOP sends a frame at once, before
  anything else and whatever the gap. A lost link or device zeroes the targets and holds, if
  a bot was driven;
- a **lane press** waits for a frame like any change, then the button is held 120 ms from the
  frame that carries it, longer than a rail cycle (~75 ms). A **held lane button** (`hold_lane`: a
  person, or the race brain) stays down in every frame until it is let go, the slot is handed back
  or its throttle is forced to 0: a real changer reads it while the car passes;
- a **C frame** (`frame(now)` decides, `sent(frame, now)` records it once it went out) goes
  out when it changes, at least `min_gap_s` after the last, else every `heartbeat_s` while a
  bot is driven; the CU and the devices hand every slot back ~750 ms after the last frame;
- the first frame after a (re)connection (`forget()`) has the app's bots at 0, whatever was
  asked before; the exit frame (`final_frame()`) hands every slot back, or holds the bots at 0
  (`release_on_exit`);
- the hand-back test's heartbeat pause lives here too: cleared by E-STOP, link loss, (re)open,
  and by its own expiry, which zeroes the bots.

What an owner decides, and why the two differ:

| | `heartbeat_s` | `min_gap_s` | because |
|---|---|---|---|
| CU link, `C` | `min([safety] heartbeat_ms, 300 ms)` | `[safety] min_bot_interval_ms` | every frame costs a poll round trip on the shared link (~50 ms over the AppConnect): 300 ms leaves two missed frames before the CU's 750 ms expiry, and the gap paces the CU |
| controller interface | 100 ms | 20 ms | its own thread and line, no round trip; Bluetooth serial drops frames, so more margin; [controller-interface.md](controller-interface.md) publishes both to device builders, and they are the lowest values `[safety]` accepts |

The CU link's `B` module takes one command per slot, so its per-slot send rule (heartbeat
`[safety] heartbeat_ms`, the module's watchdog being 1 s) stays in `CULink._service_bots`;
it still reads targets, E-STOP flag and lane presses from the model (`take()`). The link also
keeps what the CU acknowledged (`bot_applied()`, `unsafe_slots()`), as the interface does for
its device.

Threads: the app calls from any thread, the owner's I/O thread calls `frame`/`sent`/`take`. The
model has its own lock and calls nothing while holding it (its `wake` callback, the link's wake
event, runs once the lock is released); an owner may hold its own lock while calling in, never
the reverse.

`BotSent` (the session recording's `bot_tx`): on the C frames, one event per slot per change of
value or lane button, heartbeats not recorded; on `B`, one per command, heartbeats included.

Hardware test bench (ops `link.bench` and `test.*`, see [api.md](api.md); no page in the app any more): `cu/bench.py`
holds the latency statistics; `CULink.bench()` samples the poll round trips the link makes anyway
(plus the `C` acknowledgement), and `CULink.pause_heartbeat()` / `resume_heartbeat()` hold the idle
`C` heartbeat for the hand-back test (a deadline in the bot model, 3 s ceiling, cleared by E-STOP,
link loss and expiry). The bench itself is `HwTestBench` (`racelab/hwtest.py`), which owns the safety
and every limit: a test takes a slot as a manual bot and always zeroes and releases it in a `finally`.
It knows the CU link (`app.cu`, the proxy that always points at the current link) and the bots; what
depends on the rest of the app (link state, session, mode, driver list) it asks through one callback,
`preconditions(scope, slot)`, which `RaceLabApp._hw_preconditions` implements. Because these ops wait,
the WebSocket answers `link.bench` and `test.*` in a background task (other ops keep their strict order),
so STOP is never queued behind them; a closed client cancels its tests.

CU firmware update (`firmware.*`): `cu/firmware.py` holds the images (`FirmwareLibrary`) and the update
itself, `FirmwareUpdate`: idle → running (the link flashes) → verifying (the rebooted CU must answer
within 45 s) → done | failed. It does no I/O; the app hands it the link's messages (`on_progress`,
`on_link`) and its clock (`tick`), and gives it `flash`, `log` and `event` callbacks. `app.py` keeps only
what needs the rest of the app: the confirmation word, the session check, letting the bots go before the
flash, and the op table.

Radio network (`radio.*`, `racelab/radio/`, [api.md](api.md#radio-devices-esp32)): `Radio` owns the hub's
serial port and runs two threads. The reader finds the hub (an Espressif USB port, `ota.ESPRESSIF_VID`, that
prints `H,` health lines by itself: a port is only ever read before that, it could be a controller interface;
the CU's and the interface's ports are skipped, a port found not to be the hub is not probed again until it is
unplugged) and reads it: `I,` / `H,` lines feed each node's rate and losses (sequence gaps) and, when someone
subscribed, the app's `radio.lines` events; `O,` lines are the answers of the worker's exchanges. The worker is
the only one that writes: the update protocol (`radio/ota.py`, the same code as `tools/espnow_ota.py`'s command
line, through `_Relay`, an `ota.Hub` whose answers come from the reader), `radio.set`, and an `O,?` every 2 s
while idle, one exchange at a time so that an answer never lands in another one. The ops never wait on the hub
but `radio.set` (an executor future); `radio.update` queues a job and its progress (`send` / `restart` /
`verify`, from `ota.update`'s `phase` callback) is in `state.radio.updates`. The threads only `notify` the app,
which brings their events into the loop with `call_soon_threadsafe`. The node images (`radio/images.py`) are
kept in `<data dir>/radio/images/` under their SHA-256, checked like the node checks them (ESP32 image,
`RLROLE` marker); "newest" is by the `built` stamp the library compiles into them, the one the node reports.
The CU by radio (transport `radio`, `radio/cu.py`): `RadioConnection` is a carreralib Connection on that same
port, so `CULink` runs on it as on a cable. Its `send` writes one `C,<hex>` line (the CU link's thread is a
second writer: every line is one write under `Radio.wlock`); the reader hands the bytes of the `C,` lines to
the open connection's queue (`Radio.cu_rx`) and marks node 0 heard; `recv` returns them up to `$`, or raises
after the wait. The radio loses exchanges, and what differs for it is in `cu/link.py` (`RADIO_*`): the link is
lost after 3 s without any reply instead of `max_timeouts` misses; the handshake, the C table and the update's
`GB` and lines are asked again when unanswered (never a button press: it could count twice); no letter is asked
again while its late reply may still come (`RaceControlUnit.doubt`, `_service`); the wait for a reply follows
the measured round trips; the C heartbeat is 150 ms. `link.radio` in the state is `Radio.cu_node()`.

**Refusals carry a reason.** `OpError` (`racelab/errors.py`) has an English message and an optional
`code` + `params`, sent in the error reply (see [api.md](api.md)) the way a log entry carries its `key`:
the page words the code in its own language instead of matching English text. The hardware tests'
codes are the keys `hw.why.<code>` of `web/js/i18n.js` (`tests/test_log_keys.py` checks both
languages), and `state.hwtest_why` gives the code that forbids each test right now, so the System page
does not re-derive it. Same for the link: `LinkState.error_code` (`no_version`: the CU answers but gives
no version, the sign of a CU left in its bootloader) lets `state.firmware.stuck` replace a match on the
English link error.

## 1. Link messages (`racelab/events.py`)

`StatusMsg`, `TimerMsg`, `LinkState` (its `error` is English text; `error_code`, when set, is the
stable reason), `LinkStats`, `BotSent`, `RawFrame` (see the file). Addresses are 0..7 (carreralib already removes the +1 of the
wire format). `host_t` = `time.monotonic()` on reception.

Start phases (`lights_for_phase`): 0 race/idle, 1 armed (5 red lights),
2..6 countdown (1..5 lights), 7 GO (lights out), 8..9 false start.

## 2. CU actions requested by the logic (`CUActions`)

The engine and the tower never talk to the link directly: they receive an
object implementing this protocol (the app wires it to `CULink`, the tests to
a recorder).

```python
class CUActions(Protocol):
    def press(self, button: int) -> None: ...        # T<n> (events.BUTTON_*)
    def reset_timer(self) -> None: ...               # =10
    def ignore(self, mask: int) -> None: ...         # :<mask> (bit = address excluded from timing)
    def clrpos(self) -> None: ...                    # position tower: clear
    def setpos(self, address: int, position: int) -> None: ...  # J word 6
    def setlap(self, lap: int) -> None: ...          # J words 17/18 (0..255)
```

All these methods are non-blocking (they enqueue).

## 3. Simulator (`racelab/sim/`)

```python
class Simulator:                                  # the virtual CU + the track, persistent
    def __init__(self, cfg: racelab.config.SimConfig, *, realtime: bool = True): ...
    def connect(self) -> SimConnection: ...       # raises carreralib.connection.ConnectionError if the link is cut
    def close(self) -> None: ...                  # stops the physics thread
    def step(self, dt: float) -> None: ...        # advance the physics (used with realtime=False by the tests)
    def drop_link(self, seconds: float) -> None:  # cut the active connection + refuse connect() for `seconds`
    def snapshot(self) -> dict: ...               # ground truth (see below)
    def track_geometry(self) -> dict: ...         # track drawing for the UI
    # "firmware" state that tests can inspect
    bot_mask: int; bot_gas: list[int]; lane_pending: int

class SimConnection(carreralib.connection.Connection):
    send(buf, offset=0, size=None) -> None
    recv(maxlength=None) -> bytes                 # same normalisation as SerialConnection.recv
    close() -> None
```

Replies (identical to what `SerialConnection.recv` returns, hence without `$`):

| Request | Reply |
|---|---|
| `0` | `b"05339"` + checksum (carreralib format `x4sC`) |
| `?` | a pending timer event `b"?" + Y(adr+1) + I(ts) + Y(sector) + C`, otherwise the status `b"?:" + 8Y fuel + Y phase + Y mode + B pitmask + Y display + C` |
| `J…` `T…` `=…` `:…` | echo of the letter (`b"J"`…) |
| `C` + 12 chars + checksum | firmware 338/339 (`[sim] firmware`): echo `b"C"` + the host throttle table of [bot-protocol.md](bot-protocol.md) (expires after 750 ms); other versions: `b""` |
| `B<adr><v>` | bot firmware: echo `b"B"` + the semantics of [bot-protocol.md](bot-protocol.md) (watchdog 1 s); stock firmware: `b""` (the CU answers `#`) |
| anything else | `b""` |

Frames must be parsed without error by `carreralib.ControlUnit.poll()` and
`.version()` (this is tested).

Physics: closed track (spline), 2 lanes of different lengths, lane
switches, pit lane, critical speed in corners (`v² · curvature > a_max` →
off the track, the car restarts after 2-4 s), fuel, J settings (speed,
brake, tank) remembered per car. Start sequence: `T2` at rest → phase 1;
`T2` in phase 1 → 2..6 (≈1 s each) → 7 (after a random delay) → 0. Throttle
> 0 during 2..6 → false start (phase 8 for 3 s, then 1). `T2` during the race
→ phase 1 (cars stopped). In phases 1..6 the cars do not move.

A car's throttle = `bot_gas[adr]` if the `bot_mask` bit is set (bot
firmware), otherwise the controller: a simulated "human" (`cfg.humans`) or 0.

`snapshot()`:
```json
{"t": 12.34, "phase": 0,
 "cars": [{"slot": 0, "s": 0.42, "lane": 0, "v": 2.1, "throttle": 7,
           "off": false, "pit": false, "fuel": 13.2, "controller": "bot"}]}
```
`s` = fraction of a lap, 0..1. `controller` ∈ `bot` | `human` | `none`.

`track_geometry()`:
```json
{"length_m": [18.2, 18.9], "points": [[x, y], ...], "lane_offset": 0.012,
 "changers": [0.18, 0.61], "pit": [0.80, 0.97], "finish": 0.0}
```
`points` = centre line normalised into [0,1]², ~200 points, in the driving direction.

## 4. Race engine (`racelab/race/`)

```python
class RaceEngine:
    def __init__(self, drivers: list[DriverConfig], race_cfg: RaceConfig,
                 actions: CUActions, *, tower: TowerManager | None = None,
                 on_event: Callable[[str, dict], None] = lambda n, d: None,
                 clock: Callable[[], float] = time.monotonic): ...
    # inputs
    def on_status(self, msg: StatusMsg) -> None
    def on_timer(self, msg: TimerMsg) -> None
    def tick(self, now: float | None = None) -> None          # 20 Hz
    # commands (ValueError if not allowed in the current state)
    def configure(self, settings: SessionSettings) -> None    # new session -> "grid"
    def start(self) -> None
    def pause(self) -> None
    def resume(self) -> None
    def stop(self) -> None                                    # -> "finished"
    def set_drivers(self, drivers: list[DriverConfig]) -> None
    # reads
    def snapshot(self) -> dict
    def laps(self, slot: int | None = None) -> list[dict]
    def results(self) -> dict
    state: str ; settings: SessionSettings
```

### Session types (`race/modes.py`)

`SessionSettings` (dataclass, serialisable): `type`, `laps`, `duration_s`,
`elim_every`, `episode_laps`, `rival_slot`, `rival_margin_pct`, `title`.
Fuel is not one: the CU's fuel switch sets it, and nothing on the serial line
can change it (the status reports it, `cu.fuel_mode`). `SESSION_TYPES`: metadata for the UI (label, description,
`advanced_only`, `uses_lights`, relevant parameters, and the rules the views share: `ranking` `best_lap` | `distance`,
`ends_on` `laps` | `duration` | `last_car` | none, `duration_required`). The engine's type sets (`BEST_LAP_TYPES`, `LAP_TARGET_TYPES`,
`TIMED_TYPES`, `DURATION_REQUIRED_TYPES`) are derived from it, and the web UI reads it from `meta` instead of naming types.

| type | UI name | lights | end | ranking |
|---|---|---|---|---|
| practice | Practice | no | optional `duration_s` | best lap |
| qualifying | Qualifying | no | `duration_s`, then the lap in progress | best lap |
| race | Race | yes | first to `laps`, then everyone at their next crossing | laps, then time |
| endurance | Endurance | yes | `duration_s`, then everyone at their next crossing | laps, then time |
| elimination | Elimination | yes | every `elim_every` laps of the leader, the last one is out; last car on track wins | laps, then time |
| rival (Advanced) | Beat the bot | yes | like race | laps, then time |
| training (Advanced) | AI training | no | endless, episodes of `episode_laps` laps per slot | best lap |

### States

`idle` → `configure()` → `grid` → `start()` → `starting` (lights) → GO → `running`
→ (`finishing`) → `finished`. `paused` from `running`/`finishing`.

- Session with lights: `start()` presses Start if the phase is 0; if the phase
  stays at 1 for more than 0.8 s and `auto_countdown` is set, it presses again
  (at most every 2 s). GO = transition from 2..6 to 7 or 0. Phase 8/9 → a
  `false_start` event, back to `grid`.
- Session without lights: `start()` → `running` immediately (if the CU is in
  phase 1, press Start to release the cars).
- The CU is the authority: in `running`/`finishing`, a phase 1..6 → `paused`
  (someone pressed Start on the CU, or `pause()`), then GO → resume.
  `pause()` = Start press; `resume()` = Start press.
- Elapsed time = time outside pauses since GO.

### Laps

- Only sector 1 counts a lap; sectors 2-3 = intermediate times.
- Duplicate filtering: the same (address, timestamp) is ignored; a crossing
  within `min_lap_ms` of the previous one is ignored.
- `grid_behind_line`: the first crossing after GO (or after `start()` without
  lights) is the reference (lap 0), not a lap.
- Lap time = difference of CU timestamps, modulo 2³².
- A lap that covers a pause = `neutralized`: counted, but excluded from best laps.
- Crossings are counted in `running`, `finishing` and `paused`
  (neutralized); ignored in `idle`/`grid`/`starting`/`finished`.
- A car with address 6/7 (ghost/pace) appears at its first crossing.

### Events emitted (`on_event(name, data)`)

| name | data |
|---|---|
| `session` | `{state, prev, type, title}` |
| `phase` | `{phase, lights, blink}` |
| `false_start` | `{}` |
| `crossing` | `{slot, sector, cu_ts}` |
| `lap` | `{slot, lap, ms, neutralized, personal_best, session_best, position}` |
| `sector` | `{slot, sector, ms}` |
| `positions` | `{order: [slot, ...]}` |
| `finish` | `{slot, position}` |
| `elimination` | `{slot, lap}` |
| `pit_in` / `pit_out` | `{slot, pits}` |
| `fuel_low` | `{slot, fuel}` |
| `episode_end` | `{slot, episode, laps, best_ms, mean_ms, laps_ms}` |

### `snapshot()`

```json
{
  "session": {"id": "20261010-171200-race", "type": "race", "title": "Race · 20 laps",
              "state": "running", "laps": 20, "duration_s": null,
              "elapsed_s": 83.2, "remaining_s": null, "leader_lap": 7,
              "best": {"slot": 2, "ms": 5123, "lap": 4},
              "flag": "green", "false_start": false},
  "cu": {"phase": 0, "lights": 0, "blink": false, "fuel_mode": true,
         "real_mode": false, "pit_lane": true, "lap_counter": false, "display": 6},
  "cars": [
    {"slot": 0, "name": "Carlos", "color": "#e5383b", "enabled": true,
     "position": 1, "grid": 2, "laps": 7, "last_ms": 5321, "best_ms": 5123, "best_lap": 4,
     "gap_ms": null, "gap_laps": 0, "interval_ms": null, "interval_laps": 0,
     "since_cross_ms": 1830, "sectors": [null, null, null],
     "last_pb": true, "last_sb": false, "recent": [5400, 5390, 5321],
     "fuel": 12, "pit": false, "pits": 1,
     "finished": false, "eliminated": false, "episode": null}
  ]
}
```
`flag`: `green` | `red` (pause) | `checkered` (finishing/finished) | `none`.
`gap_*` to the leader, `interval_*` to the car ahead (ms if on the same lap,
otherwise laps).

### Position tower (`race/tower.py`)

```python
class TowerManager:
    def __init__(self, actions: CUActions, *, enabled=True, min_interval_s=0.15): ...
    def clear(self) -> None
    def update(self, order: list[int], leader_laps: int) -> None   # desired state
    def tick(self, now: float) -> None                            # at most 1 operation per interval
```
Coalescing queue: only the most recent desired state counts; priority goes to
the lap counter, then P1, P2…; only what changed is sent.

### Recording (`race/recorder.py`)

```python
class SessionRecorder:
    def __init__(self, directory: Path): ...
    def begin(self, meta: dict) -> None
    def record(self, name: str, data: dict, t: float) -> None
    def end(self, results: dict) -> Path | None
    def list(self) -> list[dict]          # {id, type, title, started, duration_s, winner, path}
    def load(self, session_id: str) -> dict
```
One JSON file per session in `<data_dir>/sessions/`, written at `end()`
(and every 30 s during the session, with atomic writes).

## 5. Bots (`racelab/bots/`)

`BotManager`: 6 controllers (slots 0..5), and car 7 (slot 6) on a CU whose `C` table drives it
(`LinkState.bot_slots`, [bot-protocol.md](bot-protocol.md)). A slot is either human (no
`B`), or a bot with a driver: `manual` (a person: UI slider, pad, keyboard; Manual), `profile` (local
autopilot; Auto), `api` (external agent; AI). Safety:

- effective throttle = 0 on E-STOP, when the session is not running (`gated`),
  when the car has finished or is eliminated, when an API agent has been silent
  for more than `deadman_ms`, when the link is lost; a person's throttle and lane button are let go
  after 1.5 s without news of their page, or as soon as it closes;
- `max_throttle` ceiling;
- a profile that raises an exception is stopped (throttle 0), never left at its last value;
- `tick(snapshot, positions, geometry)`: profiles get their own car's `positions` (None when
  missing or older than 500 ms) and the track shape in `Context`, and must work without them
  (the `corners` profile falls back to the target pace);
- `Context` also carries the race state the race brain uses (the other profiles ignore it):
  `fuel` (own `cars[].fuel`), `in_pit` (`cars[].pit`), `fuel_mode` / `pit_lane` (`cu`),
  `session_laps` (the lap count of a lap-target session; once it is `finishing`, the car's current
  lap), `remaining_s` (timed session) and `others` (the other cars' fresh positions);
- the race brain (the bots extension `addons/bots`, `racelab_bots/brain.py`, profile kind `brain`, see [api.md](api.md#race-brain-profile-brain))
  wraps a pilot from its `PILOTS` registry and adds a lane planner, a pit planner and an arbiter
  behind the gates above. It asks for a lane change through the same path as the other profiles
  (`take_lane_request()` → `link.lane`), only while its car has a non-zero throttle; `brain_request()`
  (op `bot.brain`) is its one-shot test entry. `bots/__init__.py` imports it, which registers the kind;
- reference laps (`bots/reference.py`): the app feeds a `ReferenceRecorder` with `state.positions` on every
  tick while a session runs, and turns the `lap` events of the people's slots into speed profiles kept by a
  `ReferenceStore` (`<data dir>/ai/references/<layout>/`). `BotManager.references` (set by the app) is the
  lookup `Context.refs` gives the `copy` pilot (`racelab_bots/copy_pilot.py`), which follows such a profile. The
  bot drawer's AI panel (`web/js/views/ai-panel.js`) shows where the positions come from, the pilot, the
  planners and these references (ops `ai.references`, `ai.reference.delete`, `ai.record`);
- on reconnection: throttle 0 on every bot slot (the link does it before any
  other command), then the drivers resume;
- on shutdown: throttle 0 then `A` (if `release_on_exit`).

## 6. API ([`api.md`](api.md))

WebSocket `/ws` + REST `/api/*`, JSON. The web UI and the RL agents use the
same protocol.
