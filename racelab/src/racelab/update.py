"""In-app update (System → Update): is a newer RaceLab on GitHub, and installing it.

A clone updates with git, fast-forward only, so local work is never touched. A download (the
repository's zip, no .git) gets the newest commit of main that passed every check on GitHub, Windows
and macOS included: a broken push reaches nobody.

All or nothing: the zip is read whole before a file is touched, the files it replaces are kept in
.update/old, the installer runs only if what it installs has changed, and the new version must start
(`finish`). Otherwise the files of before come back and the page says why. On Windows `finish` runs
once the app has exited, since Windows locks a running program's files: `relaunch`, run as
`python -m racelab.update <pid> <command>` from the NEW files, by older versions too. What was cut
short (Quit, a power cut) is ended by the next launch, before anything else (`resume`).

Only the standard library here: this must work when the installer stopped half way.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import re
import shutil
import ssl
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

REPO = "CarlosMagni/flatout"
BRANCH = "main"
API = f"https://api.github.com/repos/{REPO}"
ROOT = Path(__file__).resolve().parents[3]  # racelab/src/racelab/update.py -> the repository
TIMEOUT_S = 8  # three tries stay under the page's 30 s wait for the Check button
INSTALLED_FROM = ("pyproject.toml", "plugin.json", "install.py")  # the files that say what the installer does
STARTS = "import racelab.__main__, racelab.app, racelab.api.server"


def _work() -> Path:
    """While an update is under way: state.json (`_note`), old/ (the files it replaced), failed.json (why it did not work)."""
    return ROOT / ".update"


def _git(*args: str, timeout: float = 60) -> str:
    out = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=timeout)
    if out.returncode:
        raise RuntimeError((out.stderr or out.stdout).strip() or f"git {args[0]} failed")
    return out.stdout.strip()


# ------------------------------------------------------------ GitHub

def certificates() -> ssl.SSLContext:
    """The certificates of the system, plus pip's own list. Python on Windows only knows the authorities this very PC has
    already met, and GitHub signs its check and its download with two different ones: a PC that misses the second is told of
    updates that it cannot download (reproduced on Windows, 2026-12-26)."""
    context = ssl.create_default_context()
    try:
        from pip._vendor import certifi
        context.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass  # the system's alone
    return context


class Refused(RuntimeError):
    def __init__(self, code: int, reason: str):
        super().__init__(f"GitHub answers {code} {reason}")
        self.code = code


def _get(url: str, timeout: float = TIMEOUT_S, **headers: str) -> bytes:
    """What GitHub serves there, whole; a connection that drops is tried again."""
    for tries_left in (2, 1, 0):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout,
                                        context=certificates()) as r:
                return r.read()
        except urllib.error.HTTPError as e:  # an answer: asking again changes nothing
            raise Refused(e.code, e.reason) from None
        except (OSError, http.client.HTTPException) as e:
            if not tries_left:
                raise RuntimeError(f"{url.split('/')[2]}: {getattr(e, 'reason', None) or e or type(e).__name__}") from None
            time.sleep(1)
    raise AssertionError


def _latest() -> tuple[str, str | None]:
    """The newest commit of main that passed every check there, and its date. RACELAB_UPDATE_TO: another commit
    (tools/try_update.py)."""
    if wanted := os.environ.get("RACELAB_UPDATE_TO"):
        return wanted, None
    checked = json.loads(_get(f"{API}/actions/workflows/ci.yml/runs?branch={BRANCH}&event=push&status=success&per_page=1"))
    if runs := checked.get("workflow_runs"):
        return runs[0]["head_sha"], (runs[0].get("head_commit") or {}).get("timestamp")
    return _get(f"{API}/commits/{BRANCH}", Accept="application/vnd.github.sha").decode().strip(), None


def _compare(current: str, latest: str) -> tuple[bool, str | None]:
    """Is `latest` older than `current` (a download of today can be ahead of the last checked commit: never offered to go
    back), and the date of `current`."""
    try:  # page 2: without the list of files
        answer = json.loads(_get(f"{API}/compare/{current}...{latest}?per_page=1&page=2"))
    except Refused as e:
        if e.code != 404:
            raise
        return False, None  # a commit GitHub does not know
    return answer["status"] == "behind", answer["base_commit"]["commit"]["committer"]["date"]


def code_id() -> str | None:
    """Which code this folder holds: the git commit, or the one GitHub writes in VERSION when it makes a zip (.gitattributes).
    Read once at launch, so a RaceLab still running from before an update (or a manual copy over the folder) can be told
    apart."""
    try:
        if (ROOT / ".git").exists():
            return _git("rev-parse", "HEAD", timeout=10).strip() or None
        version = (ROOT / "VERSION").read_text().strip()
        return version if re.fullmatch("[0-9a-f]{40}", version) else None
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None


def check() -> dict[str, Any]:
    """{method: git|zip, current, latest, available, current_date, latest_date}: two commits and their dates (ISO, None: not
    known). Raises when offline. A download of unknown commit is offered an update."""
    if (ROOT / ".git").exists():
        _git("fetch", "-q", "origin", BRANCH, timeout=20)  # under the page's 30 s wait for the Check button
        behind = int(_git("rev-list", "--count", f"HEAD..origin/{BRANCH}"))
        current, latest = (_git("log", "-1", "--format=%H %cI", ref).split() for ref in ("HEAD", f"origin/{BRANCH}"))
        return {"method": "git", "current": current[0], "latest": latest[0], "available": behind > 0,
                "current_date": current[1], "latest_date": latest[1]}
    current, (latest, date) = code_id(), _latest()
    older, current_date = False, date if current == latest else None
    if current and current != latest and "RACELAB_UPDATE_TO" not in os.environ:
        older, current_date = _compare(current, latest)
    return {"method": "zip", "current": current, "latest": latest, "available": current != latest and not older,
            "current_date": current_date, "latest_date": date}


# ------------------------------------------------------------ the update

class NotUpdated(RuntimeError):
    """Why an update did not work. `back`: the version of before is in place, whole."""

    def __init__(self, reason: str, back: bool):
        super().__init__(reason)
        self.back = back


def apply(step: Callable[[str], None] = lambda name: None) -> str:
    """Install the latest version and return its commit; the app must restart to run it. `step` is told "download", then
    "install" when files are about to be replaced: it can still refuse, by raising."""
    step("download")
    clone = (ROOT / ".git").exists()
    if not clone:
        sha, _ = _latest()
        data = _get(f"https://github.com/{REPO}/archive/{sha}.zip", timeout=60)
    step("install")
    with _alone():
        if clone:
            before = _git("rev-parse", "HEAD")
            _git("pull", "--ff-only", "-q", "origin", BRANCH, timeout=120)
            sha = _git("rev-parse", "HEAD")
            _note(_git("diff", "--name-only", before, sha).splitlines(), sha, before=before)
        else:
            _swap(data, sha)
        if sys.platform != "win32":  # Windows: in relaunch(), once this process is gone
            finish()
    return sha


@contextlib.contextmanager
def _alone() -> Iterator[None]:
    """One at a time touches this folder, and a second launch waits for it. The system lets go if that process dies."""
    with open(ROOT / ".update.lock", "a+b") as f:
        if sys.platform != "win32":
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
            yield
            return
        import msvcrt
        while True:
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)  # ten tries, one a second, then it raises
                break
            except OSError:
                pass
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _note(changed: list[str], to: str | None, **more: Any) -> None:
    """Written before anything changes, for `finish`, `put_back` and a launch after a cut. `to`: the commit, None when an older
    updater replaced the files and kept nothing; `more`: the files `added` (zip), or the commit `before` (git)."""
    if _work().exists():
        shutil.rmtree(_work())
    _work().mkdir()
    _save({"to": to, "install": any(name.rsplit("/", 1)[-1] in INSTALLED_FROM for name in changed), "done": False, **more})


def _save(state: dict[str, Any]) -> None:
    _write(_work() / "state.json", json.dumps(state).encode())


def _state() -> dict[str, Any] | None:
    try:
        return json.loads((_work() / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def unfinished() -> bool:
    state = _state()
    return state is not None and not state["done"]


def _swap(data: bytes, sha: str) -> None:
    """GitHub's zip of the repository over ROOT: its top folder stripped, nothing outside ROOT nor in .venv, only the files that
    differ, all of them or none. Files removed upstream stay (harmless: nothing imports them any more)."""
    new: dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                parts = Path(info.filename).parts[1:]
                if info.is_dir() or not parts or ".." in parts or parts[0] in (".venv", ".update"):
                    continue
                content, dest = z.read(info), ROOT.joinpath(*parts)  # read() checks each file's CRC
                if not dest.is_file() or dest.read_bytes() != content:
                    new["/".join(parts)] = content
    except zipfile.BadZipFile as e:
        raise RuntimeError(f"the download is damaged ({e})") from None
    new.pop("VERSION", None)
    new["VERSION"] = f"{sha}\n".encode()  # the last one written: it says that all of them are
    added = [name for name in new if not (ROOT / name).exists()]
    _note(list(new), sha, added=added)
    try:
        for name in new.keys() - set(added):
            _write(_work() / "old" / name, (ROOT / name).read_bytes())
        for name, content in new.items():
            _write(ROOT / name, content)
    except OSError as e:
        raise NotUpdated(f"cannot write {e.filename or ROOT}: {e.strerror or e}", _go_back(install_too=False)) from None


def _write(dest: Path, content: bytes) -> None:
    """The whole file or none of it, whatever cuts it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".new")
    for tries_left in range(9, -1, -1):
        try:
            tmp.write_bytes(content)
            if dest.exists():
                shutil.copymode(dest, tmp)
            os.replace(tmp, dest)
            return
        except PermissionError:  # an antivirus or an editor has it for a moment (Windows), or it is read-only
            if not tries_left:
                tmp.unlink(missing_ok=True)
                raise
            if dest.exists():
                dest.chmod(dest.stat().st_mode | stat.S_IWRITE)
            time.sleep(0.3)


def put_back() -> bool:
    """The version of before the update is back; False when nothing was kept of it."""
    old, state = _work() / "old", _state()
    if state is None or state["to"] is None:
        return False
    if "before" in state:
        _git("reset", "--keep", state["before"])  # local work kept, as the pull did
    for f in old.rglob("*"):
        if f.is_file():
            _write(ROOT / f.relative_to(old), f.read_bytes())
    for name in state.get("added", []):
        (ROOT / name).unlink(missing_ok=True)
    shutil.rmtree(_work(), ignore_errors=True)
    return True


def _go_back(install_too: bool) -> bool:
    try:
        back = put_back()
    except Exception:  # a file is still held: tried again at the next launch (settled)
        return False
    if back and install_too:
        with contextlib.suppress(Exception):  # offline: what the old version needs is still there
            install()
    return back


def finish() -> None:
    """The end of an update: the installer, if what it installs has changed, then the new version must start. Otherwise the
    files of before come back, and this raises NotUpdated."""
    state = _state()
    if state is None or state["done"]:
        return
    trouble = None
    try:
        if state["to"] and code_id() != state["to"]:
            raise RuntimeError("it was cut short while the files were being replaced")
        if state["install"]:
            try:
                install()
            except Exception as e:
                if state["to"]:
                    raise
                trouble = e  # nothing to go back to: the new version may well start without
        _run("the new version does not start", "-c", STARTS, timeout=120)
    except Exception as e:  # whatever it is: an old version is worth more than half a new one
        raise NotUpdated(str(e) or type(e).__name__, _go_back(state["install"])) from None
    _save({**state, "done": True})
    if trouble:
        raise NotUpdated(str(trouble), False)


def install() -> None:
    """install.py, then the extensions already switched on (install.py leaves them to the app)."""
    from .plugins import discover, is_installed

    _run("the installer failed", str(ROOT / "install.py"), "--no-launcher")
    for m in discover(ROOT).values():
        if m.dist and m.path and is_installed(m.dist):
            _run(f"the extension {m.id} could not be installed", "-m", "pip", "install", "-q", "-e", m.target)


def _run(what: str, *args: str, timeout: float = 900) -> None:
    out = subprocess.run([sys.executable, *args], cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True,
                         encoding="utf-8", errors="replace", timeout=timeout)
    if out.returncode:
        raise RuntimeError(f"{what}: " + (out.stdout + out.stderr).strip()[-300:])


# ------------------------------------------------------------ the restart

def resume(command: list[str]) -> None:
    """RaceLab is launched after an update that was cut short, or while one ends: `relaunch` ends it (or waits), then runs
    `command`. The caller must exit: it may hold what the installer replaces."""
    argv = [sys.executable, "-m", "racelab.update", str(os.getpid()), *command]
    if sys.platform == "win32":
        subprocess.Popen(argv)
    else:
        os.execv(sys.executable, argv)


def relaunch(old_pid: int, command: list[str]) -> int:
    """Once the RaceLab `old_pid` has exited, the end of the update, then RaceLab again, whatever happened. Windows, and
    elsewhere for an update that was cut short."""
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x00100000, False, old_pid)  # SYNCHRONIZE
        if handle:
            kernel32.WaitForSingleObject(handle, 30_000)
            kernel32.CloseHandle(handle)
    if not any(a.startswith("--back=") for a in command):  # a version from before 2026-12-27: it left no note, and never
        command = [*(a for a in command if a != "--no-browser"), "--window", "--back=20"]  # opened its window again
        _note(["install.py"], None)
    with _alone():
        try:
            finish()
        except Exception as e:  # whatever it is, RaceLab comes back
            _failed(str(e) or type(e).__name__, getattr(e, "back", False))
    if sys.platform != "win32":
        os.execv(command[0], command)
    code = _start(command)
    if code:  # it died, before it was up if the note is still there (settled)
        time.sleep(3)
        if put_back():
            _failed(f"the new version stopped at once (code {code})", True)
            code = _start(command)
    return code


def _start(command: list[str]) -> int:
    process = subprocess.Popen(command)
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            pass  # Ctrl+C reaches RaceLab too, which stops its bots first


def _failed(reason: str, back: bool) -> None:
    _work().mkdir(exist_ok=True)
    (_work() / "failed.json").write_text(json.dumps({"reason": reason, "back": back}), encoding="utf-8")


def settled() -> dict[str, Any] | None:
    """RaceLab is up: what the update had kept is let go. {reason, back} when it did not work."""
    try:
        failed = json.loads((_work() / "failed.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        failed = None
    if failed and not failed["back"] and unfinished():  # files to put back or parts to install: again at the next launch
        (_work() / "failed.json").unlink()
    else:
        shutil.rmtree(_work(), ignore_errors=True)
    return failed


if __name__ == "__main__":  # python -m racelab.update <old pid> <command that starts RaceLab...>
    sys.exit(relaunch(int(sys.argv[1]), sys.argv[2:]))
