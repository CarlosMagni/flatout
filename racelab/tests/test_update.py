"""In-app update (racelab/update.py): the zip over the folder, all of it or nothing, the version check, the ops, the restart."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import io
import json
import subprocess
import sys
import zipfile

import pytest

from racelab import __main__ as launcher
from racelab import update

from .test_api import make_config, op, run, started, stopped, wait_until

OLD, NEW = "a" * 40, "b" * 40


def zip_of(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(f"flatout-{NEW}/{name}", data)
    return buf.getvalue()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A RaceLab installed from the zip, at version OLD."""
    root = tmp_path / "Race Lab"
    for name, text in {"VERSION": OLD, "racelab/a.py": "old a", "racelab/same.py": "same", ".venv/keep": "mine"}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    monkeypatch.setattr(update, "ROOT", root)
    monkeypatch.setattr(update.time, "sleep", lambda s: None)
    return root


def contents(root):
    return {str(f.relative_to(root)).replace("\\", "/"): f.read_text() for f in root.rglob("*")
            if f.is_file() and ".update" not in f.parts}


ZIP = zip_of({"VERSION": f"{NEW}\n".encode(), "racelab/a.py": b"new a", "racelab/same.py": b"same", "racelab/b.py": b"new b",
              ".venv/keep": b"theirs", "../evil": b"no"})
BEFORE = {"VERSION": OLD, "racelab/a.py": "old a", "racelab/same.py": "same", ".venv/keep": "mine"}
AFTER = {**BEFORE, "VERSION": f"{NEW}\n", "racelab/a.py": "new a", "racelab/b.py": "new b"}


def test_the_zip_replaces_what_differs_and_leaves_venv_and_outside_alone(folder):
    update._swap(ZIP, NEW)
    assert contents(folder) == AFTER and not (folder.parent / "evil").exists()
    assert update.code_id() == NEW
    assert sorted(f.name for f in (folder / ".update" / "old").rglob("*") if f.is_file()) == ["VERSION", "a.py"]
    # nothing to install: no pyproject.toml in it
    assert update._state() == {"to": NEW, "install": False, "done": False, "added": ["racelab/b.py"]}
    assert update.settled() is None and not (folder / ".update").exists()


def test_version_is_the_last_file_written(folder, monkeypatch):
    written, write = [], update._write
    monkeypatch.setattr(update, "_write", lambda dest, content: written.append(dest.name) or write(dest, content))
    update._swap(ZIP, NEW)                                      # first in the zip, as in GitHub's
    assert written[-1] == "VERSION" and set(written[-3:-1]) == {"a.py", "b.py"}


def test_a_file_is_replaced_whole_and_keeps_its_rights(folder):
    f = folder / "racelab" / "a.py"
    f.chmod(0o555)                                              # read-only, and run by a double-click
    update._write(f, b"new")
    assert f.read_bytes() == b"new" and [x.name for x in f.parent.iterdir()].count("a.py.new") == 0
    if sys.platform != "win32":
        assert f.stat().st_mode & 0o111 == 0o111


def test_a_damaged_zip_or_a_locked_file_changes_nothing(folder, monkeypatch):
    with pytest.raises(RuntimeError, match="damaged"):
        update._swap(ZIP.replace(b"new b", b"new c"), NEW)
    assert contents(folder) == BEFORE
    write = update._write

    def locked(dest, content):
        if dest == folder / "racelab" / "b.py":
            raise PermissionError(13, "Permission denied", str(dest))
        write(dest, content)

    monkeypatch.setattr(update, "_write", locked)
    with pytest.raises(update.NotUpdated, match=r"cannot write .*b\.py.*Permission denied") as e:
        update._swap(ZIP, NEW)
    assert e.value.back and contents(folder) == BEFORE and not (folder / ".update").exists()


@pytest.mark.parametrize("broken", ["installer", "start"])
def test_an_update_that_does_not_work_brings_the_old_version_back(folder, monkeypatch, broken):
    ran = []

    def install():
        ran.append(contents(folder)["racelab/a.py"])
        if broken == "installer" and len(ran) == 1:
            raise RuntimeError("PyPI out of reach")

    monkeypatch.setattr(update, "install", install)
    if broken == "start":
        monkeypatch.setattr(update, "STARTS", "import no_such_module")
    update._swap(zip_of({"racelab/a.py": b"new a", "racelab/pyproject.toml": b"[project]"}), NEW)
    with pytest.raises(update.NotUpdated, match="PyPI" if broken == "installer" else "(?s)does not start.*no_such_module") as e:
        update.finish()
    assert e.value.back and contents(folder) == BEFORE and ran == ["new a", "old a"]  # its own dependencies again


def test_what_was_cut_short_is_ended_by_the_next_launch(folder, monkeypatch):
    monkeypatch.setattr(update, "_run", lambda *a, **k: None)
    update._swap(ZIP, NEW)
    (folder / "VERSION").write_text(OLD)                        # a power cut among the files: VERSION, the last, is not there
    assert update.unfinished()
    with pytest.raises(update.NotUpdated, match="cut short") as e:
        update.finish()
    assert e.value.back and contents(folder) == BEFORE and not update.unfinished()

    def cut():
        raise KeyboardInterrupt

    monkeypatch.setattr(update, "install", cut)                 # a power cut during the installer
    update._swap(zip_of({"racelab/a.py": b"new a", "racelab/pyproject.toml": b"[project]"}), NEW)
    with pytest.raises(KeyboardInterrupt):
        update.finish()
    assert update.unfinished()
    ran = []
    monkeypatch.setattr(update, "install", lambda: ran.append(1))
    update.finish()
    update.finish()                                             # a second launch, which waited: nothing left to do
    assert ran == [1] and not update.unfinished() and contents(folder)["racelab/a.py"] == "new a"


def test_a_launch_first_ends_an_update_that_was_cut_short(monkeypatch):
    asked = []
    monkeypatch.setattr(update, "unfinished", lambda: True)
    monkeypatch.setattr(update, "resume", asked.append)
    monkeypatch.setattr(launcher, "serve", lambda *a, **k: pytest.fail("the update first"))
    monkeypatch.setattr(sys, "argv", ["racelab", "--sim", "--window"])
    launcher.main()
    assert asked == [[sys.executable, "-m", "racelab", "--sim", "--window", "--back=1"]]


def test_a_download_knows_its_version_and_is_never_offered_an_older_one(folder, monkeypatch):
    answers = {"runs": {"workflow_runs": [{"head_sha": NEW, "head_commit": {"timestamp": "2026-12-26"}}]},
               "compare": {"status": "ahead", "base_commit": {"commit": {"committer": {"date": "2026-12-24"}}}}}
    def get(url, *a, **k):
        answer = answers["compare" if "compare" in url else "runs"]
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer).encode()

    monkeypatch.setattr(update, "_get", get)
    assert update.check() == {"method": "zip", "current": OLD, "latest": NEW, "available": True,
                              "current_date": "2026-12-24", "latest_date": "2026-12-26"}
    answers["compare"]["status"] = "behind"                     # a download of today, ahead of the last checked commit
    assert update.check()["available"] is False
    answers["compare"] = update.Refused(403, "rate limit exceeded")   # not known: not offered
    with pytest.raises(RuntimeError, match="403"):
        update.check()
    answers["compare"] = update.Refused(404, "Not Found")             # a commit GitHub does not have
    assert update.check()["available"] is True
    (folder / "VERSION").write_text(f"{NEW}\n")
    assert update.check()["available"] is False and update.check()["current_date"] == "2026-12-26"
    (folder / "VERSION").write_text("$Format:%H$\n")            # copied from a clone: unknown, offered
    assert update.check()["available"] is True and update.check()["current"] is None


def test_a_clone_follows_main_and_goes_back_when_the_new_version_does_not_start(tmp_path, monkeypatch):
    def git(where, *args):
        out = subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True, text=True)
        return out.stdout.strip()

    theirs, mine = tmp_path / "github", tmp_path / "mine"
    theirs.mkdir()
    git(theirs, "init", "-q", "-b", "main")
    for text in ("old", "new"):
        (theirs / "a.py").write_text(text)
        (theirs / "b.py").write_text("shared")
        git(theirs, "add", ".")
        git(theirs, "commit", "-q", "-m", text)
        if text == "old":
            git(tmp_path, "clone", "-q", str(theirs), str(mine))
    (mine / "b.py").write_text("local work")
    monkeypatch.setattr(update, "ROOT", mine)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(update, "install", lambda: pytest.fail("nothing to install"))
    info = update.check()
    assert info["available"] and info["latest"] == git(theirs, "rev-parse", "HEAD") and info["latest_date"][:2] == "20"
    monkeypatch.setattr(update, "STARTS", "import no_such_module")
    with pytest.raises(update.NotUpdated, match="does not start") as e:
        update.apply()
    assert e.value.back and (mine / "a.py").read_text() == "old" and (mine / "b.py").read_text() == "local work"
    monkeypatch.setattr(update, "STARTS", "pass")
    assert update.apply() == info["latest"]
    assert (mine / "a.py").read_text() == "new" and (mine / "b.py").read_text() == "local work"


def test_the_certificates_are_the_system_ones_and_the_list_of_pip():
    names = str(update.certificates().get_ca_certs())
    assert "USERTrust ECC Certification Authority" in names and "ISRG Root X1" in names  # github.com, api.github.com


def test_update_ops(tmp_path, monkeypatch):
    applied, fail, link_alive, apps, steps = [], [], [], [], []

    def apply(step):
        link_alive.append(apps[0].link._thread.is_alive())  # when the download starts
        step("install")
        steps.append(apps[0].snapshot()["update"]["step"])
        if fail:
            raise RuntimeError("GitHub out of reach")
        applied.append(1)
        return NEW

    monkeypatch.setattr(update, "check", lambda: {"method": "zip", "current": None, "latest": NEW, "available": True})
    monkeypatch.setattr(update, "apply", apply)
    monkeypatch.setattr(update, "settled", lambda: None)

    async def main():
        app, client = await started(make_config(tmp_path))
        apps.append(app)
        try:
            assert (await op(client, "update.check"))["result"]["available"] is True
            refused = await op(client, "update.apply")                    # no launcher to restart it
            assert refused["ok"] is False and not applied
            quit_calls = []
            app.request_quit = lambda: quit_calls.append(1)
            assert (await op(client, "race.setup", settings={"type": "practice"}))["ok"]
            assert (await op(client, "race.start"))["ok"]
            busy = await op(client, "update.apply")                       # never during a session
            assert busy["ok"] is False and "session" in busy["error"] and not applied
            assert (await op(client, "race.stop"))["ok"]
            fail.append(1)
            old_link = app.link
            failed = await op(client, "update.apply")                     # the CU was let go, then back
            assert failed["ok"] is False and "GitHub" in failed["error"] and app.restart is False
            assert app.link is not old_link
            assert await wait_until(lambda: app.link_info["state"] == "connected")
            info = app.snapshot()["update"]                               # the reason stays, with the offer to try again
            assert info["failed"] == "GitHub out of reach" and info["step"] is None and info["available"] is info["as_before"] is True
            fail.clear()
            r = await op(client, "update.apply")
            assert r["ok"] and r["result"] == {"version": NEW} and app.restart is True
            assert app.snapshot()["update"]["step"] == "restart" and app.snapshot()["update"]["failed"] is None
            assert link_alive == [False, False] and steps == ["install", "install"]   # the CU let go before
        finally:
            await stopped(app, client)

    run(main())


def test_the_update_goes_on_when_the_page_goes_away(tmp_path, monkeypatch):
    import threading
    go = threading.Event()
    monkeypatch.setattr(update, "check", lambda: {"method": "zip", "current": None, "latest": NEW, "available": True})
    monkeypatch.setattr(update, "apply", lambda step: go.wait(5) and NEW)

    async def main():
        app, client = await started(make_config(tmp_path))
        app.request_quit = lambda: None
        try:
            ws = await client.ws_connect("/ws")
            await ws.receive_json()
            await ws.send_json({"id": 1, "op": "update.apply"})
            assert await wait_until(lambda: (app.update_info or {}).get("step") == "download")
            await ws.close()                                              # the window closed in the middle
            await asyncio.sleep(0.2)
            go.set()
            assert await wait_until(lambda: app.restart)
        finally:
            go.set()
            await stopped(app, client)

    run(main())


def test_quit_during_the_download_replaces_nothing(tmp_path, monkeypatch):
    import threading
    go, replaced, over = threading.Event(), [], threading.Event()

    def apply(step):
        try:
            go.wait(5)                                                    # the download
            step("install")
            replaced.append(1)
            return NEW
        finally:
            over.set()

    monkeypatch.setattr(update, "check", lambda: {"method": "zip", "current": None, "latest": NEW, "available": True})
    monkeypatch.setattr(update, "apply", apply)

    async def main():
        app, client = await started(make_config(tmp_path))
        app.request_quit = lambda: None
        ws = await client.ws_connect("/ws")
        await ws.send_json({"id": 1, "op": "update.apply"})
        assert await wait_until(lambda: (app.update_info or {}).get("step") == "download")
        await stopped(app, client)
        go.set()
        assert await wait_until(over.is_set) and not replaced and app.restart is False

    run(main())


# ------------------------------------------------------------ Windows: the restart

class Kernel32:
    def __init__(self, calls):
        self.calls = calls

    def OpenProcess(self, access, inherit, pid):  # noqa: N802 (Win32 names)
        self.calls.append(("wait", pid))
        return 7

    def WaitForSingleObject(self, handle, ms):  # noqa: N802
        self.calls.append("exited")

    def CloseHandle(self, handle):  # noqa: N802
        pass


@pytest.fixture
def windows(folder, monkeypatch):
    calls = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", type("W", (), {"kernel32": Kernel32(calls)})(), raising=False)
    monkeypatch.setattr(update, "install", lambda: calls.append("install"))
    monkeypatch.setattr(update, "_run", lambda *a, **k: calls.append("starts?"))
    monkeypatch.setattr(update, "_start", lambda cmd: calls.append(cmd) or 0)
    monkeypatch.setattr(update, "_alone", contextlib.nullcontext)   # msvcrt
    return calls


CMD = ["pythonw", "-m", "racelab", "--window", "--back=20"]


def test_windows_ends_the_update_only_after_the_app_has_exited(folder, windows, monkeypatch):
    monkeypatch.setattr(update, "_latest", lambda: (NEW, None))
    monkeypatch.setattr(update, "_get", lambda url, **k: zip_of({"racelab/a.py": b"new a", "install.py": b"#"}))
    assert update.apply() == NEW and windows == []              # the files are there, nothing ran while the app does
    assert update.relaunch(1234, CMD) == 0
    assert windows == [("wait", 1234), "exited", "install", "starts?", CMD]


def test_windows_comes_back_on_the_old_version_when_the_update_fails(folder, windows, monkeypatch):
    def no_start(*a, **k):
        raise UnicodeError("whatever it is")

    update._swap(ZIP, NEW)
    monkeypatch.setattr(update, "_run", no_start)
    assert update.relaunch(1, CMD) == 0 and windows[-1] == CMD
    assert contents(folder) == BEFORE and update.settled() == {"reason": "whatever it is", "back": True}


def test_windows_puts_the_old_version_back_when_the_new_one_dies_at_once(folder, windows, monkeypatch):
    update._swap(ZIP, NEW)
    seen = []
    monkeypatch.setattr(update, "_start", lambda cmd: seen.append(contents(folder)) or (1 if len(seen) == 1 else 0))
    assert update.relaunch(1, CMD) == 0
    failed = update.settled()
    assert seen == [AFTER, BEFORE] and failed["back"] and "stopped at once" in failed["reason"]
    update._swap(ZIP, NEW)
    monkeypatch.setattr(update, "_start", lambda cmd: update.settled() or 1)   # it was up, then died: not the update's fault
    assert update.relaunch(1, CMD) == 1 and contents(folder) == AFTER


def test_windows_restart_without_an_update_or_asked_by_an_older_version(folder, windows):
    assert update.relaunch(1, CMD) == 0
    assert windows == [("wait", 1), "exited", CMD]              # an extension was installed: nothing left to do
    windows.clear()
    assert update.relaunch(1, ["pythonw", "-m", "racelab", "--no-browser"]) == 0   # what a version before 2026-12-27 runs
    assert windows == [("wait", 1), "exited", "install", "starts?", CMD]


def test_windows_an_older_updater_kept_nothing_so_the_installer_is_tried_again_at_the_next_launch(folder, windows, monkeypatch):
    def offline():
        raise RuntimeError("PyPI out of reach")

    monkeypatch.setattr(update, "install", offline)
    older = ["pythonw", "-m", "racelab", "--no-browser"]
    assert update.relaunch(1, older) == 0                       # the new version starts without: said, and let go
    assert update.settled() == {"reason": "PyPI out of reach", "back": False} and not update.unfinished()

    def no_start(*a, **k):
        raise RuntimeError("no module named aiohttp")

    monkeypatch.setattr(update, "_run", no_start)
    assert update.relaunch(1, older) == 0
    assert update.settled()["back"] is False and update.unfinished()


def test_a_window_opens_after_a_restart_only_if_no_page_came_back():
    shown = []
    app = type("App", (), {"page_seen": True})()
    asyncio.run(launcher.open_if_alone(app, lambda: shown.append(1), 0))
    assert not shown
    app.page_seen = False
    asyncio.run(launcher.open_if_alone(app, lambda: shown.append(1), 0))
    assert shown == [1]
