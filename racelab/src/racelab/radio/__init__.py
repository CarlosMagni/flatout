"""The ESP32 radio network (firmware/esp32/README.md), owned by RaceLab: the hub on USB and the nodes it hears.

Two threads:

- the reader finds the hub (an Espressif USB port that prints `H,` lines by itself; nothing is ever written to a
  port before that, it could be a controller interface) and reads it: the IMU lines (`I,` / `H,`) give each
  node's rate and losses and go to whoever subscribed (the imu add-on, over the WebSocket); the `O,` answers go
  to the worker;
- the worker is the only one that writes to the hub: the update protocol (ota.py, through `_Relay`), the
  settings, and an `O,?` every 2 s while idle. One at a time, so an answer never lands in the wrong exchange;
- the CU link's own thread writes the `C,` lines (cu.py: the CU's serial protocol through the CU node, node 0)
  and takes their answers from the reader. A line is one write, under `wlock`: two writers never mix theirs;
- a third thread reads a listener, if one is plugged in: a second hub that only receives (its health lines start
  with `L,`), placed elsewhere around the track. Its lines go through the same `_line`: a car's sample is taken
  once and in order whichever hub heard it (`_Merge`), a CU packet once (the `S,` line gives its session and
  number), a journal packet as often as it comes (journal.py sorts them). Unplugged, the main hub carries on alone.

Rules:

- a device is its MAC. Its number is what the hub last said of it: the hub keeps a renumbered node's old number
  listed (until it restarts), so a report under another number counts only if it is fresher;
- a device is online when heard in the last 8 s (its hello every 2 s, an IMU line, an answer);
- the hub prints an H line every second: 5 s without a byte and its port is closed and looked for again.

The app reads `state()` on its loop (the tables are behind `lock`) and gets `notify(name, data)` calls from
these threads.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path
from typing import Any

from ..errors import OpError
from . import ota
from .images import ImageLibrary, can_build
from .journal import Journal

log = logging.getLogger(__name__)

BAUD = 921600
ONLINE_S = 8.0  # a node says hello every 2 s (broadcast, never resent): one lost hello + the poll must not flicker
RENUMBER_S = 8.0  # a renumbered node is heard under its new number at its next hello
SILENT_S = 5.0  # the hub prints an H line every second: this long without a byte, its USB link is stuck: reopen it
POLL_S = 2.0  # O,? while idle
SCAN_S = 3.0  # looking for the hub
PROBE_S = 2.5  # the hub prints an H line every second, unasked
WINDOW = 5  # seconds of figures kept for the rate and the losses
# ponytail: node n is car n (slot n-1), as the imu add-on's default node_slots; read the add-on's map if it changes
CAR_IDS = range(1, 7)
ACTIVE = ("queued", "send", "restart", "verify")
_H = re.compile(r"H,\d+,(\d+),(\d+)$")
_L = re.compile(r"L,\d+,(\d+),(\d+)$")  # a listener's health line
HUBS = ("main", "listener")
JOURNAL_IDLE_S = 60.0  # no hello to the CU node this long after the CU link was last used on the radio


def espressif_ports() -> list[tuple[str, str]]:
    """(device, serial number) of the Espressif native-USB ports (a C3's serial number is its MAC)."""
    from serial.tools import list_ports

    return [(p.device, p.serial_number or "") for p in list_ports.comports() if p.vid == ota.ESPRESSIF_VID]


def signal_word(loss_pct: float | None) -> str | None:
    """The link's quality from the losses of the IMU stream (a hub from before 2026-12-23 gives no RSSI): good / fair / poor."""
    if loss_pct is None:
        return None
    return "good" if loss_pct < 2 else "fair" if loss_pct < 10 else "poor"


class _Counts:
    """Packets and losses per second over the last WINDOW seconds, from the sequence numbers."""

    def __init__(self) -> None:
        self.n = self.lost = 0
        self.seq: int | None = None
        self.hist: deque[tuple[int, int]] = deque(maxlen=WINDOW)

    def packet(self, seq: int, sample: bool = True) -> None:
        if self.seq is not None:
            gap = (seq - self.seq - 1) & 0xFFFF
            if gap < 1000:  # a huge "gap" is a node restart, not losses (the hub's rule)
                self.lost += gap
        self.seq = seq
        self.n += sample

    def roll(self) -> None:
        self.hist.append((self.n, self.lost))
        self.n = self.lost = 0

    def rate(self) -> float:
        return sum(n for n, _ in self.hist) / len(self.hist) if self.hist else 0.0

    def loss_pct(self) -> float | None:
        total = sum(n + lost for n, lost in self.hist)
        return round(100 * sum(lost for _, lost in self.hist) / total, 1) if total else None


class _Merge:
    """The cars' samples from two hubs as one stream: each sample once, in order. A sample is the other hub's copy
    (or late) when its number is the last one taken or a little before it and its time is too: dropped. Anything
    else is taken: the next one, a gap, a node that restarted (its clock restarts from a random value)."""

    def __init__(self) -> None:
        self.last: dict[int, tuple[int, int]] = {}  # node -> (seq, t_us) of the last sample taken

    def take(self, node: int, seq: int, t_us: int) -> bool:
        last = self.last.get(node)
        if last is not None and (last[0] - seq) & 0xFFFF < 64 and (last[1] - t_us) & 0xFFFFFFFF < 2_000_000:
            return False
        self.last[node] = (seq, t_us)
        return True


class _Relay(ota.Hub):
    """ota.Hub on the port the reader already reads: what it sends goes out, the hub's `O,` answers come from the
    reader's queue. Only the worker thread uses it."""

    def __init__(self, radio: Radio) -> None:  # noqa: no serial port of its own
        self.radio = radio
        self.ser = self  # ota.Hub writes to self.ser

    def write(self, data: bytes) -> None:
        ser = self.radio.ser
        if ser is None:
            raise ota.OtaError("no radio hub")
        try:
            with self.radio.wlock:
                ser.write(data)
        except Exception as e:  # unplugged
            raise ota.OtaError(f"hub: {e}") from None

    def _line(self, deadline: float) -> str | None:
        try:
            return self.radio.replies.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            return None

    def _drain(self) -> None:  # a late answer to an exchange that timed out
        while True:
            try:
                self.radio.replies.get_nowait()
            except queue.Empty:
                return

    def request(self, node: int, packet: bytes, timeout: float = 5.0) -> tuple[int, int, int, int, str]:
        self._drain()
        reply = super().request(node, packet, timeout)
        self.radio.heard(node)  # no O,? poll while an update keeps the worker busy: its answers say it is there
        return reply

    def nodes(self) -> dict[int, tuple[str, dict[str, str]]]:
        self._drain()
        return super().nodes()


class Radio:
    def __init__(self, folder: Path, exclude: Callable[[], set[str]] = set,
                 notify: Callable[[str, dict[str, Any]], None] = lambda name, data: None):
        self.images = ImageLibrary(folder / "images")
        self.buildable = can_build()  # PlatformIO and the node sources are here
        self.exclude = exclude  # ports that are someone else's (the CU's, the controller interface's)
        self.notify = notify  # called from the radio threads
        self.on_lines: Callable[[], None] = lambda: None  # the first IMU line of a batch: the app schedules a flush
        self.forward = False  # someone subscribed to the IMU lines
        self.measure: set[int] = set()  # the hubs (0 the hub, 1 the listener) asked for the cars' channel (`P,` lines)
        self.ser: Any = None
        self.port: str | None = None
        self.channel: int | None = None  # from the hub's start banner, if it was read
        self.not_hub: dict[str, str] = {}  # ports probed once and found not to be the hub -> their serial number
        self.hub_key: str | None = None  # the hub's serial number (its MAC): never written off, even stuck
        self.replies: queue.Queue[str] = queue.Queue()
        self.wlock = threading.Lock()  # one line per write to the hub, whoever writes (the worker, the CU link)
        self.cu_rx: queue.Queue[bytes] | None = None  # the CU's bytes (the `C,` lines) while a CU link is open
        self.cu_used = float("-inf")  # when the CU link last used the radio (monotonic)
        self.journal = Journal(self._journal_send)  # the CU node's crossings, each once (journal.py)
        self.listener: Any = None  # a second hub that only receives, if one is plugged in
        self.listener_port: str | None = None
        self.not_listener: dict[str, str] = {}
        self.listener_hist: deque[tuple[int, int]] = deque(maxlen=WINDOW)
        self.merge_lock = threading.RLock()  # `_line`, called by the two readers
        self.merge = _Merge()
        self._cu_tag: dict[int, tuple[int, int]] = {}  # hub -> (session, seq) of its next C line
        self._cu_last: tuple[int, int] | None = None  # of the last CU packet taken
        self._cu_lines = 0  # C lines taken: the CU answers
        self.quality: dict[tuple[int, int], dict[str, int]] = {}  # (hub, node) -> its last Q line
        self.taken: dict[tuple[int, int], _Counts] = {}  # (hub, node) -> the samples that hub brought first
        self.jobs: queue.Queue[tuple[Callable[[_Relay], Any], Future]] = queue.Queue()
        self.relay = _Relay(self)
        self.lock = threading.Lock()  # what follows, read by the app's loop
        self.devices: dict[str, dict[str, Any]] = {}  # MAC -> {id, seen (monotonic), info}
        self.streams: dict[int, _Counts] = {}  # IMU figures, by the number in the lines
        self.hub_hist: deque[tuple[int, int]] = deque(maxlen=WINDOW)  # the hub's own H lines: (packets, lost)
        self.updates: dict[str, dict[str, Any]] = {}  # MAC -> its last update's progress
        self.lines: list[tuple[float, str]] = []  # IMU lines waiting for the subscribers: (rx, line)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    # ------------------------------------------------------------ threads

    def start(self) -> None:
        self._stop.clear()
        self._threads = [threading.Thread(target=self._read_loop, name="radio-read", daemon=True),
                         threading.Thread(target=self._listen_loop, name="radio-listen", daemon=True),
                         threading.Thread(target=self._work_loop, name="radio-work", daemon=True)]
        for th in self._threads:
            th.start()

    def stop(self) -> None:
        self._stop.set()
        self.jobs.put((None, None))  # wakes the worker
        for th in self._threads:
            th.join(timeout=3)
        self._close()
        self._close_listener()
        while not self.jobs.empty():  # never run: whoever waits for them is told
            _, fut = self.jobs.get_nowait()
            if fut is not None:
                fut.cancel()

    def _close(self) -> None:
        ser, self.ser, self.port = self.ser, None, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

    def _close_listener(self) -> None:
        ser, self.listener, self.listener_port = self.listener, None, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

    def _journal_send(self, packet: bytes) -> None:
        ser = self.ser
        if ser is None:
            return
        try:
            with self.wlock:
                ser.write(b"J," + packet.hex().encode() + b"\n")
        except Exception:  # unplugged: the reader notices
            pass

    def _listen_loop(self) -> None:
        """The listener's lines into `_line`, like the reader does the hub's. Looked for only while the hub is
        there (the hub first: both threads never probe the same port)."""
        buf, heard = b"", time.monotonic()
        while not self._stop.is_set():
            if self.listener is None:
                buf = b""
                self._find_listener()
                heard = time.monotonic()
                continue
            try:
                data = self.listener.read(self.listener.in_waiting or 1)
                if data:
                    heard = time.monotonic()
                elif time.monotonic() - heard > SILENT_S:
                    raise OSError(f"nothing from the listener for {SILENT_S:.0f} s")
            except Exception as e:
                port = self.listener_port
                self._close_listener()
                log.warning("radio listener %s lost: %s", port, e)
                self.notify("radio.listener", {"port": None, "lost": port})
                continue
            now = time.monotonic()
            buf += data
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                self._line(raw.decode(errors="replace").strip(), now, hub=1)

    def _find_listener(self) -> None:
        if self.ser is not None:
            try:
                ports = espressif_ports()
            except Exception:
                ports = []
            present = dict(ports)
            for dev in list(self.not_listener):
                if self.not_listener[dev] != present.get(dev):
                    del self.not_listener[dev]
            skip = self.exclude()
            for dev, serial_number in ports:
                if dev in self.not_listener or dev in skip or dev == self.port or self._stop.is_set():
                    continue
                ser, definite = self._probe(dev, _L)
                if ser is not None:
                    self.listener, self.listener_port = ser, dev
                    log.info("radio listener on %s", dev)
                    self.notify("radio.listener", {"port": dev})
                    return
                if definite:
                    self.not_listener[dev] = serial_number
        self._stop.wait(SCAN_S)

    def _read_loop(self) -> None:
        buf, next_roll = b"", time.monotonic() + 1
        heard = time.monotonic()
        while not self._stop.is_set():
            if self.ser is None:
                buf = b""
                self._find()
                heard = time.monotonic()
                continue
            try:
                data = self.ser.read(self.ser.in_waiting or 1)  # returns at the first byte, or after 50 ms
                if data:
                    heard = time.monotonic()
                elif time.monotonic() - heard > SILENT_S:
                    # seen on the bench: the port open, the hub fine, nothing coming any more; a reopen gets it back
                    raise OSError(f"nothing from the hub for {SILENT_S:.0f} s")
            except Exception as e:  # unplugged, or its USB link stuck
                port = self.port
                self._close()
                log.warning("radio hub %s lost: %s", port, e)
                self.notify("radio.hub", {"port": None, "lost": port})
                continue
            now = time.monotonic()
            buf += data
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                self._line(raw.decode(errors="replace").strip(), now)
            if now >= next_roll:
                next_roll = now + 1
                with self.lock:
                    for c in list(self.streams.values()) + list(self.taken.values()):
                        c.roll()
                if now - self.cu_used < JOURNAL_IDLE_S:
                    lines, self._cu_lines = self._cu_lines, 0
                    self.journal.hello(lines > 0)

    def _line(self, text: str, now: float, hub: int = 0) -> None:
        """A line of the hub (0) or of the listener (1)."""
        with self.merge_lock:
            self._line_merged(text, now, hub)

    def _line_merged(self, text: str, now: float, hub: int) -> None:
        if text.startswith("O,"):
            if not hub:
                self.replies.put(text)
            return
        if text.startswith("S,"):  # the session and number of the CU packet in this hub's next C line
            try:
                tag = int(text[2:], 16)
            except ValueError:
                return
            self._cu_tag[hub] = (tag >> 16, tag & 0xFFFF)
            return
        if text.startswith("C,"):  # bytes from the CU's serial port, through its node (node 0)
            tag = self._cu_tag.pop(hub, None)
            try:
                data = bytes.fromhex(text[2:])
            except ValueError:
                return
            self.heard(0, now)
            if tag is None:
                if hub:  # only numbered packets can be told from the hub's own
                    return
            else:  # once, and never one older than the last taken: the bytes stay in the CU's order
                last = self._cu_last
                if last is not None and last[0] == tag[0] and (last[1] - tag[1]) & 0xFFFF < 0x8000:
                    return
                self._cu_last = tag
            self._cu_lines += 1
            if (rx := self.cu_rx) is not None:
                rx.put(data)
            return
        if text.startswith("J,"):  # a journal packet of the CU node: its crossings, kept until acknowledged
            try:
                data = bytes.fromhex(text[2:])
            except ValueError:
                return
            self.heard(0, now)
            self.journal.packet(data, now)
            return
        if text.startswith("Q,"):  # that hub's last second of one node: packets, recovered, lost, signal
            try:
                node, packets, recovered, lost, rssi = (int(x) for x in text[2:].split(","))
            except ValueError:
                return
            with self.lock:
                self.quality[hub, node] = {"packets_s": packets, "recovered_s": recovered, "lost_s": lost,
                                           "rssi": rssi or None, "at": now}
            return
        if text.startswith(("R,", "V,", "P,")):  # for the recordings, with the hub it is from: how strongly it heard a
            self._forward(now, f"{text[0]},{hub},{text[2:]}")  # packet, a car's vitals, the channel of a packet
            return
        if text.startswith(("I,", "N,")):  # a sample, or a number that has none: the car runs, its sensor does not answer
            f = text.split(",", 4)
            try:
                node, seq, t_us = int(f[1]), int(f[2]), int(f[3])
            except (IndexError, ValueError):
                return
            if not self.merge.take(node, seq, t_us):
                return  # the other hub's copy
            sample = text[0] == "I"  # (the other kind is no loss, and no sample: a mute sensor shows 0 Hz)
            with self.lock:
                self.streams.setdefault(node, _Counts()).packet(seq, sample)
                self.taken.setdefault((hub, node), _Counts()).n += sample
            self.heard(node, now)
        elif hub:
            if m := _L.match(text):
                self.listener_hist.append((int(m.group(1)), int(m.group(2))))
            return
        elif m := _H.match(text):
            self.hub_hist.append((int(m.group(1)), int(m.group(2))))
        else:
            if text.startswith("#") and (m := re.search(r"channel (\d+)", text)):
                self.channel = int(m.group(1))
            return
        self._forward(now, text)

    def _forward(self, now: float, text: str) -> None:
        if self.forward:
            with self.lock:
                first = not self.lines
                self.lines.append((round(now, 4), text))
            if first:
                self.on_lines()

    def _by_id(self, nid: int) -> str | None:
        """The MAC the hub sends number `nid` to: the freshest device with it (lock held)."""
        found = [(d["seen"], mac) for mac, d in self.devices.items() if d["id"] == nid]
        return max(found)[1] if found else None

    def heard(self, nid: int, now: float | None = None) -> None:
        with self.lock:
            if (mac := self._by_id(nid)) is not None:
                self.devices[mac]["seen"] = time.monotonic() if now is None else now

    def take_lines(self) -> list[tuple[float, str]]:
        with self.lock:
            lines, self.lines = self.lines, []
        return lines

    def _find(self) -> None:
        try:
            ports = espressif_ports()
        except Exception as e:  # pyserial missing or system error
            log.debug("radio: no port list: %s", e)
            ports = []
        present = dict(ports)
        for dev in list(self.not_hub):
            if self.not_hub[dev] != present.get(dev):  # unplugged or another board: look at it again
                del self.not_hub[dev]
        skip = self.exclude()
        for dev, serial_number in ports:
            if dev in self.not_hub or dev in skip or self._stop.is_set():
                continue
            ser, definite = self._probe(dev)
            if ser is not None:
                with self.lock:
                    self.ser, self.port, self.hub_key = ser, dev, serial_number or dev
                log.info("radio hub on %s", dev)
                self.notify("radio.hub", {"port": dev})
                return
            if definite and (serial_number or dev) != self.hub_key:  # a hub that stays stuck is tried again
                self.not_hub[dev] = serial_number
        self._stop.wait(SCAN_S)

    def _probe(self, dev: str, health: re.Pattern = _H) -> tuple[Any, bool]:
        """(the open port, True) if `dev` is the hub; (None, True) if it read 2.5 s without an H line; (None, False)
        if it could not tell (busy, or gone while reading: a C3 re-enumerating), to look at it again later.
        `health`: the line looked for (`_L`: a listener's)."""
        import serial

        try:
            ser = serial.Serial(dev, BAUD, timeout=0.05, exclusive=True)
        except (OSError, ValueError, serial.SerialException):
            return None, False  # someone else has it (a flash in progress, the imu add-on's --serial)
        buf, end = b"", time.monotonic() + PROBE_S
        try:
            while time.monotonic() < end and not self._stop.is_set():
                *lines, buf = (buf + ser.read(ser.in_waiting or 1)).split(b"\n")
                for raw in lines:
                    text = raw.decode(errors="replace").strip()
                    if text.startswith("#") and (m := re.search(r"channel (\d+)", text)):
                        self.channel = int(m.group(1))
                    if health.match(text):
                        if (health is _L) in self.measure:
                            ser.write(b"P,1\n")
                        return ser, True
                buf = buf[-200:]
        except Exception:
            definite = False
        else:
            definite = not self._stop.is_set()
        try:
            ser.close()
        except Exception:
            pass
        return None, definite

    def _work_loop(self) -> None:
        while not self._stop.is_set():
            if self.ser is not None and self.jobs.empty():
                self._poll()
            try:
                fn, fut = self.jobs.get(timeout=POLL_S)
            except queue.Empty:
                continue
            if fut is not None and not self._stop.is_set() and fut.set_running_or_notify_cancel():
                try:
                    fut.set_result(fn(self.relay))
                except Exception as e:
                    fut.set_exception(e)

    def _poll(self) -> None:
        try:
            listing = self.relay.nodes()
        except ota.OtaError:
            return
        self._merge(listing)

    def _merge(self, listing: dict[int, tuple[str, dict[str, str]]]) -> None:
        """The hub's list into the devices: same number, it is news; another number, only if fresher."""
        now = time.monotonic()
        with self.lock:
            for nid, (mac, info) in listing.items():
                try:
                    seen = now - int(info.pop("seen", "0")) / 1000
                except ValueError:
                    seen = now
                d = self.devices.get(mac)
                if d is None:
                    self.devices[mac] = {"id": nid, "seen": seen, "info": info}
                elif nid == d["id"] or seen > d["seen"]:
                    d.update(id=nid, seen=max(seen, d["seen"]) if nid == d["id"] else seen, info=info or d["info"])

    def submit(self, fn: Callable[[_Relay], Any]) -> Future:
        fut: Future = Future()
        self.jobs.put((fn, fut))
        return fut

    # ------------------------------------------------------------ what the ops ask

    def _node(self, node: Any) -> tuple[str, dict[str, Any]]:
        """(MAC, device) of number `node`, the one the hub talks to."""
        if self.ser is None:
            raise OpError("no radio hub: plug the hub (the ESP32 on USB) in")
        if not isinstance(node, int) or isinstance(node, bool):
            raise OpError("node: a number, 0 = the CU, 1..8 = the cars")
        with self.lock:
            mac = self._by_id(node)
            d = None if mac is None else {**self.devices[mac], "info": dict(self.devices[mac]["info"])}
        if d is None:
            raise OpError(f"no node {node} in the hub's list")
        return mac, d

    def busy(self) -> bool:
        return any(u["stage"] in ACTIVE for u in list(self.updates.values()))

    def update(self, node: Any, image_id: str | None = None) -> dict[str, Any]:
        """Queues an update of `node` (to the newest image of its kind by default); progress in `state()`."""
        mac, n = self._node(node)
        role = (n["info"].get("RLROLE") or "").rstrip(";") or None
        image = self.images.get(image_id) if image_id else self.images.latest(role)
        if image is None:
            raise OpError(f"no image {image_id}" if image_id else
                          f"no image for node {node} ({role or 'kind unknown'}): import or build one first")
        if image.role != role:
            raise OpError(f"this is a {image.role} image, node {node} is a {role or 'device of unknown kind'}")
        if (self.updates.get(mac) or {}).get("stage") in ACTIVE:
            raise OpError(f"node {node} is already being updated")
        status = {"node": node, "mac": mac, "image": image.id, "built": image.built, "stage": "queued", "done": 0,
                  "total": image.size, "error": None, "started": time.time(), "finished": None}
        self.updates[mac] = status
        if n["id"] == 0:
            self.journal.reset()  # the CU node comes back with another firmware: with the journal or not
        queued = dict(status)  # before the radio's thread has it: it may be sending already when this one goes on
        self.notify("radio.update", queued)
        self.submit(lambda relay: self._run_update(relay, status, image.path))
        return queued

    def _run_update(self, relay: _Relay, st: dict[str, Any], path: Path) -> None:
        node = st["node"]

        def progress(done: int, total: int) -> None:
            st["done"] = done

        def phase(name: str) -> None:
            st["stage"] = name
            self.notify("radio.update", dict(st))

        try:
            info = ota.update(relay, node, path.read_bytes(), progress, phase)
        except (OSError, ota.OtaError) as e:
            st.update(stage="failed", error=str(e))
        else:
            st.update(stage="done", done=st["total"])
            with self.lock:
                if st["mac"] in self.devices:
                    self.devices[st["mac"]].update(info=info, seen=time.monotonic())
        st["finished"] = time.time()
        self.notify("radio.update", dict(st))

    def change(self, node: Any, *, new_id: Any = None, tx_power: Any = None) -> Future:
        """Renumbers `node` or sets its radio power, both kept in the node. A future of its MAC."""
        mac, _ = self._node(node)
        if self.busy():
            raise OpError("an update is under way: wait until it ends")
        if new_id is not None:
            if node == 0:
                raise OpError("node 0 is the CU's: it keeps its number")
            if not isinstance(new_id, int) or isinstance(new_id, bool) or not 1 <= new_id <= 8:
                raise OpError("number: 1 to 8, one per car")
            with self.lock:
                other = any(d["id"] == new_id for m, d in self.devices.items() if m != mac)
            if other:
                raise OpError(f"number {new_id} is another device's: renumber that one first", "radio_id_taken",
                              id=new_id)
        if tx_power is not None:
            if not isinstance(tx_power, (int, float)) or isinstance(tx_power, bool) or not 2 <= tx_power <= 21:
                raise OpError("tx_power: 2 to 21 dBm")
        if new_id is None and tx_power is None:
            raise OpError("give number or tx_power")

        def run(relay: _Relay) -> str:
            if tx_power is not None:
                ota.set_tx(relay, node, float(tx_power))
                with self.lock:
                    self.devices[mac]["info"]["tx"] = f"{float(tx_power):.1f}"
            if new_id is not None and new_id != node:
                ota.set_id(relay, node, new_id)
                with self.lock:  # fresher than the hub's old-number entry from now on
                    self.devices[mac].update(id=new_id, seen=time.monotonic())
                    self.devices[mac]["info"]["id"] = str(new_id)
                # the hub sends to a number only once the node's hello (every 2 s) told it: wait for that, so that
                # what comes next (an update) reaches it
                deadline = time.monotonic() + RENUMBER_S
                while (listing := relay.nodes()).get(new_id, ("",))[0] != mac:
                    if time.monotonic() > deadline:
                        raise ota.OtaError(f"node {node} took number {new_id}, but the hub has not heard it under it "
                                           "yet: check that it is powered")
                    time.sleep(0.5)
                self._merge(listing)
            return mac

        return self.submit(run)

    def cu_node(self) -> dict[str, Any]:
        """The CU's radio link as the CU connection sees it: the hub's port, and the CU node (node 0)."""
        now = time.monotonic()
        with self.lock:
            mac = self._by_id(0)
            seen = None if mac is None else now - self.devices[mac]["seen"]
        return {"hub": self.port if self.ser is not None else None, "node": mac,
                "online": seen is not None and seen < ONLINE_S, "seen_s": None if seen is None else round(seen, 1)}

    def state(self) -> dict[str, Any]:
        now = time.monotonic()
        with self.lock:
            nodes = sorted((d["id"], mac, d["seen"], dict(d["info"])) for mac, d in self.devices.items())
            streams = {nid: (c.rate(), c.loss_pct()) for nid, c in self.streams.items()}
            quality = {k: dict(q) for k, q in self.quality.items() if now - q["at"] < 3}
            taken = {k: c.rate() for k, c in self.taken.items()}
            hub_hist = list(self.hub_hist)
        devices = []
        for nid, mac, seen, info in nodes:
            role = (info.get("RLROLE") or "").rstrip(";") or None
            rate, loss = streams.get(nid, (0.0, None))
            online = now - seen < ONLINE_S
            latest = self.images.latest(role)
            elf, built = info.get("elf"), info.get("built")
            newer = latest is not None and elf is not None and latest.elf != elf and (
                ota.parse_built(built) is None or ota.parse_built(latest.built) is None
                or ota.parse_built(latest.built) >= ota.parse_built(built))
            try:
                tx = float(info["tx"])
            except (KeyError, ValueError):
                tx = None
            devices.append({
                "node": nid, "mac": mac, "role": role, "online": online, "seen_s": round(now - seen, 1),
                "built": built, "elf": elf, "part": info.get("part"), "state": info.get("state"), "tx_power": tx,
                "reset": info.get("rst"),  # why it last booted and its boot count, "W/13" (firmware/esp32/README.md)
                "slot": nid - 1 if role == "imu-node" and nid in CAR_IDS else None,
                "imu_hz": round(rate) if online else 0,
                "loss_pct": loss if online and rate else None, "signal": signal_word(loss) if online and rate else None,
                "update": {"image": latest.id, "built": latest.built, "elf": latest.elf} if newer else None,
                # per hub that heard it in the last seconds: its packets, the samples a later packet brought, those
                # lost for good, its signal (dBm, a listener's only), and the samples it was the first to bring
                "hubs": {HUBS[h]: {**{k: v for k, v in q.items() if k != "at"}, "taken_s": round(taken.get((h, nid), 0.0))}
                         for (h, n), q in sorted(quality.items()) if n == nid},
            })
        hub = None
        if self.ser is not None:
            packets, lost = sum(p for p, _ in hub_hist), sum(lost for _, lost in hub_hist)
            hub = {"port": self.port, "channel": self.channel, "packets_s": round(packets / len(hub_hist)) if hub_hist else 0,
                   "loss_pct": round(100 * lost / (packets + lost), 1) if packets + lost else None,
                   "listener": None, "journal": {"active": self.journal.active, **self.journal.count}}
            if self.listener is not None:
                heard = list(self.listener_hist)
                hub["listener"] = {"port": self.listener_port,
                                   "packets_s": round(sum(p for p, _ in heard) / len(heard)) if heard else 0}
        return {"hub": hub, "devices": devices, "updates": [dict(u) for u in list(self.updates.values())],
                "latest": {role: i.info() for role in {i.role for i in self.images.list()}
                           if (i := self.images.latest(role))},
                "can_build": self.buildable}
