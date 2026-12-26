// The players: console controllers and keyboards that drive cars on the app's manual path (`bot.throttle`), like the
// fader. A player = one input (a pad, or one of two keyboard layouts) + one car. One hub runs for the whole app: the
// shell wires its sinks (app.js), the Settings card shows and edits the players, the race view shows who has what.
//
// - A pad nobody has joins with a press while the Settings card is open; afterwards it finds its player again by
//   itself, on any page. Two pads of one model have the same id: the browser's place (`index`) tells them apart.
// - What a player holds goes out whole, throttle and lane button, on a change and again every KEEPALIVE_MS while
//   held: the server lets go of both 1.5 s after the last word of a page that froze.
// - Pad gone, window hidden or without the focus (Safari then repeats a pad's last values for ever), page frozen, link
//   lost, E-STOP: throttle 0, lane button up. After any of these, and after joining, the hand must be seen empty first.
// - The E-STOP is a deliberate hold, read on every pad: player or not, focus or not.
import { readJson, writeJson } from "./store.js";

const STORAGE_KEY = "racelab.players";
const SEND_MIN_MS = 15;      // throttle: every picture. The first steps of a trigger move no car, the next ones must not wait for them
const KEEPALIVE_MS = 500;    // said again while held
const FROZEN_MS = 1500;      // no frame for this long: the server let go meanwhile (its MANUAL_DEADMAN_S)
const ESTOP_HOLD_MS = 1000;  // pads: the E-STOP button held this long
const LEARN_MOVE = 0.35;     // learning the throttle: an axis moved this far...
const LEARN_STILL_MS = 1500; // ...then still this long where such a thing rests: let go
const LEARN_MS = 10000;      // and the throttle of before is back if nothing moved

// the same letters on AZERTY, QWERTY and QWERTZ. `hold`: the key is the trigger; `updown`: one key up, one down, it stays
const KEYS = { mode: "hold", ramp: 600 };
export const KEYBOARDS = {
  keys0: { ...KEYS, up: "ArrowUp", down: "ArrowDown", lane: "ArrowRight" },
  keys1: { ...KEYS, up: "KeyD", down: "KeyX", lane: "KeyS" },
};
// Standard mapping: R2 is button 7, cross and square 0 and 2, Options 9. Any other pad: its triggers are axes, no telling
// which (`gas` null: to learn), and its face buttons the first four, in any order.
const PAD = { estop: 9, deadzone: 0.08, curve: 1 };
const STANDARD = { ...PAD, gas: { button: 7 }, lane: [0, 2] };
const ODD = { ...PAD, gas: null, lane: [0, 1, 2, 3] };

const isKeys = (input) => input in KEYBOARDS;
export const padList = () => Array.from(navigator.getGamepads?.() || []).filter((g) => g && g.connected !== false);
const attended = () => !document.hidden && document.hasFocus();
export const isDown = (b) => b.value > 0.5; // a press on purpose: `pressed` may already be true of a trigger at rest

export function keyLabel(code) {
  const pretty = { ArrowUp: "\u2191", ArrowDown: "\u2193", ArrowLeft: "\u2190", ArrowRight: "\u2192", Space: "\u2423", Enter: "\u23ce", ShiftLeft: "\u21e7", ControlLeft: "Ctrl", AltLeft: "Alt", Backspace: "\u232b", Tab: "\u21b9" };
  return pretty[code] || String(code || "?").replace(/^Key/, "");
}

// PlayStation / Xbox names; a pad without the standard mapping has numbers only
const BUTTONS = ["\u2715 / A", "\u25cb / B", "\u25a1 / X", "\u25b3 / Y", "L1 / LB", "R1 / RB", "L2 / LT", "R2 / RT", "Create / View", "Options / Menu"];
export const buttonLabel = (n, pad) => (pad?.mapping !== "" && BUTTONS[n]) || `#${n + 1}`;

// "DualSense Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 0ce6)" -> "DualSense"
export function padName(id) {
  const name = id.replace(/\s*\(.*$/, "").replace(/^[0-9a-f]{1,4}-[0-9a-f]{1,4}-/i, "").trim();
  const short = name.replace(/\s*\b(wireless|extended|controller|gamepad)\b/gi, "").trim();
  const brand = [[/\b0?54c\b/i, "PlayStation"], [/\b0?45e\b/i, "Xbox"], [/\b0?57e\b/i, "Switch"]].find(([re]) => re.test(id));
  const best = short.length > 3 && !/^unknown/i.test(short) ? short : brand ? brand[1] : name || "?";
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

const newPlayer = (input, index, slot) => ({
  input, index: index ?? null, slot: Number.isInteger(slot) ? slot : null,
  // here: its pad is there | live, lane: what it holds | released: seen empty since the last cut | sent: the car's word
  run: { here: isKeys(input), live: 0, lane: false, released: false, raw: 0, learn: null, sent: { v: 0, lane: false, t: 0 } },
});

const TYPING = "textarea, select, [contenteditable], input:not([type]), input[type=text], input[type=search], input[type=number], input[type=email], input[type=password], input[type=url], input[type=tel]";

export class PlayerHub {
  constructor() {
    // drive(slot, value, lane) -> false when the car is not this page's to drive | claim(slot, force) | leave(slot) |
    // freeCar(taken) -> slot or null | estop() | status(key, vars)
    this.sinks = null;
    this.open = false;        // the Settings card is on screen: a new pad may join
    this.paused = false;      // E-STOP engaged
    this.keys = new Set();    // keys down
    this.pressed = new Map(); // pad index -> { down: a button is, held: the E-STOP one has been, ms }
    this.t = 0;
    this.load();
    this._frame = this._frame.bind(this);
    this._key = this._key.bind(this);
  }

  setSinks(sinks) { this.sinks = sinks; }

  start() {
    addEventListener("keydown", this._key);
    addEventListener("keyup", this._key);
    addEventListener("contextmenu", () => this.keys.clear()); // while a menu is open, it gets the keys' release
    document.addEventListener("visibilitychange", () => { if (document.hidden) this.letGo(); });
    addEventListener("blur", () => {
      if (this.players.some((p) => p.run.sent.v)) this.sinks.status("ctl.no_focus");
      this.letGo();
    });
    // another window of the app changed the players (this one has no focus then)
    addEventListener("storage", (ev) => { if (ev.key === STORAGE_KEY) { this.letGo(); this.load(); } });
    requestAnimationFrame(this._frame);
  }

  // ------------------------------------------------------------ who plays, with what

  load() {
    const { players, setups } = readJson(STORAGE_KEY, {});
    this.setups = setups || {};  // input -> what was changed of its defaults, kept when its player leaves
    this.players = (Array.isArray(players) ? players : []).filter((p) => typeof p?.input === "string")
      .map((p) => newPlayer(p.input, p.index, p.slot));
  }

  save() {
    writeJson(STORAGE_KEY, { players: this.players.map(({ input, index, slot }) => ({ input, index, slot })), setups: this.setups });
  }

  setup(input, pad) {
    return { ...(KEYBOARDS[input] || (pad?.mapping === "" ? ODD : STANDARD)), ...this.setups[input] };
  }

  change(input, patch) {
    this.setups[input] = { ...this.setups[input], ...patch };
    this.save();
  }

  // the one who drives the car: when two players are on it, the first whose pad is there
  playerFor(slot) {
    const on = this.players.filter((p) => p.slot === slot);
    return on.find((p) => p.run.here) || on[0] || null;
  }

  padOf(p, pads = padList()) { return pads.find((g) => g.index === p.index && g.id === p.input) || null; }
  missing(p, pads) { return !isKeys(p.input) && !this.padOf(p, pads); }

  usesKey(code) {
    return this.players.some((p) => {
      const s = isKeys(p.input) && this.setup(p.input);
      return s && (code === s.up || code === s.lane || (code === s.down && s.mode === "updown"));
    });
  }

  // A new player takes the next free car; if there is none, the car of a player whose pad is not there; else none, and
  // the card asks.
  add(input, index) {
    let slot = this.sinks.freeCar(this.players.map((p) => p.slot));
    const gone = slot == null && this.players.find((p) => p.slot != null && this.missing(p));
    if (gone) {
      slot = gone.slot;
      this.players.splice(this.players.indexOf(gone), 1);
    }
    this.players.push(newPlayer(input, index, slot));
    this.save();
    if (slot != null) this.sinks.claim(slot);
  }

  // `slot` null: no car any more. The car left goes back to its controller.
  setCar(p, slot) {
    this._send(p, 0, false);
    const old = p.slot;
    p.slot = slot;
    p.run.released = false;
    this.save();
    if (old != null && !this.playerFor(old)) this.sinks.leave(old);
    if (slot != null) this.sinks.claim(slot, true);
  }

  remove(p) {
    this.setCar(p, null);
    this.players.splice(this.players.indexOf(p), 1);
    this.save();
  }

  // "squeeze it to the end, let go": the axis that travels the most is the throttle
  learn(p) { p.run.learn = { seen: [], until: this.t + LEARN_MS }; }

  // ------------------------------------------------------------ cuts

  // The app's E-STOP, engaged or released (Escape, a pad, the STOP button).
  setPaused(on) {
    if (on === this.paused) return;
    this.paused = on;
    this.letGo();
  }

  letGo() {
    this.keys.clear();
    for (const p of this.players) {
      p.run.raw = 0;
      p.run.released = false;
      this._send(p, 0, false);
    }
  }

  // ------------------------------------------------------------ reading

  _key(ev) {
    if (ev.type === "keyup") {  // wherever the focus went meanwhile; after Cmd, macOS never tells of the other keys
      if (ev.key === "Meta") this.keys.clear();
      this.keys.delete(ev.code);
      return;
    }
    if (ev.metaKey || !this.usesKey(ev.code) || ev.target?.closest?.(TYPING)) return;
    ev.preventDefault();
    if (ev.repeat) return;  // held since before a cut: to press again
    this.keys.add(ev.code);
    const p = this.players.find((q) => isKeys(q.input) && this.setup(q.input).up === ev.code);
    if (p?.slot != null) this.sinks.claim(p.slot);
  }

  _frame(t) {
    requestAnimationFrame(this._frame);  // first: whatever breaks below, the next frame reads the hands again
    const dt = Math.min(100, this.t ? t - this.t : 16), frozen = this.t && t - this.t > FROZEN_MS;
    this.t = t;
    if (frozen) this.letGo();
    const pads = padList();
    this._watch(pads, dt);
    const live = attended() && !this.paused;
    for (const p of this.players) this._drive(p, pads, live, dt);
  }

  // every pad's buttons, player or not: the E-STOP, and the press that joins
  _watch(pads, dt) {
    const pressed = new Map();
    for (const pad of pads) {
      const was = this.pressed.get(pad.index), { estop } = this.setup(pad.id, pad);
      let held = pad.buttons[estop]?.pressed ? (was?.held || 0) + dt : 0;
      if (held >= ESTOP_HOLD_MS) {
        held = -Infinity;  // let go of it before it fires again
        this.sinks.estop();
      }
      const down = pad.buttons.some((b, i) => isDown(b) && i !== estop);
      pressed.set(pad.index, { down, held });
      if (down && !was?.down && attended()) this._press(pad, pads);
    }
    this.pressed = pressed;
  }

  _press(pad, pads) {
    let p = this.players.find((q) => this.padOf(q, [pad]));
    // back in another place: the player of such a pad misses it
    if (!p && (p = this.players.find((q) => q.input === pad.id && this.missing(q, pads)))) {
      p.index = pad.index;
      this.save();
    }
    if (p) {
      if (p.slot != null) this.sinks.claim(p.slot);
    } else if (this.open) this.add(pad.id, pad.index);
    else this.sinks.status("ctl.pad_unknown");
  }

  _drive(p, pads, live, dt) {
    const r = p.run, learning = r.learn, pad = this.padOf(p, pads), set = this.setup(p.input, pad);
    r.live = 0;
    r.lane = false;
    if (isKeys(p.input)) {
      const up = this.keys.has(set.up), down = set.mode === "updown" ? this.keys.has(set.down) : !up;
      r.raw = Math.max(0, Math.min(1, r.raw + (up - down) * dt / Math.max(50, set.ramp)));
      r.live = Math.round(r.raw * 15);
      r.lane = this.keys.has(set.lane);
    } else {
      if (r.here && !pad) { r.gone = true; this.sinks.status("ctl.pad_gone", { name: padName(p.input) }); }
      if (r.gone && pad) { r.gone = false; if (p.slot != null) this.sinks.status("ctl.yours", { n: p.slot + 1 }); } // two alike may have swapped
      r.here = !!pad;
      if (pad) {
        if (!set.gas && !r.learn) this.learn(p);
        if (r.learn) this._learn(p, pad, set.gas);
        else r.live = toThrottle(travel(pad, set.gas), set);
        r.lane = set.lane.some((n) => pad.buttons[n]?.pressed);
      }
    }
    if (!live || !r.here || learning) r.released = false;
    else if (!r.live && !r.lane) r.released = true;
    const drives = live && r.released && this.playerFor(p.slot) === p;
    this._send(p, drives ? r.live : 0, drives && r.lane);
  }

  // Where an axis started says nothing (it reads 0 until it is first touched, then rests at -1), and standing still is not
  // being let go (a trigger kept squeezed, a stick held up). Let go, a trigger is back near -1 after having gone well past
  // its middle, a stick or a trigger with a value of its own (R2, L2) back near 0. Mistaken, a car would drive by itself.
  _learn(p, pad, gas) {
    const l = p.run.learn;
    const values = [...pad.axes, ...(pad.mapping === "" ? [] : [6, 7].map((n) => pad.buttons[n]?.value ?? 0))];
    let best = null;
    values.forEach((v, i) => {
      const a = (l.seen[i] ??= { i, v, min: v, max: v, since: this.t });
      a.min = Math.min(a.min, v);
      a.max = Math.max(a.max, v);
      if (Math.abs(v - a.v) > 0.05) { a.v = v; a.since = this.t; }
      if (Math.abs(v) > 0.1) a.from ??= v;  // the side it left the middle for, or where it was when the browser first told
      a.far = Math.max(a.max - a.v, a.v - a.min);
      if (!best || a.far > best.far) best = a;
    });
    // -1 is a trigger's rest. Not that of a stick held up (every axis of a pad the browser knows, the first two of the
    // others), nor of a pedal on the floor (it rests at +1, or left the middle downwards)
    const trigger = best && !pad.mapping && best.i > 1 && (best.from < -0.7 || (best.from > 0 && best.from < 0.9));
    const atRest = best && (Math.abs(best.v) < 0.1 || (trigger && best.v < -0.7 && best.max > LEARN_MOVE));
    if (atRest && best.far >= LEARN_MOVE && this.t - best.since >= LEARN_STILL_MS) {
      const button = best.i - pad.axes.length + 6;
      this.change(p.input, { gas: button >= 6 ? { button }
        : { axis: best.i, rest: best.v, full: best.max - best.v > best.v - best.min ? 1 : -1 } });
    } else if (!gas || this.t < l.until) return;
    p.run.learn = null;
  }

  _send(p, v, lane) {
    const s = p.run.sent, age = this.t - s.t;
    const due = v !== s.v ? !v || age >= SEND_MIN_MS : (v || lane) && age >= KEEPALIVE_MS;
    if ((due || lane !== s.lane) && p.slot != null && this.sinks.drive(p.slot, v, lane)) p.run.sent = { v, lane, t: this.t };
  }
}

// the app-wide hub: app.js wires the sinks, views read it directly
export const hub = new PlayerHub();
