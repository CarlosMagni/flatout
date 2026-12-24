"""The players' hub (web/js/input.js), run by node with fake pads, keys, focus and clock: joining, what goes out to the
cars and when, and every way a car must stop (pad gone, focus lost, E-STOP)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

import racelab

HUB = Path(racelab.__file__).parent / "web" / "js" / "input.js"

SCRIPT = r"""
import test from "node:test";
import assert from "node:assert/strict";

const env = { pads: [], focus: true, store: {}, on: {} };
const define = (o, k, value) => Object.defineProperty(o, k, { value, configurable: true, writable: true });
define(globalThis, "document", { hidden: false, hasFocus: () => env.focus, documentElement: {}, addEventListener() {} });
define(globalThis, "navigator", { language: "en", getGamepads: () => env.pads });
define(globalThis, "localStorage", { getItem: (k) => env.store[k] ?? null, setItem: (k, v) => { env.store[k] = v; }, removeItem: (k) => { delete env.store[k]; } });
define(globalThis, "requestAnimationFrame", () => {});
define(globalThis, "addEventListener", (name, fn) => { env.on[name] = fn; });
const { PlayerHub, padName } = await import(process.env.HUB);

const SONY = "DualSense Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 0ce6)";
const XBOX = "Xbox Wireless Controller (STANDARD GAMEPAD Vendor: 045e Product: 0b13)";
const button = (value = 0) => ({ value, pressed: value > 0.1 });
const pad = (index, id = SONY, mapping = "standard") => ({
  id, index, mapping, connected: true, axes: mapping ? [0, 0, 0, 0] : [0, 0, 0, 0, 0, 0], buttons: Array.from({ length: 17 }, () => button()),
  set(n, value) { this.buttons[n] = button(value); return this; },
});

// a hub on a table with `cars` cars, the time in our hands: run(ms) makes the frames of a 60 Hz page
function table({ cars = 6, open = true, reload = false } = {}) {
  Object.assign(env, { focus: true, on: {} }, reload ? {} : { pads: [], store: {} });
  const hub = new PlayerHub(), log = { sent: [], claims: [], left: [], said: [], stops: 0 }, mine = new Set();
  let now = 1000;
  const x = { hub, log, mine, now: () => now,
    run(ms) { for (const end = now + ms; now < end;) { now += 16; hub._frame(now); } return x; },
    skip(ms) { now += ms; },
    last: (slot) => log.sent.findLast((m) => m.slot === slot),
    key: (type, code, more = {}) => hub._key({ type, code, key: code, preventDefault() {}, ...more }),
    join(p) { env.pads[p.index] = p; p.set(7, 1); x.run(50); p.set(7, 0); x.run(50); return p; } };
  hub.setSinks({
    drive: (slot, v, lane) => mine.has(slot) && !!log.sent.push({ slot, v, lane, t: now }),
    claim: (slot, force) => { mine.add(slot); log.claims.push(force ? [slot, "asked"] : [slot]); },
    leave: (slot) => { mine.delete(slot); log.left.push(slot); },
    freeCar: (taken) => [...Array(cars).keys()].find((s) => !taken.includes(s)) ?? null,
    estop: () => { log.stops++; hub.setPaused(true); },
    status: (key) => log.said.push(key),
  });
  hub.open = open;
  hub.start();
  return x;
}

test("a press joins on the next free car, and the squeeze that joined never drives", () => {
  const x = table({ cars: 7 });
  const pads = [pad(0), pad(1), pad(2, XBOX), pad(3), pad(4), pad(5), pad(6)];
  env.pads = pads;
  x.run(100);
  assert.equal(x.hub.players.length, 0);                      // there, not touched
  for (const p of pads) p.set(7, 1);
  x.run(300);
  assert.deepEqual(x.hub.players.map((p) => p.slot), [0, 1, 2, 3, 4, 5, 6]);
  assert.deepEqual(x.log.sent, []);                           // seven triggers at the end, no car moves
  assert.ok(x.hub.players.every((p) => p.run.live === 15 && !p.run.released));  // the gauges do
  for (const p of pads) p.set(7, 0);
  x.run(50);
  pads[1].set(7, 0.5);                                        // two pads of one model: each its own car
  x.run(50);
  assert.deepEqual(x.log.sent.map((m) => [m.slot, m.v]), [[1, 7]]);
});

test("without the card a new pad takes nothing, a known one has its car back", () => {
  const x = table({ open: false });
  x.join(pad(0));
  assert.equal(x.hub.players.length, 0);
  assert.deepEqual(x.log.said, ["ctl.pad_unknown"]);
  x.hub.open = true;
  x.join(env.pads[0]);
  x.hub.change(SONY, { deadzone: 0.2 });
  const y = table({ open: false, reload: true });              // the page is loaded again
  assert.deepEqual(y.hub.players.map((p) => [p.input, p.index, p.slot]), [[SONY, 0, 0]]);
  assert.equal(y.hub.setup(SONY).deadzone, 0.2);
  y.join(env.pads[0]);
  assert.deepEqual(y.log.claims, [[0]]);
  env.pads[0].set(7, 1);
  y.run(50);
  assert.equal(y.last(0).v, 15);
});

test("the throttle: at most every 90 ms, a 0 at once, said again every 500 ms while held", () => {
  const x = table(), p = x.join(pad(0));
  const t0 = x.now();
  for (let k = 0; k < 60; k++) { p.set(7, 0.2 + 0.013 * k); x.run(16); }
  const gaps = x.log.sent.slice(1).map((m, i) => m.t - x.log.sent[i].t);
  assert.ok(gaps.length >= 5 && gaps.every((g) => g >= 90), String(gaps));
  p.set(7, 0);
  x.run(16);
  assert.equal(x.last(0).v, 0);                                // not 90 ms later
  assert.equal(x.last(0).t, x.now());
  p.set(7, 1);
  x.run(100);
  const n = x.log.sent.length;
  x.run(2000);
  assert.equal(x.log.sent.length - n, 3 + 0, "keepalives in 2 s");
  p.set(7, 0);
  x.run(16);
  const quiet = x.log.sent.length;
  x.run(3000);
  assert.equal(x.log.sent.length, quiet);                      // at rest: nothing
});

test("the lane button is down exactly as long as it is held, at throttle 0 too", () => {
  const x = table(), p = x.join(pad(0));
  for (const [n, v] of [[0, 0], [2, 0.6]]) {                   // cross, then square with the trigger squeezed
    p.set(7, v);
    x.run(200);
    x.log.sent.length = 0;
    p.set(n, 1);
    x.run(16);
    assert.ok(x.last(0).lane && x.hub.players[0].run.lane);
    x.run(5000);
    assert.ok(x.log.sent.every((m) => m.lane) && x.log.sent.length >= 9);   // told again: the server's dead man
    p.set(n, 0);
    x.run(16);
    assert.ok(!x.last(0).lane && x.last(0).t === x.now());
  }
  p.set(1, 1).set(3, 1);                                       // circle, triangle: not it
  x.run(50);
  assert.ok(!x.last(0).lane);
});

test("a pad that goes stops its car, and finds it again", () => {
  const x = table(), a = x.join(pad(0)), b = x.join(pad(1));
  a.set(7, 1); b.set(7, 1);
  x.run(200);
  env.pads[0] = null;                                          // its battery
  x.run(16);
  assert.deepEqual([x.last(0).v, x.last(1).v], [0, 15]);
  assert.deepEqual(x.log.said, ["ctl.pad_gone"]);
  const spare = pad(2);                                        // the same model, lying there: it takes nothing by itself
  env.pads[2] = spare;
  x.run(100);
  env.pads[0] = a;                                             // back, the trigger still squeezed
  x.run(600);
  assert.equal(x.last(0).v, 0);
  a.set(7, 0); x.run(50); a.set(7, 1); x.run(50);
  assert.equal(x.last(0).v, 15);
  env.pads[1] = null; b.index = 3; b.set(7, 0); env.pads[3] = b;  // back in another place: with a press
  x.run(50);
  b.set(0, 1); x.run(50); b.set(0, 0); x.run(50);
  assert.deepEqual(x.hub.players.map((p) => [p.index, p.slot]), [[0, 0], [3, 1]]);
  x.join(spare);
  assert.deepEqual(x.hub.players.map((p) => p.slot), [0, 1, 2]);  // nobody misses it: a new player
});

test("no focus, no throttle, even when the browser keeps the last values of the pads", () => {
  const x = table(), p = x.join(pad(0));
  p.set(7, 1).set(0, 1);
  x.run(50);
  assert.deepEqual([x.last(0).v, x.last(0).lane], [15, true]);
  env.focus = false;
  env.on.blur();
  assert.deepEqual([x.last(0).v, x.last(0).lane], [0, false]);    // at once, not at the next frame
  assert.deepEqual(x.log.said, ["ctl.no_focus"]);
  const n = x.log.sent.length;
  x.run(5000);
  assert.equal(x.log.sent.length, n);
  env.focus = true;
  x.run(500);
  assert.equal(x.log.sent.length, n);                             // still squeezed: no surprise start
  p.set(7, 0).set(0, 0); x.run(50); p.set(7, 1); x.run(50);
  assert.equal(x.last(0).v, 15);
  env.focus = false;                                              // no blur event either: the next frame sees it
  x.run(16);
  assert.equal(x.last(0).v, 0);
  env.pads[1] = pad(1).set(0, 1);
  x.run(50);
  assert.equal(x.hub.players.length, 1);                          // nobody joins from another window's game
});

test("a page that froze does not start the car again by itself", () => {
  const x = table(), p = x.join(pad(0));
  p.set(7, 1);
  x.run(100);
  x.skip(1400);                                                   // a hiccup: the server still holds what it was told
  x.run(50);
  assert.equal(x.last(0).v, 15);
  x.skip(4000);
  x.run(2000);
  assert.equal(x.last(0).v, 0);
  p.set(7, 0); x.run(50); p.set(7, 1); x.run(50);
  assert.equal(x.last(0).v, 15);
});

test("the E-STOP: a hold of one second on any pad, with or without a player or the focus", () => {
  const x = table({ open: false }), p = pad(0);
  env.pads = [p];
  p.set(9, 1);
  x.run(900);
  p.set(9, 0);
  x.run(50);
  assert.equal(x.log.stops, 0);                                   // a tap is not one
  env.focus = false;
  p.set(9, 1);
  x.run(5000);
  assert.equal(x.log.stops, 1);                                   // once, until let go
  p.set(9, 0); x.run(50); p.set(9, 1); x.run(1100);
  assert.equal(x.log.stops, 2);
  assert.deepEqual(x.log.said, []);                               // that button is no way to join
  env.focus = true;
  p.set(9, 0);
  x.hub.setPaused(false);
  x.hub.open = true;
  x.join(p);
  p.set(7, 1);
  x.run(50);
  assert.equal(x.last(0).v, 15);
  x.hub.setPaused(true);
  assert.equal(x.last(0).v, 0);
  x.run(3000);
  x.hub.setPaused(false);
  x.run(3000);
  assert.equal(x.last(0).v, 0);                                   // released, the trigger still squeezed
});

test("a pad without the standard mapping: squeeze to the end, let go", () => {
  const drive = (axis, rest, end) => {
    const x = table(), p = pad(0, "Generic   USB  Joystick (Vendor: 0079 Product: 0006)", "");
    env.pads = [p];
    p.set(4, 1); x.run(50); p.set(4, 0);
    const r = x.hub.players[0].run;
    x.run(3000);
    assert.ok(r.learn && !r.live);                                // reads 0 until it is first touched
    p.axes[axis] = rest + (end - rest) * 0.05;
    x.run(200);
    for (const v of [end, 0.4 * end, end]) {                      // kept squeezed, or half way: that is not its rest
      p.axes[axis] = v;
      x.run(4000);
      assert.ok(r.learn && !r.live);
    }
    p.axes[axis] = rest;
    x.run(1700);
    assert.ok(!r.learn, "learnt");
    const at = (v) => { p.axes[axis] = v; x.run(120); return [r.live, x.last(0)?.v ?? 0]; };
    assert.deepEqual([at(rest), at((rest + end) / 2)[0] > 5, at(end), at(rest)], [[0, 0], true, [15, 15], [0, 0]]);
    for (const n of [0, 1, 2, 3]) { p.set(n, 1); x.run(20); assert.ok(x.last(0).lane); p.set(n, 0); x.run(20); }
    return x;
  };
  drive(4, -1, 1);                                                // a trigger
  drive(1, 0, -1);                                                // a stick, pushed up
  const x = drive(5, -0.96, 1);
  const y = table({ reload: true });                              // learnt once for all
  y.join(env.pads[0]);
  assert.ok(!y.hub.players[0].run.learn);
  const p = x.hub.players[0];
  x.hub.learn(p);                                                 // asked for again, then forgotten
  x.run(11000);
  assert.ok(!p.run.learn && x.hub.setup(p.input).gas.axis === 5);
});

test("two keyboards, keys that get stuck nowhere", () => {
  const x = table();
  x.hub.add("keys0");
  x.hub.add("keys1");
  x.run(50);
  x.key("keydown", "KeyD");
  x.run(700);
  assert.deepEqual([x.last(0), x.last(1).v], [undefined, 15]);
  x.key("keydown", "KeyS");
  x.run(16);
  assert.ok(x.last(1).lane);
  x.key("keyup", "KeyS");
  x.key("keyup", "KeyD", { target: { closest: () => ({}) } });    // let go while in a text field
  x.run(700);
  assert.deepEqual([x.last(1).v, x.last(1).lane], [0, false]);
  x.key("keydown", "KeyD", { target: { closest: () => ({}) } });  // typed there: not driving
  x.run(200);
  assert.equal(x.last(1).v, 0);
  x.key("keydown", "ArrowUp");
  x.run(700);
  x.key("keydown", "MetaLeft", { key: "Meta", metaKey: true });
  x.key("keyup", "MetaLeft", { key: "Meta" });                    // macOS: no keyup for the arrow
  x.run(700);
  assert.equal(x.last(0).v, 0);
  x.key("keydown", "ArrowUp"); x.run(700);
  env.on.blur();
  x.key("keydown", "ArrowUp", { repeat: true });                  // still held when the window comes back
  x.run(700);
  assert.equal(x.last(0).v, 0);
  assert.ok(x.hub.usesKey("ArrowRight") && !x.hub.usesKey("ArrowDown") && !x.hub.usesKey("Space"));
});

test("two players on one car: the first drives; a car left is stopped and handed back", () => {
  const x = table(), a = x.join(pad(0)), b = x.join(pad(1)), [pa, pb] = x.hub.players;
  b.set(7, 1); x.run(100);
  x.hub.setCar(pb, 0);
  assert.equal(x.last(1).v, 0);
  assert.deepEqual([x.log.left, x.log.claims.at(-1)], [[1], [0, "asked"]]);
  b.set(7, 0); x.run(100);
  a.set(7, 0.5); b.set(7, 1);
  x.log.sent.length = 0;
  x.run(2000);
  assert.ok(x.log.sent.length && x.log.sent.every((m) => m.slot === 0 && m.v === 7));
  env.pads[0] = null;                                             // the first one's pad dies: the other takes over
  x.run(200);
  assert.equal(x.last(0).v, 15);
  env.pads[0] = a.set(7, 0);
  x.run(200);
  assert.equal(x.last(0).v, 0);
  x.hub.remove(pa);
  assert.deepEqual(x.log.left, [1]);
  x.run(200);
  assert.equal(x.last(0).v, 15);
});

test("a trigger that never quite rests is no press", () => {
  const x = table(), p = pad(0);
  env.pads = [p];
  p.buttons[7] = { value: 0.02, pressed: true };                  // some browsers: pressed as soon as it is not 0
  x.run(500);
  assert.equal(x.hub.players.length, 0);
  p.set(0, 1);
  x.run(50);
  assert.equal(x.hub.players.length, 1);
});

test("no free car: the one of a player whose pad is not there, else the card asks", () => {
  const x = table({ cars: 2 });
  const a = x.join(pad(0)), b = x.join(pad(1)), c = x.join(pad(2, XBOX));
  assert.deepEqual(x.hub.players.map((p) => p.slot), [0, 1, null]);
  c.set(7, 1); x.run(100);
  assert.ok(x.hub.players[2].run.live === 15 && x.log.sent.length === 0);
  env.pads[1] = null;
  x.run(50);
  x.join(pad(3, "8BitDo Pro 2 (Vendor: 2dc8 Product: 6006)", ""));
  assert.deepEqual(x.hub.players.map((p) => [p.index, p.slot]), [[0, 0], [2, null], [3, 1]]);
});

test("a broken storage is an empty table", () => {
  for (const bad of ["null", "3", "{", '{"players":{}}', '{"players":[null,{"input":3}]}']) {
    env.store = { "racelab.players": bad };
    assert.deepEqual(table({ reload: true }).hub.players, []);
  }
});

test("names short enough for a card", () => {
  const names = {
    [SONY]: "DualSense", [XBOX]: "Xbox", "Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 09cc)": "PlayStation",
    "54c-ce6-DualSense Wireless Controller": "DualSense", "DualSense Wireless Controller Extended Gamepad": "DualSense",
    "Pro Controller (STANDARD GAMEPAD Vendor: 057e Product: 2009)": "Switch", "Xbox 360 Controller (XInput STANDARD GAMEPAD)": "Xbox 360",
    "USB Gamepad (Vendor: 0810 Product: e501)": "USB Gamepad", "Unknown Gamepad (Vendor: 1234 Product: 0001)": "Unknown Gamepad", "": "?",
    "Generic USB Joystick (Vendor: 0079 Product: 0006)": "Generic USB Joystick", "Logitech Dual Action Rumblepad (Vendor: 046d)": "Logitech Dual Action",
    ["X".repeat(40)]: "X".repeat(20),
  };
  for (const [id, name] of Object.entries(names)) assert.equal(padName(id), name);
});
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_players_hub():
    r = subprocess.run(["node", "--no-warnings", "--input-type=module", "-"], input=SCRIPT, capture_output=True, text=True,
                       timeout=60, env={"PATH": str(Path(shutil.which("node")).parent), "HUB": HUB.as_uri()})
    assert r.returncode == 0, r.stdout + r.stderr
