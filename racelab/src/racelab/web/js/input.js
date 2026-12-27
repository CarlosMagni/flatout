// The hands: console game pads, keyboards and the on-screen slider that drive cars (`bot.throttle`). A player = one input
// (a pad, one of two keyboard layouts, the slider) + the car the server gave it (driving.js asks for it). One hub runs for
// the whole app: it reads the hands, sends what the players hold, and tells when a pad without a car is pressed.
//
// - What a player holds goes out whole, throttle and lane button, on a change and again every KEEPALIVE_MS while
//   held: the server lets go of both 1.5 s after the last word of a page that froze.
// - Pad gone, window hidden or without the focus (Safari then repeats a pad's last values for ever), page frozen, link
//   lost, network too slow, E-STOP: throttle 0, lane button up. After any of these, and after joining, the hand must be
//   seen empty first.
// - Only the window in front reads the hands: the other lets go of its cars altogether, that one may take them.
// - The keys drive only where a car is on screen: anywhere else they scroll the page.
// - One pad may be listed twice (its cable and Bluetooth, Steam's or DS4Windows' virtual pad): only one of the two is heard.
// - A pad that chooses on screen (`menu`) or shows a control (`learn`) drives nothing meanwhile.
// - The E-STOP is a deliberate hold, read on every pad whose buttons are known: player or not, focus or not.
// - Two pads of one model have the same id; the browser's place (`index`) tells them apart only as long as both stay
//   connected and the page is not loaded again.
import { IDLE_STATES } from "./dom.js";
import { readJson, writeJson } from "./store.js";

const STORAGE_KEY = "racelab.pads";
const SEND_MIN_MS = 15;      // throttle: every picture. The first steps of a trigger move no car, the next ones must not wait for them
const KEEPALIVE_MS = 500;    // said again while held
const FROZEN_MS = 1500;      // no frame for this long: the server let go meanwhile (its MANUAL_DEADMAN_S)
const HOLD_MS = 1000;        // the E-STOP button held this long; on an unknown pad, the press that chooses
const STICK_FAR = 0.6;       // a stick moves the choice from here on, once,
const STICK_BACK = 0.3;      // and again after it came back
const LEARN_MOVE = 0.35;     // showing the throttle: a control moved this far...
const LEARN_STILL_MS = 1500; // ...then still this long where such a thing rests: let go
const LEARN_KNOWN_MS = 300;  // the same where the rest is known to be 0 (buttons; the sticks of a pad the browser knows)
const LEARN_MS = 10000;      // a control asked for in the car's sheet: as before if none came
const SAME_MS = 120;         // two pads that go down and up this close together are one in the hands
const TWICE = 2, ALONE = 3;  // together so many times in a row, they are known as one; the second is heard again after so many presses of its own
const SILENT_MS = 1000;      // a pad heard all the time, moving or not, that is not heard for this long: gone
const LATE_MS = 500;         // the server answers this late: a car would go on that long after its trigger is let go
const RESTED_MS = 1500;      // a car standing for this long is not being driven: its pad may be the one a sheet waits for

// the same letters on AZERTY, QWERTY and QWERTZ. `hold`: the key is the trigger; `updown`: one key up, one down, it stays
const KEYS = { mode: "hold", ramp: 600 };
export const KEYBOARDS = {
  keys0: { ...KEYS, up: "ArrowUp", down: "ArrowDown", lane: "ArrowRight" },
  keys1: { ...KEYS, up: "KeyD", down: "KeyX", lane: "KeyS" },
};
// Standard mapping: R2 is button 7, cross and square 0 and 2, Options 9. Of any other pad nothing is known: all to show,
// and no E-STOP before that (its button 9 may be anything).
const PAD = { deadzone: 0.08, curve: 1 };
const STANDARD = { ...PAD, gas: { button: 7 }, lane: [0, 2], estop: 9 };
const NINTENDO = { ...STANDARD, gas: { axis: 1, rest: 0, full: -1 } }; // its triggers are on or off: the left stick, up
const ODD = { ...PAD, gas: null, lane: null, estop: null };

// What the page kept before (two players, each a pad or a keyboard, until 2026-12-27): the controls that were changed stay changed.
// Which car each drives is asked again. The old record is left where it is: an older RaceLab still finds it.
function former() {
  const setups = {}, old = readJson("racelab.controllers", null);
  for (const [i, p] of Array.isArray(old) ? old.entries() : []) {
    if (!p || typeof p !== "object") continue;
    const own = {}, [, kind, n] = /^([ab])(\d+)$/.exec(p.gas) || [], feel = (key, was) => { if (Number.isFinite(p[key]) && p[key] !== was) own[key] = p[key]; };
    if (p.type === "gamepad") {
      const [rest, full] = [Number(p.rest) || 0, Number(p.full ?? 1)];
      if (typeof p.pad !== "string" || !p.pad || !kind || kind === "a" && !(Math.abs(full - rest) > 0.1)) continue; // "the first pad there is", or no gas shown
      if (p.gas !== "b7" || p.laneButton) {
        own.gas = kind === "b" ? { button: Number(n) } : { axis: Number(n), rest, full };
        own.lane = [Number(p.laneButton) || 0];
      }
      if (Number.isInteger(p.estopButton) && p.estopButton !== 9) own.estop = p.estopButton;
      feel("deadzone", PAD.deadzone); feel("curve", PAD.curve);
      if (Object.keys(own).length) setups[p.pad] = own;
    } else if (`keys${i}` in KEYBOARDS) {
      for (const [key, was] of [["up", "ArrowUp"], ["down", "ArrowDown"], ["lane", "Space"]]) if (typeof p[key] === "string" && p[key] !== was) own[key] = p[key];
      if (p.key_mode === "updown") own.mode = p.key_mode;
      if (Number.isFinite(p.ramp_ms) && p.ramp_ms !== KEYS.ramp) own.ramp = p.ramp_ms;
      if (Object.keys(own).length) setups[`keys${i}`] = own;
    }
  }
  return setups;
}

export const SCREEN = "screen"; // the slider of a car's sheet (views/car.js)
export const isKeys = (input) => input in KEYBOARDS;
export const isPad = (input) => input !== SCREEN && !isKeys(input);
export const padList = () => Array.from(navigator.getGamepads?.() || []).filter((g) => g && g.connected !== false);
export const attended = () => !document.hidden && document.hasFocus();
const isDown = (b) => b.value > 0.5; // a press on purpose: `pressed` may already be true of a trigger at rest

export function keyLabel(code) {
  const pretty = { ArrowUp: "\u2191", ArrowDown: "\u2193", ArrowLeft: "\u2190", ArrowRight: "\u2192", Space: "\u2423", Enter: "\u23ce", ShiftLeft: "\u21e7", ControlLeft: "Ctrl", AltLeft: "Alt", Backspace: "\u232b", Tab: "\u21b9" };
  return pretty[code] || String(code || "?").replace(/^Key/, "");
}

// what is written on the pad; one without the standard mapping has numbers only
const ARROWS = ["\u2191", "\u2193", "\u2190", "\u2192"];
const NAMES = {
  sony: ["\u2715", "\u25cb", "\u25a1", "\u25b3", "L1", "R1", "L2", "R2", "Create", "Options", "L3", "R3", ...ARROWS, "PS"],
  nintendo: ["B", "A", "Y", "X", "L", "R", "ZL", "ZR", "\u2212", "+", "LS", "RS", ...ARROWS, "Home"],
  xbox: ["A", "B", "X", "Y", "LB", "RB", "LT", "RT", "View", "Menu", "LS", "RS", ...ARROWS, "Xbox"],
};
const brand = (id) => (/\b0?54c\b|dualsense|dualshock|playstation/i.test(id) ? "sony" : /\b0?57e\b|nintendo|joy-?con/i.test(id) ? "nintendo" : "xbox");
// the buttons that say yes and back, where the hands expect them: A is on the right of a Nintendo pad
export const yesBack = (pad) => (brand(pad.id) === "nintendo" ? [1, 0] : [0, 1]);
export const buttonLabel = (n, pad) => (pad.mapping !== "" && NAMES[brand(pad.id)][n]) || `#${n + 1}`;
// `gas`: a trigger or a button, or a stick and its direction ("L \u2191")
export function gasLabel(gas, pad) {
  if (!gas) return "?";
  if (gas.button != null) return buttonLabel(gas.button, pad);
  const arrow = (gas.axis % 2 ? ["\u2191", "\u2193"] : ["\u2190", "\u2192"])[gas.full > gas.rest ? 1 : 0];
  return pad.mapping !== "" && gas.axis < 4 ? `${gas.axis < 2 ? "L" : "R"} ${arrow}` : `${gas.axis + 1} ${arrow}`;
}

// "DualSense Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 0ce6)" -> "DualSense"
export function padName(id) {
  const name = id.replace(/\s*\(.*$/, "").replace(/^[0-9a-f]{1,4}-[0-9a-f]{1,4}-/i, "").replace(/\s+/g, " ").trim();
  const short = name.replace(/\s*\b(wireless|extended|controller|gamepad)\b/gi, "").trim();
  const maker = [[/\b0?54c\b/i, "PlayStation"], [/\b0?45e\b/i, "Xbox"], [/\b0?57e\b/i, "Switch"]].find(([re]) => re.test(id));
  const best = short.length > 3 && !/^unknown/i.test(short) ? short : maker ? maker[1] : name || "?";
  return best.length > 20 ? best.slice(0, 21).replace(/\s*\S*$/, "") || best.slice(0, 20) : best;  // whole words
}

// how far the trigger, the stick or the pedal is pushed: 0 at rest, 1 at the end
function travel(pad, gas) {
  if (gas.button != null) return pad.buttons[gas.button]?.value ?? 0;
  return ((pad.axes[gas.axis] ?? gas.rest) - gas.rest) / (gas.full - gas.rest);
}

// 0..1 -> 0..15, with the dead zone and the curve
export function toThrottle(x, { deadzone, curve }) {
  if (!(x > deadzone)) return 0;
  return Math.round(Math.min(1, (x - deadzone) / (1 - deadzone)) ** curve * 15);
}

const TYPING = "textarea, select, [contenteditable], [role=slider], input[type=range], input:not([type]), input[type=text], input[type=search], input[type=number], input[type=email], input[type=password], input[type=url], input[type=tel]";

// Do two pads, as the hub knows them, go down and up together? null: too early to tell
function together(a, b, t) {
  if (Math.abs(a.at - b.at) >= SAME_MS) return false;
  if (a.down && b.down) return null;
  if (a.down || b.down) return t - Math.max(a.up, b.up) < SAME_MS ? null : false;
  return Math.abs(a.up - b.up) < SAME_MS;
}

export class PlayerHub {
  constructor() {
    // send(slot, value, lane, hold): hold false = the car is anybody's; -> a promise, kept when the server has answered |
    // press(input, pad): one without a car (false: not now) | lost(player) | unfocused(): the window went behind with a car
    // moving | shown(): a car is on screen | elsewhere(): a key that drives was pressed where none is | estop()
    this.sinks = null;
    this.players = [];        // { input, index: its pad's place, null once it is gone, slot, since, run }
    this.paused = false;      // E-STOP engaged
    this.keys = new Set();    // keys down
    // pad index -> { id, down: a button is, at, up: when it last went down and up, held: the E-STOP one has been (ms), ask: a
    // press to tell, n: order of its first one, echo: the index of the pad it seems to be, sure: how many presses said so,
    // alone: its presses since that were not that one's; mute, still, worst, beat: _heard }
    this.pads = new Map();
    this.count = 0;
    this.menu = null;         // choose()
    this.learn = null;        // show()
    this.slider = { value: 0, lane: false }; // what the on-screen one holds
    this.expecting = false;   // expect()
    this.waiting = new Set(); // the players who may answer it
    this.words = new Set();   // what the server has not answered yet: { at }
    this.late = false;        // it answers too late to drive
    this.shown = true;        // a car is on screen: the keys drive
    this.t = 0;
    this.load();
    this._frame = this._frame.bind(this);
    this._key = this._key.bind(this);
  }

  setSinks(sinks) { this.sinks = sinks; }

  start() {
    addEventListener("keydown", this._key, true); // first: a key asked for in the car's sheet is no shortcut
    addEventListener("keyup", this._key, true);
    addEventListener("contextmenu", () => this.keys.clear()); // while a menu is open, it gets the keys' release
    document.addEventListener("visibilitychange", () => { if (document.hidden) this.letGo(false); });
    addEventListener("blur", () => {
      if (this.players.some((p) => p.run.sent.v)) this.sinks.unfocused();
      this.letGo(false);
    });
    addEventListener("storage", (ev) => { if (ev.key === STORAGE_KEY) this.load(); }); // another window of the app
    requestAnimationFrame(this._frame);
  }

  // ------------------------------------------------------------ what this device remembers

  load() {
    const { cars, setups } = readJson(STORAGE_KEY, null) ?? { setups: former() };
    this.setups = setups && typeof setups === "object" ? setups : {}; // input -> what was changed of its defaults
    // the last car of each input; `ask`: its player left it, or it was taken away: a press does not take it back by itself
    this.cars = (Array.isArray(cars) ? cars : []).filter((c) => typeof c?.input === "string" && Number.isInteger(c.slot));
  }

  save() { writeJson(STORAGE_KEY, { cars: this.cars, setups: this.setups }); }

  setup(input, pad) {
    const own = KEYBOARDS[input] || (pad?.mapping === "" ? ODD : brand(input) === "nintendo" ? NINTENDO : STANDARD);
    return { ...own, ...this.setups[input] };
  }

  change(input, patch) {
    const next = { ...this.setups[input], ...patch }, button = patch.gas?.button;
    if (button != null) {  // one button, one thing
      const lane = (next.lane || STANDARD.lane).filter((n) => n !== button);
      if (next.lane || button < 4) next.lane = lane.length ? lane : STANDARD.lane.filter((n) => n !== button);
    }
    this.setups[input] = next;
    this.save();
  }

  // ------------------------------------------------------------ who plays, with what

  playerFor(slot) { return this.players.find((p) => p.slot === slot) || null; }
  playerOf(input, index) { return this.players.find((p) => p.input === input && p.index === index) || null; }
  padOf(p, pads = padList()) { return pads.find((g) => g.index === p.index && g.id === p.input) || null; }

  // the pads in the hands, each once; `known`: those that were pressed
  real() { return padList().filter((g) => this.pads.get(g.index)?.echo == null); }
  known() { return this.real().filter((g) => this.pads.get(g.index)?.n); }
  doubled(pad) { return !!pad && [...this.pads.values()].some((g) => g.echo === pad.index && g.sure >= TWICE); }

  // "pad 2": its place among those of the same model, in the order they were first pressed; 0 when it is the only one
  twin(pad) {
    const same = [...this.pads].filter(([, g]) => g.id === pad.id && g.n && g.echo == null).sort((a, b) => a[1].n - b[1].n);
    return same.length > 1 ? same.findIndex(([index]) => index === pad.index) + 1 : 0;
  }

  // The server gave car `slot` to this input (at its time `since`). -> the car it leaves for it, or null
  give(input, index, slot, since) {
    const had = this.playerOf(input, index), old = had?.slot, pad = this.pads.get(index);
    for (const p of [...this.players]) {
      if (p !== had && p.slot !== slot) continue;
      if (pad && p.input === input && p.index == null) pad.n = p.n;  // it was gone, and keeps its number
      this._part(p);
    }
    this.players.push({ input, index, slot, since, n: pad?.n,
      // here: its pad is there | live, lane: what it holds | released: seen empty since the last cut | moved: held something
      // last | sent: the car's word
      run: { here: true, live: 0, lane: false, released: false, raw: 0, moved: this.t, sent: { v: 0, lane: false, t: this.t } } });
    if (input === SCREEN) this.slider = { value: 0, lane: false };  // nothing of it to remember
    else {
      // the others of the same model that have no car yet keep theirs in memory
      const mine = this.players.filter((p) => p.input === input).map((p) => p.slot);
      const all = mine.length >= this.real().filter((g) => g.id === input).length;
      this.cars = [...this.cars.filter((c) => c.input !== input || (!all && !mine.includes(c.slot))), ...mine.map((s) => ({ input, slot: s }))];
      this.save();
    }
    return old != null && old !== slot ? old : null;
  }

  // It has no car any more. `ask`: on purpose, it must not take it again because something leans on a button.
  drop(p, ask = true) {
    this._part(p);
    for (const c of this.cars) if (ask && c.input === p.input && c.slot === p.slot) c.ask = true;
    this.save();
  }

  _part(p) {
    this._send(p, 0, false);
    this.players.splice(this.players.indexOf(p), 1);
  }

  // its hands are on something else: a choice on screen, a control to show, a sheet that waits for a pad
  busy(p) {
    if (!isPad(p.input)) return this.learn?.input === p.input;
    return this.waiting.has(p) || (p.index != null && (this.menu?.index === p.index || this.learn?.index === p.index));
  }

  // The sheet of a car waits for a pad. One that has another car may be the one, once it has let that car stand for a moment:
  // it then says so with a press. The lane change of one who is driving is no answer.
  expect(on) {
    this.expecting = on;
    this.waiting.clear();
  }

  usesKey(code) {
    return this.players.some((p) => {
      const s = isKeys(p.input) && this.setup(p.input);
      return s && (code === s.up || code === s.lane || (code === s.down && s.mode === "updown"));
    });
  }

  // Pad `index` moves a choice on screen: on("up" | "down" | "left" | "right" | "ok" | "back"), once everything is let go;
  // on("next") for a pad whose buttons nobody knows, a long press being "ok"; on("gone").
  choose(index, on) { this.menu = index == null ? null : { index, on, ready: false, last: null, held: 0 }; }

  // Shows a control: `gas`, any trigger, button or stick direction, squeezed and let go; `lane`, `estop`, a button; of a
  // keyboard, a key. done(value), or done(null) when none came (`patient`: waits as long as it takes).
  show(input, index, what, done, patient = false) {
    this.stopShow();
    this.learn = { input, index, what, done, ready: false, seen: [], moved: false, until: patient ? Infinity : this.t + LEARN_MS };
  }

  stopShow() { this._shown(null); }

  _shown(value) {
    const l = this.learn;
    this.learn = null;
    l?.done(value);
  }

  // ------------------------------------------------------------ cuts

  // The app's E-STOP, engaged or released (Escape, a pad, the STOP button).
  setPaused(on) {
    if (on === this.paused) return;
    this.paused = on;
    this.letGo();
  }

  // The server has the player's car under this page's new name: its pad gone or the window behind, nobody holds it all the same
  renewed(p) { if (!p.run.here || !attended()) this._tell(p, 0, false, false); }

  // `hold` false: the cars are the window's that is now in front, if it asks
  letGo(hold = true) {
    this.keys.clear();
    for (const p of this.players) {
      p.run.raw = 0;
      p.run.released = false;
      if (hold) this._send(p, 0, false);
      else this._tell(p, 0, false, false);
    }
  }

  // ------------------------------------------------------------ reading

  _key(ev) {
    if (ev.type === "keyup") {  // wherever the focus went meanwhile; after Cmd, macOS never tells of the other keys
      if (ev.key === "Meta") this.keys.clear();
      this.keys.delete(ev.code);
      return;
    }
    if (this.learn && isKeys(this.learn.input)) {
      if (ev.code === "Escape") return this.stopShow(); // stays the E-STOP
      ev.preventDefault();
      ev.stopPropagation();
      const set = this.setup(this.learn.input);
      if (["up", "down", "lane"].some((k) => k !== this.learn.what && set[k] === ev.code)) return; // it does something else
      return this._shown(ev.code);
    }
    if (ev.metaKey || ev.target?.closest?.(TYPING)) return;
    if (!this.shown) return void (!ev.repeat && this.usesKey(ev.code) && this.sinks.elsewhere());
    if (!this.usesKey(ev.code)) {
      const input = !ev.repeat && Object.keys(KEYBOARDS).find((k) => this.setup(k).up === ev.code && !this.playerOf(k, null));
      if (input && this.cars.some((c) => c.input === input)) this.sinks.press(input, null);
      return;
    }
    ev.preventDefault();
    if (!ev.repeat) this.keys.add(ev.code);  // held since before a cut: to press again
  }

  _frame(t) {
    requestAnimationFrame(this._frame);  // first: whatever breaks below, the next frame reads the hands again
    const dt = Math.min(100, this.t ? t - this.t : 16), frozen = this.t && t - this.t > FROZEN_MS;
    this.t = t;
    if (frozen) this.letGo();
    this.shown = this.sinks.shown();
    if (!this.shown) this.keys.clear();  // one still down when the page comes back: to press again
    this._lateness(t);
    if (this.expecting) for (const p of this.players) if (isPad(p.input) && t - p.run.moved > RESTED_MS) this.waiting.add(p);
    const pads = padList();
    this._watch(pads, dt);
    if (this.menu && attended()) this._choose(pads, dt);
    if (this.learn && !isKeys(this.learn.input)) this._learn(pads);
    else if (this.t > this.learn?.until) this.stopShow();
    const live = attended() && !this.paused && !this.late;
    for (const p of this.players) this._drive(p, pads, live, dt);
  }

  // every pad's buttons, player or not: the E-STOP, and the first press of one that has no car
  _watch(pads, dt) {
    const before = this.pads;
    this.pads = new Map();
    for (const pad of pads) {
      const old = before.get(pad.index), was = old?.id === pad.id ? old : { at: -Infinity, up: -Infinity }, { estop } = this.setup(pad.id, pad);
      let held = estop != null && pad.buttons[estop]?.pressed ? (was.held || 0) + dt : 0;
      if (held >= HOLD_MS) {
        held = -Infinity;  // let go of it before it fires again
        this.sinks.estop();
      }
      const down = pad.buttons.some((b) => b.value > (was.down ? 0.25 : 0.5)); // a trigger held half way does not flicker
      const now = { id: pad.id, held, down, n: was.n || 0, ...(pads.some((g) => g.index === was.echo) ? { echo: was.echo, sure: was.sure, alone: was.alone } : { echo: null, sure: 0, alone: 0 }), ...this._heard(pad, was, dt),
        at: down && !was.down ? this.t : was.at, up: !down && was.down ? this.t : was.up,
        ask: down && !was.down ? attended() && this.menu?.index !== pad.index && this.learn?.index !== pad.index && this._free(pad) : was.ask };
      this.pads.set(pad.index, now);
    }
    // A press is told once it is known which others came with it. Of two pads that go down and up together the one that has a
    // car speaks, or the first: the other is the same one in the hands. Two hands that happened to press together are told
    // apart as they let go.
    const told = [];
    for (const pad of pads) {
      const me = this.pads.get(pad.index);
      if (!me.ask) continue;
      const same = this._same(pad, pads.filter((o) => o.index < pad.index || !this.pads.get(o.index).ask));
      if (same) me.ask = false;
      else if (same === false && me.sure >= TWICE && ++me.alone < ALONE) me.ask = false; // one of the two came late, or just missed it
      else if (same === false) { me.echo = null; told.push(pad); }
    }
    for (const pad of told) {
      const me = this.pads.get(pad.index), free = this._free(pad);
      if (free) me.n ||= ++this.count;
      me.ask = free && this.sinks.press(pad.id, pad) === false; // nobody there to hear it yet (the page is loading): told again
    }
  }

  // Is this press that of one of the `others` too? true: the pad is known as its copy from now on | null: not known yet
  _same(pad, others) {
    const me = this.pads.get(pad.index);
    for (const o of others) {
      const it = this.pads.get(o.index), same = o === pad || it.echo === pad.index ? false : together(me, it, this.t); // (not the copy of its copy)
      if (same === false) continue;
      if (me.echo !== o.index) me.sure = 0;
      me.echo = o.index;
      if (same) Object.assign(me, { sure: me.sure + 1, alone: 0 });
      return same;
    }
    return this.t - me.at < SAME_MS ? null : false;
  }

  _free(pad) {
    const p = this.playerOf(pad.id, pad.index);
    return !p || this.waiting.has(p);
  }

  // Some pads are heard all the time, moving or not (`beat`): one of those that falls silent is out of reach or its battery is
  // dead, and the browser may go on giving its last values, a squeezed trigger, until the system notices. A pad that only
  // tells what changes says nothing of the kind: held still, it is silent too. In time spent here, not on the clock: a
  // page in the background reads nothing. Heard again after such a silence, it is never judged so again.
  _heard(pad, was, dt) {
    const sum = [...pad.axes, ...pad.buttons.map((b) => b.value)].reduce((a, v) => a * 1.7 + v, 0);
    const told = pad.timestamp !== was.stamp, moved = sum !== was.sum;
    const mute = told ? 0 : (was.mute || 0) + dt, still = moved ? 0 : (was.still || 0) + dt, worst = moved ? 0 : Math.max(was.worst || 0, mute);
    const beat = told && was.mute > SILENT_MS && was.beat ? false : was.beat ?? (still > SILENT_MS && worst < 100 ? true : undefined);
    return { sum, stamp: pad.timestamp, mute, still, worst, beat };
  }

  _silent(pad) {
    const g = this.pads.get(pad.index);
    return !!g?.beat && g.mute > SILENT_MS;
  }

  // The server answers every word. Late, a car would go on that long after its trigger is let go: nobody drives until it
  // answers in time again, asked twice a second (by the window in front: the other one holds no car).
  _lateness(t) {
    const [first] = this.words;
    if (!this.late && first && t - first.at > LATE_MS) {
      this.late = true;
      this.letGo();
    }
    const p = this.late && attended() && this.players.find((q) => q.run.here);
    if (!p) this.late = false;
    else if (t - p.run.sent.t >= KEEPALIVE_MS) this._tell(p, 0, false);
  }

  _choose(pads, dt) {
    const m = this.menu, pad = pads.find((g) => g.index === m.index);
    if (!pad) return m.on("gone");
    const any = pad.buttons.some(isDown), [x = 0, y = 0] = pad.axes, far = Math.max(Math.abs(x), Math.abs(y));
    const known = pad.mapping !== "", push = known && far > (m.push ? STICK_BACK : STICK_FAR);
    if (!m.ready) {  // the press that opened the choice, or made the one before
      m.ready = !any && !push;
      m.last = null;
      m.held = 0;
      return;
    }
    if (!known) {
      if (any && m.held < HOLD_MS && (m.held += dt) >= HOLD_MS) m.on("ok");
      else if (!any && m.held) {
        const short = m.held < HOLD_MS;
        m.held = 0;
        if (short) m.on("next");
      }
      return;
    }
    const down = (n) => pad.buttons[n] && isDown(pad.buttons[n]), [yes, back] = yesBack(pad);
    const stick = !push ? null : Math.abs(x) > Math.abs(y) ? (x < 0 ? "left" : "right") : y < 0 ? "up" : "down";
    const now = down(12) ? "up" : down(13) ? "down" : down(14) ? "left" : down(15) ? "right" : down(yes) ? "ok" : down(back) ? "back" : stick;
    const before = m.last;
    m.last = now;
    m.push = push;
    if (now === "ok" && before !== "ok") m.yes = true;
    else if (now && now !== before) m.on(now);
    if (!m.yes) return;
    // a "yes" is this hand's alone: the copy of a pad that drives must not take a second car with that one's lane change
    const drive = pads.filter((o) => o !== pad && this.playerOf(o.id, o.index)), same = drive.length ? this._same(pad, drive) : false;
    if (same === null) return;
    m.yes = false;
    if (!same && this.pads.get(pad.index).sure < TWICE) this.pads.get(pad.index).echo = null;  // it only looked like one
    m.on(same ? "gone" : "ok");
  }

  _drive(p, pads, live, dt) {
    const r = p.run, pad = isPad(p.input) ? this.padOf(p, pads) : null, set = this.setup(p.input, pad);
    r.live = 0;
    r.lane = false;
    if (isKeys(p.input)) {
      const up = this.keys.has(set.up), step = dt / Math.max(50, set.ramp);
      if (!this.shown) r.raw = 0;
      else if (set.mode === "updown") r.raw = Math.max(0, Math.min(1, r.raw + (up - this.keys.has(set.down)) * step));
      else r.raw = up ? Math.min(1, r.raw + step) : 0;  // it comes up little by little; let go, it is let go
      r.live = Math.round(r.raw * 15);
      r.lane = this.keys.has(set.lane);
    } else if (p.input === SCREEN) {
      r.live = this.slider.value;
      r.lane = this.slider.lane;
    } else {
      if (pad && set.gas) r.live = toThrottle(travel(pad, set.gas), set);
      if (pad) r.lane = !!set.lane?.some((n) => pad.buttons[n]?.pressed);
      const here = !!pad && !((r.live || r.lane) && this._silent(pad));
      if (r.here && !here) {
        p.index = null;  // whichever pad of this model is pressed next is not surely this one
        this._tell(p, 0, false, false);  // anybody may go on with its car: this page may be in another room
        this.sinks.lost(p);
      }
      if (!(r.here = here)) r.live = r.lane = 0;
    }
    if (r.live || r.lane) r.moved = this.t;
    if (!live || !r.here || this.busy(p) || (isKeys(p.input) && !this.shown)) r.released = false;
    else if (!r.released && !r.live && !r.lane) {
      r.released = true;
      this._tell(p, 0, false);  // said, though nothing changes: the server too waits for it after a cut
    }
    this._send(p, r.released ? r.live : 0, r.released && r.lane);
  }

  _learn(pads) {
    const l = this.learn, pad = pads.find((g) => g.index === l.index && g.id === l.input);
    if (!pad || this.t > l.until) return this.stopShow();
    if (l.what === "gas") return this._learnGas(l, pad);
    const set = this.setup(l.input, pad), n = pad.buttons.findIndex(isDown);
    l.ready ||= n < 0;
    // not one that does something else already
    if (l.ready && n >= 0 && n !== set.gas?.button && !(l.what === "estop" ? set.lane?.includes(n) : n === set.estop)) this._shown(n);
  }

  // Any control may be the throttle: the one that travels the most, once let go. Where an axis started says nothing (it
  // reads 0 until it is first touched, then rests at -1), and standing still is not being let go (a trigger kept squeezed,
  // a stick held up). Let go, a trigger is back near -1 after having gone well past its middle, a stick or anything with a
  // value of its own (R2, a button) back near 0. Mistaken, a car would drive by itself.
  _learnGas(l, pad) {
    const estop = pad.axes.length + (this.setup(l.input, pad).estop ?? NaN);
    let best = null;
    [...pad.axes, ...pad.buttons.map((b) => b.value)].forEach((v, i) => {
      if (i === estop || (i >= pad.axes.length && v > 0.1 && !l.seen[i])) return; // a button down since before: let go first
      const a = (l.seen[i] ??= { i, v, min: v, max: v, since: this.t });
      a.hat ||= Math.abs(v) > 1.05;  // a direction pad told as an axis: it rests out of range
      a.min = Math.min(a.min, v);
      a.max = Math.max(a.max, v);
      if (Math.abs(v - a.v) > 0.05) { a.v = v; a.since = this.t; }
      if (Math.abs(v) > 0.1) a.from ??= v;  // the side it left the middle for, or where it was when the browser first told
      a.far = a.hat ? 0 : Math.max(a.max - a.v, a.v - a.min);
      // a trigger often is an axis and an on/off button at once: the axis then
      if (!best || a.far > best.far + (i < pad.axes.length ? 0 : 0.3)) best = a;
    });
    l.moved = !!best && best.far >= LEARN_MOVE;
    if (!l.moved) return;
    const button = best.i - pad.axes.length, known = button >= 0 || pad.mapping !== "";
    // -1 is a trigger's rest. Not that of a stick held up (every axis of a pad the browser knows, the first two of the
    // others), nor of a pedal on the floor (it rests at +1, or left the middle downwards)
    const trigger = !known && best.i > 1 && (best.from < -0.7 || (best.from > 0 && best.from < 0.9));
    const atRest = Math.abs(best.v) < 0.1 || (trigger && best.v < -0.7 && best.max > LEARN_MOVE);
    if (!atRest || this.t - best.since < (known ? LEARN_KNOWN_MS : LEARN_STILL_MS)) return;
    this._shown(button >= 0 ? { button } : { axis: best.i, rest: best.v, full: best.max - best.v > best.v - best.min ? 1 : -1 });
  }

  _send(p, v, lane) {
    const s = p.run.sent, age = this.t - s.t;
    const due = v !== s.v ? !v || age >= SEND_MIN_MS : (v || lane) && age >= KEEPALIVE_MS;
    if (due || lane !== s.lane) this._tell(p, v, lane);
  }

  _tell(p, v, lane, hold = true) {
    p.run.sent = { v, lane, t: this.t };
    const word = { at: this.t }, heard = () => {
      this.words.delete(word);
      if (this.t - word.at < LATE_MS / 2) this.late = false;
    };
    const said = this.sinks.send(p.slot, v, lane, hold);
    if (said) this.words.add(word), said.then(heard, heard);
  }
}

// the app-wide hub: driving.js wires the sinks, the views read it directly
export const hub = new PlayerHub();

// ------------------------------------------------------------ a pad without a car

// What a hand finds on car `slot`: [who has it, may it have it now]. `ctx`: { state, me: this page's name on the server,
// players, cars: what the device remembers, pads }. carrera | free: nobody's, or this page's slider's | computer | program |
// pad: another hand of this page, which keeps it during a session | lost: the same, its pad gone | other: another screen |
// off: switched off, the hand switches it on | locked: until the end of the session
export function place(slot, { state, me, players }) {
  const idle = IDLE_STATES.has(state.session.state), who = state.who[slot], bot = state.bots[slot], p = players.find((q) => q.slot === slot);
  if (p) return p.input === SCREEN ? ["free", true] : p.run.here ? ["pad", idle] : ["lost", true];
  if (who === "hand") return bot.manual_by === me ? ["free", true] : ["other", false];
  if (who === "computer" || who === "program") return [who, true];
  if (!state.cars.some((c) => c.slot === slot && c.enabled)) return ["off", idle];
  if (bot?.driver === "manual") return ["free", true]; // it stands, its player gone
  return idle ? [who === "carrera" ? "carrera" : "free", true] : ["locked", false];
}

// A pad (or a keyboard) that has no car is pressed. What it had last comes back by itself only when nothing is left to
// guess and nobody has it. -> { back: slot } | { ask: the slot to offer first (null: none can be taken), why } |
// { wait: no_cu | link | cu_old | no_iface | session: its own car is locked | full: all are } | null: nothing
export function decide(input, ctx) {
  const { state, players, cars, pads } = ctx, link = state.link;
  const at = (slot) => place(slot, ctx), free = (slot) => { const [who, ok] = at(slot); return ok && (who === "carrera" || who === "free"); };
  if (isKeys(input)) { // the arrows also scroll pages: they only go on with a car left standing by a page loaded again
    const had = cars.find((c) => c.input === input);
    return had && !had.ask && link.state === "connected" && state.who[had.slot] === "nobody" && at(had.slot)[1] ? { back: had.slot } : null;
  }
  if (link.transport === "none") return { wait: "no_cu" };
  if (link.state !== "connected") return { wait: "link" };
  if (state.advanced_unavailable) return { wait: link.bots_supported === false ? "cu_old" : link.bot_source === "interface" ? "no_iface" : "no_cu" };
  // a pad of this model went away with a car: it is back, or a spare one takes its place
  const lost = players.filter((p) => p.input === input && p.index == null);
  if (lost.length) return lost.length === 1 ? { back: lost[0].slot } : { ask: lost[0].slot, why: "twin_again" };
  const slots = state.who.map((_, slot) => slot), can = (slot) => at(slot)[1];
  const first = slots.find(free) ?? slots.find((slot) => can(slot) && !["pad", "lost"].includes(at(slot)[0])) ?? slots.find(can) ?? null; // another pad's: last
  const had = cars.filter((c) => c.input === input && c.slot < slots.length && !players.some((p) => p.input === input && p.slot === c.slot));
  const twins = pads.filter((g) => g.id === input && !players.some((p) => p.input === input && p.index === g.index));
  const idle = IDLE_STATES.has(state.session.state);
  if (had.length === 1 && at(had[0].slot)[0] === "locked") return { wait: "session" };
  if (first == null) return idle ? { ask: null, why: null } : { wait: "full" };
  if (!had.length) return { ask: first, why: null };
  const { slot, ask } = had[0], offer = can(slot) ? slot : first;
  if (had.length > 1 || twins.length > 1) return { ask: offer, why: "twin_again" };
  if (free(slot)) return ask || (state.session.state === "grid" && at(slot)[0] === "carrera") ? { ask: slot, why: null } : { back: slot };
  return { ask: offer, why: "busy", slot };
}
