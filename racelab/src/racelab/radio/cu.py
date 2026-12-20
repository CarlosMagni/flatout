"""The CU's serial protocol over the radio: RaceLab -> hub (USB) -> ESP-NOW -> the CU node (node 0) -> the CU.

A carreralib Connection for the CU link (cu/link.py), on the hub's port that `Radio` already owns: a request is
one `C,<hex>` line (one radio packet, a whole frame: firmware/esp32/README.md, "The CU node"), the reply is the
bytes of the `C,` lines that come back, up to its `$`. The CU node is a transparent bridge, so everything the
cable does passes: the echoed letter, the `$`, the bootloader's `GB` / `E` lines.

The radio loses packets and nothing here resends: a lost request or reply is a TimeoutError, and the link asks
again, as on a cable. What a timeout leaves behind (half a reply) is dropped; a whole reply that comes late stays
for the link, which sorts it by its letter (cu/link.py, "radio").
"""

from __future__ import annotations

import queue
import time

from carreralib.connection import Connection, ConnectionError, TimeoutError

from . import Radio

MAX_FRAME = 240  # bytes in one `C,` line: one radio packet, a frame whole or not at all


class RadioConnection(Connection):
    max_fwu_block_size = None  # whole `E` lines, as on a cable (no 18-byte F blocks)

    def __init__(self, radio: Radio, timeout: float = 0.25):
        self._radio = None  # for close() if what follows raises
        if radio.ser is None:
            raise ConnectionError("no radio hub: plug the hub (the ESP32 on USB) in")
        radio.cu_used = time.monotonic()  # the journal's hello goes on while the CU link is wanted
        self.journal = radio.journal  # the crossings the CU node keeps until acknowledged (radio/journal.py)
        if radio.cu_node()["node"] is None:
            raise ConnectionError("the CU's radio node is not heard: is the CU powered on, within range?")
        self.timeout = timeout  # the link shortens it to follow the round trips it measures
        self._buf = bytearray()
        self._rx: queue.Queue[bytes] = queue.Queue()  # fresh: nothing from before this connection
        self._radio = radio
        radio.cu_rx = self._rx

    def close(self):
        radio = self._radio
        if radio is not None and radio.cu_rx is self._rx:
            radio.cu_rx = None

    def send(self, buf, offset=0, size=None):
        frame = b'"' + bytes(buf)[offset:None if size is None else offset + size] + b"$"
        if len(frame) > MAX_FRAME:
            raise ValueError(f"frame too long for one radio packet ({len(frame)} bytes, {MAX_FRAME} at most)")
        radio = self._radio
        ser = radio.ser
        if ser is None:
            raise ConnectionError("radio hub lost")
        radio.cu_used = time.monotonic()
        try:
            with radio.wlock:
                ser.write(b"C," + frame.hex().encode() + b"\n")
        except Exception as e:  # unplugged
            raise ConnectionError(f"radio hub: {e}") from None

    def recv(self, maxlength=None):
        """The next message, without its `$` (a refusal `#` ends one too, as on a cable: b"" if it stands alone)."""
        deadline = time.monotonic() + self.timeout
        while True:
            for i, c in enumerate(self._buf):
                if c in b"$#":
                    msg, self._buf = bytes(self._buf[:i]), self._buf[i + 1:]
                    # a `$` alone is the tail of a reply whose head was lost or dropped at a timeout (the echoed letter
                    # of a parameter command goes in a packet of its own): late, never a refusal. Read as b"", the
                    # refusal, it turned the bots off (2026-12-20)
                    return msg if msg or c == ord("#") else b"$"
            if self._radio.ser is None:
                raise ConnectionError("radio hub lost")
            try:
                self._buf += self._rx.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                self._buf.clear()  # half a reply whose end was lost: not the start of the next one
                raise TimeoutError("no reply from the CU over the radio") from None
