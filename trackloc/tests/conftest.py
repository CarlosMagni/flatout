"""Shared fixtures. Tests that need OpenCV / numpy use `pytest.importorskip` in their own module;
this file imports nothing heavy (the tracker and drive tests run on a bare Python)."""

from __future__ import annotations

import asyncio
import fcntl
import os
import pickle
import threading

import pytest

# One thread per process: under `-n auto` every worker runs its own OpenCV / BLAS pool, and the spinning
# pools of ~10 workers cost more CPU than the work itself (set before numpy is imported).
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")
try:
    import cv2

    cv2.setNumThreads(1)
except ImportError:  # the tracker and drive tests run on a bare Python
    pass


@pytest.fixture(scope="session")
def shared(tmp_path_factory):
    """`shared(name, build)`: build an expensive deterministic object ONCE for the whole run, whichever xdist
    worker asks first (file lock + pickle in the run's base temp dir); the others load it."""
    root = tmp_path_factory.getbasetemp()
    if os.environ.get("PYTEST_XDIST_WORKER"):
        root = root.parent

    def get(name, build):
        path = root / f"shared-{name}.pkl"
        with open(root / f"shared-{name}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not path.exists():
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(pickle.dumps(build()))
                tmp.replace(path)
            return pickle.loads(path.read_bytes())

    return get


@pytest.fixture(scope="session")
def small_model(shared):
    """The map of the 640x360 noisy discovery lap that identify / recorder / serve / link tests all need."""
    from trackloc import bench
    from trackloc.synth import CameraSpec

    return shared("small_model", lambda: bench.map_from(bench.discovery(CameraSpec(width=640, height=360), noise=1.0)))


@pytest.fixture(scope="session")
def default_model(shared):
    """The map of the default (800x450) discovery lap used by the synthetic-pipeline tests."""
    from trackloc import bench

    return shared("default_model", lambda: bench.map_from(bench.discovery()))


class RaceLabThread:
    """A real RaceLab app + API server in a background thread (its own asyncio loop)."""

    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self.ready = threading.Event()
        self.url = ""
        self.app = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True)

    async def _main(self) -> None:
        from aiohttp import web

        from racelab.api.server import create_web_app
        from racelab.app import RaceLabApp

        self.loop, self._stop = asyncio.get_running_loop(), asyncio.Event()
        self.app = RaceLabApp(self.cfg)
        runner = web.AppRunner(create_web_app(self.app))
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"ws://127.0.0.1:{runner.addresses[0][1]}/ws"
        await self.app.start()
        self.ready.set()
        await self._stop.wait()
        await self.app.stop()
        await runner.cleanup()

    def start(self) -> RaceLabThread:
        self._thread.start()
        assert self.ready.wait(15), "RaceLab did not start"
        return self

    def stop(self) -> None:
        assert self.loop is not None and self._stop is not None
        self.loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(15)

    def call(self, fn):
        """Run `fn()` in the app's loop and return its result (inspect the app safely)."""

        async def wrapper():
            return fn()

        return asyncio.run_coroutine_threadsafe(wrapper(), self.loop).result(5)


@pytest.fixture
def racelab_factory(tmp_path):
    started: list[RaceLabThread] = []

    def make(transport: str = "none", **sim) -> RaceLabThread:
        from racelab.config import Config

        cfg = Config()
        cfg.app.data_dir = str(tmp_path / f"data{len(started)}")
        cfg.connection.transport = transport
        cfg.sim.latency_ms = cfg.sim.jitter_ms = 0
        cfg.sim.humans = []
        cfg.sim.seed = 1
        cfg.safety.deadman_ms = 600
        for k, v in sim.items():
            setattr(cfg.sim, k, v)
        server = RaceLabThread(cfg).start()
        started.append(server)
        return server

    yield make
    for s in started:
        s.stop()
