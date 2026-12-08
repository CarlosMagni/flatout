#!/usr/bin/env python3
"""Drive the stock V339 CU firmware running in simavr (cu_emu.c, in Docker) from Python.

    .venv/bin/python firmware/emu/emu.py      # self-check: boot, version, one C frame on the rails

    with Emulator() as emu:                    # boots the CU (firmware/build/v339-stock.bin)
        cu = ControlUnit(EmuConnection(emu))   # carreralib, as RaceLab uses it
        cu.version()                           # '5339'
        cu.setctl([8, None, None, None, None, None])
        emu.run(100)                           # 100 ms of emulated time
        emu.words                              # decoded rail words (dicts, t in ms)

Emulated time only advances in run() and in EmuConnection.recv() (which runs the CU until
it has answered): a test is deterministic and its timings are the firmware's.
"""
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from carreralib import connection as cn

HERE = Path(__file__).resolve().parent
IMAGE = HERE.parent / "build" / "v339-stock.bin"
SOURCES = ("Dockerfile", "cu_emu.c", "simavr.patch")
BOOT_MS = 1000  # reset -> state 5 (race idle): state 0 waits delay_ticks 0x21 (~0.5 s)
SLOT_ORDER = (0, 4, 1, 5, 2, 8, 3, 6, 7, 9)  # word ids of the rail cycle (cycle_next_table)


def docker_tag():
    h = hashlib.sha256()
    for name in SOURCES:
        h.update((HERE / name).read_bytes())
    return "flatout-cu-emu:" + h.hexdigest()[:12]


def unavailable(image=IMAGE):
    """Why the emulator cannot run here (None if it can)."""
    if not Path(image).is_file():
        return "%s missing: run python3 firmware/build.py" % image
    if not shutil.which("docker"):
        return "docker not installed"
    try:
        if subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          timeout=20).returncode:
            return "docker daemon not running"
    except subprocess.TimeoutExpired:
        return "docker daemon not answering"
    return None


def adc_mv(level):
    """ADC voltage (mV, AREF 5 V) that adc_to_throttle_level() reads as throttle `level` 0..15."""
    return 0 if level == 0 else round((0x1E + 16 * level + 8) * 5000 / 1023)


class Emulator:
    def __init__(self, image=IMAGE, boot_ms=BOOT_MS):
        tag = docker_tag()
        if subprocess.run(["docker", "image", "inspect", tag], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode:
            subprocess.run(["docker", "build", "-q", "-t", tag, str(HERE)], check=True,
                           stdout=subprocess.DEVNULL)
        image = Path(image).resolve()
        self.proc = subprocess.Popen(
            ["docker", "run", "--rm", "-i", "-v", "%s:/fw:ro" % image.parent, tag, "/fw/" + image.name],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, universal_newlines=True, bufsize=1)
        self.t = 0.0       # emulated time, ms
        self.words = []    # {"t": ms, "bits", "raw"[, "addr", "thr", "sw", "ta"]}
        self.serial = []   # (t ms, byte) written by the CU
        self.unread = bytearray()  # CU bytes not yet returned by EmuConnection.recv
        if boot_ms:
            self.run(boot_ms)

    def _cmd(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        for out in self.proc.stdout:
            msg = json.loads(out)
            if "sync" in msg:
                self.t = msg["sync"] / 1000
                return msg
            if "mem" in msg:
                return msg
            if "crash" in msg:
                raise RuntimeError("the emulated CPU stopped at PC 0x%04x" % msg["crash"])
            if "error" in msg:
                raise ValueError("%s: %r" % (msg["error"], line))
            msg["t"] /= 1000
            if "tx" in msg:
                self.serial.append((msg["t"], msg["tx"]))
                self.unread.append(msg["tx"])
            elif "bits" in msg:
                self.words.append(msg)
        raise RuntimeError("cu_emu exited (code %s)" % self.proc.wait())

    def run(self, ms, until_reply=False):
        """Run `ms` of emulated time; with until_reply, stop once the CU sent '$' or '#'."""
        self._cmd("run %.3f%s" % (ms * 1000, " reply" if until_reply else ""))

    def send(self, data):
        """Queue raw bytes for the CU's serial input (19200 baud: 0.52 ms per byte)."""
        self.proc.stdin.write("send %s\n" % bytes(data).hex())

    def set_adc(self, channel, mv):
        self.proc.stdin.write("adc %d %d\n" % (channel, mv))

    def set_controller(self, slot, level=0, lane=False):
        """Wired controller of slot 0..3: throttle `level` (ADC channel slot), lane button (PB4+slot)."""
        self.set_adc(slot, adc_mv(level))
        self.proc.stdin.write("pin B%d %d\n" % (4 + slot, 0 if lane else 1))

    def mem(self, addr, n=1):
        """n bytes of SRAM at data address `addr` (the addresses of docs/glossary.md)."""
        return bytes.fromhex(self._cmd("mem %x %d" % (addr, n))["mem"])

    def slot_words(self, slot, since=0.0):
        return [w for w in self.words if w["bits"] == 9 and w.get("addr") == slot and w["t"] >= since]

    def close(self):
        if self.proc.poll() is None:
            self.proc.stdin.write("quit\n")
            self.proc.stdin.close()
            self.proc.wait(10)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class EmuConnection(cn.Connection):
    """carreralib connection to the emulated CU: same framing and answers as SerialConnection."""

    def __init__(self, emu, timeout_ms=200):
        self.emu = emu
        self.timeout_ms = timeout_ms

    def send(self, buf, offset=0, size=None):
        size = len(buf) - offset if size is None else size
        self.emu.send(b'"' + bytes(buf[offset:offset + size]) + b"$")

    def recv(self, maxlength=None):
        emu = self.emu
        deadline = emu.t + self.timeout_ms
        while not any(c in emu.unread for c in b"$#"):
            if emu.t >= deadline:
                raise cn.TimeoutError("no answer from the emulated CU")
            emu.run(deadline - emu.t, until_reply=True)
        end = min(i for i in (emu.unread.find(b"$"), emu.unread.find(b"#")) if i >= 0)
        res = bytes(emu.unread[:end])
        del emu.unread[:end + 1]
        if maxlength is not None and len(res) > maxlength:
            raise cn.BufferTooShort("Buffer too short for data received")
        return res


if __name__ == "__main__":
    from carreralib import ControlUnit

    reason = unavailable()
    if reason:
        raise SystemExit("emulator unavailable: " + reason)
    with Emulator() as emu:
        cu = ControlUnit(EmuConnection(emu))
        version = cu.version()
        assert version == "5339", version
        sent = emu.t
        cu.setctl([None, 9, None, None, None, None], lanes=(1,))
        emu.run(200)
        assert any(w["thr"] == 9 and w["sw"] == 0 for w in emu.slot_words(1, since=sent)), emu.words[-20:]
        print("version", version, "| slot 1 at throttle 9, lane pressed, %.1f ms after the C frame"
              % (emu.slot_words(1, since=sent)[0]["t"] - sent))
