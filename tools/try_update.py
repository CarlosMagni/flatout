#!/usr/bin/env python3
"""RaceLab updates itself and comes back: the real thing (GitHub, pip, the restart), on a folder of its own.

    python tools/try_update.py FOLDER COMMIT [--older] [--ble]

FOLDER: GitHub's zip of the repository, unpacked and not installed. COMMIT: the full SHA to update to, on GitHub.
--older: FOLDER holds a version from before 2026-12-27, whose updater we can no longer change. --ble: the first update is
asked while RaceLab looks for a CU over Bluetooth (never beside a real track). Exit code 1, with the logs, as soon as
RaceLab does not do what it says. The CI runs it on Windows and macOS: a user's updates had been failing for days, and the page
wiped the reason in a tenth of a second.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

WINDOWS = sys.platform == "win32"
PORT = 8147


def ask(op: str, timeout: float = 30, **args):
    """The result of an operation of the API, or /api/meta and /api/state. OSError when nobody answers."""
    get = op in ("meta", "state")
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/{op}", data=None if get else json.dumps(args).encode(),
                                 headers={"Content-Type": "application/json", "X-Agent": "try-update"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            answer = json.loads(r.read())
            return answer if get else answer["result"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{op}: {e.code} {e.read().decode(errors='replace')[:400]}") from None


class Page:
    """What an open page is to RaceLab: a WebSocket that stays there."""

    def __init__(self):
        self.sock = socket.create_connection(("127.0.0.1", PORT), timeout=60)
        self.sock.sendall((f"GET /ws?state_hz=5 HTTP/1.1\r\nHost: 127.0.0.1:{PORT}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.stream = self.sock.makefile("rb")
        assert b" 101 " in self.stream.readline()
        while self.stream.readline().strip():
            pass

    def _send(self, kind: int, data: bytes) -> None:
        self.sock.sendall(bytes([0x80 | kind, 0x80 | len(data)]) + bytes(4) + data)  # under 126 bytes, masked with zeros

    def send(self, op: str) -> None:
        self._send(1, json.dumps({"id": 1, "op": op}).encode())

    def messages(self):
        """Until RaceLab closes the connection."""
        try:
            while len(head := self.stream.read(2)) == 2:
                size = head[1] & 127
                size = int.from_bytes(self.stream.read(2 if size == 126 else 8), "big") if size > 125 else size
                data, kind = self.stream.read(size), head[0] & 15
                if kind == 1:
                    yield json.loads(data)
                elif kind == 9:
                    self._send(10, data)
                elif kind == 8:
                    return
        except ConnectionError:
            return

    def close(self) -> None:
        self.stream.close()
        self.sock.close()


def wait(what: str, seconds: float, test):
    """`test()` until it is true; the seconds it took."""
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        try:
            if test():
                print(f"  {what}: {time.monotonic() - start:.1f} s", flush=True)
                return
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    raise AssertionError(f"{what}: not after {seconds:.0f} s")


def gone() -> bool:
    try:
        ask("meta", 3)
    except OSError:
        return True
    return False


class Folder:
    def __init__(self, root: Path, commit: str):
        self.root, self.commit = root, commit
        self.data = root.parent / "try-update-data"
        self.python = root / ".venv" / ("Scripts/pythonw.exe" if WINDOWS else "bin/python")  # the shortcut's: no console
        self.files = {name: (root / name).read_bytes() for name in ("racelab/pyproject.toml", "racelab/src/racelab/config.py")}

    def start(self, *args: str, to: str | None = None, seconds: float = 60) -> None:
        self.data.mkdir(exist_ok=True)
        # Windows: no output at all, as from the shortcut (RaceLab then writes its own racelab.log)
        out = {} if WINDOWS else {"stdout": open(self.data / "out.log", "ab"), "stderr": subprocess.STDOUT}
        self.process = subprocess.Popen(
            [str(self.python), "-m", "racelab", *args, "--advanced", "--no-browser", "--port", str(PORT), "--data-dir", str(self.data)],
            cwd=self.root, env={**os.environ, "RACELAB_UPDATE_TO": to or self.commit}, start_new_session=True, **out)
        wait("started", seconds, lambda: ask("meta"))

    def stop(self) -> None:
        ask("app.quit")
        wait("stopped, a page being open", 10, gone)

    def kill(self) -> None:
        """A power cut: RaceLab and everything it runs, at once."""
        if WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/IM", "pythonw.exe"], capture_output=True)
        else:
            os.killpg(self.process.pid, signal.SIGKILL)

    def pip(self, *args: str) -> None:
        subprocess.run([str(self.python).replace("pythonw", "python"), "-m", "pip", *args], check=True, capture_output=True)

    def new_part(self) -> None:
        """As if the version to come needed a part (pyserial) that this one does not have: only its installer brings it."""
        self.older("racelab/pyproject.toml")
        self.pip("uninstall", "-y", "pyserial")

    def ended(self) -> None:
        """On the commit, nothing missing, nothing left of the update."""
        assert ask("meta")["code"] == self.commit
        self.pip("show", "pyserial")
        for name, content in self.files.items():
            assert b"# older" not in (self.root / name).read_bytes(), f"{name} was not updated"
        wait("nothing left of the update", 20, lambda: not (self.root / ".update").exists())

    def older(self, *names: str) -> None:
        """As if the folder held an older version: another commit, these files different."""
        (self.root / "VERSION").write_text("0" * 40 + "\n")
        for name in names:
            (self.root / name).write_bytes(self.files[name] + b"\n# older\n")

    def updated(self, page: Page, closed: bool = False) -> None:
        """An update asked by this page, which waits or goes away: RaceLab stops, then is back on the commit."""
        print("  check:", {k: str(v)[:7] for k, v in ask("update.check", 60).items()}, flush=True)
        page.send("update.apply")
        if closed:
            time.sleep(1)
            page.close()
            wait("gone to restart", 180, gone)
        else:
            steps, start = [], time.monotonic()
            for m in page.messages():
                info = (m.get("data") or {}).get("update") or {} if m["type"] == "state" else {}
                assert not info.get("failed"), info
                if info.get("step") and info["step"] not in steps:
                    steps.append(info["step"])
            print(f"  the page saw {steps}, then the connection closed: {time.monotonic() - start:.1f} s", flush=True)
            wait("gone to restart", 20, gone)
        wait(f"back on {self.commit[:7]}", 240, lambda: ask("meta").get("code") == self.commit)
        self.ended()

    def logs(self) -> None:
        for log in (self.root / "update.log", self.root / ".update" / "failed.txt", *sorted(self.data.rglob("*.log"))):
            if log.exists():
                print(f"--- {log}\n{log.read_text(encoding='utf-8', errors='replace')[-3000:]}")


def older_version(f: Folder, ble: bool) -> None:
    assert gone(), f"port {PORT} is taken"
    print("== from a version whose updater is the old one", flush=True)
    # told the commit: it would ask GitHub for main's, and GitHub answers 60 questions an hour to all the CI's Macs together
    with open(f.root / "racelab/src/racelab/update.py", "a", encoding="utf-8") as code:
        code.write(f"\n\ndef _latest_commit():\n    return {f.commit!r}\n")
    f.older()
    f.start("--ble" if ble else "--sim")
    f.updated(Page())
    f.stop()


def this_version(f: Folder, ble: bool) -> None:
    assert gone(), f"port {PORT} is taken"
    assert (f.root / "VERSION").read_text().strip() == f.commit, "GitHub's zip does not know its commit (.gitattributes)"

    print("== the page stays open; the installer has something to do", flush=True)
    f.older(*f.files)
    f.new_part()
    f.start("--ble" if ble else "--sim")
    f.updated(Page())
    f.stop()

    print("== Quit at once after asking: all or nothing, and the next launch runs what the folder holds", flush=True)
    f.new_part()
    f.start("--sim")
    page = Page()
    page.send("update.apply")
    ask("app.quit")
    wait("gone", 60, gone)
    f.start("--sim", seconds=240)
    time.sleep(4)  # what the first one may still have been doing
    code = (f.root / "VERSION").read_text().strip()
    print(f"  the folder holds {code[:7]}", flush=True)
    assert ask("meta")["code"] == code and not (f.root / ".update").exists()
    if code == f.commit:
        f.ended()
    else:
        assert b"# older" in (f.root / "racelab/pyproject.toml").read_bytes(), "half an update"
    f.stop()

    print("== a power cut during the installer: the next launch ends it, and two at once do not hurt", flush=True)
    f.new_part()
    f.start("--sim")
    page = Page()
    page.send("update.apply")
    wait("the files are there", 60, lambda: (f.root / "VERSION").read_text().strip() == f.commit)
    if WINDOWS:
        wait("gone to install", 60, gone)
    time.sleep(2)
    f.kill()
    time.sleep(1)
    assert json.loads((f.root / ".update" / "state.json").read_text())["done"] is False, "cut too late: nothing was tried"
    subprocess.Popen([str(f.python), "-m", "racelab", "--sim", "--advanced", "--no-browser", "--port", str(PORT), "--data-dir",
                      str(f.data)], cwd=f.root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    f.start("--sim", seconds=240)
    f.ended()
    f.stop()

    print("== the race brain is installed, then the page is closed during an update", flush=True)
    f.start("--sim")
    wait("CU connected", 30, lambda: ask("state")["link"]["state"] == "connected")
    ask("plugin.set", plugin="bots", on=True)
    wait("gone to restart", 240, gone)
    wait("back with the race brain", 120, lambda: ask("meta")["extensions"]["bots"])
    f.older("racelab/src/racelab/config.py")
    f.updated(Page(), closed=True)
    f.stop()

    print("== an update that fails says why, and keeps saying it", flush=True)
    f.older()
    f.start("--sim", to="f" * 40)  # no such commit
    page = Page()
    page.send("update.apply")
    wait("failed", 60, lambda: (ask("state")["update"] or {}).get("failed"))
    time.sleep(3)
    info = ask("state")["update"]
    print("  the reason, 3 s later:", info["failed"], flush=True)
    assert info["failed"] and not info["step"] and info["available"]
    wait("the CU is taken back", 30, lambda: ask("state")["link"]["state"] == "connected")
    f.stop()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("folder", type=Path)
    ap.add_argument("commit")
    ap.add_argument("--older", action="store_true")
    ap.add_argument("--ble", action="store_true")
    a = ap.parse_args()
    root = a.folder.resolve()
    assert not (root / ".git").exists(), "a clone updates with git: give GitHub's zip, unpacked"
    f = Folder(root, a.commit)
    subprocess.run([sys.executable, "install.py", "--no-launcher"], cwd=root, check=True)
    try:
        (older_version if a.older else this_version)(f, a.ble)
    except Exception as e:
        print(f"FAILED: {type(e).__name__}: {e}")
        f.logs()
        f.kill()
        return 1
    print("ALL GOOD")
    return 0


if __name__ == "__main__":
    sys.exit(main())
