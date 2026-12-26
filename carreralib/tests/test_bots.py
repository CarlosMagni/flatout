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

    def test_seven_values_only_from_8401_on(self):
        six, seven = [8, None, None, None, None, 0], [8, None, None, None, None, 0, 15]
        self.assertEqual(ControlUnit.ctl_frame(six), b"C8000000000P08")
        self.assertEqual(ControlUnit.ctl_frame(seven, lanes=[6]), b"C8000000000P0?18")
        for n in (5, 8):
            with self.assertRaises(ValueError):
                ControlUnit.ctl_frame([None] * n)
        for version, taken in ((b"5339", False), (b"8339", False), (b"8400", False), (b"8401", True), (b"8500", True)):
            conn = VersionConnection(version)
            cu = ControlUnit(conn)
            cu.setctl(six)
            if taken:
                cu.setctl(seven)
                cu.setctl(seven)
            else:
                with self.assertRaises(ValueError):
                    cu.setctl(seven)
            # asked once, before the first frame with 7 values, and never one to another CU
            self.assertEqual([f[:1] for f in conn.sent], [b"C", b"0"] + [b"C", b"C"] * taken)
            self.assertEqual({len(f) for f in conn.sent if f[:1] == b"C"}, {14, 16} if taken else {14})
