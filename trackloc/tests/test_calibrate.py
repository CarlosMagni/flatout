"""The page's "fit the camera to the circuit" action, against a synthetic camera and a fake RaceLab that serves the drawn layout."""
from __future__ import annotations

import threading

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")
pytest.importorskip("aiohttp")

from test_plan import PLAN, SIZE, camera_H, make_track, mean_wrap  # noqa: E402
from test_serve import FakeSource, make_serve, open_camera, run  # noqa: E402

from trackloc.geometry import apply_h  # noqa: E402
from trackloc.link_racelab import RaceLabLink  # noqa: E402
from trackloc.plan import PlanMap, load_map  # noqa: E402

H_TRUE = camera_H(45, yaw_deg=30)


class DrivingCamera(FakeSource):
    """Two cars, one per lane, on a textured floor; frame times run ahead of the wall clock (20 s in a second or two)."""

    def __init__(self) -> None:
        rng = np.random.default_rng(5)
        floor = (rng.integers(100, 140, (SIZE[1], SIZE[0], 1)) * np.ones((1, 1, 3))).astype(np.uint8)
        super().__init__(cv2.GaussianBlur(floor, (0, 0), 3))
        self.Hi = np.linalg.inv(H_TRUE)

    def render(self, t: float) -> np.ndarray:
        im, n, L = self.image.copy(), len(PLAN["centre"]), PLAN["length_c"]
        for lane, v in enumerate((2.0, 1.6)):
            j = int((0.2 * lane + v * t / L) % 1.0 * n)
            x, y = apply_h(self.Hi, PLAN["lanes"][lane][j:j + 1])[0]
            cv2.ellipse(im, (int(round(x)), int(round(y))), (10, 6), 0, 0, 360, (30, 30, 200), -1)
        return im

    def start(self, cb):
        def loop():
            i = 0
            while not self._stop.is_set():
                t = 100.0 + i / 12.0
                cb(t, t, self.render(i / 12.0))
                i += 1
                self._stop.wait(0.003)

        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()


class FakeDrawnLink:
    """The part of the RaceLab link `calibrate` uses: the drawn layout (what `meta.track` serves) and the events."""

    def __init__(self, track) -> None:
        self.track, self.closed, self.put = track, False, None

    def track_plan(self):
        return self.track

    def start_inputs(self, put):
        self.put = put

    def close(self):
        self.closed = True


def serve_with(tmp_path, track, camera=DrivingCamera):
    link = FakeDrawnLink(track)
    sv = make_serve(tmp_path, factory=lambda spec: camera(), connect=lambda args: link)
    return sv, link


def test_the_page_fits_the_camera_to_the_drawn_circuit(tmp_path):
    sv, link = serve_with(tmp_path, {**make_track(), "source": "layout"})

    async def body(client, post, until):
        await open_camera(post)
        code, _ = await post("/api/calibrate", {})
        assert code == 200
        await until(lambda: not sv.runner.busy, timeout=120)
        st = await (await client.get("/status")).json()
        assert st["error"] is None, st
        assert st["calib"]["quality"] == "good" and st["calib"]["residual_cm"] < 2 and min(st["calib"]["lanes"]) > 30
        assert st["map"]["lanes"][0]["length_m"] < st["map"]["lanes"][1]["length_m"]  # lane 0 is the inner lane of a left-hand circuit
        assert st["status"] == "idle" and sv.preview.model is not None  # the preview now draws the circuit on the picture
        return st

    st = run(sv, body)
    assert link.closed
    model = load_map(sv.map_path)  # what `run` will load
    assert isinstance(model, PlanMap) and model.geometry() is None
    n = len(PLAN["centre"])
    for lane in (0, 1):
        probe = apply_h(np.linalg.inv(H_TRUE), PLAN["lanes"][lane][::40])
        got = model.project(probe)
        assert all(g[0] == lane for g in got)
        assert mean_wrap(np.array([g[1] for g in got]) - np.arange(0, n, 40) / n, PLAN["length_c"]).max() < 0.04


def test_without_an_assembled_circuit_it_says_what_to_do_and_changes_nothing(tmp_path):
    sv, link = serve_with(tmp_path, None)

    async def body(client, post, until):
        await open_camera(post)
        assert (await post("/api/calibrate", {}))[0] == 200
        await until(lambda: not sv.runner.busy)
        st = await (await client.get("/status")).json()
        assert "track editor" in st["error"] and st["map"] is None and st["calib"] is None
        r = await client.get("/plan")
        assert r.status == 400 and "assembled" in (await r.json())["error"]

    run(sv, body)
    assert link.closed


def test_four_clicks_fallback_on_a_still_picture(tmp_path):
    """No car drives: the 4 clicked pairs are the registration."""
    sv, _ = serve_with(tmp_path, {**make_track(), "source": "layout"}, camera=lambda: FakeSource(np.full((SIZE[1], SIZE[0], 3), 90, np.uint8)))

    async def body(client, post, until):
        await open_camera(post)
        view = await (await client.get("/plan")).json()
        assert len(view["lanes"]) == 2 and len(view["lanes"][0]) > 100
        idx = [0, 200, 400, 600]
        plan_pts = PLAN["lanes"][1][idx]
        img = apply_h(np.linalg.inv(H_TRUE), plan_pts) / np.array(SIZE, float)
        bad = {"image": img[:3].tolist(), "plan": plan_pts[:3].tolist()}
        assert (await post("/api/calibrate", {"clicks": bad, "duration": 3}))[0] == 400
        assert (await post("/api/calibrate", {"clicks": {"image": (img + 5).tolist(), "plan": plan_pts.tolist()}}))[0] == 400
        assert (await post("/api/calibrate", {"clicks": {"image": img.tolist(), "plan": plan_pts.tolist()}, "duration": 3}))[0] == 200
        await until(lambda: not sv.runner.busy, timeout=60)
        st = await (await client.get("/status")).json()
        assert st["error"] is None and st["calib"]["quality"] == "manual", st

    run(sv, body)
    model = load_map(sv.map_path)
    probe = apply_h(np.linalg.inv(H_TRUE), PLAN["lanes"][0][::50])
    assert np.hypot(*(apply_h(model.H, probe) - PLAN["lanes"][0][::50]).T).max() < 0.01  # exact clicks, a few cm at worst on the picture


def test_the_link_reads_only_a_drawn_layout():
    link = RaceLabLink()

    class Client:
        def __init__(self, track):
            self.track = track

        def request(self, op, **kw):
            assert op == "meta"
            return {"track": self.track}

    link.client = Client({"points": [], "source": "layout"})
    assert link.track_plan() is not None
    for other in (None, {"points": [], "source": "camera"}, {"points": [], "source": "sim"}):
        link.client = Client(other)
        assert link.track_plan() is None  # a shape a connector declared (maybe our own) or the virtual CU's: not the drawing


def test_published_positions_carry_the_frame_time():
    from trackloc.pipeline import Pipeline

    pm = PlanMap.build(PLAN, H_TRUE, SIZE, np.full((SIZE[1], SIZE[0], 3), 120, np.uint8), car_area_m2=0.002)
    pipe = Pipeline(pm)
    pipe.on_input({"type": "crossing", "t": 50.0, "slot": 0, "cu_ts": 1000, "sector": 1})
    assert pipe._stamp([{"slot": 0, "s": 0.1}], 123.4567)[0] == {"slot": 0, "s": 0.1, "t": 123.4567, "cu_ts": int(round((123.4567 - pipe.clock.offset) * 1000)) % (1 << 32)}


def test_a_registered_plan_map_drives_the_pipeline_detections():
    """Detector zones, car size and projection of a `PlanMap` made by `calibrate`: each blob gets its lane and s."""
    from trackloc.pipeline import Pipeline
    from trackloc.plan import calibrate, plan_from_track

    cam = DrivingCamera()
    frames = [(100.0 + i / 12.0, cv2.resize(cam.render(i / 12.0), (640, 360), interpolation=cv2.INTER_AREA)) for i in range(240)]
    model, fit = calibrate(plan_from_track({**make_track(), "source": "layout"}), frames, SIZE)
    pipe = Pipeline(model)
    L, n = PLAN["length_c"], len(PLAN["centre"])
    err = []
    for k in range(10, 230, 5):  # the cars as the detector sees them in full frames
        t = k / 12.0
        truth = [((0.2 * lane + (2.0, 1.6)[lane] * t / L) % 1.0) * L for lane in (0, 1)]
        if min(abs(truth[0] - truth[1]), L - abs(truth[0] - truth[1])) < 0.6:
            continue  # side by side: one merged blob
        dets = pipe.detections(100.0 + t, cam.render(t))
        assert len(dets) == 2 and not any(d.off or d.occluder for d in dets)
        for d in dets:
            lane = d.lane
            err.append(min(abs(d.x - truth[lane]), L - abs(d.x - truth[lane])))
    assert len(err) > 60 and np.percentile(err, 95) < 0.05 and max(err) < 0.1
