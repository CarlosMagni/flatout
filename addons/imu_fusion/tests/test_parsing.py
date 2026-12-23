import asyncio
import math

import pytest

from imu_fusion.hub import G, Node
from imu_fusion.params import Params
from imu_fusion.sources import (RawSample, ReplaySource, decode_ble, encode_ble, parse_health, parse_serial_line,
                                STRUCT)


def test_serial_line():
    s = parse_serial_line("I,3,65535,4294967295,-8192,0,8192,-65,655,32767", 1.5)
    assert s == RawSample(3, 65535, 4294967295, (-8192, 0, 8192), (-65, 655, 32767), 1.5)
    assert parse_health("H,123456,100,2") == {"t_us": 123456, "packets_s": 100, "lost_s": 2}
    for junk in ("# boot", "H,1,2,3", "I,1,2,3", "I,1,2,3,4,5,6,7,8,x", "I,1,70000,5,0,0,0,0,0,0", "", "hello",
                 "N,3,65535,4294967295", "R,1,3,65535,-71", "V,1,3,4294967295,41.5,12", "P,1,3,65535,-71,11," + "0a" * 128):  # a car whose sensor is silent, a signal: never a sample
        assert parse_serial_line(junk) is None
    assert parse_health("I,1,2,3,4,5,6,7,8,9") is None and parse_health("H,1,2") is None


def test_ble_struct_is_20_bytes_little_endian():
    assert STRUCT.size == 20
    s = RawSample(2, 513, 0x01020304, (1, -2, 8192), (-3, 4, -32768))
    b = encode_ble(s)
    assert b[:8] == bytes([0xA5, 2, 0x01, 0x02, 0x04, 0x03, 0x02, 0x01])  # magic, node, seq LE, t_us LE
    assert decode_ble(b, 9.0) == RawSample(2, 513, 0x01020304, (1, -2, 8192), (-3, 4, -32768), 9.0)
    assert decode_ble(b[:19]) is None and decode_ble(bytes([0x00]) + b[1:]) is None


def test_conversion_units_signs_and_losses():
    p = Params()
    p.axis_signs = {"1": [1, -1, 1, 1, 1, -1]}
    n = Node(1)
    t, a, g = n.convert(RawSample(1, 10, 1_000_000, (8192, 8192, 8192), (655, 0, 655), 5.0), p, None)
    assert a == pytest.approx((G, -G, G)) and g[0] == pytest.approx(math.radians(10)) and g[2] == pytest.approx(-math.radians(10))
    n.convert(RawSample(1, 14, 1_010_000, (0, 0, 8192), (0, 0, 0), 5.01), p, None)
    assert n.lost == 3
    # the node clock wraps at 2^32 us
    n.convert(RawSample(1, 15, 4_294_960_000, (0, 0, 8192), (0, 0, 0), 5.02), p, None)
    t1, *_ = n.convert(RawSample(1, 16, 5_000, (0, 0, 8192), (0, 0, 0), 5.03), p, None)
    assert n.wraps == 1 and t1 == pytest.approx(5.03, abs=0.02)  # the host time carries on across the wrap


def test_replay_file(tmp_path):
    f = tmp_path / "rec.txt"
    f.write_text("# a comment\n0.00 I,1,0,0,0,0,8192,0,0,0\n0.01 I,1,1,10000,0,0,8192,0,0,655\n0.01 H,10000,100,0\nI,2,0,500,0,0,0,0,0,0\n")

    async def go():
        src = ReplaySource(str(f), speed=0)
        return [s async for s in src.samples()], src.health

    got, health = asyncio.run(go())
    assert [(s.node, s.seq) for s in got] == [(1, 0), (1, 1), (2, 0)] and health["packets_s"] == 100
