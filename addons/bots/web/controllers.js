// Bots plugin, Settings: the players, one line each (slot settings.under.bots, under the Bots switch): their car, what
// their hand does, and what is wrong in plain words. Reading the pads and what goes out to the cars is the core's
// (input.js, app.js); while this card is on screen, a press on a pad nobody has makes a new player.
import { GATE_LABEL, IDLE_STATES, h, inkOn, s, setText, toggle } from "/ui/js/dom.js";
import { t } from "/ui/js/i18n.js";
import { botSlots, botsUnavailable, carOf, driverOn, store } from "/ui/js/store.js";
import { Choice, Segmented } from "/ui/js/ui/components.js";
import { KEYBOARDS, buttonLabel, hub, isDown, keyLabel, padName } from "/ui/js/input.js";

const ICONS = {
  pad: "M7 7h10a5 5 0 0 1 5 5v2.5a2.5 2.5 0 0 1-4.6 1.4L16 14H8l-1.4 1.9A2.5 2.5 0 0 1 2 14.5V12a5 5 0 0 1 5-5zM6 11h4M8 9v4M15 11h.01M18 11h.01",
  keys: "M3 7h18v10H3zM6.5 10.5h.01M10 10.5h.01M13.5 10.5h.01M17 10.5h.01M8 14h8",
  gear: "M4 8h9M17 8h3M4 16h3M11 16h9M15 6v4M9 14v4",
};
const icon = (name) => s("svg", { class: "in-icon", viewBox: "0 0 24 24", "aria-hidden": "true" }, s("path", { d: ICONS[name] }));
const isKeys = (input) => input in KEYBOARDS;
export const inputIcon = (input) => icon(isKeys(input) ? "keys" : "pad");
export function inputName(input) {
  if (!isKeys(input)) return padName(input);
  const { up, lane } = hub.setup(input);
  return `${t("bots.ctl.keyboard")} ${keyLabel(up)} ${keyLabel(lane)}`;
}

export function controllers() {
  const c = new PlayersCard();
  return { el: c.el, update: () => c.paint(), destroy: () => c.destroy() };
}

// What keeps the car from following the hand: [text key, may the card take the car?], null = nothing
function trouble(p, state, live) {
  const b = state.bots?.[p.slot], idle = IDLE_STATES.has(state.session.state);
  if (!p.run.here) return ["away"];
  if (p.run.learn) return ["learn"];
  if (p.slot == null) return ["no_car"];
  if (!b) return ["no_such_car"];
  if (hub.players.some((q) => q !== p && q.slot === p.slot && q.run.here)) return ["shared"];
  if (b.driver === "profile") return ["computer", true];
  if (b.driver === "api") return ["program", true];
  if (!b.driver && !idle) return ["session"];
  if (!b.driver) return driverOn(p.slot) ? ["press"] : ["driver_off", true];
  if (b.manual_by && b.manual_by !== store.client) return ["elsewhere"];
  return live && !p.run.released ? ["release"] : null;
}

class PlayersCard {
  constructor() {
    this.rows = new Map(); // player -> its row
    this.note = h("p.warn-line", { hidden: true });
    this.list = h("div.pl-list", { "aria-live": "polite", "aria-relevant": "additions" });
    this.joinText = h("p.pl-join-text");
    this.joinSub = h("p.note", { text: t("bots.ctl.join_sub") });
    this.keyboards = Object.keys(KEYBOARDS).map((input) => ({ input, name: h("span"),
      el: h("button.btn", { type: "button", onclick: () => hub.add(input) }) }));
    this.keyboards.forEach((k) => k.el.append(icon("keys"), k.name));
    this.join = h("div.pl-join", {}, icon("pad"), h("div", {}, this.joinText, this.joinSub),
      h("div.pl-keys", {}, this.keyboards.map((k) => k.el)));
    const legend = [["R2 / RT", "gas"], ["\u2715 \u25a1 / A X", "lane"], ["Options / Menu, 1 s", "stop"]];
    this.el = h("div.ext-sub.players", {}, h("h3", { text: t("bots.ctl.panel") }), this.note, this.list, this.join,
      h("dl.pl-legend", {}, legend.map(([key, what]) => h("div", {}, h("dt", { text: key }), h("dd", { text: t(`bots.ctl.legend.${what}`) })))),
      h("p.note", { text: t("bots.ctl.note") }));
    this.timer = setInterval(() => this.paint(), 80); // the gauges, faster than the state
  }

  destroy() {
    clearInterval(this.timer);
    this.endCapture?.();
    hub.open = false;
  }

  paint() {
    const { state } = store; // the timer goes on with the bots off: nobody joins then
    if (!state) return;
    const why = botsUnavailable(state);
    const drivable = store.online && state.mode === "advanced" && state.link.state === "connected" && !why;
    const live = drivable && !state.estop && document.hasFocus();
    hub.open = drivable;
    this.note.hidden = live;
    setText(this.note, why ? t("mode.advanced_unavailable", { why }) : !drivable ? t("bots.ctl.offline")
      : t(state.estop ? "bots.ctl.stopped" : "ctl.no_focus"));

    for (const [p, row] of this.rows) if (!hub.players.includes(p)) { row.el.remove(); this.rows.delete(p); }
    for (const p of hub.players) {
      if (!this.rows.has(p)) {
        const row = new Row(p, this);
        this.rows.set(p, row);
        this.list.append(row.el);
      }
      this.rows.get(p).paint(state, live);
    }
    const playing = hub.players.filter((p) => p.run.here && p.slot != null).length;
    const full = playing >= botSlots();
    this.join.hidden = !drivable;
    this.joinSub.hidden = playing > 0;
    setText(this.joinText, t(full ? "bots.ctl.join_full" : playing ? "bots.ctl.join_more" : "bots.ctl.join_first"));
    for (const { input, name, el } of this.keyboards) {
      el.hidden = full || hub.players.some((p) => p.input === input);
      setText(name, inputName(input));
    }
  }

  // The next key pressed, or the next button of the player's pad, goes to `cb`. Escape (which stays the E-STOP) or 6 s
  // without one: nothing changes.
  capture(btn, p, cb) {
    this.endCapture?.();
    const button = () => hub.padOf(p)?.buttons.findIndex(isDown) ?? -1;
    const onKey = (ev) => {
      if (ev.code !== "Escape") { ev.preventDefault(); ev.stopPropagation(); }
      this.endCapture();
      if (ev.code !== "Escape" && isKeys(p.input)) cb(ev.code);
    };
    const poll = setInterval(() => { if (button() >= 0) { const n = button(); this.endCapture(); cb(n); } }, 40);
    const late = setTimeout(() => this.endCapture(), 6000);
    addEventListener("keydown", onKey, true);
    this.capturing = btn;
    this.endCapture = () => {
      removeEventListener("keydown", onKey, true);
      clearInterval(poll);
      clearTimeout(late);
      this.capturing = this.endCapture = null;
    };
  }
}

class Row {
  constructor(p, card) {
    this.p = p;
    this.card = card;
    this.fresh = []; // the settings' texts, painted with the rest
    this.no = h("span.pl-no");
    this.name = h("span.pl-name");
    this.input = h("span");
    this.ok = h("span.pl-ok");
    this.lane = h("span.pl-lane", { text: t("bots.ctl.lane_light"), "aria-hidden": "true" });
    this.gas = h("span.pl-gas", { "aria-hidden": "true" });
    this.fill = h("i");
    this.bar = h("div.pl-bar", { role: "meter", "aria-label": t("bots.gas"), "aria-valuemin": 0, "aria-valuemax": 15 }, this.fill);
    this.why = h("span");
    this.take = h("button.btn", { type: "button", text: t("bots.ctl.take"), onclick: () => hub.sinks.claim(p.slot, true) });
    this.trouble = h("div.pl-trouble", {}, this.why, this.take);
    this.gear = h("summary", { title: t("bot.settings") }, icon("gear"));
    this.more = h("details", { ontoggle: () => this.refresh() }, this.gear, h("div.pl-settings", {}, this.settings()));
    this.el = h("section.pl", { role: "group" }, this.no,
      h("div.pl-who", {}, this.name, h("span.pl-input", { title: p.input }, inputIcon(p.input), this.input, this.ok)),
      this.lane, this.gas, this.bar, this.trouble, this.more);
  }

  paint(state, live) {
    const { p } = this, r = p.run, car = p.slot == null ? null : carOf(p.slot), color = car?.color || "#30333a";
    const bad = trouble(p, state, live), gate = !bad && live && state.bots[p.slot].gate;
    this.el.style.setProperty("--car", color);
    this.no.style.color = inkOn(color);
    setText(this.no, p.slot == null ? "?" : p.slot + 1);
    setText(this.name, car?.name || t("bots.ctl.new_player"));
    setText(this.input, inputName(p.input));
    const who = `${this.name.textContent}, ${this.input.textContent}`;
    this.el.setAttribute("aria-label", who);
    this.gear.setAttribute("aria-label", `${t("bot.settings")}, ${who}`);
    setText(this.ok, bad || !live ? "" : gate ? GATE_LABEL[gate] || gate : t("bots.ctl.ready"));
    toggle(this.ok, "wait", !!gate);
    this.trouble.hidden = !bad;
    if (bad) setText(this.why, t(`bots.ctl.bad.${bad[0]}`, { n: p.slot + 1 }));
    this.take.hidden = !bad?.[1];
    toggle(this.el, "cut", !!bad || !live);
    toggle(this.lane, "on", r.lane);
    setText(this.gas, r.live);
    this.bar.setAttribute("aria-valuenow", r.live);
    this.fill.style.transform = `translateX(${(r.live / 15 - 1) * 100}%)`;
    if (bad?.[0] === "no_car" && !this.asked) this.more.open = true; // which car? once: it may be folded back
    this.asked = bad?.[0] === "no_car";
    this.refresh();
  }

  refresh() { if (this.more.open) this.fresh.forEach((f) => f()); }

  // ------------------------------------------------------------ settings, kept for this kind of pad (or this keyboard)

  settings() {
    const { p } = this, set = () => hub.setup(p.input, hub.padOf(p)), change = (patch) => hub.change(p.input, patch);
    const line = (key, ...controls) => h("div.ctl-row", {}, h("span.ctl-label", { text: t(key) }), controls);
    const button = (text, onclick) => {
      const b = h("button.btn.ctl-capture", { type: "button", onclick });
      this.fresh.push(() => setText(b, this.card.capturing === b ? t(isKeys(p.input) ? "bots.ctl.press_key" : "bots.ctl.press_btn") : text()));
      return b;
    };
    const captured = (text, patch) => {
      const b = button(text, () => this.card.capture(b, p, (hit) => change(patch(hit))));
      return b;
    };
    const slider = (key, prop, min, max, step, fmt) => {
      const val = h("span.ctl-val", { text: fmt(set()[prop]) });
      const input = h("input.ctl-range", { type: "range", min, max, step, value: set()[prop], "aria-label": t(key) });
      input.addEventListener("input", () => { change({ [prop]: Number(input.value) }); setText(val, fmt(input.value)); });
      return line(key, input, val);
    };

    const cars = Choice([], { label: t("garage.car"), onChange: (v) => hub.setCar(p, Number(v)) });
    let sig = "";
    this.fresh.push(() => {
      const list = Array.from({ length: botSlots() }, (_, n) => ({ value: n, label: String(n + 1), title: carOf(n)?.name }));
      const now = JSON.stringify([list, list.map((o) => carOf(o.value)?.color), p.slot]);
      if (now === sig) return;
      sig = now;
      cars.setOptions(list);
      cars.value = p.slot ?? "";
      [...cars.el.children].forEach((b, n) => b.style.setProperty("--car", carOf(n)?.color || "#30333a"));
    });
    const leave = h("button.btn.danger", { type: "button", text: t("bots.ctl.leave"), onclick: () => hub.remove(p) });

    if (isKeys(p.input)) {
      const mode = Segmented(["hold", "updown"].map((value) => ({ value, label: t(`bots.ctl.km_${value}`) })), set().mode,
        (v) => { change({ mode: v }); mode.set(v); }, t("bots.ctl.keymode"));
      const key = (prop) => line(`bots.ctl.${prop}`, captured(() => keyLabel(set()[prop]), (code) => ({ [prop]: code })));
      const down = key("down");
      this.fresh.push(() => { down.hidden = set().mode !== "updown"; });
      return [line("garage.car", cars.el), key("up"), down, key("lane"), line("bots.ctl.keymode", mode.el),
        slider("bots.ctl.ramp", "ramp", 100, 1500, 50, (v) => `${v} ms`), leave];
    }
    const names = (list) => list.map((n) => buttonLabel(n, hub.padOf(p))).join(" \u00b7 ");
    const gas = () => { const g = set().gas; return !g ? "?" : g.button != null ? names([g.button]) : t("bots.ctl.axis", { n: g.axis + 1 }); };
    return [line("garage.car", cars.el),
      line("bots.ctl.up", button(() => (p.run.learn ? t("bots.ctl.learning") : gas()), () => hub.learn(p))),
      line("bots.ctl.lane", captured(() => names(set().lane), (n) => ({ lane: [n] }))),
      line("bots.ctl.estop", captured(() => names([set().estop]), (n) => ({ estop: n }))),
      slider("bots.ctl.deadzone", "deadzone", 0, 0.4, 0.01, (v) => `${Math.round(v * 100)}%`),
      slider("bots.ctl.curve", "curve", 0.6, 2, 0.1, (v) => Number(v).toFixed(1)), leave];
  }
}
