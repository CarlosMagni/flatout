"""The real programs together: RaceLab in its own process, this add-on in another, and the samples of a (synthetic) car
arriving where the hub's do, on a serial port. What unit tests did not see on 2026-12-22 (the status page answering
500 as soon as a car's lane was known) fails here.

The port is a pseudo-terminal, and it is the only one RaceLab is shown: it can never open a hub that is really plugged
in. The CU, behind that hub, never answers: a virtual one would refuse the add-on's positions."""

import json
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from imu_fusion import calibrate
from imu_fusion.hub import Hub
from imu_fusion.params import Params
from racelab.garage import GarageStore

from .synth import World, run
from .test_ear import BINS, weights

pty = pytest.importorskip("pty")  # not on Windows
pytest.importorskip("serial")

LEFT, RIGHT = ({"piece": "curve-r1-60", "turn": t} for t in ("left", "right"))
PIECES = [{"piece": "cu-connecting-section"}, {"piece": "straight"}, {"piece": "straight"}, LEFT, LEFT, LEFT,
          RIGHT, LEFT, LEFT, RIGHT, LEFT, LEFT, LEFT]  # no two places alike: the car is found from its curves alone
RACELAB = """
import sys
import racelab.radio, racelab.update, racelab.__main__
racelab.radio.espressif_ports = lambda: [(sys.argv[1], "smoke")]
racelab.radio.BAUD = 115200  # a pseudo-terminal refuses the hub's 921600
racelab.update.check = lambda *a, **k: {"available": False, "latest": None}
racelab.__main__.main(sys.argv[2:])
"""


class Recorder(Hub):
    """A hub that keeps the samples it is given, as the lines of the radio hub."""

    def __init__(self) -> None:
        super().__init__(Params())
        self.lines: list[tuple[float, str]] = []

    def ingest(self, raw) -> None:
        self.lines.append((raw.rx, f"I,{raw.node},{raw.seq},{raw.t_us},{','.join(map(str, raw.a + raw.g))}"))


def free_port() -> int:
    try:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]
    except OSError as e:
        pytest.skip(f"no port can be opened here: {e}")


def call(url: str, body: dict | None = None):
    req = urllib.request.Request(url, headers={"Content-Type": "application/json", "X-Agent": "smoke"},
                                 data=None if body is None else json.dumps(body).encode())
    with urllib.request.urlopen(req, timeout=3) as r:
        return json.loads(r.read())


def wait(what: str, get, timeout: float = 10.0):
    end = time.monotonic() + timeout
    while True:
        try:
            if v := get():
                return v
        except urllib.error.HTTPError as e:  # it listens, and refuses or fails: never waited out
            pytest.fail(f"{what}: {e.url} answers {e.code}")
        except OSError as e:  # not listening yet
            v = e
        if time.monotonic() > end:
            pytest.fail(f"{what}: not after {timeout:.0f} s ({v!r})")
        time.sleep(0.1)


def test_racelab_and_the_add_on_follow_a_car_from_its_samples(tmp_path):
    world = World(pieces=PIECES)
    rec = Recorder()
    assert rec.set_map(world.meta) is None
    run(rec, world, T=60.0, fixes=False)  # (the car it builds has a chip that is level, node 1, slot 0)
    # its calibration sheet is in the garage, as python -m imu_fusion.calibrate --write leaves it. Without one, a car that
    # never stood still would not be believed (its chip may be tilted)
    GarageStore(tmp_path / "garage").save({"name": "Smoke", "scale": "1:32"})
    calibrate.write("Smoke", {"schema": 1, "sensor": {"node": 1, "signs": [1] * 6, "up": [0.0, 0.0, 1.0], "z_offset": 0.0,
                                                      "date": "2026-12-22"}}, tmp_path / "garage")
    # ... and a network taught on this track with this car (one that always says the same), once RaceLab says who drives it
    (tmp_path / "addons" / "imu_fusion").mkdir(parents=True)
    weights(tmp_path / "addons" / "imu_fusion" / "home.npz", world.meta, place=9, lane=1, speed=0.0, car="Smoke")
    hub_side, port = pty.openpty()
    stop, feeding = threading.Event(), threading.Event()

    def feed() -> None:
        """The hub: its health line every second, and once told to, the car's samples as they come."""
        i, t0, last = 0, None, 0.0
        while not stop.wait(0.005):
            now, out = time.monotonic(), ""
            if now - last > 1.0:
                last, out = now, f"H,{int(now * 1e6)},100,0\n"
            if feeding.is_set():
                t0 = t0 or now
                while i < len(rec.lines) and rec.lines[i][0] <= now - t0:
                    out, i = out + rec.lines[i][1] + "\n", i + 1
            if out:
                os.write(hub_side, out.encode())

    def drain() -> None:  # what RaceLab writes to its hub
        while not stop.is_set():
            if select.select([hub_side], [], [], 0.1)[0]:
                os.read(hub_side, 4096)

    http, page = free_port(), free_port()
    env = {**os.environ, "RACELAB_DATA_DIR": str(tmp_path), "HOME": str(tmp_path), "PYTHONUNBUFFERED": "1"}
    logs = {n: tmp_path / f"{n}.out" for n in ("racelab", "imu")}
    procs: dict[str, subprocess.Popen] = {}

    def start(name: str, *cmd: str) -> None:
        with open(logs[name], "w") as out:
            procs[name] = subprocess.Popen([sys.executable, *cmd], stdout=out, stderr=subprocess.STDOUT, env=env, cwd=tmp_path)

    threads = [threading.Thread(target=f, daemon=True) for f in (feed, drain)]
    for th in threads:
        th.start()
    base, status = f"http://127.0.0.1:{http}", f"http://127.0.0.1:{page}/api/status"
    try:
        start("racelab", "-c", RACELAB, os.ttyname(port), "--radio", "--port", str(http),
              "--data-dir", str(tmp_path), "--no-browser", "--advanced")
        wait("RaceLab", lambda: call(f"{base}/api/meta"))
        call(f"{base}/api/assembler.save", {"name": "smoke", "pieces": PIECES})
        call(f"{base}/api/layout.set", {"name": "smoke"})
        start("imu", "-m", "imu_fusion", "--racelab", base, "--port", str(page))
        wait("the add-on has the map", lambda: call(status)["map"])
        feeding.set()

        def followed():
            """The status page at every moment of it: valid JSON, whatever the car does."""
            cars = call(status)["cars"]
            return cars and cars[0]["locked"] and cars[0]["lane_known"] and cars[0]
        car = wait("the car is found and its lane known", followed, 15.0)
        assert car["slot"] == 0 and car["inputs"]["imu"] and call(status)["nodes"][0]["sheet"]

        def shown():
            pos = call(f"{base}/api/state")["positions"]
            return pos and pos["source"] == "imu" and not pos["stale"] and [c for c in pos["cars"] if c["conf"] >= 0.3]
        a = wait("the car's place reaches RaceLab", shown)[0]
        time.sleep(0.5)
        b = wait("... and goes on", shown)[0]
        assert a["slot"] == 0 and 0.0 <= a["s"] < 1.0 and a["s"] != b["s"] and max(a["v"], b["v"]) > 0.3
        assert call(status)["ear"] == {"file": "home.npz", "cars": ["smoke"]} and call(status)["cars"][0]["inputs"]["ear"] is None
        call(f"{base}/api/drivers.update", {"drivers": [{"slot": 0, "car": "Smoke"}]})
        heard = wait("its network says where it is", lambda: call(status)["cars"][0]["inputs"]["ear"])
        assert heard["lane"] == 1 and heard["near"] > 0.99
        wait("... and that is what RaceLab is told", lambda: [c for c in call(f"{base}/api/state")["positions"]["cars"]
                                                              if abs(c["s"] - 9.5 / BINS) < 0.01 and c.get("lane") == 1])
        for name in ("imu", "racelab"):
            assert procs[name].poll() is None, f"{name} stopped by itself:\n{logs[name].read_text()[-2000:]}"
            procs[name].send_signal(signal.SIGTERM)
            assert procs[name].wait(8) == 0, f"{name}:\n{logs[name].read_text()[-2000:]}"
    finally:
        for proc in procs.values():
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        stop.set()
        for th in threads:
            th.join(2)
        os.close(port)
        os.close(hub_side)
    for name, path in logs.items():
        text = path.read_text()
        assert "Traceback" not in text and "ERROR" not in text, f"{name}:\n{text[-3000:]}"
