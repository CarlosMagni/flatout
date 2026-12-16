"""python -m pytest tools/test_espnow_ota.py: the parts of tools/espnow_ota.py that need no hardware."""
import struct

import pytest
from espnow_ota import ELF_OFFSET, OtaError, image_elf, image_role, info_fields, parse_reply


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
