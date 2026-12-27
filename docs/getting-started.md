# Getting started with RaceLab

## 1. Install (once)

- **macOS**: double-click **`Install RaceLab.command`** (builds `RaceLab.app`).
- **Windows**: double-click **`Install RaceLab.bat`** (Desktop and Start menu shortcuts).
- **Linux**: `python3 install.py` (a "RaceLab" entry in the applications menu).

You need Python 3.11 or newer and an Internet connection (1 to 2 minutes).

If macOS refuses to open the file: right-click → Open → Open. On Windows,
"Windows protected your PC": More info → Run anyway.

## 2. Launch

Double-click **`RaceLab.app`** (macOS) or the **RaceLab** shortcut (Windows,
Linux). RaceLab opens in its own window if Chrome, Brave or Edge is installed,
otherwise in your browser.

Launching RaceLab while it is already running just reopens the window.

## 3. First launch: pick your CU

- **AppConnect Bluetooth** — CU switched on, AppConnect plugged in, the phone
  Carrera app closed (the AppConnect accepts a single connection), then
  "Connect". macOS asks to allow Bluetooth for RaceLab: accept.
- **Serial cable** — a USB-serial link to the CU's PC UNIT socket, never an ordinary
  RS-232 cable ([why](flash-the-cu.md#do-you-need-this)); pick the port in the list.
  On Linux, add yourself to the `dialout` group first
  (`sudo usermod -aG dialout $USER`, then log in again).
- **Virtual CU** — to try RaceLab without hardware.

RaceLab remembers the choice. To change it: System → Connection.

## 4. Race

Session → pick the type → "Put on grid" → Race → "Start" (or the Space bar).
STOP (or Esc) cuts every bot.

## 5. Race against the computer (bots)

Settings → Extensions → switch **Bots** on. The first time, RaceLab downloads
them (a small download) then restarts by itself. Then switch on the cars
the computer should drive: in **Auto**, a bot waits for the race to start, then
drives on its own. The other cars stay on their controllers. **Turn bots off**
hands every car back.

Nothing to install on a hardware 5 CU with firmware V338 or V339 and a cable. Which cable, and the other cases:
[Flash the Control Unit](flash-the-cu.md#do-you-need-this).

## 6. Quit

System → **"Quit RaceLab"**: the bots are cut and handed back to the
controllers. Closing the window is not enough: RaceLab keeps running in the
background.

## Before running bots on the real track

The first time, do a bench test with the car lifted: a car switched on in
**Manual**, fader at 3, 6, 0; controller ignored while the bot is active; a
single lane change per press; STOP really cuts. Details in the
[user guide](user-guide.md#before-the-first-real-test-the-bench).

If the app says bots are unavailable, it is your CU's version or the adapter:
[Flash the Control Unit](flash-the-cu.md#do-you-need-this) says which, and what to do.

## If something goes wrong

- "Bluetooth unavailable": System Settings → Privacy & Security → Bluetooth →
  allow RaceLab, and check that Bluetooth is on.
- Log: System → Log, or the file `~/.racelab/racelab.log`.
- Reinstall: run the installer again (it is safe, it does not touch your
  sessions or settings).

More in the [user guide](user-guide.md).

## Camera localisation (optional)

The [`trackloc/`](../trackloc/README.md) folder is a camera connector: an iPhone (Continuity
Camera) or a webcam above the track publishes the track shape and the car positions to RaceLab.

```bash
.venv/bin/pip install -e trackloc
source .venv/bin/activate      # in every new terminal
python -m trackloc marker      # marker to print at 100 %, then measure the black square
python -m trackloc probe       # available cameras (allow camera access for the terminal)
python -m trackloc map --camera iphone --slot 0 --marker-size 0.150   # automatic discovery lap
python -m trackloc run --camera iphone --map track_map.json --slots 0,1
```

`--camera` takes an index, a part of the name (`iphone`), a stream URL (`rtsp://…`), or nothing
(the command lists the cameras and asks which one).

Details (recording, latency, limits) in [`trackloc/README.md`](../trackloc/README.md).
