"""Byte-layout check of the firmware against SPEC.md and the add-on's own parser.
Run: .venv/bin/python addons/imu_fusion/firmware/check_packet.py"""
import re
import struct
from pathlib import Path

from imu_fusion.sources import decode_ble, parse_health, parse_serial_line

HERE = Path(__file__).parent


def pack(node, seq, t_us, a, g):
    """What node/src/main.cpp sends (packed little-endian struct)."""
    return struct.pack("<BBHI3h3h", 0xA5, node, seq, t_us, *a, *g)


def receiver_line(p):
    """What receiver/src/main.cpp prints for one packet, from the raw bytes."""
    _, node, seq, t_us, *v = struct.unpack("<BBHI3h3h", p)
    return "I,%u,%u,%u,%d,%d,%d,%d,%d,%d" % (node, seq, t_us, *v)


a, g = (-8192, 0, 32767), (-32768, 655, 1)
p = pack(8, 65535, 0xFFFFFFFF, a, g)
assert len(p) == 20 and p[:2] == b"\xa5\x08" and p[2:4] == b"\xff\xff"
assert pack(1, 0x0102, 0x03040506, (0,) * 3, (0,) * 3)[:8] == bytes([0xA5, 1, 2, 1, 6, 5, 4, 3])  # little-endian
s = decode_ble(p)
assert (s.node, s.seq, s.t_us, s.a, s.g) == (8, 65535, 0xFFFFFFFF, a, g)
s2 = parse_serial_line(receiver_line(p))
assert (s2.node, s2.seq, s2.t_us, s2.a, s2.g) == (s.node, s.seq, s.t_us, s.a, s.g)
assert parse_health("H,123456,800,3") == {"t_us": 123456, "packets_s": 800, "lost_s": 3}
assert parse_serial_line("#racelab-imu receiver, channel 1") is None

# The firmware sources must still contain what this check assumes.
rx = (HERE / "receiver/src/main.cpp").read_text()
nd = (HERE / "node/src/main.cpp").read_text()
assert '"I,%u,%u,%lu,%d,%d,%d,%d,%d,%d\\n"' in rx and '"H,%lu,%lu,%lu\\n"' in rx
for src in (rx, nd):
    assert re.search(r"uint8_t magic;\s*uint8_t node;\s*uint16_t seq;\s*uint32_t t_us;\s*int16_t a\[3\];\s*int16_t g\[3\];", src)
    assert "0xA5" in src and "sizeof(Packet) == 20" in src
print("ok: packet layout and receiver lines match SPEC and imu_fusion.sources")
