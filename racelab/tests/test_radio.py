"""The radio network (racelab/radio/): the update protocol's pure parts, the image library, and the hub's port as
RaceLab reads it, against a fake hub that relays to a simulated node (the protocol of firmware/esp32/README.md)."""
import hashlib
import struct
import threading
import time

import pytest

from racelab.radio import Radio
from racelab.radio.images import ImageLibrary
from racelab.radio.ota import (ELF_OFFSET, OtaError, image_built, image_elf, image_role, info_fields, parse_built,
                               parse_reply)


def test_image_kind_and_build_id():
    image = bytearray(1000)
    image[ELF_OFFSET:ELF_OFFSET + 8] = bytes.fromhex("2453b6af2dd9c670")
    image[600:616] = b"RLROLE=imu-node;"
    assert image_role(bytes(image)) == "imu-node" and image_elf(bytes(image)) == "2453b6af2dd9c670"
    with pytest.raises(OtaError):
        image_role(bytes(1000))


def test_reply_and_info():
    info = b"id=1 built=Dec-16-2026_19:27:28 elf=2453b6af2dd9c670 part=app0 state=valid tx=15.0 RLROLE=imu-node;"
    raw = struct.pack("<BBHbI", 0xB7, 0x84, 7, 0, 512) + info + b"\0" * 8
    typ, session, status, nxt, text = parse_reply(raw.hex())
    assert (typ, session, status, nxt) == (0x84, 7, 0, 512)
    f = info_fields(text)
    assert f["id"] == "1" and f["state"] == "valid" and f["tx"] == "15.0" and f["RLROLE"] == "imu-node;"


def make_image(elf: str, built: str = "Dec 17 2026_10:02:00", role: str = "imu-node", size: int = 3000) -> bytes:
    image = bytearray(size)
    image[0] = 0xE9
    image[ELF_OFFSET:ELF_OFFSET + 8] = bytes.fromhex(elf)
    marker = f"RLROLE={role};".encode()
    image[600:600 + len(marker)] = marker
    stamp = built.encode() + b"\0"
    image[800:800 + len(stamp)] = stamp
    return bytes(image)


def test_built_stamp_as_the_node_says_it():
    assert image_built(make_image("00" * 8, "Dec  6 2026_09:01:02")) == "Dec--6-2026_09:01:02"
    assert parse_built("Dec--6-2026_09:01:02").day == 6
    assert parse_built("Dec-16-2026_19:27:28") < parse_built("Dec-17-2026_10:02:00")
    assert parse_built("?") is None


def test_library_keeps_the_newest_per_kind(tmp_path):
    lib = ImageLibrary(tmp_path)
    old = lib.add(make_image("11" * 8, "Dec 16 2026_19:15:00"), "old.bin")
    new = lib.add(make_image("22" * 8, "Dec 17 2026_10:02:00"), "new.bin")
    lib.add(make_image("33" * 8, "Dec 18 2026_10:02:00", role="cu-node"), "cu.bin")
    assert lib.latest("imu-node").id == new.id and lib.latest("cu-node").elf == "33" * 8
    assert lib.add(make_image("11" * 8, "Dec 16 2026_19:15:00"), "again.bin").id == old.id  # same file, same id
    assert ImageLibrary(tmp_path).latest("imu-node").id == new.id  # kept on disk with its name
    with pytest.raises(OtaError):
        lib.add(b"\xe9" + bytes(4000), "no-marker.bin")
    with pytest.raises(OtaError):
        lib.add(b"not an image", "junk.bin")


# ---------------------------------------------------------------- a fake hub and its node


class FakeNode:
    """The node side of espnow_ota: INFO, BEGIN/DATA/END into the other slot, restart, SETID, SETTX."""

    def __init__(self, nid=1, elf="11" * 8, built="Dec-16-2026_19:15:00"):
        self.id, self.elf, self.built, self.tx = nid, elf, built, 8.5
        self.mac = "cc:68:c7:f8:64:cc"
        self.size = self.md5 = None
        self.data = bytearray()
        self.down_until = 0.0

    def info(self):
        return (f"id={self.id} built={self.built} elf={self.elf} part=app0 state=valid tx={self.tx:.1f} "
                "rst=P/12 RLROLE=imu-node;")

    def answer(self, pkt: bytes) -> bytes | None:
        if time.monotonic() < self.down_until:
            return None  # restarting
        magic, typ, session = struct.unpack_from("<BBH", pkt)
        status, nxt = 0, 0
        if typ == 1:  # BEGIN
            self.size, self.md5, self.data = struct.unpack_from("<I", pkt, 4)[0], pkt[8:40].decode(), bytearray()
        elif typ == 2:  # DATA
            off = struct.unpack_from("<I", pkt, 4)[0]
            if off == len(self.data):
                self.data += pkt[8:]
            else:
                status = 3
            nxt = len(self.data)
        elif typ == 3:  # END
            if hashlib.md5(self.data).hexdigest() != self.md5:
                status = 5
            else:
                self.elf, self.built = image_elf(bytes(self.data)), image_built(bytes(self.data))
                self.down_until = time.monotonic() + 0.3
        elif typ == 5:  # SETID
            self.id = pkt[4]
        elif typ == 6:  # SETTX
            self.tx = pkt[4] / 4
        info = self.info().encode() if typ == 4 else b""
        return struct.pack("<BBHbI", magic, typ | 0x80, session, status, nxt) + info.ljust(112, b"\0")


class FakeHub:
    """The hub's serial port: `O,` requests answered at once, IMU lines pushed by the test."""

    def __init__(self, node: FakeNode):
        self.node = node
        self.out = bytearray(b"#racelab-imu receiver, channel 6, 921600 baud\n")
        self.cv = threading.Condition()
        self.writes: list[str] = []
        self.closed = False

    def push(self, text: str) -> None:
        with self.cv:
            self.out += text.encode() + b"\n"
            self.cv.notify_all()

    @property
    def in_waiting(self):
        return len(self.out)

    def read(self, n=1):
        with self.cv:
            if not self.out:
                self.cv.wait(0.05)
            data, self.out[:] = bytes(self.out[:n]), self.out[n:]
            return data

    def write(self, data: bytes) -> None:
        line = data.decode().strip()
        self.writes.append(line)
        n = self.node
        if line == "O,?":
            self.push(f"O,node,{n.id},{n.mac},seen=300 {n.info()}")
            self.push("O,end")
            return
        nid, hexpkt = line[2:].split(",", 1)
        if int(nid) != n.id:
            self.push(f"O,{nid},unknown")
            return
        reply = n.answer(bytes.fromhex(hexpkt))
        self.push(f"O,{nid},{reply.hex()}" if reply else f"O,{nid},timeout")

    def close(self):
        self.closed = True


def wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def radio(tmp_path):
    node = FakeNode()
    hub = FakeHub(node)
    notes = []
    r = Radio(tmp_path, notify=lambda name, data: notes.append((name, data)))
    r.ser, r.port = hub, "/dev/fake-hub"
    r.start()
    r.fake, r.notes = hub, notes
    yield r
    r.stop()


def device(r, nid=1):
    return next((d for d in r.state()["devices"] if d["node"] == nid), None)


def test_the_hub_lists_its_nodes_and_the_imu_stream_gives_rate_and_losses(radio):
    hub = radio.fake
    for seq in list(range(0, 50)) + list(range(55, 100)):  # 5 lost of 100
        hub.push(f"I,1,{seq},{seq * 10000},1,2,3,4,5,6")
    hub.push("H,123456,95,5")
    assert wait_for(lambda: device(radio) is not None)
    time.sleep(1.2)  # one second rolled
    d = device(radio)
    assert d["online"] and d["mac"] == "cc:68:c7:f8:64:cc" and d["role"] == "imu-node" and d["slot"] == 0
    assert d["tx_power"] == 8.5 and d["elf"] == "11" * 8 and d["update"] is None  # no image yet
    assert d["reset"] == "P/12"
    assert d["loss_pct"] == 5.0 and d["signal"] == "fair" and d["imu_hz"] > 0
    st = radio.state()
    assert st["hub"]["port"] == "/dev/fake-hub" and st["hub"]["channel"] == 6 and st["hub"]["loss_pct"] == 5.0


def test_the_imu_lines_go_to_the_subscribers_only_when_asked(radio):
    ready = []
    radio.on_lines = lambda: ready.append(1)
    radio.fake.push("I,1,1,10,0,0,0,0,0,0")
    time.sleep(0.2)
    assert radio.take_lines() == [] and not ready  # nobody subscribed
    radio.forward = True
    radio.fake.push("I,1,2,20,0,0,0,0,0,0")
    radio.fake.push("H,1,1,0")
    assert wait_for(lambda: len(radio.lines) == 2)
    lines = radio.take_lines()
    assert [t for _, t in lines] == ["I,1,2,20,0,0,0,0,0,0", "H,1,1,0"] and ready == [1]  # one call per batch
    assert all(abs(rx - time.monotonic()) < 2 for rx, _ in lines)


def test_update_goes_through_its_three_steps_and_the_node_runs_the_new_image(radio):
    assert wait_for(lambda: device(radio) is not None)
    image = radio.images.add(make_image("22" * 8, "Dec 17 2026_10:02:00"), "car.bin")
    assert device(radio)["update"] == {"image": image.id, "built": "Dec-17-2026_10:02:00", "elf": "22" * 8}
    radio.update(1)
    assert wait_for(lambda: radio.updates["cc:68:c7:f8:64:cc"]["stage"] in ("done", "failed"), 10)
    assert radio.updates["cc:68:c7:f8:64:cc"]["stage"] == "done", radio.updates["cc:68:c7:f8:64:cc"]["error"]
    stages = [d["stage"] for n, d in radio.notes if n == "radio.update"]
    assert stages[0] == "queued" and stages[1] == "send" and stages[-3:] == ["restart", "verify", "done"]
    d = device(radio)
    assert d["elf"] == "22" * 8 and d["update"] is None


def test_any_answer_of_the_node_keeps_it_online(tmp_path):
    from racelab.radio import ota

    r = Radio(tmp_path)
    r.ser, r.port = FakeHub(FakeNode()), "/dev/fake-hub"
    threading.Thread(target=r._read_loop, daemon=True).start()  # the reader only: no worker, no O,? poll
    try:
        r._merge(r.relay.nodes())
        r.devices["cc:68:c7:f8:64:cc"]["seen"] -= 60  # as if no O,? came (an update keeps the worker busy)
        assert not device(r)["online"]
        ota.query(r.relay, 1)  # what each chunk of an update gets back
        assert device(r)["online"]
    finally:
        r.stop()


def test_an_older_image_is_not_offered(radio):
    assert wait_for(lambda: device(radio) is not None)
    radio.images.add(make_image("22" * 8, "Dec 15 2026_10:02:00"), "older.bin")
    assert device(radio)["update"] is None


def test_renumber_and_radio_power(radio):
    from racelab.errors import OpError

    assert wait_for(lambda: device(radio) is not None)
    assert radio.change(1, tx_power=15).result(5) == "cc:68:c7:f8:64:cc" and device(radio)["tx_power"] == 15.0
    assert radio.change(1, new_id=3).result(5) == "cc:68:c7:f8:64:cc"
    assert device(radio, 1) is None and device(radio, 3)["slot"] == 2 and radio.fake.node.id == 3
    with pytest.raises(OpError):
        radio.change(3, new_id=9)
    with pytest.raises(OpError):
        radio.change(3, tx_power=30)
    with pytest.raises(OpError):
        radio.change(7, new_id=2)  # not heard


def test_a_port_is_the_hub_only_if_it_prints_health_lines(tmp_path, monkeypatch):
    import serial

    talking = {"/dev/hub": [b"#racelab-imu receiver, channel 1, 921600 baud\n", b"H,1,0,0\n"], "/dev/node": [b"#node 1\n"]}

    class Port:
        def __init__(self, dev, *a, **k):
            self.data, self.written = bytearray(b"".join(talking[dev])), []

        in_waiting = property(lambda self: len(self.data))

        def read(self, n=1):
            time.sleep(0.01)
            out, self.data[:] = bytes(self.data[:n]), self.data[n:]
            return out

        def write(self, data):
            self.written.append(data)

        def close(self):
            pass

    monkeypatch.setattr(serial, "Serial", Port)
    monkeypatch.setattr("racelab.radio.PROBE_S", 0.3)
    r = Radio(tmp_path)
    ser, sure = r._probe("/dev/node")
    assert ser is None and sure
    ser, sure = r._probe("/dev/hub")
    assert ser is not None and sure and not ser.written and r.channel == 1  # never written to while probing
    r.measure = {0}  # record_channel "both": the hub is asked for the channel of the cars' packets once it is known to be one
    ser, sure = r._probe("/dev/hub")
    assert ser.written == [b"P,1\n"] and r._probe("/dev/node") == (None, True)

    class Gone(Port):
        def read(self, n=1):
            raise serial.SerialException("device disconnected")

    monkeypatch.setattr(serial, "Serial", Gone)
    ser, sure = r._probe("/dev/hub")
    assert ser is None and not sure  # cannot tell: looked at again on the next scan


# ---------------------------------------------------------------- through RaceLab: ops, upload, the imu add-on's lines


def test_racelab_hands_the_imu_lines_to_its_subscriber_and_runs_the_ops(tmp_path):
    import asyncio

    from racelab.client import RaceLabClient

    from .test_api import make_config, op, started, stopped

    sources = pytest.importorskip("imu_fusion.sources")

    async def go():
        cfg = make_config(tmp_path)
        node = FakeNode()
        from racelab.app import RaceLabApp

        real_init = RaceLabApp.__init__

        app, client = None, None
        hub = FakeHub(node)

        def init(self, cfg):  # the hub found before the radio thread starts
            real_init(self, cfg)
            self.radio.ser, self.radio.port = hub, "/dev/fake-hub"

        RaceLabApp.__init__ = init
        try:
            app, client = await started(cfg)
        finally:
            RaceLabApp.__init__ = real_init
        try:
            url = f"ws://{client.server.host}:{client.server.port}/ws"
            imu = await RaceLabClient.connect(url, agent="imu")
            ui = await RaceLabClient.connect(url, agent="ui")
            src, seen_by_ui = sources.RaceLabSource(), []
            imu.on_event("radio.lines", lambda ev: src.feed(ev.data["lines"]))
            ui.on_event("radio.lines", lambda ev: seen_by_ui.append(ev))
            await imu.request("subscribe", radio=True)
            hub.push("I,2,7,1000,1,2,3,4,5,6")
            sample = await asyncio.wait_for(src.samples().__anext__(), 3)
            assert (sample.node, sample.seq, sample.a) == (2, 7, (1, 2, 3)) and abs(sample.rx - time.monotonic()) < 2
            await asyncio.sleep(0.1)
            assert not seen_by_ui  # only who asked

            for _ in range(100):  # the first O,? poll
                if app.snapshot()["radio"]["devices"]:
                    break
                await asyncio.sleep(0.05)
            st = await op(client, "radio.devices")
            assert st["ok"] and st["result"]["hub"]["port"] == "/dev/fake-hub"
            assert st["result"]["devices"][0]["node"] == 1 and st["result"]["images"] == []

            bad = await client.post("/api/radio/upload?name=x.bin", data=b"junk")
            assert bad.status == 400
            good = await client.post("/api/radio/upload?name=car.bin", data=make_image("22" * 8))
            image = (await good.json())["result"]
            assert image["role"] == "imu-node" and image["name"] == "car.bin"
            assert (await op(client, "radio.devices"))["result"]["devices"][0]["update"]["image"] == image["id"]

            r = await op(client, "radio.set", node=1, tx_power=12)
            assert r["ok"] and r["result"]["tx_power"] == 12.0 and node.tx == 12.0
            assert not (await op(client, "radio.set", node=1, number=0))["ok"]
            # over the WebSocket too (`id` is the request's own there: the argument is `number`)
            r = await imu.request("radio.set", node=1, number=4)
            assert r["node"] == 4 and node.id == 4
            r = await imu.request("radio.set", node=4, number=1)
            assert r["node"] == 1
            r = await op(client, "radio.update", node=1)
            assert r["ok"] and r["result"]["stage"] == "queued"
            for _ in range(200):
                if app.radio.updates["cc:68:c7:f8:64:cc"]["stage"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.05)
            assert app.radio.updates["cc:68:c7:f8:64:cc"]["stage"] == "done" and node.elf == "22" * 8
            await imu.close()
            await ui.close()
        finally:
            await stopped(app, client)

    asyncio.run(asyncio.wait_for(go(), 30))


def test_a_silent_hub_is_closed_to_be_opened_again(tmp_path, monkeypatch):
    monkeypatch.setattr("racelab.radio.SILENT_S", 0.3)
    hub, notes = FakeHub(FakeNode()), []
    hub.out.clear()
    hub.write = lambda data: None  # stuck: takes requests, says nothing
    r = Radio(tmp_path, notify=lambda name, data: notes.append((name, data)))
    r.ser, r.port = hub, "/dev/fake-hub"
    r.start()
    try:
        assert wait_for(lambda: r.ser is None, 3)
        assert hub.closed and ("radio.hub", {"port": None, "lost": "/dev/fake-hub"}) in notes
    finally:
        r.stop()


class RealHub(FakeHub):
    """As the real hub after a SETID: the old number stays listed (its last hello's time, getting older) and the new
    one only appears with the node's next hello."""

    HELLO_S = 0.8

    def __init__(self, node):
        super().__init__(node)
        self.ghosts: dict[int, tuple[str, float]] = {}  # old id -> (its info then, its last time heard)
        self.new_from = 0.0

    def write(self, data):
        line = data.decode().strip()
        if line == "O,?":
            now, n = time.monotonic(), self.node
            for gid, (info, t) in self.ghosts.items():
                self.push(f"O,node,{gid},{n.mac},seen={int((now - t) * 1000)} {info}")
            if now >= self.new_from:
                self.push(f"O,node,{n.id},{n.mac},seen=100 {n.info()}")
            self.push("O,end")
            return
        before = self.node.id
        if line.startswith(f"O,{before},") and bytes.fromhex(line.split(",", 2)[2])[1] == 5:  # SETID
            self.ghosts[before] = (self.node.info(), time.monotonic())
            self.new_from = time.monotonic() + self.HELLO_S
        super().write(data)


def test_a_renumbered_node_is_ready_under_its_new_number_when_the_op_returns(tmp_path):
    node = FakeNode()
    r = Radio(tmp_path)
    r.ser, r.port = RealHub(node), "/dev/fake-hub"
    r.start()
    try:
        assert wait_for(lambda: device(r) is not None)
        t0 = time.monotonic()
        assert r.change(1, new_id=3).result(10) == "cc:68:c7:f8:64:cc"
        assert time.monotonic() - t0 >= RealHub.HELLO_S  # it waited for the hub to hear the new number
        r.images.add(make_image("22" * 8), "car.bin")
        r.update(3)  # at once: the hub knows number 3
        assert wait_for(lambda: r.updates["cc:68:c7:f8:64:cc"]["stage"] in ("done", "failed"), 10)
        assert r.updates["cc:68:c7:f8:64:cc"]["stage"] == "done", r.updates["cc:68:c7:f8:64:cc"]["error"]
        time.sleep(2.5)  # a few polls, the hub still listing number 1
        assert device(r, 1) is None and device(r, 3)["online"]
    finally:
        r.stop()


def test_the_hub_is_never_written_off_even_stuck(tmp_path, monkeypatch):
    monkeypatch.setattr("racelab.radio.espressif_ports", lambda: [("/dev/hub", "CC:68:C7:F8:64:BC"), ("/dev/node", "N")])
    r = Radio(tmp_path)
    r.hub_key = "CC:68:C7:F8:64:BC"  # found before, then closed by the watchdog
    monkeypatch.setattr(r, "_probe", lambda dev: (None, True))  # both read 2.5 s without an H line
    monkeypatch.setattr("racelab.radio.SCAN_S", 0)
    r._find()
    assert r.not_hub == {"/dev/node": "N"}  # the hub is looked at again on the next scan


def test_the_rule_a_device_is_its_mac_and_the_freshest_report_names_it(tmp_path):
    r = Radio(tmp_path)
    info = lambda nid: {"id": str(nid), "RLROLE": "imu-node;"}  # noqa: E731
    r._merge({1: ("aa", {**info(1), "seen": "100"})})
    r._merge({3: ("aa", {**info(3), "seen": "50"})})  # renumbered: heard under 3, fresher
    r._merge({1: ("aa", {**info(1), "seen": "3000"}), 3: ("aa", {**info(3), "seen": "40"})})  # the hub keeps 1 listed
    assert [(d["node"], d["mac"]) for d in r.state()["devices"]] == [(3, "aa")]
    r._merge({8: ("bb", {**info(8), "seen": "10"})})
    r._merge({8: ("cc", {**info(8), "seen": "10"})})  # two new devices with the default number: both shown
    assert [(d["node"], d["mac"]) for d in r.state()["devices"]] == [(3, "aa"), (8, "bb"), (8, "cc")]
