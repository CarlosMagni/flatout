#!/usr/bin/env python3
"""The test suites (racelab, imu_fusion, bots, strategist, carreralib) and check_public, at once: one line each, failures in full.

    python tools/check.py              everything, before a commit goes to main
    python tools/check.py --changed    the test files that import (or name) what changed since origin/main, in seconds

--changed takes the test files that import a changed file themselves (ast, or through a test helper). It does not
see a test that reaches it through another module (grid.py picks test_grid, not the tests of the estimator that
uses the grid), nor what is only loaded by name (add-ons found by entry point): run everything before main.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ("racelab/src", "addons/bots/src", "addons/imu_fusion/src", "trackloc/src", "carreralib/src", "strategist/src")
# suite -> its folder and its pytest workers: the slowest one alone would take every core
SUITES = {"racelab": ("racelab", "4"), "imu_fusion": ("addons/imu_fusion", "3"), "bots": ("addons/bots", "4"),
          "strategist": ("strategist", "0"), "carreralib": ("carreralib", "0")}  # (trackloc, a minute long: GitHub runs it)
TEST_DIRS = tuple(f"{folder}/tests" for folder, _ in SUITES.values())


def modules(root: Path) -> dict[str, set[str]]:
    """Every python file that can be imported -> the files it imports."""
    names: dict[str, set[str]] = {}  # module name -> files (two folders are called `tests`)
    dotted: dict[str, str] = {}  # file -> its package, for the relative imports
    for base in (*SRC, "racelab", "addons/imu_fusion", *TEST_DIRS, "tools"):
        for path in (root / base).rglob("*.py"):
            if base in ("racelab", "addons/imu_fusion") and "tests" not in path.relative_to(root / base).parts[:1]:
                continue
            file = path.relative_to(root).as_posix()
            parts = path.relative_to(root / base).with_suffix("").parts
            name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
            names.setdefault(name, set()).add(file)
            dotted[file] = name if parts[-1] == "__init__" else name.rpartition(".")[0]
    graph = {}
    for file, package in dotted.items():
        wanted = set()
        for node in ast.walk(ast.parse((root / file).read_bytes())):
            if isinstance(node, ast.Import):
                wanted |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                above = package.split(".")[:len(package.split(".")) - node.level + 1] if node.level else []
                base = ".".join([*above, *([node.module] if node.module else [])])
                wanted |= {base, *(f"{base}.{a.name}" for a in node.names)}
        graph[file] = {f for name in wanted for f in names.get(name, ())}
    return graph


def affected(changed: list[str], root: Path = ROOT) -> tuple[set[str], list[str]]:
    """(test files to run, changed files no test reaches)."""
    graph = modules(root)
    text = {f: (root / f).read_text(encoding="utf-8", errors="replace") for f in graph}
    tests = {f for f in graph if f.startswith(TEST_DIRS) and Path(f).name.startswith("test_")}
    wanted, unseen = set(), []
    for change in changed:
        path = Path(change)
        if path.suffix == ".md":  # a README is named everywhere and changes nothing
            continue
        if path.name == "conftest.py":
            hit = {t for t in tests if t.startswith(f"{path.parent.as_posix()}/")}
        else:
            hit = {change} & set(graph)
            if not hit:  # data, page, script: whoever names it (net.json, i18n.js, ready.py)
                hit = {f for f, body in text.items() if re.search(rf"\b{re.escape(path.name)}\b", body)}
        # one step, two through a test helper: the whole chain picks nearly every test for nearly any change
        helpers = {f for f, imports in graph.items() if imports & hit and f.startswith(TEST_DIRS)} - tests
        found = {t for t in tests if t in hit or graph[t] & (hit | helpers)}
        wanted |= found
        if not found:
            unseen.append(change)
    return wanted, unseen


def changed_files() -> list[str]:
    """Since origin/main (last fetched), committed or not, new files included."""
    def git(*args: str) -> list[str]:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()

    base = git("merge-base", "origin/main", "HEAD")[0]
    return sorted(set(git("diff", "--name-only", base) + git("ls-files", "--others", "--exclude-standard")))


def main(argv: list[str]) -> int:
    t0 = time.monotonic()
    only, unseen = None, []
    if "--changed" in argv:
        only, unseen = affected(changed_files())
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(str(ROOT / p) for p in (*SRC, "racelab"))}
    runs, done = {}, {}

    def start(name: str, command: list[str], cwd: Path) -> None:
        out = tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace")
        runs[name] = subprocess.Popen(command, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT), out

    for name, (folder, workers) in SUITES.items():
        files = [] if only is None else sorted(f[len(folder) + 1:] for f in only if f.startswith(f"{folder}/"))
        if only is None or files:
            few = only is not None and len(files) < 3 and name != "bots"  # workers cost more than they save
            steal = ["--dist", "worksteal"] if name == "bots" else []  # a few long tests among short ones
            start(name, [sys.executable, "-m", "pytest", "-q", "--tb=short", "-n", "0" if few else workers, *steal, *files],
                  ROOT / folder)
        else:
            print(f"--  {name:<13} rien à lancer")
    start("check_public", [sys.executable, "tools/check_public.py"], ROOT)
    while len(done) < len(runs):
        for name, (proc, _) in runs.items():
            if name not in done and proc.poll() is not None:
                done[name] = time.monotonic() - t0
        time.sleep(0.05)
    failed = False
    for name, (proc, out) in runs.items():
        out.seek(0)
        text = out.read().rstrip()
        last = text.splitlines()[-1].strip("= ") if text else ""
        ok = proc.returncode == 0
        failed |= not ok
        print(f"{'OK ' if ok else 'NON'} {name:<13} {last} [{done[name]:.0f} s]")
        if not ok:  # from the first report on, not the dots
            print(text[max(text.find("\n==="), 0):].strip())
    if unseen:
        print(f"    sans essai : {', '.join(unseen)}")
    print(f"{'ÉCHEC' if failed else 'TOUT PASSE'} ({time.monotonic() - t0:.0f} s)")
    return 1 if failed else 0


if __name__ == "__main__":
    venv = ROOT / ".venv"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if python.exists() and Path(sys.prefix).resolve() != venv.resolve():
        os.execv(str(python), [str(python), __file__, *sys.argv[1:]])
    sys.exit(main(sys.argv[1:]))
