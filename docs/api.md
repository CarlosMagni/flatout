# RaceLab API

One API for both the web UI and agents (RL, scripts): JSON over WebSocket,
with a REST mirror for simple scripts. By default the server listens on
`127.0.0.1:8130` only; set `[api] token` in the TOML file to require a token.

- Driving (`bot.*`) only exists in **advanced mode** (the **Driving by RaceLab** switch in Settings → Extensions;
  `car.drive` switches it on),
  on a CU that takes software drivers: a stock V338/V339 (`C` command) or one with the bot
  firmware module (`B`), see [bot-protocol.md](bot-protocol.md).
- An agent can only drive the slots it has claimed (`bot.claim`).
- **Dead-man switch**: an agent that sends no action for `[safety] deadman_ms`
  (600 ms by default) has its throttle forced to 0. An agent that disconnects
  has its slots dropped to 0 (the bot keeps control of the slot).
- **E-STOP** (the `STOP` button in the UI): throttle 0 everywhere, and agents lose
  their claims. After it is cleared (by hand, in the UI), an agent has to
  `bot.claim` again: nothing restarts by itself at its old throttle.
- Bots only run during a running session (`running` / `finishing`), never
  during the start lights, never under E-STOP. An agent can pass `free: true`
  to `bot.claim` to drive outside a session (test bench).

## WebSocket `ws://localhost:8130/ws`

Query parameters: `agent=<name>` (the agent's identity, default `ui-<launch>-<n>`, never given twice; if the
name is already taken the server appends `#2`, `#3`…: the name actually used
is `hello.client`),
`state_hz=<n>` (state rate, 0.5..20, default 10), `token=<token>`.

### Messages received

```jsonc
{"type": "hello", "client": "rl-01", "meta": {…}, "state": {…}, "log": […]}  // on connection
{"type": "state", "data": {…}}                         // full state, at state_hz
{"type": "event", "name": "lap", "data": {…}, "t": 1234.5}
{"type": "reply", "id": 7, "ok": true, "result": …}    // reply to a command
{"type": "reply", "id": 8, "ok": false, "error": "slot 2 not claimed by this agent"}
{"type": "reply", "id": 9, "ok": false, "error": "E-STOP engaged: clear it first", "code": "estop", "params": {}}
{"type": "raw", "dir": "tx", "data": "B07", "t": …}    // raw frames (console subscription)
```

### Commands sent

`{"id": <n>, "op": "<op>", ...arguments}` — `id` is returned in the reply
(so `id` and `op` are reserved: no argument may use these names).

| op | arguments | effect |
|---|---|---|
| `state` | | full state (same content as the `state` messages) |
| `meta` | | session types, bot profiles, race brain pilots (`pilots`), drivers, saved drivers (`roster`), the garage (`garage`: cars without their photos), safety settings, track geometry (simulator) |
| `subscribe` | `state_hz?`, `raw?`, `radio?` | change the rate / subscribe to raw frames / to the radio hub's IMU lines (`radio.lines` events, see [Radio devices](#radio-devices-esp32)) |
| `race.setup` | `settings: {type, laps, duration_s, elim_every, episode_laps, rival_slot, rival_margin_pct, title, grid?, grid_from?}` | new session (state `grid`). `grid`: the starting order (slots, pole first): until a car is classified, `state.cars` comes in that order and each car has its `grid` place; `grid_from`: the recorded session it comes from (kept in the history) |
| `race.start` / `race.pause` / `race.resume` / `race.stop` | | session control (including the CU start lights). `race.start` and `race.resume` are refused (`link`) while the CU's link is down |
| `cu.press` | `button: pace\|start\|speed\|brake\|fuel\|code` | simulate a CU button. Now or never: refused (`link`) while the CU's link is down, and never sent later. The reply comes once the CU has answered; without an answer it is refused (`no_answer`): a cut takes up to 3 s to be noticed, the CU may have read the button or not |
| `drivers.update` | `drivers: [{slot, name?, color?, enabled?, car?, driven_by?}]` | drivers; refused (`session`) while a session runs. Each named driver of slots 1..6 is also saved in `meta.roster`. `driven_by`: `human` (a controller, default) or `bot` (slots 1..6, and 7 on a CU that drives car 7, `state.link.bot_slots`; that one is not kept across restarts, nor is a car driven by hand, `manual`, or by a program, `api`, unless it was the computer's before the claim: after a restart, or once the bots were off, it is its controller's again, never the computer's): in advanced mode a bot slot is taken with its saved profile, a human one released; in classic mode every slot is human whatever is saved. `state.driven_by` lists it per slot, as in effect |
| `roster.remove` | `name` | forget a saved driver (case aside); controllers and recorded sessions stay as they are |
| `garage.list` | | the garage: `[{name, scale, driver, notes, has_photo, updated, sections}]` (no photos; same as `meta.garage`). `sections`: what add-ons contributed to the car, by name (`physics`...), heads only: `{addon, version, ui_url, rev, updated, summary, source}`; `source` = the add-on now: `{addon, name: {en, fr}, installed, on, running}`. A section an add-on declares (`garage_sections`) and has not written yet is there with `rev: null`, `summary: null` and its add-on's `source` |
| `garage.get` | `name` | one car with its `photo` (JPEG data URL, cropped to the car; trackloc learns the car's look from it) and its section heads |
| `garage.section` | `name`, `section?` (default `physics`), `state?` | a section in full: the head + `data` (the add-on's figures); `state: true` adds the add-on's own running statistics. Not written yet: `rev` and `data` null, with its add-on's `source`; null when no add-on declares such a section |
| `garage.physics` | `name`, `state?` | `garage.section` of the `physics` section (the IMU add-on's measured profile of the car, see addons/imu_fusion/README.md) |
| `garage.section.set` | `name`, `section`, `addon` (plugin id), `base_rev` (the rev last read; absent for a new section), `version?`, `ui_url?`, `summary?`, `data?`, `state?` | an add-on writes its section: `data` merged by top-level key (null removes one), `summary` / `state` replaced when given. Refused if another add-on owns the section or `base_rev` is stale ("stale: ..."): read again, never overwrite blindly |
| `garage.save` | `name` (24 chars max, the key: case aside), `scale: "1:24"\|"1:32"`, `photo?` (JPEG data URL, 900 kB max), `driver?` (24), `notes?` (500), `replaces?` (the old name, when renaming) | add or change a car; returns `{name, garage}`; its sections are kept (through a rename too). Refused with a message for a bad name, scale or photo |
| `garage.delete` | `name` | remove a car; returns `{garage}` |
| `layout.set` | `name` (40 chars max, `""` = no name) | the track layout in use (`meta.layout`), written in each recorded session; refused (`session`) while a session runs |
| `bot.claim` | `slot`, `free?` | claim the slot for this agent (turns it into a bot, throttle 0). Refused (`held`) while a person drives the car, like `bot.take` |
| `bot.act` | `slot`, `throttle?` (0..15), `lane?` (bool) — or `actions: [{slot, throttle?, lane?}, …]` | agent action; refreshes the dead-man switch (without `throttle` it only refreshes: the throttle is unchanged) |
| `episode.reset` | `slot` | `training` session (AI training): new episode for this slot; the lap in progress (the one containing the stop) does not count. Returns the episode number |
| `bot.unclaim` | `slot` | the agent is done with the car: the computer drives it again if it did before the claim, else it stands at throttle 0 until somebody takes it (`car.drive`) |
| `car.drive` | `slot`, `who: carrera\|hand\|computer\|program\|nobody`, `sure?`, `was?` | who drives a car, in one word (`state.who`), with all that goes with it done in one go, the car at throttle 0: driving switched on if it was off (the other cars stay on their Carrera controllers), the car switched on. `carrera`: its Carrera controller. `hand`: a person through the client that asks, which then sends `bot.throttle`. `computer`: its saved profile. `program`: an agent (`bot.claim`). `nobody`: the person driving leaves it, to its Carrera controller; during a session it stands, free for another hand, and goes back at the end. Works in both modes. Refused with a `code`: `held` (another client drives it; `carrera` still works outside a session), `sure` (the computer or a program drives it: ask the person, then send `sure: true`), `session` (a car is not taken from its Carrera controller, nor given back to it, while one runs), `slot_disabled`, `no_such_car`, `link`, `no_cu`, `no_iface`, `old_cu`, `wait`. `was`: the name this client had before its connection broke, which the server may still believe in. Returns `{t, who}`: a state whose `t` is older does not know of it yet |
| `bot.take` | `slot`, `driver: manual\|profile\|api` | (UI) how a bot slot is driven; `manual` = Manual, `profile` = Auto, `api` = AI. Refused (`slot_human`) on a slot that is not `driven_by: bot` (also `bot.claim`); `bot.release` sets the slot back to `human` (locked during a session, like `drivers.update`) |
| `bot.release` | `slot` | give the slot back to the physical controller |
| `bot.throttle` | `slot`, `value` (0..15), `lane?` (bool) | (UI) everything the person driving by hand (fader, pad, keyboard) holds: the throttle, and the lane button. `lane: true` keeps the button down on the rails until a message without it, which a real changer needs (it reads the button while the car passes; through the `B` module, which has no held button, it is one press). Send it on every change, and again every 500 ms while anything is held: 1.5 s after the last one, or as soon as its client disconnects, both are let go. Refused when another client drives the car. A client that is not connected (REST, or a page that was closed) holds a car only while it speaks: 1.5 s later it is nobody's, and outside a session its Carrera controller's after 10 s (at once when a session is put on the grid). After a cut the client may not know of yet (1.5 s of silence, E-STOP, the CU's link back; `bots[].manual_cut`), messages with `lane` count again only once one said 0 and `false`. `hold: false` lets the car go to whoever takes it next (the page is no longer the one in front) |
| `bot.lane` | `slot` | one-shot lane change: the button down for 0.12 s |
| `bot.profile` | `slot`, `profile: {kind, …}` | *(bots plugin)* autopilot profile (Auto driver): `constant`, `target`, `rival`, `map`, `corners` or `brain` ([race brain](#race-brain-profile-brain)); the parameters and defaults of each kind are in `meta.profiles` |
| `bot.brain` | `slot`, `request: pit\|lane` | *(bots plugin)* race brain only (refused otherwise): one-shot test request, `pit` = pit at the next pit entry, `lane` = change lane at the next changer; timed by the brain like its own moves, dropped by a new session, an E-STOP or a reconnection |
| `bot.params` | `slot`, `params: {risk?, level?, as_held?}` | *(bots plugin)* race brain only: live parameters applied in place: `level` (0.5..1, scales every target speed), the MPC's `risk` (`"auto"`, the default, or 0..1) and the table pilot's `as_held` (0, the default, corners as before, to 1, as the car's drivers held them by its sheet); everything learned is kept, unknown keys are refused |
| `bot.learned` | `slot` | what is stored for the slot's layout and car (`stored`, the file's content, or null) and what the profile holds now (`live`); needs the manager's `store`, `layout` and `car_of` wired (see [learning](#what-a-bot-learns)) |
| `bot.forget` | `slot` | wipes the stored learning of the slot's layout and car, and what the profile learned: `{removed}` |
| `estop` / `estop.clear` | | emergency stop: throttle 0 on every bot |
| `mode.set` | `mode: classic\|advanced` | outside a session only |
| `car.program` | `slot`, `speed?`, `brake?`, `fuel?` (0..15) | program a car (outside a session); the values are kept per slot (saved with the settings) and shown in `cars[].settings` |
| `car.program_live` | `field?`, `level`, `current?` (1..10), `slot?` (0..5: also stored in `cars[].settings`, level mapped to 0..15) | set the level of the car on the track with the CU keys (SPEED/BRAKE/FUEL + START; the way that works on hardware 8) |
| `laps` | `slot?` | all the laps of the session |
| `results` | | ranking + laps |
| `sessions.list` / `sessions.get` | `session_id` | recorded sessions (also `GET /api/sessions/<id>`) |
| `qualifying.last` | | the latest recorded qualifying: `{session, started, title, order: [{name, car, color, best_ms}]}`, best lap first (`null` if none): the Session page offers it as a race's grid |
| `records.get` | | `{layout, layouts, records: {layout: [{name, ms, color, car, session, started}]}}`: each driver's best lap per layout, fastest first. Laps people drove only (no bot slot, no neutralized lap, no AI training, no default name); the virtual CU's sessions only while it is the CU in use |
| `ai.references` | *(bots plugin)* | `{layout, record, references: [{driver, key, ms, lane, date}]}`: the [reference laps](#reference-laps-and-the-copy-pilot) of the layout in use, fastest first (the speed profiles are not listed), and whether laps are being recorded |
| `ai.reference.delete` | `driver` (the `key`) | *(bots plugin)* delete that driver's reference on the layout in use (refused if there is none); returns the same as `ai.references` |
| `ai.record` | `on` | *(bots plugin)* record the people's best laps as references or not (default on; saved with the other settings); returns the same as `ai.references` |
| `sim.drop_link` | `seconds` | simulator: cut the link (watchdog test) |
| `firmware.images` | | available `.HMF` images (the ones you imported): `{id, name, label, tag, lines, size, sha256, source, status, issue, warning}` — `tag` and `status` (`recommended`, `stock`, `superseded`, `defective`, `unknown`) come from `firmware/manifest.json`, decided by the file's SHA-256 only (never its name) |
| `firmware.build_status` | | `{state, log, available, missing}`: `state` is `idle`, `building`, `done` or `failed`; `missing` lists the manifest tags not built yet |
| `firmware.build` | | starts building the images from source (`firmware/build.py`) in the background; progress in the `firmware_build` event and the state's `firmware_build` |
| `firmware.flash` | `image` (id), `confirm: "FLASH"`, `recovery?` | flash the CU (outside a session; refused for a `defective` image); progress in the `firmware` events and in `state.firmware` |
| `firmware.abort` | | interrupt the flash (the CU stays in its bootloader: run again with `recovery: true`) |
| `firmware.status` | | `{state: idle\|running\|verifying\|done\|failed, stage, done, total, image, recovery, started, eta_s, error, result, stuck}`; `stuck`: the update failed, or the CU is lost and answers without a version (stuck in its bootloader): only `recovery: true` gets it back |
| `radio.devices` | | the [radio devices](#radio-devices-esp32): `state.radio` plus `images` (every node image kept, newest first: `{id, name, role, elf, built, size, source, added}`) |
| `radio.update` | `node`, `image?` (an image id; default: the newest of the node's kind) | update an ESP32 node over the radio; returns at once with `{node, image, built, stage: "queued", done, total, error, started, finished}`, progress in `state.radio.updates` and `radio.update` events (`stage`: `queued` → `send` → `restart` → `verify` → `done` \| `failed`). Refused (`session`) while a session runs, for an image of another kind, for a node the hub does not list. Several queue one after the other |
| `radio.set` | `node`, `number?` (1..8), `tx_power?` (dBm, 2..21) | renumber a node or set its radio power, both kept in the node (no reflash); returns the device as in `state.radio.devices`. `number`, not `id` (the request's own field over the WebSocket). Refused while an update runs, for node 0 (the CU's), for a number another device has (`radio_id_taken`), and a renumbering while a session runs (`session`: its car would change mid-race) |
| `radio.build` | | builds the node firmwares from source with PlatformIO (`radio/images.py` `SOURCES`) in the background and adds the images; progress in `state.radio.build` (`{state: idle\|building\|done\|failed, log}`) and `radio.build` events. Refused when PlatformIO or the sources are missing (`state.radio.can_build`) |
| `track.set` / `track.positions` / `track.clear` | see [Track connector](#track-connector-track-shape--positions) | publish the track shape and car positions |
| `connector.set` / `connector.clear` | see [Connector card](#connector-card) | show or remove this connection's card in the UI |
| `plugin.set` | `plugin` (an id of `meta.plugins`: `bots`, `camera`, `imu`), `on` | switch a plugin ([`racelab/plugins.py`](../racelab/src/racelab/plugins.py), its `plugin.json`) on or off, remembered across restarts. Not installed: installs it in the background (pip), then switches it on; a `python` plugin (bots) restarts RaceLab for that. `bots` is the mode: on = `mode.set advanced`, same refusals. State: `plugins: [{id, installed, installing, on, running, error, why}]`, `why` = `busy` \| `no_cu` \| `old_cu` \| `wait` \| null; meta: `plugins: [{id, name, summary, adds, download_mb, kind, requires}]` (words per language) |
| `voice.status` | | the natural voice (Piper, French, local): `{available, installed, voice, installing, stage, done, total, error}`; `available` = `piper_tts` importable and the model in `<data dir>/voices/`. Also in the state as `voice` (install progress). `stage`: `package` \| `model` (`done`/`total` bytes) |
| `voice.say` | `text` (string, 1-200 characters, else refused) | `{wav}`: the text spoken as a base64 WAV (22050 Hz). Refused when the voice is not available. Cached on disk under `<data dir>/voices/cache/` (50 MB cap, oldest first) |
| `voice.install` | | user-triggered only: pip-installs `piper-tts` if missing (extra `voice`), then downloads the French voice (about 90 MB) to `<data dir>/voices/`, in the background; progress in the state's `voice`, outcome in the log (`voice_installed` / `voice_failed`) |
| `addon.set` | `addon` (`camera`, `imu`), `on` | former name of `plugin.set` for the process plugins; state `addons: [{name, installed, installing, on, running, error}]` kept too |
| `tower.reset` | | clear the position tower display |
| `log` | | the recent log entries (also sent in `hello`): `{t, level, text}`, plus `key` and `params` when the UI has a translation (`srv.<key>` in `web/js/i18n.js`) |
| `console.send` | `frame` | (advanced mode) send one raw frame, e.g. `"?"`; returns the CU's answer. `G`, `E`, `F`, `C` and `B` are refused |
| `console.trace` | `polls` (bool) | include the `?` polls in the raw-frame subscription |
| `cu.scan` | `timeout?` (2..15 s, default 5) | `{devices: [{transport: ble\|serial, device, label}], errors: […]}` |
| `cu.connect` | `transport: none\|ble\|serial\|radio\|sim`, `device?`, `stock?` (`radio`: through the radio hub and the CU's ESP32, see [Radio devices](#radio-devices-esp32)) | switch CU (outside a session): bots are stopped and handed back on the old one first; the choice is remembered |
| `interface.scan` | — | serial ports a [controller interface](controller-interface.md) could be on, Bluetooth ones included (on macOS, paired modules as `bt:<address>`, opened through RFCOMM): `{ports: [{device, label}], current, pairing}` (`pairing`: RaceLab can pair Bluetooth modules itself, macOS with blueutil) |
| `interface.bt_scan` | — | classic Bluetooth modules in range not paired yet (~10 s): `{devices: [{address, name}]}` |
| `interface.pair` | `address`, `name?` | pairs the module (PIN 1234, a stale pairing is dropped first), then uses its serial port as `interface.set` does |
| `interface.set` | `port` (serial port, `""` = remove) | choose the controller interface, outside a session: only the interface restarts (the CU link carries on); next to a real CU, the bots go through it; the choice is remembered |
| `app.quit` | | stop RaceLab: bots cut and handed back (refused during a firmware update) |
| `update.check` | | `{method: git\|zip, current, latest, available, current_date, latest_date}`: is a newer RaceLab on GitHub: the head of `main` for a clone, its newest commit that passed every check there for a download. Also in `state.update`, checked at launch and every 6 h |
| `update.apply` | | install it (git fast-forward, or the zip over the folder), then restart RaceLab; returns `{version}` once it is in place. Refused during a session or a flash. It goes on if the client leaves: `state.update.step` (`download`, `install`, `restart`) follows it, and `state.update.failed` keeps the reason if it did not work, the version of before being back |
| `link.bench` | `n?` (1..300, default 100) | hardware test: times `n` round trips of the CU's poll (nothing that can move a car); the `C` acknowledgement time comes from the frames the link sends, plus an idle "every slot on its controller" frame when no bot is active (never a frame that changes a bot). Returns `{n, answered, lost, min_ms, median_ms, p95_ms, max_ms, mean_ms, jitter_ms, histogram: [{from_ms, to_ms, count}], c_ack: {n, min_ms, median_ms, p95_ms, max_ms, mean_ms, jitter_ms} \| null, duration_ms, timed_out, transport, bot_transport}` (`timed_out`: the wait ended before `n` answers, the partial data is returned). p95 = nearest rank; jitter = mean absolute difference between consecutive samples |
| `test.pulse` | `slot`, `throttle` (1..6), `ms` (200..2000) | hardware test: the server takes the slot as a bot, holds the throttle for `ms` (clock started once the CU link applied it), then forces 0 and hands the slot back, in a `finally` (also on error, cancellation or a closed client). Out-of-range values are refused, never clamped; `[safety] max_throttle` can only lower the throttle. Returns `{slot, throttle, ms, acked, held_ms, applied_peak, gate, aborted: null\|estop\|link\|session, zeroed, released}` |
| `test.lane` | `slot`, `throttle?` (1..6, default 3), `ms?` (200..2000, default 2000) | like `test.pulse`, plus one lane request through the usual lane path once the throttle is applied; adds `lane_sent` |
| `test.handback` | `slot`, `throttle?` (1..6, default 3), `pause_ms?` (1000..2500, default 1500) | C transport only. Holds a throttle, then pauses the `C` heartbeat for `pause_ms` so that the CU's ~750 ms expiry hands the slot back (the app cannot observe it: the tester confirms). Then 0, heartbeat back, hand-back. The pause is a deadline in the link (3 s ceiling): it ends by itself, on E-STOP, on link loss and on any error, and when it ends by itself the bots are zeroed, never resumed. Refused unless every slot is free of bots. Returns `{slot, throttle, pause_ms, paused_ms, acked, aborted, zeroed, released}` |
| `test.report` | `report: {…}` (object, 200 kB max) | saves the report as `<data dir>/hardware-tests/hwtest-<date>.json` (name chosen by the server) after adding a `server` section (version, link, safety settings). Returns `{name, path, report}` |

**Bots plugin ops.** The ops marked *(bots plugin)* (`bot.profile`, `bot.brain`, `bot.params`,
`ai.references`, `ai.reference.delete`, `ai.record`), the `meta.pilots` key and the `rival` and `training`
session types come from the [bots plugin](../addons/bots/README.md) (`racelab_bots.register(api)`). They exist
only while it is on: while it is off the ops answer `bots is off`, `meta.pilots` is absent and `race.setup`
refuses the two types; with the plugin not installed the ops are unknown. The driving ops (`bot.take`,
`bot.release`, `bot.throttle`, `bot.lane`, `bot.claim`, `bot.act`, `bot.unclaim`), `estop` and `mode.set`
stay in the core.

The `test.*` ops are refused (error reply) during a running session, under E-STOP,
with the bots off, on a CU without bot support, on a slot already used as a bot
or owned by an API agent, on a disabled driver, and while another `test.*` op or
`link.bench` runs. `link.bench`, `test.pulse`, `test.lane` and `test.handback` wait for
their end: over the WebSocket they are answered in the background, so `estop` sent
meanwhile is processed at once (it ends the test early with `aborted: "estop"`).
While a `test.*` op runs, `bot.*` ops on its slot are refused (the throttle cap cannot be bypassed from another page). While one runs, `state.hwtest` is `{kind, slot, phase}` (`null` otherwise) and `hwtest`
events carry the phases (`run`, `paused`, `done`). `state.hwtest_why` is `{latency, move, handback}`: for
each kind of test (`link.bench`; `test.pulse` and `test.lane`; `test.handback`) the reason code that
forbids it right now, `null` when nothing does (the codes of the refusals above; a test already running is
`state.hwtest`).

Importing a radio node image: `POST /api/radio/upload?name=<file>.bin` with the raw file as the body (2 MB
max): an ESP32 application image carrying its kind's `RLROLE=<kind>;` marker, else refused.

Importing an image: `POST /api/firmware/upload?name=<file>.HMF` with the raw
file as the body. During a flash, every command other than reads and
`firmware.*` is refused.

### State (`state`)

See [architecture.md](architecture.md) §4 for `session`, `cu`, `cars`. In addition:

```jsonc
{
  "t": 1234.56,                 // server clock (s, monotonic)
  "mode": "advanced",
  "estop": false,
  "link": {"state": "connected", "transport": "ble", "version": "5339",
           "bots_supported": true,   // software drivers available on this CU
           "bot_transport": "C",     // "C" (stock CU) | "B" (bot firmware module) | "I" (controller interface) | null
           "bot_slots": 6,           // how many slots the bots can take, and entries in `bots`: 7 (slot 6 = car 7) on a CU that answers 8401 or more, not published yet
           "interface": null,        // controller interface: "connecting" | "connected" | "lost" | null (none, or virtual CU)
           "interface_kind": null, "interface_device": null, "interface_error": null,
           "interface_info": {},     // the device's last report, key=value (docs/controller-interface.md)
           "bot_module": false,      // the bot firmware module answered
           "rtt_ms": 21.4, "rx_per_s": 38.0, "error": null,
           // requests since this CU was chosen: sent, answered, left without a reply, and replies that came
           // after their request was given up; loss_pct: unanswered in the last second; round trips of the
           // last 200 answered
           "sent": 5120, "answered": 5118, "timeouts": 2, "late": 0, "loss_pct": 0,
           "rtt_p50_ms": 34.8, "rtt_p95_ms": 41.2,
           // transport "radio" only: the hub's port (null: no hub) and the CU's ESP32 (node 0) as the hub hears it
           "radio": {"hub": "/dev/cu.usbmodem1101", "node": "cc:68:c7:…", "online": true, "seen_s": 0.1}, …},
  "who": ["hand", "computer", "carrera", …],  // who drives each car, one word per slot the CU drives (6, or 7), in both modes:
           // carrera | hand (a person through a page: bots[].manual_by) | computer | program | nobody (it stands, its player gone;
           // or car 7, which no Carrera controller reaches). `car.drive` changes it. `driven_by` is its older form
  "bots": [{"slot": 0, "active": true, "driver": "api", "throttle": 7, "requested": 7,
            "applied": 7, "gate": null, "agent": "rl-01", "api_age_ms": 40,
            "lane_pending": false, "profile": {…},
            "manual_by": null,   // the client that drives it by hand (`bot.throttle`), null: nobody yet
            "manual_cut": false, // let go for them meanwhile: their hand has to be seen empty first
            "drive": null,   // corners profile (or a brain's corners pilot): "map" (from the map) | "pace" (fallback), else null
            "brain": null}], // race brain: {intent_key, intent_args, …}, see below; null for the other profiles
  "cars": [{"slot": 0, …, "controller": "api", "car": "Ferrari"}],   // controller: human (a car driven by hand too) | bot | api; car: the garage car on the slot (drivers config, "" = none)
  "connectors": [{"agent": "camera", "name": "Camera", "ui_url": "http://…", "status": "tracking"}],
  "radio": {"hub": null, "devices": [], …},  // the ESP32 radio network: see "Radio devices" below
  "positions": {"source": "sim", "age_ms": 0, "stale": false, "cars": [{"slot": 0, "s": 0.42, …}]},
  "sim": {"t": 12.3, "phase": 0, "cars": [{"slot": 0, "s": 0.42, "lane": 0, "v": 2.1, "off": false, …}]}
}
```

The virtual CU's `sim.cars[]` also carry `contacts: {caused, taken}` and `sim.contact_log` the last
contacts (`{t, by, hit, kind: rear|lane, closing, hard}`) when `[sim] contacts` is on (the `maison` preset).

`cars[].settings` = `{"speed", "brake", "fuel"}`, the last CU settings programmed on that car through
`car.program` / `car.program_live` (0..15; `null` for one never programmed from RaceLab): RaceLab cannot
read them back from the car. Saved with the settings, so they survive a restart.

`cars[].since_cross_ms` = time since the last line crossing, computed when the
state is emitted; `null` until the car has crossed the line in the session.
`lane: true` arms a lane change at the next switch (one-shot on the firmware
side); sending it again before the switch changes nothing more.

`positions`: car positions, provided by the virtual CU or by a track connector
(see below); `null` without a source. `sim`: details specific to the simulator
(only present with the virtual CU).

`gate` explains a throttle forced to 0: `estop`, `link`, `lights`, `session`,
`finished`, `agent`, `deadman`. On the real track, `positions` only exists if
a track connector is running: an agent that uses it must be able to drive
without it (`null` or `stale`), from `cars` (line crossings, lap times) and
the clock.

Autopilot `corners` ("Corner speed (map)") is a built-in Auto profile that drives from
`positions` and the track shape, with the virtual CU or any connector; it falls back to the
`target` behaviour when they are missing or older than 500 ms. Its parameters: `a_lat`
(m/s², start), `margin_pct`, `cap` (highest throttle), `latency_s` (0.1), `v_max`,
`tau_acc`, `tau_brake` (motor model), `f_max` (highest per-corner speed factor learned, default 1.2, hard ceiling 1.5: raise it once the real car's grip is measured), plus the `target` ones used by the fallback. When the positions go stale, the output never exceeds the last position-driven throttle for 1 s before falling back to target pace.

#### What a bot learns

Each corner (and each lane changer, see below) keeps a learned **limit** (a speed factor, 0.5..1.5) and a
**confidence** 0..1. The target speed is the limit minus a margin that shrinks as confidence grows. A clean
pass at the target raises confidence and nudges the limit up (+3 % when unsure, less when confident, smaller
after each crash there); a pass slower than predicted lowers confidence a little. An off track lowers the limit
under the speed it crashed at, records that crash speed and drops confidence a lot; confidence then regrows pass
after pass, and the limit stays under the recorded crash speed until it is full again: no permanent freeze. In
the first two laps, if every corner comes out consistently faster or slower than predicted, all the limits shift
together (one global factor, `learned.global`).

A **lane change** (`bot.lane`, the brain's own, a strategist's) arms the next changer: it counts as one more
corner (an S bend of twice the lane offset over `changer_len_m` of the track map, 0.8 m by default), so the
pilot slows enough before switching, learns that limit and records a crash there like in any corner.

The learning is saved per (layout name, car) in `<data dir>/bots/learned/<layout>__<car>.json` after each lap
(atomic write: corners' limits, confidences, crash speeds, last update, and for the MPC the motor model), and
reloaded when a bot is taken on the same layout with the same car. Confidence halves per week since the last
session; limits are kept. A file whose corner count differs from the track's is ignored.

`level` (0.5..1, default 1, a parameter of every pilot but the manual ones) scales every target speed, corners and
straights. Under 0.9 the bot also gets human-like imperfections, seeded per bot: its braking point is off by a few
cm and it reacts slowly to the start lights. `risk` of the `mpc` pilot is `"auto"` by default (from the corners'
confidences and the race: bolder with a car close ahead, calmer when leading comfortably or right after a crash);
a number 0..1 overrides it. When `state.cars[].settings` = `{speed, brake, fuel}` (0..15) is present, `speed` scales
the motor model's top speed prior (x0.85..1.15) and `brake` the braking prior (x1.25..0.75).

### Race brain (profile `brain`)

"Race brain" ("Cerveau de course") is an Auto profile made of a **pilot** (the throttle), a **lane
planner**, a **pit planner** and a small arbiter ([`racelab_bots/brain.py`](../addons/bots/src/racelab_bots/brain.py), the bots extension):

```jsonc
{"kind": "brain",
 "pilot": "corners",            // a name from meta.pilots ("corners", "target")
 "pilot_params": {"cap": 8},    // that pilot's own parameters (the profile of the same name)
 "lane": {"policy": "keep",     // keep | fastest | overtake | alternate
          "every": 1,           // alternate: a change every N laps
          "past_m": 0.6,        // the lane button stays down until the car is told this far past the changer (0: at the changer)
          "gap_m": 0.8,         // overtake: a slower car ahead in our lane, closer than this
          "avoid_m": [],        // m after the line: the lane changers where it never asks to change lane
          "clear_m": 0.4,       // a change needs the target lane free this far around the car
          "hysteresis_pct": 2.0, // fastest: the other lane must be this much faster (shorter path, or the clock's best clean timings, per stretch)
          "merge_s": 0.4,       // fastest, overtake: seconds a lane that ends in the other is held to cost (the car's power drops as it crosses the rail; 0: ignore)
          "d_min_m": 0.15, "d_max_m": 2.0, "latency_s": 0.25},  // request timing, see below
 "pit": {"policy": "auto",      // off | auto | now | ask (only when told to: the button, `request`)
         "reserve_laps": 2.0,   // auto: pit when the fuel left after the next lap < reserve × fuel per lap
         "last_laps": 1,        // auto: never in the session's last N laps (nor when the fuel is enough to finish)
         "min_laps": 5,         // auto: never two stops within N laps
         "throttle": 4,         // throttle cap in the pit lane
         "max_stop_s": 12.0,    // longest wait at the stop for a full tank
         "zone": null,          // [entry, exit] in lap fractions from the line; null = the track map's `pit`
         "lane": null}}         // lane the pit entry is taken from (0 | 1); null = either
```

- **Pilot**: `meta.pilots` is the registry (`PILOTS` in `brain.py`): `[{name, label, label_key,
  available, reason, needs, params: [{key, label_key, min, max, scale?, type?}], defaults}]`
  (`needs`: the inputs it drives from, else it falls back: `positions`, `speed`, `map`, `reference`;
  `type: "reference"` marks a param whose value is a driver key or `"best"`). The UI builds its pilot
  selector and the pilot's few fields from it. A new pilot is one module exposing `PILOT` plus one
  registry line (`"mpc": load_pilot("mpc")` for `racelab_bots/mpc.py`); if its module cannot be imported (a missing
  dependency) it is listed with `available: false` and the reason. In the pit lane (the CU's
  `cars[].pit`) the pilot is capped at `pit.throttle`, held at 0 at the stop (the middle of the pit
  zone; without a usable position, 0.5 s after the pit flag) until the tank reads 15 or `max_stop_s`,
  then leaves at the cap.
- **Arbiter**: the manager's gates (E-STOP, link, lights, session, finished) come first and are
  `fastest` chooses per stretch: at each lane changer it picks the lane whose path to the next decision point (next
  changer, forced move or pit entry) is shorter on the drawn track, or measured faster there once both lanes have 2
  clean timings, with `hysteresis_pct`, from the lane it will be on after the forced moves (a narrowing's merge) on the
  way. A pit stop plans through the switch points the same way (it arms at a narrowing's exit to reach the right lane,
  and asks for the pit entry right after it); the narrowing's exit changer is never refused as "in a single-file zone".
  unchanged, then pit (planned or requested) > a requested lane change > overtake > fastest lane >
  alternate > keep.
- **Timing**: a lane request goes out at most once per lane changer / pit entry pass, when that point is
  between `d_min_m + v × latency_s` and `d_max_m` (at least 0.5 m wide) ahead and the previous point is
  0.3 m behind, never in the pit lane. With the CU's pit lane on, the pit entry takes the request like a
  changer: a lane request is never sent with the pit entry next. Fractions: the map's `changers` / `pit`
  are along the drawn path, `pit.zone` and positions' `s` from the finish line.
- **Pit planner**: the fuel per lap is measured from `cars[].fuel` over the session's tanks (the first
  estimate after 2 laps). `now` pits once at the first opportunity, again after a new session, an E-STOP
  or a reconnection. Pit stops need `cu.fuel_mode` and `cu.pit_lane`.
- **Without positions** (missing, older than 500 ms, or without `v`), a map, `length_m`, changers or a pit
  zone, the planners that need them stop and say why; the pilot falls back like `corners` does. The brain
  never guesses a position to trigger a lane change or a pit entry.

`state.bots[].brain` (`null` for the other profiles):

```jsonc
{"intent_key": "brain.intent.pit", "intent_args": {"fuel": 3},   // a UI dictionary key + its values
 "pilot": "corners", "lane_policy": "alternate", "pit_policy": "auto",
 "next": "pit",              // what the next request will be: "pit" | "lane" | null
 "fuel_per_lap": 0.74,       // measured, null until known
 "lane_why": null, "pit_why": "brain.why.positions",   // why a planner is stopped (dictionary key), else null
 "pilot_why": null,          // why the pilot cannot do its best (copy: no reference, no speed...), else null
 "learned": {"corners": 9, "faster": 4, "slower": 1, "unsure": 1, "global": 1.0}}   // corners / mpc pilots, else null
```

### Reference laps and the copy pilot

RaceLab learns how a person drives. While a session runs (not an AI training one), it records each
car's `(s, v)` from `state.positions` (a track connector, or the virtual CU). When a lap ends
cleanly (the `lap` event, not neutralized, so not too fast either) and is that driver's best on the
layout, the lap's speed profile (`v` over `s`, 200 bins) replaces their reference in
`<data dir>/ai/references/<layout>/<driver>.json` (the folder and file names are hashes, like the
assembler's layouts; the file holds the driver's name, `ms`, `lane`, `date`, `v`). A lap needs a position
every 10 % of the lap at least and no off track. Only people are recorded: not the slots a profile or an
agent drives, not a default name (`Driver 3`). The virtual CU's references never mix with a real
track's. `ai.record` switches it off.

Pilot `copy` ("Copy a driver", in the brain's `PILOTS`): target speed = the reference's `v(s + lookahead_m)`
× `factor`; throttle = a feedforward from a speed-per-notch gain learnt online + a P/I correction on the
speed error. Params: `reference` (a driver `key`, or `"best"` = the fastest on the layout, default),
`factor` (0.7..1.1, 0.95), `lookahead_m` (0..2, 0.4), `kp` (0..5), `ki` (0..5), plus the `target` ones
(its fallback). Without positions carrying `v`, the track map (`length_m`) or a reference, it holds the lap
pace like `corners` and `state.bots[].brain.pilot_why` says which input is missing.

`intent_args` may carry `why` (a dictionary key, shown after the intent), `slot` (the car being
passed), `lane` (1 or 2), `fuel` (0..15) and `n` (laps).

### Radio devices (ESP32)

RaceLab owns the radio network of [firmware/esp32/README.md](../firmware/esp32/README.md) (`racelab/radio/`): it
finds the hub on USB by itself (an Espressif USB port that prints its `H,` health lines; never written to
before, and never the CU's or the controller interface's port), reads its lines and is the only one to write
to it. `state.radio`:

```jsonc
{
  "hub": {"port": "/dev/cu.usbmodem1101", "channel": 1, "packets_s": 100, "loss_pct": 0.4,   // null: no hub
          "listener": {"port": "/dev/cu.usbmodem2101", "packets_s": 100},  // a second hub that only listens; null: none
          // the CU node's journal (it keeps the crossings until acknowledged): active = the node has it
          "journal": {"active": true, "packets": 10, "events": 4, "repeats": 0, "missed": 0, "stale": 0}},
  "devices": [{
    "node": 1, "mac": "cc:68:c7:f8:64:cc", "role": "imu-node",   // 0 = the CU's node, 1..8 = the cars
    "online": true, "seen_s": 0.4,                              // a node says hello every 2 s; online = heard < 8 s ago
    "built": "Dec-16-2026_19:27:28", "elf": "2453b6af2dd9c670", "part": "app0", "state": "valid",
    "reset": "P/12",                                            // why it last booted (P power, B brown-out, W watchdog, X crash, S asked) and its boot count
    "tx_power": 8.5, "slot": 0,                                 // node n = car n (slot n-1), as the imu add-on's default map; null: no car
    "imu_hz": 100, "loss_pct": 0.5, "signal": "good",          // from its IMU stream (good < 2 %, fair < 10 %, poor); null without one
    // per hub that heard it in the last 3 s: its packets, the samples a later packet brought back, those lost
    // for good, its signal (dBm; a listener's only), and the samples that hub was the first to bring
    "hubs": {"main": {"packets_s": 97, "recovered_s": 3, "lost_s": 0, "rssi": null, "taken_s": 99},
             "listener": {"packets_s": 99, "recovered_s": 1, "lost_s": 0, "rssi": -58, "taken_s": 1}},
    "update": {"image": "36a5b2a6c635", "built": "Dec-17-2026_10:02:00"}  // a newer image of its kind; null: up to date
  }],
  "updates": [{"node": 1, "stage": "send", "done": 48000, "total": 757280, "image": "…", "built": "…", "error": null, …}],
  "latest": {"imu-node": {"id": "…", "built": "…", …}},       // the newest image per kind
  "build": {"state": "idle", "log": ""}, "can_build": true
}
```

A device is its MAC: its `node` is the number the hub last gave for it (the hub keeps a renumbered node's old
number listed until it restarts; an older report under another number is ignored). Two devices may show the same
`node` (two fresh cars, both number 8): the ops reach the one the hub heard last; renumber it, then the other.
`radio.set` with `number` returns once the hub sends to the new number (the node's next hello, ~2 s).

"Update available" = the node's `elf` differs from the newest image of its kind and that image is not
older than what it runs (`built`, the stamp the node reports and the image carries). Events: `radio.hub`
(`{port}` found, `{port: null, lost}` unplugged), `radio.listener` (the same, for the listener), `radio.update`
(each stage), `radio.build`.

**The CU by radio.** `cu.connect {transport: "radio"}` (or `racelab --radio`) puts the CU link on the hub: the
CU's serial protocol in the hub's `C,` lines, to the ESP32 inside the CU (node 0, `cu-node`), instead of the
Carrera Bluetooth module. Everything works as on a cable (status, laps, buttons, bots through the `C` table,
firmware update); what the radio loses is asked again, and `state.link` counts it (`sent`, `answered`,
`timeouts`, `late`, `loss_pct`, `rtt_p50_ms`, `rtt_p95_ms`, `radio`). Without a hub, or before the hub has
heard node 0, the link stays `connecting` with the reason in `error` and connects by itself when they appear.
Updating node 0's own ESP32 (`radio.update`) stops the CU link for the ~50 s of the transfer.

The hub's IMU lines go only to a client that asked (`subscribe {radio: true}`, `false` to stop): `radio.lines`
events, `{"lines": [[rx, "I,1,…"], [rx, "H,…"], …]}`, batched every 20 ms, `rx` the server's
`time.monotonic()` on arrival. The imu add-on ("Tracking without a camera") reads them that way when RaceLab
starts it.

### Events useful to an agent

`crossing` (raw line crossing, `cu_ts` in ms on the CU clock), `cu_lane` (`{slot, sensor}`: which finish-line
sensor, 0 = A or 1 = B, one per lane, saw that car at its last crossing; our hardware 8 firmware only, once per
crossing, up to ~2 s after it), `lap`,
`session`, `phase`, `episode_end` / `episode_reset` (`training` session),
`bots_reset` (reconnection: throttle set back to 0), `agent_lost`
(disconnection, or `reason: "estop"`), `estop`.

On the real track there is no geometry (`meta.track` is `null`): an agent's
reference lap time has to be calibrated on the first laps (or on
`session.best`).

## Track connector (track shape + positions)

On the real track the CU only reports line crossings. A **connector** (a
camera above the track, an estimator, another program) can provide the shape
of the circuit and the position of the cars; RaceLab publishes them in
`state["positions"]`, in the same format as the virtual CU. An agent written
for the simulator therefore reads the same fields on the real track.

| op | arguments | effect |
|---|---|---|
| `track.set` | `geometry: {points, y_axis?, finish?, pit?, changers?, lane_offset?, name?, length_m?}` | declare the shape; returns the normalised shape |
| `track.positions` | `cars: [{slot, s, lane?, v?, off?, conf?, why?, heard?}]` | current positions, at the connector's rate (20-60 Hz) |
| `track.clear` | | remove the shape and the positions |

Conventions:

- `lane` left out: not known. The state then carries `lane_known: false` (and `lane: 0`): the map draws the car between the
  lanes, the bots drive the tighter of the two.
- `why`, with `off: true`, when the connector can tell: `"crash"` (it tumbled out of its slot), `"stall"` (it stopped on a
  dead spot) or `"cut"` (it lost its power or its radio while driving). Any other value is ignored.
- `heard`: seconds since the car itself was last heard (its sensor's last sample), when the connector listens to it. Its place
  since then is worked out: a car told driving on may have gone off 1 s ago.
- `points`: closed centre line, in the driving direction, in the connector's
  units (pixels of a top-down image, centimetres…), 8 to 4000 points.
  `y_axis: "down"` for image coordinates. RaceLab maps everything into [0, 1]²,
  y axis pointing up.
- `lane_offsets` (assembled layouts): per lane, the offset of its slot from each of the `points` (m, + = left). Not
  always ±`lane_offset`: the slots come together in a hairpin set or a narrowing. The bots, the position fusion and
  the virtual CU take each slot's own curvature from it.
- `single_file: [[from, to], ...]` (optional): stretches where the two slots come closer than a car is wide
  (assembled layouts: the narrowing and the hairpin set; computed by `assembler.build`, `CAR_WIDTH_MM` 80):
  two cars cannot be side by side there. Lap fractions like `changers` (`from` > `to` = across the line);
  `single_file_merging`: per zone the slot that rides into the other (0 left, 1 right) or `null`. The
  virtual CU collides cars overlapping in a zone whatever their lane (`[sim] contacts`), the MPC pilot
  follows the car ahead in either lane there and the race brain never asks for a lane change ending in one.
- `merges: [{at, from_lane, to_lane}]` (optional): forced merges, a car on `from_lane` is put on `to_lane` at
  the lap fraction `at`, no choice. Carrera's digital narrowing is one slot in its middle: the slot on its
  narrowing side runs into the straight one (the merge), and its exit is a digital switch like a lane
  changer, published as an ordinary entry of `changers` with `changer_moves` `to_left` / `to_right` (the
  moving-side slot): a car goes straight unless its lane-change request is on. `changer_estimated[i]` is true
  when that changer's sensor position is an estimate (the narrowing's exit: 100 mm before the split).
- `finish`, `pit: [start, end]`, `changers`: fractions **along the path**,
  starting from the first point.
- `s` of the cars: fraction of a lap **from the finish line** (0 = line), like
  the CU timing. `lane`: 0 = left lane in the driving direction. `v` in m/s,
  `off` = off the track, `conf` = the connector's confidence in the position, 0..1 (all optional; `conf` is passed on only when sent). The published car also carries `lane_known: false` when the
  connector sent no `lane` (it then reads as 0).
- `off: true` with no `why` and a `v` of 0.15 m/s or more: the bots take that car for one that drives with a silent sensor, and follow it.
  A connector that does not say why tells a car that left the track at `v` 0, or leaves `v` out.
- `lane_offset`: distance between the centre line and a lane, in the units of
  the points.
- `length_m`: lap length in metres (a number: the centre line; or `[lane 0, lane 1]`
  like the virtual CU). Optional, but the `corners` autopilot (curvature in metres) needs it:
  without it that profile holds its target lap time instead.
- One connector at a time: the one that declared the track owns it. **If it
  disconnects, the shape and the positions disappear** (and so does the map in
  the UI); without a shape there is no map, but positions that are sent are
  still published.
- Positions older than one second: `stale: true` (the map greys them out, the
  RL environment ignores them).
- With the virtual CU, the CU itself provides the track: `track.*` is refused.

```jsonc
// state["positions"]
{"source": "camera", "age_ms": 32, "stale": false,
 "cars": [{"slot": 0, "s": 0.42, "lane": 1, "v": 2.3, "off": false}]}
```

A `track` event (`{geometry}`, `null` when the track is removed) is emitted on
every shape change. Full example:
[`racelab/examples/track_connector.py`](../racelab/examples/track_connector.py)
(positions estimated from the CU's lap times; a model for a camera connector).
On the client side: `RaceLabClient.set_track()`, `send_positions()`,
`clear_track()`.

### Connector card

Any connector (a camera program, light gates...) can show up in the UI with a link to
**its own page**. RaceLab never renders that page: the UI shows a chip (name, status, an
"Open" link opening a new tab) in the Race view's track panel header and in System.
Independent of `track.*`: a connector without a track can have a card, and it is **not**
refused with the virtual CU.

| op | arguments | effect |
|---|---|---|
| `connector.set` | `name` (1..40 chars), `ui_url?` (http/https only, <= 300 chars), `status?` (<= 80 chars) | set this connection's card (replaces the previous one); returns `{agent, name, ui_url, status}` |
| `connector.clear` | | remove this connection's card |

- The UI adds `lang=en|fr` (its current language) to the `ui_url` query, keeping the
  existing query, so a connector page can follow the UI language.
- One card per agent connection. It is **removed automatically when that agent
  disconnects** (same as the `track.*` ownership).
- Text is trimmed and must not contain control characters. Over-long values and any
  `ui_url` that is not `http://` or `https://` with a host (`javascript:`, `data:`,
  `file:`, relative URLs...) are refused, never truncated; a refused call keeps the
  previous card.
- `state["connectors"]`: `[{agent, name, ui_url, status}]` (empty list when none), and a
  `connectors` event `{connectors: [...]}` on every change.
- Python: `RaceLabClient.set_connector(name, ui_url=None, status=None)` and
  `clear_connector()` (same on `SyncClient`).

## REST

```bash
curl localhost:8130/api/state
curl -X POST localhost:8130/api/race.setup -d '{"settings": {"type": "training", "episode_laps": 5}}'
curl -X POST localhost:8130/api/race.start
curl -X POST -H 'X-Agent: script' localhost:8130/api/bot.claim -d '{"slot": 0, "free": true}'
curl -X POST -H 'X-Agent: script' localhost:8130/api/bot.act -d '{"slot": 0, "throttle": 6}'
curl -X POST localhost:8130/api/estop
```

Reply: `{"ok": true, "result": …}` or `{"ok": false, "error": "…"}` (HTTP 400). `error` is English
text. When the refusal has a stable reason, the reply also has `code` and `params` (the hardware tests'
refusals: `link`, `bots`, `session`, `mode`, `estop`, `transport`, `bots_active`, `busy`, `slot_api`,
`slot_bot`, `slot_disabled` and `slot_human` (also from `bot.take` / `bot.claim`, with `held`), `no_throttle`, `no_answer` from `cu.press`): a page words the
code in its own language, an agent can branch on it.
With REST the agent's identity is the `X-Agent` header; the dead-man switch
applies in the same way (send `bot.act` again at least every 600 ms).

## Plugin files

`GET /plugins/<id>/<path>` serves a plugin's web files (what `meta.plugins[].web_url` points to, set only
once the plugin is installed). Only files under the folder of the manifest's `web` module are served: never
`plugin.json`, the python code or anything above (`..`, links); anything else is `404`. Like `/ui/`, never cached.

## Writing a plugin

A plugin is a folder with a `plugin.json` at the repository root or under `addons/`
([`racelab/plugins.py`](../racelab/src/racelab/plugins.py) finds it; a bad manifest is skipped with a warning),
for example [`addons/bots/plugin.json`](../addons/bots/plugin.json). Fields:

| field | meaning |
|---|---|
| `id` | `[a-z0-9_]+`, unique |
| `name`, `summary` | `{"en": …, "fr": …}`, shown in Settings › Extensions |
| `adds` | `{"en": [...], "fr": [...]}`: what it adds, listed in the confirmation popup |
| `download_mb` | size shown before the first install |
| `package` | `{dist, path, extras}`: pip distribution, its folder, optional extras (`pip install -e`) |
| `run` | `{"process": {"module", "args"}}` (a separate process) or `{"python": "<module>"}` (imported into RaceLab) |
| `web` | its front ES module, relative to the folder |
| `requires` | what it needs (e.g. `bots_cu`: a CU that takes software drivers) |
| `garage_sections` | the sections it writes on the garage's cars (e.g. `["physics"]`): a car without one still lists it, with the add-on's status (`garage.list`) |

**Python** (`run.python`): the module's `register(api)` is called once at start for an installed plugin, on or
off. `api` is a `PluginAPI` ([`plugin_api.py`](../racelab/src/racelab/plugin_api.py)): `api.op(name, fn(args, client))`
(may be async), `api.state(key, fn)`, `api.meta(key, fn)`, `api.session_types([...])`, `api.on`, and `api.app`
(trusted code). Ops, state, meta and types exist only while the plugin is on (ops answer `<id> is off`). A
plugin that raises in `register`, takes an op name already used or names an unknown session type is skipped:
the app runs without it and its row shows the error.

**Front** (`web`): `export default function register(ui)`, run when the plugin is installed
([`web/js/plugins.js`](../racelab/src/racelab/web/js/plugins.js)). `ui.texts({en, fr})` adds words (keys read as
`<id>.<key>`); `ui.slot(name, factory)` fills a slot with `factory(ctx)` returning `{el, update(state), destroy()}`,
shown only while the plugin is on; `ui.provide(name, value)` hands a core screen something it calls in place
(a car's sheet opens the computer's settings through `bots.profile`). Slots: `race.panels`, `system.panels` and
`settings.under.<id>` (under that plugin's own switch). `ctx` has `store`, `request`, `run`, `t`, `h`,
`components` and `on()`. A module that throws is logged and skipped; the page keeps working.

## Security

The server drives real cars, so any web page open in your browser must not be able to
reach it. Two checks run on every request, before the token:

- **Host** (DNS rebinding): the `Host` header must be an IP address, `localhost`, the
  `[app] host` the server is bound to, or a name in `[api] allowed_hosts`
  (e.g. `["pit-pc.local"]` to reach a LAN machine by name). Otherwise `403`.
- **Origin** (cross-site requests, `/ws` and `/api/*`, GET included): a request that
  carries an `Origin` header (every browser page does) must be same-origin: same
  scheme, host and port as the request's own `Host`. Otherwise `403`. The UI is served
  by the server itself, so it always passes, including as a `RaceLab.app` window and
  from a tablet on the LAN (`[app] host = "0.0.0.0"`, open `http://<LAN IP>:8130`).
  Use the same name in the address bar as in `allowed_hosts`.
- A request **without** `Origin` (the Python client, curl, scripts) is not a browser
  page and is allowed.
- `[api] allowed_origins = ["http://dash.example:3000"]` lists foreign pages that may
  connect anyway (default: none). It is meant for WebSocket clients; no CORS headers are
  sent, so a foreign page cannot read REST replies. Behind a TLS proxy, list the
  `https://` origin here too.

`[api] token` is separate and still applies on top of these checks.

## MCP server (AI assistants)

`racelab/src/racelab/mcp_server.py` puts this API behind the Model Context Protocol, so an AI
assistant (Claude Code, Claude desktop…) can read everything and act, with the server's own rules:

    pip install -e "racelab[mcp]"
    claude mcp add racelab -- <venv>/bin/python -m racelab.mcp_server

Tools: `racelab_state`, `racelab_meta`, `racelab_ops` (every command with its description, op
`ops.list`), `racelab_op` (run any command), `racelab_sessions` / `racelab_session` (recorded laps
and events), `racelab_log`, `racelab_watch` (listen to the pushed events for up to 120 s) and
`racelab_docs` (this file). It connects as agent `mcp`; `RACELAB_URL` and `RACELAB_TOKEN` set
where and how. Bots drive real cars: the op `estop` stops them all.

## Python client

See [`racelab/src/racelab/client/`](../racelab/src/racelab/client) and
[`racelab/examples/`](../racelab/examples): `RaceLabClient` (asyncio),
`SyncClient` and `RaceLabEnv` (Gymnasium interface: `reset()` / `step()`).
