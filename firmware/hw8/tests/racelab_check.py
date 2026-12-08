"""Frames printed by `test_app frames`, parsed by RaceLab's own parser (racelab/cu/unit.py)."""
import pathlib
import subprocess
import sys

top = pathlib.Path(__file__).resolve().parents[3]          # flatout/
sys.path[:0] = [str(top / "racelab" / "src"), str(top / "carreralib" / "src")]
from carreralib import protocol  # noqa: E402
from racelab.cu.unit import parse_message  # noqa: E402

version, status, countdown, timer = (
    line.encode().rstrip(b"$") for line in subprocess.run(
        [sys.argv[1], "frames"], capture_output=True, text=True, check=True).stdout.split())
assert protocol.unpack("x4sC", version)[0] == b"8400", version
s = parse_message(status)
assert s is not None and s.fuel == (0,) * 8 and s.start == 0 and s.mode == 0 and s.display == 8, s
c = parse_message(countdown)
assert c is not None and c.start == 2, c
t = parse_message(timer)
assert t is not None and (t.address, t.timestamp, t.sector) == (2, 226287, 1), t
print("RaceLab parses version, status (19 bytes), countdown phase 2 and the timer event")
