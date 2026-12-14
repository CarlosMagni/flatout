# RaceLab plugins: a race app, customised by plugins (design)

Status: approach A chosen by the owner on 2026-12-14. Phase 1 done (commits 2fdc4a4..2d9a2aa). Phase 2 planned
(`docs/superpowers/plans/2026-12-14-plugins-phase2.md`), **on hold** by the owner's choice (2026-12-14); not started in the code.

## Intent

RaceLab is a **race app**: a family must be able to run a race without meeting anything technical
("faut pas perdre les darons"). Everything beyond that (bots, camera, IMU tracking, what comes
next) is a **plugin**: not downloaded until it is wanted, invisible until it is switched on, and
when switched on it adds its own panels and commands to the app.

The owner's words for the UI: the front only *displays*; what a plugin is and what it adds is
written *elsewhere* (in the plugin), so the screen stays generic however many plugins there are.

## Where we are (commits efff7f6, 76a32ea, 9b6d517)

- Settings › Extensions: a Bots switch (the server's `mode.set` classic/advanced), and one switch
  per process add-on (Camera = `trackloc`, IMU = `addons/imu_fusion`), from `racelab/addons.py`
  (`ADDONS` dict, op `addon.set {addon, on}`, state `addons[]`). First switch-on installs the package
  with pip in RaceLab's venv, in the background, then starts it; no restart. Texts live in
  `web/js/i18n.js` (`ext.<name>.*`).
- The bots are half separate: the race brain and pilots are in `addons/bots` (entry point
  `racelab.bots`, loaded by `racelab.bots.profiles.load_extensions`). Everything else is in the
  core: `racelab/bots/` (BotManager: gate, dead man, E-STOP; profiles; learned store; references),
  `racelab/drive/` (CU / controller-interface link), about 20 ops (`bot.*`, `ai.*`, `test.*`,
  `bots.source`), the session types `rival` and `training` (`race/modes.py`, `advanced_only`), and in
  the front: `views/race.js` (bots panel, `BotCard`, profile drawer, ~450 lines), `views/ai-panel.js`,
  bot bits of `views/setup.js`, the Controllers panel of `views/settings.js`, `input.js` sinks, STOP and
  Escape in `app.js` and `views/screen.js`.
- Download weight: the bots need nothing heavy (numpy only for the `mpc` pilot). The camera pulls
  OpenCV (~120 MB). So for bots the point is mostly what is *seen*, for the camera also what is
  *downloaded*.

## Goals

1. One generic plugin list in Settings › Extensions, built only from data the plugins provide: name,
   one-line summary, what it adds (shown in the confirmation popup), download size, state.
2. A plugin can be listed before it is installed (its description is readable without installing).
3. Switching on an uninstalled plugin: popup "what this adds / what gets downloaded" → install in the
   background → on. No restart for process plugins.
4. A plugin can add, when on: panels in named places of the core screens, ops, state, session types,
   texts (EN/FR).
5. Bots become a plugin (phase 2). Off or not installed: no bots panel, no bots session types, no
   Controllers panel, no STOP in the top bar.
6. Adding a plugin touches only its own folder (+ nothing in core but, at most, a new slot).

## Non-goals

- Plugins from the internet / third parties, signatures, a store. Plugins come from this repository.
- Unloading Python code at run time. An in-process plugin switched off stops acting and disappears
  from the UI; its code leaves memory at the next restart.
- Dependencies or versions between plugins.
- Sandboxing: plugins are trusted code from the repository.

## Anti-goals (a failure even if it works)

- A parent sees a technical word, an install step they did not ask for, or a plugin panel while the
  plugin is off.
- The emergency stop depends on a plugin: a broken or missing plugin must never stop STOP / the dead
  man / the watchdog from working.
- An existing API client breaks: `mode.set`, `bot.*`, `addon.set`, `state.mode`, `state.bots`,
  `state.addons`, the MCP server keep working (aliases where names change).

## Approaches considered

- **A. Manifest + named slots (chosen).** Each plugin is a folder with a manifest; the core offers
  named places in its screens and a small registration API, front and back.
- B. Everything stays in the core, hidden until switched on (what exists today, generalised). Fast,
  but not an architecture: every new feature edits the core.
- C. Each plugin is its own web page, framed by the core. Most decoupled, but the bots panel must
  sit next to live timing and cars: an iframe would be slow and look foreign.

## Design

### 1. The manifest: `plugin.json` in the plugin's folder

Plain JSON, readable without installing anything. Example (camera):

```json
{
  "id": "camera",
  "name":    {"en": "Camera", "fr": "Caméra"},
  "summary": {"en": "Follows the cars with a camera above the track.",
              "fr": "Suit les voitures avec une caméra posée au-dessus de la piste."},
  "adds":    {"en": ["The cars on the Race page map", "Its own page to aim the camera"],
              "fr": ["Les voitures sur la carte de la page Course", "Sa propre page pour viser la caméra"]},
  "download_mb": 150,
  "package": {"dist": "trackloc", "path": "."},
  "run": {"process": {"module": "trackloc", "args": ["serve", "--racelab-url", "{ws}", "--port", "8140"]}}
}
```

- `id`: unique, `[a-z0-9_]+`, also the URL segment and the settings key.
- `name`, `summary`, `adds`: user words, EN and FR, no internal names. `adds` is the popup's list.
- `download_mb` (optional): shown in the popup when not installed.
- `package`: pip distribution name and its folder relative to the manifest (`pip install -e`).
  Absent = nothing to install (the plugin is plain files in the core's reach).
- `run`: exactly one of
  - `{"process": {"module", "args"}}`: a separate program (camera, IMU), as `addons.py` does today;
    `{ws}` / `{http}` are RaceLab's own address. Its own page appears through its connector card.
  - `{"python": "module:register"}`: imported into RaceLab (bots).
- `web` (optional): path of an ES module, relative to the manifest, served at
  `/plugins/<id>/<file>`; the front imports it when the plugin is on.
- `requires` (optional): conditions the core knows how to check, e.g. `"bots_cu"` (the CU or the
  controller interface can take software drivers). Unmet: the switch is greyed with the core's
  reason (today's `botsUnavailable`).

Discovery (builder's call made here): RaceLab reads `REPO/*/plugin.json` and
`REPO/addons/*/plugin.json` at startup. Nothing moves in the repository: `trackloc/plugin.json`,
`addons/imu_fusion/plugin.json`, `addons/bots/plugin.json`.

### 2. Server: the plugin registry (replaces `addons.py`)

- `racelab/plugins.py`: loads the manifests, keeps `enabled` (persisted, replaces `addons_on`;
  read the old key once), installs (today's pip code), starts / stops process plugins (today's
  `AddonRunner`), imports python plugins.
- Ops: `plugin.set {plugin, on}` (replaces `addon.set`, which stays as an alias), `plugins.list`.
- State: `plugins: [{id, installed, installing, on, running, error, why}]` (+ `addons` kept as an
  alias until the MCP server and docs move). Meta: `plugins: [manifest texts + web url]`, so the
  front has everything to draw the list.
- Python plugin API: the module's `register(api)` is called at startup when installed (enabled or
  not). `api` gives:
  - `api.op(name, fn)`: an op that answers "plugin off" while the plugin is off;
  - `api.state(key, fn)` / `api.meta(key, fn)`: contributions to the snapshot / meta, absent while off;
  - `api.session_type(key, spec)`: listed only while on;
  - `api.on_enable(fn)` / `api.on_disable(fn)`;
  - `api.app`: the RaceLabApp (trusted code; used by the bots plugin to reach the BotManager).

### 3. Front: generic list + slots

- **List** (Settings › Extensions): rows from `meta.plugins` + `state.plugins`: name, summary,
  switch, a status line in plain words. Switching on an uninstalled one opens the popup: title
  "Add <name>?", the `adds` bullets, the download size, button "Download and switch on". Nothing
  plugin-specific in the core's code or i18n.
- **Slots**: core screens declare named places with one helper, `slot(name)`, which mounts what
  the enabled plugins contribute and forwards `update(state)` / `destroy()`. First slots (phase 2):
  `race.panels` (below the timing), `race.car` (per car row action, if the bots need it),
  `settings.panels`, `system.advanced`, `topbar.right`, `screen.overlay` (big screen).
- **Plugin module** (`web` in the manifest): `export default function register(ui)` with
  `ui.slot(name, (ctx) => ({ el, update(state), destroy() }))`, `ui.texts({en: {...}, fr: {...}})`
  (merged into i18n, keys prefixed by the id), `ui.ops` = the core's `request` / `run`. `ctx` gives
  `store`, `t`, `h`, the shared components.
- Loading: at `hello`, `app.js` imports the modules of the enabled plugins, then routes. Switching a
  plugin with a `web` module on or off reloads the page (simplest; the switch is rare).

### 4. Bots as a plugin (phase 2)

Stays in the **core** (safety, and API agents use it without the bots plugin):
the drive layer (`racelab/drive/`), BotManager's gate / dead man / E-STOP, `mode` and the driving ops
`bot.take`, `bot.release`, `bot.throttle`, `bot.lane`, `estop`, `estop.clear`, and STOP + Escape
whenever `state.mode == "advanced"` (shown by the core, not by the plugin).

Moves to **`addons/bots`** (plugin `bots`, `run.python`, `web`):
- back: profiles beyond the safety core, brain, learned store, references (`ai.*`), `bot.profile`,
  `bot.learned`, `bot.forget`, `bot.brain`, `bot.params`, `bot.claim/act/unclaim`, the hardware test
  (`test.*`), the session types `rival` and `training` (their engine logic may stay in
  `race/modes.py` in this phase; the plugin only makes them listed);
- front: the bots panel and `BotCard`, the profile drawer and `ai-panel.js`, the Controllers panel,
  the bot naming in Setup, the `input.js` sinks;
- the plugin's switch drives `mode.set` (on = advanced), which stays the API's word.

### 5. Phases

1. **Registry + manifests + generic list** (the owner's immediate wish): `plugins.py`,
   `plugin.json` for camera and IMU (bots listed too, `run.python` pointing at a thin `register` that
   only maps the switch to `mode.set`), the generic list and popup, `addon.set` / `addons` aliases,
   tests. The camera/IMU texts leave `i18n.js` for their manifests.
2. **Slots + front plugin API + bots move**: slot helper, `ui.register`, move the bots code listed
   above, tests (the existing bots tests keep passing; a test that the core runs a race with the bots
   plugin absent: no `bot.profile` op, no bots state, no `rival` type, STOP still works for an API
   agent in advanced mode).

## Constraints

- Every existing op and state field keeps working (aliases), `racelab/tests` passes, the MCP server
  keeps its tools.
- The core must start and run a race with no plugin installed at all.
- Texts: EN and FR, plain words, no internal names on screen.
- Owner's rules: concise; commits without Co-Authored-By / "Generated with" lines.

## Decisions after the builder check (designer's calls, unless marked "owner")

- **Bots switch = `mode`.** The bots plugin stores no `enabled` of its own: on ⇔ `state.mode == "advanced"`.
  `mode.set` from the API moves the switch; the switch calls `mode.set`. With the plugin absent (phase 2),
  an API agent can still set advanced mode: the core shows STOP, there is no bots panel, no `rival` /
  `training` type, no `state.bots` profile data beyond what the driving ops need.
- **Python plugins and the entry point.** Phase 1 keeps `load_extensions()` and the `racelab.bots`
  entry point as they are (they register the pilot kinds). Phase 2: `racelab_bots.register(api)` does that
  registration and the entry point goes. `pip install -e addons/bots` against an editable `racelab`
  leaves the core alone (already satisfied).
- **Installing a python plugin while RaceLab runs needs a restart**: an editable install is only
  importable by a new interpreter. Flow: popup → download → RaceLab restarts by itself (the update
  restart that exists: `app.restart`, `request_quit`) → the plugin comes back on. The popup says so.
  Process plugins (camera, IMU) need no restart, as today.
- **Aliases.** `addon.set {addon, on}` and `state.addons` keep today's shape and only camera / imu.
  `addons_on` is read once into `plugins_on`; only `plugins_on` is written afterwards (no downgrade path).
- **Texts.** In phase 1, `ext.camera.*`, `ext.imu.*` and `ext.bots.*` move to the manifests. Status words
  (downloading, on, failed, restart) stay core texts.
- **Static route** `/plugins/<id>/…` serves only files under a discovered plugin's folder, path-checked.
  No page reload in phase 1 (no plugin has a `web` module yet).
- **Front safety.** Each plugin module is imported in its own try/catch: a broken plugin is logged and
  skipped, the app still routes. STOP and Escape stay in `app.js` / `views/screen.js` (core), never in a slot.
- **Discovery** reads `REPO/*/plugin.json` and `REPO/addons/*/plugin.json`; only folders holding a
  manifest are plugins. A malformed manifest is skipped and logged, never fatal.
- **Owner (2026-12-14): the bots are a plugin like the others**: `install.py` no longer installs
  `addons/bots`; the first switch-on downloads it, then RaceLab restarts with the bots on.

## Left to the builder

- Exact slot names beyond the first ones, and where each bots piece lands.
- Whether `plugins.list` is needed or meta + state are enough.
- How the old `addons_on` key migrates (read once, then write `plugins_on`).
- File layout inside `addons/bots/web/`.
