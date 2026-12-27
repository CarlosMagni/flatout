"""The players' hub (web/js/input.js), run by node with fake pads, keys, focus and clock: what a pad without a car leads to,
what goes out to the cars and when, and every way a car must stop (pad gone, focus lost, E-STOP, a page that froze)."""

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
define(globalThis, "document", { hidden: false, hasFocus: () => env.focus, documentElement: {}, addEventListener(name, fn) { if (name === "visibilitychange") env.hidden = fn; } });
define(globalThis, "navigator", { language: "en", getGamepads: () => env.pads });
define(globalThis, "localStorage", { getItem: (k) => env.store[k] ?? null, setItem: (k, v) => { env.store[k] = v; }, removeItem: (k) => { delete env.store[k]; } });
define(globalThis, "requestAnimationFrame", () => {});
define(globalThis, "addEventListener", (name, fn) => { env.on[name] = fn; });
const { PlayerHub, SCREEN, buttonLabel, decide, gasLabel, padName, place } = await import(process.env.HUB);

const SONY = "DualSense Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 0ce6)";
const XBOX = "Xbox Wireless Controller (STANDARD GAMEPAD Vendor: 045e Product: 0b13)";
const ODD = "Generic   USB  Joystick (Vendor: 0079 Product: 0006)";
const button = (value = 0) => ({ value, pressed: value > 0.1 });
const pad = (index, id = SONY, mapping = id === ODD ? "" : "standard") => ({
  id, index, mapping, connected: true, axes: mapping ? [0, 0, 0, 0] : [0, 0, 0, 0, 0, 0], buttons: Array.from({ length: 17 }, () => button()),
  set(n, value) { this.buttons[n] = button(value); return this; },
});

// a hub on a table, the time in our hands: run(ms) makes the frames of a 60 Hz page
function table({ reload = false } = {}) {
  Object.assign(env, { focus: true, on: {} }, reload ? {} : { pads: [], store: {} });
  const hub = new PlayerHub(), log = { sent: [], pressed: [], lost: [], unfocused: 0, stops: 0, elsewhere: 0 };
  let now = 1000;
  const x = { hub, log, now: () => now, shown: true, lag: 0, replies: [],
    // the same, the network's answers and the promises let through at each picture
    async live(ms) {
      for (const end = now + ms; now < end;) {
        now += 16;
        for (; x.replies[0]?.[0] <= now;) x.replies.shift()[1]();
        await new Promise((r) => setImmediate(r));
        hub._frame(now);
      }
      return x;
    },
    run(ms) { for (const end = now + ms; now < end;) { now += 16; hub._frame(now); } return x; },
    skip(ms) { now += ms; },
    last: (slot) => log.sent.findLast((m) => m.slot === slot),
    value: (slot) => { const m = x.last(slot); return m ? [m.v, m.lane] : null; },
    key: (type, code, more = {}) => hub._key({ type, code, key: code, preventDefault() {}, stopPropagation() {}, ...more }),
    press(p, n = 0) { env.pads[p.index] = p; p.set(n, 1); x.run(100); p.set(n, 0); x.run(100); return p; },
    // pressed, and given car `slot` by the server
    join(p, slot) { x.press(p); hub.give(p.id, p.index, slot, 0); x.run(50); return p; } };
  hub.setSinks({
    // answered `x.lag` ms later, by live()
    send: (slot, v, lane, hold = true) => { log.sent.push({ slot, v, lane, hold, t: now }); return x.lag && new Promise((done) => x.replies.push([now + x.lag, done])); },
    shown: () => x.shown,
    elsewhere: () => { log.elsewhere++; },
    press: (input, p) => log.pressed.push([input, p?.index ?? null]),
    lost: (p) => log.lost.push(p.slot), unfocused: () => { log.unfocused++; },
    estop: () => { log.stops++; hub.setPaused(true); },
  });
  hub.start();
  return x;
}

test("a pad without a car says so at its first press, and the squeeze that joined never drives", () => {
  const x = table(), pads = [pad(0), pad(1), pad(2, XBOX)];
  env.pads = pads;
  x.run(100);
  assert.deepEqual(x.log.pressed, []);                        // there, not touched
  for (const p of pads) { p.set(7, 1); x.run(150); }
  x.run(300);
  assert.deepEqual(x.log.pressed, [[SONY, 0], [SONY, 1], [XBOX, 2]]);  // once each, however long it is held
  pads.forEach((p, slot) => x.hub.give(p.id, p.index, slot, 0));
  x.run(300);
  assert.deepEqual(x.log.sent, []);                           // three triggers at the end, no car moves
  assert.ok(x.hub.players.every((p) => p.run.live === 15 && !p.run.released));  // the gauges do
  for (const p of pads) p.set(7, 0);
  x.run(50);
  assert.deepEqual(x.log.sent.map((m) => [m.slot, m.v]), [[0, 0], [1, 0], [2, 0]]);  // seen empty: said once
  pads[1].set(7, 0.5);                                        // two pads of one model: each its own car
  x.run(50);
  assert.deepEqual(x.log.sent.slice(3).map((m) => [m.slot, m.v]), [[1, 7]]);
  assert.equal(x.log.pressed.length, 3);
});

test("the throttle: every change with the next picture, a 0 at once, said again every 500 ms while held", () => {
  const x = table(), p = x.join(pad(0), 0);
  for (let v = 1; v <= 15; v++) {                              // a trigger squeezed in a quarter of a second
    p.set(7, 0.08 + 0.92 * v / 15);
    x.run(16);
    assert.deepEqual([x.last(0).v, x.last(0).t], [v, x.now()]);  // no step waits for the one before
  }
  p.set(7, 0);
  x.run(16);
  assert.equal(x.last(0).v, 0);
  assert.equal(x.last(0).t, x.now());
  p.set(7, 1);
  x.run(100);
  const n = x.log.sent.length;
  x.run(2000);
  assert.equal(x.log.sent.length - n, 4, "keepalives in 2 s");
  p.set(7, 0);
  x.run(16);
  const quiet = x.log.sent.length;
  x.run(3000);
  assert.equal(x.log.sent.length, quiet);                      // at rest: nothing
});

test("the lane button is down exactly as long as it is held, at throttle 0 too", () => {
  const x = table(), p = x.join(pad(0), 0);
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

test("a pad that goes stops its car at once; it comes back with a press, wherever the browser puts it", () => {
  const x = table(), a = x.join(pad(0), 0), b = x.join(pad(1), 1);
  a.set(7, 1); b.set(7, 1).set(0, 1);
  x.run(200);
  env.pads[0] = null;                                          // its battery
  x.run(16);
  assert.deepEqual([x.value(0), x.value(1)], [[0, false], [15, true]]);
  assert.deepEqual([x.log.lost, x.last(0).hold], [[0], false]);  // the car is anybody's meanwhile: the page may be in another room
  // the page's connection breaks and is back: its car is not held again by a pad that is not there, the other's is
  x.log.sent.length = 0;
  for (const p of x.hub.players) x.hub.renewed(p);
  assert.deepEqual(x.log.sent.map((m) => [m.slot, m.v, m.hold]), [[0, 0, false]]);
  env.focus = false;
  x.hub.renewed(x.hub.playerFor(1));
  assert.deepEqual([x.last(1).slot, x.last(1).v, x.last(1).hold], [1, 0, false]);   // nor by a window that is behind
  env.focus = true; b.set(7, 0).set(0, 0); x.run(50); b.set(7, 1).set(0, 1); x.run(50);
  env.pads[2] = pad(2);                                        // the same model, lying there: nothing by itself
  x.run(100);
  assert.deepEqual([x.log.pressed.length, x.log.lost, x.hub.playerFor(0).run.here], [2, [0], false]);  // said once
  env.pads[3] = Object.assign(a, { index: 3 });                // back in another place, the trigger still squeezed
  x.run(600);
  assert.deepEqual(x.log.pressed.at(-1), [SONY, 3]);           // a press: the one player missing is offered its car
  x.hub.give(SONY, 3, 0, 0);
  x.run(600);
  assert.equal(x.last(0).v, 0);
  assert.equal(x.hub.twin(a), 1);                              // still "pad 1"
  a.set(7, 0); x.run(50); a.set(7, 1); x.run(50);
  assert.equal(x.last(0).v, 15);
  assert.deepEqual(x.hub.players.map((p) => [p.index, p.slot]).sort(), [[1, 1], [3, 0]]);
});

test("no focus, no throttle, and the car is anybody's until the window is in front again", () => {
  const x = table(), p = x.join(pad(0), 0);
  p.set(7, 1).set(0, 1);
  x.run(50);
  assert.deepEqual(x.value(0), [15, true]);
  env.focus = false;
  env.on.blur();
  assert.deepEqual([x.value(0), x.last(0).hold], [[0, false], false]);    // at once, not at the next frame
  assert.equal(x.log.unfocused, 1);
  const n = x.log.sent.length;
  x.run(5000);
  assert.equal(x.log.sent.length, n);                             // even when the browser keeps the last values of the pads
  env.focus = true;
  x.run(500);
  assert.equal(x.log.sent.length, n);                             // still squeezed: no surprise start
  p.set(7, 0).set(0, 0); x.run(50);
  assert.deepEqual([x.value(0), x.last(0).hold], [[0, false], true]);     // the hand seen empty: its car again
  p.set(7, 1); x.run(50);
  assert.equal(x.last(0).v, 15);
  env.focus = false;                                              // no blur event either: the next frame sees it
  x.run(16);
  assert.equal(x.last(0).v, 0);
  env.on.blur();
  x.press(pad(1));
  assert.equal(x.log.pressed.length, 1);                          // nobody joins from another window's game
  env.focus = true;
  p.set(7, 0); x.run(50);
  env.on.blur();                                                  // at rest: no car stopped, nothing to say, the hold is given up
  assert.deepEqual([x.log.unfocused, x.last(0).hold], [1, false]);
});

test("a page that froze does not start the car again by itself", () => {
  const x = table(), p = x.join(pad(0), 0);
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

test("the E-STOP: a hold of one second on any known pad, with or without a car or the focus", () => {
  const x = table(), p = pad(0), odd = pad(1, ODD);
  env.pads = [p, odd];
  p.set(9, 1);
  x.run(900);
  p.set(9, 0);
  x.run(50);
  assert.equal(x.log.stops, 0);                                   // a tap is not one: a press like another
  assert.deepEqual(x.log.pressed, [[SONY, 0]]);
  env.focus = false;
  p.set(9, 1);
  x.run(5000);
  assert.equal(x.log.stops, 1);                                   // once, until let go
  p.set(9, 0); x.run(50); p.set(9, 1); x.run(1100);
  assert.equal(x.log.stops, 2);
  odd.set(9, 1);
  x.run(1500);
  assert.equal(x.log.stops, 2);                                   // its button 9 may be anything: it chooses with a hold
  env.focus = true;
  p.set(9, 0); odd.set(9, 0);
  x.hub.setPaused(false);
  x.join(p, 0);
  p.set(7, 1);
  x.run(50);
  assert.equal(x.last(0).v, 15);
  x.hub.setPaused(true);
  assert.equal(x.last(0).v, 0);
  x.run(3000);
  const n = x.log.sent.length;
  p.set(7, 0); x.run(100); p.set(7, 1); x.run(100);                // let go and squeezed again during the STOP: nothing goes out
  assert.equal(x.log.sent.length, n);
  x.hub.setPaused(false);
  x.run(3000);
  assert.equal(x.last(0).v, 0);                                   // released, the trigger still squeezed
});

test("a choice on screen, moved with the pad: nothing drives meanwhile, the press that opened it does not count", () => {
  const x = table(), p = x.join(pad(0), 3), other = x.join(pad(1, XBOX), 1), said = [];
  other.set(7, 1);
  p.set(0, 1); x.run(50);
  assert.deepEqual(x.value(3), [0, true]);                         // cross is its lane button
  x.hub.choose(0, (k) => said.push(k));
  x.run(500);
  assert.deepEqual([said, x.value(3)], [[], [0, false]]);
  p.set(0, 0); x.run(50);
  const tap = (n) => { p.set(n, 1); x.run(100); p.set(n, 0); x.run(50); };
  for (const n of [15, 14, 12, 13, 7, 6, 4, 3, 1, 0]) tap(n);      // R2, L2, L1 and triangle do nothing here
  assert.deepEqual(said.splice(0), ["right", "left", "up", "down", "back", "ok"]);
  const push = (px, py, ms = 400) => { p.axes[0] = px; p.axes[1] = py; x.run(ms); };
  push(0.5, 0); push(1, 0); push(0.5, 0); push(0.9, 0); push(0, 0); push(-0.7, 0.2); push(0, 0); push(0.1, 1); push(0, 0);
  assert.deepEqual(said.splice(0), ["right", "left", "down"]);     // once per push, back to the middle in between
  assert.ok(x.log.sent.filter((m) => m.slot === 3).every((m) => !m.v) && x.last(1).v === 15);  // the other goes on driving
  tap(0);                                                          // cross chose; it is not a lane change, nor another press
  x.hub.choose(null);
  p.set(0, 1); x.run(300);
  assert.deepEqual(x.value(3), [0, false]);
  p.set(0, 0); x.run(50); p.set(0, 1); x.run(50);
  assert.deepEqual(x.value(3), [0, true]);
  assert.equal(x.log.pressed.length, 2);
  x.hub.choose(0, (k) => said.push(k));
  env.pads[0] = null; x.run(50);
  assert.equal(said.at(-1), "gone");
});

test("a Nintendo pad: A, on the right, says yes, and the stick is the throttle, its triggers being on or off", () => {
  const PRO = "Pro Controller (STANDARD GAMEPAD Vendor: 057e Product: 2009)";
  const x = table(), p = x.press(pad(0, PRO)), said = [];
  assert.deepEqual([buttonLabel(1, p), buttonLabel(0, p), gasLabel(x.hub.setup(PRO, p).gas, p)], ["A", "B", "L \u2191"]);
  x.hub.choose(0, (k) => said.push(k));
  x.run(50);
  for (const n of [1, 0]) { p.set(n, 1); x.run(50); p.set(n, 0); x.run(50); }
  assert.deepEqual(said, ["ok", "back"]);
  x.hub.choose(null);
  x.join(p, 0);
  p.axes[1] = -0.6; x.run(50);
  assert.equal(x.last(0).v, 8);
  p.axes[1] = 0.9; p.set(7, 1); x.run(50);                         // pulled back, or a trigger: nothing
  assert.equal(x.last(0).v, 0);
});

test("the choice on a pad nobody knows: a tap for the next, a hold of a second to choose", () => {
  const x = table(), p = x.press(pad(0, ODD), 5), said = [];
  assert.deepEqual(x.log.pressed, [[ODD, 0]]);
  x.hub.choose(0, (k) => said.push(k));
  x.run(50);
  for (const n of [5, 2]) { p.set(n, 1); x.run(200); p.set(n, 0); x.run(50); }
  assert.deepEqual(said, ["next", "next"]);
  p.set(1, 1); x.run(900);
  assert.equal(said.length, 2);
  x.run(3000);
  p.set(1, 0); x.run(100);
  assert.deepEqual(said, ["next", "next", "ok"]);                  // once, and its release is no tap
});

test("any trigger, button or stick direction becomes the throttle, shown by squeezing it and letting go", () => {
  const show = (move, want) => {
    const x = table(), p = x.join(pad(0), 2);
    let got;
    p.set(7, 1); x.run(50);
    x.hub.show(SONY, 0, "gas", (g) => { got = g; });
    x.run(100);
    assert.equal(x.last(2).v, 0);                                  // its car stands while the control is shown
    p.set(7, 0); x.run(400);
    assert.equal(got, undefined);                                  // squeezed since before: that shows nothing
    move(p, 1); x.run(3000);
    assert.equal(got, undefined);                                  // kept there: not let go
    assert.ok(x.hub.learn.moved);
    move(p, 0); x.run(400);
    assert.deepEqual(got, want);
    x.hub.change(SONY, { gas: got });
    x.run(50);
    move(p, 1); x.run(50);
    assert.equal(x.last(2).v, 15);
    move(p, 0); x.run(50);
    assert.equal(x.last(2).v, 0);
    return x;
  };
  show((p, v) => p.set(6, v), { button: 6 });
  show((p, v) => { p.axes[1] = 0 - v; }, { axis: 1, rest: 0, full: -1 });
  show((p, v) => { p.axes[2] = v; }, { axis: 2, rest: 0, full: 1 });
  const x = show((p, v) => p.set(0, v), { button: 0 });            // cross: no longer the lane button
  assert.deepEqual(x.hub.setup(SONY).lane, [2]);
  assert.deepEqual([[0, -1], [1, -1], [2, 1]].map(([axis, full]) => gasLabel({ axis, rest: 0, full }, pad(0))), ["L \u2190", "L \u2191", "R \u2192"]);
  assert.deepEqual([gasLabel({ button: 7 }, pad(0)), buttonLabel(0, pad(0, XBOX)), buttonLabel(4, pad(0, ODD))], ["R2", "A", "#5"]);
});

test("another button for the lane or the E-STOP: not one that already does something, none after ten seconds", () => {
  const x = table(), p = x.join(pad(0), 0), got = [];
  p.set(4, 1); x.run(50);
  x.hub.show(SONY, 0, "lane", (n) => got.push(n));
  x.run(500);
  assert.deepEqual(got, []);                                       // held since before
  p.set(4, 0); x.run(50);
  for (const n of [7, 9]) { p.set(n, 1); x.run(100); p.set(n, 0); x.run(100); }
  assert.deepEqual(got, []);
  p.set(4, 1); x.run(50);
  assert.deepEqual(got, [4]);
  assert.deepEqual(x.value(0), [0, false]);
  x.hub.show(SONY, 0, "estop", (n) => got.push(n));
  x.run(11000);
  assert.deepEqual(got, [4, null]);
  x.hub.show(SONY, 0, "gas", (g) => got.push(g), true);
  x.run(60000);
  assert.ok(x.hub.learn);                                          // the hello sheet waits
  x.hub.show(SONY, 0, "lane", () => {});
  assert.deepEqual(got, [4, null, null]);                          // one at a time: the row before is as it was
});

test("a pad the browser does not know: nothing is taken for its rest that is not", () => {
  const learn = (axis, rest, end, digital = null) => {
    const x = table(), p = x.join(pad(0, ODD), 0), r = x.hub.players[0].run;
    let got;
    p.set(4, 1); x.run(50); p.set(4, 0); x.run(50);
    assert.ok(!r.live && !r.lane && !x.log.sent.some((m) => m.v || m.lane));   // no control is known yet
    x.hub.show(ODD, 0, "gas", (g) => { got = g; }, true);
    x.run(3000);
    assert.ok(!got && !r.live);                                   // reads 0 until it is first touched
    p.axes[axis] = rest + (end - rest) * 0.05;
    x.run(200);
    if (digital != null) p.set(digital, 1);
    for (const v of [end, 0.4 * end, end]) {                      // kept squeezed, or half way: that is not its rest
      p.axes[axis] = v;
      x.run(4000);
      assert.ok(!got && !r.live);
    }
    if (digital != null) p.set(digital, 0);                       // the same trigger as an on/off button: the axis is it
    x.run(100);
    p.axes[axis] = rest;
    x.run(1700);
    assert.equal(got?.axis, axis);
    x.hub.change(ODD, { gas: got, lane: [2] });
    const at = (v) => { p.axes[axis] = v; x.run(120); return [r.live, x.last(0)?.v ?? 0]; };
    assert.deepEqual([at(rest), at((rest + end) / 2)[0] > 5, at(end), at(rest)], [[0, 0], true, [15, 15], [0, 0]]);
    p.set(2, 1); x.run(20); assert.ok(x.last(0).lane); p.set(2, 0); x.run(20);
    return x;
  };
  learn(4, -1, 1);                                                // a trigger
  learn(1, 0, -1);                                                // a stick, pushed up
  learn(3, 0, 1, 6);
  learn(5, -0.96, 1, 7);
  // held up or on the floor, it is not at rest
  for (const [axis, v0, v] of [[1, 0, -1], [2, 1, -1]]) {
    const x = table(), p = x.join(pad(0, ODD), 0);
    let got;
    p.axes[axis] = v0;
    x.hub.show(ODD, 0, "gas", (g) => { got = g; }, true);
    x.run(200);
    p.axes[axis] = v;
    x.run(20000);
    assert.equal(got, undefined, `axis ${axis}`);
  }
  // the button that chose the car, still down as its throttle is asked for, is not it
  const y = table(), q = y.join(pad(0, ODD), 0);
  let shown;
  q.set(3, 1); y.run(50);
  y.hub.show(ODD, 0, "gas", (g) => { shown = g; }, true);
  y.run(500);
  q.set(3, 0); y.run(500);
  assert.equal(shown, undefined);
  q.set(3, 1); y.run(200); q.set(3, 0); y.run(400);
  assert.deepEqual(shown, { button: 3 });                         // pressed for it: yes
  // a direction pad told as an axis rests out of range: it is no throttle, and hides none
  const x = table(), p = x.join(pad(0, ODD), 0);
  let got;
  p.axes.push(0, 0, 0, 3.28571);
  x.hub.show(ODD, 0, "gas", (g) => { got = g; }, true);
  x.run(50);
  p.axes[9] = -1; x.run(100); p.axes[9] = 3.28571; x.run(3000);
  assert.equal(got, undefined);
  p.set(5, 1); x.run(100); p.set(5, 0); x.run(400);
  assert.deepEqual(got, { button: 5 });
});

test("two keyboards, keys that get stuck nowhere", () => {
  const x = table();
  x.hub.give("keys0", null, 0, 0);
  x.hub.give("keys1", null, 1, 0);
  x.run(50);
  x.key("keydown", "KeyD");
  x.run(700);
  assert.deepEqual([x.value(0), x.value(1)], [[0, false], [15, false]]);
  x.key("keydown", "KeyS");
  x.run(16);
  assert.ok(x.last(1).lane);
  x.key("keyup", "KeyS");
  x.key("keyup", "KeyD", { target: { closest: () => ({}) } });    // let go while in a text field
  x.run(700);
  assert.deepEqual(x.value(1), [0, false]);
  x.key("keydown", "KeyD", { target: { closest: () => ({}) } });  // typed there: not driving
  x.run(200);
  assert.equal(x.last(1).v, 0);
  x.key("keydown", "ArrowUp");
  x.run(700);
  assert.equal(x.last(0).v, 15);
  x.key("keydown", "MetaLeft", { key: "Meta", metaKey: true });
  x.key("keyup", "MetaLeft", { key: "Meta" });                    // macOS: no keyup for the arrow
  x.run(700);
  assert.equal(x.last(0).v, 0);
  x.key("keydown", "ArrowUp"); x.run(700);
  env.on.contextmenu();                                           // the menu gets the keys' release
  x.run(700);
  assert.equal(x.last(0).v, 0);
  x.key("keydown", "ArrowUp"); x.run(700);
  env.on.blur();
  x.key("keydown", "ArrowUp", { repeat: true });                  // still held when the window comes back
  x.run(700);
  assert.equal(x.last(0).v, 0);
  assert.ok(x.hub.usesKey("ArrowRight") && !x.hub.usesKey("ArrowDown") && !x.hub.usesKey("Space"));
  let got = [];                                                   // another key for the lane: shown, not driven with
  const stopped = [], ev = { stopPropagation: () => stopped.push(1) };
  x.hub.show("keys0", null, "lane", (code) => got.push(code));
  x.key("keydown", "Space", ev);
  x.hub.show("keys0", null, "up", (code) => got.push(code));
  x.key("keydown", "Escape", ev);                                 // stays the E-STOP
  assert.deepEqual([got, stopped.length], [["Space", null], 1]);
});

test("one hand per car: the one that takes it stops the other; the car left is told", () => {
  const x = table(), a = x.join(pad(0), 0), b = x.join(pad(1), 1);
  a.set(7, 1); b.set(7, 1); x.run(100);
  assert.equal(x.hub.give(SONY, 1, 0, 0), 1);                     // pad b to car 1: it leaves car 2
  assert.deepEqual([x.value(0), x.value(1)], [[0, false], [0, false]]);
  assert.deepEqual(x.hub.players.map((p) => [p.index, p.slot]), [[1, 0]]);
  x.run(500);
  assert.deepEqual(x.value(0), [0, false]);                       // both still squeeze: nothing moves
  b.set(7, 0); x.run(50); b.set(7, 1); x.run(50);
  assert.equal(x.last(0).v, 15);
  x.hub.drop(x.hub.playerFor(0));
  assert.equal(x.last(0).v, 0);
  const n = x.log.sent.length;
  x.run(1000);
  assert.equal(x.log.sent.length, n);                             // it has no car any more
});

test("a press nobody could hear yet, the page still loading, is not lost", () => {
  const x = table(), p = pad(0), { press } = x.hub.sinks;
  x.hub.sinks.press = () => false;
  env.pads = [p];
  p.set(7, 1);
  x.run(500);
  x.hub.sinks.press = press;
  x.run(200);
  assert.deepEqual(x.log.pressed, [[SONY, 0]]);
});

test("a trigger that never quite rests is no press, one held half way is one", () => {
  const x = table(), p = pad(0);
  env.pads = [p];
  p.buttons[7] = { value: 0.02, pressed: true };                  // some browsers: pressed as soon as it is not 0
  x.run(500);
  assert.equal(x.log.pressed.length, 0);
  p.set(0, 1);
  x.run(150);
  assert.equal(x.log.pressed.length, 1);
  p.set(0, 0); x.run(100);
  for (const v of [0.6, 0.49, 0.52, 0.47, 0.55, 0.45, 0.6]) { p.set(7, v); x.run(150); }
  assert.equal(x.log.pressed.length, 2);
});

test("one pad that the browser lists twice drives one car", () => {
  const V360 = "Xbox 360 Controller (XInput STANDARD GAMEPAD)";
  // the same hand at two places, the second a picture or two later (its cable and Bluetooth, or Steam's virtual pad)
  const both = (x, a, b, n, v, lag = 32) => { a.set(n, v); x.run(lag); b.set(n, v); x.run(16); };
  const press = (x, a, b, n, lag) => { both(x, a, b, n, 1, lag); x.run(120); both(x, a, b, n, 0, lag); x.run(120); };
  for (const [id, first] of [[SONY, 0], [V360, 0], [SONY, 1], [V360, 1]]) {   // whichever of the two has the car
    const x = table(), [a, b] = first ? [pad(1), pad(0, id)] : [pad(0), pad(1, id)];
    x.join(a, 0);
    env.pads[b.index] = b;                                         // the cable is plugged in
    x.run(300);
    const n = x.log.pressed.length;
    for (let i = 0; i < 3; i++) { press(x, a, b, 7); press(x, a, b, 0); press(x, b, a, 0); }
    a.set(7, 0.6); b.set(7, 0.6); x.run(300);
    for (const v of [0.502, 0.498, 0.505, 0.499]) { b.set(7, v); x.run(200); }   // half throttle: one of the two reads just under
    a.set(7, 0); b.set(7, 0); x.run(300);
    // one of the two reads just over, the other never; or comes far too late: twice in a row at most, they are still one
    for (let i = 0; i < 2; i++) { a.set(7, 0.48); b.set(7, 0.53); x.run(300); a.set(7, 0); b.set(7, 0); x.run(300); }
    press(x, a, b, 0);
    press(x, a, b, 0, 200); press(x, a, b, 7, 200);
    press(x, a, b, 0);
    a.set(7, 0.6); b.set(7, 0.6); x.run(300);
    assert.equal(x.log.pressed.length, n, `${id} ${first}`);        // no sheet, no car for the second
    assert.deepEqual([x.log.sent.every((m) => m.slot === 0), x.last(0).v > 0], [true, true]);
    assert.ok(x.hub.doubled(a) && !x.hub.doubled(b) && x.hub.twin(a) === 0);
    assert.deepEqual(x.hub.known().map((g) => g.index), [a.index]);
    // the first place goes (Bluetooth gives way to the cable): its car stops, the other place takes over with a press
    env.pads[a.index] = null; x.run(50);
    b.set(7, 0); x.run(100);
    assert.deepEqual([x.value(0), x.hub.doubled(b)], [[0, false], false]);
    x.press(b, 0);
    assert.deepEqual(x.log.pressed.at(-1), [id, b.index]);
  }
  // first use, none has a car: one of the two speaks, and what it had comes back without a question
  const x = table(), a = pad(0), b = pad(1);
  env.pads = [a, b];
  press(x, a, b, 3);
  press(x, b, a, 3);
  assert.deepEqual(x.log.pressed, [[SONY, 0], [SONY, 0]]);
  x.hub.give(SONY, 0, 4, 0);
  const z = table({ reload: true });
  let plan;
  z.hub.sinks.press = (input) => { plan = ask(z, input, race()); };
  press(z, a, b, 3);
  assert.deepEqual(plan, { back: 4 });
  // however short the tap and whatever the lag, one is heard: neither both nor none. With a car or without
  for (const hold of [20, 60, 100, 110, 120, 130, 250]) for (const lag of [0, 16, 32, 64, 96]) for (const swap of [false, true]) for (const car of [false, true]) {
    const w = table(), p = pad(0), q = pad(1), [m, n] = swap ? [q, p] : [p, q];
    env.pads = [p, q];
    if (car) { env.pads = [p]; w.join(p, 0); env.pads = [p, q]; w.log.pressed.length = 0; w.run(300); }
    for (let i = 0; i < 3; i++) {
      const at = [[0, m, 1], [lag, n, 1], [hold, m, 0], [hold + lag, n, 0]];
      for (let ms = 0; ms < 500; ms += 16) { for (const e of at) if (e[0] >= ms && e[0] < ms + 16) e[1].set(3, e[2]); w.run(16); }
    }
    assert.deepEqual(w.log.pressed, car ? [] : [[SONY, 0], [SONY, 0], [SONY, 0]], `tap ${hold} ms, lag ${lag} ms, ${swap ? "the copy first" : "the pad first"}${car ? ", with a car" : ""}`);
  }
  // taken for a second one all the same (its first press came late), it takes no second car with the lane change of the first
  const v = table(), first = v.join(pad(0), 0), copy = pad(1), said = [];
  env.pads[1] = copy;
  press(v, first, copy, 0, 200);
  assert.deepEqual(v.log.pressed.at(-1), [SONY, 1]);
  v.hub.choose(1, (k) => said.push(k)); v.run(100);
  press(v, first, copy, 0);
  assert.deepEqual([said, v.hub.doubled(first)], [["gone"], false]);
  v.hub.choose(null); v.run(50);
  const heard = v.log.pressed.length;
  press(v, first, copy, 0);
  assert.deepEqual([v.log.pressed.length, v.hub.doubled(first)], [heard, true]);   // twice in a row: known
  v.hub.choose(1, (k) => said.push(k)); v.run(100);
  first.set(7, 1); v.run(300); v.press(copy);                      // a real second hand, while the first one drives
  assert.deepEqual(said, ["gone", "ok"]);
  // a real second hand whose "yes" falls on the lane change of the first: heard, and it still counts as a pad
  const u = table(), one = u.join(pad(0), 0), two = u.press(pad(1)), yes = [];
  u.hub.choose(1, (k) => yes.push(k)); u.run(100);
  one.set(0, 1); u.run(48); two.set(0, 1); u.run(300); one.set(0, 0); u.run(300);
  assert.deepEqual([yes, u.hub.real().length, u.hub.twin(two)], [["ok"], 2, 2]);
  // two hands that happen to press together are two hands: the second is heard as it lets go apart from the first
  const y = table(), c = pad(0), d = pad(1);
  env.pads = [c, d];
  c.set(0, 1); y.run(16); d.set(0, 1); y.run(200); c.set(0, 0); y.run(300); d.set(0, 0); y.run(100);
  assert.deepEqual(y.log.pressed, [[SONY, 0], [SONY, 1]]);
  press(y, c, d, 3, 0);                                            // together to the end, once: its next press is heard
  assert.equal(y.log.pressed.length, 3);
  y.press(d);
  assert.deepEqual(y.log.pressed.at(-1), [SONY, 1]);
  y.log.pressed.length = 2;
  y.hub.give(SONY, 0, 0, 0); y.run(50);
  c.set(7, 0.7); y.run(500); y.press(d);                           // and while the other one drives
  assert.deepEqual(y.log.pressed.at(-1), [SONY, 1]);
  assert.equal(y.log.pressed.length, 3);
});

test("the on-screen slider is a hand like the others: cut, the car does not go on, whatever still holds the knob", () => {
  const cuts = {
    "window behind": [(x) => { env.focus = false; env.on.blur(); }, () => { env.focus = true; }],
    "window behind, no event": [() => { env.focus = false; }, () => { env.focus = true; }],
    "page hidden": [(x) => { document.hidden = true; env.hidden(); }, () => { document.hidden = false; }],
    "page frozen": [(x) => x.skip(4000), () => {}],
    "STOP": [(x) => x.hub.setPaused(true), (x) => x.hub.setPaused(false)],
    "the CU's link": [(x) => x.hub.letGo(), () => {}],
  };
  for (const [name, [cut, back]] of Object.entries(cuts)) {
    const x = table();
    x.hub.give(SCREEN, null, 3, 0);
    x.run(50);
    x.hub.slider.value = 9;
    x.run(2000);
    assert.deepEqual([x.value(3), x.log.sent.filter((m) => m.v).length], [[9, false], 4], name);  // said again: nobody holds a slider
    cut(x);
    x.run(16);
    assert.equal(x.last(3).v, 0, name);
    const n = x.log.sent.length;
    x.run(3000);
    if (/window|hidden|STOP/.test(name)) { x.hub.slider.value = 0; x.run(50); x.hub.slider.value = 9; x.run(500); } // moved meanwhile
    back(x);
    x.run(3000);
    assert.ok(x.log.sent.slice(n).every((m) => !m.v), name);        // the mouse still has it at 9: nothing
    x.hub.slider.value = 0; x.run(50);
    x.hub.slider.value = 4; x.hub.slider.lane = true; x.run(50);
    assert.deepEqual(x.value(3), [4, true], name);
  }
});

test("a pad that takes the slider's car finds it at 0, and the slider says nothing more", () => {
  const x = table(), p = x.press(pad(0));
  x.hub.give(SCREEN, null, 0, 0);
  x.run(50);
  x.hub.slider.value = 8;
  x.run(500);
  p.set(7, 1);                                                     // squeezed, and kept so
  x.run(100);
  x.hub.give(SONY, 0, 0, 0);
  assert.deepEqual(x.value(0), [0, false]);                        // at once, not when the server gives up on the slider
  x.run(3000);
  assert.deepEqual(x.value(0), [0, false]);
  assert.deepEqual(x.hub.players.map((q) => q.input), [SONY]);
  assert.deepEqual(x.hub.cars, [{ input: SONY, slot: 0 }]);        // a slider is not remembered
  p.set(7, 0); x.run(50); p.set(7, 1); x.run(50);
  assert.equal(x.last(0).v, 15);
});

test("the keys drive only where a car is on screen", () => {
  const x = table();
  x.hub.give("keys0", null, 1, 0);
  x.run(50);
  x.shown = false;                                                 // the Session page, History, Settings...
  x.run(50);
  const n = x.log.sent.length;
  let scrolled = true;
  for (let i = 0; i < 3; i++) { x.key("keydown", "ArrowUp", { preventDefault() { scrolled = false; } }); x.run(900); x.key("keyup", "ArrowUp"); x.run(100); }
  assert.ok(scrolled && x.log.elsewhere === 3);                    // the page scrolls, and says why the car does not go
  assert.ok(x.log.sent.slice(n).every((m) => !m.v));
  x.shown = true; x.run(50);
  x.key("keydown", "ArrowUp"); x.run(700);
  assert.equal(x.last(1).v, 15);
  x.shown = false; x.run(16);                                      // another page, the key still down
  assert.equal(x.last(1).v, 0);
  x.run(500);
  x.shown = true; x.run(1000);
  assert.equal(x.last(1).v, 0);                                    // and back: let go first
  x.key("keyup", "ArrowUp"); x.run(50); x.key("keydown", "ArrowUp"); x.run(700);
  assert.equal(x.last(1).v, 15);
  // typed on a slider or a range, they move it
  x.key("keyup", "ArrowUp"); x.run(50);
  x.key("keydown", "ArrowUp", { target: { closest: (what) => /role=slider/.test(what) || null } }); x.run(300);
  assert.equal(x.last(1).v, 0);
});

test("a key let go stops the car at once; with two keys it stays", () => {
  const x = table();
  x.hub.give("keys0", null, 0, 0); x.run(50);
  x.key("keydown", "ArrowUp"); x.run(320);
  assert.ok(x.last(0).v > 5 && x.last(0).v < 10);                  // it comes up in 0.6 s
  x.run(400);
  x.key("keyup", "ArrowUp"); x.run(16);
  assert.deepEqual([x.last(0).v, x.last(0).t], [0, x.now()]);
  x.hub.change("keys0", { mode: "updown" });
  x.key("keydown", "ArrowUp"); x.run(320); x.key("keyup", "ArrowUp");
  const v = x.last(0).v;
  x.run(1000);
  assert.equal(x.last(0).v, v);
  x.key("keydown", "ArrowDown"); x.run(700);
  assert.equal(x.last(0).v, 0);
});

test("a pad heard all the time, moving or not, that falls silent is gone; one that only tells what moves is not", () => {
  const tick = (x, p, ms, on = true) => { for (let i = 0; i < ms; i += 16) { if (on) p.timestamp = x.now() + 16; x.run(16); } };
  const x = table(), p = x.join(pad(0), 0);
  p.timestamp = x.now();
  tick(x, p, 2000);                                                // its reports go on while nothing moves
  p.set(7, 1); tick(x, p, 1500);
  assert.equal(x.last(0).v, 15);
  tick(x, p, 1100, false);                                         // out of reach, its last values still there
  assert.deepEqual([x.value(0), x.log.lost], [[0, false], [0]]);
  tick(x, p, 500);                                                 // heard again, still squeezed: it says so with a press
  assert.equal(x.last(0).v, 0);
  p.set(7, 0); tick(x, p, 200);
  const n = x.log.pressed.length;
  p.set(7, 1); tick(x, p, 200);
  assert.equal(x.log.pressed.length, n + 1);
  // on the table, nothing held, it may be silent as long as it likes
  const z = table(), idle = z.join(pad(0), 0);
  tick(z, idle, 100); idle.set(0, 1); tick(z, idle, 100); idle.set(0, 0);
  tick(z, idle, 2000); assert.ok(z.hub.pads.get(0).beat); tick(z, idle, 5000, false);
  assert.deepEqual([z.log.lost, z.hub.playerFor(0).run.here], [[], true]);
  // held still for ten seconds by a child, a pad that tells only what changes
  const y = table(), q = y.join(pad(0), 0);
  q.timestamp = y.now(); y.run(3000);
  for (const v of [0.3, 0.6, 1]) { q.set(7, v); q.timestamp = y.now(); y.run(50); }
  y.run(10000);
  assert.deepEqual([y.last(0).v, y.log.lost], [15, []]);
});

test("a slow network: no car goes on long after its trigger, and it is said", async () => {
  const x = table(), p = x.join(pad(0), 0);
  x.lag = 20;
  p.set(7, 1);
  await x.live(500);
  assert.deepEqual([x.last(0).v, x.hub.late], [15, false]);
  x.lag = 2000;                                                    // a second each way
  await x.live(1200);
  assert.deepEqual([x.last(0).v, x.hub.late], [0, true]);          // the last answer is half a second late
  await x.live(4000);
  assert.ok(x.hub.late && x.log.sent.filter((m) => m.v).at(-1).t < x.now() - 4000);
  env.focus = false; env.on.blur();
  const n = x.log.sent.length;
  await x.live(2000);
  assert.deepEqual([x.log.sent.length, x.last(0).hold], [n, false]);  // behind another window it asks nothing: the car is that one's
  env.focus = true;
  x.lag = 60;
  await x.live(3000);
  assert.deepEqual([x.hub.late, x.last(0).v], [false, 0]);         // it answers again, the trigger still squeezed
  p.set(7, 0); await x.live(50); p.set(7, 1); await x.live(50);
  assert.equal(x.last(0).v, 15);
  x.lag = 300;                                                     // slow, but bearable
  await x.live(3000);
  assert.deepEqual([x.hub.late, x.last(0).v], [false, 15]);
});

test("a sheet that waits for a pad: one that has another car, at rest, is one like the others; one that drives is not", () => {
  const x = table(), rest = x.join(pad(0), 0), busy = x.join(pad(1), 1);
  rest.set(7, 1); busy.set(7, 0.8); x.run(1000);
  rest.set(7, 0); x.run(300);                                      // it stops to tap the other car
  const n = x.log.pressed.length;
  x.hub.expect(true);
  x.run(1500);
  rest.set(7, 1); x.run(150);
  assert.deepEqual(x.log.pressed.slice(n), [[SONY, 0]]);           // squeezed as the sheet says
  assert.equal(x.last(0).v, 0);                                    // and its car stands
  rest.set(7, 0);
  busy.set(0, 1); x.run(300); busy.set(0, 0); busy.set(7, 0); x.run(100); busy.set(7, 1); x.run(100);
  assert.deepEqual([x.log.pressed.length, x.last(1).v], [n + 1, 15]);   // the one who races changes lane, not car
  assert.equal(x.hub.give(SONY, 0, 4, 0), 0);                      // it leaves its car for the one of the sheet
  x.hub.expect(false); x.run(50);
  rest.set(7, 1); x.run(50);
  assert.equal(x.last(4).v, 15);
});

// ------------------------------------------------------------ what a pad without a car leads to

// six cars on their Carrera controllers, the page being "me"; `who` and `by` change some
function race({ who = {}, by = {}, off = [], session = "idle", ...link } = {}) {
  const words = Array.from({ length: 6 }, (_, s) => who[s] ?? "carrera"), driver = { hand: "manual", computer: "profile", program: "api", nobody: "manual" };
  return { session: { state: session }, who: words, advanced_unavailable: link.bots_supported === false ? "old" : null,
    link: { state: "connected", transport: "ble", bots_supported: true, ...link },
    bots: words.map((w, slot) => ({ slot, driver: driver[w] ?? null, manual_by: w === "hand" ? by[slot] ?? "me" : null })),
    cars: words.map((_, slot) => ({ slot, enabled: !off.includes(slot) })) };
}
const ask = (x, input, state) => decide(input, { state, me: "me", players: x.hub.players, cars: x.hub.cars, pads: x.hub.real() });

test("what each car is for a hand that wants one", () => {
  const state = race({ who: { 1: "hand", 2: "hand", 3: "computer", 4: "nobody", 5: "program" }, by: { 2: "ui-7" } });
  const at = (s, more = {}, player = {}) => place(s, { state: { ...state, ...more }, me: "me", players: [{ slot: 1, input: SONY, run: { here: true }, ...player }] });
  assert.deepEqual([0, 1, 2, 3, 4, 5].map((s) => at(s)), [["carrera", true], ["pad", true], ["other", false], ["computer", true], ["free", true], ["program", true]]);
  const session = { session: { state: "running" } };
  assert.deepEqual([0, 1, 2, 3, 4, 5].map((s) => at(s, session)), [["locked", false], ["pad", false], ["other", false], ["computer", true], ["free", true], ["program", true]]);
  // its pad is gone: its car may go on with another, in a race too. The slider's is the page's own
  for (const more of [{}, session]) assert.deepEqual([at(1, more, { run: { here: false } }), at(1, more, { input: SCREEN })], [["lost", true], ["free", true]]);
  const off = race({ off: [0] });
  assert.deepEqual([place(0, { state: off, players: [] }), place(0, { state: { ...off, ...session }, players: [] })], [["off", true], ["off", false]]);
});

test("a new pad is asked, a known one finds its car again, after a reload or a restart of RaceLab too", () => {
  const x = table(), p = x.press(pad(0));
  assert.deepEqual(ask(x, SONY, race({ who: { 0: "computer", 1: "hand" }, by: { 1: "ui-7" } })), { ask: 2, why: null });
  x.hub.give(SONY, 0, 3, 0);
  x.hub.change(SONY, { deadzone: 0.2 });
  const y = table({ reload: true });                              // the page is loaded again
  assert.deepEqual([y.hub.players, y.hub.setup(SONY).deadzone], [[], 0.2]);
  y.press(p);
  assert.deepEqual(ask(y, SONY, race()), { back: 3 });
  assert.deepEqual(ask(y, SONY, race({ who: { 3: "nobody" }, session: "running" })), { back: 3 });
  // somebody has it: asked, never taken
  assert.deepEqual(ask(y, SONY, race({ who: { 3: "computer" } })), { ask: 3, why: "busy", slot: 3 });
  assert.deepEqual(ask(y, SONY, race({ who: { 3: "hand" }, by: { 3: "ui-7" } })), { ask: 0, why: "busy", slot: 3 });
  assert.deepEqual(ask(y, SONY, race({ off: [3] })), { ask: 3, why: "busy", slot: 3 });
  // a session runs: not from its Carrera controller
  assert.deepEqual(ask(y, SONY, race({ session: "running" })), { wait: "session" });
  assert.deepEqual(ask(y, XBOX, race({ session: "running" })), { wait: "full" });
  assert.deepEqual(ask(y, XBOX, race({ who: { 4: "computer" }, session: "running" })), { ask: 4, why: null });
  const z = table();
  z.join(pad(1), 0);
  assert.deepEqual(ask(z, XBOX, race({ who: { 0: "hand", 4: "computer" }, session: "running" })), { ask: 4, why: null });  // another pad's car comes last
  assert.deepEqual(ask(z, XBOX, race({ who: { 0: "hand" } })), { ask: 1, why: null });
  assert.deepEqual(ask(z, XBOX, race({ who: { 0: "hand" }, session: "running" })), { wait: "full" });  // nobody loses a car in a race
  env.pads = []; z.run(50);                                       // that pad's battery is dead: its car may go on, offered after the computer's
  assert.deepEqual(ask(z, XBOX, race({ who: { 0: "nobody", 4: "computer" }, session: "running" })), { ask: 4, why: null });
  assert.deepEqual(ask(z, XBOX, race({ who: { 0: "nobody" }, session: "running" })), { ask: 0, why: null });
  // no track, or one too old
  assert.deepEqual(ask(y, SONY, race({ transport: "none", state: "idle" })), { wait: "no_cu" });
  assert.deepEqual(ask(y, SONY, race({ state: "lost" })), { wait: "link" });
  assert.deepEqual(ask(y, SONY, race({ bots_supported: false })), { wait: "cu_old" });
  // put down on purpose: it comes back only when asked
  y.hub.give(SONY, 0, 3, 0);
  y.hub.drop(y.hub.players[0]);
  assert.deepEqual(ask(y, SONY, race()), { ask: 3, why: null });
  assert.deepEqual(ask(table({ reload: true }), SONY, race()), { ask: 3, why: null });
  // it drove car 7 last, and this Control Unit has none
  const seven = table();
  seven.join(pad(0), 6);
  const six = table({ reload: true });
  six.press(pad(0));
  assert.deepEqual(ask(six, SONY, race()), { ask: 0, why: null });
  // everything is driven from elsewhere
  const all = Object.fromEntries([0, 1, 2, 3, 4, 5].map((s) => [s, "hand"])), them = Object.fromEntries([0, 1, 2, 3, 4, 5].map((s) => [s, "ui-7"]));
  assert.deepEqual(ask(y, XBOX, race({ who: all, by: them })), { ask: null, why: null });
});

test("on the grid, a car on its Carrera controller is asked for, not given: from the start on the controller cannot have it back", () => {
  const x = table();
  x.join(pad(0), 3);
  const y = table({ reload: true });
  y.press(pad(0));
  assert.deepEqual(ask(y, SONY, race({ session: "grid" })), { ask: 3, why: null });
  assert.deepEqual(ask(y, SONY, race()), { back: 3 });
  assert.deepEqual(ask(y, SONY, race({ who: { 3: "nobody" }, session: "grid" })), { back: 3 });  // no controller to lose
});

test("two pads of one model: nobody guesses which is whose", () => {
  const x = table(), a = x.join(pad(0), 1), b = x.press(pad(1));
  assert.deepEqual([x.hub.twin(a), x.hub.twin(b), ask(x, SONY, race({ who: { 1: "hand" } }))], [1, 2, { ask: 0, why: null }]);  // the first one's car is not offered
  x.hub.give(SONY, 1, 4, 0);
  const both = race({ who: { 1: "hand", 4: "hand" } });
  env.pads[0] = null; x.run(50);                                  // one goes: the next press of that model is its
  assert.deepEqual(ask(x, SONY, both), { back: 1 });
  env.pads[1] = null; x.run(50);                                  // both gone: which is back?
  assert.deepEqual(ask(x, SONY, both), { ask: 1, why: "twin_again" });
  const y = table({ reload: true });
  env.pads = [a, b];
  y.press(b);
  assert.deepEqual(ask(y, SONY, race()), { ask: 1, why: "twin_again" });
  y.hub.give(SONY, 1, 4, 0);                                      // one has said it: the other can only be the other
  y.press(a);
  assert.deepEqual(ask(y, SONY, race({ who: { 4: "hand" } })), { back: 1 });
  y.hub.give(SONY, 0, 2, 0);                                      // both have a car: the former ones are forgotten
  assert.deepEqual(y.hub.cars, [{ input: SONY, slot: 4 }, { input: SONY, slot: 2 }]);
  // one car remembered, two pads of that model without one: still a guess
  const z = table();
  z.join(pad(0), 5);
  const w = table({ reload: true });
  env.pads = [a, b];
  w.press(a);
  assert.deepEqual(ask(w, SONY, race()), { ask: 5, why: "twin_again" });
});

test("a keyboard goes on only with a car its page left standing: the arrows also scroll", () => {
  const x = table();
  x.hub.give("keys0", null, 2, 0);
  const y = table({ reload: true });
  y.key("keydown", "ArrowUp");
  assert.deepEqual(y.log.pressed, [["keys0", null]]);
  assert.deepEqual(ask(y, "keys0", race({ who: { 2: "nobody" } })), { back: 2 });
  // nor from this page's slider, moved with these very keys
  for (const state of [race(), race({ who: { 2: "computer" } }), race({ who: { 2: "hand" }, by: { 2: "ui-7" } }), race({ who: { 2: "hand" } })]) assert.equal(ask(y, "keys0", state), null);
  y.key("keydown", "KeyD");
  assert.equal(y.log.pressed.length, 1);                          // never played with
});

test("the controls changed on the page before this one are kept, and which car is asked again", () => {
  const was = (more) => JSON.stringify([{ enabled: true, slot: 1, type: "gamepad", up: "ArrowUp", down: "ArrowDown", lane: "Space", gas: "b7", rest: 0, full: 1,
    laneButton: 0, estopButton: 9, pad: SONY, padIndex: 0, key_mode: "hold", deadzone: 0.08, curve: 1, ramp_ms: 600, ...more }, { type: "keyboard", up: "KeyW", lane: "Space", ramp_ms: 900 }]);
  const setup = (more, id = SONY, mapping) => { env.store = { "racelab.controllers": was(more) }; const x = table({ reload: true }); return [x, x.hub.setup(id, pad(0, id, mapping))]; };
  assert.deepEqual(setup({ gas: "b0", laneButton: 2, curve: 1.6 })[1], { deadzone: 0.08, curve: 1.6, gas: { button: 0 }, lane: [2], estop: 9 });
  assert.deepEqual(setup({ pad: ODD, gas: "a5", rest: -1, full: 1 }, ODD)[1], { deadzone: 0.08, curve: 1, gas: { axis: 5, rest: -1, full: 1 }, lane: [0], estop: null });
  const [x, plain] = setup({});
  assert.deepEqual(plain, { deadzone: 0.08, curve: 1, gas: { button: 7 }, lane: [0, 2], estop: 9 });  // nothing was changed: as for a new pad
  assert.deepEqual([x.hub.setup("keys1").up, x.hub.setup("keys1").lane, x.hub.setup("keys1").ramp, x.hub.cars], ["KeyW", "KeyS", 900, []]);
  for (const bad of [{ gas: "a5", rest: 1, full: 1 }, { gas: null }, { gas: "x9" }, { pad: "", gas: "b1" }, { pad: 3 }]) assert.deepEqual(setup(bad)[1].gas, { button: 7 }, JSON.stringify(bad));
  x.hub.change(SONY, { deadzone: 0.2 });  // from now on the new record is the one that counts
  assert.ok(env.store["racelab.controllers"] && env.store["racelab.pads"]);
  for (const bad of ["null", "3", "[null,7]", '[{"type":"gamepad"}]', "{"]) { env.store = { "racelab.controllers": bad }; assert.deepEqual(table({ reload: true }).hub.setups, {}, bad); }
});

test("a broken storage is an empty table", () => {
  for (const bad of ["null", "3", "{", '{"cars":{},"setups":3}', '{"cars":[null,{"input":3},{"input":"x","slot":"1"}]}']) {
    env.store = { "racelab.pads": bad };
    const x = table({ reload: true });
    assert.deepEqual([x.hub.cars, x.hub.players, x.hub.setup(SONY).estop], [[], [], 9]);
  }
});

test("names short enough for a card", () => {
  const names = {
    [SONY]: "DualSense", [XBOX]: "Xbox", "Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 09cc)": "PlayStation",
    "54c-ce6-DualSense Wireless Controller": "DualSense", "DualSense Wireless Controller Extended Gamepad": "DualSense",
    "Pro Controller (STANDARD GAMEPAD Vendor: 057e Product: 2009)": "Switch", "Xbox 360 Controller (XInput STANDARD GAMEPAD)": "Xbox 360",
    "USB Gamepad (Vendor: 0810 Product: e501)": "USB Gamepad", "Unknown Gamepad (Vendor: 1234 Product: 0001)": "Unknown Gamepad", "": "?",
    [ODD]: "Generic USB Joystick", "Logitech Dual Action Rumblepad (Vendor: 046d)": "Logitech Dual Action",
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
