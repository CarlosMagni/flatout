"""Session trace (race/trace.py): the files a session leaves next to its JSON, in replay_eval's formats."""

from __future__ import annotations

import gzip
import json
import time
import zlib

from racelab.race.trace import SessionTrace

from .test_api import make_config, op, run, started, stopped, wait_until


def read(path):
    return gzip.open(path, "rt").read().splitlines()


def test_files_and_line_formats(tmp_path):
    tr = SessionTrace(tmp_path)
    tr.begin("s1")
    tr.radio([(100.5, "I,3,1,2,3,4,5,6,7,8"), (100.6, "H,1")])
    tr.event("crossing", {"slot": 2, "cu_ts": 5}, 12.0)
    snap = {"cars": [{"slot": 2}], "session": {"state": "running"}, "bots": [], "link": {"state": "connected"}, "radio": {"d": 1}}
    assert tr.state_due(1000.0)
    tr.state(snap, 1000.0)
    assert not tr.state_due(1000.01)
    tr.state(snap, 1000.1)
    tr.end()
    radio, ev, st = (read(tmp_path / f"s1-{k}.gz") for k in ("radio.txt", "events.jsonl", "state.jsonl"))
    wall, rest = radio[0].split(" ", 1)
    assert float(wall) > 0 and rest == "[100.5, 'I,3,1,2,3,4,5,6,7,8']" and len(radio) == 2
    e = json.loads(ev[0])
    assert e["name"] == "crossing" and e["t"] == 12.0 and e["data"]["cu_ts"] == 5 and "wall" in e and "mono" in e
    assert len(st) == 2 and st[0].index('"mono": ') < st[0].index('"bots": [') and json.loads(st[0])["radio"] == {"d": 1}
    assert "radio" not in json.loads(st[1])  # the devices once a second
    tr.radio([(1, "x")])  # not recording: ignored
    assert not tr.active


def test_cap_keeps_events_only(tmp_path):
    tr = SessionTrace(tmp_path, max_bytes=1, flush_s=0.05)
    tr.begin("s2")
    tr.radio([(1.0, "I,1")])
    tr.event("a", {}, 1.0)
    time.sleep(0.3)  # the writer flushes, sees the cap
    tr.radio([(2.0, "I,2")])
    tr.event("b", {}, 2.0)
    tr.end()
    assert len(read(tmp_path / "s2-radio.txt.gz")) == 1 and len(read(tmp_path / "s2-events.jsonl.gz")) == 2


def test_truncated_file_is_readable_up_to_the_last_flush(tmp_path):
    tr = SessionTrace(tmp_path, flush_s=0.05)
    tr.begin("s3")
    tr.event("a", {}, 1.0)
    time.sleep(0.3)
    data = (tmp_path / "s3-events.jsonl.gz").read_bytes()  # the process "dies" here: no end()
    assert b'"name": "a"' in zlib.decompressobj(31).decompress(data)
    tr.end()


def test_a_sim_session_records_and_can_be_turned_off(tmp_path):
    async def main(on):
        cfg = make_config(tmp_path / str(on))
        cfg.sim.humans, cfg.sim.time_scale = [1], 6
        cfg.record_telemetry = on
        app, client = await started(cfg)
        try:
            await op(client, "race.setup", settings={"type": "practice"})
            await op(client, "race.start")
            assert await wait_until(lambda: app.engine.state == "running", 10)
            await wait_until(lambda: False, 1.5)
            assert bool(app._radio_listeners) == on  # the trace listens to the hub for the session
            for fn in list(app._radio_listeners):
                fn({"data": {"lines": [(1.0, "I,3,1,2,3,4,5,6,7,8")]}})
            sid = app.engine.snapshot()["session"]["id"]
            await op(client, "race.stop")
        finally:
            await stopped(app, client)
        return tmp_path / str(on) / "sessions", sid

    d, sid = run(main(True))
    ev = [json.loads(x) for x in read(d / f"{sid}-events.jsonl.gz")]
    st = [json.loads(x) for x in read(d / f"{sid}-state.jsonl.gz")]
    assert {"session", "crossing"} <= {e["name"] for e in ev} and len(st) >= 5
    assert st[-1]["session"]["id"] == sid and st[-1]["cars"] and "positions" in st[-1] and st[-1]["link"]["state"] == "connected"
    assert read(d / f"{sid}-radio.txt.gz")[0].endswith("[1.0, 'I,3,1,2,3,4,5,6,7,8']")
    d, sid = run(main(False))
    assert (d / f"{sid}.json").is_file() and not list(d.glob("*.gz"))


def test_outside_sessions_a_free_trace_records_and_a_session_takes_over(tmp_path):
    """Charles 2026-12-21: people playing between sessions were not recorded. From launch, a `free-<time>` trace
    runs; a session's own trace replaces it, and a new free one starts when the session ends."""
    from racelab.race.trace import SessionTrace
    t = SessionTrace(tmp_path)
    t.begin("free-20261221-130000")
    t.event("crossing", {"slot": 3}, 1.0)
    t.begin("20261221-130100-practice")  # the session takes over: the free trace is closed first
    t.event("lap", {"slot": 3}, 2.0)
    t.end()
    names = sorted(p.name for p in tmp_path.iterdir())
    assert any(n.startswith("free-20261221-130000-events") for n in names)
    assert any(n.startswith("20261221-130100-practice-events") for n in names)
