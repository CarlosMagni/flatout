// Race page, "The cars": one card per car, who drives it and what it is doing. The whole card is a button: it opens the
// car's sheet (views/car.js), where everything about its driver is found. The words come from driving.js.
import { h, inkOn, s, setText, toggle } from "../dom.js";
import { t } from "../i18n.js";
import { carWords } from "../driving.js";
import { carOf, store } from "../store.js";
import { openCar } from "./car.js";
import { GUIDE } from "./firmware.js";

const ICONS = {
  carrera: "M9 3h6M12 3v4.5M10.5 7.5h3A3 3 0 0 1 16.5 10.5v5a3.5 3.5 0 0 1-3.5 3.5h-2a3.5 3.5 0 0 1-3.5-3.5v-5a3 3 0 0 1 3-3zM16.5 11.5h2M12 19v2.5", // the hand throttle: its plunger under the thumb, its lane button, its lead
  pad: "M7 7h10a5 5 0 0 1 5 5v2.5a2.5 2.5 0 0 1-4.6 1.4L16 14H8l-1.4 1.9A2.5 2.5 0 0 1 2 14.5V12a5 5 0 0 1 5-5zM6 11h4M8 9v4M15 11h.01M18 11h.01",
  keys: "M3 7h18v10H3zM6.5 10.5h.01M10 10.5h.01M13.5 10.5h.01M17 10.5h.01M8 14h8",
  computer: "M3 5h18v11H3zM9 20h6M12 16v4",
  program: "M8 7l-5 5 5 5M16 7l5 5-5 5M13.5 5l-3 14",
  screen: "M7 4v16M17 4v16M4.5 9h5M14.5 15h5",
  other: "M6 3h12v18H6zM11 18h2",
  nobody: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM5 20a7 7 0 0 1 14 0",
  open: "M9 6l6 6-6 6",
  play: "M7 4.5l12 7.5-12 7.5z",
  flag: "M5 21V4h13l-3 4.5 3 4.5H5",
  timer: "M12 21a7.5 7.5 0 1 0 0-15 7.5 7.5 0 0 0 0 15zM12 10v4l2.5 1.5M9.5 2.5h5M12 2.5V6",
  ok: "M5 12.5l4.5 4.5L19 7.5",
  no: "M12 5.5v8M12 18h.01",
  ask: "M9 9.2a3 3 0 1 1 4.3 2.7c-.9.5-1.3 1-1.3 2M12 18h.01",
};
export const icon = (name) => s("svg", { class: `icon icon-${name}`, viewBox: "0 0 24 24", "aria-hidden": "true" }, s("path", { d: ICONS[name] }));

// The throttle and the lane button as they are held, for a card and for the sheet. While the car is held back (`cut`) the bar
// shows the hand, in grey, and the number what the car gets: 0
export function Gauge() {
  const fill = h("i"), gas = h("span.gauge-gas"), lane = h("span.gauge-lane", { text: t("sheet.lane") });
  return { el: h("span.gauge", { "aria-hidden": "true" }, h("span.gauge-bar", {}, fill), gas, lane),
    set({ live, lane: down, cut }) {
      fill.style.transform = `translateX(${((live ?? 0) / 15 - 1) * 100}%)`;
      setText(gas, cut ? 0 : live ?? 0);
      toggle(lane, "on", down);
      toggle(this.el, "cut", cut);
    } };
}

class Card {
  constructor(slot) {
    this.slot = slot;
    this.no = h("span.carno", { text: slot + 1 });
    this.name = h("span.car-name");
    this.model = h("span.car-model");
    this.icon = h("span.car-icon");
    this.label = h("span.car-label");
    this.detail = h("span.car-detail");
    this.gauge = Gauge();
    this.state = h("span.car-state");
    this.el = h("button.car-card", { type: "button", onclick: () => openCar(slot) },
      h("span.car-head", {}, this.no, h("span.car-id", {}, this.name, this.model)),
      h("span.car-who", {}, this.icon, h("span.car-words", {}, this.label, this.detail), icon("open")),
      this.gauge.el, this.state);
  }

  paint(state) {
    const w = carWords(this.slot, state);
    this.el.style.setProperty("--car", w.color);
    this.no.style.color = inkOn(w.color);
    const model = carOf(this.slot)?.car || ""; // which real car has this number (Porsche...), as set on the driver
    setText(this.name, w.name);
    setText(this.model, model);
    this.model.title = model;
    setText(this.label, w.label);
    setText(this.detail, w.detail);
    this.detail.title = w.detail;
    if (w.icon !== this.shown) this.icon.replaceChildren(icon(this.shown = w.icon));
    this.gauge.el.hidden = w.live == null;
    this.gauge.set(w);
    setText(this.state, w.text);
    this.state.title = w.text;
    this.state.className = `car-state ${w.tone}`;
    this.state.hidden = !w.text;
    toggle(this.el, "ours", w.live != null);  // RaceLab drives it
    toggle(this.el, "off", !w.on);
    toggle(this.el, "alarm", !!w.player && !w.player.run.here);
    const said = [[t("car.n", { n: this.slot + 1 }), w.name, model].filter(Boolean).join(", "), `${w.label} ${w.detail}`.trim(), w.text].filter(Boolean).join(". ");
    if (said !== this.said) this.el.setAttribute("aria-label", this.said = said);
    if (w.player !== this.player) {  // a hand has just got it
      this.player = w.player;
      if (w.player) { this.el.classList.remove("hello"); void this.el.offsetWidth; this.el.classList.add("hello"); }
    }
  }
}

export class CarsStrip {
  constructor() {
    this.cards = [];
    this.grid = h("div.cars-grid");
    this.old = h("p.cars-old", { hidden: true }, h("span", { text: t("line.cu_old") }), h("a", { href: GUIDE, target: "_blank", rel: "noopener", text: t("line.why") }));
    this.el = h("section.cars", { "aria-labelledby": "cars-title" },
      h("div.cars-head", {}, h("h2", { id: "cars-title", text: t("cars.title") }), this.help = h("span.dim", { text: t("cars.help") })), this.old, this.grid);
    this.timer = setInterval(() => this.paint(), 80); // the gauges, faster than the state
  }

  destroy() { clearInterval(this.timer); }

  paint(state = store.state) {
    if (!state) return;
    toggle(this.el, "hidden", state.link.transport === "none"); // no track yet: the page asks how it is plugged in
    this.old.hidden = state.link.bots_supported !== false;
    toggle(this.help, "hidden", !this.old.hidden);
    for (let slot = this.cards.length; slot < state.who.length; slot++) this.grid.append((this.cards[slot] = new Card(slot)).el);
    this.cards.forEach((card, slot) => {
      const there = slot < state.who.length; // car 7, once on a CU that does not drive it
      toggle(card.el, "hidden", !there);
      if (there) card.paint(state);
    });
  }
}
