// Race screen: session, live timing, track map (simulator); the plugins' panels (bots...) below the timing.
import { STATE_CHIP, STATE_LABEL, clock, gap, h, inkOn, lapTime, s, setText, toggle, wallTime } from "../dom.js";
import { logText, t } from "../i18n.js";
import { carOf, onEvent, request, sessionCounter, sessionInfo, sessionLabel, sessionTitle, store, typeBeside } from "../store.js";
import { FuelGauge, fillConnectors, Lights, confirmModal, run } from "../ui/components.js";
import { ConnectChooser } from "./connect.js";
import { CarsStrip, icon } from "./cars.js";
import { carName } from "../driving.js";
import { along, drawTrack } from "./track-draw.js";
import { mountSlot } from "../plugins.js";

const QUICK_RACE_LAPS = 10;
const QUICK_QUALIFYING_MIN = 5;

export class RaceView {
  constructor(root) {
    this.root = root;
    this.rows = new Map();
    this.lastLaps = new Map();
    this.off = [];
    this.build();
    this.off.push(onEvent("*", (data, name) => this.onEvent(name, data)));
    // new track shape (connector or virtual CU): the map is redrawn
    this.off.push(onEvent("track", (data) => {
      if (store.meta) store.meta.track = data.geometry;
      this.track = null;
      plans.clear(); // the layout in use may have been saved again
      this.mapBox.querySelector(".trackmap").replaceChildren();
    }));
  }

  destroy() {
    this.off.forEach((f) => f());
    this.cars.destroy();
    this.slot.destroy();
  }

  build() {
    // session bar
    this.title = h("div.session-title");
    this.typeLabel = h("div.eyebrow");
    this.stateChip = h("span.chip");
    this.subInfo = h("span.dim");
    this.counterValue = h("div.value");
    this.counterLabel = h("div.eyebrow");
    this.lights = Lights();
    this.clockValue = h("div.value");
    this.clockBox = h("div.clock", {}, h("div.eyebrow", { text: t("race.elapsed") }), this.clockValue);
    this.actions = h("div.session-actions");
    this.bar = h("section.panel.session-bar", {},
      h("div", {}, this.typeLabel, this.title, h("div.session-sub", {}, this.stateChip, this.subInfo)),
      h("div.counter", {}, this.counterValue, this.counterLabel),
      this.lights.el,
      this.clockBox,
      this.actions);

    // timing
    this.head = h("div.trow.head", {},
      h("div.pos", { text: t("race.col.pos") }), h("div", { text: t("race.col.driver") }), h("div.r", { text: t("race.col.laps") }),
      h("div.r", { text: t("race.col.last") }), h("div.r", { text: t("race.col.best") }), h("div.r.gapcol", { text: t("race.col.gap") }),
      h("div.r", { text: t("race.col.int") }), h("div.r", { text: t("race.col.fuel") }));
    this.tbody = h("div");
    this.startBox = h("div.start.hidden");
    this.chooser = new ConnectChooser();
    this.welcome = h("div.welcome.hidden", {},
      h("h3", { text: t("race.welcome.title") }),
      h("p", { text: t("race.welcome.text") }),
      this.chooser.el);
    this.timing = h("section.panel.timing", {}, this.head, this.tbody, this.startBox, this.welcome);

    // right column
    this.bestValue = h("div.value");
    this.bestWho = h("div.who-line");
    this.best = h("section.panel.best", {}, h("div.eyebrow", { text: t("race.best_lap") }), this.bestValue, this.bestWho);
    this.mapSource = h("span.chip");
    this.mapConnectors = h("span.connector-chips");
    this.mapBox = h("section.panel.hidden", {},
      h("div.panel-head", {}, h("h2", { text: t("race.track") }), h("span.spacer"), this.mapConnectors, this.mapSource),
      h("div.trackmap"));
    this.feed = h("ul.feed");
    this.feedBox = h("section.panel", {}, h("div.panel-head", {}, h("h2", { text: t("race.feed") })), this.feed);
    this.side = h("aside.side", {}, this.best, this.mapBox, this.feedBox);

    this.shortBanner = h("div.short-banner", { hidden: true }, t("race.short_banner"));
    // the cars and who drives them, then what the plugins add: below the timing, in the grid's "cars" area
    this.cars = new CarsStrip();
    const pluginPanels = h("div.plugin-panels");
    this.slot = mountSlot("race.panels", pluginPanels);
    this.grid = h("div.race-grid", {}, this.timing, h("div.cars-area", {}, this.cars.el, pluginPanels), this.side);
    this.root.append(h("div.race", {}, this.shortBanner, this.bar, this.grid));

    this.fillFeed();
  }

  hello() {
    this.track = null;
    plans.clear();
    this.mapBox.querySelector(".trackmap").replaceChildren();
    this.fillFeed();
  }

  fillFeed() {
    this.feed.replaceChildren();
    const entries = (store.log || []).slice(-15);
    if (!entries.length) this.feed.append(h("li.none", { text: t("race.feed_empty") }));
    for (const entry of entries) this.addFeed(logText(entry), entry.level, entry.t);
  }

  // ------------------------------------------------------------ update

  update(state) {
    const sess = state.session;
    this.state = state;
    this.updateBar(state, sess);
    this.updateTiming(state, sess);
    this.updateBest(state, sess);
    this.updateMap(state);
    this.cars.paint(state);
    toggle(this.grid, "quiet", sess.state === "idle" && state.link.transport !== "none"); // the cars come first then
    this.slot.update(state);
  }

  updateBar(state, sess) {
    const type = sessionInfo(sess.type);
    const idle = sess.state === "idle", title = sessionTitle(sess.title, sess.type);
    toggle(this.bar, "idle", idle); // nothing to count yet: no empty lap counter, no clock at zero
    setText(this.typeLabel, idle ? "" : typeBeside(title, sess.type));
    setText(this.title, idle ? t(state.link.state === "connected" ? "race.idle_title" : "race.idle_no_cu") : title);
    const shorted = (state.cu?.phase ?? 0) >= 10;
    this.stateChip.className = `chip ${STATE_CHIP[sess.state] || ""}`;
    setText(this.stateChip, shorted ? t("state.short_circuit")
      : sess.false_start ? t("state.false_start") : STATE_LABEL[sess.state] || sess.state);
    if (sess.false_start || shorted) this.stateChip.className = "chip stop";
    toggle(this.stateChip, "hidden", idle && !shorted); // the title says it
    this.shortBanner.hidden = !shorted;

    const running = state.cars.filter((c) => c.enabled && !c.eliminated).length;
    setText(this.subInfo, type?.ends_on === "last_car" && sess.state !== "idle" ? t("race.on_track", { n: running }) : "");

    const counter = sessionCounter(sess);
    let value = "—", label = t("race.lap");
    switch (counter.kind) {
      case "lap":
        this.counterValue.replaceChildren(String(counter.lap), ...(counter.of ? [h("small", { text: `/${counter.of}` })] : []));
        label = counter.of && (sess.state === "finishing" || sess.state === "finished") ? t("race.finish") : t("race.lap");
        value = null;
        break;
      case "remaining": value = clock(counter.seconds); label = t("race.remaining"); break;
      case "elapsed": value = clock(counter.seconds); label = t("race.elapsed"); break;
    }
    if (value !== null) setText(this.counterValue, value);
    setText(this.counterLabel, label);
    toggle(this.clockBox, "hidden", counter.kind === "elapsed"); // the counter is the clock already
    setText(this.clockValue, clock(sess.elapsed_s));
    this.lights.update(state.cu, sess.state);
    // lights are only useful for a lights-start session, or if the CU lights them itself
    const lightsUseful = type?.uses_lights || state.cu.phase !== 0 || sess.state === "idle";
    toggle(this.lights.el, "unlit", !lightsUseful); // keeps its room, except on a phone
    this.renderActions(sess.state, state.cu?.phase === 1);
  }

  // a real button (not a ghost link): the big screen is THE view for people standing by the track
  bigScreenButton() {
    const tv = s("svg", { viewBox: "0 0 24 24", width: 16, height: 16, fill: "none", stroke: "currentColor",
      "stroke-width": 2, "stroke-linecap": "round", "aria-hidden": "true" },
    s("rect", { x: 2, y: 4, width: 20, height: 13, rx: 2 }), s("path", { d: "M8 21h8M12 17v4" }));
    return h("a.btn", { href: "#/screen", title: t("race.big_screen_title") }, tv, t("race.big_screen"));
  }

  renderActions(st, armed = false) {
    // armed: the CU waits with its lights on (after a session, or Start pressed on it) and no session runs
    const free = armed && (st === "idle" || st === "finished");
    if (this.actionsFor === `${st}|${free}`) return;
    this.actionsFor = `${st}|${free}`;
    const b = (label, cls, fn, key) => {
      const el = h(`button.btn${cls ? "." + cls : ""}`, { onclick: fn }, label, key ? h("kbd", { text: key }) : null);
      return el;
    };
    const start = () => run("race.start").catch(() => {});
    const stop = async () => {
      const ok = await confirmModal({
        title: t("race.finish_confirm.title"),
        text: t("race.finish_confirm.text"),
        confirmLabel: t("race.act.finish"), danger: true,
      });
      if (ok) run("race.stop").catch(() => {});
    };
    const list = {
      idle: [b(t("race.act.setup"), "primary", () => (location.hash = "#/setup"))],
      grid: [b(t("race.act.edit"), "ghost", () => (location.hash = "#/setup")), b(t("race.act.start"), "go", start, t("key.space"))],
      starting: [b(t("common.cancel"), "danger", () => run("race.stop").catch(() => {}))],
      running: [b(t("race.act.finish"), "danger", stop), b(t("race.act.pause"), "", () => run("race.pause").catch(() => {}), t("key.space"))],
      paused: [b(t("race.act.finish"), "danger", stop), b(t("race.act.resume"), "primary", () => run("race.resume").catch(() => {}), t("key.space"))],
      finishing: [b(t("race.act.close_now"), "", () => run("race.stop").catch(() => {}))],
      finished: [b(t("race.act.results"), "ghost", () => (location.hash = "#/history")), b(t("race.act.new"), "primary", () => this.again())],
    }[st] || [];
    // free the track: ESC on an armed CU puts its lights out and lets the cars go, no countdown
    // (V339: start-grid state + ESC -> lights word 0, back to running; firmware/reconstruction/src/state_machine.c)
    if (free) list.unshift(b(t("race.act.free"), "", () => run("cu.press", { button: "pace" }, t("race.free_toast")).catch(() => {})));
    this.actions.replaceChildren(this.bigScreenButton(), ...list);
  }

  async again() {
    const settings = store.meta?.session;
    try {
      await run("race.setup", { settings });
    } catch { /* toast already shown */ }
  }

  // ------------------------------------------------------------ timing

  updateTiming(state, sess) {
    const noCu = state.link.transport === "none";
    const idle = sess.state === "idle" || noCu;
    toggle(this.welcome, "hidden", !noCu);
    toggle(this.startBox, "hidden", !idle || noCu);
    toggle(this.timing, "bare", idle && !noCu); // the start tiles are their own boxes
    toggle(this.head, "hidden", idle);
    toggle(this.tbody, "hidden", idle);
    if (noCu) {
      this.chooser.update(state);
      return;
    }
    if (idle) {
      this.renderStart(state.link.state);
      this.updateFree(state.free || []);
      return;
    }
    const fuelShown = state.cu.pit_lane || state.cu.fuel_mode;
    const cars = state.cars.filter((c) => c.enabled || c.laps > 0);
    const seen = new Set();
    const order = [];
    for (const car of cars) {
      let row = this.rows.get(car.slot);
      if (!row) {
        row = this.makeRow(car);
        this.rows.set(car.slot, row);
      }
      this.fillRow(row, car, sess, state, fuelShown);
      seen.add(car.slot);
      order.push(row.el);
    }
    for (const [slot, row] of this.rows) {
      if (!seen.has(slot)) { row.el.remove(); this.rows.delete(slot); }
    }
    this.reorder(order);
  }

  // free driving without a session: what the CU timed, per car (state.free), shown under the start tiles
  updateFree(free) {
    const names = free.map((f) => carName(f.slot));
    const sig = JSON.stringify([free, names]);
    if (sig === this.freeSig) return;
    this.freeSig = sig;
    toggle(this.freeBox, "hidden", !free.length);
    this.freeBox.replaceChildren(
      h("h3", { text: t("race.free.title") }),
      h("div.free-row.free-head", {}, h("span", { text: t("race.col.driver") }), h("span", { text: t("race.free.laps") }),
        h("span", { text: t("race.free.last") }), h("span", { text: t("race.free.best") })),
      ...free.map((f, i) => {
        const color = carOf(f.slot)?.color || "#888";
        return h("div.free-row", {},
          h("span.free-name", {}, h("span.carno", { text: String(f.slot + 1), style: { background: color, color: inkOn(color) } }),
            h("span", { text: names[i] })),
          h("span.mono", { text: String(f.laps) }),
          h("span.mono", { text: lapTime(f.last_ms) }),
          h("span.mono", { text: lapTime(f.best_ms) }));
      }));
  }

  // no session: one tile per way to drive, the tile is the button. Built once (keyboard focus stays), then only the
  // link changes it: without a Control Unit nothing can start (race.setup would still answer, and leave a grid that
  // race.start refuses), so the tiles are off and the line above says what to do
  renderStart(link) {
    if (!this.tiles) this.buildStart();
    if (link === this.startLink) return;
    this.startLink = link;
    const off = link !== "connected";
    for (const tile of this.tiles) {
      tile.disabled = off;
      if (off) tile.setAttribute("aria-describedby", "start-why");
      else tile.removeAttribute("aria-describedby");
    }
    // the reason takes the title's place, in the same cell: nothing moves when the link drops or comes back
    this.startTitle.style.visibility = off ? "hidden" : "";
    this.startWhy.style.visibility = off ? "" : "hidden";
    setText(this.startWhy, t(link === "updating" ? "race.start.updating" : "race.start.no_cu"));
  }

  buildStart() {
    this.freeBox = h("div.panel.free-laps.hidden");
    const tile = (cls, pic, name, line, settings, startNow) => h(`button.start-tile${cls}`, {
      type: "button",
      onclick: async () => {
        if (this.busy) return; // a double press makes one session
        this.busy = true;
        try {
          // the tile's name is the title, in the UI language (the server's default title is English)
          await run("race.setup", { settings: { ...settings, title: name } });
          if (startNow) await run("race.start");
        } catch { /* toast already shown */ } finally { this.busy = false; }
      },
    }, icon(pic), h("span.start-name", { text: name }), h("span.start-line", { text: line }));
    this.tiles = [
      tile(".first", "play", sessionLabel("practice"), t("race.start.practice"), { type: "practice" }, true),
      tile("", "flag", t("race.quick.race", { laps: QUICK_RACE_LAPS }), t("race.start.race"), { type: "race", laps: QUICK_RACE_LAPS }),
      tile("", "timer", t("race.quick.qualifying", { min: QUICK_QUALIFYING_MIN }), t("race.start.qualifying"),
        { type: "qualifying", duration_s: QUICK_QUALIFYING_MIN * 60 }),
    ];
    this.startTitle = h("h2", { text: t("race.start.title") });
    this.startWhy = h("p.start-why", { id: "start-why" });
    this.startBox.append(
      h("div.cars-head.start-head", {}, this.startTitle, this.startWhy),
      h("div.start-tiles", {}, ...this.tiles),
      this.freeBox);
  }

  makeRow(car) {
    const r = {};
    r.pos = h("div.pos");
    r.carno = h("span.carno");
    r.name = h("span.name");
    r.tags = h("span.tags");
    r.laps = h("div.r.laps");
    r.last = h("div.r.time");
    r.best = h("div.r.time");
    r.gap = h("div.r.time.dim");
    r.interval = h("div.r.time.dim");
    r.fuel = FuelGauge();
    r.el = h("div.trow", {},
      r.pos,
      h("div.driver", {}, r.carno, h("div", { style: { minWidth: 0 } }, r.name), r.tags),
      r.laps, r.last, r.best, r.gap, r.interval, h("div", {}, r.fuel.el));
    return r;
  }

  fillRow(r, car, sess, state, fuelShown) {
    r.el.style.setProperty("--car", car.color);
    r.carno.style.color = inkOn(car.color);
    setText(r.pos, car.position ?? car.grid ?? "—"); // on the grid: the starting place
    setText(r.carno, car.slot + 1);
    setText(r.name, car.name);
    const tags = [];
    const model = sess.state === "grid" && car.grid ? store.meta?.drivers?.find((d) => d.slot === car.slot)?.car : "";
    if (model) tags.push(h("span.faint.grid-car", { text: model })); // which car to put on that place
    if (state.mode === "advanced" && car.controller !== "human") {
      tags.push(h(`span.who.is-${car.controller}`, { text: t(car.controller === "api" ? "tag.program" : "tag.computer") }));
    }
    if (car.finished) tags.push(h("span.flag-done", { title: t("car.finished") }));
    if (car.eliminated) tags.push(h("span.chip.stop", { text: t("car.eliminated") }));
    const sig = tags.map((tag) => tag.outerHTML).join("");
    if (r.tagSig !== sig) { r.tagSig = sig; r.tags.replaceChildren(...tags); }
    toggle(r.el, "out", car.eliminated);

    setText(r.laps, car.laps);
    setText(r.last, lapTime(car.last_ms));
    toggle(r.last, "sb", car.last_sb);
    toggle(r.last, "pb", car.last_pb && !car.last_sb);
    setText(r.best, lapTime(car.best_ms));
    toggle(r.best, "sb", sess.best && sess.best.slot === car.slot);
    const leader = car.position === 1;
    setText(r.gap, leader ? "" : gap(car.gap_ms, car.gap_laps));
    setText(r.interval, leader ? "" : gap(car.interval_ms, car.interval_laps));
    if (fuelShown) r.fuel.update(car.fuel, car.pit);
    else r.fuel.update(null, car.pit);

    const prev = this.lastLaps.get(car.slot);
    if (prev != null && car.laps > prev) {
      r.el.classList.remove("flash");
      void r.el.offsetWidth;
      r.el.classList.add("flash");
    }
    this.lastLaps.set(car.slot, car.laps);
  }

  // reorders with a FLIP animation (rows slide to their new place)
  reorder(order) {
    const current = [...this.tbody.children];
    if (current.length === order.length && current.every((el, i) => el === order[i])) return;
    const before = new Map(current.map((el) => [el, el.getBoundingClientRect().top]));
    this.tbody.replaceChildren(...order);
    for (const el of order) {
      const top = before.get(el);
      if (top == null) continue;
      // rects are in screen px, translateY in the page's own (zoomed on wide screens, style.css)
      const dy = (top - el.getBoundingClientRect().top) / (el.currentCSSZoom || 1);
      if (!dy) continue;
      el.animate([{ transform: `translateY(${dy}px)` }, { transform: "none" }],
        { duration: 420, easing: "cubic-bezier(.2,.7,.2,1)" });
    }
  }

  updateBest(state, sess) {
    const best = sess.best;
    if (!best) {
      setText(this.bestValue, "");
      this.bestWho.replaceChildren(h("span.faint", { text: t("race.best_lap_none") }));
      this.bestSig = null;
      return;
    }
    const sig = `${best.slot}:${best.ms}`;
    if (this.bestSig === sig) return;
    this.bestSig = sig;
    const car = state.cars.find((c) => c.slot === best.slot);
    setText(this.bestValue, lapTime(best.ms));
    this.bestWho.replaceChildren(
      h("span.swatch", { style: { "--car": car?.color } }),
      h("span", { text: car?.name || `#${best.slot + 1}` }),
      h("span.faint", { text: t("race.best_lap_on", { n: best.lap }) }));
  }

  // ------------------------------------------------------------ map (simulator)

  updateMap(state) {
    const geo = store.meta?.track;
    const show = !!geo?.points?.length;
    // a connector without a track (light gates...) still gets its chip
    fillConnectors(this.mapConnectors, state.connectors);
    toggle(this.mapBox, "hidden", !show && !state.connectors?.length);
    toggle(this.mapSource, "hidden", !show);
    toggle(this.mapBox.querySelector(".trackmap"), "hidden", !show);
    if (!show) return;
    const pos = state.positions;
    const label = geo.source === "sim" ? t("track.virtual_cu") : geo.name || geo.source || t("track.connector");
    setText(this.mapSource, pos?.stale ? t("track.stale") : label);
    this.mapSource.title = t("track.source", { label });
    this.mapSource.className = `chip map-source${pos?.stale ? " caution" : ""}`;
    if (this.track && this.track.layout !== store.meta?.layout) this.track = null; // another layout: redraw
    if (!this.track) this.track = new TrackMap(this.mapBox.querySelector(".trackmap"), geo);
    this.track.update(pos?.cars || [], state.cars, !!pos?.stale);
  }

  // ------------------------------------------------------------ race feed

  onEvent(name, data) {
    const SESSION_FEED = {
      grid: () => t("feed.session_ready", { title: data.title || this.state?.session.title || "" }),
      running: (prev) => (prev === "starting" ? t("feed.start") : prev === "paused" ? t("feed.resume") : null),
      paused: () => t("feed.paused"),
      finishing: () => t("feed.finishing"),
      finished: () => t("feed.finished"),
    };
    if (name === "session") {
      const text = SESSION_FEED[data.state]?.(data.prev);
      if (text) this.addFeed(text, data.state === "paused" ? "warn" : "info");
    } else if (name === "log") {
      this.addFeed(logText(data), data.level, data.t);
    } else if (name === "lap" && data.session_best && !data.neutralized) {
      const car = this.state?.cars.find((c) => c.slot === data.slot);
      this.addFeed(t("feed.best_lap", { name: car?.name || "#" + (data.slot + 1), time: lapTime(data.ms) }), "sb");
    } else if (name === "pit_in") {
      const car = this.state?.cars.find((c) => c.slot === data.slot);
      this.addFeed(t("feed.pit_in", { name: car?.name || "#" + (data.slot + 1) }), "info");
    } else if (name === "fuel_low") {
      const car = this.state?.cars.find((c) => c.slot === data.slot);
      this.addFeed(t("feed.fuel_low", { name: car?.name || "#" + (data.slot + 1) }), "warn");
    } else if (name === "short_circuit") {
      this.addFeed(t("feed.short_circuit"), "error");
    }
  }

  addFeed(text, level = "info", epoch) {
    this.feed.querySelector(".none")?.remove();
    const when = wallTime(epoch ?? Date.now() / 1000);
    const cls = { warn: "warn", error: "bad", sb: "sb" }[level] || "";
    const li = h("li", {}, h("span.t", { text: when }), h(`span${cls ? "." + cls : ""}`, { text }));
    this.feed.prepend(li);
    while (this.feed.childElementCount > 40) this.feed.lastChild.remove();
  }
}

// ------------------------------------------------------------ drawn track

// the build of an assembled layout and the piece catalog, by layout name (null: not assembled)
const plans = new Map();
let catalog = null;
function planOf(name) {
  if (!plans.has(name)) {
    const p = (async () => {
      try {
        catalog ||= await request("assembler.catalog");
        const { build } = await request("assembler.get", { name });
        return build?.geometry?.points?.length ? build : null;
      } catch { return null; }
    })();
    plans.set(name, p);
    p.then((b) => { if (!b && plans.get(name) === p) plans.delete(name); }); // a failed/empty load is retried
  }
  return plans.get(name);
}

class TrackMap {
  constructor(box, geo) {
    this.box = box;
    this.geo = geo;
    this.layout = store.meta?.layout;
    this.finish = geo.finish ?? 0;
    this.r = 2.3;
    this.dots = new Map();
    this.cars = s("g");
    const pts = geo.points.map(([x, y]) => [x * 100, -y * 100]); // y axis pointing up
    const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
    const pad = 6;
    const minx = Math.min(...xs) - pad, miny = Math.min(...ys) - pad;
    const w = Math.max(...xs) - minx + pad, hgt = Math.max(...ys) - miny + pad;
    this.path(pts, (geo.lane_offset ?? 0.012) * 100);
    const d = `M${pts.map((p) => p.join(",")).join("L")}Z`;
    const lane = (k) => `M${pts.map((_, i) => this.at(this.cum[i] / this.total, k).join(",")).join("L")}Z`;
    const svg = s("svg", { viewBox: `${minx} ${miny} ${w} ${hgt}` },
      s("path", { class: "surface", d, "stroke-width": this.off * 4.2 }),
      geo.pit ? s("path", { class: "pitzone", d: this.segment(geo.pit[0], geo.pit[1], 2.6) }) : null,
      s("path", { class: "lane", d: lane(-1) }),
      s("path", { class: "lane", d: lane(1) }),
      this.finishLine(geo.finish ?? 0),
      this.cars);
    box.replaceChildren(svg);
    // an assembled layout (virtual CU or the layout's own shape): draw it like the track editor does
    if (this.layout && (geo.source === "sim" || geo.source === "layout")) {
      planOf(this.layout).then((build) => { if (build && box.firstChild === svg) this.plan(build); });
    }
  }

  // the centre line (SVG frame, closed) and the half lane spacing: where `at` puts a car
  path(pts, off) {
    this.pts = pts;
    this.off = off;
    this.cum = [0];
    for (let i = 1; i <= pts.length; i++) {
      const a = pts[i - 1], b = pts[i % pts.length];
      this.cum.push(this.cum[i - 1] + Math.hypot(b[0] - a[0], b[1] - a[1]));
    }
    this.total = this.cum[this.cum.length - 1];
  }

  // the editor's drawing of the build (plan mm, y up; the geometry is in metres, same frame), cars on top
  plan(build) {
    const g = build.geometry;
    this.path(g.points.map(([x, y]) => [x * 1000, -y * 1000]), g.lane_offset * 1000);
    this.finish = g.finish ?? 0;
    this.r = 60;
    // the drawn lanes, piece by piece in circuit order, with each piece's centre-line length
    const len = (pts) => pts.slice(1).reduce((a, q, i) => a + Math.hypot(q[0] - pts[i][0], q[1] - pts[i][1]), 0);
    let acc = 0;
    this.segs = (build.order || build.pieces.map((_, i) => i)).map((i) => {
      const p = build.pieces[i];
      const l = len(p.lanes[0].map((q, k) => [(q[0] + p.lanes[1][k][0]) / 2, (q[1] + p.lanes[1][k][1]) / 2]));
      return { from: (acc += l) - l, len: l, lanes: p.lanes };
    });
    this.segTotal = acc;
    this.pitLane = build.pit_lane?.lane;
    this.pitSpan = g.pit;
    const xs = [0], ys = [0];
    for (const p of build.pieces) for (const [x, y] of p.outline) { xs.push(x); ys.push(y); }
    for (const [x, y] of build.pit_lane?.band || []) { xs.push(x); ys.push(y); }
    const pad = 250, minx = Math.min(...xs) - pad, maxx = Math.max(...xs) + pad, miny = Math.min(...ys) - pad, maxy = Math.max(...ys) + pad;
    this.cars = s("g");
    this.dots.clear();
    this.box.replaceChildren(s("svg", { class: "plan", viewBox: [minx, -maxy, maxx - minx, maxy - miny].join(" ") },
      ...drawTrack(build, catalog), this.cars));
  }

  // point at lap fraction f, offset by k lanes
  at(f, k = 0) {
    const target = ((f % 1) + 1) % 1 * this.total;
    let i = 1;
    while (i < this.cum.length - 1 && this.cum[i] < target) i++;
    const a = this.pts[(i - 1) % this.pts.length], b = this.pts[i % this.pts.length];
    const seg = this.cum[i] - this.cum[i - 1] || 1;
    const u = (target - this.cum[i - 1]) / seg;
    const x = a[0] + (b[0] - a[0]) * u, y = a[1] + (b[1] - a[1]) * u;
    const nx = -(b[1] - a[1]) / seg, ny = (b[0] - a[0]) / seg;
    return [x + nx * this.off * k, y + ny * this.off * k];
  }

  // where a car is: on the drawn lane of the piece it is in (the slots curve and merge there), else
  // on the centre line +- the lane offset
  place(f, lane, pit) {
    f = ((f % 1) + 1) % 1;
    let pts, u;
    if (this.segs && pit && this.pitLane && this.pitSpan) {
      pts = this.pitLane;
      u = Math.min(1, Math.max(0, ((f - this.pitSpan[0] + 1) % 1) / (((this.pitSpan[1] - this.pitSpan[0]) + 1) % 1 || 1)));
    } else if (this.segs) {
      const d = f * this.segTotal;
      const sg = this.segs.find((q) => d < q.from + q.len) || this.segs[this.segs.length - 1];
      pts = sg.lanes[lane === 0 ? 0 : 1];
      u = sg.len ? (d - sg.from) / sg.len : 0;
    } else return this.at(f, lane === 0 ? -1 : 1);
    const [x, y] = along(pts, u);
    return [x, -y];
  }

  segment(f0, f1, k = 0) {
    const n = 40, out = [];
    const span = ((f1 - f0) % 1 + 1) % 1;
    for (let i = 0; i <= n; i++) out.push(this.at(f0 + (span * i) / n, k).join(","));
    return `M${out.join("L")}`;
  }

  finishLine(f) {
    const [x1, y1] = this.at(f, -2.2), [x2, y2] = this.at(f, 2.2);
    return s("line", { class: "finish", x1, y1, x2, y2 });
  }

  update(simCars, cars, stale = false) {
    toggle(this.cars, "stale", stale);
    const seen = new Set();
    for (const sc of simCars || []) {
      seen.add(sc.slot);
      let dot = this.dots.get(sc.slot);
      const car = cars.find((c) => c.slot === sc.slot);
      if (!dot) {
        const circle = s("circle", { r: this.r });
        const label = s("text", {});
        label.textContent = sc.slot + 1;
        dot = s("g", { class: "car" }, circle, label, s("title", {}));
        this.cars.append(dot);
        this.dots.set(sc.slot, dot);
      }
      dot.firstChild.setAttribute("fill", car?.color || "#888");
      dot.children[1].setAttribute("fill", inkOn(car?.color || "#888"));
      // how sure the source is of this position (conf 0..1, from a connector such as the merger):
      // under 0.5 the car is drawn faint and hollow, the tooltip says so
      const guess = sc.conf != null && sc.conf < 0.5;
      toggle(dot, "guess", guess);
      dot.lastChild.textContent = sc.conf == null ? "" : t(guess ? "track.pos_guess" : "track.pos_sure");
      // s = lap fraction since the line; the drawn path starts at its own first point
      let [x, y] = this.place(this.finish + sc.s, sc.lane, car?.pit);
      if (sc.lane_known === false && !car?.pit) {  // lane not known: on the track's centre line, between both
        const [ox, oy] = this.place(this.finish + sc.s, 1 - sc.lane, false);
        [x, y] = [(x + ox) / 2, (y + oy) / 2];
      }
      if (sc.off && sc.aside) {  // off: where it lies, in lane gaps towards the other lane (out of the road, across)
        const [ox, oy] = this.place(this.finish + sc.s, 1 - sc.lane, false);
        [x, y] = [x + (ox - x) * sc.aside, y + (oy - y) * sc.aside];
      }
      dot.setAttribute("transform", `translate(${x.toFixed(1)} ${y.toFixed(1)})`);
      toggle(dot, "off", sc.off);
    }
    for (const [slot, dot] of this.dots) {
      if (!seen.has(slot)) { dot.remove(); this.dots.delete(slot); }
    }
  }
}
