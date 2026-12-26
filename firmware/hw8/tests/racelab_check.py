"""Frames printed by `test_app frames`, parsed by RaceLab's own parser (racelab/cu/unit.py)."""
import pathlib
import subprocess
import sys

top = pathlib.Path(__file__).resolve().parents[3]          # flatout/
sys.path[:0] = [str(top / "racelab" / "src"), str(top / "carreralib" / "src")]
from carreralib import protocol  # noqa: E402
from racelab.cu.unit import parse_message  # noqa: E402

version, status, countdown, timer, eight = (
    line.encode().rstrip(b"$") for line in subprocess.run(
        [sys.argv[1], "frames"], capture_output=True, text=True, check=True).stdout.split())
assert protocol.unpack("x4sC", version)[0] == b"8402", version
s = parse_message(status)
assert s is not None and s.fuel == (0,) * 8 and s.start == 0 and s.mode == 0 and s.display == 8, s
c = parse_message(countdown)
assert c is not None and c.start == 2, c
t = parse_message(timer)
assert t is not None and (t.address, t.timestamp, t.sector) == (2, 226287, 1), t
e = parse_message(eight)
assert e is not None and e.display == 9 and e.fuel == (0,) * 4 + (14,) * 4, e

# bytes 15-16 carry the track senses (k 0..5, any nibble): every such status still parses, the same,
# in RaceLab and in carreralib's own poll
from carreralib import ControlUnit  # noqa: E402
from carreralib.connection import Connection  # noqa: E402


class Reply(Connection):
    def __init__(self, frame):
        self.frame = frame

    def send(self, buf, offset=0, size=None):
        pass

    def recv(self, maxlength=None):
        return self.frame


for k in range(8):
    for n in range(16):
        f = status[:15] + bytes([0x30 + k, 0x30 + n])
        f += bytes([0x30 + (sum(f[1:]) & 15)])
        for m in (parse_message(f), ControlUnit(Reply(f)).poll()):
            assert m is not None and (m.fuel, m.start, m.mode, m.pit, m.display) == (
                s.fuel, s.start, s.mode, s.pit, s.display), (f, m)
print("RaceLab parses version, status (19 bytes, every sense nibble), countdown phase 2 and the timer event")
