"""Plugins (plugins.py): manifests, the runner, and the app's plugin.set (install once, start, stop, remembered)."""

import asyncio
import importlib
import json
import sys
import time

from aiohttp.test_utils import TestClient, TestServer
from yarl import URL

from racelab import app as app_module, plugins
from racelab.api.server import create_web_app
from racelab.app import RaceLabApp
from racelab.config import load_config

from .test_api import make_config, op, run, started, stopped, wait_until

SLEEPER = [sys.executable, "-c", "import time; time.sleep(30)"]


# ------------------------------------------------------------ manifests and runner

def test_discover_reads_the_three_manifests():
    found = plugins.discover()
    assert {"camera", "imu", "bots"} <= set(found)
    assert found["camera"].process["module"] == "trackloc"
    assert found["bots"].python == "racelab_bots" and found["bots"].requires == ["bots_cu"]
    assert found["camera"].name["fr"] == "Caméra" and found["camera"].adds["en"]


def test_a_bad_manifest_is_skipped(tmp_path):
    for name, text in {"good": json.dumps({"id": "good", "name": {"en": "Good"}, "summary": {"en": "x"}}),
                       "broken": "{not json", "noid": json.dumps({"name": {"en": "No id"}}),
                       "list": "[]",
                       "badpackage": json.dumps({"id": "bp", "name": {"en": "x"}, "summary": {"en": "x"}, "package": "x"}),
                       "badprocess": json.dumps({"id": "bq", "name": {"en": "x"}, "summary": {"en": "x"},
                                                 "run": {"process": "x"}})}.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / "plugin.json").write_text(text)
    assert list(plugins.discover(tmp_path)) == ["good"]


def test_runner_start_stop_and_exit(tmp_path, monkeypatch):
    found = plugins.discover()
    runner = plugins.PluginRunner(found, tmp_path, 8130)
    runner.installed["camera"] = True
    monkeypatch.setattr(plugins.PluginRunner, "command", lambda self, pid: SLEEPER)
    runner.start("camera")
    assert runner.running("camera")
    runner.stop("camera")
    assert not runner.running("camera")
    monkeypatch.setattr(plugins.PluginRunner, "command", lambda self, pid: [sys.executable, "-c", "raise SystemExit(3)"])
    runner.start("camera")
    runner.procs["camera"].wait(5)
    assert runner.error("camera").startswith("stopped (code 3)")
    runner.start("bots")  # a python plugin: nothing to run
    assert "bots" not in runner.procs


# ------------------------------------------------------------ the app

def fake_plugins(monkeypatch, installed=True):
    monkeypatch.setattr(plugins, "is_installed", lambda dist: installed)
    monkeypatch.setattr(plugins.PluginRunner, "command", lambda self, pid: SLEEPER)


def entry(state_list, pid):
    return next(p for p in state_list if p["id"] == pid)


def test_switch_on_starts_it_off_stops_it_and_it_is_remembered(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            r = await op(client, "plugin.set", plugin="camera", on=True)
            assert r["ok"]
            cam = entry(r["result"], "camera")
            assert cam["on"] and cam["running"] and cam["error"] is None
            assert load_config(None, data_dir=str(tmp_path)).plugins_on == ["camera"]
            proc = app.plugins.procs["camera"]
            assert not (await op(client, "plugin.set", plugin="nope", on=True))["ok"]
            await op(client, "plugin.set", plugin="camera", on=False)
            assert proc.poll() is not None and not app.plugins.running("camera")
            assert load_config(None, data_dir=str(tmp_path)).plugins_on == []
        finally:
            await stopped(app, client)

    run(main())


def test_addon_set_alias_still_works(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            r = await op(client, "addon.set", addon="imu", on=True)
            assert r["ok"] and app.plugins.running("imu")
            addons = {a["name"]: a for a in app.snapshot()["addons"]}
            assert set(addons) == {"camera", "imu"}
            assert set(addons["imu"]) == {"name", "installed", "installing", "on", "running", "error"} and addons["imu"]["on"]
            assert not (await op(client, "addon.set", addon="bots", on=True))["ok"]
        finally:
            await stopped(app, client)

    run(main())


def test_old_addons_on_is_read(tmp_path):
    (tmp_path / "settings.json").write_text(json.dumps({"addons_on": ["camera"]}))
    assert load_config(None, data_dir=str(tmp_path)).plugins_on == ["camera"]


def test_started_again_with_racelab_and_stopped_with_it(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)

    async def main():
        cfg = make_config(tmp_path)
        cfg.plugins_on = ["imu"]  # as read back from settings.json
        app, client = await started(cfg)
        proc = app.plugins.procs["imu"]
        imu = entry(app.snapshot()["plugins"], "imu")
        assert imu["on"] and imu["running"] and imu["installed"] and imu["error"] is None
        await stopped(app, client)
        assert proc.poll() is not None

    run(main())


def test_first_switch_on_installs_then_starts(tmp_path, monkeypatch):
    fake_plugins(monkeypatch, installed=False)

    def install(self, pid):  # pip, without the network
        self.installed[pid] = True

    monkeypatch.setattr(plugins.PluginRunner, "install", install)

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            r = await op(client, "plugin.set", plugin="camera", on=True)
            assert r["ok"] and not entry(r["result"], "camera")["running"]
            assert entry(r["result"], "camera")["installing"]  # the reply already says so
            assert await wait_until(lambda: app.plugins.running("camera"))
            assert app.cfg.plugins_on == ["camera"]
        finally:
            await stopped(app, client)

    run(main())


def test_a_failed_install_says_why_and_leaves_it_off(tmp_path, monkeypatch):
    fake_plugins(monkeypatch, installed=False)

    def install(self, pid):
        self.install_errors[pid] = "installation failed (code 1): no network"
        raise RuntimeError(self.install_errors[pid])

    monkeypatch.setattr(plugins.PluginRunner, "install", install)

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            await op(client, "plugin.set", plugin="camera", on=True)
            assert await wait_until(lambda: entry(app.snapshot()["plugins"], "camera")["error"])
            cam = entry(app.snapshot()["plugins"], "camera")
            assert "no network" in cam["error"] and not cam["on"] and not cam["running"]
        finally:
            await stopped(app, client)

    run(main())


# ------------------------------------------------------------ bots: the switch is the mode

def test_bots_switch_is_the_mode(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)

    async def main():
        app, client = await started(make_config(tmp_path, mode="classic"))
        try:
            r = await op(client, "plugin.set", plugin="bots", on=True)
            assert r["ok"] and app.snapshot()["mode"] == "advanced" and entry(r["result"], "bots")["on"]
            await op(client, "mode.set", mode="classic")
            assert not entry(app.snapshot()["plugins"], "bots")["on"]
        finally:
            await stopped(app, client)

    run(main())


def test_bots_refused_during_a_session(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)

    async def main():
        app, client = await started(make_config(tmp_path, mode="classic"))
        try:
            assert (await op(client, "race.setup", type="practice"))["ok"]
            assert (await op(client, "race.start"))["ok"]
            assert entry(app.snapshot()["plugins"], "bots")["why"] == "busy"
            assert not (await op(client, "plugin.set", plugin="bots", on=True))["ok"]
            assert app.snapshot()["mode"] == "classic"
        finally:
            await stopped(app, client)

    run(main())


def test_bots_install_restarts(tmp_path, monkeypatch):
    fake_plugins(monkeypatch, installed=False)
    monkeypatch.setattr(plugins.PluginRunner, "install", lambda self, pid: self.installed.__setitem__(pid, True))

    async def main():
        app, client = await started(make_config(tmp_path, mode="classic"))
        quits = []
        app.request_quit = lambda: quits.append(1)
        try:
            assert (await op(client, "plugin.set", plugin="bots", on=True))["ok"]
            assert await wait_until(lambda: quits)
            assert app.restart and app.cfg.mode_choice == "advanced"
        finally:
            await stopped(app, client)

    run(main())


def test_bots_restart_waits_for_the_end_of_the_session(tmp_path, monkeypatch):
    fake_plugins(monkeypatch, installed=False)

    def install(self, pid):  # slow enough for a race to start meanwhile
        time.sleep(0.3)
        self.installed[pid] = True

    monkeypatch.setattr(plugins.PluginRunner, "install", install)

    async def main():
        app, client = await started(make_config(tmp_path, mode="classic"))
        quits = []
        app.request_quit = lambda: quits.append(1)
        try:
            assert (await op(client, "plugin.set", plugin="bots", on=True))["ok"]
            assert (await op(client, "race.setup", type="practice"))["ok"]
            assert (await op(client, "race.start"))["ok"]
            assert await wait_until(lambda: app.plugins.installed["bots"])
            await asyncio.sleep(1.5)
            assert not quits  # not in the middle of a race
            assert (await op(client, "race.stop"))["ok"]
            assert await wait_until(lambda: quits, timeout=5)
        finally:
            await stopped(app, client)

    run(main())


def test_bots_not_installed_are_never_shown_on(tmp_path, monkeypatch):
    fake_plugins(monkeypatch, installed=False)  # e.g. an old settings.json still says advanced

    async def main():
        app, client = await started(make_config(tmp_path, mode="advanced"))
        try:
            assert not entry(app.snapshot()["plugins"], "bots")["on"]
        finally:
            await stopped(app, client)

    run(main())


def test_no_cu_gives_the_reason_and_refuses_bots(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)

    async def main():
        cfg = make_config(tmp_path, mode="classic")
        cfg.connection.transport = "none"
        app = RaceLabApp(cfg)  # not test_api.started: it waits for a connected CU
        client = TestClient(TestServer(create_web_app(app)))
        await client.start_server()
        await app.start()
        try:
            assert entry(app.snapshot()["plugins"], "bots")["why"] == "no_cu"
            assert not (await op(client, "plugin.set", plugin="bots", on=True))["ok"]
            assert app.snapshot()["mode"] == "classic"
        finally:
            await stopped(app, client)

    run(main())


def test_camera_comes_back_from_an_old_addons_on(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)
    (tmp_path / "settings.json").write_text(json.dumps({"addons_on": ["camera"]}))

    async def main():
        cfg = load_config(None, data_dir=str(tmp_path))
        cfg.connection.transport = "sim"
        app, client = await started(cfg)
        try:
            assert app.plugins.running("camera")
        finally:
            await stopped(app, client)

    run(main())


def test_the_plugins_are_worked_out_once_per_state(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            calls = []
            real = app.plugins_state
            monkeypatch.setattr(app, "plugins_state", lambda: calls.append(1) or real())
            app.snapshot()
            assert len(calls) == 1
        finally:
            await stopped(app, client)

    run(main())


def test_a_plugin_gets_the_racelab_data_folder(tmp_path):
    found = plugins.discover()
    runner = plugins.PluginRunner(found, tmp_path / "logs", 8130, data_dir=tmp_path / "data")
    runner.installed["camera"] = True
    runner.command = lambda pid: [sys.executable, "-c", "import os; print(os.environ['RACELAB_DATA_DIR'])"]
    runner.start("camera")
    runner.procs["camera"].wait(5)
    assert (tmp_path / "logs" / "camera.log").read_text().strip() == str(tmp_path / "data")


def test_interface_source_without_an_interface_says_so(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)

    async def main():
        cfg = make_config(tmp_path, mode="classic")
        cfg.connection.bot_source = "interface"  # forced, but no interface set
        app = RaceLabApp(cfg)
        client = TestClient(TestServer(create_web_app(app)))
        await client.start_server()
        await app.start()
        try:
            assert await wait_until(lambda: app.link_info["state"] == "connected")
            assert "controller interface" in app.advanced_unavailable()
            assert entry(app.snapshot()["plugins"], "bots")["why"] == "no_iface"
        finally:
            await stopped(app, client)

    run(main())


# ------------------------------------------------------------ phase 2: register(api) and the web route

def fake_python_plugin(tmp_path, monkeypatch, module, source, web=None):
    """A plugin `<module>` (folder <tmp>/repo/<module>, run.python) next to the real ones; its code on sys.path."""
    folder = tmp_path / "repo" / module
    (folder / "src").mkdir(parents=True)
    (folder / "src" / f"{module}.py").write_text(source)
    manifest = {"id": module, "name": {"en": module}, "summary": {"en": "x"}, "run": {"python": module}}
    if web:
        manifest["web"] = web
    (folder / "plugin.json").write_text(json.dumps(manifest))
    monkeypatch.syspath_prepend(str(folder / "src"))
    monkeypatch.delitem(sys.modules, module, raising=False)  # also removed again after the test
    importlib.invalidate_caches()
    found = {**plugins.discover(), **plugins.discover(tmp_path / "repo")}
    monkeypatch.setattr(app_module, "discover_plugins", lambda: found)
    return folder


def test_register_adds_ops_only_while_on(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)
    fake_python_plugin(tmp_path, monkeypatch, "fake_ops", (
        "def register(api):\n"
        "    api.op('fake.hello', lambda args, client: 'hello ' + client)\n"
        "    api.state('fake', lambda: {'n': 1})\n"
        "    api.meta('fake_meta', lambda: [1, 2])\n"))

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            r = await op(client, "fake.hello")
            assert not r["ok"] and "off" in r["error"]
            assert "fake" not in app.snapshot() and "fake_meta" not in app.meta()
            assert (await op(client, "plugin.set", plugin="fake_ops", on=True))["ok"]
            assert (await op(client, "fake.hello")) == {"ok": True, "result": "hello test"}
            assert app.snapshot()["fake"] == {"n": 1} and app.meta()["fake_meta"] == [1, 2]
            assert entry(app.snapshot()["plugins"], "bots")["error"] is None  # racelab_bots registered too
        finally:
            await stopped(app, client)

    run(main())


def test_a_plugin_that_fails_to_register_is_skipped(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)
    fake_python_plugin(tmp_path, monkeypatch, "fake_broken", "def register(api):\n    raise RuntimeError('boom')\n")
    fake_python_plugin(tmp_path, monkeypatch, "fake_noimport", "raise ImportError('gone')\n")

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            assert "boom" in entry(app.snapshot()["plugins"], "fake_broken")["error"]
            assert "gone" in entry(app.snapshot()["plugins"], "fake_noimport")["error"]
            assert any(e.get("key") == "plugin_failed" for e in app.log)
            assert (await op(client, "race.setup", type="practice"))["ok"]
            assert (await op(client, "race.start"))["ok"]
        finally:
            await stopped(app, client)

    run(main())


def test_plugin_web_route_serves_only_its_folder(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)
    folder = fake_python_plugin(tmp_path, monkeypatch, "fake_web", "", web="web/plugin.js")
    (folder / "web").mkdir()
    (folder / "web" / "plugin.js").write_text("export default function register(ui) {}")

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            texts = next(p for p in app.meta()["plugins"] if p["id"] == "fake_web")
            assert texts["web_url"] == "/plugins/fake_web/web/plugin.js"
            r = await client.get(texts["web_url"])
            assert r.status == 200 and "register" in await r.text()
            for path in ("/plugins/fake_web/plugin.json",  # its folder, but not under web/
                         "/plugins/fake_web/web/%2E%2E/plugin.json",
                         "/plugins/fake_web/web/..%2Fplugin.json",
                         "/plugins/fake_web/web/%2E%2E/%2E%2E/%2E%2E/settings.json",
                         "/plugins/nope/web/plugin.js",
                         "/plugins/camera/plugin.json"):  # no web module
                assert (await client.get(URL(path, encoded=True))).status == 404, path
        finally:
            await stopped(app, client)

    run(main())


def test_session_types_follow_the_plugin(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)
    fake_python_plugin(tmp_path, monkeypatch, "fake_types", "def register(api):\n    api.session_types(['rival'])\n")
    found = {pid: m for pid, m in app_module.discover_plugins().items() if pid != "bots"}  # the only one bringing rival
    monkeypatch.setattr(app_module, "discover_plugins", lambda: found)

    async def main():
        app, client = await started(make_config(tmp_path))  # advanced: only the plugin's switch is left
        try:
            assert "rival" not in app.meta()["session_types"] and "practice" in app.meta()["session_types"]
            r = await op(client, "race.setup", type="rival")
            assert not r["ok"] and "off" in r["error"]
            assert (await op(client, "plugin.set", plugin="fake_types", on=True))["ok"]
            assert "rival" in app.meta()["session_types"]
            assert (await op(client, "race.setup", type="rival"))["ok"]
        finally:
            await stopped(app, client)

    run(main())


def test_racelab_bots_failing_at_import_leaves_the_race_working(tmp_path, monkeypatch):
    from racelab.bots import profiles
    fake_plugins(monkeypatch)
    monkeypatch.setitem(sys.modules, "racelab_bots", None)  # any import of it raises ImportError
    monkeypatch.setattr(profiles, "_loaded", False)  # the entry point is tried again too

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            assert entry(app.snapshot()["plugins"], "bots")["error"]
            # a plugin that failed to load ships no screens and is not shown on (no "unknown command" toasts)
            assert not entry(app.snapshot()["plugins"], "bots")["on"]
            assert next(m for m in app.meta()["plugins"] if m["id"] == "bots")["web_url"] is None
            assert "practice" in app.meta()["session_types"]
            assert (await op(client, "race.setup", type="practice"))["ok"]
            assert (await op(client, "race.start"))["ok"]
        finally:
            await stopped(app, client)

    run(main())


def test_core_runs_without_the_bots_plugin(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)
    found = {pid: m for pid, m in plugins.discover().items() if pid != "bots"}
    monkeypatch.setattr(app_module, "discover_plugins", lambda: found)

    async def main():
        app, client = await started(make_config(tmp_path, mode="classic"))
        try:
            assert (await op(client, "mode.set", mode="advanced"))["result"] == "advanced"
            assert "rival" not in app.meta()["session_types"] and "training" not in app.meta()["session_types"]
            assert "pilots" not in app.meta()
            assert not (await op(client, "race.setup", type="rival"))["ok"]
            assert (await op(client, "drivers.update", drivers=[{"slot": 1, "driven_by": "bot"}]))["ok"]
            assert (await op(client, "race.setup", type="practice"))["ok"]
            assert (await op(client, "race.start"))["ok"]
            assert (await op(client, "bot.take", slot=1, driver="manual"))["ok"]
            assert (await op(client, "bot.throttle", slot=1, value=5))["ok"]
            r = await op(client, "bot.profile", slot=1, profile={"kind": "constant", "value": 10, "ramp_s": 0})
            assert not r["ok"] and "unknown" in r["error"]
            assert "bot.profile" not in {o["op"] for o in (await op(client, "ops.list"))["result"]}
            assert (await op(client, "estop"))["ok"]
        finally:
            await stopped(app, client)

    run(main())


def test_the_bots_ops_and_types_follow_the_bots_switch(tmp_path, monkeypatch):
    fake_plugins(monkeypatch)

    async def main():
        app, client = await started(make_config(tmp_path, mode="classic"))
        try:
            for name in ("bot.profile", "bot.params", "ai.references", "ai.record"):
                r = await op(client, name, slot=1, profile={"kind": "constant"}, params={})
                assert r == {"ok": False, "error": "bots is off"}, name
            assert "rival" not in app.meta()["session_types"] and "pilots" not in app.meta()
            assert (await op(client, "mode.set", mode="advanced"))["ok"]
            assert {"rival", "training"} <= set(app.meta()["session_types"]) and "pilots" in app.meta()
            assert (await op(client, "ai.references"))["ok"]
        finally:
            await stopped(app, client)

    run(main())
