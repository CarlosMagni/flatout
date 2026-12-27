"""firmware/hw8/tools/flash.py, the first flash of a hardware 8 CU: what it runs, in which order, and what stops it.

Never a probe: a fake STM32_Programmer_CLI plays the texts of stm32_programmer/, recorded on the real CU on 2026-12-13
(only the probe's serial number is changed). A wrong chip, a closed chip and a bad read-back were never met: their
texts are made from the recorded ones.
"""
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "firmware/hw8/tools"))
import flash  # noqa: E402
import make_image  # noqa: E402

TEXT = {p.stem: p.read_bytes() for p in Path(__file__).with_name("stm32_programmer").glob("*.txt")}
LEVEL_1 = b"0xBB (or any value other than 0xAA and 0xCC: Level 1, read protection)"
STOCK = TEXT["look"]
OPEN = STOCK.replace(LEVEL_1, b"0xAA (Level 0, no protection)")  # the one line that changed on the real CU
NO_PROBE = STOCK[:STOCK.index(b"ST-LINK SN")] + b"Error: No debug probe detected.\n"
CONNECT = "-c port=SWD mode=NORMAL freq=4000 "
LOOK, ERASE, WRITE = (CONNECT + args for args in ("-ob displ", "-ob RDP=0xAA", "-w full.bin 0x08000000 -v"))
# it presses Ctrl+C during the erase, each time
FAKE = """import os, pathlib, signal, sys
here = pathlib.Path(__file__).parent
with open(here / "ran", "a") as f:
    print(*sys.argv[1:], file=f)
if "RDP=0xAA" in sys.argv and os.name != "nt":
    os.kill(os.getppid(), signal.SIGINT)
n = len((here / "ran").read_text().splitlines())
sys.stdout.buffer.write((here / f"{n}.txt").read_bytes())
sys.exit(int((here / f"{n}.code").read_text()))
"""


@pytest.fixture
def image(tmp_path):
    raw = bytearray(512)
    struct.pack_into("<I8x8s", raw, make_image.HDR, make_image.DEFS["IMAGE_MAGIC"], b"8400")
    path = tmp_path / "My RaceLab" / "full.bin"  # ST's program may cut a path at the space: it must not get one
    path.parent.mkdir()
    path.write_bytes(struct.pack("<II", 0x20001FF8, 0x080000C1).ljust(make_image.APP, b"\xff") + make_image.make(raw)[0])
    return path


@pytest.fixture
def play(tmp_path, image, monkeypatch, capsys):
    """play(answers, *options) -> (exit code, commands run, text shown). An answer is a text, or (code, text)."""
    (tmp_path / "fake.py").write_text(FAKE)
    monkeypatch.chdir(tmp_path)  # main() goes to the folder of the image: back at the end of the test
    monkeypatch.setattr(flash, "PAUSE_S", 0)
    monkeypatch.setattr(flash, "find_programmer", lambda: pytest.fail("the real program was looked for"))

    def run(answers, *options, phrase="ERASE CARRERA FIRMWARE"):
        for n, answer in enumerate(answers, 1):
            code, text = answer if isinstance(answer, tuple) else (0, answer)
            (tmp_path / f"{n}.txt").write_bytes(text)
            (tmp_path / f"{n}.code").write_text(str(code))
        monkeypatch.setattr("builtins.input", lambda _: phrase)
        code = flash.main([str(image), *options], program=[sys.executable, str(tmp_path / "fake.py")])
        ran = tmp_path / "ran"
        return code, ran.read_text().splitlines() if ran.exists() else [], capsys.readouterr().out

    return run


@pytest.mark.parametrize("volts", [b"3.25V", b"3,25V"])
def test_it_only_looks_unless_told_to_write(play, volts):
    text = STOCK.replace(b"3.25V", volts)
    code, ran, said = play([text, text])
    assert code == 0 and ran == [LOOK, LOOK]
    assert "The chip is protected" in said and volts.decode() in said and "0000000" not in said


def test_it_erases_checks_and_writes(play, image):
    code, ran, said = play([STOCK, STOCK, TEXT["erase"], OPEN, OPEN, TEXT["write"]], "--write")
    assert code == 0 and ran == [LOOK, LOOK, ERASE, LOOK, LOOK, WRITE] and Path.cwd().samefile(image.parent)
    assert said.index("NO WAY BACK") < said.index("Erasing") < said.index("Wait 10 seconds")


def test_the_usb_lost_during_the_erase_writes_nothing_more(play):
    code, ran, said = play([STOCK, STOCK, (1, TEXT["erase_usb_lost"])], "--write")
    assert code == 1 and ran == [LOOK, LOOK, ERASE] and "failed to reconnect after reset" in said
    assert "DO NOT SWITCH THE CU OFF" in said and "confirmed the erase" not in said


@pytest.mark.parametrize("after, why, confirmed", [
    (STOCK, "still reads as protected", False),
    (OPEN.replace(b"BOOT_LOCK    : 0x0", b"BOOT_LOCK    : 0x1"), "BOOT_LOCK : 0x1", True),
    ((1, NO_PROBE), "No debug probe detected", True)])
def test_an_erase_that_the_chip_does_not_confirm_is_not_followed_by_a_write(play, after, why, confirmed):
    code, ran, said = play([STOCK, STOCK, TEXT["erase"], after, after], "--write")
    assert code == 1 and set(ran[3:]) == {LOOK} and "DO NOT SWITCH THE CU OFF" in said and why in said
    assert ("confirmed the erase" in said) == confirmed


@pytest.mark.parametrize("command, shield", [(flash.LOOK, False), (flash.ERASE, True)])
def test_a_program_that_hangs_is_left_after_a_minute_and_an_erase_is_never_cut(monkeypatch, command, shield):
    class Hung:
        cut = False

        def __init__(self, *args, **options):
            pass

        def wait(self, limit):
            raise subprocess.TimeoutExpired("", limit)

        def kill(self):
            Hung.cut = True

    monkeypatch.setattr(flash.subprocess, "Popen", Hung)
    with pytest.raises(flash.Stop, match="60 seconds"):
        flash.run(["x"], *command, shield=shield)
    assert Hung.cut != shield


def test_an_open_chip_is_only_written(play):
    code, ran, said = play([OPEN, OPEN, TEXT["write"]], "--write", phrase="REPLACE")
    assert code == 0 and ran == [LOOK, LOOK, WRITE] and "NO WAY BACK" not in said


def test_a_bad_read_back_is_said_and_can_be_repaired(play):
    bad = TEXT["write"].replace(b"Download verified successfully", b"Error: Download verification failed")
    code, _, said = play([OPEN, OPEN, (1, bad)], "--write", phrase="REPLACE")
    assert code == 1 and "it only has to write" in said


@pytest.mark.parametrize("phrase", ["", "yes", "erase carrera firmware", "REPLACE"])
def test_without_the_phrase_nothing_is_written(play, phrase):
    code, ran, said = play([STOCK, STOCK], "--write", phrase=phrase)
    assert code == 1 and ran == [LOOK, LOOK] and "This run wrote nothing" in said and "LEAVE THE CU ON" in said


@pytest.mark.parametrize("text, found", [
    (STOCK.replace(b"v2.21.0", b"v2.24.0"), "version 2.24.0"),
    (NO_PROBE.replace(b"v2.21.0", b"v2.15.0"), "version 2.15.0"),  # said before the CU is opened (step 2 of the guide)
    (STOCK[len(STOCK) // 3:], "not what was expected")])
def test_only_the_version_of_the_program_that_worked_is_accepted(play, text, found):
    code, ran, said = play([text], "--write")
    assert code == 1 and ran == [LOOK] and found in said and "only done with version 2.21.0" in said


@pytest.mark.parametrize("old, new, why", [
    (b"Device ID   : 0x466", b"Device ID   : 0x460", "not the chip"),
    (b"32 KBytes", b"64 KBytes", "not the chip"),
    (LEVEL_1, b"0xCC (Level 2, chip protection)", "RDP : 0xCC"),
    (b"BOOT_LOCK    : 0x0", b"BOOT_LOCK    : 0x1", "BOOT_LOCK : 0x1"),
    (b"nBOOT_SEL    : 0x1", b"nBOOT_SEL    : 0x0", "nBOOT_SEL : 0x0"),
    (b"WRP1A_END    : 0x0 ", b"WRP1A_END    : 0x1F ", "WRP1A_END : 0x1F"),
    (b"     IRHEN        : 0x1", b"     other        : 0x1", "IRHEN : missing"),
    (b"3.25V", b"0.00V", "0.00 V"),
    (b"3.25V", b"4,98V", "4.98 V"),
    (b"3.25V", b"3.25.1V", "no clear voltage"),
    (b"V3J16M8B5S1", b"V3J15M6B5S1", "V3J16 or\nhigher"),
    (b"V3J16M8B5S1", b"V2J45S7", "V3J16 or\nhigher"),
    (b"OPTION BYTES BANK: 1", b"libusb: error [submit_bulk_transfer] pipe is stalled\nOPTION BYTES BANK: 1", "stalled"),
])
def test_a_chip_or_a_probe_that_is_not_as_expected_is_refused(play, old, new, why):
    assert STOCK.count(old) == 1
    text = STOCK.replace(old, new)
    code, ran, said = play([text, text], "--write")
    assert code == 1 and set(ran) == {LOOK} and why in said
    assert "This run wrote nothing" in said and "LEAVE THE CU ON" in said  # it may come after an erase that was cut


@pytest.mark.parametrize("old, new", [(b"BOR_EN       : 0x1", b"BOR_EN       : 0x0"),
                                      (b"ST-LINK SN  : 0", b"ST-LINK SN  : 1")])  # another probe answers
def test_two_reads_that_differ_are_refused(play, old, new):
    assert STOCK.count(old) == 1
    code, ran, said = play([STOCK.replace(old, new), STOCK], "--write")
    assert code == 1 and ran == [LOOK, LOOK] and "differ" in said


@pytest.mark.parametrize("spoil", [
    lambda d: d[make_image.APP:],  # app.bin
    lambda d: b"\xff" * make_image.APP + d[make_image.APP:],  # no bootloader
    lambda d: d[:-1], lambda d: d[:-1] + b"\x01", lambda d: b"", None])
def test_a_wrong_image_stops_everything_before_the_chip(play, image, spoil):
    if spoil:
        image.write_bytes(spoil(image.read_bytes()))
    else:
        image.unlink()
    code, ran, said = play([STOCK], "--write")
    assert code == 1 and not ran and "Nothing was done" in said


def test_a_file_name_with_a_space_is_refused(image):
    with pytest.raises(flash.Stop, match="rename full .1..bin"):
        flash.check_image(image.with_name("full (1).bin"))


def test_a_relative_path_to_the_program_holds_when_main_changes_folder(tmp_path, image, monkeypatch):
    monkeypatch.chdir(tmp_path)
    seen = []
    monkeypatch.setattr(flash, "look", lambda program: seen.append(Path(program[0])) or True)
    assert flash.main([str(image), "--programmer", "st/STM32_Programmer_CLI"]) == 0
    assert seen[0].is_absolute() and seen[0].parent.parent.samefile(tmp_path)


@pytest.mark.parametrize("place", ["bin/STM32_Programmer_CLI.exe",
                                   "STM32CubeProgrammer.app/Contents/Resources/bin/STM32_Programmer_CLI"])
def test_the_program_is_found_where_st_installs_it(tmp_path, monkeypatch, place):
    monkeypatch.setattr(flash.shutil, "which", lambda _: None)
    with pytest.raises(flash.Stop, match="--programmer"):
        flash.find_programmer((None, tmp_path, tmp_path / "nowhere"))
    program = tmp_path / "STMicroelectronics/STM32Cube/STM32CubeProgrammer" / place
    program.parent.mkdir(parents=True)
    program.touch()
    assert flash.find_programmer((None, tmp_path)) == str(program)


def test_the_guide_quotes_what_the_script_says():
    guide, script = (ROOT / "docs/flash-the-cu.md").read_text(), Path(flash.__file__).read_text()
    for words in ("the probe sees", "this is not the chip of a hardware 8 CU", "this chip is not set like the one we know",
                  "All as expected, and nothing was written. The chip is protected.", "application whole", flash.VERSION,
                  "has not answered for", "the erase did not finish", "has confirmed the erase", "the image is not written",
                  "Done: our firmware is in the CU"):
        assert words in guide and words in script, words
