# Flash the Control Unit

To flash the Control Unit (CU, the box with the keys and the lamps) is to replace its firmware, the program inside it.

## Do you need this?

**To race with RaceLab: no.** Timing, start lights, ranking, fuel and pit stops work on every CU as it is, through
Carrera's AppConnect Bluetooth adapter or a USB-serial cable. You can use the adapter today, without any update. What it
does not do, on a CU with Carrera's firmware, is drive bots (1).

Flashing only matters for **bots**, the cars that the computer drives. Even for them, it is often not needed. It depends
on your CU's version ([how to find it](#find-your-version)). The first digit is the hardware, 5 or 8:

| Version | With RaceLab, as it is | What flashing brings | How hard | Can it be undone? |
|---|---|---|---|---|
| `5338`, `5339` | Races. Bots too, with a USB-serial cable (1) | Nothing: stop here | | |
| `5336`, `5337` | Races. Bots only with a [small box you build](controller-interface.md) | `5339`: bots, with a USB-serial cable (1) | Easy, nothing to open. Your computer has to build the file | You can flash again at any time, but not go back to 5336 or 5337: we have no file for them |
| `8339` | Races. Bots with the same small box. A USB-serial cable may do: nobody has tried | [Our own firmware](../firmware/hw8/README.md), `8400`: bots through the AppConnect, later updates from RaceLab. It also [takes things away](#what-you-lose) | Hard. Open the CU, solder, buy a probe ($43), build the file. Done on one CU so far | **No. Carrera's firmware is gone for good** |
| `8400` and up | Races and bots | A newer version of ours | Easy, [from RaceLab](#hardware-8-later-updates) | Yes, to any version of ours |

(1) The AppConnect drops the command that drives the bots. We measured it on a hardware 8 CU; the filter is in the
adapter, so it should be the same on hardware 5. If the AppConnect is all you have, an update of a hardware 5 CU does
not bring bots, even when RaceLab proposes one.

The cable goes into the CU's **PC UNIT** socket. We cannot name one that we have tried. One user drives the cars of a
`5339` CU this way, with a link of his own: an ESP32 and a level shifter
([issue 1](https://github.com/CarlosMagni/flatout/issues/1)).

## Find your version

**The CU is connected to RaceLab** ([how](getting-started.md#3-first-launch-pick-your-cu)). Read it at the top right of
any page, for example `v5339`: hardware 5, firmware 339. It is also in **System**, under **CU link**, on the line **CU
firmware**.

**It is not connected yet.** Then you cannot be sure. We know of no mark on the outside of the CU. Newer sets have
hardware 8: one bought new in October 2026 does. Do not open the CU only to look. If it is open already, hardware 8 has
a square chip marked STM32G031. Hardware 5 should have an ATmega16: we have not opened one.

## Hardware 5: from 5336 or 5337 to 5339

The part of the CU that receives updates is never rewritten: an update that stops half way can be sent again.

**If a phone still has Carrera's Race App**, use it: its last version updates an older CU to 339, through the
AppConnect. The app is no longer in the stores (checked on 27 December 2026).

**If not, with RaceLab.** The user of [issue 1](https://github.com/CarlosMagni/flatout/issues/1) has done it, through
the wired link that he made. We know of nobody who has done it by Bluetooth on a hardware 5 yet.

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and start it. RaceLab uses it to build the
   file on your computer. There is no ready-made file: without Docker, we have no other way today.
2. Connect the CU in RaceLab. Take the cars off the track. Finish the session, if there is one.
3. Open **System**, then **Advanced options**, and press **Build the images**. It takes a few minutes the first time.
   *You must see* two images in the list.
4. Click **V339 stock**. RaceLab selects the other one first, `V339 + bot module`: you do not need it.
5. Press **Update the CU…**, type `FLASH`, press **Start the update**.
6. Wait. Bluetooth takes 10 to 15 minutes, although RaceLab announces 2 or 3. A cable should take about 1. Do not switch
   the CU off, and do not let the computer go to sleep. *You must see* **Update complete** and `CU v5339`.

## Hardware 8, the first time

This replaces Carrera's firmware 8339 by ours. Later updates are easy. This first one is not.

**It has been done once:** one CU, one probe, one Mac, on 13 December 2026. That CU has raced with our firmware since,
more than 2,700 recorded laps. Nobody has tried a second CU, another probe, Windows or Linux. And these steps are not
exactly what was done that day:

- The commands were run one by one. The script below runs the same ones, but it has never met a real probe: it was only
  tested with the answers recorded that day. **You may be the first to use it for real.**
- They ran in STM32CubeProgrammer 2.21.0. A newer version may answer differently. The script then refuses to go on.
- A small test program was written after the erase, and our firmware the next morning. Here, our firmware comes directly
  after the erase.
- What you build today is a little newer than what runs on that CU. The last change, the lane of each car at the finish
  line, has only run on a computer.

### What you lose

- **Carrera's firmware, for good.** The first step erases it. The chip lets nobody copy it before, and we found no copy
  anywhere. If you do not like our firmware, you cannot go back.
- **The CU itself, perhaps.** If it loses its power in the second when the protection is removed, its chip can lock
  itself for ever. ST, who makes the chip, describes this in its
  [errata sheet](https://www.st.com/resource/en/errata_sheet/es0487-stm32g031x4x6x8-device-errata-stmicroelectronics.pdf)
  (2.2.9). It has not happened to us.
- **The warranty**, most likely, as soon as the CU is open. You do this at your own risk.
- **What our firmware does not do:**

| What | With our firmware |
|---|---|
| Wired controllers | Their lane change button is not read. So no lane change, no pairing of a car with the Code key, no refuelling, no choice of the fuel at the start. Their throttle was never tried |
| Carrera's lap counter | Not supported |
| Check Lanes | Never tried |
| Cars 5 and 6 | With wireless controllers or the computer only |
| Short circuit | The CU cuts the track, then comes back by itself. The limit is calculated, not measured |

Seen working on our CU: WIRELESS+ controllers (receiver in socket 1 or 2), the keys, the lamps, the sound, the fuel
switch, lap counting, the start light gantry, the position tower and the fuel display.

### Do not do it if

- you race with wired controllers;
- you cannot be without this CU;
- you have never soldered, and nobody can do it for you;
- you only want bots: try a cable or the [small box](controller-interface.md) first. The box is also faster. An order
  reaches the CU in 0.06 seconds, against 0.47 through the AppConnect;
- you cannot build the firmware file (step 1). **There is no ready-made file today.** If this is what stops you,
  [tell us](https://github.com/CarlosMagni/flatout/issues), and buy nothing yet.

### What you need

| What | Why |
|---|---|
| A probe: ST's **STLINK-V3SET** ($43 at ST's shop in December 2026) | It writes into the chip. It is the only one tried. ST's ST-LINK/V2 and STLINK-V3MINIE should work too |
| **Not** a cheap USB stick sold as "ST-Link V2" | On many of them the 3.3 V pin is an output: never connect it to a CU that is on. The voltage they show is their own |
| [STM32CubeProgrammer](https://www.st.com/en/development-tools/stm32cubeprog.html) | ST's free program for the probe |
| Four thin wires, a soldering iron, a small test clip | The wires must hold by themselves. Held by hand, they failed us several times |
| A multimeter | To check one voltage before you connect the probe |
| The CU's power supply, a computer plugged into the mains | Nothing may switch off during the erase. We used a laboratory supply set to 12 V; the CU's own should do |

### Prepare, with the CU still closed

The commands start from the RaceLab folder. Windows: open the folder, type `cmd` in the address bar, press Enter. macOS:
right-click the folder, then **New Terminal at Folder**.

**1. Build the firmware file.** Tried on macOS only.

| Computer | Commands |
|---|---|
| macOS, with [Homebrew](https://brew.sh) | `brew install arm-none-eabi-gcc arm-none-eabi-binutils`<br>`make -C firmware/hw8 combined BOARD_MAPPED=1` |
| Linux: Ubuntu 24.04 or newer (the compiler of 22.04 is too old) | `sudo apt update`<br>`sudo apt install gcc-arm-none-eabi make python3`<br>`make -C firmware/hw8 combined BOARD_MAPPED=1` |
| Windows, with [WSL](https://learn.microsoft.com/windows/wsl/install), Linux inside Windows | Once: `wsl --install`, then restart the PC<br>`wsl`, then the three lines of Linux, then `exit` |

*You must see* a line that starts with `build/full.bin`.

**2. Install STM32CubeProgrammer, then look, with nothing connected.** This command never writes anything:

| Computer | Command |
|---|---|
| macOS, Linux | `python3 firmware/hw8/tools/flash.py` |
| Windows | `py firmware\hw8\tools\flash.py` (if `py` is unknown: `python`) |

*You must see* `full.bin, firmware 8400, ... whole`, then `No debug probe detected`. The file and the program are ready.

**3. Update the probe, with nothing wired to it.** Plug it into the computer and open STM32CubeProgrammer. Press
**Firmware upgrade**, then **Open in update mode**. Untick **Change Type**. Press **Upgrade**. *You must see* a version
`V3J16` or higher. Ours also said "Error 33": harmless. Close the program, unplug the probe.

> **From now on, do not open STM32CubeProgrammer's window while the probe is wired to the CU.** As soon as it connects,
> it asks: "Device is under Read Out Protection. Do you want to disable it?". One click on "yes" erases Carrera's
> firmware.

### Connect

**4. Open the CU.** RaceLab must have said `8339`: we know no other one. The warranty most likely ends here. Unplug
everything. Thin wires are soldered to the board: do not pull on them. We did not note the screws: take pictures as you
go.

**5. Compare the board with this drawing.** Turn it until the text on the chip IC1 reads upright. If a part is missing
or marked differently, stop: it is another board.

<img src="images/cu-hw8-board.svg" width="400" alt="The board, side with the chips. JP1 is a row of three holes above and to the left of the chip IC1. Wire 1, CLK: the hole beside the letters JP1. Wire 2, GND: the middle hole. Wire 3, DIO: the hole at the other end, on the side of the chip. Wire 4, 3.3 V: the metal tab of IC2, marked 1117M3 33. IC4 beside it gives 5 V: nothing goes there. Nothing goes on NRST.">

**6. Measure.** Plug in the CU's supply and switch the CU on. Black lead in the middle hole of JP1, red lead on the
metal tab of IC2. *You must see* 3.2 to 3.4 V. If you see 5 V, you are on IC4, which looks the same. Switch the CU off
and unplug it.

**7. Connect the four wires.** Solder three of them to JP1. The metal tab of IC2 is hard to solder, it draws the heat
away: a clip that holds is fine.

| Wire | On the CU | STLINK-V3SET, connector CN6 | ST-LINK/V2, from ST's manual, not tried |
|---|---|---|---|
| 1 | JP1, the hole beside the letters "JP1" | CLK | pin 9 |
| 2 | JP1, the middle hole | GND | pin 4, 6 or 8 |
| 3 | JP1, the hole at the other end, on the side of the chip | DIO | pin 7 |
| 4 | The metal tab of IC2 (3.3 V) | T_VCC | pin 1 |

<img src="images/st-link-v3-cn6.svg" width="400" alt="The connector CN6 of the STLINK-V3SET, in this order: SWO and NRST, nothing; DIO, wire 3; GND, wire 2; CLK, wire 1; T_VCC, wire 4. The connector CN4 before it has similar names: nothing goes there.">

Nothing goes to NRST: a reset at the wrong moment is a danger, and the erase works without it. Nothing goes to a 5 V or
3.3 V output of the probe: wire 4 only lets the probe read the CU's voltage.

**8. Switch on.** No car on the track. Plug in the CU's supply, switch the CU on. Then plug the probe straight into the
computer, not into a hub.

**9. Look**, with the command of step 2. *You must see*:

```
  Probe         STLINK-V3SET
  Its firmware  V3J16M8B5S1
  Voltage       3.25V
  Chip          STM32G03x/STM32G04x
  Memory        32 KBytes
  Protection    0xBB (or any value other than 0xAA and 0xCC: Level 1, read protection)

All as expected, and nothing was written: Carrera's firmware is still in the CU.
```

The CU looks dead now. It is not: the probe has stopped it. If you see anything else, go to
[When it goes wrong](#when-it-goes-wrong). You can still stop here and lose nothing: unplug the probe, switch the CU off
for 10 seconds, then on.

### Erase and write

> **The next step cannot be undone.** It erases Carrera's firmware for good. If the CU loses its power in that second,
> the CU may never work again.

**10. Run the same command with `--write` at the end.** It looks again, says what you lose, and asks you to type a
sentence. Then keep your hands off: it takes less than half a minute. *You must see* `Done: our firmware is in the CU`.

**11. Switch the CU off, wait 10 seconds, switch it on.** Without this, it stays silent. *You must hear* a short rising
tune and two beeps. The middle lamp stays on.

**12. Connect RaceLab.** *You must see* version `8400`. Try your controllers and a car,
[wheels in the air first](user-guide.md#before-the-first-real-test-the-bench).

**13. Switch the CU off, unplug everything, take the wires off, close the CU.** You will not need the probe for updates.

## Hardware 8, later updates

For a CU that says `8400` or more. RaceLab sends the update, the CU stays closed.

1. Build the file, as in [step 1](#prepare-with-the-cu-still-closed). RaceLab's file is `app.HMF`, beside `full.bin`, in
   `firmware/hw8/build`.
2. Connect the CU in RaceLab. Take the cars off the track. Finish the session, if there is one.
3. Open **System**, then **Advanced options**. Press **Import a .HMF…** and choose `app.HMF`. It is listed as "unknown
   image": that is normal.
4. Press **Update the CU…**, type `FLASH`, press **Start the update**.
5. Wait **13 to 14 minutes** through the AppConnect, although RaceLab announces about 3. The CU looks dead all that
   time: no lamp, no power on the track. Do not switch it off, and do not let the computer go to sleep.
6. *You must see* **Update complete**. The version may be the same as before: all our versions say `8400` so far.

This way has worked four times on our CU. RaceLab can also use a USB-serial cable (it announces 1 minute), but nobody
has done it on a hardware 8. Do not update through an [ESP32 inside the CU](user-guide.md#the-cu-by-radio-esp32): we
tried once, and it failed at the first line, without harm.

The probe still works too, with the command of step 10. The CU keeps its settings.

## When it goes wrong

### The first flash of a hardware 8

"Look" is the command of step 2. "Replug the probe" is: unplug its USB plug, wait 5 seconds, plug it in again.

| You see | Why | What to do |
|---|---|---|
| `No debug probe detected`, `DEV_CONNECT_ERR` | The computer lost the probe, or another program holds it. A web browser held ours once | Close the other programs, replug the probe, look. Never seen yet? On Windows, run `stlink_winusb_install.bat`, on Linux, copy the `rules` files: both come with STM32CubeProgrammer, under `Drivers` |
| `the probe sees 0.00 V` | Wire 4 does not touch | Fix it, measure again (step 6), look |
| `the probe sees` about 5 V | Wire 4 is on IC4 | Switch the CU off, move the wire to IC2 |
| `Unable to get core ID`, `DEV_USB_COMM_ERR`, `pipe is stalled` | The probe does not reach the chip. Before the update of our probe, this came at nearly every try | Check the wires and step 3. Switch the CU off for 10 seconds, then on. Replug the probe, look |
| The same at every try, and the CU stays silent without the probe | An erased chip is silent too, and a bad wire gives the same message. If it is neither, the chip may have locked itself | Do the wires again. Try another USB port, another USB cable, another probe. Only then think of a locked chip: no program can repair that |
| `the erase did not finish` | The probe lost the chip or its USB connection. This is what happened to us, see below | **Leave the CU on.** Replug the probe, look, several times if needed. If Carrera's firmware is still there, nothing is lost: check step 3 before another try. If the chip is open, the erase is done: run step 10 again, it only writes |
| After that, no look works any more | It happened to us | Only now, switch the CU off for 10 seconds, then on, and look again. If the CU starts as before, nothing was erased. If it stays silent, the erase may have worked: when a look says that the chip is open, run step 10 |
| `the image is not written` | The chip is open and empty. The CU is silent, which is normal | Replug the probe, run step 10 again. This can be repeated as often as needed |
| `Done`, but the CU stays silent | The chip starts its first program only after a real power cut | Switch it off for a full minute, then on |
| Later, the CU goes dark by itself | It sleeps after 20 minutes without activity | Press the Speed key |
| `this chip is not set like the one we know`, `this is not the chip of a hardware 8 CU` | It is not the same CU as ours | Stop there, and [open an issue](https://github.com/CarlosMagni/flatout/issues) with the text you see |

**What happened to us.** On 13 December 2026, the erase failed six times before it worked. Three times, the probe lost
the chip before anything was written. Three times, it lost its USB connection in the very second of the change. Each
time, the chip was unchanged and Carrera's firmware still started. All six were with the probe's old firmware, V3J15. We
updated the probe to V3J16: the next try worked, and so has every write since. This is not a proof: the wires had been
unplugged and plugged in again too.

### An update from RaceLab

| You see | Why | What to do |
|---|---|---|
| It lasts much longer than announced | RaceLab's first estimate is wrong for Bluetooth | Wait. The time left under the bar is right |
| It stops at once: `entering update mode` | The Bluetooth connection dropped. It happened to us once | Nothing was erased. Start again |
| It stops in the middle, and the CU gives no version any more | The CU waits for a whole file. Hardware 5: its lamps run back and forth. Hardware 8: it looks dead | Nothing is broken. Press **Recovery mode…**, choose the file made for your hardware, type `FLASH`. It starts again from the first line |
| Hardware 8: the recovery finds nothing | The program inside hangs | Start the recovery again, then switch the CU off and on within the minute. RaceLab says not to: here it is needed |
| The imported file does not appear in the list | It is for the other hardware. A CU that says `8339` takes no file from RaceLab at all | See [the first table](#do-you-need-this) |

Choose the file with care in recovery mode: RaceLab may list files for both kinds of hardware, and selects one for
hardware 5.
