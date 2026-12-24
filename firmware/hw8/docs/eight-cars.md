# Eight driven cars on stock Carrera track

Draft 2, 2026-12-24, after three reviews that tried to break draft 1. Nothing here has run on a real track yet.

Goal: up to 8 driven cars on one circuit whose track pieces (lane changers, pit lane, Check Lanes) stay stock. The
Control Unit runs our firmware (`firmware/hw8`), cars 5-8 run our program in their stock decoder board (`firmware/car`),
cars 1-4 are ordinary Carrera cars. No radio and no extra board in the cars.

*Stock car*: Carrera's program inside. *Flashed car*: ours. A car's number is 1-8, its address on the wire is the number
minus 1. "Pressed" is SW = 0 (`v339-physical.md` 3.4).

## The idea

A lane changer knows two things: the infrared code of the car above it, and the SW bit of that address on the rails. It
is a level (on this track: 177 changes in 181 with the button held through the changer, 5 in 178 when let go before, 0
in 31 with only another car's button down). Slot.it sells cars that share one Carrera address whose button is locked
down, on unmodified changers, and that show that address only while their own driver presses.

So the four flashed cars share two addresses, for the light only:

| Driver's button | Light | On the rails | What a changer does |
|---|---|---|---|
| up | address 4, 320 us | SW of address 4 always released | lets it go straight |
| down | address 5, 384 us | SW of address 5 always pressed | changes its lane |

Who they are travels apart: by the place of their word on the rails (CU to car), by a slightly short blink (car to CU).
No new word length, no extra word, the cycle keeps its 75.1 ms.

## The switch

Eight-car mode is one switch of the CU, kept in its settings: the car-count byte is 6, 8 (V339's display setting) or 9 =
eight driven cars. Set by the app (`J` word 22, address 7, value 1 / 0: taken by the CU, not sent on the rails, passes
every link) or at power-up (BRAKE held, then BRAKE steps 6, 8, 9, START saves). The status frame shows it (digit 9).
Off, the CU is bit-identical to version 8401 on the rails. When it goes on, cars 5-8 get a full tank and no penalty.

## CU to car

| Car | Place in the cycle | Address bits | SW | G | TA |
|---|---|---|---|---|---|
| 5 | CAR4's | 4 | released | throttle 0-15 | 1 = its driver's lane button is down |
| 6 | CAR5's | 5 | pressed | same | same |
| 7 | second ACT's (id 8), just after CAR2 | 6 | released | same | same |
| 8 | first ACT's (id 9), just after PG | 6 | released | same | same |

- SW never moves by itself: stock decoders listen to clicks at every address for their coding. So these SW values also
  hold while the cars are held (start lights, short circuit). One exception: from the first click of the CODE key to 5 s
  after its last one, address 5 is released.
- The fixed SW are made when the word is composed, never stored in the slot (the CODE key would pick address 5).
- While cars are held: throttle 0 and TA 0 in these four words.
- An ACK still takes the place of id 9, but never twice in a row while car 8 is driven: its order is at most 150 ms old.
- Car 7 or 8 not driven: its ACT word is back, as in 8401.
- Beacon: every seventh idle programming word is command 4, address 7, value 8.
- The CODE key only picks cars 1-4. No fuel model, pit flag, penalty, nor words 5 and 10 for cars 5-8.

## What a flashed car does

Taking a word:
1. The rail was up for at least 1.5 ms before the start edge. A low phase under 60 us outside a word is not a word (the
   CU's listening dips).
2. A word ends 128 us after its last bit, or at the next later edge, and is kept (Carrera's pit lane adds a 150 us cut
   to the words). The rail must be up again 400 us after the last bit.
3. 9 data bits, address 4 or 5: cars 5 and 6. Address 6: car 7 if the clean word that started 7 to 8 ms before was
   address 2, car 8 if it was address 7; else ignored.

| Rails | Motor |
|---|---|
| dead for more than 250 us, or just powered up | coast: motor, brake and light off, last order kept |
| alive, own word | follows it: throttle, or brake at 0 |
| alive, no own word for 340 ms | off, brake |

- After a cut the last order goes on if it is under 340 ms old. After a restart of the chip the car coasts until its
  first own word (90 ms at most).
- The motor and the brake transistor are never on together (they would short the rails): dead time at every change.
- Independent watchdog from the first instruction, about 0.25 s.
- PG's "held" bit is not used: the car's own word already says 0, and PG says it one cycle too long at lights out.

Modes: with the beacon heard, the table above. After two rounds of idle programming words without it, the CU is an
ordinary one: car 5 or 6 behaves as a stock car (steady 320 or 384 us, its button is the CU's business), 7 and 8 stand
still. The last mode is kept in EEPROM.

Number: kept in EEPROM. A car without one stands still, dark, headlights blinking. Programming word command 4, address 7:
value 4-7 = "you are car 5-8", taken only by a car that has no number (then it blinks it); value 12-15 = "car 5-8, forget
yours". Nobody else reacts, so nobody has to leave the track.

## Car to CU: the light

Period = base - 8 us x (number - 5). 50 % duty.

| Car | 5 | 6 | 7 | 8 |
|---|---|---|---|---|
| button up | 320 | 312 | 304 | 296 |
| button down | 384 | 376 | 368 | 360 |

- Always on the short side: V339's reader takes 64d - 56 to 64d + 4 us in its worst phase, and changers probably read
  alike. Longer blinks would now and then read as the next address, whose button is always down.
- The car's oscillator (5 %) is trimmed on the rails: start edge to start edge of two neighbouring clean words is 7510
  us; intervals more than 6 % off are dropped, the middle of the last three counts. The trim scales the light timer,
  lives in EEPROM (written at standstill only) and gives 0.2 %. No light before the first trim.

The CU at the finish line, for periods that read as address 4 or 5 in eight-car mode:
- the detection (two equal periods) and its time stay as they are; the event waits for the name;
- the first period of a passage is never used (the LED may come into view while lit);
- the name is the middle value of the next ones, 8 at most, closed after 8 or when the light is gone for 5 ms, then the
  nearest of the four. With no other period left, the second one alone decides;
- the event then carries addresses 4-7 and nothing else changes: laps, ranks, tower, `?` events.
Lights read as addresses 6 and 7 (a real ghost or pace car) are ignored in this mode.

## Accessories

A Check Lane or a pit adapter sees address 4 or 5 and answers in that window. The CU acknowledges it. If exactly one
flashed car is in use the report is its own, else it is dropped: replayed on recorded races, any guess gives 17 to 47 %
of the sector times to the wrong car, and a wrong one can cost a lap.

## App to CU

Version answer 8402. The `C` table (and `EA`) takes 8 entries with today's characters; the receive buffer grows from 16
to 20 bytes. Eight entries only go to a CU that answers 8402 or more. In eight-car mode entries 5-8 are the flashed
cars; Carrera controllers coded 5 and 6 drive cars 5 and 6 without the app.

Diagnostics, `I` (answered today with its letter only): the last finish-line passage (address read, number of periods,
middle period in us, highest and lowest) and the last power cut (which rule fired, highest current, how long). They
settle the two measures this design needs most: how long the light is seen, and what the rails really carry.

## Limits

- No stock car 5, 6 or 7, no ghost, no pace car on the track in this mode. A stock car 5 or 6 by mistake: false laps.
- Two flashed cars with one number follow the same trigger, as two stock cars would. The app warns when one number
  crosses the line twice within 2 s.
- No false start for cars 7 and 8. No fuel for cars 5-8. The pit adapter's own lap count must be off.
- Speed and brake levels of flashed cars: not on the rails in this version (command 0 at address 6 lit the start lamps
  of the 2008 Black Box); the app scales the trigger.
- Not for car-managed fuel (fuel switch on without a pit adapter) until tried with one stock car.

## Not known, to be measured, cheapest first

1. A changer with a borrowed light, a blink 2 to 8 % short, at speed (the infrared tester).
2. How many mm the light is seen (`I`): at least 3.2 on this line; below about 5, use addresses 1 and 2 instead of 4 and
   5 (128 and 192 us, shifts of 8 us), at the price of stock cars 2 and 3.
3. Stock cars, changers and the pit adapter without any ACT word (cars 7 and 8 both driven), and with command 4 at
   address 7 (the old Black Box sent it with value 1).
4. The pit lane's 150 us cut on this track.
5. The current of 5 to 8 cars.
