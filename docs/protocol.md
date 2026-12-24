# CU serial / Bluetooth protocol

How an application talks to the Control Unit (CU) of a Carrera Digital 124/132
track, over a serial cable or through the Carrera AppConnect Bluetooth dongle.

This is not an official Carrera specification. It collects what the public
carreralib project and the community documentation (slotbaer.de) describe, plus
the project's own observations. It may be incomplete. The
reference implementation is [`carreralib/`](../carreralib)
([`protocol.py`](../carreralib/src/carreralib/protocol.py),
[`cu.py`](../carreralib/src/carreralib/cu.py)).

The `B` command (software drivers), specific to this project, is specified separately in
[bot-protocol.md](bot-protocol.md). What only our hardware 8 firmware
([firmware/hw8](../firmware/hw8/README.md)) does is marked with its version (command `0`), e.g. *8402*.

## 1. Transports

| | |
|---|---|
| Serial | 19200 baud, 8N1, on the CU's serial port (USB-serial adapter) |
| Bluetooth LE | Carrera AppConnect: a BLE-to-serial bridge plugged into the CU's serial port (19200 8N1 behind the bridge) |

Bluetooth LE parameters:

| Item | Value |
|---|---|
| Advertised name | `Control_Unit` |
| Service UUID | `39DF7777-B1B4-B90B-57F1-7144AE4E4A6A` |
| Write characteristic (host → CU) | `39DF8888-B1B4-B90B-57F1-7144AE4E4A6A` |
| Notify characteristic (CU → host) | `39DF9999-B1B4-B90B-57F1-7144AE4E4A6A` |
| Firmware update block size | 18 bytes at most |

The AppConnect accepts one BLE connection at a time: the phone app must be
closed before another program connects.

## 2. Frames (host → CU)

```
serial:  "  <letter> <parameters> [<checksum>]  $        (0x22 ... 0x24)
BLE:        <letter> <parameters> [<checksum>]           (one GATT write, no delimiters)
```

The examples below omit the framing and show `<letter><parameters><checksum>`.

**Parameters** are ASCII characters that encode *nibbles*: character =
`'0'` + value, so 0-9 are `0`-`9` and 10-15 are `:` `;` `<` `=` `>` `?`.

| Notation | Meaning |
|---|---|
| `Y` | one nibble (0..15), one character |
| `B` | one byte, two characters: low nibble first, then high nibble |
| `I` | 32-bit unsigned integer, eight characters: the four bytes most significant first, each written as `B` |
| `c` | one literal ASCII character |
| `r` | one raw byte (not nibble-encoded) |
| `C` | checksum, see below |

**Checksum**: the sum of the ASCII codes of everything after the command
letter, modulo 16, encoded as a nibble (`'0'` + sum & 0x0F). Example: `J6091`
→ `0` → `J60910`. The `$` delimiter is not part of the sum. Commands without a
checksum: `0`, `?`, `B`, and the `F` blocks of a firmware update.

Examples, as sent on a serial line (with framing):

| What | Frame |
|---|---|
| version request | `"0$` |
| poll | `"?$` |
| press the Start button | `"T22$` |
| clear the position tower display | `"J60910$` |
| show car 2 in position 1 on the position tower | `"J6411<$` |
| set the maximum speed of car 2 to 9 (repeat 2) | `"J0492?$` |
| reset the CU timer | `"=101$` |
| bots: slot 1 at throttle 8, the other slots on their controllers | `"C0080000000008$` |
| bot, slot 1, throttle 10 (bot firmware module) | `"B1:$` |

## 3. Responses (CU → host)

On a serial line a response is the bytes up to a `$`, or up to a `#`. Three
things to know:

- **Echo.** The CU answers a command with the command letter, which is how a
  host pairs a response with its request. A response of `#` (or an empty one)
  means the CU did not understand the command: the stock firmware answers `#`
  to `B`.
- **Spontaneous frames.** Status and timer frames (below) can arrive while the
  host waits for the answer to another command. A client must classify every
  received frame by its content, not assume it answers the last request.
- **BLE.** Notifications that end with `$` do not carry the leading command
  letter. carreralib puts it back (`0` for a 6-byte notification, which is a
  version answer, `?` for any other), so both transports look the same to
  the caller. After that, an echo-only answer to a command `X` can look like
  `X` or `?X`; RaceLab accepts both.

### 3.1 Version (answer to `0`)

`0` + 4 characters + checksum, e.g. `05339` + `C`: hardware `5`, firmware
`339`.

### 3.2 Status (answer to `?` when no timer event is pending)

`?:` followed by:

| Offset | Format | Content |
|---|---|---|
| 0..7 | 8 × `Y` | fuel level of addresses 0..7 (0..15) |
| 8 | `Y` | start phase (below) |
| 9 | `Y` | mode bit mask: 1 = fuel mode, 2 = real fuel mode, 4 = pit lane adapter connected, 8 = lap counter connected |
| 10..11 | `B` | pit lane bit mask: bit *n* = address *n* is in the pit lane |
| 12 | `Y` | display type: 6 or 8 drivers; *8402*: 9 = eight driven cars (section 5), whose fuel levels 4..7 are then 14, full |
| 13..14 | | two extra bytes sent by recent CU versions (meaning unknown) |
| last | `C` | checksum |

Start phase: 0 = race / idle (lights off), 1 = start armed (5 red lights),
2..6 = countdown (1 to 5 lights on), 7 = lights out (GO), 8..9 = false start.

### 3.3 Timer event (answer to `?` when one is pending)

`?` + `Y` address + `I` timestamp + `Y` sector + `C` — 12 characters.

- address: the controller address **plus 1** on the wire (1..8 for addresses
  0..7);
- timestamp: CU clock in milliseconds, 32 bits, wraps around: a lap time is the
  difference of two timestamps modulo 2³²;
- sector: 1 = start/finish line, 2 and 3 = Check Lanes (intermediate times).

Example: `?20010;9?41;` is address 1, timestamp 105295 ms, sector 1.

### 3.4 Diagnostics (answer to `I`, *8402*)

The stock firmware answers `II9`: the letter, `I`, the checksum. From 8402 on eight numbers stand between the second `I`
and the checksum, 12 bits each, three characters, low nibble first. Always 27 characters (counted from 0 here).

| # | Characters | Content |
|---|---|---|
| 0 | 2..4 | the last light seen at the finish line: address read, 0..7 (one blink per 64 µs × (address + 1)), + 8 on sensor B |
| 1 | 5..7 | periods seen in that passage, 4095 = as many or more |
| 2 | 8..10 | the middle one, in µs, of the 8 at most measured after the first |
| 3, 4 | 11..13, 14..16 | the highest and the lowest of those, in µs |
| 5 | 17..19 | the last cut by the overcurrent protection: 0 = none since power-up, 1 = limit (8 A for 5 ms), 2 = hard limit (16 A for 3 ms), 3 = the rail voltage collapsed (30 ms) |
| 6 | 20..22 | highest current since that rule began to count, as the raw shunt sample of `?` bytes 13..14 (35.45 mA per count, computed, never checked against a load) |
| 7 | 23..25 | time without power, × 10 ms, 4095 = 41 s or more; still counting while the power is off |

Every car is measured, with eight driven cars or not: periods × middle one (µs) × speed (m/s) / 1000 is how many mm the
sensor sees its light. A cut made on purpose (Code key) does not count. The numbers stay until the next light or cut.
The Carrera Bluetooth module does not relay `I`: it needs a serial link or the CU's radio node.

Example: `II3007100018019?00000000006`: car 4 on sensor A, 23 periods of 256 µs (highest 264, lowest 249), no cut.

## 4. Commands

| Letter | Frame | Effect |
|---|---|---|
| `0` | `0` | version request |
| `?` | `?` | poll: returns a pending timer event, otherwise the status |
| `J` | `J` `B`(word \| address<<5) `Y`(value) `Y`(repeat) `C` | **programming word** (below) |
| `T` | `T` `Y`(button) `C` | simulate a CU button: 1 = Pace/ESC, 2 = Start/Enter, 5 = Speed, 6 = Brake, 7 = Fuel, 8 = Code |
| `:` | `:` `B`(mask) `C` | ignore controllers: bit *n* set = address *n* is excluded from timing |
| `=` | `=` `Y`(1) `Y`(0) `C` | reset the CU timer (`=101`) |
| `C` | `C` 6 × (`c`(throttle) `c`(lane)) `C` | software drivers on the stock CU: host throttle for the 6 slots at once (*8401*: 7, *8402*: 8), see [bot-protocol.md](bot-protocol.md) |
| `B` | `B` `c`(address) `c`(value) | software drivers, bot firmware module only: see [bot-protocol.md](bot-protocol.md) |
| `G`, `E`, `F` | | firmware update: see section 7. **Never send them otherwise.** |
| `I` | `I` | the stock CU only answers the letter; *8402*: diagnostics, section 3.4 |

### Programming words (`J`)

`J` takes a 5-bit word number and an address (0..7) packed in one byte
(`word | address << 5`), a value 0..15 and a repeat count 1..15 (how many
times the word is repeated on the track).

| Word | Meaning | Address | Value |
|---|---|---|---|
| 0 | maximum speed of a car | car | 0..15 (repeat 2) |
| 1 | brake strength of a car | car | 0..15 (repeat 2) |
| 2 | fuel tank size of a car | car | 0..15 (repeat 2) |
| 6 | position tower: car in a given position | car | position 1..8; value 9 with address 0 clears the display |
| 17, 18 | lap counter, high and low nibble of the lap number | 7 | 0..15 |
| 4 | *8402*: number of a car with our program: "you are car 5..8", taken by one that has none, or "car 5..8, forget yours" | 7 | 4..7, or 12..15 |
| 22 | *8402*: eight driven cars, 1 = on, 0 = off. Taken by the CU, which keeps it, and not sent on the track. Its checksum must be right | 7 | 0, 1 |
| 3, 4, 7 | reset, normal operation, chequered flag | | not used by RaceLab |

## 5. Addresses

| Address | Who |
|---|---|
| 0-5 | the 6 controllers (wired or Wireless+, the CU does not tell them apart) |
| 6 | autonomous car (ghost car) |
| 7 | pace car |

Software drivers (the `C` and `B` commands) only exist on addresses 0-5, and on 6 with our hardware 8 firmware from
8401 on (a 7th pair in `C`, see [bot-protocol.md](bot-protocol.md)). Timer events
report the address of the car that crossed, plus 1 on the wire.

**Eight driven cars** (*8402*, a switch of the CU, off by default): addresses 4..7 are cars 5..8, four cars whose decoder
runs our program, and there is no ghost and no pace car. Word 22 above switches it, or the BRAKE key: hold it while the
CU powers up, then each press steps through 6 cars (1 lamp), 8 (2) and eight driven (3), START keeps. A factory reset
switches it off. The status frame shows it. What goes on the track then:
[firmware/hw8/docs/eight-cars.md](../firmware/hw8/docs/eight-cars.md).

## 6. Timings

- The CU refreshes each controller's throttle on the track once per cycle of
  about 75 ms, whether or not a controller is plugged in. The latency from a
  command to the car is therefore up to about 75 ms plus the link latency.
- Programming is slow: about 150 ms per operation (one word per 75 ms cycle,
  sent twice). Refreshing the position tower for 8 cars takes about 1.2 s.

## 7. Firmware update

Described by carreralib's `fw.py` and RaceLab's *System → Advanced options*
panel. Software drivers do not need it (see the `C` command). Firmware images
are `.HMF` files; the V339 images used by this project are built from source
into `firmware/build/` (tags and SHA-256 in `firmware/manifest.json`).

1. `GB` (+ checksum, `GB2`): the CU restarts in its bootloader. Wait about 2 s.
2. For each line of the `.HMF` file (with its surrounding double quotes
   removed): on serial, `E` + the line + checksum; over BLE, the line is cut
   into blocks of at most 18 bytes, each sent as `F` + one raw byte (the block
   length) + the block, followed by `E` + checksum to commit the line.
3. After the last line the CU restarts on the new firmware.

Through the Carrera BLE module (AppConnect), the CU itself never sees the F
blocks: the module acknowledges them, then sends the whole line to the CU as one
`E<line><checksum>` frame on the `E` commit. It sends the `"` and the letter of
every frame first and the rest only once the CU has echoed that letter, as V339
does at once (firmware/hw8's bootloader too: a refused frame there ends `!$`).

If the process is interrupted, the CU stays in its bootloader; the image has to
be sent again from the first line (without `GB`).

## 8. Warnings

- **Never send `GB` outside a firmware update.** It restarts the CU in its
  bootloader, where it no longer behaves as a normal CU until a complete image
  has been sent. The same goes for `E` and `F`.
- `C` takes the cars away from their controllers: send it only for software
  drivers, and keep resending it while they are active (it expires after about
  750 ms, see [bot-protocol.md](bot-protocol.md)).
- On hardware 8 (v8339) the CU **ignores `J`**: RaceLab sets a car's levels
  with the CU keys instead (`car.program_live`, one car on the track).
- Programming words 0, 1 and 2 **reprogram cars**, which remember the values
  permanently. Use them only from a setup screen, one car at a time on the
  track, never during a race.
- The programming channel is slow (section 6): coalesce updates instead of
  queueing them.
- RaceLab enforces these rules itself: `G`, `E` and `F` are only sent in
  firmware-update mode, `C` and `B` only by its software drivers.
