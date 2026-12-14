# Plugins, phase 1 — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** plugins described by a `plugin.json` manifest, listed generically in Settings › Extensions, installed on first switch-on (bots included).

**Architecture:** `racelab/plugins.py` replaces `racelab/addons.py`: it discovers manifests, installs packages (pip, background), runs process plugins, and reports state. The app exposes `plugin.set` / `state.plugins` / `meta.plugins`; the front draws the list and the popup from that data only. The bots plugin's switch is the server's mode (phase 1 special case by id, replaced by `register(api)` in phase 2).

**Tech Stack:** Python 3.11+, aiohttp, vanilla ES modules, pytest.

**Spec:** `docs/superpowers/specs/2026-12-14-plugins-design.md`

## Global Constraints

- Every existing op and state field keeps working: `mode.set`, `addon.set {addon, on}`, `state.addons` (camera / imu only, today's shape), `state.mode`.
- The core starts and runs a race with no plugin installed.
- Screen texts EN + FR, plain words, no internal names; plugin texts live in the manifests, status words in `i18n.js`.
- A malformed manifest is skipped and logged, never fatal.
- Python plugins installed while RaceLab runs: download, then RaceLab restarts by itself (`app.restart = True; request_quit()`), plugin on after the restart.
- `install.py` no longer installs `addons/bots`.
- Commits without Co-Authored-By / "Generated with" lines.

## Review Focus

- A plugin folder whose `plugin.json` is invalid JSON or lacks `id`/`name`: the others still load (test in Task 1).
- Bots switched on while a session runs, or with no CU: refused with a reason code the UI words (`why`: `busy`, `no_cu`, `old_cu`, `wait`) (test in Task 2).
- An old `settings.json` with `addons_on: ["camera"]`: camera comes back on (test in Task 2).
- Install fails (no network): the row says so in plain words, the switch goes back off (test exists in `test_addons.py`, moved to `test_plugins.py`).
- A process plugin that exits by itself: `error` set, `running` false (Task 1 test).

---

### Task 1: manifests + `racelab/plugins.py`

**Files:**
- Create: `racelab/src/racelab/plugins.py` (from `addons.py`, which is deleted)
- Create: `trackloc/plugin.json`, `addons/imu_fusion/plugin.json`, `addons/bots/plugin.json`
- Test: `racelab/tests/test_plugins.py` (replaces `test_addons.py`)

**Interfaces:**
- Produces:
  - `discover(repo: Path = REPO) -> dict[str, Manifest]`: reads `repo/*/plugin.json` and `repo/addons/*/plugin.json`; skips + logs a bad one.
  - `Manifest` (dataclass): `id, name, summary, adds (dict[lang, list[str]]), download_mb: int|None, dist: str|None, path: Path|None, extras: list[str], process: dict|None ({"module", "args"}), python: str|None, requires: list[str], folder: Path`; `texts() -> dict` (id, name, summary, adds, download_mb, kind: "process"|"python", requires) for meta.
  - `PluginRunner(manifests, log_dir, port, token)`: same methods as today's `AddonRunner` keyed by id (`install`, `start`, `stop`, `stop_all`, `running`, `error`, `installed: dict[str,bool]`, `installing: set`, `install_errors: dict`), plus `snapshot(on: list[str]) -> list[dict]` → `[{id, installed, installing, on, running, error}]`. `install` uses `pip install -e "<path>[extras]"` when extras exist. `start`/`stop` are no-ops for python plugins.
- Manifest texts (copy from today's `ext.camera.*`, `ext.imu.*`, `ext.bots.*` in `i18n.js`); `adds` (FR / EN):
  - camera: « Les voitures sur la carte de la page Course » / "The cars on the Race page map"; « Sa propre page pour viser et caler la caméra » / "Its own page to aim and fit the camera". `download_mb: 150`, package `trackloc`, path `.`, process `trackloc serve --racelab-url {ws} --port 8140`.
  - imu: « Les voitures sur la carte de la page Course, sans caméra » / "The cars on the Race page map, without a camera"; « Plus précis avec des capteurs IMU dans les voitures » / "More precise with IMU sensors in the cars". `download_mb: 5`, package `imu-fusion`, path `.`, process `imu_fusion --racelab {http} --port 8141`.
  - bots: « Un panneau Bots sur la page Course : l'ordinateur pilote les voitures que tu choisis » / "A Bots panel on the Race page: the computer drives the cars you choose"; « Les séances Contre la machine et Entraînement IA » / "The Beat the bot and AI training sessions"; « Conduire une voiture au clavier ou à la manette de jeu » / "Driving a car from a keyboard or gamepad"; « Un bouton STOP en haut de chaque écran (touche Échap) » / "A STOP button at the top of every screen (Escape key)". `download_mb: 1`, package `racelab-bots`, path `.`, extras `["mpc"]`, python `racelab_bots`, requires `["bots_cu"]`.

- [ ] Step 1: tests `test_discover_reads_the_three_manifests` (ids == {"camera","imu","bots"}, camera.process["module"] == "trackloc", bots.python == "racelab_bots"), `test_a_bad_manifest_is_skipped` (tmp repo with one good, one invalid-JSON, one without `id` → only the good one), `test_runner_start_stop_and_exit` (fake command `sys.executable -c "import time; time.sleep(30)"` starts/stops; `-c "raise SystemExit(3)"` → `error` starts with "stopped (code 3)").
- [ ] Step 2: run `.venv/bin/python -m pytest racelab/tests/test_plugins.py -q` → fails (no module).
- [ ] Step 3: implement `plugins.py`, write the three manifests, delete `addons.py`.
- [ ] Step 4: run → pass.
- [ ] Step 5: commit.

### Task 2: app wiring (ops, state, meta, persistence, bots = mode, restart)

**Files:**
- Modify: `racelab/src/racelab/app.py` (imports, `__init__`, `start`, `stop`, `snapshot`, `meta`, `_op_addon_set` → `_op_plugin_set`, `_ops`)
- Modify: `racelab/src/racelab/config.py` (`plugins_on` replaces `addons_on`; reading `addons_on` fills `plugins_on`)
- Test: `racelab/tests/test_plugins.py`

**Interfaces:**
- Consumes: Task 1 `discover`, `PluginRunner`.
- Produces:
  - op `plugin.set {plugin: str, on: bool}` (not `id`: the WebSocket request id) → `state.plugins`; op `addon.set {addon, on}` = `plugin.set` for camera / imu only.
  - `state.plugins`: runner snapshot + `why: "busy"|"no_cu"|"old_cu"|"wait"|None` (bots: from `advanced_unavailable()` + session state); bots `on` = `self.mode == "advanced"`, `installed` = runner's.
  - `state.addons`: `[{name, installed, installing, on, running, error}]` for camera / imu (alias).
  - `meta.plugins`: `[manifest.texts()]`.
  - bots on, installed: same checks and effect as `mode.set advanced`; off: `mode.set classic`. Not installed: background install, then `cfg.mode_choice = "advanced"`, save, `self.restart = True`, `request_quit()` (refused with OpError if `request_quit is None`, before downloading).
- [ ] Step 1: tests: move the four `test_addons.py` tests (op `plugin.set id=…`), plus `test_addon_set_alias_still_works`, `test_old_addons_on_is_read` (settings.json `{"addons_on": ["camera"]}` → `load_config(...).plugins_on == ["camera"]`), `test_bots_switch_is_the_mode` (installed: `plugin.set bots on` → `state.mode == "advanced"`, `plugins` bots `on` true; `mode.set classic` → bots `on` false), `test_bots_refused_during_a_session` (`race.setup` + start, then `plugin.set bots on` from classic → not ok, `why == "busy"`), `test_bots_install_restarts` (installed=False, fake install, fake `request_quit` → called, `app.restart` true, `cfg.mode_choice == "advanced"`).
- [ ] Step 2: run → fail.
- [ ] Step 3: implement.
- [ ] Step 4: run the whole suite `.venv/bin/python -m pytest racelab/tests -q` → pass.
- [ ] Step 5: commit.

### Task 3: generic list in Settings › Extensions

**Files:**
- Modify: `racelab/src/racelab/web/js/views/settings.js` (`buildExtensions`, `paintAddons` → `paintPlugins`, `setAddon` → `setPlugin`; the Bots row goes, it is a plugin row)
- Modify: `racelab/src/racelab/web/js/i18n.js` (drop `ext.camera.*`, `ext.imu.*`, `ext.bots.*`; keep/rename status words; add `ext.install_restart`, `ext.download_size`, `ext.adds`)

**Interfaces:**
- Consumes: `store.meta.plugins`, `state.plugins`, `botsUnavailable`-style reasons from `why` (`mode.why.no_cu`, `mode.why.old_cu`, `mode.why.wait`, `mode.busy`).
- Produces: one row per plugin: name and summary in the UI language (`lang` from `i18n.js`, fallback `en`), switch, status line. Popup when not installed: title `ext.install_title` ("Ajouter « {name} » ?" / "Add “{name}”?"), the `adds` bullets under `ext.adds` ("Ça ajoute :" / "It adds:"), `ext.download_size` ("Téléchargement : environ {mb} Mo" / "Download: about {mb} MB") when `download_mb`, and for `kind == "python"` `ext.install_restart` ("RaceLab redémarre tout seul à la fin, puis c'est allumé." / "RaceLab restarts by itself at the end, then it is on."); button `ext.install_go`.
- [ ] Step 1: implement; `confirmModal` takes a DOM node or text: check `components.js`, pass a node with the bullets.
- [ ] Step 2: verify in the sim (`racelab --sim --port 8191` with a scratch `-c` / `--data-dir`): three rows, camera/imu switch on/off, bots switch = mode (STOP appears/disappears), popup shown (by uninstalling nothing: open it through the row of a plugin faked uninstalled, or `confirmModal` from the console).
- [ ] Step 3: commit.

### Task 4: installer + docs

**Files:**
- Modify: `install.py` (no `addons/bots` in the core pip line; `OPTIONAL` loses `("addons/bots", "mpc")`)
- Modify: `addons/bots/README.md`, `docs/user-guide.md`, `docs/getting-started.md`, `docs/api.md` (`plugin.set`, `state.plugins`, `meta.plugins`; `addon.set` marked as an alias), `docs/architecture.md` if it says the bots come with RaceLab.
- [ ] Step 1: edit; `grep -rn "addons/bots\|addon.set\|addons_on" install.py docs racelab/src` shows only intended mentions.
- [ ] Step 2: full suite passes.
- [ ] Step 3: commit.
