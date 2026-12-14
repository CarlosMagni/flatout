# Plugins, phase 2 — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** a plugin brings its own screens and server commands; the bots' UI and bots-only commands move into `addons/bots`, so the core is a race app that runs the same with the bots plugin absent.

**Architecture:** server: a plugin's `web/` folder is served at `/plugins/<id>/`, and a python plugin's `register(api)` adds ops, state and session types that exist only while it is on. Front: `web/js/plugins.js` imports the module of every installed plugin at `hello` (each in its own try/catch) and gives it named slots in the core screens. The bots front (bots panel, profile drawer, race-brain panel, controllers) becomes `addons/bots/web/`.

**Tech Stack:** Python 3.11+, aiohttp, vanilla ES modules (no build), pytest.

**Spec:** `docs/superpowers/specs/2026-12-14-plugins-design.md` (sections 3, 4, "Decisions after the builder check"). Phase 1 plan: `docs/superpowers/plans/2026-12-14-plugins-phase1.md`.

## Global Constraints

- The core starts, runs a race and shows STOP for an API agent in advanced mode with the bots plugin absent (`racelab_bots` not importable).
- Stays in the core: `racelab/drive/`, `racelab/bots/` (BotManager, profiles, learned store, references), `mode` / `mode.set`, the driving ops `bot.take`, `bot.release`, `bot.throttle`, `bot.lane`, `bot.claim`, `bot.act`, `bot.unclaim`, `estop`, `estop.clear`, STOP and Escape in `app.js` / `views/screen.js`, the keyboard/gamepad sinks in `app.js` (they call driving ops), `input.js`.
- Moves to the bots plugin (registered by `racelab_bots.register(api)`): ops `bot.profile`, `bot.brain`, `bot.params`, `ai.references`, `ai.reference.delete`, `ai.record`; meta `pilots`; session types `rival` and `training` listed only while the plugin is on (their engine logic stays in `race/modes.py`).
- Every op name, argument and state field keeps its shape when the plugin is installed and on: `racelab/tests` passes unchanged except tests that assert the core *without* the plugin.
- A broken plugin module (import error, exception in a slot) is logged and skipped; the page still routes, STOP still works.
- Texts: the plugin's own words live in the plugin (`ui.texts({en, fr})`); keys used by the core stay in `i18n.js`. EN + FR, plain words.
- No build step, no new dependency. Commits without Co-Authored-By / "Generated with" lines.

## Review Focus

- Bots plugin installed but switched off: no bots panel on Race, no drawer, no controllers block, ops `bot.profile` etc. answer "plugin off", `rival` / `training` absent from `meta.session_types` (test in Task 1, browser check in Task 4).
- `racelab_bots` raising at import: RaceLab starts, the plugin row shows an error, the race works (test in Task 1).
- `/plugins/<id>/../../settings.json` style paths: refused (test in Task 1).
- A plugin module that throws in `register(ui)` or in a slot's `update`: other slots and the page keep working (Task 2: try/catch around each call).
- Switching the bots plugin on or off in Settings: the bots panel appears/disappears without a reload (slots re-evaluate `on` from state each update) (browser check in Task 4).

---

### Task 1: server — plugin web route and `register(api)`

**Files:**
- Modify: `racelab/src/racelab/plugins.py` (Manifest gains `web: str | None` from `"web"`; `texts()` adds `web_url` = `/plugins/<id>/<web>` when installed and `web` is set), `racelab/src/racelab/app.py` (instance op table, `PluginAPI`, gating), `racelab/src/racelab/api/server.py` (route `GET /plugins/{id}/{path:.+}`)
- Create: `racelab/src/racelab/plugin_api.py`
- Test: `racelab/tests/test_plugins.py`

**Interfaces:**
- Produces:
  - `class PluginAPI` (plugin_api.py), one per python plugin: `op(name: str, fn: Callable[[dict, str], Any])` (fn may be async; answers `OpError("<id> is off")` while the plugin is off), `state(key: str, fn: Callable[[], Any])` (added to the snapshot only while on), `meta(key: str, fn: Callable[[], Any])` (added to meta only while on), `session_types(keys: list[str])` (those `SESSION_TYPES` keys are listed in `meta.session_types` and accepted by `race.setup` only while on), `app` (the RaceLabApp), `on` (property).
  - `app.py`: at startup, for each installed python plugin, `importlib.import_module(m.python).register(api)`; any exception → logged (`plugin_failed` log key, `{name, error}`), `runner.install_errors[id]` set, plugin skipped. Op lookup: the instance table built from `_ops` + registered ops. "On" for `bots` = `self.mode == "advanced"` (phase 1 rule).
  - Server route: serves files under `<plugin folder>/<dirname of web>` only (resolve, then `is_relative_to`), 404 otherwise; same auth/origin checks as `/ui`.
- [ ] Step 1: tests: `test_register_adds_ops_only_while_on` (a fake plugin module in `tmp_path` via `sys.path` + a manifest with `run.python`: its op answers ok when on, refused when off), `test_a_plugin_that_fails_to_register_is_skipped` (register raises → app starts, plugin `error` set), `test_plugin_web_route_serves_only_its_folder` (GET `/plugins/bots/plugin.js` 200 when the file exists, `/plugins/bots/../plugin.json` 404, unknown id 404), `test_session_types_follow_the_plugin` (with a fake plugin registering `["rival"]`: off → `rival` not in `meta()["session_types"]` and `race.setup type=rival` refused; on → listed).
- [ ] Step 2: run `.venv/bin/python -m pytest racelab/tests/test_plugins.py -q` → new tests fail.
- [ ] Step 3: implement.
- [ ] Step 4: full suite `.venv/bin/python -m pytest racelab/tests -q` → pass.
- [ ] Step 5: commit.

### Task 2: front — plugin loader and slots

**Files:**
- Create: `racelab/src/racelab/web/js/plugins.js`
- Modify: `racelab/src/racelab/web/js/app.js` (load plugins at `hello` before routing the first time), `views/race.js` (slot `race.panels` after the timing/map row), `views/settings.js` (slot `settings.under.<id>` replaces `this.pluginSettings`), `views/system.js` (slot `system.panels` in the right column, before Advanced options), `racelab/src/racelab/web/js/i18n.js` (`addTexts(id, {en, fr})` merges `<id>.*` keys)

**Interfaces:**
- Produces (plugins.js):
  - `loadPlugins(meta, state): Promise<void>`: for each `meta.plugins` entry with `web_url`, `await import(web_url)` then `mod.default(ui)`, each in try/catch (`console.error` + continue). Idempotent per id.
  - `ui` given to a plugin: `{ id, slot(name, factory), texts(dict) }`; `factory(ctx)` returns `{ el: HTMLElement, update?(state), destroy?() }`; `ctx = { store, request, run, t, h, components, on: () => boolean }` (`on` reads `store.state.plugins[id].on`).
  - `mountSlot(name, host: HTMLElement): { update(state), destroy() }`: builds every registered factory for `name`, appends their `el` to `host`, shows each only while its plugin is on (`hidden` class), forwards `update` / `destroy`, each call in try/catch.
- [ ] Step 1: implement; core views call `mountSlot` once in their constructor and forward `update` / `destroy`.
- [ ] Step 2: verify in the sim with a throwaway plugin module (served by Task 1's route): a slot appears in `race.panels` only while its plugin is on; a module that throws leaves the page working. Remove the throwaway module.
- [ ] Step 3: full suite passes; commit.

### Task 3: move the bots front into the plugin

**Files:**
- Create: `addons/bots/web/plugin.js` (registers the slots, texts), `addons/bots/web/panel.js` (bots panel + `BotCard` from `views/race.js` `updateBots` / `BotCard` / `profileText` / `pilotLabel` / `brainIntent`), `addons/bots/web/drawer.js` (`openProfileDrawer` + `mapEditor` + `planOf` from `views/race.js`, and all of `views/ai-panel.js`), `addons/bots/web/controllers.js` (the Controllers block from `views/settings.js`: `buildControllers`, `buildPlayer`, `refreshPlayer`, `paintPads`, `paintMeters`, its part of `update`)
- Modify: `addons/bots/plugin.json` (`"web": "web/plugin.js"`), `views/race.js`, `views/settings.js` (remove the moved code), delete `views/ai-panel.js`; `i18n.js`: keys used only by the moved code move to the plugin's `ui.texts` (prefix `bots.`, rename at call sites)
- Slots: `race.panels` (bots panel), `settings.under.bots` (controllers). The plugin imports core modules by absolute URL (`/ui/js/dom.js`, `/ui/js/input.js`, `/ui/js/ui/components.js`, `/ui/js/store.js`).
- [ ] Step 1: move the code; `grep -rn "BotCard\|openProfileDrawer\|aiPanel\|buildControllers" racelab/src/racelab/web` finds nothing.
- [ ] Step 2: browser check in the sim (bots plugin installed): Race shows the bots panel while bots are on, the profile drawer opens and saves (`bot.profile`), Settings shows the controllers under Bots; bots off → all gone; Escape / STOP still work.
- [ ] Step 3: full suite passes; commit.

### Task 4: move the bots-only server ops into the plugin

**Files:**
- Modify: `addons/bots/src/racelab_bots/__init__.py` (`register(api)`: ops `bot.profile`, `bot.brain`, `bot.params`, `ai.references`, `ai.reference.delete`, `ai.record`; meta `pilots`; session types `["rival", "training"]`), `racelab/src/racelab/app.py` (remove those handlers from `_ops`; their bodies move, calling `api.app` objects), `racelab/src/racelab/race/modes.py` (no `advanced_only` gating left in `app.py:_op_setup` for these two; the plugin's `session_types` does it)
- Test: `racelab/tests/test_plugins.py`: `test_core_runs_without_the_bots_plugin` (monkeypatch discovery to drop `bots`: `race.setup practice` + `race.start` ok, `mode.set advanced` ok, `bot.take`/`bot.throttle` ok, `bot.profile` unknown op, `rival` not in `meta.session_types`).
- [ ] Step 1: failing test; Step 2: move; Step 3: full suite (existing `test_bots.py`, `test_reference.py`, `test_api.py` pass with the plugin installed); Step 4: commit.

### Task 5: docs

**Files:** `docs/api.md` (plugin web route, `register(api)` for plugin authors, which ops come from the bots plugin), `docs/architecture.md` (core vs plugins), `addons/bots/README.md`, the spec's status line ("phase 2 done").
- [ ] Step 1: edit; Step 2: commit.
