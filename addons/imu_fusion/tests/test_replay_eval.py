"""The offline harness (tools/replay_eval.py) on a recording made from the synthetic world: its truth (crossings at
their own time, gyro heading aligned on the map) and its figures."""

import json
import sys
from pathlib import Path

import numpy as np
import pytest

from imu_fusion.hub import Hub

from .synth import World, run
from .test_estimator import hub_for

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import replay_eval as R  # noqa: E402

pytestmark = pytest.mark.filterwarnings("ignore")


class Recorder(Hub):
    """A hub that also keeps what it is fed, as a recorder next to RaceLab would write it."""

    def __init__(self, hub: Hub) -> None:
        super().__init__(hub.p)
        self.radio, self.events = [], []

    def ingest(self, raw) -> None:
        self.radio.append(f"{1e9 + raw.rx:.4f} [{raw.rx:.4f}, 'I,{raw.node},{raw.seq},{raw.t_us},{','.join(map(str, raw.a + raw.g))}']")
        super().ingest(raw)

    def crossing(self, slot, sector, t, cu_ts=None) -> None:
        # as the CU would report it: its own clock (ms, started 50 s before ours), heard fix_delay_s after the fact
        self.events.append({"t": t, "name": "crossing", "data": {"slot": slot, "sector": sector, "cu_ts": round((t - self.p.fix_delay_s + 50.0) * 1000)}})
        super().crossing(slot, sector, t, cu_ts)


def test_two_clocks_that_drift_apart_still_give_the_crossings_their_own_time():
    rng = np.random.default_rng(1)
    dev = np.sort(rng.uniform(0, 3600, 400))  # an hour of crossings on a clock 90 ppm off the computer's: 0.32 s in the end
    true = 1000 + dev * (1 + 9e-5)
    arrival = true + 0.02 + rng.exponential(0.08, len(dev))
    err = dev + R._clock_offset(arrival, arrival - dev)(arrival) - 0.02 - true
    assert np.abs(err).max() < 0.03


def test_a_recording_is_replayed_and_scored_against_the_crossings_and_the_gyro_heading(tmp_path):
    world = World()
    rec_hub = Recorder(hub_for(world))
    assert rec_hub.set_map(world.meta) is None
    run(rec_hub, world, T=40.0, imu=lambda t: not 20.0 < t <= 23.0)  # 3 s without samples in the middle
    base = str(tmp_path / "synth")
    Path(base + "-radio.txt").write_text("\n".join(rec_hub.radio) + "\n")
    events = [{"t": 0.0, "name": "track", "data": {"geometry": world.meta}}] + rec_hub.events
    Path(base + "-events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n")

    rec = R.load(base, str(tmp_path / "cache"))
    assert R.load(base, str(tmp_path / "cache"))["ev"] == rec["ev"]  # the cache gives the same
    assert rec["track"] and sum(1 for e in rec["ev"] if e[2] == "cross") == len(rec_hub.events)
    params = {"fix_jitter_s": 0.003, "fix_sigma_m": 0.02}
    level = {"node": 1, "signs": [1] * 6, "up": [0.0, 0.0, 1.0]}  # it never stands: its sheet says how its chip sits
    sc = R.evaluate([rec], None, params, sheets={"car": {"schema": 1, "sensor": level}})
    tru = next(iter(rec["_truth"].values()))[0]
    kinds = [k for _, k in tru["cross"]]
    assert kinds.count("good") >= 8 and "odd" in kinds  # the lap with the hole is not a trusted one
    # the truth's own check: the crossings are where the simulated car crossed, the aligned heading puts it in the curves
    assert len(tru["curve_t"]) > 100
    d = R.summary(sc)[0]
    print(R.table(R.summary(sc)))
    assert d["good_n"] >= 8 and d["good_med"] < 0.15 and d["good_curve_med"] < 0.15
    assert 0.0 < R.objective(sc) < 0.5
    assert np.isfinite(d["cost"]) and d["ghost_s"] < 1.0


def test_the_signals_of_a_recording_are_read_back_and_change_nothing_else(tmp_path):
    imu = [f"1.0 [{5 + i / 100}, 'I,1,{i},{i * 10000},1,2,3,4,5,6']" for i in range(50)]
    more = ["1.0 [5.0, 'R,0,1,7,-71']", "1.0 [5.0, 'R,1,1,7,-64,11']", "1.0 [5.1, 'N,1,50,510000']", "1.0 [5.2, 'V,0,1,99,41.5,12']",
            "1.0 [5.2, 'V,1,1,99,41.5,12']", "1.0 [5.3, 'V,0,1,1099,nan,13']", f"1.0 [5.4, 'P,1,1,7,-64,11,{'ff' * 128}']",
            "1.0 [5.5, 'P,1,1,7,-64,11,ff']", "1.0 [5.5, 'R,1,1']", "1.0 [5.5, 'R,"]  # the last three: cut
    (tmp_path / "a-radio.txt").write_text("\n".join(imu) + "\n")
    (tmp_path / "b-radio.txt").write_text("\n".join(imu + more) + "\n")
    for x in "ab":
        (tmp_path / f"{x}-events.jsonl").write_text("")
    assert R.load(str(tmp_path / "a"))["ev"] == R.load(str(tmp_path / "b"))["ev"] and R.signals(str(tmp_path / "a")) == {}
    d = R.signals(str(tmp_path / "b"))[1]
    assert d["dbm"].tolist() == [[5.0, 0, 7, -71], [5.0, 1, 7, -64]] and d["mute"].tolist() == [[5.1, 50]]
    assert d["vitals"][0].tolist() == [5.2, 41.5, 12] and len(d["vitals"]) == 2 and np.isnan(d["vitals"][1, 1])
    assert d["channel"].shape == (1, 133) and d["channel"][0, :6].tolist() == [5.4, 1, 7, -64, 11, -1]
