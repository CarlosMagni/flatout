// The sheet of one car, opened from its card: who drives it, and everything about that driver (the pad's state, test bar,
// buttons; the computer's settings), what to look at when it does not move, the guide that gives a car its number, and an
// advanced corner. One place for all.
import { h, inkOn, setText, toggle } from "../dom.js";
import { t } from "../i18n.js";
import { KEYBOARDS, SCREEN, buttonLabel, gasLabel, hub, isKeys, isPad, keyLabel, padName } from "../input.js";
import { carWords, hand, idle, keysText, padText, quit, take } from "../driving.js";
import { install, provider } from "../plugins.js";
import { onState, readJson, request, sessionLabel, store, writeJson } from "../store.js";
import { Fader, Segmented, confirmModal, openDrawer, run, toast } from "../ui/components.js";
import { Gauge, icon } from "./cars.js";
import { changeCar, expectNoPad, expectPad, join } from "./hello.js";

let open = null;

export function openCar(slot, page = null) {
  if (document.body.classList.contains("bigscreen")) { // its STOP would be under the sheet: the Race page's is above
    location.hash = "#/race";
    return void setTimeout(() => openCar(slot, page), 100);
  }
  open?.shut();
  open = new CarSheet(slot, page);
}

class CarSheet {
  constructor(slot, page) {
    this.slot = slot;
    this.want = false;    // "game pad" was answered, no pad has it yet
    this.guide = page === "code" ? new Guide(this) : page === "help" ? new Help(this) : null; // the page in front of this one
    this.gauges = [];     // painted with the hands
    this.choices = ["carrera", "pad", "computer"].map((who) => {
      const el = h("button.car-choice", { type: "button", onclick: () => this.choose(who) }, icon(who),
        h("span", {}, h("strong", { text: t(`who.${who}`) }), h("small", { text: t(`who.${who}_help`) })));
      return { who, el };
    });
    this.lock = h("p.note");
    this.block = h("div.car-block");
    this.advanced = h("div.car-advanced");
    this.main = h("div.car-main", {},
      h("h4", { id: "car-question", text: t("who.question") }),
      h("div.car-choices", { role: "group", "aria-labelledby": "car-question" }, this.choices.map((c) => c.el)),
      this.lock, this.block,
      h("details.car-corner", {}, h("summary", { text: t("sheet.advanced") }), this.advanced));
    this.pages = h("div.car-sheet", {}, this.main);
    const w = carWords(slot), no = h("span.carno", { text: slot + 1, style: { color: inkOn(w.color) } });
    this.shut = openDrawer(w.name, this.pages, [], () => this.end());
    const drawer = this.pages.closest(".drawer");
    drawer.style.setProperty("--car", w.color);
    drawer.querySelector("header").prepend(no);
    this.off = onState(() => this.paint());
    this.timer = setInterval(() => this.live(), 80);
    this.paint();
    this.main.querySelector('[aria-pressed="true"]')?.focus();
  }

  end() {
    if (open === this) open = null;
    this.off();
    clearInterval(this.timer);
    this.hideSlider();
    this.guide?.end();
    if (this.want) expectNoPad();
    if (this.asking) hub.stopShow();
  }

  // ------------------------------------------------------------ the answer

  // what may be answered now, and the reason of what may not: [[carrera, pad, computer], text]
  may(w, state) {
    const none = [false, false, false], quiet = idle(state);
    if (state.link.bots_supported === false) return [[true, false, false], "line.cu_old"];
    if (state.link.state !== "connected") return [none, "state.link"];
    if (w.who === "hand" && !w.player) return [[quiet, false, false], "sheet.other"];
    if (quiet) return [[true, true, true], ""];
    if (!w.on) return [none, "car.why.slot_disabled"];
    if (store.state.bots[this.slot]?.driver) return [[false, true, true], "lock.to_carrera"];
    return [[true, false, false], "lock.from_carrera"];
  }

  async choose(who) {
    const { slot } = this, w = carWords(slot);
    if (who === "pad") {
      if ((w.player && w.player.input !== SCREEN) || this.want) return;
      this.sure = await this.sureOf(w);
      if (this.sure === null) return;
      this.want = true;
      expectPad(slot, this.sure, () => { this.want = false; this.paint(); });
      return this.paint();
    }
    this.unwant();
    if (who === "computer") {
      const bots = store.state.plugins?.find((p) => p.id === "bots");
      if (bots?.installing) return toast(t("ext.installing"));
      if (bots && !bots.installed) return void install("bots").catch(() => {}); // its brain comes with an add-on
    }
    if (w.who !== who || !w.on) await hand(slot, who);
    this.paint();
  }

  unwant() {
    if (this.want) expectNoPad();
    this.want = false;
  }

  // the car is the computer's or a program's: asked first. -> true once asked, false when nobody has it, null: no
  async sureOf(w) {
    if (w.who !== "computer" && w.who !== "program") return false;
    const text = t(w.who === "program" ? "confirm.program" : idle() ? "confirm.computer" : "confirm.computer_race", { n: this.slot + 1 });
    return await confirmModal({ title: text, confirmLabel: t("confirm.yes"), cancelLabel: t("confirm.no"), danger: true }) || null;
  }

  async takeWith(input, index = null) {
    const no = await take(this.slot, input, index, this.sure);
    if (no) toast(no, "error");
    if (!this.pages.isConnected) return this.hideSlider();  // closed meanwhile
    this.unwant();
    this.paint();
  }

  // ------------------------------------------------------------ painting

  paint() {
    const state = store.state;
    if (!state || !this.pages.isConnected) return;
    if (this.guide) return this.guide.paint(state);
    const w = this.w = carWords(this.slot, state), p = w.player;
    const at = this.want || p ? "pad" : w.who, [allowed, why] = this.may(w, state);
    this.choices.forEach(({ who, el }, i) => {
      el.hidden = who === "carrera" && this.slot > 5;  // none reaches car 7
      el.disabled = !allowed[i] && who !== at;
      el.setAttribute("aria-pressed", who === at ? "true" : "false");
    });
    setText(this.lock, why ? t(why) : state.estop && w.who !== "carrera" ? t("stop.note") : "");
    this.lock.hidden = !this.lock.textContent;
    // the block of the answer: drawn again when what it shows changes, not ten times a second
    const kind = this.want ? "wait" : !p ? w.who : !p.run.here ? "lost" : isPad(p.input) ? "pad" : isKeys(p.input) ? "keys" : "slider";
    if (kind !== "slider") this.hideSlider();
    const pads = this.want ? hub.known() : [];
    const sig = JSON.stringify([kind, p && [p.input, p.index, p.since, hub.doubled(hub.padOf(p))], idle(state), allowed, pads.map((g) => [g.id, g.index, hub.playerOf(g.id, g.index)?.slot]), this.asking, p && hub.setup(p.input)]);
    if (sig !== this.sig) {
      this.sig = sig;
      this.gauges = [];
      const focused = this.block.contains(document.activeElement);
      // one that a hand drives and that stands: what to look at, a number comes last. Any other: its number
      const page = p && p.run.here && p.input !== SCREEN ? ["help", t("help.title")] : this.slot < 6 && state.link.bots_supported !== false ? ["code", t("sheet.code", { n: this.slot + 1 })] : null;
      this.block.replaceChildren(...this[`draw_${kind}`](w, pads, state).flat().filter(Boolean),
        ...(page ? [h("button.btn.ghost.car-code", { type: "button", onclick: () => this.turn(page[0]) }, page[1])] : []));
      if (focused) this.block.querySelector(".waits, button")?.focus();
      this.advanced.replaceChildren(...this.drawAdvanced(w, allowed).filter(Boolean));
    }
    this.live();
  }

  live() {
    if (!store.state || !this.pages.isConnected) return;
    this.w = carWords(this.slot);
    this.gauges.forEach((g) => g(this.w));
    this.guide?.live(this.w);
  }

  // the state of the hand in words, and what it holds
  hand(name, picture) {
    const chip = h("span.car-state"), gauge = Gauge();
    gauge.el.classList.add("big");
    this.gauges.push((w) => { setText(chip, w.text); chip.className = `car-state ${w.tone}`; gauge.set(w); });
    return h("div.car-hand", {}, h("div.hand-head", {}, icon(picture), h("strong", { text: name }), chip),
      h("p.note", { text: t("sheet.test") }), gauge.el, h("p.note.live", { text: t("sheet.live") }));
  }

  // one control of a pad or a keyboard: what it is now; changed by pressing the new one
  row(p, what, label, text, patch) {
    const waits = this.asking === what, key = isKeys(p.input);
    const change = h(`button.btn${waits ? ".waits" : ""}`, { type: "button", "aria-label": `${t("sheet.set")}, ${t(label)}`, onclick: () => {
      this.asking = what;
      hub.show(p.input, p.index, what, (got) => {
        this.asking = null;
        if (got != null) hub.change(p.input, patch(got));
        this.paint();
      });
      this.paint();
    } }, waits ? t(key ? "sheet.press_key" : "sheet.press_new") : t("sheet.set"));
    return h("div.hand-row", {}, h("span.hand-what", { text: t(label) }), !waits && h("strong", { text }), change);
  }

  leave(p, label) { return h("button.btn.danger", { type: "button", onclick: () => quit(p).then(() => this.paint()) }, t(label)); }

  draw_pad({ player: p }) {
    const pad = hub.padOf(p), set = hub.setup(p.input, pad), stop = set.estop == null ? "?" : t("sheet.stop_hold", { key: buttonLabel(set.estop, pad) });
    return [this.hand(padText(p), "pad"), hub.doubled(pad) && h("p.note", { text: t("pad.double") }),
      h("div.hand-rows", {},
        this.row(p, "gas", "sheet.gas", gasLabel(set.gas, pad), (gas) => ({ gas })),
        this.row(p, "lane", "sheet.lane", set.lane?.map((n) => buttonLabel(n, pad)).join(" / ") || "?", (n) => ({ lane: [n] })),
        this.row(p, "estop", "sheet.stop", stop, (n) => ({ estop: n }))),
      h("div.hand-ways", {}, h("button.btn", { type: "button", onclick: () => { this.shut(); changeCar(p); } }, t("sheet.change_car")), this.leave(p, "sheet.leave"))];
  }

  draw_keys({ player: p }) {
    const set = hub.setup(p.input), sets = Segmented(Object.keys(KEYBOARDS).map((k) => ({ value: k, label: keysText(k) })), p.input,
      (k) => { if (k !== p.input) this.takeWith(k); }, t("sheet.keymode"));
    return [this.hand(t("who.keys", { keys: keysText(p.input) }), "keys"), sets.el,
      h("div.hand-rows", {},
        this.row(p, "up", "sheet.gas", keyLabel(set.up), (up) => ({ up })),
        set.mode === "updown" && this.row(p, "down", "sheet.key_down", keyLabel(set.down), (down) => ({ down })),
        this.row(p, "lane", "sheet.lane", keyLabel(set.lane), (lane) => ({ lane })),
        h("div.hand-row", {}, h("span.hand-what", { text: t("sheet.stop") }), h("strong", { text: document.documentElement.lang === "fr" ? "Échap" : "Esc" }))),
      h("div.hand-ways", {}, this.leave(p, "sheet.leave_keys"))];
  }

  // no pad has it yet: the next one pressed, one that is there (it may leave another car for this one), or a keyboard
  draw_wait(w, pads) {
    const about = (g) => [padName(g.id), hub.twin(g) && t("pad.number", { k: hub.twin(g) }), hub.playerOf(g.id, g.index) && t("sheet.has_car", { n: hub.playerOf(g.id, g.index).slot + 1 })];
    return [h("p.car-line", { text: t(navigator.getGamepads ? "pad.none" : "pad.unseen") }),
      pads.length && h("div.hand-rows", {}, h("p.note", { text: t("sheet.connected") }), pads.map((g) => h("div.hand-row", {}, icon("pad"),
        h("strong", { text: about(g).filter(Boolean).join(" · ") }),
        h("button.btn", { type: "button", onclick: () => { this.unwant(); join({ id: g.id, index: g.index }, this.slot, this.sure).then(() => this.paint()); } }, t("sheet.give"))))),
      h("p.note", { text: t("pad.or_keys") }),
      h("div.hand-ways", {}, Object.keys(KEYBOARDS).map((k) => h("button.btn", { type: "button", onclick: () => this.takeWith(k) }, icon("keys"), t("who.keys", { keys: keysText(k) }))))];
  }

  draw_lost({ player: p }, _, state) {
    const other = h("button.btn", { type: "button", onclick: () => { this.want = true; this.sure = false; expectPad(this.slot, false, () => { this.want = false; this.paint(); }); this.paint(); } }, t("lost.other"));
    return [h("p.car-line.caution", { text: t("state.lost") }), h("p.car-line", { text: t("lost.help") }),
      h("div.hand-ways", {}, other, idle(state) && this.slot < 6 && h("button.btn", { type: "button", onclick: () => quit(p).then(() => this.paint()) }, t("lost.carrera"))),
      !idle(state) && h("p.note", { text: t("lost.session") })];
  }

  draw_computer(w, _, state) {
    const words = provider("bots.profile"), level = words?.short(state.bots[this.slot]), doing = h("p.car-line");
    this.gauges.push((now) => setText(doing, now.text));
    return [level && h("p.car-line", { text: t("sheet.level", { level }) }), doing,
      h("div.hand-ways", {},
        words && h("button.btn", { type: "button", onclick: () => { this.shut(); words.open(this.slot, store.state.bots[this.slot]?.profile); } }, t("sheet.computer_settings")),
        idle(state) && h("button.btn", { type: "button", onclick: () => this.practice() }, t("sheet.practice")))];
  }

  async practice() {
    try {
      await run("race.setup", { settings: { type: "practice", title: sessionLabel("practice") } });
      await run("race.start");
      this.shut();
    } catch { /* toast already shown */ }
  }

  draw_carrera() { return []; }
  draw_hand() { return []; }  // another screen: the lock line says it
  draw_program({ detail }) { return [h("p.car-line", { text: `${t("who.program")}${detail ? ` · ${detail}` : ""}` })]; }
  draw_nobody(w, _, state) { return [h("p.car-line", { text: w.text }), !idle(state) && this.slot < 6 && h("p.note", { text: t("lost.session") })]; }
  draw_slider() {
    const slider = new Slider();
    this.gauges.push((w) => slider.follow(w));
    return [slider.el, h("p.note.live", { text: t("sheet.live") })];
  }

  // ------------------------------------------------------------ the advanced corner

  drawAdvanced(w, allowed) {
    const p = w.player, set = p && hub.setup(p.input, hub.padOf(p)), may = allowed[1], slides = p?.input === SCREEN, words = provider("bots.profile");
    const range = (label, prop, min, max, step, text) => {
      const val = h("span.range-val", { text: text(set[prop]) });
      const input = h("input", { type: "range", min, max, step, value: set[prop], "aria-label": t(label) });
      input.addEventListener("input", () => { setText(val, text(Number(input.value))); });
      input.addEventListener("change", () => hub.change(p.input, { [prop]: Number(input.value) }));
      return h("div.hand-row", {}, h("span.hand-what", { text: t(label) }), input, val);
    };
    const own = !p || slides ? [w.who === "computer" && words && h("p.note", { text: words.text(store.state.bots[this.slot]?.profile) })] : isKeys(p.input)
      ? [range("sheet.ramp", "ramp", 100, 1500, 50, (v) => `${v} ms`),
        h("div.hand-row", {}, h("span.hand-what", { text: t("sheet.keymode") }), Segmented([{ value: "hold", label: t("sheet.keys_one") }, { value: "updown", label: t("sheet.keys_two") }], set.mode,
          (mode) => { hub.change(p.input, { mode }); this.paint(); }, t("sheet.keymode")).el)]
      : [range("sheet.deadzone", "deadzone", 0, 0.4, 0.01, (v) => `${Math.round(v * 100)} %`), range("sheet.curve", "curve", 0.6, 2, 0.1, (v) => v.toFixed(1))];
    return [...own,
      h("button.btn", { type: "button", disabled: !may || slides, onclick: async () => {
        const sure = await this.sureOf(this.w);
        if (sure === null) return;
        this.sure = sure;
        this.takeWith(SCREEN);
      } }, icon("screen"), t("sheet.slider")),
      h("button.btn", { type: "button", disabled: !may || w.who === "program", onclick: () => { this.unwant(); hand(this.slot, "program").then(() => this.paint()); } }, icon("program"), t("sheet.program"))];
  }

  // the on-screen slider drives as long as it is on screen
  hideSlider() {
    const p = hub.playerFor(this.slot);
    if (p?.input === SCREEN) quit(p);
  }

  // another page in front of this one, or back to it (null)
  turn(page) {
    this.unwant();
    this.hideSlider();
    this.guide?.end();
    this.guide = page === "code" ? new Guide(this) : page === "help" ? new Help(this) : null;
    if (!this.guide) {
      this.sig = null;
      this.pages.replaceChildren(this.main);
    }
    this.paint();
  }
}

// ------------------------------------------------------------ the on-screen slider

// A hand like the others (input.js), which drives while the sheet is open; it only does not come back to 0 by itself.
class Slider {
  constructor() {
    const limit = store.meta?.safety?.confirm_throttle_above ?? 12;
    this.fader = Fader({ limit, onChange: (v) => { hub.slider.value = v; } });
    this.fader.el.setAttribute("aria-label", t("sheet.gas"));
    this.fader.zero.setAttribute("aria-label", t("sheet.zero"));
    this.gas = h("strong.slider-gas", { text: "0" });
    const press = (on) => () => { hub.slider.lane = on; toggle(lane, "on", on); };
    const lane = h("button.btn.slider-lane", { type: "button", onpointerdown: press(true), onpointerup: press(false), onpointercancel: press(false), onpointerleave: press(false), onblur: press(false),
      onkeydown: (ev) => { if (ev.key === " " || ev.key === "Enter") { ev.preventDefault(); press(true)(); } }, onkeyup: press(false) }, t("sheet.lane"));
    this.unlock = h("button.btn", { type: "button", "aria-pressed": "false", onclick: () => this.toggleUnlock() }, t("sheet.unlock"));
    this.el = h("div.car-slider", {}, h("div.fader-col", {}, this.fader.el, this.fader.zero), h("div", {}, this.gas, lane, this.unlock));
    this.zero = () => { press(false)(); this.fader.set(0); hub.slider.value = 0; };
  }

  // the car was let go (window behind, page hidden, STOP, a link lost): at 0, even with the mouse still on it, and it stays there
  follow({ player, live }) {
    const off = !player?.run.released || store.state.link.state !== "connected";
    this.fader.setMode(off ? "disabled" : "edit");
    if (off) this.zero();
    setText(this.gas, off ? 0 : live);
  }

  async toggleUnlock() {
    const on = !this.fader.unlocked;
    if (on && !await confirmModal({ title: t("sheet.unlock_title"), text: t("sheet.unlock_text"), confirmLabel: t("sheet.unlock"), danger: true })) return;
    this.fader.setUnlocked(on);
    if (!on && this.fader.value > 12) this.zero();
    this.unlock.setAttribute("aria-pressed", String(on));
    toggle(this.unlock, "on", on);
  }
}

// ------------------------------------------------------------ "the car does not move"

// What holds a car, the likeliest first. What RaceLab knows it says, as it is now; the rest it asks. A number comes last: a
// car just off its slot does not need one.
class Help {
  constructor(sheet) {
    this.sheet = sheet;
    this.felt = false;  // its trigger has moved the bar since this page is open
    const { slot } = sheet;
    this.gauge = Gauge();
    this.gauge.el.classList.add("big");
    this.list = h("ul.checks", { "aria-live": "polite" });
    this.title = h("h4", { text: t("help.title"), tabindex: -1 });
    this.el = h("div.car-help", {}, this.title, this.list,
      slot < 6 && h("div.car-last", {}, h("p.note", { text: t("help.number") }),
        h("button.btn", { type: "button", onclick: () => sheet.turn("code") }, t("sheet.code", { n: slot + 1 }))),
      h("button.btn.ghost", { type: "button", onclick: () => sheet.turn(null) }, t("common.back")));
  }

  end() {}

  paint(state) {
    const { slot, pages } = this.sheet, p = hub.playerFor(slot), linked = state.link.state === "connected", lights = state.bots[slot]?.gate === "lights";
    const over = ["idle", "finished"].includes(state.session.state); // no session: nothing will put the lights out by itself
    const rows = [
      linked ? null : ["no", "state.link"],
      state.estop ? ["no", "help.stop_on"] : ["ok", "help.stop_off"],
      linked ? (lights ? ["no", over ? "help.lights_on" : "state.grid_wait"] : ["ok", "help.lights_off"]) : null,
      p && !p.run.here ? ["no", "state.lost"] : this.felt ? ["ok", "help.gas_ok"] : ["ask", "help.gas"],
      ["ask", "help.slot"],
      ["ask", "help.rails"],
    ].filter(Boolean), sig = JSON.stringify(rows);
    if (sig !== this.sig) {
      this.sig = sig;
      this.list.replaceChildren(...rows.map(([mark, key]) => h(`li.${mark}`, {}, icon(mark), h("div", {}, t(key),
        key.startsWith("help.gas") && this.gauge.el,
        key === "help.lights_on" && h("button.btn", { type: "button", onclick: () => run("cu.press", { button: "pace" }).catch(() => {}) }, t("race.act.free"))))));
    }
    if (this.el.isConnected) return;
    pages.replaceChildren(this.el);
    this.title.focus();  // no button: "give the number" is not the first thing to do
  }

  live(w) {
    this.gauge.set(w);
    if (this.felt || !w.live) return;
    this.felt = true;
    this.paint(store.state);
  }
}

// ------------------------------------------------------------ giving a car its number

// The CU's own procedure: CODE, then the lane button of the controller whose number the car must take, every throttle at 0.
// CODE goes out once: a second one while the CU still waits would make a car that drives by itself. ESC goes out once too,
// and only while it waits: later, it would send the pace car out. After the lane button the CU cuts the rails for a moment,
// and with them its own link when it is reached by radio. Whenever nobody knows what the CU has heard (an answer that did
// not come, a cut, a page loaded again), nothing is sent: a person looks at its lights, which RaceLab does not see.
const CODE_OUT = "racelab.code";
let codeOut = false;
function doubt(on) {
  codeOut = on;
  writeJson(CODE_OUT, on || null);
}

export class Guide {
  constructor(sheet) {
    this.sheet = sheet;
    this.slot = sheet.slot;
    this.step = 1;
    this.again = codeOut || readJson(CODE_OUT, false); // the CU may still wait since the last time: look at it first
    this.waits = false;   // it has CODE, no lane button was pressed yet
  }

  end() {
    if (this.waits) request("cu.press", { button: "pace" }).then(() => doubt(false), () => {});
    this.waits = false;
  }

  go(step, again = false) {
    if (this.sheet.guide !== this) return;  // closed before the CU answered
    Object.assign(this, { step, again });
    this.paint(store.state);
  }

  async start(button) {
    button.disabled = true;
    this.waits = true;    // before anything else: closed before the answer, ESC follows it
    doubt(true);
    try { await run("cu.press", { button: "code" }); } catch (e) {
      this.waits = false;
      if (e.code === "link") doubt(false);  // refused: it never went out
      return this.go(1, codeOut);
    }
    this.go(3);
  }

  pressed() {
    this.waits = false;
    doubt(false);
    this.go(4);
  }

  // a person has looked at the CU, or seen the car drive
  sure(then) {
    doubt(false);
    then();
  }

  paint(state) {
    const w = carWords(this.slot, state), p = w.player, byHand = p ? p.run.here && p.input !== SCREEN : w.who === "carrera";
    // (its link lost, the CU hears nothing: what is pressed meanwhile must not reach it later)
    const blocked = state.link.state !== "connected" ? (this.step > 2 ? "code.cut" : "state.link") : !idle(state) ? "code.blocked_session" : state.estop ? "code.blocked_stop" : !byHand ? "code.need_hand" : null;
    const sig = JSON.stringify([blocked, this.step, this.again, w.label, w.detail]);
    if (sig === this.sig && this.el.isConnected) return;
    this.sig = sig;
    this.gauge = null;
    if (blocked === "code.cut") doubt(true);
    const act = (label, fn, cls = "primary") => h(`button.btn.lg.${cls}`, { type: "button", onclick: (ev) => fn(ev.currentTarget) }, t(label));
    const set = p && hub.setup(p.input, hub.padOf(p));
    const lane = !p ? t("code.lane_carrera", { n: this.slot + 1 }) : isKeys(p.input) ? keyLabel(set.lane) : buttonLabel(set.lane?.[0] ?? 0, hub.padOf(p));
    let body;
    if (blocked) body = [h("p.code-line", { text: t(blocked) })];
    else if (this.step === 1) body = [this.again && h("p.code-line.caution", { text: t("code.again") }), h("p.code-line", { text: t("code.1") }), act("code.ok", () => this.sure(() => this.go(2)))];
    else if (this.step === 2) body = [h("p.code-line", { text: t("code.2") }), act("code.start", (b) => this.start(b))];
    else if (this.step === 3) {
      this.lamp = h("span.lamp.big", { "aria-hidden": "true" });
      body = [h("p.code-line", { text: t("code.3", { lane }) }), this.lamp, !p && act("code.pressed", () => this.pressed()), h("p.note", { text: t("code.3_help") })];
    } else {
      if (p) (this.gauge = Gauge()).el.classList.add("big");
      body = [h("p.code-line", { text: t("code.check") }), this.gauge?.el,
        h("div.hand-ways", {}, act("code.yes", () => this.sure(() => this.sheet.turn(null))), act("code.retry", () => this.go(1, true), "sm"))];
    }
    const at = Math.min(3, this.step);
    this.el = h("div.code-guide", {},
      h("h4", { text: t("sheet.code", { n: this.slot + 1 }) }),
      !blocked && h("div.code-dots", { role: "img", "aria-label": t("code.step", { k: at }) }, [1, 2, 3].map((k) => h(`i${k === at ? ".on" : k < at ? ".done" : ""}`, { text: k }))),
      ...body.filter(Boolean),
      blocked !== "code.cut" && h("button.btn.ghost", { type: "button", onclick: () => this.sheet.turn(null) }, t(blocked ? "common.close" : "common.cancel")));
    this.sheet.pages.replaceChildren(this.el);
    this.el.querySelector(".btn.lg")?.focus();
  }

  live(w) {
    this.gauge?.set(w);
    if (this.step !== 3 || !this.lamp?.isConnected || !w.player?.run.released) return;
    toggle(this.lamp, "on", w.lane);
    if (w.lane && !w.live) this.down = true;
    else if (this.down && !w.lane) { this.down = false; this.pressed(); }  // pressed and let go: the CU has read it
  }
}
