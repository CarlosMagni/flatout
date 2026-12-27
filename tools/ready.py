#!/usr/bin/env python3
"""Ready to drive? One line per point, exit code 0 or 1, in under 90 s. Changes nothing of yours.

The checkout (clean, equal to origin/main as last fetched), the ports of a forgotten RaceLab, the settings, the
garage and its sensors, the network of the places, the newest car node image; then a simulated RaceLab on a copy of the data folder, on other
ports, with its add-ons and the bots, until every bot has done one whole lap. No serial port is opened, nothing is killed
that this program did not start.

The simulation has its own track and places: the IMU add-on's locators and the pilots that need a car's sheet never run in it.
tools/rehearse.py plays a recorded session through the real thing.

    python tools/ready.py [--data-dir ~/.racelab]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
SRC = [str(ROOT / p) for p in ("racelab/src", "addons/bots/src", "addons/imu_fusion/src", "trackloc/src",
                               "carreralib/src")]
PORTS = (8130, 8140, 8141)  # RaceLab, the camera's page, the IMU add-on's page
DEADLINE_S = 85.0
CLOSE_S = 10.0  # kept of the deadline to close the simulation
NOT_COPIED = ("sessions", "voices", "debug", "plugins")  # plugins: old logs
STOPS = [getattr(signal, n) for n in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, n)]

# the simulated RaceLab: no serial port, no update check (GitHub), the add-ons' pages on free ports
CHILD = """
import socket, sys, serial, serial.tools.list_ports
serial.tools.list_ports.comports = lambda *a, **k: []
def shut(self): raise serial.SerialException("ready.py: no serial port")
serial.Serial.open = shut
import racelab.app, racelab.plugins, racelab.__main__
async def no_update(self, *a, **k): pass
racelab.app.RaceLabApp.check_updates = no_update
command = racelab.plugins.PluginRunner.command
def elsewhere(self, pid):
    args = command(self, pid)
    if "--port" in args:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            args[args.index("--port") + 1] = str(s.getsockname()[1])
    return args
racelab.plugins.PluginRunner.command = elsewhere
racelab.__main__.main(sys.argv[1:])
"""


def check_git(root: Path = ROOT) -> tuple[bool, str]:
    def git(*args: str) -> str:
        return subprocess.run(["git", "--no-optional-locks", *args], cwd=root, capture_output=True, text=True,
                              check=True).stdout.rstrip()

    try:
        dirty = [line[3:] for line in git("status", "--porcelain").splitlines()]
        head, main = (git("rev-parse", "--short", ref) for ref in ("HEAD", "origin/main"))
        ahead, behind = git("rev-list", "--left-right", "--count", "HEAD...origin/main").split()
    except (subprocess.CalledProcessError, OSError, ValueError) as e:
        return False, f"git illisible : {getattr(e, 'stderr', None) or e}".strip()
    bad = []
    if dirty:
        bad.append(f"{len(dirty)} fichier(s) non commité(s) : {', '.join(dirty[:3])}")
    if head != main:
        bad.append(f"HEAD {head} différent d'origin/main {main} ({ahead} en avance, {behind} en retard)")
    return not bad, " ; ".join(bad) or f"propre, égale à origin/main ({head})"


def check_ports(ports=PORTS) -> tuple[bool, str]:
    """Who listens (lsof, never an HTTP request: a frozen program still holds its port). Nothing is killed."""
    cmd = ["lsof", "-nP", "-Fpn", "-sTCP:LISTEN", *(f"-iTCP:{p}" for p in ports)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"lsof impossible : {e}"
    held, pid = {}, ""
    for line in out.splitlines():
        if line[0] == "p":
            pid = line[1:]
        elif line[0] == "n":
            held[int(line.rsplit(":", 1)[1])] = pid
    who = []
    for port, pid in sorted(held.items()):
        ps = subprocess.run(["ps", "-o", "stat=,command=", "-p", pid], capture_output=True, text=True).stdout.split()
        stat, argv = (ps[0], ps[1:]) if ps else ("?", ["?"])
        frozen = ", figé" if stat.startswith("T") else ""
        who.append(f"{port} tenu par le processus {pid}{frozen} : {' '.join([Path(argv[0]).name, *argv[1:]])[:110]}")
    return not who, " ; ".join(who) or f"{', '.join(map(str, ports))} libres"


def check_settings(data: Path):
    """(ok, text, config): every JSON file the app reads parses, and settings.json is accepted whole."""
    from racelab.config import load_config

    bad = []
    for path in [data / "settings.json", *(p for d in ("garage", "layouts", "addons", "bots/learned")
                                           for p in sorted((data / d).glob("*.json")))]:
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            bad.append(f"{path.relative_to(data)} : {e}")
    warned: list[str] = []
    handler = logging.Handler(logging.WARNING)
    handler.emit = lambda record: warned.append(record.getMessage())  # load_config only warns, then uses defaults
    log = logging.getLogger("racelab.config")
    log.addHandler(handler)
    try:
        cfg = load_config(data_dir=str(data))
    except Exception as e:
        return False, " ; ".join([*bad, f"configuration refusée : {e}"]), None
    finally:
        log.removeHandler(handler)
    bad += [w for w in warned if not any(w.startswith("settings.json") and b.startswith("settings.json") for b in bad)]
    if bad:
        return False, " ; ".join(bad), cfg
    return True, f"lus, circuit « {cfg.layout} », extensions : {', '.join(cfg.plugins_on) or 'aucune'}", cfg


def cars_of(cfg) -> dict[int, str]:
    return {d.slot: d.car for d in cfg.drivers[:6] if d.enabled and d.car}


def check_garage(data: Path, cfg) -> tuple[bool, str]:
    """Every car has its sheet with a sensor, and the radio panel and the IMU add-on give each sensor to that car."""
    from racelab.app import RaceLabApp
    from racelab.garage import GarageStore

    bad, nodes, names = [], {}, {}
    for path in sorted((data / "garage").glob("*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            name = doc["name"]
            names[name.casefold()] = name
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            bad.append(f"{path.name} illisible ({e})")
            continue
        try:
            node = int(doc["sections"]["calibration"]["data"]["sensor"]["node"])
        except (KeyError, TypeError, ValueError):
            bad.append(f"{name} : pas de fiche capteur")
            continue
        if node in nodes:
            bad.append(f"capteur {node} sur deux voitures : {nodes[node]} et {name}")
        nodes[node] = name
    cars = cars_of(cfg)
    bad += [f"{car} (place {slot + 1}) n'est pas au garage" for slot, car in cars.items() if car.casefold() not in names]
    if not cars:
        bad.append("aucune voiture sur les places actives")
    try:
        slots = json.loads((data / "addons" / "imu_fusion.json").read_text(encoding="utf-8")).get("node_slots") or {}
    except (OSError, ValueError):
        slots = {}
    # the panel's own rule, on the sensors of the sheets
    panel = SimpleNamespace(cfg=cfg, garage=GarageStore(data / "garage"), radio_build={}, radio=SimpleNamespace(
        state=lambda: {"devices": [{"node": n, "slot": n - 1} for n in sorted(nodes)]}))
    said = []
    for d in RaceLabApp._radio_state(panel)["devices"]:
        node, car = d["node"], nodes[d["node"]]
        shown = cars.get(d["slot"], "rien")
        if shown.casefold() != car.casefold():
            bad.append(f"panneau radio : capteur {node} ({car}) affiché comme {shown}")
        imu = slots.get(str(node), node - 1)
        if imu != d["slot"]:
            bad.append(f"extension IMU : capteur {node} ({car}) donné à la place {imu + 1}, pas {d['slot'] + 1}")
        said.append(f"{node}={car}")
    return not bad, " ; ".join(bad) or f"{len(names)} voitures, capteurs {', '.join(said)}"


def check_network(data: Path, cfg) -> tuple[bool, str]:
    """The IMU add-on's network of the places (ear.py), if there is one, was taught on the track in use and on every car.
    The simulated run cannot tell: its map is its own, where no network ever speaks."""
    from imu_fusion import ear
    from imu_fusion.trackmap import TrackMap
    from racelab.app import RaceLabApp
    from racelab.assembler import LayoutStore

    folder = data / "addons" / "imu_fusion"
    files = sorted(p.name for p in folder.glob("*.npz"))
    if not files:
        return True, "aucun réseau appris : la grille dit la place à elle seule"
    app = SimpleNamespace(layouts=LayoutStore(data / "layouts"), cfg=cfg, _log=lambda *a, **k: None)
    geo = RaceLabApp._assembled_geometry(app)[1]
    model = ear.find(folder, TrackMap(geo)) if geo else None
    if model is None:
        return False, f"réseau d'un autre circuit que « {cfg.layout} » ou illisible, la grille serait seule : {', '.join(files)}"
    unknown = [car for car in cars_of(cfg).values() if car.casefold() not in model.cars]
    text = f"{model.path.name}, appris sur ce circuit" + (f", mais pas avec : {', '.join(unknown)}" if unknown else "")
    return True, text + (f" ({len(files)} fichiers, celui-ci sert)" if len(files) > 1 else "")


def check_images(data: Path, root: Path = ROOT) -> tuple[bool, str]:
    from racelab.radio import images, ota

    folder, bad = data / "radio" / "images", []
    for path in sorted(folder.glob("*.bin")):
        try:
            images.check(path.read_bytes())  # the library silently drops a bad one and offers an older image
        except (OSError, ota.OtaError) as e:
            bad.append(f"{path.name} illisible ({e})")
    image = images.ImageLibrary(folder).latest("imu-node")
    if image is None:
        bad.append("aucune image de voiture chargée dans RaceLab")
    if bad:
        return False, " ; ".join(bad)
    text = f"{image.name}, construite le {image.built}"
    built = ota.parse_built(image.built)
    commit = subprocess.run(["git", "log", "-1", "--format=%ct", "--", "addons/imu_fusion/firmware"], cwd=root,
                            capture_output=True, text=True).stdout.strip()
    if built and commit and int(commit) > built.timestamp() + 3600:  # built then committed: minutes apart
        text += " (à voir : le code du boîtier a changé après)"
    return True, text


async def _drive(url: str, child: subprocess.Popen, cars: dict[int, str], extensions: list[str], end: float) -> str:
    """Bots on every car, a practice session, one lap each. Returns what went well, raises what did not."""
    import aiohttp

    async with aiohttp.ClientSession() as http:
        while True:
            if child.poll() is not None:
                raise RuntimeError(f"RaceLab s'est arrêté (code {child.returncode})")
            try:
                ws = await http.ws_connect(f"{url}?agent=ready&state_hz=4", max_msg_size=2**26)
                break
            except aiohttp.ClientError:
                await asyncio.sleep(0.2)
        n = 0

        async def until(want):
            while True:
                msg = await ws.receive()
                if msg.type != aiohttp.WSMsgType.TEXT:
                    raise RuntimeError("RaceLab a coupé la connexion")
                reply = json.loads(msg.data)
                if want(reply):
                    return reply

        async def op(name, **args):
            nonlocal n
            n += 1
            await ws.send_json({"id": n, "op": name, **args})
            reply = await until(lambda r: r.get("type") == "reply" and r.get("id") == n)
            if not reply["ok"]:
                raise RuntimeError(f"{name} refusé : {reply['error']}")
            return reply.get("result", reply.get("data"))

        async def state():
            return (await until(lambda r: r.get("type") == "state"))["data"]

        while (await state())["link"]["state"] != "connected":
            pass
        # a driver switched on without a car stood on the grid for good, and every bot waited behind it
        await op("drivers.update", drivers=[{"slot": s, "driven_by": "bot"} if s in cars else {"slot": s, "enabled": False} for s in range(6)])
        await op("race.setup", settings={"type": "practice"})
        await op("race.start")
        best: dict[int, int | None] = {}  # the first lap, from the grid, never counts: a whole one is wanted
        st = {}
        try:
            while not all(best.get(s) for s in cars):
                st = await asyncio.wait_for(state(), max(0.1, min(10.0, end - time.monotonic())))
                best = {c["slot"]: c["best_ms"] for c in st["cars"]}
                if st.get("estop"):
                    raise RuntimeError("arrêt d'urgence (E-STOP) pendant la simulation")
        except TimeoutError:
            late = [f"{car} ({(st.get('bots') or [{}] * 8)[s].get('gate') or 'sans raison dite'})"
                    for s, car in cars.items() if not best.get(s)]
            raise RuntimeError(f"pas de tour bouclé pour : {', '.join(late)}") from None
        plugins = {p["id"]: p for p in st["plugins"]}
        for pid in extensions:
            p = plugins.get(pid)
            if p is None or p["error"] or (pid in ("imu", "camera") and not p["running"]):
                raise RuntimeError(f"extension {pid} : {p['error'] if p else 'introuvable'}")
        errors = [e["text"] for e in await op("log") if e["level"] == "error"]
        if errors:
            raise RuntimeError(f"erreur au journal : {errors[0]}")
        await ws.close()
        return f"{len(cars)} bots, un tour chacun"


def errors_in(folder: Path) -> list[str]:
    """The lines of the simulation's logs that tell of an error."""
    found = []
    for path in [folder / "racelab.log", *sorted((folder / ".racelab" / "plugins").glob("*.log"))]:
        if path.is_file():
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            for i, line in enumerate(lines):
                if "Traceback" in line:
                    found.append(f"{path.name} : {lines[-1].strip()}")
                    break
                if " ERROR " in line or " CRITICAL " in line:
                    found.append(f"{path.name} : {line.strip()}")
    return found


def check_sim(data: Path, cfg, budget: float) -> tuple[bool, str]:
    t0 = time.monotonic()
    tmp = Path(tempfile.mkdtemp(prefix="racelab-ready-"))
    child = None
    try:
        shutil.copytree(data, tmp / ".racelab", ignore_dangling_symlinks=True,
                        ignore=lambda d, names: [x for x in names if Path(d) == data and x in NOT_COPIED])
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        # HOME: whatever says ~/.racelab in there means the copy
        env = {**os.environ, "HOME": str(tmp), "PYTHONPATH": os.pathsep.join(SRC), "PYTHONUNBUFFERED": "1"}
        with open(tmp / "racelab.log", "w", encoding="utf-8") as log:
            child = subprocess.Popen(
                [sys.executable, "-c", CHILD, "--sim", "--advanced", "--host", "127.0.0.1", "--port", str(port),
                 "--data-dir", str(tmp / ".racelab"), "--no-browser"],
                cwd=tmp, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                start_new_session=True)  # its add-ons in the same group: closed together
        try:
            said = asyncio.run(asyncio.wait_for(
                _drive(f"ws://127.0.0.1:{port}/ws", child, cars_of(cfg), cfg.plugins_on, t0 + budget),
                budget + 2 - (time.monotonic() - t0)))
            ok = True
        except TimeoutError:
            ok, said = False, f"rien au bout de {budget:.0f} s"
        except Exception as e:
            ok, said = False, str(e)
        close(child)  # before reading the logs: the way out can fail too
        child = None
        errors = errors_in(tmp)
        if errors:
            ok, said = False, f"{said} ; {len(errors)} erreur(s), la première : {errors[0][:200]}"
        return ok, f"{said} ({time.monotonic() - t0:.0f} s)"
    finally:
        for sig in STOPS:  # a second Ctrl-C does not cut the closing short
            signal.signal(sig, signal.SIG_IGN)
        if child is not None:
            close(child)
        shutil.rmtree(tmp, ignore_errors=True)


def close(child: subprocess.Popen) -> None:
    """Ends the simulation and its add-ons: only the group this program started."""
    if child.poll() is None:
        child.terminate()  # RaceLab stops its add-ons itself
        try:
            child.wait(CLOSE_S - 2)
        except subprocess.TimeoutExpired:
            pass
    try:
        os.killpg(child.pid, signal.SIGKILL)  # what is left of the group
    except OSError:
        pass
    child.wait()


def main(argv: list[str] | None = None) -> int:
    t0 = time.monotonic()
    ap = argparse.ArgumentParser(description="Prêt à rouler ?")
    ap.add_argument("--data-dir", default="~/.racelab", help="le dossier de RaceLab (lu, jamais écrit)")
    data = Path(ap.parse_args(argv).data_dir).expanduser().resolve()
    failed: list[str] = []

    def say(name: str, ok: bool, text: str) -> None:
        print(f"{'OK ' if ok else 'NON'} {name:<9} {text}", flush=True)
        if not ok:
            failed.append(name)

    say("code", *check_git())
    say("ports", *check_ports())
    ok, text, cfg = check_settings(data)
    say("réglages", ok, text)
    if cfg is not None:
        say("garage", *check_garage(data, cfg))
        say("réseau", *check_network(data, cfg))
    say("image", *check_images(data))
    if cfg is not None and cars_of(cfg):
        say("essai", *check_sim(data, cfg, DEADLINE_S - CLOSE_S - (time.monotonic() - t0)))
    else:
        say("essai", False, "pas lancé : réglages illisibles ou aucune voiture")
    print(f"{'PAS PRÊT : ' + ', '.join(failed) if failed else 'PRÊT À ROULER'} ({time.monotonic() - t0:.0f} s)")
    return 1 if failed else 0


if __name__ == "__main__":
    venv = ROOT / ".venv"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if python.exists() and Path(sys.prefix).resolve() != venv.resolve():
        os.execv(str(python), [str(python), __file__, *sys.argv[1:]])
    def stop(*_):  # Ctrl-C, or the terminal closed: the simulation is closed all the same
        raise KeyboardInterrupt

    for sig in STOPS:
        signal.signal(sig, stop)
    sys.path[:0] = SRC
    sys.dont_write_bytecode = True
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("interrompu")
else:
    sys.path[:0] = [p for p in SRC if p not in sys.path]
