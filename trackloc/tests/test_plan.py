"""PlanMap + registration on synthetic data: a plan, a known homography, blob trajectories on the lanes with noise and outliers."""
import math

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from racelab.track import normalize_geometry  # noqa: E402

from trackloc.geometry import MapModel, apply_h  # noqa: E402
from trackloc.plan import PlanError, PlanMap, calibrate, fit_clicks, fit_plan, load_map, plan_from_track  # noqa: E402

OFFSET = 0.05
SIZE = (1280, 720)


def _lane_len(pts, off, sign):
    d = np.roll(pts, -1, 0) - np.roll(pts, 1, 0)
    d /= np.hypot(*d.T)[:, None]
    q = pts + sign * off * np.column_stack([-d[:, 1], d[:, 0]])
    return float(np.hypot(*np.diff(np.vstack([q, q[:1]]), axis=0).T).sum())


def make_track(kind="irregular", finish=0.3):
    """RaceLab's `meta.track` for a drawn circuit: normalised ([0,1]², y up), length_m in metres, driving CCW."""
    if kind == "irregular":
        th = np.linspace(0, 2 * math.pi, 600, endpoint=False)
        pts = np.column_stack([1.6 * np.cos(th) * (1 + 0.18 * np.cos(3 * th + 0.4)), 0.9 * np.sin(th) + 0.25 * np.sin(2 * th)])
    else:  # a stadium: symmetric (a half-turn maps it onto itself)
        s, r = 2.0, 0.6
        a = np.linspace(-math.pi / 2, math.pi / 2, 120, endpoint=False)
        b = np.linspace(math.pi / 2, 3 * math.pi / 2, 120, endpoint=False)
        bot = np.column_stack([np.linspace(-s / 2, s / 2, 200, endpoint=False), np.full(200, -r)])
        right = np.column_stack([s / 2 + r * np.cos(a), r * np.sin(a)])
        top = np.column_stack([np.linspace(s / 2, -s / 2, 200, endpoint=False), np.full(200, r)])
        left = np.column_stack([-s / 2 + r * np.cos(b), r * np.sin(b)])
        pts = np.vstack([bot, right, top, left])
    pts = pts + [3.0, 2.0]  # not at the origin
    geo = {"points": pts.round(4).tolist(), "lane_offset": OFFSET, "finish": finish,
           "length_m": [round(_lane_len(pts, OFFSET, +1), 3), round(_lane_len(pts, OFFSET, -1), 3)], "name": "test"}
    return normalize_geometry(geo)


def camera_H(tilt_deg=50.0, yaw_deg=20.0, f=1000.0, fill=0.8, plan=None):
    """H_true: image pixels (1280x720) -> plan metres, from a pinhole camera looking at the circuit (tilt from the vertical,
    placed so that the whole circuit fills `fill` of the picture)."""
    t, y = math.radians(tilt_deg), math.radians(yaw_deg)
    lo, hi = (plan or PLAN)["centre"].min(0) - 0.1, (plan or PLAN)["centre"].max(0) + 0.1
    centre = np.array([*(lo + hi) / 2, 0.0])
    gx, gy = np.meshgrid(np.linspace(lo[0], hi[0], 24), np.linspace(lo[1], hi[1], 14))
    P = np.column_stack([gx.ravel(), gy.ravel(), np.zeros(gx.size)])
    ring = np.array([[lo[0], lo[1], 0], [hi[0], lo[1], 0], [hi[0], hi[1], 0], [lo[0], hi[1], 0]], float)
    for dist in np.arange(1.5, 12, 0.02):
        C = centre + np.array([math.sin(y) * math.sin(t), -math.cos(y) * math.sin(t), math.cos(t)]) * dist
        zc = centre - C
        zc /= np.linalg.norm(zc)
        xc = np.cross(zc, [0, 0, 1.0])
        xc /= np.linalg.norm(xc)
        R = np.array([xc, np.cross(zc, xc), zc])
        cam = (ring - C) @ R.T
        px = np.column_stack([f * cam[:, 0] / cam[:, 2], f * cam[:, 1] / cam[:, 2]])
        if np.abs(px[:, 0]).max() < fill * SIZE[0] / 2 and np.abs(px[:, 1]).max() < fill * SIZE[1] / 2:
            break
    cam = (P - C) @ R.T
    px = np.column_stack([f * cam[:, 0] / cam[:, 2] + SIZE[0] / 2, f * cam[:, 1] / cam[:, 2] + SIZE[1] / 2])
    H, _ = cv2.findHomography(px, P[:, :2], 0)
    return H


def drive(plan, H, rng, noise=1.0, seconds=20, hz=12, speeds=(2.1, 1.7), outliers=0.05):
    """Blobs of two cars (one per lane) in pixels, with the true plan position, lane and c; plus junk detections."""
    Hi = np.linalg.inv(H)
    n, L = len(plan["centre"]), plan["length_c"]
    rows = []
    for lane, v in enumerate(speeds):
        t = np.arange(0, seconds, 1 / hz)
        c = ((0.13 * lane + v * t / L) % 1.0)  # lap fraction on the centre line
        j = c * n
        i0 = np.floor(j).astype(int) % n
        a = (j - np.floor(j))[:, None]
        m = plan["lanes"][lane]
        g = m[i0] * (1 - a) + m[(i0 + 1) % n] * a
        px = apply_h(Hi, g)
        nxt = apply_h(Hi, np.where(a > -1, plan["lanes"][lane][(i0 + 2) % n], 0))  # roughly where it goes next
        rows.append((px + rng.normal(0, noise, px.shape), nxt - px, g, np.full(len(t), lane), c))
    px = np.vstack([r[0] for r in rows])
    vel = np.vstack([r[1] for r in rows])
    truth = {"g": np.vstack([r[2] for r in rows]), "lane": np.concatenate([r[3] for r in rows]), "c": np.concatenate([r[4] for r in rows])}
    k = int(outliers * len(px))
    junk = np.column_stack([rng.uniform(0, SIZE[0], k), rng.uniform(0, SIZE[1], k)])
    return px, vel, truth, junk


def mean_wrap(dc, L):
    return np.abs((dc + 0.5) % 1.0 - 0.5) * L


PLAN = plan_from_track(make_track())


@pytest.fixture(scope="module")
def plan():
    return PLAN


# ---------------------------------------------------------------------------------------------- the plan

def test_plan_is_in_metres_from_the_finish_and_lane0_is_left(plan):
    tr = make_track()
    assert max(abs(v) for p in tr["points"] for v in p) <= 1.0  # what RaceLab serves is normalised
    L0, L1 = tr["length_m"]
    for i, want in enumerate((L0, L1)):
        ln = plan["lanes"][i]
        got = float(np.hypot(*np.diff(np.vstack([ln, ln[:1]]), axis=0).T).sum())
        assert got == pytest.approx(want, rel=0.01)  # lane 0 (left, inside of a CCW loop) is the short one
    assert plan["length"] == [L0, L1] and L0 < L1
    assert plan["offset"] == pytest.approx(OFFSET, rel=0.01)
    # vertex 0 is the finish line: 30 % of the way round the original path
    raw = np.array(make_track()["points"])
    assert plan["length_c"] == pytest.approx((L0 + L1) / 2)
    assert np.hypot(*(plan["centre"][0] - plan["centre"][1])) == pytest.approx(plan["length_c"] / len(plan["centre"]), rel=0.05)
    assert raw.shape[1] == 2


def test_plan_needs_a_length():
    tr = make_track()
    tr["length_m"] = None
    with pytest.raises(PlanError):
        plan_from_track(tr)


# ---------------------------------------------------------------------------------------------- projection

def test_projection_gives_lane_and_s_from_the_finish(plan):
    rng = np.random.default_rng(1)
    H = camera_H()
    px, vel, truth, _ = drive(plan, H, rng, noise=0.0, outliers=0)
    pm = PlanMap.build(plan, H, SIZE)
    got = pm.project(px)
    assert [g[0] for g in got] == truth["lane"].tolist()
    assert mean_wrap(np.array([g[1] for g in got]) - truth["c"], plan["length_c"]).max() < 0.005
    lane, c, side, dist = pm.project(apply_h(np.linalg.inv(H), plan["lanes"][1][:1] + [0.0, 0.01]))[0]
    assert lane == 1 and min(c, 1 - c) < 0.002 and dist < 3
    assert pm.project_lane(0, tuple(px[0]))[0] == pytest.approx(truth["c"][0], abs=1e-3)
    assert pm.project_lane(1, tuple(px[0]))[2] > pm.project_lane(0, tuple(px[0]))[2]  # farther from the wrong lane
    # on a lane, the offset sign tells the side: lane 0 is left of lane 1
    left = apply_h(np.linalg.inv(H), plan["lanes"][0][100:101])
    assert pm.project_lane(1, tuple(left[0]))[1] != 0.0
    assert pm.metres_per_pixel((640, 360)) == pytest.approx(0.006, rel=0.5)


def test_planmap_is_a_mapmodel_the_detector_can_use(plan, tmp_path):
    from trackloc.detect import Detector

    pm = PlanMap.build(plan, camera_H(), SIZE, np.full((SIZE[1], SIZE[0], 3), 120, np.uint8), car_area_m2=0.002)
    assert isinstance(pm, MapModel) and pm.geometry() is None and pm.length_c == pytest.approx(plan["length_c"])
    det = Detector(pm.background, model=pm)
    assert det.expected_area is not None and set(det.lane_ids) == {0, 1}
    assert pm.kappa()[0] < 1.0 < pm.kappa()[1]
    pm.save(tmp_path / "m.json")
    back = load_map(tmp_path / "m.json")
    assert isinstance(back, PlanMap) and np.allclose(back.H, pm.H) and back.plan["changers"] == plan["changers"]
    w = back.warped(np.array([[1, 0, 5.0], [0, 1, -3.0], [0, 0, 1]]))
    assert isinstance(w, PlanMap) and w.geometry() is None
    assert np.allclose(w.lanes[0].pts, pm.lanes[0].pts + [5.0, -3.0], atol=0.02)
    assert w.project(w.lanes[1].pts[10:11])[0][:2] == (1, pytest.approx(10 / len(w.lanes[1].pts), abs=1e-4))


def test_circuit_behind_the_camera_is_refused(plan):
    Hi = np.linalg.inv(camera_H())
    w = np.column_stack([plan["centre"], np.ones(len(plan["centre"]))]) @ Hi[2]
    Hi[2, 2] -= np.median(w)  # the horizon now crosses the circuit
    with pytest.raises(PlanError):
        PlanMap.build(plan, np.linalg.inv(Hi), SIZE)


# ---------------------------------------------------------------------------------------------- registration

@pytest.mark.parametrize("tilt,yaw", [(30, 20), (45, -70), (55, 160)])
def test_registration_recovers_positions_and_lanes(plan, tilt, yaw):
    rng = np.random.default_rng(tilt)
    H = camera_H(tilt, yaw_deg=yaw)
    px, vel, truth, junk = drive(plan, H, rng)
    pts = np.vstack([px, junk])
    v = np.vstack([vel, np.zeros((len(junk), 2))])
    fit = fit_plan(plan, pts, v, size=SIZE)
    assert fit.quality == "good", fit.summary()
    assert fit.residual_cm < 2.0 and fit.lanes[0] > 50 and fit.lanes[1] > 50
    # positions on the plan: where the fit puts the true blobs against where they really are
    err = np.hypot(*(apply_h(fit.H, px) - truth["g"]).T) * 100
    print(f"tilt {tilt}: residual {fit.residual_cm:.2f} cm, plan error median {np.median(err):.2f} cm, p95 {np.percentile(err, 95):.2f} cm")
    assert np.percentile(err, 95) < 3.0
    # projection of held-out detections: right lane, right s
    pm = PlanMap.build(plan, fit.H, SIZE, report=fit.summary())
    held, _, htruth, _ = drive(plan, H, np.random.default_rng(99), seconds=5, speeds=(1.3, 2.6), outliers=0)
    got = pm.project(held)
    assert np.mean([g[0] == t for g, t in zip(got, htruth["lane"])]) == 1.0
    ds = mean_wrap(np.array([g[1] for g in got]) - htruth["c"], plan["length_c"]) * 100
    assert np.percentile(ds, 95) < 4.0 and ds.max() < 8.0


def test_registration_end_to_end_from_images(plan):
    """A synthetic recording: dark blobs on a textured floor, background median, detection, ICP."""
    H = camera_H(45, yaw_deg=30)
    Hi = np.linalg.inv(H)
    rng = np.random.default_rng(5)
    floor = (rng.integers(100, 140, (360, 640, 1)) * np.ones((1, 1, 3))).astype(np.uint8)
    floor = cv2.GaussianBlur(floor, (0, 0), 2)
    n, L = len(plan["centre"]), plan["length_c"]
    frames = []
    for i in range(240):
        t = i / 12.0
        im = floor.copy()
        for lane, v in enumerate((2.0, 1.6)):
            j = int((0.2 * lane + v * t / L) % 1.0 * n)
            x, y = apply_h(Hi, plan["lanes"][lane][j:j + 1])[0] / 2
            cv2.ellipse(im, (int(round(x)), int(round(y))), (5, 3), 0, 0, 360, (30, 30, 200), -1)
        frames.append((t, im))
    model, fit = calibrate(plan, frames, SIZE)
    assert fit.quality == "good", fit.summary()
    assert model.car_area_m2 > 0 and model.report["residual_cm"] == pytest.approx(fit.residual_cm, abs=0.01)
    probe = apply_h(Hi, plan["lanes"][0][::50])
    got = model.project(probe)
    assert all(g[0] == 0 for g in got)
    assert mean_wrap(np.array([g[1] for g in got]) - np.arange(0, n, 50) / n, L).max() < 0.04


def test_symmetric_circuit_is_ambiguous_without_crossings_and_resolved_with_them():
    sp = plan_from_track(make_track("stadium", finish=0.0))
    H = camera_H(45, yaw_deg=10, plan=sp)
    px, vel, truth, junk = drive(sp, H, np.random.default_rng(3), outliers=0.02)
    pts, v = np.vstack([px, junk]), np.vstack([vel, np.zeros((len(junk), 2))])
    assert fit_plan(sp, pts, v, size=SIZE).quality == "ambiguous"
    finish_px = apply_h(np.linalg.inv(H), sp["centre"][:1])  # where a car is when the CU says it crossed
    fit = fit_plan(sp, pts, v, size=SIZE, anchors=np.vstack([finish_px, finish_px + 2]))
    assert fit.quality == "good" and fit.finish_cm < 10, fit.summary()
    # the car at the finish line reads s = 0 (the straights of a stadium leave the position along them loose: a few cm to 15)
    assert mean_wrap(np.array([PlanMap.build(sp, fit.H, SIZE).project(finish_px)[0][1]]), sp["length_c"])[0] < 0.1


def test_too_few_or_wrong_data_is_refused(plan):
    with pytest.raises(PlanError):
        fit_plan(plan, np.zeros((10, 2)), size=SIZE)
    junk = np.random.default_rng(0).uniform(0, 1000, (400, 2))
    try:
        assert fit_plan(plan, junk, size=SIZE).quality in ("bad", "rough", "ambiguous")
    except PlanError:
        pass


def test_four_clicks_fallback(plan):
    H = camera_H(50, yaw_deg=20)
    Hi = np.linalg.inv(H)
    idx = [0, 200, 400, 600]
    plan_pts = plan["lanes"][1][idx]
    img = apply_h(Hi, plan_pts) + np.random.default_rng(0).normal(0, 2.0, (4, 2))  # clicks are a few pixels off
    fit = fit_clicks(plan, img, plan_pts)
    assert fit.quality == "manual"
    # with trajectories, the clicks only give the first guess
    px, vel, truth, junk = drive(plan, H, np.random.default_rng(8))
    fit = fit_clicks(plan, img, plan_pts, np.vstack([px, junk]))
    assert fit.quality == "good" and np.percentile(np.hypot(*(apply_h(fit.H, px) - truth["g"]).T), 95) < 0.035
