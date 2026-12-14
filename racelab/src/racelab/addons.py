"""Add-ons RaceLab starts itself (Settings > Extensions): separate programs, one switch each.

Each one is a Python package of this repository that connects back to RaceLab's WebSocket as a
connector. Not installed by install.py: the first time one is switched on, RaceLab installs it
(pip, into its own environment) then starts it; no restart, since it runs in its own process.
RaceLab only installs, starts and stops it: what it does and its own page are the add-on's
business. Adding one = one entry in ADDONS (+ its texts in web/js/i18n.js: ext.<name>.*).
"""

from __future__ import annotations

import importlib
import importlib.metadata
import subprocess
import sys
from pathlib import Path
from typing import Any

# name -> distribution, folder in the repository, python module and its arguments; {ws} / {http}:
# RaceLab's own address. Each add-on page gets its own port. Fixed commands only: the ops choose a
# name, never a command.
ADDONS: dict[str, dict[str, Any]] = {
    "camera": {"dist": "trackloc", "path": "trackloc", "module": "trackloc",
               "args": ["serve", "--racelab-url", "{ws}", "--port", "8140"]},
    "imu": {"dist": "imu-fusion", "path": "addons/imu_fusion", "module": "imu_fusion",
            "args": ["--racelab", "{http}", "--port", "8141"]},
}
REPO = Path(__file__).resolve().parents[3]  # racelab/src/racelab/addons.py -> the repository
STOP_TIMEOUT_S = 3.0
INSTALL_TIMEOUT_S = 900


def is_installed(name: str) -> bool:
    try:
        importlib.metadata.distribution(ADDONS[name]["dist"])
        return True
    except importlib.metadata.PackageNotFoundError:
        return False


class AddonRunner:
    """Installs / starts / stops the add-on processes; their output goes to <log_dir>/<name>.log."""

    def __init__(self, log_dir: Path, port: int, token: str = ""):
        self.log_dir = log_dir
        self.port = port
        self.token = token
        self.procs: dict[str, subprocess.Popen] = {}
        self.installed = {name: is_installed(name) for name in ADDONS}
        self.installing: set[str] = set()
        self.install_errors: dict[str, str] = {}

    def command(self, name: str) -> list[str]:
        spec = ADDONS[name]
        urls = {"ws": f"ws://127.0.0.1:{self.port}/ws", "http": f"http://127.0.0.1:{self.port}"}
        args = [a.format(**urls) for a in spec["args"]]
        if self.token:
            # ponytail: the token is visible in the process list to other local users; an env variable
            # read by the add-ons would hide it, once a shared machine with a token matters
            args += ["--token", self.token]
        return [sys.executable, "-m", spec["module"], *args]

    def install(self, name: str) -> None:
        """Blocking (a minute or more: run it off the event loop). Raises RuntimeError on failure."""
        path = REPO / ADDONS[name]["path"]
        self.installing.add(name)
        self.install_errors.pop(name, None)
        try:
            if not (path / "pyproject.toml").is_file():
                raise RuntimeError(f"{path} not found: install it by hand")
            self.log_dir.mkdir(parents=True, exist_ok=True)
            log = self.log_dir / f"{name}-install.log"
            with open(log, "w", encoding="utf-8") as out:
                code = subprocess.call([sys.executable, "-m", "pip", "install", "-e", str(path)],
                                       stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                       timeout=INSTALL_TIMEOUT_S)
            importlib.invalidate_caches()
            self.installed[name] = is_installed(name)
            if code or not self.installed[name]:
                raise RuntimeError(f"installation failed (code {code}): {_last_line(log)}")
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            self.install_errors[name] = str(e)
            raise RuntimeError(str(e)) from e
        finally:
            self.installing.discard(name)

    def start(self, name: str) -> None:
        if self.running(name):
            return
        if not self.installed[name]:
            raise RuntimeError(f"{ADDONS[name]['module']} is not installed")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_dir / f"{name}.log", "w", encoding="utf-8") as out:
            self.procs[name] = subprocess.Popen(self.command(name), stdout=out, stderr=subprocess.STDOUT,
                                                stdin=subprocess.DEVNULL)

    def stop(self, name: str) -> None:
        proc = self.procs.pop(name, None)
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def stop_all(self) -> None:
        for name in list(self.procs):
            self.stop(name)

    def running(self, name: str) -> bool:
        proc = self.procs.get(name)
        return proc is not None and proc.poll() is None

    def error(self, name: str) -> str | None:
        """Why the add-on is not running as it should: a failed install, or the process exited."""
        if name in self.install_errors:
            return self.install_errors[name]
        proc = self.procs.get(name)
        if proc is None or proc.poll() is None:
            return None
        last = _last_line(self.log_dir / f"{name}.log")
        return f"stopped (code {proc.returncode})" + (f": {last}" if last else "")

    def snapshot(self, on: list[str]) -> list[dict[str, Any]]:
        return [{"name": name, "installed": self.installed[name], "installing": name in self.installing,
                 "on": name in on, "running": self.running(name), "error": self.error(name)} for name in ADDONS]


def _last_line(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    return lines[-1][:200] if lines else ""
