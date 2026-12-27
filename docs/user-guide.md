# RaceLab user guide

The race app for Carrera Digital 124/132 tracks: timing, sessions, position
tower, and **software drivers** ("bots") on the CU as it is — no firmware
update (the stock firmware's `C` command, see [bot-protocol.md](bot-protocol.md)).
A WebSocket/REST API lets an agent (RL) drive one or several of the 6 cars,
without a controller.

The app runs a race as the official app does, everyone with a Carrera controller. Any car can be given another
driver, one tap away on the Race page: a game pad or the keyboard, the computer, or a program through the API
([Who drives each car](#who-drives-each-car)). It takes a CU with firmware V339 (the current one) or V338, or one
flashed with the bot module; an older CU can be updated to the stock V339 from System → Advanced options.

Screens: **Race**, **Session**, **History** and **System**.

## Installation

Python 3.11 or newer is required. The simplest way is the installer at the
root of the project (details in [getting-started.md](getting-started.md)):

| System | How |
|---|---|
| macOS | double-click `Install RaceLab.command`, then open `RaceLab.app` |
| Windows | double-click `Install RaceLab.bat`, then the **RaceLab** shortcut |
| Linux | `python3 install.py` |

It creates a virtual environment in `.venv` and installs `carreralib/` and
`racelab/` into it. To do the same by hand:

```bash
cd carrera-app
python3 -m venv .venv
.venv/bin/pip install -e carreralib/ -e "racelab[bt-serial]"  # Windows: .venv\Scripts\pip
```

Optional parts, installed by the installer when they can be (RaceLab runs without them, and
the feature then says it is unavailable): `bt-serial` (Bluetooth serial modules on macOS), `dev` (the tests).
The plugins (bots, camera, IMU) are not installed with RaceLab: each one is downloaded the first time it is
switched on in Settings › Extensions (the bots then restart RaceLab once). Without the bots plugin, an API
agent can still drive in advanced mode with the simple profiles (constant throttle, target pace, rival,
throttle map).

## Running

On the first launch, the welcome screen offers the AppConnect Bluetooth, the
virtual CU, a serial cable or, with the radio hub plugged in, the ESP32 radio; the choice is remembered
(`<data_dir>/settings.json`) and changed afterwards in System → Connection,
without a restart.

From the command line (options are never remembered):

```bash
.venv/bin/racelab                      # last chosen CU (or the welcome screen)
.venv/bin/racelab --window             # in a dedicated window (Chrome/Brave/Edge)
.venv/bin/racelab --sim                # virtual CU
.venv/bin/racelab --sim --stock-firmware   # virtual CU with the stock firmware (bots through C)
.venv/bin/racelab --ble [ADDRESS]      # AppConnect (without an address: search)
.venv/bin/racelab --serial /dev/tty.usbserial-XXXX
.venv/bin/racelab --radio              # the ESP32 radio: the hub on USB, the ESP32 inside the CU
.venv/bin/racelab --classic            # bots off at start
.venv/bin/racelab --scan               # list the AppConnects and serial adapters in range
```

Other options: `--advanced` (with bots), `-c FILE` (TOML), `--host`, `--port`,
`--no-browser`, `--data-dir DIR`, `-v`; see `racelab --help`.

Only one RaceLab runs at a time: starting it again just opens the window.
To stop it: System → "Quit RaceLab" (bots are cut and handed back to the
controllers), or Ctrl+C in the terminal.

Bluetooth on macOS: the first search triggers a permission request for
RaceLab (or for Terminal). Without the permission, macOS kills the process
that touches Bluetooth; RaceLab therefore does this first access in a separate
process ([`racelab/src/racelab/cu/blescan.py`](../racelab/src/racelab/cu/blescan.py))
and shows what to do instead of stopping.

The UI is served on <http://localhost:8130>. To use it from a tablet, set
`[app] host = "0.0.0.0"` in `racelab.toml` (and ideally an `[api] token`), and open
it by the computer's IP address (`http://192.168.1.20:8130`). A name such as
`http://pit-pc.local:8130` is refused (403, protection against DNS rebinding) until it
is listed in `[api] allowed_hosts`.
All the configuration is documented in
[`racelab/racelab.example.toml`](../racelab/racelab.example.toml).

## The Race screen

- Session bar: type, leader's lap or time remaining, **CU start lights** (the
  real state, read from the status), actions (Start / Pause / Resume /
  Finish). `Space` = main action.
- Live ranking: laps, last lap (green = personal best, purple = best lap of
  the session), best lap, gap, interval, fuel (15 steps, like the Driver
  Display), pit stops.
- **The cars**: one card per car, with who drives it, the throttle and the lane button as they are held, and
  one line that says how it is ("Ready", "Game pad lost. The car is stopped."). A tap on it opens the car's
  sheet: see [Who drives each car](#who-drives-each-car).
- Pit stops: only the **Race brain** profile goes to refuel by itself (see
  [Race brain](#race-brain)). With the other profiles, in the CU's fuel mode a bot
  runs dry (flagged as out of fuel; bring it in with Lane at the pit entrance,
  or turn off the CU's fuel mode for long sessions with bots). The fuel mode is the fuel
  switch on the CU (off, on, real): RaceLab cannot change it and follows it.
- `STOP` (or `Esc`): emergency stop of the cars RaceLab drives (game pads, keyboard, computer, programs), not of
  those on Carrera controllers. The button is there as soon as RaceLab may drive a car. It works from every screen, also with a drawer or a dialog open (`Esc` closes it and stops). It can
  only be cleared with the mouse; `Esc` while it is on only says so.
- **Big screen**: a view of the ranking readable from across the room.

## Who drives each car

Three answers, on the car's sheet (tap its card on the Race page): its **Carrera controller**, a **game pad** (or the
keyboard), the **computer**.

**A game pad.** Press any button of a PlayStation, Xbox, Nintendo or other pad (USB or Bluetooth), on any page: RaceLab
says hello and asks which car. Choose with the pad itself (its cross or its stick, then ✕ / A; ○ / B is "later"), with a
finger or with the mouse, let go of everything, and it drives. The next time, on any page, after a reload or a restart, its
first press gives it its car back; it is asked again when somebody else has the car, when it was put down on purpose ("Stop
using this game pad"), and when two pads of the same model could each be the one: nobody guesses. A car driven by the
computer, a program or another pad is only taken after a "yes".

| | Game pad | Keyboard 1 | Keyboard 2 |
|---|---|---|---|
| Throttle | R2 / RT (Nintendo: the left stick, its triggers are on or off) | ↑ | D |
| Lane | ✕ or □ / A or X | → | S |
| Emergency stop | Options / Menu held for 1 s | Esc | Esc |

The car's sheet has everything about its pad: how it is, a test bar, its buttons (**Change**, then press the new one: any
trigger, button or stick direction can be the throttle), another car, and in the **advanced** corner its dead zone and curve.
What is changed is kept for that model of pad. A pad the browser does not know (no "standard mapping") is asked to show its
throttle and its lane button first; it has no emergency stop until one is chosen.

**Lane**: a changer reads the button while the car passes over it, so keep it down until the car is through.

**When a car stops by itself** (throttle 0, lane button up): its pad goes away, RaceLab is no longer the window in front, the
page is hidden, frozen or closed, a link is lost (the CU's, or the page's to RaceLab), and at the emergency stop. After any of
these, and after a pad gets a car, everything has to be let go before it drives.

**During a session** a car is neither taken from its Carrera controller nor given back to it. A player who stops leaves the
car standing, free for another pad; it goes back to its Carrera controller at the end, never to the computer.

**The computer** drives during a session only; **Computer settings** on the car's sheet has its level and the rest (see below).
The first time, RaceLab offers to download it (Settings › Extensions › **Driving by RaceLab**, which is also the master
switch: off, every car is on its Carrera controller; the next pad or the next car given to the computer switches it on again).

**The advanced corner** of the sheet also has an on-screen slider (0 to 15, with a safety detent above 12; it drives as long as
the sheet is open) and **a program**, for the [API](api.md).

**Several screens**: a car driven from one device is not driven from another. Two windows of RaceLab on the same computer
(the Race page and the big screen): the one in front has the pads.

**A car that does not move** may have no number yet, or another one: **Give a car the number N**, on its sheet, goes through it
in three steps (CODE on the CU, then the lane button of the pad or of the Carrera controller). RaceLab cannot see the CU's
lights, so it asks you.

How many pads is up to the browser, which also shows them only after a press of a button: 8 in Chrome, Brave and Edge from
version 155 on, 4 before; Safari and Firefox set no limit of their own. Connect them to the computer RaceLab runs on: a browser
may refuse to show pads to a page that comes from another machine without https.

## Auto driver profiles

How the computer drives a car: its **profile**, chosen in **Computer settings** on the car's sheet, under Advanced settings:

| Profile | What it does |
|---|---|
| Constant throttle | A fixed throttle. The simplest way to tune a car. |
| Target pace | Adjusts the throttle after each lap to hold a lap time. A lap much longer than the best is read as an off-track moment: the bot lifts off, then slowly climbs back. |
| Throttle map | A throttle per portion of the lap (straights, corners), timed from the last line crossing. |
| Rival | Follows another driver's pace, with a margin. |
| Corner speed (map) | Drives from the car **positions** and the track **shape** (see below). |
| Race brain | Drives with Corner speed or Target pace, and also changes lane and pits for fuel by itself (see [Race brain](#race-brain)). |

**Corner speed (map)** ("AI driver v1") needs the car positions and the track shape. The virtual
CU provides both; on a real track a [track connector](api.md#track-connector-track-shape--positions)
(for example the camera) must be running and must send `length_m` with the shape (the lap
length in metres, or `[lane 0, lane 1]`), otherwise the profile cannot scale the corners. How it
works:

1. From the shape it computes the curvature of the track and, for each lane, a target speed:
   `sqrt(a_lat / curvature)` in corners, reduced by the margin, and a backward pass so that the
   target already drops before the corner (braking distance of the motor).
2. Every 50 ms it predicts the car's speed one latency ahead (0.1 s) with a model of the motor,
   and picks the throttle that reaches the target speed of the road just ahead: it lifts when the
   car is above it. The throttle never exceeds the profile's **cap**.
3. It learns each corner's limit during the session: +3 % on the corner's speed after a clean
   pass at the target, -8 % and frozen after an off track (the car's `off` flag, or a lap much
   slower than the best, blamed on the corner where the most time was lost). Factors stay between
   0.5 and 1.5, and a frozen corner never goes up again. They are forgotten at the next session,
   after an emergency stop or when the profile is saved again.
4. Without fresh positions (older than 500 ms), without a shape, or with a shape that has no
   `length_m`, it holds the **target lap time** instead (shown as "Lap time to hold without
   positions"), so a lost camera never leaves a car without a driver.

Settings: **Grip at start** (m/s², lateral acceleration assumed in corners: lower is more
careful, the learning raises it corner by corner; 8-12 is a good start for the virtual CU),
**Margin** (%, taken off every target speed), **Throttle cap** (the highest throttle the profile
ever sends; the global `max_throttle` of the safety settings still applies on top).

## Race brain

**Race brain** is an Auto profile that adds decisions to a driving profile. In **Settings** you pick:

- **Pilot**: the driving model, *Corner speed (map)* (default) or *Target pace*, with its few settings
  (the list comes from the app, so a new pilot shows up there by itself). Keep the cap low for a first
  real run, as with Corner speed.
- **Lane changes**: *Keeps its lane*; *Fastest lane* (times both lanes on clean laps, then keeps the
  faster one if it is at least 2 % faster); *Overtakes* (changes lane behind a slower car closer than
  the set distance, only if the other lane is free alongside, otherwise like Fastest lane);
  *Alternates lanes* (every N laps, for tests).
- **Pit stops**: *No pit stop*; *Pits when low* (it measures the fuel used per lap and pits when the
  fuel left after the next lap would be under the reserve, 2 laps by default; never in the last lap of
  a race, never when the tank is enough to finish, never twice within 5 laps); *Pits once, at once*.
  In the pit lane it drives at the **pit lane throttle**, stops in the middle of the pit zone until the
  tank is full, then leaves. It needs the CU's **fuel mode** and **pit lane** on.
- **Pit zone**: entry and exit in % of the lap from the line, only if the track map has no pit zone (a
  camera map does not have one yet: park the car at the pit entry and read its `s` in the API state).

Lane changes and pit stops need **live positions** (the virtual CU, or a camera connector with the
cars' speed) and a track map in metres with its lane changers. The brain sends each request between
about 2 m and 1 m before the changer or the pit entry (closer when slower), once per pass, never from
the pit lane; without positions it only drives (like Corner speed without positions) and never guesses.
The car's chip says what it is doing ("Pit stop this lap (fuel 3/15)", "Lane 1 is faster"…) and, when
it cannot, why ("needs live positions (camera)").

For tests, **Pit now** and **Change lane at the next changer** (in the same Settings) send one request
to the running brain, timed like its own. The STOP button, the session state and a lost link still cut
the car whatever the brain plans, also while it is stopped in the pits.

## The other screens

- **Session**: prepare a session. Pick the type (Practice, Qualifying, Race,
  Endurance, Elimination; with the computer also "Beat the computer" and "AI
  training"), set its parameters (laps, duration…) and the drivers, then
  "Put on grid". The rules of each type are in
  [architecture.md](architecture.md#session-types-racemodespy).
- **History**: the recorded sessions, with their results and lap charts.
- **Settings**: car setup (speed, brake, tank through the CU keys), voice and **Extensions**: one switch per
  plugin (Driving by RaceLab, Camera, Tracking without a camera), drawn from each plugin's `plugin.json`. The first
  time one is switched on, a window says what it adds and what gets downloaded; RaceLab then installs
  it and switches it on (the bots restart RaceLab once). Afterwards it stays on across restarts until
  switched off. A plugin with its own page shows a link on its card.
- **System**: CU connection, CU buttons, updates, with bots on the bots source
  and the controller interface, **Advanced options** (folded: CU firmware,
  raw console, full debug log) and Log, plus "Quit RaceLab".
- **Devices** (top-bar chip, shown while the radio hub, the ESP32 on USB, is plugged in; also in System under
  the CU link): every ESP32 the hub hears (the cars' IMU sensors, later the CU's own), online or when last
  seen, signal, version, "Update" over the radio (~1 min; a car stays on the powered track, and goes back to
  its previous version by itself if anything goes wrong), its car number and its radio power. Images: import
  a `.bin`, or "Build from source" when PlatformIO is installed. Details: `firmware/esp32/README.md`.
  Under "Tracking without a camera" in Settings, its position sources: line passes, IMU per car (and the device
  it comes through), camera.

### Voice (Settings › Voice)

Both switches are off by default and set **per device**: the computer or tablet with the speaker talks, the
others stay silent (one RaceLab tab per browser talks and listens: the one where you switch it on).

- **Spoken announcements**: start, final lap, session-best lap ("Meilleur tour, Jean, 6 secondes 13"),
  winner and end, false start, emergency stop; tick the ones you want, **Try** says one. A stale
  announcement (more than 3 s late) is dropped, the emergency stop cuts whatever is being said.
  **Voice**: the browser's, or **Natural (RaceLab)**: a neural voice generated on the RaceLab computer
  (Piper, French only, offline; installed once with its button, about 90 MB). If it fails, the browser
  voice says that phrase.
- **Say "stop stop" for the emergency stop**: the device listens to its microphone; "stop" (or "arrête")
  twice within 2 s does what the STOP button does. It only listens while STOP is shown (bots on), shows
  "Listening: STOP" in the top bar, and says when it cannot (microphone refused, another tab, bots off).
  An extra, never a replacement for the STOP button, Escape or the controllers; depending on the browser
  the sound may go to its speech service (Chrome: Google, Safari: Apple).

### Where the cars are (Race map)

With a map of the track, the Race page draws each car. Sources, combined by the **Tracking without a
camera** extension: the CU's line crossings (always), the cars' IMU sensors over the radio, the
**Camera** extension. A car whose position is uncertain is drawn faint with a dashed ring; a car whose
lane is not known sits between the lanes. With our hardware 8 firmware the CU also tells which lane each
car crossed the line on (one sensor per lane): the lane is then known at every lap, even without IMU or
camera, once the merger has learnt which sensor is which lane (it learns it from a car whose lane the IMU
or the camera knows, or set `cu_sensor_a_lane` in its settings).

Camera latency: the camera page has **Measure on the screen**: point the camera at the screen, the page
flashes for 10 s and fills the latency in. A wired webcam does much better than a phone over the air.

## Bot safety — what the app guarantees

RaceLab reaches the cars with the stock firmware's `C` command (one frame for
the 6 slots) on a V338/V339 CU, or with the bot module's `B` command on a CU flashed
with it; the choice is automatic (`bot_transport` in the configuration). It
follows the rules of [bot-protocol.md](bot-protocol.md):

| Situation | `C` (stock CU) | `B` (bot module) |
|---|---|---|
| connection (first) | a frame that hands back every slot (`00`) | probe `B0A`, then `B<s>A` on the 6 slots (a previous crash may have left a bot active) |
| active bot | the 6-slot frame on every change, resent every 300 ms | its throttle, at most 1 change per slot per rail cycle, resent every 500 ms |
| lights on / false start, session stopped, car finished | throttle 0 | throttle 0 |
| AI agent silent > 600 ms or disconnected | throttle 0 (the bot keeps the slot) | same |
| hand-back test (ops `test.*`, see api.md) | `C` heartbeat paused for up to 3 s on purpose, the CU hands the slot back; the pause ends by itself, on STOP and on link loss, and the bot is zeroed, never resumed | not applicable |
| E-STOP | throttle 0 (`P`) on every bot, before any other frame | `B<s>0` on every bot, before any other frame |
| link lost then recovered | throttle 0 on every bot **before** any other command, faders back to 0 | same |
| shutdown (Ctrl+C, SIGTERM, Quit) | a frame that hands back every slot | throttle 0 then `B<s>A` on each bot |
| never | `G` (bootloader), `E`/`F` (firmware blocks) outside a firmware update | same |

**If the app goes silent** (process killed, Mac shut down, Bluetooth lost for
good), the CU takes over by itself: with `C`, about 750 ms after the last frame
every car is back on its controller (a car with no controller plugged in
stops); with the bot module (`v339-bot.5`), about 1 s after the last command the
bot cars are held at throttle 0. Still: keep a hand near the track's power
supply during the first tests.

### A 7th car (our hardware 8 firmware, 8401 and up)

With that firmware RaceLab can also drive car 7, which stays the CU's Ghost on any other CU: it has its card on the Race
page like the six others (a game pad, the keyboard, the computer, a program), with the lane button and STOP. No Carrera
controller reaches it, and the CU counts no fuel for it. The car must first be coded to it: alone on the track, CODE on
the CU, then the lane button of the pad that has car 7. Whether a Carrera car
then follows is not known yet: it may take itself for a ghost and drive on its own, and **STOP does not stop a
ghost** (cut the track's power).

## Before the first real test: the bench

Before racing against bots on a real track — and after every firmware flash —
check with the **car lifted**, wheels in the air:

1. Car 1, on its sheet: **Advanced**, the on-screen slider at 3: the wheels turn slowly; at 6,
   faster; at 0, they stop.
2. Throttle 1 = the minimum, not a cut-off; the slot's physical controller is
   ignored while the bot is active, and takes over again afterwards.
3. Lane button over a switch: a single change per press.
4. STOP (or Esc): the car really stops.

5. Quit RaceLab (or cut the Bluetooth): within a second the car is back on its
   controller (`C`) or stopped (`B`).

If the real throttle does not follow the setpoint, or the switch is inverted,
please open an issue with the CU version shown in System → Connection.

## The CU by radio (ESP32)

For a hardware 8 CU fitted with an ESP32 in place of the Carrera Bluetooth module
([firmware/esp32/README.md](../firmware/esp32/README.md), "The CU node"), running
[our firmware](../firmware/hw8/README.md) (version `8400` and up).

1. Plug the hub (the ESP32 on USB) into the computer, then start RaceLab: "Radio hub found" in the log, and
   the Devices chip in the top bar lists "Control unit (CU)" once the CU is switched on.
2. System → CU link → "Radio (ESP32)" (offered while the hub is plugged in) → Connect. Under it: whether the
   CU's ESP32 is heard, and the share of exchanges lost.
3. The link shows `v8400`, bots "ready"; everything works as over Bluetooth, faster (a status every ~40 ms
   instead of ~130 ms).

Range: the link works with losses (what is lost is asked again), but past half of the exchanges lost the bots'
cars may stop for a moment, and a lap whose reply is lost is not counted. Keep the hub in sight of the CU;
the line under the Radio choice and the API's `state.link` (`loss_pct`, `timeouts`, `late`, `rtt_p95_ms`) say how it goes. The hub
unplugged or the CU switched off: the link is lost, bots held at 0, and it reconnects by itself.

## Updating RaceLab

**System → Updates**. RaceLab looks for a new version when it starts and every 6 hours; nothing is installed until you
press **Update and restart** (outside a session). It downloads the version from GitHub, checks it, restarts, and the open
pages come back by themselves: a few seconds, or up to 2 minutes when a new version needs new components. You can close the
window meanwhile: RaceLab opens it again.

- Only versions that passed every test on GitHub are offered, including a real update on Windows and on macOS.
- It is all or nothing: if the download is cut, a file is locked, a component cannot be installed or the new version does
  not start, the version you had comes back and the card says why. If the computer is switched off half way, the next start
  ends the update first (up to 2 minutes before the window opens). **Try again**, or install by hand: download the
  [zip](https://github.com/CarlosMagni/flatout/archive/refs/heads/main.zip), unzip it over the folder, run the installer.
- Your settings, garage, tracks and sessions live in `~/.racelab` (Windows: `C:\Users\<you>\.racelab`): an update never
  touches them. On Windows, `racelab.log` in that folder tells what happened.
- Versions older than 27 December 2026 wipe the reason of a failure at once. If one of them offers a new version that never
  installs, Windows may be missing the certificate of github.com: open a Command Prompt, run `curl -I https://github.com`
  once, and update again; or install by hand one last time. Newer versions bring their own list.

## Updating the CU firmware

**Which CU do I have?** System → Connection shows its version, e.g. `5339`: the first digit
is the hardware, the rest the firmware.

| Version | Hardware | Firmware update from RaceLab | Bots |
|---|---|---|---|
| `5336`, `5337` | 5 (AVR) | yes: update to the stock `5339` | after the update |
| `5338`, `5339` | 5 (AVR) | not needed | yes, as it is (`C`) |
| `8339` and other stock `8…` | 8 (STM32, newer sets) | no: RaceLab's images are for hardware 5, and the app refuses to flash another one | through a [controller interface](controller-interface.md); most likely also as it is (`C`) on a USB-serial cable in the PC-Unit socket (untested; never through the Carrera Bluetooth module, which drops `C`) |
| `8400` and up | 8, with [our firmware](../firmware/hw8/README.md) | yes, over the Bluetooth module, the cable or the radio (hardware 8 images only) | yes (`C`, or `E` through the Bluetooth module) |

**Not needed for bots** on a V338/V339 CU. Panel **System → Advanced options** (folded
by default; it opens by itself during an update or a recovery): the app lists the repository's `.HMF` images
and the ones you imported (import button), then flashes the CU through the AppConnect or the serial
cable, using the procedure of `carreralib.fw` (`GB`, then one `.HMF` line per
`E` command, split into 18-byte `F` blocks over BLE). The frames are described
in [protocol.md](protocol.md).

- Only outside a session, with the CU connected; confirm by typing `FLASH`.
- Before `GB`: bots at throttle 0 then handed back to the controllers, command
  queue emptied; during the flash nothing else is sent to the CU and the app
  refuses any other command (orange banner on every screen).
- After the last line, the app waits for the restart, reads the version again
  and probes the bot module: "bots module" after a bot image, "stock firmware"
  after the stock one = the flash worked.
- If interrupted (button, link lost, app closed): the CU stays in its factory
  bootloader, which is never rewritten. **Recovery mode** = send the image
  again from the first line without going through `GB` again.
- Duration: about 2 to 3 min over BLE for an image of roughly 900 lines, about
  1 min over serial, 1 to 2 min over the radio (more when exchanges are lost: each lost one costs 0.4 s;
  10 s without any reply ends the update, and recovery mode works over the radio too).
- The panel lists the images built from source (`firmware/build/`, with their tag,
  e.g. `v339-bot.5`) and the ones you imported. If they are not built yet, **Build the
  images** builds them on this computer (`firmware/build.py`; needs Docker, a few minutes
  the first time). Images are identified by the
  SHA-256 of the file, never by its name: known builds are labelled (recommended,
  stock, superseded), known-defective bot builds are shown in red and **cannot be
  flashed**, anything else is shown as an unknown image.
- The `.HMF` is encoded by Carrera: the app checks its structure (hexadecimal
  lines in quotes, consistent lengths), not its content. To go back to the
  original firmware, flash `v339-stock` (built with the others, `firmware/build/v339-stock.hmf`).
- The flash can be tested without risk with `racelab --sim --stock-firmware`:
  the virtual CU simulates the bootloader and restarts on the flashed image.

## RL agent

See [api.md](api.md) (protocol) and [`racelab/examples/`](../racelab/examples)
(Python client, Gymnasium environment, basic agents). In short:

```python
from racelab.client import RaceLabClient

async with RaceLabClient(agent="my-agent") as c:
    await c.claim(0, free=True)    # slot 1, driving outside a session allowed
    await c.act(0, throttle=6)     # resend within 600 ms (dead-man switch)
```

Car positions: `state["positions"]` (same format everywhere). With the virtual
CU they come from the simulator; on the real track, from a **track
connector** (camera, estimation…) that also declares the shape of the
circuit — see [api.md](api.md) and
[`racelab/examples/track_connector.py`](../racelab/examples/track_connector.py).
Without a connector: no map, and the agent only has line crossings and lap
times.

## Development

```bash
cd racelab && ../.venv/bin/python -m pytest -q            # app: link, bots, simulator, engine, API
cd carreralib && ../.venv/bin/python -m pytest tests -q   # carreralib: B commands, BLE link
```

- [architecture.md](architecture.md): contracts between modules (CU link,
  simulator, race engine, bots, API).
- `racelab/src/racelab/cu/`: CU link (single thread, priority queue, bot watchdog)
- `racelab/src/racelab/sim/`: virtual CU + track + physics
- `racelab/src/racelab/race/`: race engine, modes, position tower, recording
- `racelab/src/racelab/bots/`: software drivers and profiles
- `racelab/src/racelab/api/`: HTTP/WebSocket server; `racelab/src/racelab/web/`: the UI (JS, no build step)
- `carreralib/` was extended: `setbot` / `botlane` / `botrelease`, and a BLE
  link that reports a drop instead of staying silent.
