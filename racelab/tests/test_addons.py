"""Add-ons RaceLab starts itself (addons.py, op addon.set): install once, start, stop, remembered."""

import sys

from racelab import addons
from racelab.config import load_config

from .test_api import make_config, op, run, started, stopped, wait_until

SLEEPER = [sys.executable, "-c", "import time; time.sleep(30)"]


def fake_addons(monkeypatch, installed=True):
    monkeypatch.setattr(addons, "is_installed", lambda name: installed)
    monkeypatch.setattr(addons.AddonRunner, "command", lambda self, name: SLEEPER)


def test_switch_on_starts_it_off_stops_it_and_it_is_remembered(tmp_path, monkeypatch):
    fake_addons(monkeypatch)

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            r = await op(client, "addon.set", addon="camera", on=True)
            assert r["ok"]
            cam = next(a for a in r["result"] if a["name"] == "camera")
            assert cam["on"] and cam["running"] and cam["error"] is None
            assert load_config(None, data_dir=str(tmp_path)).addons_on == ["camera"]
            proc = app.addons.procs["camera"]
            assert not (await op(client, "addon.set", addon="nope", on=True))["ok"]
            await op(client, "addon.set", addon="camera", on=False)
            assert proc.poll() is not None and not app.addons.running("camera")
            assert load_config(None, data_dir=str(tmp_path)).addons_on == []
        finally:
            await stopped(app, client)

    run(main())


def test_started_again_with_racelab_and_stopped_with_it(tmp_path, monkeypatch):
    fake_addons(monkeypatch)

    async def main():
        cfg = make_config(tmp_path)
        cfg.addons_on = ["imu"]  # as read back from settings.json
        app, client = await started(cfg)
        proc = app.addons.procs["imu"]
        assert app.snapshot()["addons"][1] == {"name": "imu", "installed": True, "installing": False,
                                              "on": True, "running": True, "error": None}
        await stopped(app, client)
        assert proc.poll() is not None

    run(main())


def test_first_switch_on_installs_then_starts(tmp_path, monkeypatch):
    fake_addons(monkeypatch, installed=False)

    def install(self, name):  # pip, without the network
        self.installed[name] = True

    monkeypatch.setattr(addons.AddonRunner, "install", install)

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            r = await op(client, "addon.set", addon="camera", on=True)
            assert r["ok"] and not next(a for a in r["result"] if a["name"] == "camera")["running"]
            assert await wait_until(lambda: app.addons.running("camera"))
            assert app.cfg.addons_on == ["camera"]
        finally:
            await stopped(app, client)

    run(main())


def test_a_failed_install_says_why_and_leaves_it_off(tmp_path, monkeypatch):
    fake_addons(monkeypatch, installed=False)

    def install(self, name):
        self.install_errors[name] = "installation failed (code 1): no network"
        raise RuntimeError(self.install_errors[name])

    monkeypatch.setattr(addons.AddonRunner, "install", install)

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            await op(client, "addon.set", addon="camera", on=True)
            assert await wait_until(lambda: app.snapshot()["addons"][0]["error"])
            cam = app.snapshot()["addons"][0]
            assert "no network" in cam["error"] and not cam["on"] and not cam["running"]
        finally:
            await stopped(app, client)

    run(main())
