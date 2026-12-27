#!/usr/bin/env python3
"""First flash of a hardware 8 Control Unit (CU), through an ST-LINK probe. Read docs/flash-the-cu.md first.

    python3 firmware/hw8/tools/flash.py            looks at the image, the probe and the chip, writes nothing
    python3 firmware/hw8/tools/flash.py --write    erases Carrera's firmware FOR GOOD, then writes ours

It runs ST's STM32_Programmer_CLI with the commands that worked on a real CU (2026-12-13, version 2.21.0) and no other,
and goes on only while the chip reads exactly as that one did: on this chip, a change of option bytes that fails half
way can close it for ever (ST errata ES0487, 2.2.9). Those commands were run one by one: this script has only met their
recorded answers so far, never a probe (racelab/tests/test_flash_hw8.py). Standard library only.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

from make_image import APP, CRC, DEFS, HDR, SETTINGS

IMAGE = Path(__file__).resolve().parents[1] / "build" / "full.bin"
CONNECT = ("-c", "port=SWD", "mode=NORMAL", "freq=4000")  # "under reset" never connected; freq: the program says 3300
LOOK = ("-ob", "displ")
ERASE = ("-ob", "RDP=0xAA")  # protection level 1 -> 0: the chip erases itself
PAUSE_S = 2.0
PROTECTED, OPEN = 0xBB, 0xAA  # RDP, the only option byte that changes
# every other option byte of this chip, as read on the real CU before and after its erase
OPTIONS = {
    "BOR_EN": 1, "BORF_LEV": 3, "BORR_LEV": 3, "nRST_STOP": 1, "nRST_STDBY": 1, "nRST_SHDW": 1, "IWDG_SW": 1,
    "IWDG_STOP": 1, "IWDG_STDBY": 1, "WWDG_SW": 1, "RAM_PARITY_CHECK": 1, "nBOOT_SEL": 1, "nBOOT1": 1, "nBOOT0": 1,
    "NRST_MODE": 3, "IRHEN": 1, "PCROP1A_STRT": 0x7F, "PCROP1A_END": 0, "PCROP_RDP": 0, "PCROP1B_STRT": 0x7F,
    "PCROP1B_END": 0, "WRP1A_STRT": 0x1F, "WRP1A_END": 0, "WRP1B_STRT": 0x1F, "WRP1B_END": 0, "BOOT_LOCK": 0,
    "SEC_SIZE": 0}

LOOKED = {True: """
All as expected, and nothing was written: Carrera's firmware is still in the CU.
The CU looks dead because the probe stopped it. To use it again: unplug the probe, switch the CU off for 10 seconds,
then on. To go on: docs/flash-the-cu.md
""", False: """
All as expected, and nothing was written. The chip is open: --write only has to write our firmware.
"""}
WARNING = """
======================================================================
THIS ERASES CARRERA'S FIRMWARE FOR GOOD. THERE IS NO WAY BACK.

You lose:
  - Carrera's firmware and the settings of this CU. The chip lets
    nobody save them first, and we know of no copy anywhere.
  - with wired controllers: lane changes, pairing, refuelling.
    Their throttle was never tried.
  - Carrera's lap counter. Check Lanes were never tried.
  - most likely the warranty.

If the CU loses its power during the next seconds, its chip can close
itself for ever. The CU is then dead, and no program repairs it.

Before you go on:
  - the CU is on, with its own power supply and no car on the track;
  - the wires hold by themselves, and none goes to NRST;
  - the probe is plugged into the computer itself, not into a hub.
======================================================================
"""
WARNING_OPEN = """
======================================================================
The chip is already open: there is no protection left to remove.
What is in it now will be replaced by our firmware.

If you never erased this CU yourself, stop here. Carrera's firmware may
still be in it, and could be saved first: open an issue on GitHub.
======================================================================
"""
DONE = """
Done: our firmware is in the CU, and was read back.

  1. Switch the CU off. Wait 10 seconds. Switch it on. Without this it stays silent.
  2. About a second later: a short rising tune, two beeps, and the middle lamp stays on.
  3. The track gets its power by itself: keep it empty for this first start.
  4. RaceLab shows version 8400 (System > CU link).
"""
RETRY = """Check that the CU is on and that the four wires hold. Close the programs that may hold the probe (a web browser can).
Unplug the probe's USB plug, plug it in again, then run this again.
"""
STATE = {  # what a stop leaves behind, by what was being done
    "image": "Nothing was done.",
    "look": "This run wrote nothing. To use the CU again: unplug the probe, switch the CU off for 10 seconds, then on.\n"
            "One exception: after an erase that did not finish, leave it on and read \"When it goes wrong\" in the guide.",
    "erase": "DO NOT SWITCH THE CU OFF, and do not touch the wires.\n"
             "Unplug the probe's USB plug, wait 5 seconds, plug it in again, then run this again without --write: it says\n"
             "whether Carrera's firmware is still there. The three times this happened to us, it was.",
    "write": "The chip is open and Carrera's firmware is gone: the CU stays silent until ours is in. This can be repaired.\n"
             "Unplug the probe's USB plug, plug it in again, then run the same command again: it only has to write.\n"
             "If it still fails: switch the CU off for 10 seconds, then on, and try once more."}


class Stop(Exception):
    """Something is not as expected: say it, and do nothing more."""


class BadLink(Stop):
    """The probe does not reach the chip, or not well: worth another try."""


def check_image(path: Path) -> str:
    """One line about a whole first-flash image, else Stop: with a wrong one, the erased CU would stay silent."""
    try:
        data = path.read_bytes()
    except OSError:
        raise Stop(f"no image at {path}. docs/flash-the-cu.md says how to build it.") from None
    app = data[APP:]
    try:
        stack, start = struct.unpack_from("<II", data)
        magic, length, crc, version = struct.unpack_from("<III8s", app, HDR)
    except struct.error:
        magic = None
    if (magic != DEFS["IMAGE_MAGIC"] or length != len(app) or len(data) > SETTINGS
            or crc != zlib.crc32(app[CRC + 4:], zlib.crc32(app[:CRC]))
            or stack >> 16 != 0x2000 or not DEFS["BOOT_START"] < start < DEFS["APP_START"]):
        raise Stop(f"{path} is not a whole first-flash image. The right file is full.bin, not app.bin nor app.HMF.")
    return f"{path.name}, firmware {version.rstrip(bytes(1)).decode()}, {len(data)} bytes, whole"


def find_programmer(roots: tuple = (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), "/Applications",
                                   "/usr/local", "/opt", Path.home())) -> str:
    """ST's command line program: in the PATH, else where its installer puts it."""
    found = shutil.which("STM32_Programmer_CLI")
    for root in filter(None, roots):
        for inside in ("bin", "STM32CubeProgrammer.app/Contents/*/bin"):
            found = found or next(Path(root).glob(
                f"STMicroelectronics/STM32Cube/STM32CubeProgrammer*/{inside}/STM32_Programmer_CLI*"), None)
    if not found:
        raise Stop("STM32CubeProgrammer is not found. Install it from st.com, or say where its command line program is:\n"
                   "--programmer PATH/TO/STM32_Programmer_CLI")
    return str(found)


def run(program: list[str], *args: str, shield: bool = False) -> tuple[bool, str]:
    """(no error, text) of one command. `shield`: neither Ctrl+C nor closing the window may cut it."""
    before = signal.signal(signal.SIGINT, signal.SIG_IGN) if shield else None
    try:
        with tempfile.TemporaryFile() as out:  # a file, not a pipe: it goes on even if this script is killed
            code = subprocess.run([*program, *CONNECT, *args], stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=subprocess.STDOUT, start_new_session=True,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
            out.seek(0)
            raw = out.read().decode("utf-8", "replace")
    except OSError as e:
        raise Stop(f"cannot run {program[0]}: {e}") from None
    finally:
        if shield:
            signal.signal(signal.SIGINT, before)
    time.sleep(PAUSE_S)
    text = re.sub(r"\x1b\[[0-9;]*m", "", raw).replace("\r", "\n")
    return code == 0 and not re.search(r"\berror\b", text, re.I), text


def errors(text: str) -> str:
    lines = dict.fromkeys(line.strip() for line in text.splitlines() if re.search(r"\berror\b", line, re.I))
    return "".join(f"\n  {line}" for line in list(lines)[-5:])


def look(program: list[str]) -> bool:
    """Read the probe, the chip and its option bytes, twice. True if Carrera's protection is on, False if the chip is
    open; Stop if anything differs from the real CU."""
    reads = []
    for _ in range(2):
        ok, text = run(program, *LOOK)
        values = dict(re.findall(r"^[ \t]*(\S[^:\n]*?)[ \t]*: (.*?)[ \t]*$", text, re.M))
        reads.append({name: values.get(name, "missing") for name in ("Device ID", "Flash size", "RDP", *OPTIONS)})
        if not ok or len(reads) == 2:
            for label, name in (("Probe", "Board"), ("Its firmware", "ST-LINK FW"), ("Voltage", "Voltage"),
                                ("Chip", "Device name"), ("Memory", "Flash size"), ("Protection", "RDP")):
                if name in values:
                    print(f"  {label:<13} {values[name]}")
        if not ok:
            raise BadLink("the probe cannot read the chip." + errors(text))
    chip = reads[1]
    if chip["Device ID"] != "0x466" or chip["Flash size"] != "32 KBytes":
        raise Stop("this is not the chip of a hardware 8 CU (STM32G031, 0x466, 32 KBytes).")
    volts = float((re.match(r"[\d.]+", values.get("Voltage", "")) or ["0"])[0])
    if not 3.1 <= volts <= 3.5:
        raise BadLink(f"the probe sees {volts:.2f} V on the 3.3 V wire. It must see about 3.3 V.")
    old = re.match(r"V3J(\d+)", values.get("ST-LINK FW", ""))
    if old and int(old[1]) < 16:
        raise Stop("the probe's own firmware is older than V3J16. Every erase tried with V3J15 failed: update the probe.")
    wanted = {**{name: {value} for name, value in OPTIONS.items()}, "RDP": {PROTECTED, OPEN}}
    odd = [f"\n  {name} : {chip[name]}" for name, good in wanted.items()
           if not (hexa := re.match(r"0x[0-9A-Fa-f]+", chip[name])) or int(hexa[0], 16) not in good]
    if odd:
        raise Stop("this chip is not set like the one we know. Do not go on, open an issue on GitHub with this:"
                   + "".join(odd))
    if reads[0] != chip:
        raise BadLink("two reads in a row differ.")
    return int(chip["RDP"][:4], 16) == PROTECTED


def confirmed(phrase: str) -> bool:
    try:
        return input(f"Type {phrase} to go on, anything else to stop: ").strip() == phrase
    except EOFError:
        return False


def main(argv: list[str] | None = None, program: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="First flash of a hardware 8 CU. Read docs/flash-the-cu.md first.")
    ap.add_argument("image", nargs="?", type=Path, default=IMAGE, help="first-flash image (default: %(default)s)")
    ap.add_argument("--write", action="store_true", help="erase Carrera's firmware for good, then write the image")
    ap.add_argument("--programmer", metavar="PATH", help="STM32_Programmer_CLI, when it is not found by itself")
    args = ap.parse_args(argv)
    doing = "image"
    try:
        known = args.write or args.image != IMAGE or IMAGE.exists()
        print(f"  {'Image':<13} {check_image(args.image) if known else 'none yet, see docs/flash-the-cu.md'}")
        program = program or [args.programmer or find_programmer()]
        doing = "look"
        print("Looking at the chip, twice...", flush=True)
        protected = look(program)
        if not args.write:
            print(LOOKED[protected])
            return 0
        print(WARNING if protected else WARNING_OPEN)
        if not confirmed("ERASE CARRERA FIRMWARE" if protected else "REPLACE"):
            print("Stopped, nothing was written. Switch the CU off for 10 seconds, then on.")
            return 1
        if protected:
            doing = "erase"
            print("Erasing. Hands off until the next message...", flush=True)
            ok, text = run(program, *ERASE, shield=True)
            if not ok or "Option Bytes successfully programmed" not in text:
                raise Stop("the erase did not finish." + errors(text))
            if look(program):
                raise Stop("the protection is still there: Carrera's firmware was not erased.")
        doing = "write"
        print("The chip is open. Writing our firmware...", flush=True)
        ok, text = run(program, "-w", str(args.image), "0x08000000", "-v")
        if not ok or "Download verified successfully" not in text:
            raise Stop("the image is not written, or not read back the same." + errors(text))
    except (Stop, KeyboardInterrupt) as e:
        print(f"\nSTOP: {str(e) or 'interrupted.'}\n")
        if isinstance(e, BadLink) and doing == "look":
            print(RETRY)
        print(STATE[doing])
        return 1
    print(DONE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
