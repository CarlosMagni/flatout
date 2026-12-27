# Flash the Control Unit

To flash the Control Unit (CU, the box with the keys and the lamps) is to replace its firmware, the program inside it.

## Do you need this?

**To race with RaceLab: no.** Timing, start lights, ranking, fuel and pit stops work on every CU as it is, through
Carrera's AppConnect, the Bluetooth adapter. You can use the adapter today, without any update.

Flashing only matters for **bots**, the cars that the computer drives. A car you drive with a game pad or the keyboard
goes the same way: read "bots" for it too. The computer can reach them in three ways:

- **The AppConnect.** With Carrera's firmware in the CU, it drops the command that drives the bots (measured on a hardware
  8, deduced for hardware 5). Updating a hardware 5 does not change that, even when RaceLab proposes it.
- **A cable** in the CU's **PC UNIT** socket. One user drives the cars of a `5339` this way, with a link of his own: an
  ESP32 and a level shifter ([issue 1](https://github.com/CarlosMagni/flatout/issues/1)). We have tried none: buy nothing
  for this yet. **Never plug in an ordinary USB to RS-232 cable.** The socket works between 0 and 5 V (measured on a
  hardware 8), RS-232 goes well beyond and could damage it.
- **A small box** that you solder ([parts and wiring](../controller_interfaces/pico/README.md)). It plays the hand
  controllers, so the CU's firmware does not matter. It has driven cars on one `8339`, and was never tried on a real
  hardware 5.

What to do depends on your CU's version ([how to find it](#find-your-version)). The first digit is the hardware, 5 or 8:

| Version | As it is | If you flash it |
|---|---|---|
| `5338`, `5339` | Races. Bots with a cable or the box | You gain nothing: stop here |
| `5336`, `5337` | Races. Bots with the box | [To `5339`](#hardware-5-from-5336-or-5337-to-5339): bots with a cable too. Nothing to open, but Docker Desktop to install (large). You cannot go back to 5336 or 5337: we have no file for them. For racing only, it changes [little](cu-firmware-versions.md): stay as you are |
| `8339` | Races. Bots with the box. With a cable, nobody has tried | [To our own firmware](#hardware-8-the-first-time), `8400`: bots through the AppConnect. Hard: open the CU, solder, buy a probe ($43), build the file. Done on one CU so far. **Carrera's firmware is gone for good**, and [other things too](#what-you-lose) |
| `8400` and up | Races and bots | [To a newer version of ours](#hardware-8-later-updates). Nothing to open |

**You bought your set recently?** It is most likely an `8339` (one bought new in October 2026 is). If you do not solder or
type commands, there is no sure way for you to get bots today. Race with RaceLab, and buy nothing for bots.

## Find your version

**Connected to RaceLab** ([how](getting-started.md#3-first-launch-pick-your-cu)): read it at the top right of any page.
`v5339` is hardware 5, firmware 339.

**Not connected yet:** you cannot be sure. Do not open the CU only to look.

## Hardware 5: from 5336 or 5337 to 5339

> **You only have the AppConnect? Stop here.** After this update you still have no bots, and you cannot go back to 5336 or
> 5337.

**If a phone still has Carrera's Race App**, use it: its last version updates an older CU to 339, through the
AppConnect. It is no longer in the stores (checked on 27 December 2026).

**If not, with RaceLab.** The user of [issue 1](https://github.com/CarlosMagni/flatout/issues/1) has done it, through
his own link. We know of nobody who has done it by Bluetooth on a hardware 5. An update that stops half way can be sent
again.

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and start it. It builds the file on your
   computer: there is no ready-made one.
2. Connect the CU in RaceLab. Take the cars off the track. Finish the session, if there is one.
3. Open **System**, then **Advanced options**, and press **Build the images**. It takes a few minutes the first time.
   *You must see* two images in the list.
4. Click **V339 stock**. Not the other one, which RaceLab selects first.
5. Press **Update the CU…**, type `FLASH`, press **Start the update**.
6. Wait: about 1 minute by cable (estimated), 10 to 15 by Bluetooth (measured on a hardware 8, not on a 5), although
   RaceLab announces 2 or 3. Do not switch the CU off, and do not let the computer go to sleep. *You must see* **Update
   complete** and `CU v5339`.

## Hardware 8, the first time

This replaces Carrera's firmware `8339` by ours.

**It has been done once:** one CU, one probe, one Mac, on 13 December 2026. That CU has raced with our firmware since,
more than 2,700 recorded laps. Nobody has tried a second CU, Windows or Linux. The script below runs the commands of that
day, but it has only been tested with their recorded answers, never with a real probe: **you may be the first.** What you
build today is also a little newer than what runs on that CU: its last change, the lane of each car at the finish line,
has only run on a computer.

### What you lose

- **Carrera's firmware, for good.** The chip lets nobody copy it before, and we found no copy anywhere. If you do not
  like our firmware, you cannot go back.
- **The CU itself, perhaps.** If it loses its power in the second when the protection is removed, its chip can lock
  itself for ever
  ([ST's errata sheet](https://www.st.com/resource/en/errata_sheet/es0487-stm32g031x4x6x8-device-errata-stmicroelectronics.pdf),
  2.2.9). It has not happened to us.
- **The warranty**, most likely, as soon as the CU is open. You do this at your own risk.
- **Wired controllers.** Their lane change button is not read. So no lane change, no pairing of a car with the Code key,
  no refuelling, no choice of the fuel at the start. Their throttle was never tried.
- **Carrera's lap counter** is not supported. **Check Lanes** were never tried. **Cars 5 and 6** only take wireless
  controllers or the computer.

After a short circuit, our firmware cuts the track, then comes back by itself. The limit is calculated, not measured.

Seen working on our CU: WIRELESS+ controllers (receiver in socket 1 or 2), the keys, the lamps, the sound, the fuel
switch, lap counting, the start light gantry, the position tower and the fuel display.

### Do not do it if

- you race with wired controllers, or cannot be without this CU;
- you have never soldered, and nobody can do it for you;
- you only want bots, and you can solder: the [small box](../controller_interfaces/pico/README.md) leaves the CU as it is;
- you cannot build the firmware file (step 1). **There is no ready-made file today.** If this is what stops you,
  [tell us](https://github.com/CarlosMagni/flatout/issues), and buy nothing yet.

### What you need

| What | Why |
|---|---|
| ST's **STLINK-V3SET** ($43 at ST's shop in December 2026) | The probe: it writes into the chip. **No other one with this guide**: the pins are not the same. On many USB sticks sold as "ST-Link V2", the 3.3 V pin is an output: never connect it to a CU that is on |
| [STM32CubeProgrammer](https://www.st.com/en/development-tools/stm32cubeprog.html), **version 2.21.0** | ST's free program for the probe. Not the newest: this erase was only done with 2.21.0, and the script refuses the others. ST's page keeps the older versions |
| Four thin wires, a soldering iron, a small test clip | The wires must hold by themselves. Held by hand, they failed us several times |
| A multimeter | To check one voltage before you connect the probe |
| The CU's power supply | It should do. Ours was a laboratory supply, 12 V and 0.5 A at most: a clip that slips does less harm with it |
| A computer plugged into the mains | Nothing may switch off during the erase |

### Prepare, with the CU still closed

The commands start from the RaceLab folder. Windows: open the folder, type `cmd` in the address bar, press Enter. macOS:
right-click the folder, then **New Terminal at Folder**.

**1. Build the firmware file.** Tried on macOS only.

| Computer | Commands |
|---|---|
| macOS, with [Homebrew](https://brew.sh) | `brew install arm-none-eabi-gcc arm-none-eabi-binutils`<br>`make -C firmware/hw8 combined BOARD_MAPPED=1` |
| Linux: Ubuntu 24.04 or newer (the compiler of 22.04 is too old) | `sudo apt update`<br>`sudo apt install gcc-arm-none-eabi make python3`<br>`make -C firmware/hw8 combined BOARD_MAPPED=1` |
| Windows, with [WSL](https://learn.microsoft.com/windows/wsl/install), Linux inside Windows | Once: `wsl --install`, then restart the PC. Ubuntu asks you to invent a user name and a password (nothing shows while you type it). Open `cmd` in the RaceLab folder again.<br>Then: `wsl`, the three lines of Linux, `exit` |

*You must see* a line that starts with `build/full.bin`.

**2. Install STM32CubeProgrammer 2.21.0, then look, with nothing connected.** This command never writes anything:

- macOS, Linux: `python3 firmware/hw8/tools/flash.py`
- Windows: `py firmware\hw8\tools\flash.py` (if `py` is unknown: `python`)

*You must see* `full.bin, firmware 8400, ... application whole`, then `STOP` and `No debug probe detected`. This STOP is
normal here: nothing is plugged in yet. Ignore the advice under it.

**3. Update the probe, with nothing wired to it.** Plug it into the computer and open STM32CubeProgrammer. Press
**Firmware upgrade**, then **Open in update mode**. Untick **Change Type**. Press **Upgrade**. *You must see* a version
`V3J16` or higher: with `V3J15`, our erase failed six times. "Error 33" at the end is harmless. Close the program, unplug
the probe.

If the program does not see the probe: on Windows, run `stlink_winusb_install.bat`, on Linux, copy the `rules` files. Both
come with STM32CubeProgrammer, under `Drivers`.

> **From now on, do not open STM32CubeProgrammer's window while the probe is wired to the CU.** As soon as it connects,
> it asks: "Device is under Read Out Protection. Do you want to disable it?". One click on "yes" erases Carrera's
> firmware.

### Connect

**4. Open the CU**, only if RaceLab said `8339`: we know no other one. Unplug everything first. Thin wires are soldered to
the board: do not pull on them. Take pictures as you go.

**5. Compare the board with this drawing.** Turn it until the text on the chip IC1 reads upright. If a part is missing
or marked differently, stop: it is another board.

<img src="images/cu-hw8-board.svg" width="400" alt="The side of the board with the chips, and where the wires 1 to 4 of step 7 go. Nothing goes on IC4 (5 V) nor on NRST.">

**6. Measure.** Plug in the CU's supply and switch the CU on. Black lead in the middle hole of JP1, red lead on the
metal tab of IC2. *You must see* 3.2 to 3.4 V. If you see 5 V, you are on IC4, which looks the same. Switch the CU off
and unplug it.

**7. Connect the four wires.** On the CU, solder three of them to JP1. The metal tab of IC2 is hard to solder, it draws
the heat away: a clip that holds is fine. On the probe, they go to the connector **CN6** of its small adapter board (ours
are soldered to the pins).

| Wire | On the CU | On the probe, CN6 |
|---|---|---|
| 1 | JP1, the hole beside the letters "JP1" | CLK |
| 2 | JP1, the middle hole | GND |
| 3 | JP1, the hole at the other end, on the side of the chip | DIO |
| 4 | The metal tab of IC2 (3.3 V) | T_VCC |

<img src="images/st-link-v3-cn6.svg" width="400" alt="The connector CN6 of the probe, with the wires of the table above. Nothing goes on CN4 beside it, which has similar names.">

Nothing goes to NRST: a reset at the wrong moment is a danger, and the erase works without it. Wire 4 gives no power: it
only lets the probe read the CU's voltage.

**8. Switch on.** No car on the track. Unplug any other ST-LINK, Nucleo or Discovery board from the computer: ST's
program could take it for the probe. Plug in the CU's supply, switch the CU on. Then plug the probe straight into the
computer, not into a hub.

**9. Look**, with the command of step 2. *You must see*:

```
  Probe         STLINK-V3SET
  Its firmware  V3J16M8B5S1
  Voltage       3.25V
  Chip          STM32G03x/STM32G04x
  Memory        32 KBytes
  Protection    0xBB (or any value other than 0xAA and 0xCC: Level 1, read protection)

All as expected, and nothing was written. The chip is protected.
```

The CU looks dead now. It is not: the probe has stopped it. If you see anything else, go to
[When it goes wrong](#when-it-goes-wrong). You can still stop here and lose nothing: unplug the probe, switch the CU off
for 10 seconds, then on.

### Erase and write

> **The next step cannot be undone.** It erases Carrera's firmware for good. If the CU loses its power in that second,
> the CU may never work again.
>
> **If anything fails after the word `Erasing`, leave the CU on** and go to [After "Erasing"](#after-erasing).

**10. Run the same command with `--write` at the end.** It looks again, says what you lose, and asks you to type a
sentence. Then keep your hands off: it takes less than half a minute. *You must see* `Done: our firmware is in the CU`.

**11. Switch the CU off, wait 10 seconds, switch it on.** Without this, it stays silent. *You must hear* a short rising
tune and two beeps. The middle lamp stays on.

**12. Connect RaceLab.** *You must see* version `8400`. Try your controllers and a car,
[wheels in the air first](user-guide.md#before-the-first-real-test-the-bench). After 20 minutes without activity, the CU
goes dark: press the Speed key.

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
6. *You must see* **Update complete**. It is your only proof: all our versions say `8400` so far.

This has worked four times on our CU. Nobody has done it by cable.

## When it goes wrong

"Look" is the command of step 2. "Replug the probe" is: unplug its USB plug, wait 5 seconds, plug it in again.

### Before "Erasing"

**Only if no erase was started since the CU was last switched on.** If one was, go to
[After "Erasing"](#after-erasing), even with one of these messages.

Before you touch a wire: unplug the probe, switch the CU off and unplug it. Then start again from step 6.

| You see | What to do |
|---|---|
| `No debug probe detected`, `DEV_CONNECT_ERR`, `has not answered for 60 seconds` | The computer lost the probe, or another program holds it (a web browser held ours once). Close the other programs, replug the probe, look |
| `the probe sees 0.00 V` | Wire 4 does not touch: fix it |
| `the probe sees` about 5 V | Wire 4 is on IC4: move it to IC2 |
| `Unable to get core ID`, `DEV_USB_COMM_ERR`, `pipe is stalled` | The probe does not reach the chip. With its old firmware, ours did this at nearly every try. Check step 3, then the wires. Switch the CU off for 10 seconds, then on. Replug the probe, look |
| `this is not the chip of a hardware 8 CU`, `this chip is not set like the one we know` | Unplug any other ST board from the computer, look. The same? It is not the same CU as ours: stop there, and [open an issue](https://github.com/CarlosMagni/flatout/issues) with the text you see |

### After "Erasing"

**Leave the CU on, and do not touch the wires.** If the change was stored half way, the chip locks itself at its next
start. As long as the CU is on, a new erase stores all of it again (deduced from ST's documents, never needed so far).

| You see | What to do |
|---|---|
| `the erase did not finish`, `has not answered for 60 seconds`, or a message of the table above | Replug the probe, run step 10 again at once. A look cannot tell you if it is safe to switch off: it shows what the chip loaded at its last start, not what is stored |
| The same, five times in a row | Close the other programs, try another USB port, five more tries. A wire came off? Unplug the probe. With the CU still on, clip the wire back or push it into its hole, and touch nothing else. **Never solder on a CU that is on**: if the wire only holds with solder, go to the next row |
| Still the same | The last resort, **and the risk named above**: switch the CU off for 10 seconds, then on. We did it twice, and it went well. The CU starts as before? Nothing was erased, go back to step 8. It stays silent? Look: if the chip is open, run step 10 |
| It stays silent, and no look works | A bad wire does this too. Switch the CU off and do the wires again. Try another USB port, another cable, another probe of the same kind. If it is none of these, the chip may have locked itself: no program can repair that |
| `has confirmed the erase`, `the image is not written` | Carrera's firmware is gone, so the CU is silent. Replug the probe, run step 10 again, as often as needed |
| `Done`, but the CU stays silent | Switch it off for a full minute, then on. Still silent: build the file again (step 1), run step 10 again |

### An update from RaceLab

| You see | What to do |
|---|---|
| It stops at once: `entering update mode` | The Bluetooth connection dropped, nothing was erased. It happened to us once. Start again |
| It stops in the middle, and the CU gives no version any more | Nothing is broken: the CU waits for a whole file. A hardware 5 runs its lamps back and forth, a hardware 8 looks dead. Press **Recovery mode…**, choose the file made for your hardware (RaceLab may select one for hardware 5), type `FLASH`. It starts again from the first line |
| Hardware 8: the recovery finds nothing | The program inside hangs. Start the recovery again, then switch the CU off and on within the minute. RaceLab says not to: here it is needed |
| The imported file does not appear in the list | It is for the other hardware. A CU that says `8339` takes no file from RaceLab at all: see [the first table](#do-you-need-this) |
