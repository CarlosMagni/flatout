#!/usr/bin/env python3
"""App binary -> update image for the hw8 bootloader.

Usage: make_image.py app.raw.bin OUT_PREFIX
  app.raw.bin   objcopy output of build/app.elf (linked at 0x08002000)
  OUT.bin       same, header patched (length, crc): what the bootloader leaves in flash
  OUT.hex       Intel HEX at the real addresses (type-04 record 0x0800), for SWD tools
  OUT.HMF       update file (tools/hmf.py encoding): 16-byte data records whose 16-bit address
                is the offset from 0x08000000 (no type-04, racelab wants equal line lengths),
                last one padded with 0xFF, then the EOF record

Header (include/image.h) at APP_HEADER_OFFSET: magic, length, crc, version.
  length = size of app.raw.bin
  crc    = zlib.crc32 of the binary [0, length) with the 4 bytes of the crc field skipped
"""
import re
import struct
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "tools"))  # firmware/tools/hmf.py
from hmf import decode_records, encode_records  # noqa: E402

DEFS = {k: int(v, 16) for k, v in
        re.findall(r"#define (\w+) (0x[0-9A-Fa-f]+)u", (HERE.parent / "include/image.h").read_text())}
APP = DEFS["APP_START"] - DEFS["BOOT_START"]  # 0x2000
HDR = DEFS["APP_HEADER_OFFSET"]
CRC = HDR + 8
SETTINGS = 0x8000 - 0x800  # last page of a 32 KB G031C6: settings (drivers/settings.c)
APP_MAX = SETTINGS - APP  # one image for both parts (link/app.ld)


def make(raw: bytes):
    """Patched image and its Intel HEX records (addresses = offset from 0x08000000)."""
    img = bytearray(raw)
    if len(img) < HDR + 20 or struct.unpack_from("<I", img, HDR)[0] != DEFS["IMAGE_MAGIC"]:
        sys.exit(f"no image header at offset {HDR:#x} (include/image.h)")
    if len(img) > APP_MAX:
        sys.exit(f"app too large: {len(img)} > {APP_MAX} bytes (it would reach the settings page at {0x08000000 + SETTINGS:#x})")
    struct.pack_into("<I", img, HDR + 4, len(img))
    struct.pack_into("<I", img, CRC, zlib.crc32(img[CRC + 4:], zlib.crc32(img[:CRC])))
    padded = img + b"\xff" * (-len(img) % 16)
    records = []
    for off in range(0, len(padded), 16):
        a = APP + off
        rec = [16, a >> 8, a & 0xFF, 0, *padded[off:off + 16]]
        records.append(rec + [-sum(rec) & 0xFF])
    records.append([0, 0, 0, 1, 0xFF])
    return bytes(img), records


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    img, records = make(Path(sys.argv[1]).read_bytes())
    lines = encode_records(records)
    if decode_records([line.strip('"') for line in lines]) != records:
        sys.exit("HMF round trip through tools/hmf.py failed")
    out = sys.argv[2]
    Path(out + ".bin").write_bytes(img)
    ela = [2, 0, 0, 4, 0x08, 0x00]
    hexrecs = [ela + [-sum(ela) & 0xFF]] + records
    Path(out + ".hex").write_text("".join(":%s\n" % bytes(r).hex().upper() for r in hexrecs))
    Path(out + ".HMF").write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    print(f"{out}.HMF: {len(lines)} lines, app {len(img)} bytes, crc {struct.unpack_from('<I', img, CRC)[0]:08x}")


if __name__ == "__main__":
    main()
