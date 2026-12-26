// External controllers: keyboard and gamepad driving a car through the app's
// manual path (`bot.throttle` / `bot.lane` / `estop`). One hub instance runs
// for the whole app: the shell wires its sinks (app.js), the Settings view
// edits the bindings and shows a test meter, the race view shows a badge.
//
// Up to two players, each bound to one car slot. A keyboard player ramps the
// throttle with two keys (accelerate / release); a gamepad player maps any
// trigger, button or stick direction (dead zone + curve), and drives once it was seen released. The lane button is held
// as long as it is pressed (a changer reads it while the car passes); the gamepad E-STOP needs a deliberate hold. Nothing is sent
// while a player is off, and a gamepad that goes away zeroes its throttle.

import { readJson, writeJson } from "./store.js";

const STORAGE_KEY = "racelab.controllers";
const SEND_MIN_MS = 15;      // every picture: the first steps of a trigger move no car, the next ones must not wait for them
const KEEPALIVE_MS = 500;    // re-send while held
const ESTOP_HOLD_MS = 1000;  // gamepad: hold the button this long
const DETECT_MS = 8000;      // "press the one you want" window
const DETECT_MOVE = 0.35;    // movement that locks the detection

export const KEY_DEFAULTS = { up: "ArrowUp", down: "ArrowDown", lane: "Space" };
// gas: "b7" = button 7 (a trigger says how far it is pressed), "a3" = stick axis 3; rest and full: its value released and
// at full throttle (a stick works in the direction it was shown). R2, cross, options on a standard pad
export const PAD_DEFAULTS = { gas: "b7", rest: 0, full: 1, laneButton: 0, estopButton: 9 };

function defaults(player) {
  return {
    enabled: false,
    slot: player,
    type: "keyboard",   // keyboard | gamepad
    ...KEY_DEFAULTS,
    ...PAD_DEFAULTS,
    pad: "",            // gamepad id (empty: the first one)
    padIndex: -1,       // two pads of one model have the same id
    key_mode: "hold",   // hold: press = gas, release = back to 0 | updown: up/down hold
    deadzone: 0.08,
    curve: 1.0,
    ramp_ms: 600,
  };
}

export function readControllers() {
  const raw = readJson(STORAGE_KEY);
  if (Array.isArray(raw)) {
    // saved before any button could be the throttle: its axis may never have been detected, R2 instead
    return [0, 1].map((i) => ({ ...defaults(i), ...(raw[i] || {}), ...(raw[i]?.gas ? {} : { rest: 0, full: 1 }), slot: Number(raw[i]?.slot ?? i), type: raw[i]?.type === "gamepad" ? "gamepad" : "keyboard" }));
  }
  return [defaults(0), defaults(1)]; // fresh start
}

export const writeControllers = (list) => writeJson(STORAGE_KEY, list);

export function keyLabel(code) {
  const pretty = { ArrowUp: "\u2191", ArrowDown: "\u2193", ArrowLeft: "\u2190", ArrowRight: "\u2192", Space: "\u2423", Enter: "\u23ce", ShiftLeft: "\u21e7", ControlLeft: "Ctrl", AltLeft: "Alt", Backspace: "\u232b", Tab: "\u21b9" };
  return pretty[code] || String(code || "?").replace(/^Key/, "");
}

// value between its rest and full ones -> 0..15 with the dead zone and curve
export function axisToThrottle(value, p) {
  let x = (value - p.rest) / (p.full - p.rest || 1);
  x = Math.max(0, Math.min(1, x));
  const dz = Math.max(0, Math.min(0.5, Number(p.deadzone) || 0));
  if (x <= dz) return 0;
  x = (x - dz) / (1 - dz);
  return Math.round(Math.pow(x, Number(p.curve) || 1) * 15);
}

const TYPING = "textarea, select, [contenteditable], input:not([type]), input[type=text], input[type=search], input[type=number], input[type=email], input[type=password], input[type=url], input[type=tel]";

export function firstPressedButton() {
  const pads = navigator.getGamepads ? navigator.getGamepads() : [];
  for (const g of pads) {
    if (!g) continue;
    for (let b = 0; b < g.buttons.length; b++) {
      if (g.buttons[b]?.pressed) return { pad: g.id, button: b };
    }
  }
  return null;
}

export function padList() {
  const pads = navigator.getGamepads ? navigator.getGamepads() : [];
  return Array.from(pads).filter(Boolean);
}

const read = (pad, gas) => (gas[0] === "b" ? pad.buttons[gas.slice(1)]?.value : pad.axes[gas.slice(1)]) ?? 0;

// every control of a pad and its value released: a stick or a pedal rests where it is now, a button at 0
const atRest = (pad) => ({ ...Object.fromEntries(pad.axes.map((v, n) => ["a" + n, v])), ...Object.fromEntries(pad.buttons.map((_, n) => ["b" + n, 0])) });

const PS = ["\u2715", "\u25cb", "\u25a1", "\u25b3", "L1", "R1", "L2", "R2", "Create", "Options", "L3", "R3", "\u2191", "\u2193", "\u2190", "\u2192", "PS", "Touchpad"];
const XBOX = ["A", "B", "X", "Y", "LB", "RB", "LT", "RT", "View", "Menu", "LS", "RS", "\u2191", "\u2193", "\u2190", "\u2192", "Xbox"];

// what is written on the pad: "R2", "L \u2191" (left stick, up); a pad the browser does not know has numbers
export function controlLabel(p, gas) {
  const pad = padList().find((g) => g.id === p.pad) || (p.pad ? null : padList()[0]);
  const n = Number(gas.slice(1)), known = !pad || pad.mapping === "standard";
  if (gas[0] === "b") return (known && (/xbox|xinput|045e/i.test(pad?.id || p.pad) ? XBOX : PS)[n]) || `#${n}`;
  const arrow = (n % 2 ? ["\u2191", "\u2193"] : ["\u2190", "\u2192"])[p.full > p.rest ? 1 : 0];
  return known && n < 4 ? `${n < 2 ? "L" : "R"} ${arrow}` : `${n} ${arrow}`;
}

export class ControllerHub {
  constructor() {
    this.players = readControllers();
    this.sinks = null;
    this.keys = new Set();
    this.throttle = [0, 0];
    this.lane = [false, false];  // the lane button, as last sent
    this.live = [0, 0];
    this.laneCount = [0, 0];
    this.estopCount = [0, 0];
    this.sentAt = [0, 0];
    this.raw = [0, 0];
    this.estopHeld = [0, 0];
    this.lanePrevKey = [false, false];
    this.lanePrevBtn = [false, false];
    this.hadPad = [false, false];
    this.armed = [false, false]; // the throttle was seen at 0 since the player came, stopped or changed control
    this.detect = null;      // { player, found: called with its new mapping, until, base: pad index -> values released }
    this.paused = false;     // E-STOP engaged: everything stops, ramps reset
    this.started = false;
    this.lastT = 0;
    this._frame = this._frame.bind(this);
    this._key = this._key.bind(this);
  }

  setSinks(sinks) { this.sinks = sinks; }

  // swap the bindings (Settings saves): throttle is dropped only where the
  // mapping really changed (off / different car / different kind of input)
  setPlayers(list) {
    this.players.forEach((p, i) => {
      const n = list[i] || {};
      const other = !n.enabled || n.slot !== p.slot || n.type !== p.type;
      if (other) this.letGo(i);
      if (other) this.armed[i] = false;
    });
    this.players = list.map((p) => ({ ...p }));  // copies: the next change is told from what drives now
  }

  playerFor(slot) {
    return this.players.find((p) => p.enabled && p.slot === slot) || null;
  }

  start() {
    if (this.started) return;
    this.started = true;
    addEventListener("keydown", this._key);
    addEventListener("keyup", this._key);
    document.addEventListener("visibilitychange", () => { if (document.hidden) this.zeroAll(); });
    // focus lost (alt-tab, dialog): the keyup never arrives, drop the held keys
    addEventListener("blur", () => { this.keys.clear(); this.zeroAll(); });
    requestAnimationFrame(this._frame);
  }

  // the app engages its E-STOP (Escape key, pad hold, the STOP button): while it
  // is on, nothing is sent and the ramps restart from zero (no surprise restart)
  setPaused(v) {
    v = !!v;
    if (v === this.paused) return;
    this.paused = v;
    if (v) {
      this.raw = [0, 0];
      this.live = [0, 0];
      this.zeroAll();
    }
  }

  zeroAll() {
    this.players.forEach((_, i) => { this.armed[i] = false; this.letGo(i); });
  }

  letGo(i) {
    if (this.throttle[i] || this.lane[i]) this.send(i, 0);
  }

  // start watching the pads: the trigger, button or stick that moves becomes the player's throttle, and its pad
  // the player's pad. A browser shows a pad at its first press only: it may appear on the way
  detectGas(i, found) {
    this.armed[i] = false;
    this.detect = { player: i, found, until: performance.now() + DETECT_MS, base: new Map(padList().map((g) => [g.index, atRest(g)])) };
  }

  _pick(p) {
    const pads = padList(), is = (q, g) => q.pad === g.id && q.padIndex === g.index;
    const own = pads.find((g) => is(p, g));
    if (own) return own;
    // its number may change when it comes back, but it is never the other player's pad
    const other = this.players.find((q) => q !== p && q.enabled && q.type === "gamepad");
    const free = pads.filter((g) => !other || !is(other, g));
    if (p.pad) return free.find((g) => g.id === p.pad) || null;
    return free[other && !other.pad && other === this.players[0] ? 1 : 0] || null;
  }

  send(i, v, lane = false) {
    const p = this.players[i];
    if (!p || !this.sinks) return;
    this.throttle[i] = v;
    this.live[i] = v;
    this.lane[i] = lane;
    this.sentAt[i] = this.lastT;
    this.sinks.throttle(p.slot, v, lane);
  }

  _key(ev) {
    if (ev.target?.closest?.(TYPING)) return;  // typing somewhere: hands off
    const wanted = this.players.some((p) => p.enabled && p.type === "keyboard" &&
      (ev.code === p.up || ev.code === p.down || ev.code === p.lane));
    if (wanted) ev.preventDefault();
    if (ev.type === "keydown") this.keys.add(ev.code);
    else this.keys.delete(ev.code);
  }

  _frame(t) {
    if (!this.started) return;
    const dt = Math.min(100, this.lastT ? t - this.lastT : 16);
    this.lastT = t;
    this._detectFrame(t);
    if (this.paused) {
      this.players.forEach((_, i) => { this.letGo(i); this.live[i] = 0; });
      requestAnimationFrame(this._frame);
      return;
    }
    this.players.forEach((p, i) => {
      if (!p.enabled || !this.sinks) {
        this.letGo(i);
        this.live[i] = 0;
        this.armed[i] = false;
        return;
      }
      if (p.type === "gamepad") this._framePad(p, i, t, dt);
      else this._frameKeys(p, i, t, dt);
    });
    requestAnimationFrame(this._frame);
  }

  _frameKeys(p, i, t, dt) {
    const ramp = Math.max(50, Number(p.ramp_ms) || 600);
    const up = this.keys.has(p.up);
    if (p.key_mode === "updown") {
      const down = this.keys.has(p.down);
      if (up) this.raw[i] = Math.min(1, this.raw[i] + dt / ramp);
      else if (down) this.raw[i] = Math.max(0, this.raw[i] - dt / ramp);
    } else if (up) {
      this.raw[i] = Math.min(1, this.raw[i] + dt / ramp);
    } else {
      this.raw[i] = Math.max(0, this.raw[i] - dt / ramp);  // released: back to 0
    }
    const lane = this.keys.has(p.lane);
    if (lane && !this.lanePrevKey[i]) this._pulse(i, "lane");
    this.lanePrevKey[i] = lane;
    const v = Math.round(this.raw[i] * 15);
    this.live[i] = v;
    this._maybeSend(i, v, lane, t);
  }

  _framePad(p, i, t, dt) {
    const pad = this._pick(p);
    if (!pad) {
      if (this.hadPad[i]) {
        this.hadPad[i] = false;
        this.send(i, 0);
        this.sinks.status?.("ctl.pad_gone");
      }
      this.live[i] = 0;
      this.armed[i] = false;
      return;
    }
    this.hadPad[i] = true;
    const pressed = (n) => !!pad.buttons[n]?.pressed;
    const lane = pressed(p.laneButton);
    if (lane && !this.lanePrevBtn[i]) this._pulse(i, "lane");
    this.lanePrevBtn[i] = lane;
    const estopDown = pressed(p.estopButton);
    this.estopHeld[i] = estopDown ? this.estopHeld[i] + dt : 0;
    if (this.estopHeld[i] >= ESTOP_HOLD_MS) {
      this.estopHeld[i] = -1e9;  // require a release before firing again
      this.estopCount[i]++;
      this.sinks.estop();
    }
    const mapping = this.detect?.player === i;
    let v = axisToThrottle(read(pad, p.gas), p);
    if (v === 0 && !mapping) this.armed[i] = true;
    if (!this.armed[i]) v = 0;  // held since before: release it first
    this.live[i] = v;
    this._maybeSend(i, v, lane, t);
  }

  _maybeSend(i, v, lane, t) {
    if (!this.sinks) return;
    if (v !== this.throttle[i] || lane !== this.lane[i]) {
      if (t - this.sentAt[i] >= SEND_MIN_MS) this.send(i, v, lane);
    } else if ((v > 0 || lane) && t - this.sentAt[i] >= KEEPALIVE_MS) {
      this.send(i, v, lane);
    }
  }

  _pulse(i, what) {
    if (!this.sinks) return;
    if (what === "lane") { this.laneCount[i]++; this.sinks.lane(this.players[i].slot); }
  }

  _detectFrame(t) {
    const d = this.detect;
    if (!d) return;
    if (t > d.until) { this.detect = null; return; }
    let best = { move: 0 };
    for (const pad of padList()) {
      if (!d.base.has(pad.index)) d.base.set(pad.index, atRest(pad));
      for (const [gas, rest] of Object.entries(d.base.get(pad.index))) {
        const move = read(pad, gas) - rest;
        if (Math.abs(move) > Math.abs(best.move)) best = { move, gas, rest, pad };
      }
    }
    if (Math.abs(best.move) < DETECT_MOVE) return;
    this.detect = null;
    d.found({ gas: best.gas, rest: best.rest, full: best.move > 0 ? 1 : -1, pad: best.pad.id, padIndex: best.pad.index });
  }
}

// the app-wide hub: app.js wires the sinks, views read it directly
export const hub = new ControllerHub();
