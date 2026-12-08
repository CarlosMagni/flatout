# A 7th (or 8th) driven car on Carrera Digital 124/132 — ghost car (address 6), pace car (address 7)

Research note, 2026-12-07. Question: can a car at address 6 (the ghost / "Autonomous Car" slot) or
address 7 (pace car) be driven in real time like a controller car (throttle 0-15 + lane change) by
sending the right words on the rails, so that 7 human/bot players can race?

Tags used below: **[P]** proven by the byte-exact V339 reconstruction (code cited),
**[D]** documented by someone else (source linked, not verified by us), **[E]** only an experiment
can settle it.

## Résumé (FR)

- **Le CU d'origine ne le fera jamais [P].** V339 n'envoie aucun mot manette pour l'adresse 6 ; le
  seul mot « adresse 7 » est le mot pace car (PG). La touche Code ne peut viser que les adresses 0-5
  (`for (i = 0; i < 6; i++)`). Donc avec le CU stock (et très probablement le 8339 de ton hw8), pas
  de 7e voiture pilotée. Il faut notre propre firmware CU (hw8 porté, ou V339 patché sur un hw5) ou
  un générateur de rails à part.
- **Côté voiture, personne ne l'a montré [D].** Ghost et pace car sont des **modes du décodeur** :
  le CU ne fait qu'envoyer les appuis sur le bouton de voie (2 appuis = voiture normale,
  4 = ghost, 6 = pace car, après une coupure de courant). Pendant le codage ghost, la voiture **suit
  la gâchette de la manette qui code**, puis le 2e appui fige la vitesse dans la voiture. Ensuite le
  ghost roule seul. Il s'arrête quand le bit KFR du mot PG passe à 1 (feux de départ,
  programmation). Il change de voie au hasard : c'est **l'aiguillage** qui décide, pas la voiture. Et
  il s'arrête seul après 12,5 à 25 s sans passer d'aiguillage. Aucune source lue ne montre un
  décodeur Carrera qui obéit à un mot manette d'adresse 6 ou 7, ni quelqu'un qui pilote une 7e
  voiture en temps réel sur un seul circuit. Plus de 6 voitures n'est documenté qu'avec **un 2e CU
  sur des voies isolées**.
- **Seul indice favorable : du code, pas Carrera [D].** Le décodeur open-source azya52 (D143,
  ATtiny25) traite le ghost comme « ID 6 » et **suivrait** un mot manette d'adresse 6 en temps réel.
  Il saccaderait quand la gâchette est à 0. Ça prouve que c'est faisable dans un décodeur, pas que
  ceux de Carrera le font.
- **Adresse 7 comme 8e voiture : non, par construction [P].** Le mot PG *est* un mot d'adresse 111.
  Une voiture normale en adresse 7 le lirait comme « bouton de voie appuyé, gâchette 4/12 ». Pour une
  8e voiture il faut sacrifier le mot PG, donc perdre le contrôle de tous les ghosts et pace cars.
- **Plan** (§3) : la place de CAR6 est celle du 2e ACT (position 8). La fenêtre de réponse qui suit
  ce mot est déjà attribuée à l'adresse 6, et le cycle reste à 75,1 ms. Ordre des essais : **E0**
  captures du hw8 stock, sans risque, faisable du 13 au 19/12 ; **E1** ghost officiel + balayage de
  gâchette CAR6 (pas de recodage) ; **E2** ghost modulé par KFR (le repli) ; **E3** codage
  « normal » sur un mot d'adresse 6 ; **E4** aiguillage ; **E5** adresse 7 ; **E6** courant avec
  7 voitures.
- **Aujourd'hui, à part E0, aucun essai CAR6 ne tourne sur ton matériel.** Le hw8 custom n'est pas
  mappé et le flasher efface le 8339 pour de bon. Le module bot vise un hw5 et il reste 4 octets de
  flash. Le générateur « Carrduino » (Pico + MOSFET P sur un bout de piste isolé) demande 2-3
  composants.
- **Verdict.** Gâchette sur l'adresse 6 : **ouvert, ~40-50 %**, à trancher par E1/E3. Changement de
  voie sur l'adresse 6 : **plutôt non (~20-25 %)** avec les aiguillages Carrera. Adresse 7 en plus du
  PG : **non (sûr)**. Repli le plus probable pour un 7e « joueur » bot : un ghost modulé en marche/arrêt
  par KFR (vitesse moyenne réglable par pas de 75 ms, voie au hasard, agit sur tous les ghosts),
  lui aussi à tester (E2).

---

## 1. How a Carrera decoder behaves as ghost / pace car

### 1.1 What the CU sends (our side) [P]

- Cycle (`v339-physical.md` §3.3): PRG, PG(addr 7), ACT/ACK, CAR0, CAR4, CAR1, CAR5, CAR2, ACT,
  CAR3, 75.1 ms. **No word for address 6.** Each word occupies a ≈7.51 ms slot (controller 7510 µs,
  ACT 7508 µs, PRG 7513 µs).
- Controller word `1 R2 R1 R0 SW G3 G2 G1 G0 TA`, SW = 0 when pressed (`v339-physical.md` §3.4).
- PG word (`word_cycle.c:259-272`): address 111, SW position = 0, G3 toggles every cycle, G2 = 1,
  G1 G0 = 11 while the pace car is out (state 23), else 00. While cars are held (start
  sequence, Code, overcurrent retry) the alternate pair gives SW = 1, G = 0000.
- ACT word: 6 flags "throttle ≠ 0" for addresses 0..5, then **count & 1** (`word_cycle.c:307-319`).
  The 7th bit is a parity bit, not an "any controller pressed" bit (see 1.6).
- Code key (`state_machine.c:385-557`, `v339-logic.md` §5.3): the CU never sends a programming
  word to code a car. It toggles the SW bit of the target controller's word press/release ×2, cuts
  track power ≈0.5 s, powers on again with the cars held for ≈0.5 s, then sends (press/release ×2,
  wait ≈0.5 s) × N, where N = number of CODE presses (1..3). The target is chosen among
  `i = 0..5` only.
- Pace key: state 23 sets G1 G0 = 11; the car's own speed is not in the CU.
- The lap sensor decodes IR periods 64 µs × (address + 1) for addresses 0..7. Address 6 = 448 µs
  ("car 7"), address 7 = 512 µs ("car 8") (`v339-physical.md` §5.2). The back-channel reply slot
  after word 8 is credited to address 6, after word 9 to address 7 (`main_loop.c:112-119`).

### 1.2 Slotbaer's names for the PG word bits [D]

[slotbaer, CU Daten-Protokoll](http://www.slotbaer.de/carrera-digital-124-132/9-cu-daten-protokoll.html)
(also the Black Box page, [D132/D124 Daten-Protokoll](http://www.slotbaer.de/carrera-digital-124-132/12-d132-d124-daten-protokoll.html))
calls it the "Pace- und Ghostcar-Datenwort" `1 1 1 1 KFR TK FR NH PC TA`. Mapped onto V339's
fields:

| Controller-word field | PG name (slotbaer) | Meaning (slotbaer, paraphrased) | V339 value |
|---|---|---|---|
| SW | KFR "keine Freigabe" | 1 = start light or programming active: **ghost and pace car stand still** | 0 normally, 1 while cars held |
| G3 | TK | toggles every word; a clock; slotbaer *guesses* it tells switches whether a ghost should switch | toggles |
| G2 | FR | inverse of KFR | 1 normally, 0 while held |
| G1 | NH | pace car active: 0 = return to the pits, 1 = stay out | 1 in state 23 |
| G0 | PC | 1 while the pace car is active | 1 in state 23 |
| TA | TA | fuel mode | as controllers |

This matches V339 bit for bit [P + D]. Apart from the PG word, the only other documented run-time
input for ghosts and pace cars is the pit-lane marker (§1.4). Whether Carrera ghosts also read the
ACT words is not documented; only azya52's DIY decoder does (§2.2). `v339-logic.md` §3.6 also marks
G3 (TK) as a possible heartbeat.

### 1.3 Coding: the decoder does it, from lane-button clicks [D]

- Carrera set manuals (same text in
  [IM_20030002_1](https://downloads.revell.com/Manuals-Carrera/IM_20030002_1.pdf),
  [IM_20030196_0](https://downloads.revell.com/Manuals-Carrera/IM_20030196_0.pdf),
  [IM_20030168_0](https://downloads.revell.com/Manuals-Carrera/IM_20030168_0.pdf), sections
  "Codierung/Programmierung Autonomous Car / Pace Car"). Paraphrased:
  - **Normal car**: press CODE once (LED 1), press the lane button of the chosen controller. The car
    lights blink, LEDs 2-4 light in turn, then the middle LED stays on. Only the car being coded may
    be on the track.
  - **Autonomous car (ghost)**: press CODE twice (LEDs 1-2), then press the controller's lane
    button; LEDs 3-5 light in turn. Wait for the middle LED, **then use that controller's throttle to
    bring the car to the wanted speed, and press the lane button again**. Coding is then done. The
    setting stays in the car until it is recoded. The Position Tower shows the ghost as **car 7**.
  - **Pace car**: CODE three times (LEDs 1-3), lane button (LEDs 2-5), same speed teaching with the
    throttle, lane button again; the car then drives into the Pit Stop Lane (needs 20030356). The
    tower shows it as **car 8**. PACE key: LEDs 2+3, the car leaves the pit lane and runs until
    PACE is pressed again, then returns to the pits within the lap.
  - The LED sequences match V339's lamps in states 11-22, roughly; not checked lamp by lamp.
- [SmartRace, Program Ghost Car](https://www.smartrace.de/en/the-smartrace-manual/tipps-tricks/program-ghost-car-for-carrera-digital/):
  same procedure. It adds that every regular Carrera decoder has the ghost function. It warns not
  to change lanes while teaching (the lane button ends the teaching). It also says any number of
  cars can be coded as ghosts, power permitting.
- [FT-Slottechnik SCD2022 manual](http://www.slotfun.de/media/products/FT-SCD2022_Bedienungsanleitung.pdf)
  (third-party decoder for Carrera Digital): same two-press ghost coding, with the speed set from the
  controller "while the lights blink". It also allows coding **without the CODE key**, by
  double-clicking the controller's lane button (about 0.5 s between clicks). Its French translation
  ([franceslotforum PDF](https://franceslotforum.com/forum/docs/pdf/2024-12/doc-1734781935-462.pdf))
  spells out the sequence: double-click, take the car off the track, put it back, double-click
  again. This is exactly V339's pattern: press/release ×2, power cut, press/release ×2 × N.
- Search snippets only (pages not readable: slotblog.de answered 401, gutefrage): with the manual
  method, **4** presses after the re-power give a ghost and **6** a pace car. That is N = 2 and N = 3
  double-presses, consistent with V339.

**Consequence [P + D]:** the CU only animates the SW bit of one controller word. The decoder takes
the address from the word whose SW bit it sees toggling. Nothing in the protocol stops us from
playing the same pattern on a word that carries address 6. What the decoder does with it is **[E]**.

### 1.4 Ghost behaviour on the track [D]

- **Speed**: fixed, stored in the car at teaching time (manuals; SmartRace;
  [mikrocontroller.net GhostCarProjekt](https://www.mikrocontroller.net/articles/GhostCarProjekt)
  calls it a constant speed set by hand for the slowest part of the track). No source shows a way to
  change it at run time through the protocol. An HRW thread title and its search snippet say "the
  Carrera system does not support it" (thread not readable, see §5).
- **Start / stop**: the ghost drives off on its own once the track is powered. It waits through the
  start sequence until the lights go out
  ([vielfrass-engineering](https://vielfrass-engineering.de/index.php?option=com_content&view=article&id=153%3Acarrera-ghostcar-codierung&catid=51&Itemid=341)).
  It stops when START raises the lights or when SmartRace stops the race (SmartRace). In protocol
  terms that is KFR = 1 (slotbaer). No source describes a ghost that only runs while some controller
  is pressed. That idea exists only in azya52's DIY firmware (§2.2).
- **Lane changes**: random (vielfrass-engineering: the ghost and the pace car "switch at random";
  [carrera-fun](https://carrera-fun.com/?lang=en&p=9386): "changes lanes randomly"). The **switch**
  decides. Per [slotbaer D132/D124 hardware](http://www.slotbaer.de/carrera-digital-124-132/11-d132-d124-hardware.html)
  and [CU hardware](http://www.slotbaer.de/carrera-digital-124-132/4-cu-hardware.html), every switch
  has its own processor. It identifies the car above it by the IR frequency and takes the switch
  command from the rail data stream. Ghosts identify with the car-7 frequency, the pace car with
  car-8.
- **Pit lane**: the pit-lane switch is never switched by ghosts, and by the pace car only when its
  time is up. The pit-lane section adds a 150 µs low phase so cars know they are in the pit lane,
  and the pace car parks there (slotbaer hardware pages).
- **Safety stop**: ghost and pace cars stop if they see no power interruption from a switch frog
  for 25 or 12.5 s, depending on the decoder. A ghost on a lane without a switch therefore stops,
  and a strip of tape across one rail is the workaround (slotbaer D132/D124 hardware page). **This is
  also the cheapest way to tell whether a car runs in ghost mode** (§3.4).
- **Several ghosts**: all share ID 6 (car 7) and the same PG input.

### 1.5 Pace car [D + P]

Same coding with N = 3; speed taught the same way; parks in the pit lane; obeys PC/NH (out / return)
and KFR (stop). Its IR ID is car 8. [P]: V339's PG word gives NH = PC = 1 only in state 23.

### 1.6 Side finding: the ACT word's last bit is parity [P + D]

Slotbaer reads the 7th ACT bit as "1 when any controller is pressed". V339 sends **count & 1**
(`word_cycle.c:307-319`, byte-exact), and azya52's decoder (§2.2) checks exactly that parity and
drops a word that fails it. The two readings agree only when exactly one controller is pressed.
This matters for a car at address 6: "my ACT bit" for address 6 would be this parity bit (§3.6, risk).

### 1.7 Other sources, for completeness

- [industrialmonitordirect "variable speed ghost car" guide](https://industrialmonitordirect.com/blogs/knowledgebase/variable-speed-ghost-car-slot-system-engineering-guide):
  generic vendor article. It only says built-in ghost modes have one programmable speed, and it
  proposes replacing the decoder with on-board sensors and a microcontroller. Nothing on the
  Carrera protocol; internal inconsistencies. **Low authority.**
- [Carrduino encoder, Peter Niehues](http://www.wasserstoffe.de/carrera-hacks/protocol-encode/index.html):
  an Arduino + P-MOSFET high-side stage + pull-down resistor drives a track alone. **A car coded on
  a CU to controller 3 drives normally when the only word on the rails is its controller word,
  repeated every 7.5 ms** (no PRG, PG or ACT). So decoders filter words by address and do not need
  the exact 10-word cycle. The same page shows the real CU uses a P-MOSFET (AO D417) and a
  120 Ω / 3 W pull-down.
- [carreralib docs](https://pythonhosted.org/carreralib/): addresses 0-based; 6 = autonomous
  car, 7 = pace car (serial side only).
- [softlok.eu PDF](https://softlok.eu/pdf/Carrera%20digital%20mit%20mehr%20dann%206%20autos.pdf):
  the only documented ">6 cars" scheme. A second (modified) CU drives **galvanically separate
  lanes**, 6 cars per CU, with lane changes only inside each pair of lanes and all CUs started
  together. Not 7 cars on one circuit.
- [carrera-go.info D143 thread](https://www.carrera-go.info/forum/index.php?thread/17544-d143-ghostcar-und-es-geht-doch/):
  the D143 "Autonomous Car" is a speed-hold function of the D143 start rail with wireless
  controllers (≈10 s, then stops). Different system.
- [RaceHubOS issue #48](https://github.com/DickHorner/RaceHubOS_Dick/issues/48): another race app
  treats address 6 as the ghost, explicitly "not a seventh human controller". Not validated on
  hardware.

## 2. Has anyone driven address 6 or 7 with a controller word?

### 2.1 Carrera decoders: no evidence either way [D]

No source we could read shows a Carrera decoder that accepts a normal controller word with
address 6 or 7, or anyone driving a 7th or 8th car in real time on one rail circuit. The closest
things are:

- DIY "dynamic ghosts" that drive a **normal** car through a controller input (freeslotter 101185,
  per its search snippet: an ESP sends a PWM throttle into the controller input to hit a target lap
  time). That is what our Pico bot already does; it uses one of the 6 slots.
- A freeslotter thread "Mehr als 6 Fahrzeuge" (92336). Search snippet: 3 address bits, 6 free,
  7 and 8 reserved for ghost and safety car. Another thread (89427, per its snippet): PRG and ACT
  words limit the system to 6 cars, 8 at most without big changes. Neither thread was readable
  (Cloudflare); someone may have tried it there (§5).

### 2.2 Code evidence: azya52's open-source decoder [D, read from source]

[azya52/carrera](https://github.com/azya52/carrera), `CarAttiny25/CarAttiny25/main.c`: custom
firmware for a **Digital 143** decoder (ATtiny25) that "works with the standard D143 Black Box" and
adds a ghost function. Never tested by anyone against CAR6 words, as far as we know. What its
source says:

- One EEPROM byte `carID`; `#define GHOST_CAR_ID 6`, `PACE_CAR_ID 7`. **Ghost = ID 6**, no separate
  mode flag.
- Word type by length (12 bits PRG, 9 controller, 7 ACT). Every 9-bit word whose address is not 7 goes
  to `onControllerWordReceived`. There, `if (controllerId == carID) setCarSpeed(speed)`. **An ID-6
  car would follow a controller word with address 6, in real time.**
- Coding: multi-clicks on the SW bit of any word. A double-click arms "program at next power-on" in
  EEPROM; after re-power, 2 clicks → `carID = address of the clicked word`, 4 clicks → teach mode
  (`carID = clicked address`, follows that word's throttle; the next click stores the current speed
  as ghost speed and sets ID 6). This is the same scheme Carrera documents. It would accept clicks
  on an address-6 word.
- ACT: parity checked (§1.6). For ID 6: if its speed is 0 and any ACT flag is set, it jumps to the
  stored ghost speed. **So driven by CAR6 it would stutter**: stored speed after every ACT word,
  CAR6's throttle again at the next CAR6. Teaching a ghost speed of 0 would neutralise that.
- It knows nothing of the PG word (D143 has none).

So a decoder **can** be written that drives on CAR6. It does not tell us what Carrera's closed
D124/D132 firmware does. Carrera's decoder must special-case address 7 (the pace car parses PG
specially, §2.3), so it may just as well special-case 6.

### 2.3 Address 7 collides with the PG word [P]

The PG word *is* a controller-format word with address 111 (register values in §3.2). A car in
normal mode at address 7 would read it as SW = 0 (lane button held) with throttle alternating
4/12, then 0 / released while cars are held. To drive an 8th car we would have to replace PG with a
real CAR7 word. That removes KFR/PC/NH for every ghost and pace car on the track: no stop at the
start lights, no pace-car control. An 8th driven car is possible only on a track with no ghost or
pace car, and only if the decoder accepts it [E].

## 3. Experiment plan

### 3.1 Tools: none can run today on Charles's hardware

| Route | What it is | Status | Cost / risk |
|---|---|---|---|
| **A. Bench rail generator** | Carrduino-style: Pico (already owned) + P-MOSFET high-side stage + NPN level shifter (BC337, owned) + 120–500 Ω power pull-down, fed from a current-limited supply at track voltage, on a separate loop (CU unplugged) | to build | 2-3 parts; **no risk to the CU**; no overcurrent protection: fuse it |
| **B. hw8 custom firmware** | `app/words.c` builds every word | all pins `BOARD_TODO`; flashing **erases the stock 8339 for good** (RDP1); advice: not before 2026-12-19 | Charles's decision |
| **C. hw5 + bot module** | P3 hook rewrites controller words | needs a **hardware 5** CU (Charles's only CU is hw8); **4 bytes of flash left** (308/312) | a test image must drop something (e.g. the `L` one-shot or the watchdog) to fit the remap |

How each route produces "address 6":

- **A**: emit the cycle of §3.2 directly.
- **B, experiments**: one test flag that makes `compose(5)` put address 6 in the word (remap 5 → 6).
  Physical controller 5 (or `C` entry 5) then drives address 6. The **unchanged** Code key, with
  controller 5 selected, plays the coding pattern on an address-6 word with V339's exact timing,
  power cut and N = number of CODE presses. **B, final design**: `build(8)` returns `compose(6)` (9
  bits, gap 6600) instead of the ACT word; slot 6 fed by a 7th input (`C` table entry 6; a receiver
  word also has 3 address bits, so a Pico or WIRELESS-style word for address 6 can be encoded).
  `cu.slot[]` already has 8 entries.
- **C**: in `bot_hook_word`, for `WORD_INDEX == 5` with a test flag set, replace the low 3 bits by
  **3** (`lo = (lo & ~7) | 3`). The register holds R2 R1 R0 in bits 0-2, so address 6 = `011` = 3,
  not 6. Keep SW and throttle from `mot` so that the CU's Code pattern passes through.

### 3.2 Words, bit-exact (wire order after the start bit; register = V339 slot word, bit 0 sent first)

Computed with the checker in Appendix A, which reproduces the worked example of
`v339-physical.md` §3.4 (address 2, throttle 8 → 0x01A).

| Word | Wire: start · R2 R1 R0 · SW · G3 G2 G1 G0 · TA | Register |
|---|---|---|
| CAR6, throttle 0, released | `1 · 1 1 0 · 1 · 0 0 0 0 · 0` | 0x00B |
| CAR6, throttle 8, released | `1 · 1 1 0 · 1 · 1 0 0 0 · 0` | 0x01B |
| CAR6, throttle 15, released | `1 · 1 1 0 · 1 · 1 1 1 1 · 0` | 0x0FB |
| CAR6, throttle 0, **pressed** | `1 · 1 1 0 · 0 · 0 0 0 0 · 0` | 0x003 |
| CAR6, throttle 8, pressed | `1 · 1 1 0 · 0 · 1 0 0 0 · 0` | 0x013 |
| PG normal, TK = 0 / 1 (V339 4 / 12) | `1 · 1 1 1 · 0 · 0 1 0 0 · 0` / `1 · 1 1 1 · 0 · 1 1 0 0 · 0` | 0x027 / 0x037 |
| PG pace out, TK = 0 / 1 (7 / 15) | `1 · 1 1 1 · 0 · 0 1 1 1 · 0` / `1 · 1 1 1 · 0 · 1 1 1 1 · 0` | 0x0E7 / 0x0F7 |
| PG held: KFR = 1, FR = 0 | `1 · 1 1 1 · 1 · 0 0 0 0 · 0` | 0x00F (= "CAR7 throttle 0 released") |
| CAR0..5, throttle 0, released | | 0x008, 0x00C, 0x00A, 0x00E, 0x009, 0x00D |
| ACT, nobody active (start · A0..A5 · P) | `1 · 0 0 0 0 0 0 · 0` | 0x00 |
| PRG speed (cmd 0) for address 6, value 9 (start · V0-V3 · C0-C4 · A0-A2) | `1 · 1 0 0 1 · 0 0 0 0 0 · 0 1 1` | 0xC09 |
| PRG idle (cmd 4, address n = 0..5 round robin, value 0; generator default) | e.g. n = 3: `1 · 0 0 0 0 · 0 0 1 0 0 · 1 1 0` | `(n << 9) \| 0x40` |

TA = 0 throughout (fuel off). Gaps after each word: controller and PG 6600 µs, PRG 6300 µs, ACT
6800 µs; bit 101 µs (51 + 50 µs halves); idle = powered.

**Where CAR6 goes: in place of ACT(8)**, wire position 8 (between CAR2 and CAR3). Cycle:
PRG, PG, ACT(9), CAR0, CAR4, CAR1, CAR5, CAR2, **CAR6**, CAR3. Reasons:

- The cycle stays at 75.1 ms (75 101 µs instead of 75 099 µs). WIRELESS+ receivers and the Pico bot
  interface sync on the burst after CAR3, so do **not** add an 11th word.
- The reply window after word 8 is already credited to address 6 by V339, and slotbaer names that
  reply slot "Slot 6 (Ghostcar)". Pit-lane adapter replies for car 7 then follow car 7's own word.
- Cost: one ACT word per cycle instead of two. Slotbaer suspects the ACT words exist to react faster
  to a released throttle, so braking reacts up to 37 ms later for cars 0-5 (not measured).

### 3.3 E0: capture the stock hw8 first (no risk; fits 2026-12-13..19)

The V339 facts are for hardware 5. The 8339 on Charles's hw8 cannot be read (RDP1), so check it on
the wire. Rail probe: a divider to the analyzer (see the sizing note below), decode 101 µs
Manchester. Capture:

1. idle, 2 s;
2. Code ×1, ×2, ×3 on controller 1 (address 0), with a car on the track, including the teaching phase
   (throttle, then lane button) for ×2 and ×3;
3. PACE on/off; START sequence and lights out.

**Pass**: same cycle and words as §3.2. Pattern SW 0,1,0,1 on CAR0, rails off ≈0.5 s, held ≈0.5 s,
then (0,1,0,1, ≈0.5 s) × N. Nothing special from the CU during teaching. PG bits as in §1.2.
**Fail**: any difference, which goes into the generator/firmware before E1. This also answers
whether 8339 emits anything for address 6 (expected: no). Size the divider so its output stays at
or below 3.3 V at the supply maximum (his PSU: 19.5 V → 10 kΩ / 1.8 kΩ gives ≈3.0 V; 10 k / 2.2 k
would give ≈3.5 V).

### 3.4 E1: an official ghost + a CAR6 throttle sweep (decisive for throttle, no recoding)

1. On the stock CU: code a cheap car as ghost (Code ×2, teach a medium speed). Note its lap time.
2. Route A, B or C: run the cycle of §3.2 with PG normal (0x027/0x037), CAR0-5 at throttle 0
   released, CAR6 at throttle 0 for 5 s, then 4, 8, 15 (10 s each), then 0.
   **Track with a switch or a tape gap** (safety stop, §1.4).
3. Readout: wheel speed and lap time. Better: with the car on its back and wheels free, put the
   analyzer on the **motor terminals** and read the PWM duty for each throttle step. IR period with a
   phototransistor under the car: 448 µs = ID 6.
4. **ACT sub-test**: hold CAR6 at 8; switch a CAR0 throttle 0 ↔ 5 every 2 s (this flips the ACT
   parity bit). Watch for stutter, brake-light flicker or a duty change.

**Pass**: duty/speed follows CAR6 (0 = stop, 15 > taught speed) → a 7th throttle exists without
recoding. **Fail**: runs at the taught speed whatever CAR6 says → go to E2 and E3.

### 3.5 E2: KFR duty-cycle ghost (the documented fallback)

Ghost from E1, CAR6 absent (plain ACT(8)). Alternate PG between normal (0x027/0x037) and held
(0x00F) with duty d: free k cycles out of n (d = 1, 3/4, 1/2, 1/4). Variant: KFR = 1 with FR left
at 1 (`1 · 1 1 1 · 1 · x 1 0 0 · 0`), to see which bit the car obeys.

**Pass**: mean speed ≈ taught speed × d, the car brakes within 1-2 cycles of KFR = 1, and the
response is smooth enough for a bot (judge the jerk on the track). Limits even if it passes: 75 ms
steps, one top speed, random lane changes, it acts on **every** ghost and the pace car at once, and
the start-light hold must still win. **Heartbeat check**: the held frames break TK's strict toggle.
If the ghost stops as soon as TK stops toggling (also try PG normal with TK frozen), TK is a
"CU alive" heartbeat. That is a result in itself, not a duty-cycle result, and E2 must then keep TK
toggling in the free frames.

### 3.6 E3: code a car to address 6 as a *normal* car (N = 1 on CAR6)

**Only the target car on the track**: every decoder on the rails sees the pattern. Use a cheap car.
Timeline, one row per 75.1 ms cycle, everything else held (CAR0-5 throttle 0 released, PG 0x00F,
ACT 0x00). This is V339 states 12-22 with the target word = CAR6:

| Cycles | CAR6 | Rails |
|---|---|---|
| c0 | 0x003 (pressed) | on |
| c1 | 0x00B (released) | on |
| c2 | 0x003 | on |
| c3 | 0x00B | on |
| ≈7 cycles (0x21 × 15.02 ms = 0.50 s, rounded up to the cycle) | — | **off** (pin low, no words) |
| ≈7 cycles | 0x00B | on, held |
| then, N times: 4 cycles 0x003, 0x00B, 0x003, 0x00B, then ≈7 cycles 0x00B | | on, held |
| end | normal words, cars released | on |

N = 1 → normal car (manual: 2 presses). Variant **E3b**: N = 2 = ghost coding on CAR6. The car
should then enter teaching and follow **CAR6's** throttle. Drive it with CAR6 and **never** send a
press (a press commits the ghost speed). If the car keeps following CAR6, that is a throttle-only
7th car, as long as teaching does not time out (check it over 5 minutes, and across a 1 s power
cut). Routes B/C get this pattern for free from the stock Code key with the 5 → 6 remap.

Readout, in this order:
1. The lights blink during coding (manual).
2. **Free mode test on the stock CU**: put the coded car alone on the stock track (no CAR6 word
   there). It drives off by itself → ghost inside (ID 6 = ghost, as in azya52), whatever we coded.
   It stays still → normal car at ID 6, or not coded at all. Push it by hand over the lap sensor:
   RaceLab shows car 7 if its IR ID is 6 (V339 reports addresses 0..7).
3. CAR6 throttle sweep as in E1, then the ACT sub-test.
4. Safety-stop test: on a loop with no switch and no tape gap, does it stop after 12.5-25 s? If
   yes, it still runs ghost logic.
5. Programming: PRG speed word 0xC09 ×2 (address 6, value 9). Does its top speed change?

**Pass**: follows CAR6, no safety stop, no stutter → a real 7th car (throttle). **Partial**:
follows CAR6 but stops after 12.5-25 s or stutters with ACT, so it is still a ghost inside. Tape
gaps or a teach speed of 0 might help. **Fail**: does not move with CAR6 → no 7th throttle via
address 6. Recovery in every case: recode it on the stock CU (Code ×1 + lane button).

### 3.7 E4: lane change for ID 6 (the switch decides)

Car from E1 (ghost) or E3, on a loop with one ordinary switch:

1. 20 passes with CAR6 SW = 0 (pressed) held through the switch, then 20 with SW = 1.
   **Pass**: ≥ 19/20 switched, ≤ 1/20 switched. **Fail**: about 50 % both times (random ghost
   behaviour).
2. If it fails: 20 passes with PG **TK held at 1** (0x037 every cycle), then 20 with TK held at 0
   (0x027). If switching becomes deterministic, the switch uses TK for ghosts (slotbaer's guess). A
   7th player's lane button could then be mapped onto TK. Side effect: the pace car and every ghost
   follow it too. If instead the ghost **stops** with TK frozen, TK is a heartbeat (E2), not a lane
   input: read that as "TK cannot be frozen", not as "cannot pass the switch".
3. Pit lane: expect ghosts never to be switched in (slotbaer), so no pit stop / refuel for car 7.

### 3.8 E5: address 7 (only if an 8th car is wanted)

Replace PG by CAR7 (no ghost or pace car on the track), code with N = 1 on a CAR7 word, then the E1
sweep. Low priority: it loses KFR/PC/NH for good (§2.3).

### 3.9 E6: current with 7 cars

Carrera itself allows 6 cars + ghost + pace = 8 moving cars (tower shows cars 7 and 8). Carrera
and SmartRace still warn about power with several ghosts. Slotbaer notes the CU's protection diode
is rated 5 A continuous for all loads. Measure total rail current with 6, then 7 cars,
**simultaneous full-throttle launch** (worst case: lights out). On route B read the R49 shunt. If
close to the trip level, add a soft start (ramp the throttle cap over ~0.5 s after lights out) in
our firmware.

### 3.10 Risks

- **Decoder EEPROM**: each coding is a few writes; AVR-class EEPROM is rated around 100 000 cycles,
  so wear is negligible. Worse case: an ID-6-normal combination Carrera never produces. Recover by
  recoding on the stock CU. The decoder firmware is closed, so "cannot brick" is not provable. We
  only send formats the CU itself sends, plus the same formats with address 6.
- **Never emit 14-bit words** on the generator: that is V339's rail firmware-update stream format
  (`v339-physical.md` §3.6), and something on the rails may treat it as an update.
- **Coding hits every car on the rails** → one car on the track while coding (Carrera rule).
- **Existing ghosts**: if E1 passes, any ghost on the track is driven by player 7.
- **ACT parity**: an address-6 car reading the parity bit as "its" ACT flag may brake or stutter
  whenever the number of other active controllers is even (E1/E3 sub-test).
- **Safety stop**: test only on loops with a switch or a tape gap, or a pass looks like a fail.
- **Generator (A)**: no overcurrent cut. Use a current-limited supply or a fuse. The pull-down
  burns V²/R (2.7 W at 18 V / 120 Ω, per Carrduino): use a power resistor. Never connect it to rails
  the CU also drives.
- **Route B**: flashing loses the 8339 for good; RaceLab's hw8 handling depends on it.
- **Route C**: a hw5 is needed; the 4-byte flash budget forces a test-only image.
- **Power**: §3.9.

## 4. Verdict

| Claim | Status | Confidence |
|---|---|---|
| The stock CU (V339) never sends a controller word for address 6, and Code cannot target 6/7 | **proven** [P] | certain for V339; 8339 assumed identical (E0) |
| With our own CU firmware, the rails can carry a CAR6 word in ACT(8)'s slot, with the cycle intact | **proven** at the protocol level [P]; decoders tolerate non-standard sequences [D, Carrduino] | high |
| A Carrera decoder can be driven in real time by CAR6 (as a coded ghost, recoded N = 1, or held in teaching) | **open** [E] | **~40-50 %**. For: the protocol allows it, coding is purely click-based, and a DIY decoder does it. Against: Carrera already special-cases address 7, ghost = ID 6 likely means ghost logic, and no one is documented doing it |
| Lane change for an address-6 car on demand | leaning **no** [D + E] | ~20-25 % (switches decide for ghost IDs, randomly). TK forcing (E4.2) might give it, with side effects |
| Address 7 as a driven car while ghost/pace control is kept | **no** [P] | high (word-format collision with PG) |
| A 7th "player" available today on the stock hw8 | **no** [P] | certain: nothing on the stock CU can emit CAR6 or modulate KFR for the ghost alone (START holds every car) |
| Most probable 7th bot player | KFR-modulated ghost [D mechanism, E usability] | mechanism documented; usability unknown: coarse, random lanes, needs routes A/B/C |

Bottom line: 7 humans or bots on one circuit is **not reachable with stock parts**. It is
**possibly reachable** with our firmware, *if* E1 or E3 passes, but most likely **without lane-change
control** for car 7. Run E0 now (safe). E1 is the one experiment that answers the main question
without touching any car's coding.

## 5. Sources we could not read (gap)

Blocked by Cloudflare / paywall / login. Charles can open them in his browser; someone may have
tried this already:

- freeslotter: 92336 "Mehr als 6 Fahrzeuge", 89427 "Erfahrungen mit 2 Control Units in einer Bahn",
  93173 "Carrera Digital Fahrzeug-Codierer auf Arduino-Basis?" (an Arduino car coder: the most
  likely place for an address-6/7 coding attempt), 101185 "Dynamisches Ghostcar mit ESP8266 oder
  ESP32", 56088 "CU + PT + Ghostcar + Pacecar".
- HRW forum 196372 "Variable speed for digital Ghostcars Carrera" (mentions a microcontroller proof
  of concept).
- slotforum 41251 "Autonomous Car HELP NEEDED", 44779 "Carrera Ghost cars and lane changing",
  207022 "Carrera digital ghost cars", 31554 "Carrera Ghost Car issues".
- Slot Car Illustrated 1653213 "a couple of carrera digital ghost car questions"; slotracer.online
  4826; slotblog.de ghost coding page; Arduino forum topic 516375 "Carerra Digital Codierer".
- The Control Unit manual IM_20030352_0/1: the first is image-based (only the Chinese text
  extracted), the second exceeds the 10 MB fetch limit. The set manuals above carry the same
  coding sections.

## Appendix A. Word checker (Python, runs as is)

```python
def ctl(a, g, sw, ta=0):        # 9-bit controller/PG word, as V339 slot_word_compose / hw8 compose()
    w = ta
    for i in range(4): w = w << 1 | (g >> i & 1)
    w = w << 1 | (sw & 1)       # sw: 1 = released
    for i in range(3): w = w << 1 | (a >> i & 1)
    return w                    # bit 0 is sent first: R2 R1 R0 SW G3 G2 G1 G0 TA

prg = lambda a, c, v: a << 9 | c << 4 | v                  # 12 bits, sent LSB first

assert ctl(2, 8, 1) == 0x01A                               # v339-physical.md §3.4 worked example
assert ctl(6, 0, 1) == 0x00B and ctl(6, 15, 1) == 0x0FB and ctl(6, 0, 0) == 0x003
assert ctl(7, 4, 0) == 0x027 and ctl(7, 12, 0) == 0x037 and ctl(7, 0, 1) == 0x00F
assert ctl(6, 0, 0) & 7 == 3                               # bot hook: address 6 = low bits 3
assert prg(3, 4, 0) == 0x640 and prg(6, 0, 9) == 0xC09     # v339-physical.md idle PRG example
print("ok")
```
