# RaceLab user guide

The race app for Carrera Digital 124/132 tracks: timing, sessions, position
tower, and **software drivers** ("bots") on the CU as it is — no firmware
update (the stock firmware's `C` command, see [bot-protocol.md](bot-protocol.md)).
A WebSocket/REST API lets an agent (RL) drive one or several of the 6 cars,
without a controller.

The app runs a race as the official app does, everyone with a controller.
Extras appear only once switched on, in Settings → **Extensions**:

- **Bots**: the computer can drive any of the 6 cars (autopilot, manual
  fader, or an agent through the API), next to the hand controllers; also "Beat
  the bot" and "AI training" sessions and a diagnostic console. Available on a
  CU with firmware V339 (the current one) or V338, or one flashed with the bot
  module. An older CU can be updated to the stock V339 from System → Advanced
  options.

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
.venv/bin/racelab --sim --eight-cars       # virtual CU that drives eight cars (our firmware 8402)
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
- **Bots**: switch them on in Settings → Extensions; a **BOTS** chip and a
  **STOP** button then sit at the top of every screen. Then one switch per car: on, the
  computer drives it; off, its controller does. A car you switch on starts
  in **Manual** (throttle 0: it takes the car, nothing moves until you push the
  fader). How it drives: **Auto** (autopilot: constant throttle, target lap time,
  throttle map, rival or corner speed — **Settings**, see
  [Auto driver profiles](#auto-driver-profiles); it waits for the race to start),
  **Manual** (0–15 fader with a safety detent above 12) or **API** (an external agent). The Lane button
  = lane change at the next switch. **Turn bots off** hands every car back.
- Pit stops: only the **Race brain** profile goes to refuel by itself (see
  [Race brain](#race-brain)). With the other profiles, in the CU's fuel mode a bot
  runs dry (flagged as out of fuel; bring it in with Lane at the pit entrance,
  or turn off the CU's fuel mode for long sessions with bots). The fuel mode is the fuel
  switch on the CU (off, on, real): RaceLab cannot change it and follows it.
- `STOP` (or `Esc`): emergency stop, throttle 0 on every bot. It works from every
  screen, also with a drawer or a dialog open (`Esc` closes it and stops). It can
  only be cleared with the mouse; `Esc` while it is on only says so.
- **Big screen**: a view of the ranking readable from across the room.

## Players: console controllers and keyboards

One player per car, with a PlayStation, Xbox or other pad (USB or Bluetooth) or on one of two keyboard layouts, next to
the Carrera controllers and the bots. It needs the **Bots** extension on, and a CU that takes bots.

1. Open **Settings**: the players are under the Bots switch (**Controllers**, above the cars of the Race page, leads there).
2. Press the trigger or a button of a pad: it appears with the next free car and its colour, and the gauge follows the trigger.
   A car the computer drives is not a free one; if none is left, the card asks which. The keyboards have a button each.
3. From then on the pad has its car, on every page and after a reload: a press is enough. It takes the car from its
   Carrera controller, so only outside a session. After a restart of RaceLab, or with the bots off and on again, the car
   is its controller's until the next press: never the computer's.

| | Pad | Keyboard 1 | Keyboard 2 |
|---|---|---|---|
| Throttle | R2 / RT | ↑ | D |
| Lane | cross or square / A or X | → | S |
| Emergency stop, every car the app drives | Options / Menu held for 1 s | Esc | Esc |

**Lane**: a changer reads the button while the car passes over it, so keep it down until the car is through.

A car stops (throttle 0, lane button up) when its pad goes away, when RaceLab is not the window in front, when the page is
hidden, frozen or closed, when a link is lost (the CU's, or the page's to RaceLab), and at the emergency stop. After any of
these the trigger has to be let go before it drives again.
Each line of the card says what is wrong, if anything.

The button at the end of a line has the car, the buttons, the dead zone and the curve; they are kept for that model of pad.
A pad the browser does not know (no "standard mapping") first asks to squeeze its trigger, or push a stick, all the way and let go. On a pad
whose triggers are plain buttons (Nintendo Switch) the throttle is all or nothing: **Throttle**, then push a stick, gives
the travel back.

How many pads is up to the browser, which also shows them only after a press of a button: 8 in Chrome, Brave and Edge from
version 155 on, 4 before; Safari and Firefox set no limit of their own. For more, open RaceLab on a second computer: each
has its own players.

## Auto driver profiles

The profile of an **Auto** car is chosen in **Settings** (the gear next to the switch):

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
  Endurance, Elimination; with bots also "Beat the bot" and "AI
  training"), set its parameters (laps, duration…) and the drivers, then
  "Put on grid". The rules of each type are in
  [architecture.md](architecture.md#session-types-racemodespy).
- **History**: the recorded sessions, with their results and lap charts.
- **Settings**: car setup (speed, brake, tank through the CU keys), the
  [players](#players-console-controllers-and-keyboards) (with bots on) and **Extensions**: one switch per
  plugin (Bots, Camera, Tracking without a camera), drawn from each plugin's `plugin.json`. The first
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

With that firmware the bots can also take slot 7, which stays the CU's Ghost on any other CU: switch it on and to
**Bot** in Session → Drivers, then it has its card on the Race page like the six others (computer, on screen, keyboard
or gamepad, program), with the lane button and STOP. No controller reaches it, and the CU counts no fuel for it. The
car must first be coded to it: alone on the track, CODE on the CU, then **Lane** on card 7. Whether a Carrera car
then follows is not known yet: it may take itself for a ghost and drive on its own, and **STOP does not stop a
ghost** (cut the track's power).

### Eight cars (our hardware 8 firmware, 8402 and up)

Cars 1 to 4 are ordinary Carrera cars; cars 5 to 8 run this project's program in their own decoder
([how it works](../firmware/hw8/docs/eight-cars.md); none of it has run on a real track yet). To try it without
hardware: `racelab --sim --eight-cars`.

1. Take every Carrera car coded 5, 6 or 7 off the track, and the ghost and the pace car. A 5 or a 6 left there gives its
   laps to another car, and a 6 changes lane at every changer.
2. **System → Eight cars**: switch it on. The CU keeps it through a power cut. Drivers 7 and 8 are then two ordinary
   ones in Session → Drivers, kept from one evening to the next; switched off, the Ghost and the Pace car are back.
3. **Give each car its number**, on the same card. A car without one stands still with its headlights blinking all the
   time: only one like that on the track at a time, the others can stay. It takes the number: its headlights blink it
   (7 times for car 7), then stay on; leave it on the track until then. To change a number, say which one the car has
   now: it forgets it first.
4. Who drives: cars 5 and 6 have the Carrera controllers coded 5 and 6, or **Bot** like the others. No controller
   reaches 7 and 8: **Bot** in Session → Drivers, then the computer, the fader, a pad or a program on the Race page.
5. Before a race: a slow lap with each car (is it counted for the right one?), a changer with the lane button held and
   without, then STOP. It stops the cars RaceLab drives, not those on Carrera controllers.

Cars 5 to 8 have no fuel and no pit stop, and the CU's Speed, Brake and Fuel levels do nothing to them: for a child,
lower **Throttle at full trigger** on the same card (only when somebody drives the car from RaceLab). 7 and 8 make no
false start. With a pit lane adapter, its own lap count must be off. Add the cars one at a time: the current of more than
four was never measured.

**"Two cars have number 7"**: that number crossed the line twice within 2 s. Both follow one trigger: take one off, or
give it another number.

## Before the first real test: the bench

Before racing against bots on a real track — and after every firmware flash —
check with the **car lifted**, wheels in the air:

1. Car 1 switched on, **Manual**, fader at 3: the wheels turn slowly; at 6,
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
