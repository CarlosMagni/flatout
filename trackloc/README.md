# trackloc — camera localisation for RaceLab

`trackloc` watches the track with one camera (an iPhone through macOS Continuity Camera, or a
webcam) and publishes **the track shape and the position of every car** to RaceLab, through the
documented [track connector](../docs/api.md#track-connector-track-shape--positions) messages
(`track.set`, `track.positions`). Agents then read the same `state["positions"]` on the real
track as on the virtual CU.

It is a separate package: trackloc imports RaceLab (its client), RaceLab never imports trackloc.
Any other localisation method (light gates, IMU, an estimator) can replace it by sending the
same two messages.

## Install

```bash
.venv/bin/pip install -e carreralib -e racelab -e trackloc   # from the repository root
source .venv/bin/activate    # in every new terminal: `python -m trackloc` needs the venv
```

macOS asks for the camera permission the first time a terminal runs a camera command: accept it
(System Settings → Privacy & Security → Camera → your terminal app).

## Quick start: the circuit you drew in RaceLab (no marker, no discovery lap)

If the circuit is assembled in RaceLab's track editor (and selected as the layout in use), that drawing **is** the map:
a slot car is a bead on a wire, so it can only be on one of the two lanes of the drawing. trackloc only has to find where
the drawing lies in the camera image.

```bash
python -m trackloc calibrate --camera iphone --racelab-url ws://127.0.0.1:8130/ws    # cars drive ~20 s, one per lane
python -m trackloc run --camera iphone --racelab-url ws://127.0.0.1:8130/ws --slots 0,1   # --map defaults to that calibration
```

Or from the page (`serve`): **Fit the camera to the circuit** (*Caler la caméra sur le circuit* in French): it records about 20 s, registers,
draws the circuit on the camera picture (check that it follows the rails), shows the residual and a quality flag, and
**Start again** (*Recommencer*) redoes it. Nothing else to set. Cars are NOT moved: put a car on each lane and drive them
(a human, or a bot started from RaceLab) during the recording. If you cannot, **Pas de voitures ? Cliquer 4 points**: click 4
points on the camera picture and the same 4 on the drawn circuit.

- **What is published.** Each detection is mapped onto the plan and snapped to the nearest lane polyline: `lane` and `s`, the
  fraction of the centre line from the finish line (what `track.positions` expects), exactly RaceLab's own drawing. trackloc does
  not call `track.set`: RaceLab already shows the layout (pit, sectors, borders). The uncertainty of a detection comes from the
  local metres per pixel and the registration residual.
- **Registration** (`plan.py`, `fit_plan`). The camera sees the table plane: image to plan is a homography. From the blobs of the
  recording (background median, background subtraction, nothing else is needed): coarse guesses from a pinhole camera model (focal
  length, tilt, roll, every rotation of the ground, mirrored or not) scored on a distance field of the lanes; a random search
  brings the best ones into the right basin; then a Levenberg-Marquardt polish on the signed distance of every point to its
  lane (robust weights, outliers ignored). The flag: `good`, `rough` (residual above 3 cm or part of the lap unseen),
  `ambiguous` (another position fits as well: a symmetric oval is the same after a half turn; or cars on one lane only, so the
  lane labels may be swapped) or `bad` (refused). If the CU reports finish-line crossings during the recording, the car's
  position at a crossing must be on the finish line: that settles a symmetric circuit. With 4 clicks given they are the first
  guess (or the whole answer when no car was seen).
- **Accuracy (synthetic, 1 px noise, 5 % outliers, cars on both lanes).** Camera 30 to 55 degrees from the vertical, circuit
  filling the picture: residual about 1 cm, error on the plan median about 1 cm and 95 % under 3 cm, right lane for every
  held-out detection; with a camera more than about 60 degrees off the vertical (a grazing view) the search may miss: the flag
  then says `rough` or `ambiguous`, aim higher or click 4 points. Along a straight the position along the track is only fixed by
  the curves at its ends: expect a few cm there (a stadium: up to 15 cm without crossings).
- **Every position carries its time.** Published cars have `t` (host monotonic seconds of the position: the frame's capture time,
  latency removed, predicted forward when published later) and, once crossings synchronised the clocks, `cu_ts` (the same instant
  on the CU clock, ms, 32 bits). RaceLab keeps the fields it knows; `--fusion-url` posts them all, with `t` at the top of the
  body too (`{cars: [...], t}`), so the fusion add-on can place each position in time.
- **Old path kept.** Without an assembled circuit (or without cameras that see the cars), `map` (discovery lap, printed marker)
  works as before and `run --map` takes either kind of map file.

## On the track, step by step (map discovery: printed marker, a car driven for you)

1. **Place the camera** 1.5–2.5 m above the track, looking down (it does not need to be exactly
   overhead: 40–90° works). It must see the whole track. Fix it: a bumped camera is re-registered
   automatically, but a stable one is better.
2. **Print the marker**: `python -m trackloc marker` writes `trackloc_marker.pdf` (ArUco
   DICT_4X4_50, id 0, black square 150 mm). Print at 100 % (no "fit to page"), on matt paper, glue
   it flat on a board. **Measure the black square with a ruler**. Lay it flat on the table, next to
   the track, in view, and leave it there.
3. **Check the camera**: `python -m trackloc probe` lists the cameras with their real resolution
   and frame rate. `--camera` then takes any of:
   - an **index**: `--camera 1`;
   - a **part of the name**: `--camera iphone`, `--camera "desk view"` (case does not matter; it
     survives a change of numbering when a device comes and goes);
   - a **stream URL**: `--camera rtsp://192.168.1.20:8554/live` (an IP-camera app on a phone,
     another computer; `--ffmpeg` also accepts it);
   - **nothing**: the command lists the cameras and asks which one.
4. **Aim the camera.** The OpenCV build is headless (no window), so `preview` serves a small page for it:
   ```bash
   python -m trackloc preview --camera iphone            # then open http://127.0.0.1:8140/
   python -m trackloc preview --camera 1 --map track_map.json   # also draws the lanes of a map you already have
   python -m trackloc preview --camera 1 --snapshot aim.jpg     # no browser: one annotated JPEG per second
   ```
   Live view at about 10 fps with: the **marker** outlined and "marker OK / not found" (it gives the metres: lay it
   flat, in view, bigger than about 50 px), the real **resolution and frame rate**, a **coverage** hint (does the
   track fill the frame, does an edge cut it: from the `--map` lanes, otherwise from where things were seen moving),
   an **outline of whatever moves**, and a warning when the *whole* picture keeps changing (exposure, focus or
   white balance not locked). The page (English / French switch) and the terminal show the same checklist:
   - lock exposure, focus and white balance (iPhone: touch and hold the picture until AE/AF LOCK shows);
   - a fixed 30 or 60 fps (no automatic frame rate);
   - a rigid mount;
   - flicker-free light (no bands rolling across the picture);
   - the whole track in view, with a margin;
   - the marker flat on the table and visible.

   It is read-only and moves nothing: it serves on `127.0.0.1` only (no option for another address), answers `GET`
   only, refuses a `Host` that is not a loopback name (DNS rebinding) and requests the browser marks cross-site,
   sends no CORS header and a strict Content-Security-Policy, and imports neither the RaceLab link nor the driving
   code. `--lang fr` for a French terminal and picture, `--duration S` to stop by itself, `--video FILE` to try
   the page without a camera. With `--map`, the lanes are drawn as recorded: a bumped camera shifts them (`run`
   re-registers the map, `preview` does not).
5. **Record first** (always useful, everything below can be replayed offline):
   ```bash
   python -m trackloc record --camera 1 --duration 120
   ```
   Video + per-frame timestamps + RaceLab events (crossings, bot throttles), on one clock, in
   `~/.racelab/trackloc/<date>-record/`.
6. **Map the track** (alternative to `calibrate`; RaceLab running and connected to the CU, no session running, no parked car
   on the track):
   ```bash
   python -m trackloc map --camera 1 --slot 0 --marker-size 0.150
   ```
   RaceLab drives the car on slot 0 at a low throttle (4/15; raised by one if it stalls, never
   above `--cap`, emergency stop if it still does not move), first on one lane, then changes lane
   for the other. The car is always handed back at the end, on Ctrl-C and on any error. Result:
   `track_map.json`. Options: `--background empty` (take the background from the empty track
   first), `--lanes 1`, `--track-length-m` (known length of lane 0: rescales the metres).
7. **Run**:
   ```bash
   python -m trackloc run --camera 1 --map track_map.json --slots 0,1 --debug overlay.mp4
   ```
   The map appears in RaceLab and the cars move on it. `--record DIR` records at the same time.
   With several cars parked on the track, add `--identify` (see [Roll call](#roll-call)) to name them all before
   tracking starts, instead of waiting for each to cross the finish line.
8. **Measure the latency** on a recording and pass it back (`--latency`):
   `python -m trackloc replay <recording> --map track_map.json` prints how far the crossings say
   the positions lag behind, and the `--latency` to use. Map again with it: the finish line depends on it.

## From the browser

Everything above, from one local page: `serve` is the connector's own web page (RaceLab only shows a card that links to it).

```bash
python -m trackloc serve                      # RaceLab on ws://127.0.0.1:8130/ws; then open the address it prints
python -m trackloc serve --camera iphone --map track_map.json --lang fr --port 8140
```

The address ends with `?k=<key>`: the key is new at every start, and the page needs it for every action (open the address
printed in the terminal, or click the connector card in RaceLab). The page (English / French switch, plain JavaScript, no
CDN) has:

- **Camera**: the listed devices or a stream URL (`rtsp(s)://` and `http(s)://` only), then *Open the camera*. The live
  preview with the same overlay as `preview` (marker, resolution, frame rate, coverage, what moves) runs all the time. The
  **marker size** field is in millimetres (measure the black square), the **latency** field in milliseconds (0 if unknown).
- **Fit the camera to the circuit** (the drawn circuit, see above: one button, *Recommencer*, and the 4-click fallback; it comes first), **Record** (optional duration), **Map** (car 1-6, throttle 1-8 of 15, one or two lanes, background median or empty
  track), **Name the cars** (roll call of the cars you tick), **Run** (cars, optional roll call first) and a big **STOP**.
  Cars are numbered 1-6 as in RaceLab. Map, the roll call and Run with a roll call move cars: the page first asks, for example
  "A car will run at throttle 4/15: keep a hand on STOP in RaceLab".
- A **status line** (idle, recording, mapping, identifying, running, error; crossings seen during a map), the last log lines,
  and a **map summary**: length, lanes, blind zones, how the metres were obtained, and the camera latency still missing
  from the frame times, estimated from the finish-line crossings when a *Run* ends (a *Use* button copies it to the
  latency field; map again with it, the finish line depends on it).

How it works and what it guarantees:

- The actions are the commands' own code (`trackloc/actions.py`: `do_record`, `do_map`, `do_identify`, `do_run`), run in a
  background thread **of the `serve` process, not in the browser**: closing or reloading the tab stops and orphans nothing,
  and STOP works after a reload (`/status` says what is running). One action at a time (a second one gets HTTP 409). The page
  owns the one open camera and shares its frames with the preview and the running action.
- Every refusal and every hand-back of the commands is unchanged: `map` and the roll call drive the cars at a low throttle
  (the page never asks for more than 8/15), refresh it, and in a `finally` always send throttle 0 and unclaim, on STOP, on
  an error, on a lost link; the roll call refuses while a session runs, while E-STOP is on or when the CU link is down.
  **The emergency stop stays in RaceLab**: STOP here ends the action and hands the cars back, it is not an E-STOP.
  Ctrl-C of `serve` stops the action and waits for that hand-back before the process exits.
- Security: it listens on `127.0.0.1` only (no option for another address); a `Host` that is not a loopback name of its port
  gets 421, a cross-site request (`Sec-Fetch-Site`, `Origin`) 403 (the same guards as `preview`); every POST needs the random
  per-run key in the `X-Trackloc-Token` header (403) and a JSON body (415); a moving action needs `confirm: true`; every
  value is checked on the server (slots 0-5, throttle 1-8, stream URL schemes, no file path); strict Content-Security-Policy,
  no cookies, no CORS header.
- **Connector card.** Once connected to RaceLab, `serve` calls `connector.set` (name "Camera (trackloc)", this page's address,
  and the status) on a connection of its own that claims nothing, updated on every change; RaceLab clears it when `serve`
  stops. If RaceLab is not running yet, `serve` keeps retrying (Record then saves video only; the other actions need RaceLab);
  an older RaceLab that does not know the operation gets one warning in the terminal and no card.
- Map and recordings go to `~/.racelab/trackloc/serve/<date>-map|record/` (`--out-dir`); `--map FILE` starts with an existing
  map; `--video FILE` plays a video as the camera (a demo, or to try the page). Texts coming from the actions (errors, the log)
  are in English.

## Roll call

Identity normally comes from the CU's finish-line crossings, so parked or bunched cars stay unnamed until each has
crossed the line cleanly. The CU's `C` command lets software hold any slot's throttle (`bot.claim` / `bot.act` /
`bot.unclaim`, see [docs/api.md](../docs/api.md)), so the roll call simply asks the cars one by one:

```bash
python -m trackloc identify --camera 1 --map track_map.json --slots 0,1,2     # check it works
python -m trackloc run --camera 1 --map track_map.json --slots 0,1,2 --identify  # or do it before tracking
```

For each slot: the camera looks at the parked cars; the slot is claimed and gets a LOW throttle pulse (`--throttle`,
default 4/15, `--pulse-s` 0.5 s) then 0; the car that moved is that slot (exactly one car-sized blob left its place
and one appeared ahead of it along its lane, every other blob is where it was); the slot is unclaimed. If no car
moved, or several did (or a hand is in view), it retries once (one throttle step up when nothing moved, never above
`--cap`, default 8), then reports the slot **unidentified** (it will be named by its first crossing as usual).

- **Safety.** Same rules as the discovery lap, and it only runs between sessions: refused while a session is running,
  while E-STOP is on, or if the CU link is down (checked before every pulse and on every throttle refresh); the
  throttle is refreshed every 0.25 s (RaceLab's dead-man switch cuts it after 0.6 s); a pulse is at most 2 s; in a
  `finally`, on Ctrl-C and on any error (camera stalled, link lost) it sends throttle 0 then unclaims; a refused
  `act` (E-STOP, agent dropped) aborts everything and the slot is never claimed again. It uses `bot.claim` with
  `free: true` (driving outside a session).
- **Naming.** The identified cars are named in the tracker at once (`Tracker.hint`: the confirmed track at the
  parked car's place, told apart from its neighbour by lane): no finish-line crossing needed.
- **Colours.** The roll call also stores each car's colours (a hue/saturation histogram of the car pixels, taken
  while it stood still). The tracker uses them to break the tie of an ambiguous CU crossing (two tracks both on the
  line at that instant: the track clearly closest to that slot's colours wins), and to name a car, see
  [Garage](#garage-cars-known-from-their-photos). Two cars of the same colour decide nothing.
- **Limits.** A car that does not move at the cap is reported, not pushed (stuck, off the track, wrong slot). Cars
  touching each other can merge into one blob: park them a hand apart for the roll call. Untested on the real track
  (only synthetic cars and the virtual CU), like the rest of this package.

## Garage: cars known from their photos

RaceLab's garage (Session screen, next to the saved drivers) keeps each car with a photo cropped to the car. When
`run` is connected to RaceLab it fetches the garage (`garage.list`, then `garage.get` for each car with a photo),
finds each enabled driver's car through the driver's `car` name (`meta.drivers`, case and spaces aside), computes
the signature of its photo and gives it to the tracker before the first frame: the cars of the humans are known
without a roll call (the roll call, if you run one, replaces the signatures of the cars it identifies). `run` prints
which slot got which car, and which has none (no such car, no photo).

- **Naming.** A confirmed, still unnamed track whose colours are within `sig_name_max` (0.35) of one free slot's, and
  closer to it than to every other by `sig_margin` (0.12), is named at once. A track already named by the CU is never
  renamed this way; two tracks that both look like one car, or a guest car like none, stay unnamed.
- **Ambiguous cars.** Two cars whose signatures are closer than `sig_margin` cannot be told apart by their colours:
  `run` says so ("AMBIGUOUS ... the CU crossings decide") and nothing is named by colour between them; the finish-line
  crossings decide, as before.
- **A good photo.** From above (the camera sees the track from above too), the whole car, in even light (no strong
  shadow, no glare on the paint), cropped to the car in RaceLab with a thin margin of track at most. A plain grey
  border (the track) is dropped as background; with a tight crop the whole picture counts. A white or grey car on a
  grey track is the weak case: the background cut may remove it, and its colours are then the grey brightness bins
  only. Shoot in the same light as the camera sees if you can: colours shift with it.
- Unverified on the real camera: tune `sig_name_max` / `sig_margin` (`TrackerConfig`) with real photos.

## How it works

- **Map = the discovery lap.** Background = per-pixel median over the lap (the moving car
  vanishes from it) or the empty track. Car = difference to the background → blob centroid. Its
  pixel trajectory becomes the lane centre line. The finish line is where the car is at the
  instant the CU reports the crossing. Stretches with no detection (bridges, occlusions) are
  stored as blind zones. A ground homography from the marker converts pixels to metres
  (perspective makes pixel arc length uneven), cross-checked against the lap time at constant
  throttle.
- **Re-registration.** The map keeps its background image. At start, the current view is aligned
  to it (ECC, homography), so moving the phone a little does not require a new map.
- **Tracking.** One 1D Kalman filter per car on (s, v):
  - bots are predicted with the RaceLab motor model, driven by the throttle the CU actually
    applies (known, thanks to the `C` command), with an online gain for motor heating;
  - humans with a speed profile learned from their own laps.
  
  Detections are assigned per lane by gated optimal assignment. **Identity is checked at every
  line crossing** (the CU says which car crossed, to the millisecond). In a blind zone the car
  is predicted, and the gate widens on exit. `off` = a detection far from both lanes, or a car
  missing where it should be visible.
- **Latency.** Positions are predicted to the time they are sent, not the time of the frame.
  Frames are time-stamped at mid-exposure (motion blur lies along the lane: its centroid is the
  position at mid-exposure).

## Synthetic benchmark

`python -m trackloc bench` renders a track through an oblique camera (motion blur, noise,
lighting drift, a bridge, hands over the track) with known ground truth, and measures the whole
pipeline. Current results:

| | result |
|---|---|
| map, 55° camera | lap length +0.5 %, lanes +1.0 / +0.1 %, position RMS 2.2 cm |
| map, 40° / 70° camera | length +0.5 % / +0.3 %, position RMS 3.1 / 2.3 cm |
| map, uncorrected barrel distortion | length −0.5 %, position RMS 4.3 cm |
| race: 2 bots + 1 human, bridge, 2 hands | s error RMS 2.3 cm visible, 4.8 cm around the bridge, worst 19 cm; 0 wrong-identity samples; 0 false off-track |
| pipeline cost, 1280×720 | 2.2 ms per frame (capture and encoding excluded) |

## Not validated yet

Everything above is synthetic. Not tested on the real track: the iPhone's real frame rate and
latency through Continuity Camera, reflections on the rails, real lighting, the real motor
response, bridges and elevated sections (the homography assumes a flat table; the lap-time
check covers lengths, not shapes). Record before tuning anything.

## Tests

```bash
cd trackloc && ../.venv/bin/python -m pytest -q
```

Tests that need OpenCV skip without it. The RaceLab link tests run a real RaceLab app and API
server (virtual CU or no CU), including the safety paths of `map`: normal end, emergency stop
mid-lap, lost connection. The roll call runs closed-loop against a fake CU and the synthetic
camera on one fake clock (cars that obey the throttle they are sent, dead-man switch included);
the preview's server is started for real on 127.0.0.1 and queried with a plain HTTP client.
`plan.py` is tested on synthetic data (`tests/test_plan.py`: a plan from RaceLab's normalised form, a known homography,
blob trajectories on both lanes with noise and outliers, a symmetric oval, the 4 clicks) and the page's action against a fake
RaceLab that serves the drawn layout (`tests/test_calibrate.py`: a rendered recording, the preview overlay, the pipeline's
detections on the result). `serve` is tested through aiohttp's test client (guards, token, 409, the connector card against a fake RaceLab connection
including an old RaceLab), with a synthetic discovery lap played into the camera and a fake link for the map (end, STOP,
exception, lost link, shutdown: the car is always handed back), and against a real RaceLab app for the roll call's refusals.
