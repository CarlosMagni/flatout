import unittest

from carreralib import ControlUnit, protocol
from carreralib.connection import Connection


class EchoConnection(Connection):
    """Records frames and answers like the bot firmware (letter echo)."""

    def __init__(self):
        self.sent = []

    def send(self, buf, offset=0, size=None):
        self.sent.append(bytes(buf))

    def recv(self, maxlength=None):
        return self.sent[-1][:1]


class VersionConnection(EchoConnection):
    def __init__(self, version):
        super().__init__()
        self.version = version

    def recv(self, maxlength=None):
        return protocol.pack("c4sC", b"0", self.version) if self.sent[-1] == b"0" else super().recv()


class BotCommandTest(unittest.TestCase):
    def setUp(self):
        self.conn = EchoConnection()
        self.cu = ControlUnit(self.conn)

    def test_setbot(self):
        self.cu.setbot(0, 7)
        self.cu.setbot(1, 10)
        self.cu.setbot(5, 15)
        self.cu.setbot(2, 0)
        self.assertEqual(self.conn.sent, [b"B07", b"B1:", b"B5?", b"B20"])

    def test_botlane_botrelease(self):
        self.cu.botlane(0)
        self.cu.botrelease(3)
        self.assertEqual(self.conn.sent, [b"B0L", b"B3A"])

    def test_range(self):
        for args in ((-1, 0), (6, 0), (7, 0), (0, -1), (0, 16)):
            with self.assertRaises(ValueError):
                self.cu.setbot(*args)
        for address in (-1, 6, 7):
            with self.assertRaises(ValueError):
                self.cu.botlane(address)
            with self.assertRaises(ValueError):
                self.cu.botrelease(address)
        self.assertEqual(self.conn.sent, [])

    def test_a_7th_and_an_8th_value_only_where_the_cu_has_them(self):
        six = [8, None, None, None, None, 0]
        frames = {
            6: b"C8000000000P08",
            7: b"C8000000000P0?18",
            8: b"C8000000000P0?150=",
        }
        values = {6: six, 7: six + [15], 8: six + [15, 5]}
        for n, frame in frames.items():
            self.assertEqual(ControlUnit.ctl_frame(values[n], lanes=[6]), frame)
        for n in (5, 9):
            with self.assertRaises(ValueError):
                ControlUnit.ctl_frame([None] * n)
        for version, most in ((b"5339", 6), (b"8339", 6), (b"8400", 6), (b"8401", 7), (b"8402", 8), (b"8500", 8)):
            conn = VersionConnection(version)
            cu = ControlUnit(conn)
            for n in (6, 7, 8, 8):
                if n <= most:
                    cu.setctl(values[n])
                else:
                    with self.assertRaises(ValueError):
                        cu.setctl(values[n])
            # asked once, before the first frame that needs to know, and never too many values to a CU
            self.assertEqual([f[:1] for f in conn.sent].count(b"0"), 1)
            self.assertEqual(conn.sent[0], b"C8000000000P08")
            self.assertEqual(max(map(len, conn.sent)), 2 * most + 2)

    def test_the_eight_car_switch_only_goes_to_a_cu_that_takes_it(self):
        conn = VersionConnection(b"8402")
        cu = ControlUnit(conn)
        cu.seteight(True)
        cu.seteight(False)
        self.assertEqual(conn.sent, [b"0", b"J6?117", b"J6?016"])
        for version in (b"5339", b"8339", b"8401"):  # on their rails it would be a word nobody knows
            conn = VersionConnection(version)
            with self.assertRaises(ValueError):
                ControlUnit(conn).seteight(True)
            self.assertEqual(conn.sent, [b"0"])

    def test_the_number_words(self):
        for car in range(5, 9):
            self.cu.setnumber(car)
            self.cu.clrnumber(car)
        words = [protocol.unpack("xBYYC", f) for f in self.conn.sent]
        self.assertEqual({w[0] for w in words}, {4 | 7 << 5})
        self.assertEqual([w[1] for w in words], [4, 12, 5, 13, 6, 14, 7, 15])
        for car in (4, 9):
            for call in (self.cu.setnumber, self.cu.clrnumber):
                with self.assertRaises(ValueError):
                    call(car)
