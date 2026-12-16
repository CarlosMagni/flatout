"""Update an ESP32 node's firmware over the radio, through the hub (firmware/esp32/README.md).

Every node speaks the same protocol (firmware/esp32/lib/espnow_ota): the CU's ESP32 (node 0) and the cars' IMU
nodes (1..8). Each image declares its kind (RLROLE marker) and a node refuses one that is not its own.

    python tools/espnow_ota.py --list                    the nodes the hub hears, with their version
    python tools/espnow_ota.py --node 1 firmware.bin     update node 1
    python tools/espnow_ota.py --node 1 --set-id 3       renumber a car (kept in the car, no reflash)
    python tools/espnow_ota.py --node 1 --tx-power 15    its radio power in dBm (kept in it too)

The hub's serial port has one reader: if RaceLab's imu plugin holds it, the plugin is switched off for the update
and back on after.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import struct
import sys
import time
import urllib.request
from contextlib import contextmanager
from typing import Iterator

MAGIC, BEGIN, DATA, END, INFO, SETID, SETTX, REPLY = 0xB7, 1, 2, 3, 4, 5, 6, 0x80
DATA_MAX = 240
STATUS = {0: "ok", 1: "not an image for this device", 2: "cannot start", 3: "out of order", 4: "flash write failed",
          5: "image check failed (size or MD5)", 6: "no update in progress"}
ELF_OFFSET = 24 + 8 + 144  # image header + first segment header + esp_app_desc_t.app_elf_sha256
RACELAB = "http://127.0.0.1:8130"


class OtaError(Exception):
    pass


def image_role(image: bytes) -> str:
    """The firmware kind an image declares ("imu-node"...): the node refuses one that is not its own."""
    m = re.search(rb"RLROLE=([a-z0-9-]+);", image)
    if not m:
        raise OtaError("not a RaceLab node image (no RLROLE marker)")
    return m.group(1).decode()


def image_elf(image: bytes) -> str:
    """The first 8 bytes of the build's ELF SHA-256, as the node reports them (`elf=` in its info)."""
    return image[ELF_OFFSET:ELF_OFFSET + 8].hex()


def parse_reply(hexline: str) -> tuple[int, int, int, int, str]:
    """(type, session, status, next, info) of a node reply relayed by the hub."""
    b = bytes.fromhex(hexline)
    magic, typ, session, status, nxt = struct.unpack_from("<BBHbI", b)
    if magic != MAGIC:
        raise OtaError(f"not an update reply: {hexline[:16]}")
    info = b[9:].split(b"\0", 1)[0].decode(errors="replace")
    return typ, session, status, nxt, info


def info_fields(info: str) -> dict[str, str]:
    return dict(f.split("=", 1) for f in info.split() if "=" in f)


class Hub:
    """The hub's serial port: send "O,..." lines, read the "O,..." answers among the IMU lines."""

    def __init__(self, port: str) -> None:
        import serial  # pyserial (a RaceLab dependency)

        self.ser = serial.Serial(port, 921600, timeout=0.05)
        self.ser.reset_input_buffer()
        self.buf = b""

    def close(self) -> None:
        self.ser.close()

    def _line(self, deadline: float) -> str | None:
        while time.monotonic() < deadline:
            if b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                text = line.decode(errors="replace").strip()
                if text.startswith("O,"):
                    return text
                continue
            self.buf += self.ser.read(self.ser.in_waiting or 1)  # returns at the first byte, not after the timeout
        return None

    def nodes(self) -> dict[int, tuple[str, dict[str, str]]]:
        self.ser.write(b"O,?\n")
        out: dict[int, tuple[str, dict[str, str]]] = {}
        deadline = time.monotonic() + 2
        while (line := self._line(deadline)) and line != "O,end":
            if line.startswith("O,node,"):
                _, _, nid, mac, info = (line.split(",", 4) + [""])[:5]
                out[int(nid)] = (mac, info_fields(info))
        return out

    def request(self, node: int, packet: bytes, timeout: float = 5.0) -> tuple[int, int, int, int, str]:
        self.ser.write(f"O,{node},{packet.hex()}\n".encode())
        deadline = time.monotonic() + timeout
        prefix = f"O,{node},"
        while (line := self._line(deadline)) is not None:
            if not line.startswith(prefix):
                continue
            body = line[len(prefix):]
            if body in ("timeout", "unknown"):
                raise OtaError(f"node {node}: {'no answer' if body == 'timeout' else 'not heard by the hub'}")
            return parse_reply(body)
        raise OtaError("the hub does not answer")


def _hdr(typ: int, session: int) -> bytes:
    return struct.pack("<BBH", MAGIC, typ, session)


def query(hub: Hub, node: int) -> dict[str, str]:
    """The node's info; also confirms a freshly updated image (else it rolls back after 30 s)."""
    session = random.randint(1, 0xFFFF)
    _, _, _, _, info = hub.request(node, _hdr(INFO, session))
    return info_fields(info)


def set_id(hub: Hub, node: int, new_id: int) -> None:
    _, _, status, _, _ = hub.request(node, _hdr(SETID, random.randint(1, 0xFFFF)) + bytes([new_id]))
    if status:
        raise OtaError(f"set id: {STATUS.get(status, status)}")


def set_tx(hub: Hub, node: int, dbm: float) -> None:
    """Radio power of the node (2..21 dBm), kept in the node: the emitter sets its own power."""
    q = round(dbm * 4)
    if not 8 <= q <= 84:
        raise OtaError("radio power: 2 to 21 dBm")
    _, _, status, _, _ = hub.request(node, _hdr(SETTX, random.randint(1, 0xFFFF)) + bytes([q]))
    if status:
        raise OtaError(f"radio power: {STATUS.get(status, status)}")


def update(hub: Hub, node: int, image: bytes, progress=lambda done, total: None) -> dict[str, str]:
    """Send `image` to `node`, wait for it to restart on it and confirm it. Returns its new info."""
    role = image_role(image)
    before = query(hub, node)
    if before.get("RLROLE") != role + ";":  # its info ends with its own marker: say it before sending 1 MB
        raise OtaError(f"this is a {role} image, node {node} is a {before.get('RLROLE', '?').rstrip(';')}")
    session = random.randint(1, 0xFFFF)
    md5 = hashlib.md5(image).hexdigest().encode()
    _, _, status, _, _ = hub.request(node, _hdr(BEGIN, session) + struct.pack("<I", len(image)) + md5)
    if status:
        raise OtaError(f"begin: {STATUS.get(status, status)}")
    off = misses = 0
    while off < len(image):
        chunk = image[off:off + DATA_MAX]
        try:
            _, _, status, nxt, _ = hub.request(node, _hdr(DATA, session) + struct.pack("<I", off) + chunk)
        except OtaError:
            misses += 1  # each one is ~2 s of hub retries
            if misses >= 5:
                raise OtaError(f"node {node} lost at {off}/{len(image)} bytes: it keeps its current firmware, "
                               "send again") from None
            continue  # the node tells where it is on the next answer
        misses = 0
        if status not in (0, 3):
            raise OtaError(f"at {off}: {STATUS.get(status, status)}")
        off = nxt
        progress(off, len(image))
    _, _, status, _, _ = hub.request(node, _hdr(END, session), timeout=10)
    if status:
        raise OtaError(f"end: {STATUS.get(status, status)}")
    want = image_elf(image)
    deadline = time.monotonic() + 45  # it restarts, must be confirmed within 30 s, else it goes back by itself
    while time.monotonic() < deadline:
        time.sleep(1)
        try:
            after = query(hub, node)
        except OtaError:
            continue
        if after.get("elf") == want:
            return after
        if after.get("elf") == before.get("elf"):
            raise OtaError("the node restarted on its previous firmware (the new one was rolled back)")
    raise OtaError("the node did not come back on the new firmware")


def _racelab(op: str, args: dict) -> dict | None:
    req = urllib.request.Request(f"{RACELAB}/api/{op}", data=json.dumps(args).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-Agent": "imu-ota"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except OSError:
        return None


@contextmanager
def hub_port(port: str) -> Iterator[Hub]:
    """The hub, with RaceLab's imu plugin off meanwhile if it was running (one reader per serial port)."""
    try:
        with urllib.request.urlopen(f"{RACELAB}/api/state", timeout=3) as r:
            plugins = json.load(r).get("plugins", [])
    except OSError:
        plugins = []
    was_on = any(p.get("id") == "imu" and p.get("running") for p in plugins)
    if was_on:
        _racelab("plugin.set", {"plugin": "imu", "on": False})
        time.sleep(2)
    hub = Hub(port)
    try:
        yield hub
    finally:
        hub.close()
        if was_on:
            _racelab("plugin.set", {"plugin": "imu", "on": True})


def _default_port() -> str:
    from serial.tools import list_ports

    ports = [p.device for p in list_ports.comports() if p.vid == 0x303A]  # Espressif native USB
    if len(ports) != 1:
        raise SystemExit(f"give --port (Espressif ports found: {ports or 'none'})")
    return ports[0]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tools/espnow_ota.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("image", nargs="?", help="firmware.bin to send")
    ap.add_argument("--port", help="the hub's serial port (default: the only Espressif one)")
    ap.add_argument("--node", type=int, help="target node: 0 = the CU, 1..8 = the cars")
    ap.add_argument("--list", action="store_true", help="list the nodes the hub hears")
    ap.add_argument("--set-id", type=int, metavar="N", help="renumber the node (1..8)")
    ap.add_argument("--tx-power", type=float, metavar="DBM", help="radio power of the node, 2..21 dBm")
    a = ap.parse_args(argv)
    with hub_port(a.port or _default_port()) as hub:
        if a.list or (a.node is None):
            time.sleep(2.5)  # one hello period
            for nid, (mac, info) in sorted(hub.nodes().items()):
                seen = int(info.get("seen", 0)) / 1000
                print(f"node {nid}  {mac}  {'online' if seen < 5 else f'last seen {seen:.0f} s ago'}  "
                      f"built {info.get('built', '?')}  elf {info.get('elf', '?')}  {info.get('part', '?')} "
                      f"{info.get('state', '?')}  tx {info.get('tx', '?')} dBm")
            return 0
        try:
            if a.tx_power is not None:
                set_tx(hub, a.node, a.tx_power)
                print(f"node {a.node}: radio power {a.tx_power} dBm")
            if a.set_id is not None:
                set_id(hub, a.node, a.set_id)
                print(f"node {a.node} is now node {a.set_id}")
            if a.image:
                image = open(a.image, "rb").read()
                t0 = time.monotonic()

                def progress(done: int, total: int) -> None:
                    print(f"\r{done * 100 // total:3d} %  {done}/{total} bytes", end="", flush=True)

                info = update(hub, a.node, image, progress)
                print(f"\nnode {a.node} runs the new firmware ({info.get('elf')}, {info.get('part')}), "
                      f"{time.monotonic() - t0:.0f} s")
        except OtaError as e:
            print(f"\nerror: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
