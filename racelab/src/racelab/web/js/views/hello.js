// A pad without a car is pressed, on any page: it finds its car again (a toast), or a sheet says hello and asks which car.
// The pad itself moves that choice, or a finger, the mouse, the keyboard. The sheet is no dialog: nothing is dimmed, STOP
// stays free, the pads that drive go on driving; a second pad waits its turn. What the pad is offered: decide (input.js).
import { h, inkOn, setText, toggle } from "../dom.js";
import { t } from "../i18n.js";
import { buttonLabel, gasLabel, hub, padList, padName, yesBack } from "../input.js";
import { carName, decideFor, idle, padText, placeOf, take } from "../driving.js";
import { carOf, onState, store } from "../store.js";
import { toast } from "../ui/components.js";
import { openCar } from "./car.js";
import { icon } from "./cars.js";
import { GUIDE } from "./firmware.js";

const PATIENCE_MS = 30000; // nobody answers: the pad was pressed by a cushion
const DONE_MS = 7000;      // the time to squeeze the trigger, and to see that the car does not move
const NEXT_MS = 3000;      // less when another pad waits its turn

let sheet = null;          // the one on screen
let expected = null;       // the car sheet waits for a pad for its car: { slot, sure, done }
const queue = [];          // the pads waiting their turn: { id, index }
const coming = new Set();  // pads whose car is being asked for

const here = ({ id, index }) => padList().find((g) => g.index === index && g.id === id);
const same = (a, b) => a.id === b.id && a.index === b.index;

// it is this pad that is spoken to: two alike look the same on screen, not in the hands
function buzz(pad) {
  here(pad)?.vibrationActuator?.playEffect?.("dual-rumble", { duration: 160, weakMagnitude: 0.6, strongMagnitude: 0.3 })?.catch?.(() => {});
}

export function arrive(input, pad) {
  if (!store.state || !store.online) return false;
  if (!pad) return void comeBack(input, null, decideFor(input)?.back);  // a keyboard: its car left standing, or nothing
  const me = { id: pad.id, index: pad.index };
  if (coming.has(me.index) || queue.some((q) => same(q, me))) return;
  if (expected) {
    const { slot, sure, done } = expected;
    expectNoPad();
    join(me, slot, sure).then(done);
  } else if (sheet && decideFor(input).back == null) {  // one at a time; one that finds its car again needs no sheet
    queue.push(me);
    if (sheet.view === "done") sheet.close();
    else sheet.paint();
  } else meet(me);
}

function meet(pad) {
  const plan = decideFor(pad.id);
  if (plan.back != null) comeBack(pad.id, pad.index, plan.back);
  else new Sheet(pad);
}

async function comeBack(input, index, slot) {
  if (slot == null) return;
  coming.add(index);
  const no = await take(slot, input, index);
  coming.delete(index);
  if (no) return void toast(no, "warn", 6000);
  if (index != null) buzz({ id: input, index });
  toast(t("toast.back", { n: slot + 1 }), "info", 6000, { label: t("toast.change"), run: () => openCar(slot) });
}

// The car `slot` for the next pad that is pressed, or for one that is there. done(): it has it, or it said why not.
// Between two sessions, the pad of another car may be the one that is pressed: its owner is changing car.
export function expectPad(slot, sure, done) {
  expected = { slot, sure, done };
  hub.expect(idle());
  queue.length = 0;  // whoever was being asked for a car is asked here
  sheet?.close();
}
export function expectNoPad() {
  expected = null;
  hub.expect(false);
}
export async function join(pad, slot, sure = false) {
  if (!hub.setup(pad.id, here(pad)).gas) { sheet?.close(); new Sheet(pad, { slot, sure }); return; }
  const no = await take(slot, pad.id, pad.index, sure);
  if (no) toast(no, "warn", 6000);
  else buzz(pad);
}

// its player keeps its car until another is chosen
export function changeCar(p) {
  sheet?.close();
  new Sheet({ id: p.input, index: p.index }, { move: p });
}

// The Race page asks how the track is plugged in, Bluetooth to start with: "yes" goes there, then presses its button.
function connectTrack() {
  const button = document.querySelector(".race .welcome:not(.hidden) .cx-row:not(.hidden) .cx-actions .btn");
  if (button) button.click();
  else location.hash = "#/race";
}

const WAITS_FOR_TRACK = new Set(["no_cu", "link"]); // the sheet stays, and goes on by itself once the track is there

class Sheet {
  // `move`: the player who wants another car | `slot`, `sure`: the car is chosen, its throttle is to show
  constructor(pad, { move = null, slot = null, sure = false } = {}) {
    sheet = this;
    this.pad = pad;
    this.move = move;
    this.odd = here(pad)?.mapping === "";
    this.slot = move?.slot ?? null;
    this.gone = null;      // the car it had, that somebody else drives now
    this.tiles = [];
    this.title = h("h2", { id: "pad-title" });
    this.who = h("span.pad-name");
    this.line = h("p.pad-line");
    this.extra = h("p.pad-extra");
    this.body = h("div.pad-body");
    this.legend = h("p.pad-legend");
    this.queue = h("p.pad-queue", { text: t("pad.queue") });
    this.later = h("button.btn", { type: "button", onclick: () => this.close() }, t(move ? "common.cancel" : "pad.later"));
    this.el = h("section.pad-sheet", { role: "dialog", "aria-modal": "false", "aria-labelledby": "pad-title" },
      h("header", {}, icon("pad"), this.title, this.who), this.line, this.extra, this.body,
      h("footer", {}, h("div", {}, this.legend, this.queue), this.later));
    document.body.append(this.el);
    this.onKey = (ev) => { if (ev.key === "Escape") this.close(); }; // it is the emergency stop too (app.js)
    document.addEventListener("keydown", this.onKey, true);
    this.off = onState(() => this.paint());
    buzz(pad);
    if (slot != null) return void this.teach(slot, sure);
    const plan = move ? {} : decideFor(pad.id);
    if (plan.why === "busy") this.gone = plan.slot;
    const taken = this.gone != null && this.askFirst(this.gone);
    if (taken && taken !== "pad" && taken !== "lost") this.go("confirm", { slotAsked: this.gone, taken, at: 0 }); // only that is to ask
    else this.go("cars");
  }

  close() {
    if (sheet !== this) return;
    sheet = null;
    this.el.remove();
    document.removeEventListener("keydown", this.onKey, true);
    this.off();
    clearTimeout(this.timer);
    hub.choose(null);
    if (this.view === "learn") hub.stopShow();
    for (let next; !sheet && (next = queue.shift());) if (here(next) && !hub.playerOf(next.id, next.index)) meet(next);
  }

  // another page of the sheet; the pad's hand has to be empty before it moves this one
  go(view, more = {}) {
    Object.assign(this, { view, slotAsked: null }, more);
    this.sig = null;
    hub.choose(view === "learn" || view === "done" ? null : this.pad.index, (k) => this.key(k)); // done: it drives already
    this.wait();
    this.paint();
  }

  wait() {
    clearTimeout(this.timer);
    const ms = this.view === "done" ? (queue.length ? NEXT_MS : DONE_MS) : WAITS_FOR_TRACK.has(this.plan?.wait) ? Infinity : PATIENCE_MS;
    const held = () => this.view === "done" && !store.state?.estop && hub.playerFor(this.slot)?.run.released === false;
    if (ms !== Infinity) this.timer = setTimeout(() => (held() ? this.wait() : this.close()), ms);
  }

  // ------------------------------------------------------------ the pad's hand

  key(k) {
    if (k === "gone") return this.close();
    this.wait();
    if (k === "back") return this.view === "confirm" && this.listed ? this.go("cars") : this.close();
    if (this.view === "confirm") {
      if (k === "ok") return this.answers[this.at].click();
      this.at = 1 - this.at;
      return this.paintAnswers();
    }
    if (this.plan?.wait) return k === "ok" ? this.body.querySelector(".btn")?.click() : undefined;
    if (k === "ok") return this.pick(this.slot);
    this.step(k);
  }

  step(k) {
    const n = this.tiles.length, row = this.tiles.filter((tile) => tile.offsetTop === this.tiles[0].offsetTop).length;
    const by = { left: -1, up: -row, down: row }[k] ?? 1;
    this.no = null;  // why the car before was refused: read
    for (let at = this.slot, i = 0; i < n; i++) {
      at = (((at ?? (by < 0 ? n : -1)) + by) % n + n) % n;
      if (!this.tiles[at].disabled) { this.slot = at; break; }
    }
    this.paintTiles();
  }

  // ------------------------------------------------------------ choosing

  pick(slot) {
    if (slot == null || this.tiles[slot].disabled) return;
    if (this.move && slot === this.move.slot) return this.close();
    const taken = this.askFirst(slot);
    if (taken) this.go("confirm", { slotAsked: slot, taken, at: 0 });
    else this.take(slot);
  }

  // whom a car is taken from only after a yes
  askFirst(slot) {
    const [who] = placeOf(slot);
    if (who === "carrera" && store.state.session.state === "grid") return who; // from the start on, its controller cannot have it back
    return who === "computer" && !idle() ? "computer_race" : ["computer", "program", "pad", "lost"].includes(who) ? who : null;
  }

  async take(slot, sure = false) {
    if (!hub.setup(this.pad.id, here(this.pad)).gas) return this.teach(slot, sure);
    if (this.busy) return;
    this.busy = true;
    const no = await take(slot, this.pad.id, this.pad.index, sure);
    this.busy = false;
    if (sheet !== this) return;
    if (no) return this.go("cars", { slot, no });
    buzz(this.pad);
    this.go("done", { slot, no: null });
  }

  // a pad the browser does not know: its throttle, then its lane button, shown by pressing them
  teach(slot, sure) {
    const ask = (what, then) => {
      this.go("learn", { what });
      hub.show(this.pad.id, this.pad.index, what, (got) => {
        if (sheet !== this) return;
        if (got == null) { this.view = null; return this.close(); }  // the pad is gone
        then(got);
      }, true);
      this.paint();
    };
    ask("gas", (gas) => ask("lane", (n) => {
      hub.change(this.pad.id, { gas, lane: [n] });
      this.take(slot, sure);
    }));
  }

  // ------------------------------------------------------------ painting

  paint() {
    const state = store.state, pad = here(this.pad);
    if (!state || !pad) return;
    setText(this.title, this.view === "done" ? t("done.title", { n: this.slot + 1 }) : this.move ? t("sheet.change_car")
      : this.gone != null ? t("pad.gone", { n: this.gone + 1 }) : t("pad.hello"));
    const name = this.move ? padText(this.move) : `${padName(pad.id)}${hub.twin(pad) ? ` · ${t("pad.number", { k: hub.twin(pad) })}` : ""}`;
    setText(this.who, name);
    this.queue.hidden = !queue.length;
    this[`paint_${this.view}`]?.(state, pad);
  }

  // the page's own text: `why`, its line; `extra`, a second one; the keys that work here
  say(why, extra = "", legend = "") {
    setText(this.line, why);
    setText(this.extra, extra);
    setText(this.legend, legend);
    for (const el of [this.line, this.extra, this.legend]) el.hidden = !el.textContent;
  }

  paint_cars(state, pad) {
    const waited = this.plan?.wait, plan = this.plan = this.move ? { ask: this.slot, why: null } : decideFor(this.pad.id);
    if (plan.back != null) {
      if (WAITS_FOR_TRACK.has(waited)) {  // the track has just come, and its car with it: no press for that
        this.close();
        return void comeBack(this.pad.id, this.pad.index, plan.back);
      }
      Object.assign(plan, { ask: plan.back, why: null });
    }
    this.gone = plan.why === "busy" ? plan.slot : null;
    if (plan.wait) return this.paintWait(plan.wait, pad);
    // two alike: the one that is asked says so itself, in the hands or by moving the choice
    const twins = hub.twin(pad) && plan.why !== "twin_again" && !this.move;
    this.say(this.no || (plan.why === "busy" ? `${t(`has.${placeOf(plan.slot)[0]}`)} ${t("pad.other_car")}` : t(plan.why === "twin_again" ? "pad.twin_again" : "pad.which")),
      twins ? t(pad.vibrationActuator ? "pad.twin_buzz" : "pad.twin") : "", this.legendText(pad));
    this.listed = true;
    if (this.tiles.length !== state.who.length || !this.tiles[0]?.isConnected) {
      this.tiles = state.who.map((_, slot) => h("button.pad-tile", { type: "button", onclick: () => { this.slot = slot; this.pick(slot); } },
        h("span.no", { text: slot + 1 }), h("span.name"), h("span.has")));
      this.body.replaceChildren(h("div.pad-tiles", {}, this.tiles));
      this.sig = null;
    }
    if (this.slot == null || this.tiles[this.slot] === undefined || !placeOf(this.slot)[1]) this.slot = plan.ask;
    this.paintTiles();
  }

  legendText(pad) {
    const [ok, back] = yesBack(pad).map((n) => buttonLabel(n, pad));
    return this.odd ? t("pad.legend_odd") : t("pad.legend", { ok, back });
  }

  paintTiles() {
    this.tiles.forEach((tile, slot) => {
      const [who, free] = placeOf(slot), own = this.move?.slot === slot, ok = free || own, color = carOf(slot)?.color || "#888";
      tile.disabled = !ok;
      tile.style.setProperty("--car", color);
      tile.firstChild.style.color = inkOn(color);
      setText(tile.children[1], carName(slot));
      setText(tile.children[2], t(`tile.${own ? "mine" : who === "pad" && !ok ? "taken" : who}`));
      toggle(tile, "at", slot === this.slot);
      if (slot === this.slot) tile.setAttribute("aria-current", "true");
      else tile.removeAttribute("aria-current");
    });
  }

  // nothing to choose yet: why, and the one thing to do about it, which the pad's "yes" does too
  paintWait(why, pad) {
    if (this.sig === why) return;
    this.sig = why;
    this.tiles = [];
    this.wait();
    const system = [t("pad.system"), () => { location.hash = "#/system"; this.close(); }];
    const act = { no_cu: [t("pad.connect"), connectTrack], cu_old: system, no_iface: system }[why], [ok, back] = yesBack(pad).map((n) => buttonLabel(n, pad));
    this.say(t(why === "no_iface" ? "car.why.no_iface" : `pad.${why}`), "", act && !this.odd ? t("pad.legend_act", { ok, act: act[0][0].toLowerCase() + act[0].slice(1), back }) : "");
    this.body.replaceChildren(...(act ? [h("button.btn.primary", { type: "button", onclick: act[1] }, act[0])] : []),
      ...(why === "cu_old" ? [h("a.btn.ghost", { href: GUIDE, target: "_blank", rel: "noopener" }, t("line.why"))] : [])); // (a pad opens no tab)
  }

  paint_confirm() {
    if (this.sig) return;
    this.sig = "confirm";
    this.tiles = [];
    const slot = this.slotAsked, own = this.gone === slot && idle(), [no, yes] = this.answers = [
      h("button.btn", { type: "button", onclick: () => this.go("cars") }, t("confirm.no")),
      h("button.btn", { type: "button", onclick: () => this.take(slot, true) }, t("confirm.yes"))];
    this.say(own ? `${t(`has.${this.taken}`)} ${t("confirm.again")}` : t(`confirm.${this.taken}`, { n: slot + 1 }), "", this.legendText(here(this.pad)));
    this.body.replaceChildren(h("div.pad-answers", {}, no, yes));
    this.paintAnswers();
  }

  paintAnswers() { this.answers.forEach((b, i) => toggle(b, "at", i === this.at)); }

  paint_learn() {
    const moved = this.what === "gas" && hub.learn?.moved;
    if (this.sig !== this.what) {
      this.sig = this.what;
      this.tiles = [];
      this.light = h("span.lamp", { "aria-hidden": "true" });
      this.body.replaceChildren(this.light);
    }
    this.say(t(moved ? "learn.let_go" : `learn.${this.what}`), t("learn.no_stop"));
    toggle(this.light, "on", !!moved);
  }

  paint_done(state, pad) {
    const p = hub.playerFor(this.slot), set = hub.setup(this.pad.id, pad), { slot } = this;
    const words = { gas: gasLabel(set.gas, pad), lane: set.lane.map((n) => buttonLabel(n, pad)).join(" / "), stop: set.estop == null ? "" : buttonLabel(set.estop, pad) };
    this.say(t(set.estop == null ? "done.hint_odd" : "done.hint", words), state.estop ? t("state.stop") : p?.run.released ? "" : t("state.release"));
    if (this.sig) return;
    this.sig = "done";
    this.body.replaceChildren();
    this.later.before(h("button.btn.ghost", { type: "button", onclick: () => { this.close(); openCar(slot, "help"); } }, t("help.title")));
    setText(this.later, "OK");
  }
}
