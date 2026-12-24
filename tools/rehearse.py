#!/usr/bin/env python3
"""The real RaceLab, with nothing plugged in: a fake hub hands it the radio packets and the line crossings of a recorded
session, at their own pace. Says what broke, exit code 0 or 1.

    python tools/rehearse.py [SESSION] [--seconds 120] [--bots 1 2] [--data-dir ~/.racelab] [--sessions DIR] [--port 0]

The simulated RaceLab (--sim, tools/ready.py) has its own track and its own places: neither the IMU add-on's locators nor
a pilot that needs a car's sheet ever run there. On 2026-12-24 every test was green and the add-on died 51 s into a real
session. The cars do what they did that day whatever the bots ask: this shows that all of it holds together, not how fast
it drives. SESSION: the name of a recording (20261223-133321), the last long one if none. Settings, garage and network are read
from a copy of --data-dir; --port keeps the page at a known place, to look at it meanwhile (http://127.0.0.1:PORT).
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import ready

MUTE_S = 10.0  # a car drives all this long by its sensor and none has a place: the tracking is dead
TURN = 2000  # 30 degrees a second about the vertical, in the sensor's units: no car that stands does that


def lines(path: Path):
    """The lines of a recording, up to where it was cut short."""
    try:
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
            yield from f
    except (EOFError, OSError):
        return


def recording(folder: Path, name: str | None) -> tuple[str, list, list]:
    """(name, [(t, packet line)], [(t, crossing)]) of that session, or of the last one that says at least a minute of it."""
    for path in sorted(folder.glob(f"{name or ''}*-radio.txt.gz"), reverse=True):
        packets = []
        for line in lines(path):
            try:
                t, text = json.loads(line.split(" ", 1)[1].replace("'", '"'))
            except (ValueError, IndexError):
                continue
            if text[:2] in ("I,", "V,", "M,"):  # (C, S: what the real CU was asked and answered)
                packets.append((t, text))
        events = path.with_name(path.name.replace("-radio.txt.gz", "-events.jsonl.gz"))
        crossings = [(e["t"], e["data"]) for e in map(json.loads, (x for x in lines(events) if '"crossing"' in x and x.endswith("\n")))
                     if e["name"] == "crossing"]
        if packets and crossings and (name or packets[-1][0] - packets[0][0] > 60):
            return path.name.removesuffix("-radio.txt.gz"), packets, [c for c in crossings if c[0] >= packets[0][0]]
    raise SystemExit(f"aucune séance enregistrée avec sa radio dans {folder}" + (f" sous le nom {name}" if name else ""))


def serve(home: Path, name: str, port: str, sessions: str) -> None:
    """The child: RaceLab as Charles starts it, but for its serial ports."""
    import racelab.__main__
    import racelab.app
    import racelab.plugins
    import serial
    import serial.tools.list_ports

    sys.path.append(str(ready.ROOT / "racelab"))
    from tests.test_link import FakeCU
    from tests.test_radio_cu import CuHub

    _, packets, crossings = recording(Path(sessions), name)

    class Replay(CuHub):
        def __init__(self):
            super().__init__(FakeCU(version=b"8400"))
            threading.Thread(target=self.play, daemon=True).start()

        def play(self):
            t0, beat, start, i, j, sent = time.monotonic(), 0.0, None, 0, 0, set()
            while True:
                now = time.monotonic()
                if now - beat > 1:
                    beat = now
                    self.push(f"H,{int((now - t0) * 1e6)},{i},0")  # the hub's sign of life
                    (home / "ordres").write_text(" ".join(sorted(sent)))
                if start is None and (home / "go").exists():
                    start = now
                while start and i < len(packets) and packets[i][0] - packets[0][0] <= now - start:
                    self.push(packets[i][1])
                    i += 1
                while start and j < len(crossings) and crossings[j][0] - packets[0][0] <= now - start:
                    d = crossings[j][1]
                    self.cu.timers.append((d["slot"], d["cu_ts"], d["sector"]))
                    j += 1
                with self.cu.lock:
                    sent |= {f.hex() for f in self.cu.frames if f[:1] == b"C"}
                    del self.cu.frames[:], self.cu.times[:]
                time.sleep(0.004)

        def close(self):
            pass

    hub = Replay()

    def port_of(device=None, *_, **__):
        if device != "/dev/replay":
            raise serial.SerialException("rehearse.py: no other port")
        return hub

    async def no_update(self, *_, **__):
        pass

    command = racelab.plugins.PluginRunner.command

    def elsewhere(self, pid):  # the add-ons' pages on free ports
        args = command(self, pid)
        if "--port" in args:
            args[args.index("--port") + 1] = str(free_port())
        return args

    serial.Serial = port_of
    serial.tools.list_ports.comports = lambda *_, **__: [SimpleNamespace(
        device="/dev/replay", vid=0x303A, pid=0x1001, serial_number="REPLAY", description="", manufacturer="", product="", hwid="")]
    racelab.plugins.PluginRunner.command = elsewhere
    racelab.app.RaceLabApp.check_updates = no_update
    racelab.__main__.main(["--advanced", "--host", "127.0.0.1", "--port", port, "--data-dir", str(home / ".racelab"), "--no-browser"])


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def drive(url: str, home: Path, bots: list[int], seconds: float, packets: list) -> tuple[list[str], list[str]]:
    """(what broke, what was seen)."""
    import aiohttp

    bad, first = [], packets[0][0]
    turns = {int(t - first) for t, text in packets if text[:2] == "I," and abs(int(text.rsplit(",", 1)[1])) > TURN}
    drives = {s + d for s in turns for d in (-2, -1, 0, 1, 2)}  # the seconds in which some car drives (one that stands has no place yet)
    async with aiohttp.ClientSession() as http:
        for _ in range(100):
            try:
                ws = await http.ws_connect(f"{url}?agent=rehearse&state_hz=20", max_msg_size=2**26)
                break
            except aiohttp.ClientError:
                await asyncio.sleep(0.2)
        else:
            return ["RaceLab n'a pas démarré"], []
        n = 0

        async def reply(want):
            while True:
                msg = await asyncio.wait_for(ws.receive(), 20)
                if msg.type != aiohttp.WSMsgType.TEXT:
                    raise RuntimeError("RaceLab a coupé la connexion")
                d = json.loads(msg.data)
                if want(d):
                    return d

        async def op(name, **args):
            nonlocal n
            n += 1
            await ws.send_json({"id": n, "op": name, **args})
            d = await reply(lambda r: r["type"] == "reply" and r["id"] == n)
            if not d["ok"]:
                raise RuntimeError(f"{name} refusé : {d['error']}")
            return d.get("result")

        async def state():
            return (await reply(lambda r: r["type"] == "state"))["data"]

        end = time.monotonic() + 25
        while (st := await state())["link"]["state"] != "connected":
            if time.monotonic() > end:
                return [f"la CU ne répond pas : {st['link'].get('error')}"], []
        await op("drivers.update", drivers=[{"slot": s, "driven_by": "bot" if s in bots else "human"} for s in range(4)])
        await op("race.setup", settings={"type": "practice"})
        await op("race.start")
        (home / "go").touch()
        t0, since, worst, gone, drove, placed, status = time.monotonic(), None, 0.0, 0.0, Counter(), Counter(), ""
        last = t0
        while (now := time.monotonic()) - t0 < seconds:
            st = await state()
            cars = [c["slot"] for c in (st.get("positions") or {}).get("cars", []) if c.get("s") is not None]
            placed.update(cars)
            placed["all"] += 1
            if cars or int(now - t0) not in drives:
                since = None
            else:
                since = since or now
                worst = max(worst, now - since)
            card = next((c for c in st["connectors"] if c["agent"] == "imu"), None)
            status, gone = (card["status"] or status, 0.0) if card else (status, gone + now - last)
            last = now
            if gone > 5:
                bad.append(f"l'extension IMU n'est plus là, à {now - t0:.0f} s")
                break
            for s in bots:
                drove[st["bots"][s]["brain"].get("arm") if st["bots"][s].get("brain") else None] += st["bots"][s]["throttle"] > 0
        if worst > MUTE_S:
            bad.append(f"{worst:.0f} s de suite sans place pour aucune voiture, alors qu'il y en a une qui roule")
        there = [s for s in bots if placed[s] > 0.1 * placed["all"]]
        if there and not any(drove.values()):
            bad.append("aucun bot n'a donné de gaz")
        if there and len((home / "ordres").read_text().split()) < 5:
            bad.append("la CU n'a reçu que quelques ordres")
        bad += [f"extension {p['id']} : {p['error']}" for p in st["plugins"] if p.get("error")]
        bad += [f"journal : {e['text']}" for e in await op("log") if e["level"] == "error"]
        seen = [f"extension IMU : {status}", "une place " + ", ".join(
            f"voiture {s + 1} {100 * placed[s] / placed['all']:.0f} %" for s in range(4) if placed[s]) + " du temps",
            f"du gaz par {', '.join(str(a or 'le bot') for a in drove if drove[a])}", f"au pire {worst:.1f} s sans aucune place"]
        if not there:
            seen.append("les voitures confiées aux bots n'étaient pas sur la piste ce jour-là : leurs pilotes n'ont rien prouvé (--bots)")
        await op("race.stop")
        return bad, seen


def main() -> int:
    ap = argparse.ArgumentParser(description="Une vraie séance rejouée dans le vrai RaceLab, sans rien brancher")
    ap.add_argument("session", nargs="?")
    ap.add_argument("--seconds", type=float, default=120)
    ap.add_argument("--bots", type=int, nargs="+", default=[1], help="les places (0 à 3) qu'un bot conduit")
    ap.add_argument("--data-dir", default="~/.racelab", help="réglages, garage et réseau (lus, jamais écrits)")
    ap.add_argument("--sessions", default="~/.racelab/sessions", help="les séances enregistrées")
    ap.add_argument("--port", type=int, default=0)
    a = ap.parse_args()
    data, sessions = (Path(x).expanduser().resolve() for x in (a.data_dir, a.sessions))
    name, packets, crossings = recording(sessions, a.session)
    seconds = min(a.seconds, packets[-1][0] - packets[0][0])
    print(f"{name} : {len(packets)} mesures, {len(crossings)} passages, {seconds:.0f} s rejouées", flush=True)
    home, port = Path(tempfile.mkdtemp(prefix="racelab-rehearse-")), a.port or free_port()
    child = None
    try:
        shutil.copytree(data, home / ".racelab", ignore_dangling_symlinks=True,
                        ignore=lambda d, names: [x for x in names if Path(d) == data and x in ready.NOT_COPIED])
        env = {**os.environ, "HOME": str(home), "PYTHONPATH": os.pathsep.join(ready.SRC), "PYTHONUNBUFFERED": "1"}
        with open(home / "racelab.log", "w", encoding="utf-8") as log:
            child = subprocess.Popen([sys.executable, __file__, "--serve", str(home), name, str(port), str(sessions)], cwd=home, env=env,
                                     stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            bad, seen = asyncio.run(drive(f"ws://127.0.0.1:{port}/ws", home, a.bots, seconds, packets))
        except (RuntimeError, TimeoutError) as e:
            bad, seen = [str(e) or "RaceLab ne répond plus"], []
        ready.close(child)
        child = None
        bad += ready.errors_in(home)
    finally:
        if child is not None:
            ready.close(child)
        shutil.rmtree(home, ignore_errors=True)
    for text in seen:
        print("    " + text)
    for text in bad:
        print("NON " + text[:300])
    print("ÇA CASSE" if bad else "ÇA TIENT")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve(Path(sys.argv[2]), *sys.argv[3:6])
    else:
        python = ready.ROOT / ".venv/bin/python"
        if python.exists() and Path(sys.prefix).resolve() != python.parents[1].resolve():
            os.execv(str(python), [str(python), __file__, *sys.argv[1:]])
        sys.exit(main())
