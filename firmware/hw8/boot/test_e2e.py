#!/usr/bin/env python3
"""End-to-end check of the bootloader logic: boot/hexline.c built for the PC (boot/test_host.c)
with a RAM flash, fed with the frames carreralib's fwu_write sends (protocol.pack + serial framing).

Usage: test_e2e.py BOOT_HOST BUILD_DIR
Uses BUILD_DIR/app.HMF + app.bin when present, else a synthetic app through tools/make_image.py.
"""
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]  # flatout/
sys.path[:0] = [str(ROOT / "carreralib/src"), str(ROOT / "firmware/tools"), str(HERE.parent / "tools")]
from carreralib import protocol  # noqa: E402
from hmf import encode_records, hmf_lines  # noqa: E402
import make_image  # noqa: E402

HOST, BUILD = sys.argv[1], Path(sys.argv[2])
FLASH = 0x10000
APP = make_image.APP
BLANK = b"\xff" * FLASH


def frame(payload):  # serial framing (carreralib SerialConnection.send)
    return b'"' + payload + b"$"


def serial(lines):  # fwu_write, max_fwu_block_size None
    return b"".join(frame(protocol.pack(f"c{len(l)}sC", b"E", l)) for l in lines)


def ble(lines, upto=None):  # fwu_write, 18-byte blocks; `upto` blocks only, without the commit
    out = b""
    for line in lines:
        blocks = [line[i:i + 18] for i in range(0, len(line), 18)]
        out += b"".join(frame(protocol.pack(f"cr{len(b)}s", b"F", len(b), b)) for b in blocks[:upto])
        if upto is None:
            out += frame(protocol.pack("cC", b"E"))
    return out


def ble_replies(lines):
    return "".join("F$" * -(-len(line) // 18) + "E$" for line in lines)


def run(stream, flash, size=FLASH, window=False):
    """-> (replies, app valid at the end, flash after); window: model a reset (anti-brick window)"""
    fd, path = tempfile.mkstemp()
    try:
        os.write(fd, flash)
        os.close(fd)
        p = subprocess.run([HOST, path, str(size)] + (["window"] if window else []), input=stream,
                           capture_output=True)
        assert p.returncode in (0, 1), f"boot_host failed ({p.returncode})"
        return p.stdout.decode("latin-1"), p.returncode == 0, Path(path).read_bytes()
    finally:
        os.unlink(path)


def load():
    if (BUILD / "app.HMF").is_file() and (BUILD / "app.bin").is_file():
        print(f"image: {BUILD / 'app.HMF'}")
        lines = [l.encode() for l in hmf_lines(BUILD / "app.HMF")]
        return lines, (BUILD / "app.bin").read_bytes()
    print("image: synthetic (no build/app.HMF)")
    rnd = random.Random(8)
    raw = bytearray(rnd.randbytes(5003))
    raw[make_image.HDR:make_image.HDR + 4] = make_image.DEFS["IMAGE_MAGIC"].to_bytes(4, "little")
    img, records = make_image.make(bytes(raw))
    return [l.strip('"').encode() for l in encode_records(records)], img


def main():
    lines, img = load()
    n = len(lines)
    padded = img + b"\xff" * (-len(img) % 16)
    failures = []

    def check(name, ok):
        print(("ok   " if ok else "FAIL ") + name)
        if not ok:
            failures.append(name)

    def flashed(fl):
        return fl[APP:APP + len(padded)] == padded and fl[:APP] == BLANK[:APP]

    r, valid, good = run(serial(lines), BLANK)
    check("serial: every line E$, reset, app = app.bin", r == "E$" * n + "!" and valid and flashed(good))

    r, valid, fl = run(ble(lines), BLANK)
    check("BLE: F blocks + E0 commit", r == ble_replies(lines) + "!" and valid and flashed(fl))

    k = n // 2
    r, valid, fl = run(serial(lines[:k]) + serial(lines), good)
    check("serial: abort at line %d, restart from line 1" % (k + 1),
          r == "E$" * (k + n) + "!" and valid and flashed(fl))

    stream = ble(lines[:k]) + ble(lines[k:k + 1], upto=2) + b"\0" + ble(lines)
    r, valid, fl = run(stream, good)
    check("BLE: abort inside line %d, link idle, restart" % (k + 1),
          r == ble_replies(lines[:k]) + "F$F$" + ble_replies(lines) + "!" and valid and flashed(fl))

    avr = []
    for a in range(0, 0x140, 16):  # AVR-like image: data from address 0
        rec = [16, a >> 8, a & 0xFF, 0] + [0x0C] * 16
        avr.append(rec + [-sum(rec) & 0xFF])
    avr_lines = [l.strip('"').encode() for l in encode_records(avr + [[0, 0, 0, 1, 0xFF]])]
    r, valid, fl = run(serial(avr_lines), good)
    check("image from address 0 refused, app intact", r == "E!$" * len(avr_lines) and valid and fl == good)

    bad = bytearray(lines[4])
    bad[10] = ord("0") if bad[10] != ord("0") else ord("1")
    r, valid, _ = run(serial(lines[:4] + [bytes(bad)]), good)
    check("corrupted line 5 -> E!$ (app already invalidated)", r == "E$" * 4 + "E!$" and not valid)
    r, valid, fl = run(serial(lines[:4] + [bytes(bad)]) + serial(lines), good)
    check("corrupted line 5, then restart from line 1", r == "E$" * 4 + "E!$" + "E$" * n + "!" and valid and flashed(fl))

    tail = [[16, 0x20, 0x00, 0] + [0] * 16, [16, 0x80, 0x00, 0] + [0] * 16]
    tail_lines = [l.strip('"').encode() for l in encode_records([r + [-sum(r) & 0xFF] for r in tail])]
    r, _, fl = run(serial(tail_lines), good, size=0x8000)
    check("G031C6: record at 0x08008000 refused", r == "E$E!$" and fl[0x8000:] == good[0x8000:])

    def records(recs):
        return [l.strip('"').encode() for l in encode_records([r + [-sum(r) & 0xFF] for r in recs])]

    for size, page in ((0x10000, 0xF800), (0x8000, 0x7800)):
        recs = records([[16, 0x20, 0x00, 0] + [0] * 16, [16, page - 16 >> 8, page - 16 & 0xFF, 0] + [0] * 16,
                        [16, page >> 8, page & 0xFF, 0] + [0] * 16])
        r, _, fl = run(serial(recs), good, size=size)
        check("%d KB: record below the settings page ok, at 0x%08X refused" % (size >> 10, 0x08000000 + page),
              r == "E$E$E!$" and fl[page:page + 16] == good[page:page + 16])

    gb = frame(protocol.pack("ccC", b"G", b"B"))
    r, valid, fl = run(b"", good, window=True)
    check("window: silence -> app started", r == "J" and valid and fl == good)
    r, valid, fl = run(frame(b"?") + frame(b"T22") + b"\0" + gb, good, window=True)
    check("window: ? and T ignored (no #), window over -> app started", r == "J" and fl == good)
    r, valid, fl = run(gb + frame(b"?"), good, window=True)
    check("window: GB -> G$, stays in the bootloader", r == "G$#" and valid and fl == good)
    r, valid, fl = run(frame(b"?") + gb, good, window=True)
    check("window: ? ignored, then GB -> G$, stays", r == "G$" and fl == good)
    r, valid, fl = run(serial(lines), good, window=True)
    check("window: E lines -> update", r == "E$" * n + "!" and valid and flashed(fl))
    r, valid, fl = run(ble(lines[:1]), good, window=True)
    check("window: F block -> stays", r.startswith("F$") and "J" not in r)
    r, valid, _ = run(frame(b"?"), BLANK, window=True)
    check("no valid app: no window, ? -> #", r == "#" and not valid)

    line = lines[0]
    stream = (frame(b"0") + frame(b"?") + frame(protocol.pack("ccC", b"G", b"B")) + frame(b"GB3")
              + frame(b"E" + line + b"X") + frame(b"F" + bytes([19]) + b"0" * 19) + frame(b"E0")
              + frame(b"F" + bytes([4]) + b"012") + b"garbage" + frame(b"T22"))
    r, valid, fl = run(stream, good)
    check("0 ? GB2 GB3 bad-checksum F19 empty-E0 short-F garbage T -> # # G$ G!$ E!$ F!$ E!$ F!$ #",
          r == "##G$G!$E!$F!$E!$F!$#" and valid and fl == good)

    # the Carrera BLE module sends '"' + letter, then waits for the echo before the parameters
    # (bench 2026-12-14): only those 2 bytes in, the echo must already be out
    echoes = [run(b'"' + c, good)[0] for c in (b"G", b"E", b"F")] + [run(b'"G', good, window=True)[0]]
    check("echo: G E F answered at the letter, also in the window", echoes == ["G", "E", "F", "GJ"])

    print(f"{n} lines, app {len(img)} bytes: " + ("all passed" if not failures else f"{len(failures)} FAILED"))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
