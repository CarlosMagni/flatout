#!/usr/bin/env python3
"""First flash of a hardware 8 Control Unit (CU), through an ST-LINK probe. Read docs/flash-the-cu.md first.

    python3 firmware/hw8/tools/flash.py            looks at the image, the probe and the chip, writes nothing
    python3 firmware/hw8/tools/flash.py --write    erases Carrera's firmware FOR GOOD, then writes ours

It runs ST's STM32_Programmer_CLI, in the version and with the commands that worked on a real CU (2026-12-13), and goes
on only while the chip reads exactly as that one did: on this chip, a change of option bytes that is stored half way
closes it for ever at its next start (ST errata ES0487, 2.2.9). So after an erase that did not finish, the CU stays on
and the erase is run again: it stores every option byte again (deduced, never needed on the real CU). Those commands
were run one by one: this script has only met their recorded answers so far, never a probe
(racelab/tests/test_flash_hw8.py). Standard library only.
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
VERSION = "2.21.0"  # of ST's program. RN0109 says that 2.15 to 2.18 cannot do this erase; nobody has tried another one
PAUSE_S = 2.0
LIMIT_S = 60  # an answer takes 2 s, the erase took 1.3 s
PROTECTED, OPEN = 0xBB, 0xAA  # RDP, the only option byte that changes
# every other option byte of this chip, as read on the real CU before and after its erase
OPTIONS = {
    "BOR_EN": 1, "BORF_LEV": 3, "BORR_LEV": 3, "nRST_STOP": 1, "nRST_STDBY": 1, "nRST_SHDW": 1, "IWDG_SW": 1,
    "IWDG_STOP": 1, "IWDG_STDBY": 1, "WWDG_SW": 1, "RAM_PARITY_CHECK": 1, "nBOOT_SEL": 1, "nBOOT1": 1, "nBOOT0": 1,
    "NRST_MODE": 3, "IRHEN": 1, "PCROP1A_STRT": 0x7F, "PCROP1A_END": 0, "PCROP_RDP": 0, "PCROP1B_STRT": 0x7F,
    "PCROP1B_END": 0, "WRP1A_STRT": 0x1F, "WRP1A_END": 0, "WRP1B_STRT": 0x1F, "WRP1B_END": 0, "BOOT_LOCK": 0,
    "SEC_SIZE": 0}

# a look reads what the chip loaded at its last start, not what is stored: it cannot tell an erase that was cut half way
KEEP_ON = """If an erase was started since the CU was last switched on:
LEAVE THE CU ON, and run this again with --write now.
If not, to use the CU again: unplug the probe, switch the CU off for
10 seconds, then on.
"""
LOOKED = {True: """
All as expected, and nothing was written. The chip is protected.
The CU looks dead because the probe stopped it.
""" + KEEP_ON, False: """
All as expected, and nothing was written. The chip is open: --write only
has to write our firmware.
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
If anything fails from now on: LEAVE THE CU ON, and read the message.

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

If you never started an erase on this CU, stop here. Carrera's firmware
may still be in it, and could be saved first: open an issue on GitHub.
======================================================================
"""
DONE = """
Done: our firmware is in the CU, and was read back.

  1. Switch the CU off. Wait 10 seconds. Switch it on. Without this it stays silent.
  2. About a second later: a short rising tune, two beeps, and the middle lamp stays on.
  3. The track gets its power by itself: keep it empty for this first start.
  4. RaceLab shows version 8400 (System > CU link).
"""
RETRY = """To try again: close the programs that may hold the probe (a web browser
can), unplug the probe's USB plug, wait 5 seconds, plug it in again.
Is the CU on, and do the four wires hold?
"""
STATE = {  # what a stop leaves behind, by what was being done
    "image": "Nothing was done.",
    "look": "This run wrote nothing.\n" + KEEP_ON,
    "erase": """DO NOT SWITCH THE CU OFF, and do not touch the wires: if the change was
stored half way, the chip closes itself for ever at its next start.
While the CU stays on, a new erase stores all of it again.

Unplug the probe's USB plug, wait 5 seconds, plug it in again, then run
the same command again at once. If it asks for REPLACE this time, the
erase had worked: go on.
If it keeps failing: docs/flash-the-cu.md, "When it goes wrong".""",
    "erased": """DO NOT SWITCH THE CU OFF, and do not touch the wires.
ST's program has confirmed the erase: Carrera's firmware is gone, and
the CU stays silent until ours is in.

Unplug the probe's USB plug, wait 5 seconds, plug it in again, then run
the same command again: it only has to write.""",
    "write": """The chip is open and Carrera's firmware is gone: the CU stays silent
until ours is in. This can be repaired.

Unplug the probe's USB plug, wait 5 seconds, plug it in again, then run
the same command again: it only has to write.
If it still fails: switch the CU off for 10 seconds, then on, and try
once more."""}


class Stop(Exception):
    """Something is not as expected: say it, and do nothing more."""


class BadLink(Stop):
    """The probe does not reach the chip, or not well: worth another try."""


def check_image(path: Path) -> str:
    """One line about a first-flash image, else Stop: with a wrong one, the erased CU would stay silent. Only the
    application has a checksum, the bootloader before it has none."""
    if re.search(r"[^\w.-]", path.name):
        raise Stop(f"rename {path.name} to full.bin: ST's program may cut such a name.")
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
    return f"{path.name}, firmware {version.rstrip(bytes(1)).decode()}, {len(data)} bytes, application whole"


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
    """(no error, text) of one command. `shield`: nothing may cut it, not Ctrl+C, nor closing the window, nor LIMIT_S."""
    before = signal.signal(signal.SIGINT, signal.SIG_IGN) if shield else None
    try:
        with tempfile.TemporaryFile() as out:  # a file, not a pipe: it goes on even if this script is killed
            child = subprocess.Popen([*program, *CONNECT, *args], stdin=subprocess.DEVNULL, stdout=out,
                                     stderr=subprocess.STDOUT, start_new_session=True,
                                     env={**os.environ, "LC_ALL": "C"},  # as on the day of the real CU
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                code = child.wait(LIMIT_S)
            except BaseException:
                if not shield:
                    child.kill()
                raise
            out.seek(0)
            raw = out.read().decode("utf-8", "replace")
    except OSError as e:
        raise Stop(f"cannot run {program[0]}: {e}") from None
    except subprocess.TimeoutExpired:
        raise BadLink(f"ST's program has not answered for {LIMIT_S} seconds.") from None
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
    """Read the probe, the chip and its option bytes, twice. True if the chip is protected, False if it is open; Stop if
    anything differs from the real CU."""
    reads = []
    for _ in range(2):
        ok, text = run(program, *LOOK)
        version = re.search(r"STM32CubeProgrammer v(\S+)", text)  # it says so even without a probe
        if not version or version[1] != VERSION:
            raise Stop(f"{program[0]}\nis {'version ' + version[1] if version else 'not what was expected'}. The erase "
                       f"was only done with version {VERSION}\nof STM32CubeProgrammer: install that one, or say where it is:\n"
                       "--programmer PATH/TO/STM32_Programmer_CLI" + errors(text))
        values = dict(re.findall(r"^[ \t]*(\S[^:\n]*?)[ \t]*: (.*?)[ \t]*$", text, re.M))
        reads.append({name: values.get(name, "missing") for name in ("ST-LINK SN", "Device ID", "Flash size", "RDP",
                                                                      *OPTIONS)})
        if not ok or len(reads) == 2:
            for label, name in (("Probe", "Board"), ("Its firmware", "ST-LINK FW"), ("Voltage", "Voltage"),
                                ("Chip", "Device name"), ("Memory", "Flash size"), ("Protection", "RDP")):
                if name in values:
                    print(f"  {label:<13} {values[name]}")
        if not ok:
            raise BadLink("the probe cannot read the chip." + errors(text))
    chip = reads[1]
    if chip["Device ID"] != "0x466" or chip["Flash size"] != "32 KBytes":
        raise Stop("this is not the chip of a hardware 8 CU (STM32G031, 0x466, 32 KBytes).\n"
                   "Is another ST-LINK, Nucleo or Discovery board plugged into the computer?\nUnplug it, and look again.")
    volts = re.fullmatch(r"(\d+)[.,](\d+) ?V", values.get("Voltage", ""))  # a comma on a French or German computer
    if not volts:
        raise BadLink("the probe gives no clear voltage.")
    volts = float(f"{volts[1]}.{volts[2]}")
    if not 3.1 <= volts <= 3.5:
        raise BadLink(f"the probe sees {volts:.2f} V on the 3.3 V wire. It must see about 3.3 V.")
    probe = re.match(r"V3J(\d+)", values.get("ST-LINK FW", ""))
    if not probe or int(probe[1]) < 16:
        raise Stop("the probe must be an STLINK-V3SET, with its own firmware V3J16 or\n"
                   "higher. Every erase tried with V3J15 failed: update the probe.")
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
        program = program or [os.path.abspath(args.programmer or find_programmer())]
        if known:
            os.chdir(args.image.parent)  # ST's program only gets "full.bin": users told ST that it cuts paths at a space
        doing = "look"
        print("Looking at the chip, twice...", flush=True)
        protected = look(program)
        if not args.write:
            print(LOOKED[protected])
            return 0
        print(WARNING if protected else WARNING_OPEN)
        if not confirmed("ERASE CARRERA FIRMWARE" if protected else "REPLACE"):
            raise Stop("the sentence was not typed.")
        if protected:
            doing = "erase"
            print("Erasing. Hands off until the next message, a minute at most...", flush=True)
            ok, text = run(program, *ERASE, shield=True)
            if not ok or "Option Bytes successfully programmed" not in text:
                raise Stop("the erase did not finish." + errors(text))
            doing = "erased"
            if look(program):
                doing = "erase"
                raise Stop("the chip still reads as protected.")
        doing = "write"
        print("The chip is open. Writing our firmware...", flush=True)
        ok, text = run(program, "-w", args.image.name, "0x08000000", "-v")
        if not ok or "Download verified successfully" not in text:
            raise Stop("the image is not written, or not read back the same." + errors(text))
    except (Stop, KeyboardInterrupt) as e:
        print(f"\nSTOP: {str(e) or 'interrupted.'}\n")
        print(STATE[doing])
        if isinstance(e, BadLink) and doing == "look":
            print(RETRY)
        return 1
    print(DONE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
