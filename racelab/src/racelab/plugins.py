"""Plugins: what goes beyond running a race (docs/superpowers/specs/2026-12-14-plugins-design.md).

A plugin is a folder of this repository holding a `plugin.json` manifest: its words (name, summary,
what it adds), its package (installed with pip the first time it is switched on) and how it runs:
a separate program RaceLab starts and stops (`process`), or a module imported into RaceLab (`python`,
which needs a restart after installing). The UI draws the plugin list from the manifests only.
"""

from __future__ import annotations

import dataclasses
import importlib
import importlib.metadata
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

REPO = Path(__file__).resolve().parents[3]  # racelab/src/racelab/plugins.py -> the repository
STOP_TIMEOUT_S = 3.0
INSTALL_TIMEOUT_S = 900
ID = re.compile(r"^[a-z0-9_]+$")


@dataclasses.dataclass
class Manifest:
    id: str
    folder: Path
    name: dict[str, str]
    summary: dict[str, str]
    adds: dict[str, list[str]] = dataclasses.field(default_factory=dict)
    download_mb: int | None = None
    dist: str | None = None  # pip distribution; None = nothing to install
    path: Path | None = None  # its folder, for `pip install -e`
    extras: list[str] = dataclasses.field(default_factory=list)
    process: dict[str, Any] | None = None  # {"module", "args"}
    python: str | None = None  # module imported into RaceLab
    requires: list[str] = dataclasses.field(default_factory=list)
    web: str | None = None  # its ES module, relative to the folder; served at /plugins/<id>/<web>
    garage_sections: list[str] = dataclasses.field(default_factory=list)  # what it writes on the garage's cars

    @property
    def target(self) -> str:
        """What `pip install -e` takes."""
        return f"{self.path}[{','.join(self.extras)}]" if self.extras else str(self.path)

    @property
    def kind(self) -> str:
        return "process" if self.process else "python"

    def texts(self, installed: bool = False) -> dict[str, Any]:
        """What the UI needs to draw the plugin and its confirmation popup, and its module once installed."""
        return {"id": self.id, "name": self.name, "summary": self.summary, "adds": self.adds,
                "download_mb": self.download_mb, "kind": self.kind, "requires": self.requires,
                "garage_sections": self.garage_sections,
                "web_url": f"/plugins/{self.id}/{self.web}" if installed and self.web else None}

    def web_file(self, path: str) -> Path | None:
        """`path` (relative to the folder) if it is a file under the web module's own folder, else None:
        never the manifest, the python code or anything above (`..`, links)."""
        if not self.web:
            return None
        root = (self.folder / self.web).parent.resolve()
        target = (self.folder / path).resolve()
        return target if target.is_relative_to(root) and target.is_file() else None


def _manifest(path: Path) -> Manifest:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("a JSON object expected")
    pid = data.get("id")
    if not isinstance(pid, str) or not ID.match(pid):
        raise ValueError("id: lower-case letters, digits and _")
    if not isinstance(data.get("name"), dict) or not isinstance(data.get("summary"), dict):
        raise ValueError("name and summary: {\"en\": ..., \"fr\": ...}")
    package = data.get("package") or {}
    run = data.get("run") or {}
    if not isinstance(package, dict) or not isinstance(run, dict):
        raise ValueError("package and run: JSON objects")
    process = run.get("process")
    if process is not None and not (isinstance(process, dict) and isinstance(process.get("module"), str)
                                    and isinstance(process.get("args", []), list)):
        raise ValueError("run.process: {\"module\": \"…\", \"args\": [...]}")
    return Manifest(
        id=pid, folder=path.parent, name=data["name"], summary=data["summary"], adds=data.get("adds") or {},
        download_mb=data.get("download_mb"), dist=package.get("dist"),
        path=(path.parent / package["path"]).resolve() if package.get("path") else None,
        extras=list(package.get("extras") or []), process=run.get("process"), python=run.get("python"),
        requires=list(data.get("requires") or []),
        web=data["web"] if isinstance(data.get("web"), str) else None,
        garage_sections=[x for x in data.get("garage_sections") or [] if isinstance(x, str)])


def discover(repo: Path = REPO) -> dict[str, Manifest]:
    """The plugins of the repository: `*/plugin.json` and `addons/*/plugin.json`. A bad one is skipped."""
    found: dict[str, Manifest] = {}
    for path in sorted([*repo.glob("*/plugin.json"), *repo.glob("addons/*/plugin.json")]):
        try:
            m = _manifest(path)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:  # JSONDecodeError: a ValueError
            logger.warning("plugin %s ignored: %s", path, e)
            continue
        if m.id in found:
            logger.warning("plugin %s ignored: id %r already used", path, m.id)
            continue
        found[m.id] = m
    return found


def is_installed(dist: str) -> bool:
    try:
        importlib.metadata.distribution(dist)
        return True
    except importlib.metadata.PackageNotFoundError:
        return False


class PluginRunner:
    """Installs plugins, starts / stops the process ones; their output goes to <log_dir>/<id>.log."""

    def __init__(self, manifests: dict[str, Manifest], log_dir: Path, port: int, token: str = "",
                 data_dir: Path | None = None):
        self.manifests = manifests
        self.data_dir = data_dir  # passed to the plugins (RACELAB_DATA_DIR): their files stay with this RaceLab's
        self.log_dir = log_dir
        self.port = port
        self.token = token
        self.procs: dict[str, subprocess.Popen] = {}
        self.installed = {pid: m.dist is None or is_installed(m.dist) for pid, m in manifests.items()}
        self.installing: set[str] = set()
        self.install_errors: dict[str, str] = {}

    def command(self, pid: str) -> list[str]:
        spec = self.manifests[pid].process
        urls = {"ws": f"ws://127.0.0.1:{self.port}/ws", "http": f"http://127.0.0.1:{self.port}"}
        args = [str(a).format(**urls) for a in spec.get("args", [])]
        if self.token:
            # ponytail: the token is visible in the process list to other local users; an env variable
            # read by the plugins would hide it, once a shared machine with a token matters
            args += ["--token", self.token]
        return [sys.executable, "-m", spec["module"], *args]

    def install(self, pid: str) -> None:
        """Blocking (a minute or more: run it off the event loop). Raises RuntimeError on failure."""
        m = self.manifests[pid]
        self.installing.add(pid)
        self.install_errors.pop(pid, None)
        try:
            if m.path is None or not (m.path / "pyproject.toml").is_file():
                raise RuntimeError(f"{m.path} not found: install it by hand")
            self.log_dir.mkdir(parents=True, exist_ok=True)
            log = self.log_dir / f"{pid}-install.log"
            with open(log, "w", encoding="utf-8") as out:
                code = subprocess.call([sys.executable, "-m", "pip", "install", "-e", m.target],
                                       stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                       timeout=INSTALL_TIMEOUT_S)
            importlib.invalidate_caches()
            self.installed[pid] = is_installed(m.dist)
            if code or not self.installed[pid]:
                raise RuntimeError(f"installation failed (code {code}): {_last_line(log)}")
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            self.install_errors[pid] = str(e)
            raise RuntimeError(str(e)) from e
        finally:
            self.installing.discard(pid)

    def start(self, pid: str) -> None:
        if not self.manifests[pid].process or self.running(pid):
            return
        if not self.installed[pid]:
            raise RuntimeError(f"{pid} is not installed")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self.log_dir / f"{pid}.log", "w", encoding="utf-8") as out:
            env = {**os.environ, **({"RACELAB_DATA_DIR": str(self.data_dir)} if self.data_dir else {})}
            self.procs[pid] = subprocess.Popen(self.command(pid), stdout=out, stderr=subprocess.STDOUT,
                                               stdin=subprocess.DEVNULL, env=env)

    def stop(self, pid: str) -> None:
        proc = self.procs.pop(pid, None)
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def stop_all(self) -> None:
        for pid in list(self.procs):
            self.stop(pid)

    def running(self, pid: str) -> bool:
        proc = self.procs.get(pid)
        return proc is not None and proc.poll() is None

    def error(self, pid: str) -> str | None:
        """Why the plugin is not running as it should: a failed install, or the process exited."""
        if pid in self.install_errors:
            return self.install_errors[pid]
        proc = self.procs.get(pid)
        if proc is None or proc.poll() is None:
            return None
        last = _last_line(self.log_dir / f"{pid}.log")
        return f"stopped (code {proc.returncode})" + (f": {last}" if last else "")

    def snapshot(self, on: list[str]) -> list[dict[str, Any]]:
        return [{"id": pid, "installed": self.installed[pid], "installing": pid in self.installing,
                 "on": pid in on, "running": self.running(pid), "error": self.error(pid)}
                for pid in self.manifests]


def _last_line(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    return lines[-1][:200] if lines else ""
