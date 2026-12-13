import unittest

from carreralib import ControlUnit
from carreralib.connection import Connection, ConnectionError


class BootloaderConnection(Connection):
    """Answers like the CU bootloader: the frame's letter ("E$"), or "#" (empty
    over serial) from frame number `refuse` on."""

    def __init__(self, refuse=None, block_size=None):
        self.sent = []
        self.refuse = refuse
        self.max_fwu_block_size = block_size

    def send(self, buf, offset=0, size=None):
        self.sent.append(bytes(buf))

    def recv(self, maxlength=None):
        if self.refuse is not None and len(self.sent) > self.refuse:
            return b""
        return self.sent[-1][:1]


class FirmwareUpdateTest(unittest.TestCase):
    def test_accepted(self):
        conn = BootloaderConnection()
        cu = ControlUnit(conn)
        cu.fwu_start()
        cu.fwu_write(b":100000000C94")
        self.assertEqual([f[:1] for f in conn.sent], [b"G", b"E"])

    def test_refused_line(self):
        cu = ControlUnit(BootloaderConnection(refuse=1))
        cu.fwu_write(b":10")
        with self.assertRaises(ConnectionError):
            cu.fwu_write(b":10")

    def test_refused_start(self):
        with self.assertRaises(ConnectionError):
            ControlUnit(BootloaderConnection(refuse=0)).fwu_start()

    def test_refused_ble_block(self):
        conn = BootloaderConnection(refuse=1, block_size=4)
        with self.assertRaises(ConnectionError):
            ControlUnit(conn).fwu_write(b":1000000")
        self.assertEqual(len(conn.sent), 2)  # stopped at the refused block
