// Big screen: readable from several meters away (TV or laptop next to the track).
// Everything is sized on the screen height; F = fullscreen, T = timing column (gaps / best laps / both).
import { STATE_LABEL, clock, gap, h, inkOn, lapTime, setText, toggle } from "../dom.js";
import { t } from "../i18n.js";
import { readControllers } from "../input.js";
import { onEvent, readJson, request, sessionCounter, sessionLabel, store, writeJson } from "../store.js";
import { FuelGauge, estopButton, run } from "../ui/components.js";
import { keepAwake } from "../wakelock.js";

const MAX_ROWS = 8;
// the timing column, like an F1 tower: the leader's best lap then each gap to it, everyone's
// best lap, or both in turn. Remembered per browser; T cycles through them
const TIMING_KEY = "racelab.screen.timing";
const TIMING_MODES = ["gaps", "times", "alternate"];
const ALTERNATE_MS = 5000;

// restarts a CSS animation on an element that may already have it
function replay(el, cls) {
  el.classList.remove(cls);
  void el.offsetWidth;
  el.classList.add(cls);
}

// a key a keyboard player drives with is not a screen shortcut
const drivenKey = (code) => readControllers().some((p) => p.enabled && p.type === "keyboard" && [p.up, p.down, p.lane].includes(code));

export class ScreenView {
  constructor(root) {
    this.root = root;
    this.rows = new Map();
    this.lastLaps = new Map();
    document.body.classList.add("bigscreen");
    keepAwake("bigscreen", true); // the screen must not go to sleep during a race

    this.title = h("div.bs-title");
    this.counter = h("div.bs-counter");
    this.counterLabel = h("div.bs-label");
    this.clock = h("div.bs-clock");
    this.state = h("div.bs-state");
    this.lightsSmall = this.makeLights("bs-lights-small");
    this.header = h("header.bs-head", {},
      h("div.bs-head-left", {}, this.title, this.state),
      h("div.bs-head-center", {}, this.counter, this.counterLabel),
      h("div.bs-head-right", {}, this.lightsSmall.el, this.clock));

    // column labels share the row grid (see .bs-row / .bs-cols in style.css)
    this.cols = h("div.bs-cols", { "aria-hidden": "true" },
      h("div.c", { text: t("race.col.pos") }), h("div"), h("div", { text: t("race.col.driver") }),
      h("div.r", { text: t("race.col.laps") }), h("div.r", { text: t("race.col.last") }), this.gapCol = h("div.r"),
      this.fuelCol = h("div.r", { text: t("race.col.fuel") }));
    this.list = h("div.bs-list");
    this.board = h("div.bs-board", {}, this.cols, this.list);
    this.records = h("div.bs-records.hidden");
    this.empty = h("div.bs-empty.hidden", {}, h("div", { text: t("screen.waiting") }),
      h("div.bs-empty-sub", { text: t("screen.waiting_sub") }), this.records);

    // big lights in the center during the start procedure
    this.lightsBig = this.makeLights("bs-lights-big");
    this.banner = h("div.bs-banner.hidden");
    this.overlay = h("div.bs-overlay.hidden", {}, this.lightsBig.el, this.banner);
    this.podium = h("div.bs-podium.hidden");

    // STOP on the big screen: a small pill that stays visible while a bot drives (engage only: a stray
    // click can never release it), and a button with the controls (same op as the top bar: engage or release)
    this.stopPill = h("button.bs-stop.hidden", { type: "button", onclick: () => this.engageStop() });
    this.stopBtn = h("button.btn.danger.hidden", { type: "button", onclick: () => this.toggleStop() });
    const saved = readJson(TIMING_KEY);
    this.timing = TIMING_MODES.includes(saved) ? saved : "gaps";
    this.timingBtns = TIMING_MODES.map((mode) => h("button", { type: "button", onclick: () => this.setTiming(mode) }, t(`screen.timing.${mode}`)));
    this.paintTiming();
    this.exit = h("div.bs-controls", {}, h("div.seg", { role: "group", "aria-label": t("screen.timing"), title: t("screen.timing") }, this.timingBtns), this.stopBtn,
      h("button.btn", { onclick: () => this.fullscreen() }, t("screen.fullscreen")),
      h("a.btn", { href: "#/race" }, t("screen.exit")));
    this.el = h("div.bs", {}, this.header, this.board, this.empty, this.podium, this.overlay, this.stopPill, this.exit);
    root.append(this.el);

    // the buttons only show up when the mouse moves
    this.onMove = () => {
      this.el.classList.add("show-controls");
      clearTimeout(this.hideTimer);
      this.hideTimer = setTimeout(() => this.el.classList.remove("show-controls"), 2500);
    };
    this.onKey = (ev) => {
      const key = ev.key.toLowerCase();
      if ((key !== "f" && key !== "t") || ev.repeat || ev.ctrlKey || ev.metaKey || ev.altKey
        || ev.target.closest("input, textarea") || drivenKey(ev.code)) return;
      if (key === "f") this.fullscreen();
      else {
        this.setTiming(TIMING_MODES[(TIMING_MODES.indexOf(this.timing) + 1) % TIMING_MODES.length]);
        this.onMove(); // the controls show which mode is on
      }
    };
    document.addEventListener("mousemove", this.onMove);
    document.addEventListener("keydown", this.onKey);
    this.offEvent = onEvent("lap", (d) => this.flash(d.slot));
  }

  destroy() {
    document.body.classList.remove("bigscreen");
    keepAwake("bigscreen", false);
    document.removeEventListener("mousemove", this.onMove);
    document.removeEventListener("keydown", this.onKey);
    clearTimeout(this.hideTimer);
    this.offEvent();
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  }

  engageStop() {
    if (store.state?.mode === "advanced" && !store.state.estop) run("estop").catch(() => {});
  }

  toggleStop() {
    estopButton(); // engage at once; release asks first, never right after engaging
  }

  updateStop(state) {
    const advanced = state.mode === "advanced" && state.link.transport !== "none";
    const live = (state.bots || []).some((b) => b.active);
    const engaged = !!state.estop;
    toggle(this.stopPill, "hidden", !advanced || !(live || engaged));
    toggle(this.stopPill, "engaged", engaged);
    setText(this.stopPill, engaged ? t("estop.engaged") : t("estop.stop"));
    this.stopPill.title = engaged ? t("estop.title_engaged") : t("estop.title");
    this.stopPill.setAttribute("aria-pressed", engaged ? "true" : "false");
    this.stopPill.disabled = engaged; // released from the controls button (or the top bar), never by a stray click here
    toggle(this.stopBtn, "hidden", !advanced);
    setText(this.stopBtn, engaged ? t("hw.release_stop") : t("estop.stop"));
    this.stopBtn.setAttribute("aria-pressed", engaged ? "true" : "false");
  }

  setTiming(mode) {
    document.activeElement?.blur?.(); // as fullscreen(): Space stays the session shortcut
    this.timing = mode;
    writeJson(TIMING_KEY, mode);
    this.paintTiming();
    if (store.state) this.update(store.state);
  }

  paintTiming() {
    this.timingBtns.forEach((btn, i) => {
      toggle(btn, "on", TIMING_MODES[i] === this.timing);
      btn.setAttribute("aria-pressed", TIMING_MODES[i] === this.timing ? "true" : "false");
    });
  }

  fullscreen() {
    document.activeElement?.blur?.(); // the button keeps no focus: Space is the session shortcut, not a click
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
    else document.documentElement.requestFullscreen?.().catch(() => {});
  }

  makeLights(cls) {
    const leds = Array.from({ length: 5 }, () => h("i"));
    return { el: h(`div.${cls}`, {}, leds), leds };
  }

  paintLights(lights, cu) {
    const go = cu.phase === 7;
    lights.leds.forEach((led, i) => toggle(led, "on", go || i < cu.lights));
    toggle(lights.el, "go", go);
    toggle(lights.el, "blink", cu.blink);
  }

  update(state) {
    const sess = state.session;
    this.updateStop(state);
    setText(this.title, sess.state === "idle" ? "RaceLab" : sess.title || (sess.type ? sessionLabel(sess.type) : ""));
    setText(this.state, sess.false_start ? t("state.false_start") : STATE_LABEL[sess.state] || "");
    this.state.className = `bs-state ${sess.false_start ? "stop" : sess.state}`;

    // main counter: leader lap, remaining time or elapsed time (the same rules as the race view)
    const counter = sessionCounter(sess);
    if (counter.kind === "lap") {
      this.counter.replaceChildren(String(counter.lap), ...(counter.of ? [h("span", { text: `/${counter.of}` })] : []));
      setText(this.counterLabel, t("screen.lap"));
    } else if (counter.kind === "remaining") {
      setText(this.counter, clock(counter.seconds));
      setText(this.counterLabel, t("screen.remaining"));
    } else if (counter.kind === "elapsed") {
      setText(this.counter, clock(counter.seconds));
      setText(this.counterLabel, t("screen.elapsed"));
    } else {
      setText(this.counter, "");
      setText(this.counterLabel, "");
    }
    setText(this.clock, counter.kind === "idle" || counter.kind === "elapsed" ? "" : clock(sess.elapsed_s)); // elapsed: the counter is the clock
    this.paintLights(this.lightsSmall, state.cu);

    // start procedure, false start, checkered flag: shown big in the center. A finished (or reset)
    // session leaves the CU armed on purpose (five lights hold the cars): not a start. The podium stays,
    // and so does the grid, which says where to put each car; the start itself goes through `starting`
    const starting = sess.state === "starting"
      || (state.cu.phase >= 1 && state.cu.phase <= 7 && !["running", "finished", "idle", "grid"].includes(sess.state));
    let banner = "", bannerKind = "";
    if (state.cu.phase >= 10) { banner = t("state.short_circuit"); bannerKind = "stop"; } // the CU cut the track
    else if (sess.false_start || state.cu.phase >= 8) { banner = t("state.false_start"); bannerKind = "stop"; }
    else if (sess.state === "finishing") { banner = t("state.finishing"); bannerKind = "checkered"; }
    else if (sess.state === "paused") { banner = t("state.paused"); bannerKind = "caution"; }
    banner = banner.toUpperCase();
    toggle(this.overlay, "hidden", !starting && !banner);
    toggle(this.lightsBig.el, "hidden", !starting);
    this.paintLights(this.lightsBig, state.cu);
    toggle(this.banner, "hidden", !banner);
    setText(this.banner, banner);
    this.banner.className = `bs-banner ${bannerKind || "stop"}${banner ? "" : " hidden"}`;

    const cars = state.cars.filter((c) => c.enabled || c.laps > 0).slice(0, MAX_ROWS);
    const idle = sess.state === "idle";
    toggle(this.empty, "hidden", !idle);
    if (idle && !this.recordsAsked) this.loadRecords(); // asked again after each session: it may hold a new record
    this.recordsAsked = idle && this.recordsAsked;
    toggle(this.board, "hidden", idle || sess.state === "finished");
    this.renderPodium(state, sess.state === "finished");
    if (idle) return;
    this.board.style.setProperty("--n", Math.max(cars.length, 4));
    const fuel = state.cu.pit_lane || state.cu.fuel_mode;
    toggle(this.fuelCol, "invisible", !fuel);
    // alternate: the clock picks the phase, so every row flips on the same tick (the state comes at 10 Hz)
    const gaps = this.timing === "gaps" || (this.timing === "alternate" && Math.floor(Date.now() / ALTERNATE_MS) % 2 === 0);
    const swap = this.gaps != null && gaps !== this.gaps;
    this.gaps = gaps;
    setText(this.gapCol, gaps ? t("race.col.gap") : t("race.col.best"));
    if (swap) replay(this.gapCol, "swap");
    // three digits and m:ss.sss do not fit the usual columns: a size step for the whole board
    const digits = String(Math.max(0, ...cars.map((c) => c.laps))).length;
    toggle(this.board, "many-laps", digits > 2);
    this.board.style.setProperty("--digits", digits);
    toggle(this.board, "long-times", cars.some((c) => c.last_ms >= 60000 || c.best_ms >= 60000));
    const order = cars.map((car) => this.fillRow(car, sess, fuel, gaps, swap));
    for (const [slot, row] of this.rows) {
      if (!cars.some((c) => c.slot === slot)) { row.el.remove(); this.rows.delete(slot); }
    }
    const current = [...this.list.children];
    if (current.length !== order.length || current.some((el, i) => el !== order[i])) {
      const before = new Map(current.map((el) => [el, el.getBoundingClientRect().top]));
      this.list.replaceChildren(...order);
      for (const el of order) {
        const top = before.get(el);
        const dy = top == null ? 0 : top - el.getBoundingClientRect().top;
        if (dy) el.animate([{ transform: `translateY(${dy}px)` }, { transform: "none" }], { duration: 500, easing: "cubic-bezier(.2,.7,.2,1)" });
      }
    }
  }

  fillRow(car, sess, fuelShown, gaps, swap) {
    let r = this.rows.get(car.slot);
    if (!r) {
      r = {
        pos: h("div.bs-pos"), no: h("div.bs-no"), name: h("div.bs-name"), tag: h("div.bs-tag"),
        laps: h("div.bs-laps"), last: h("div.bs-last"), gap: h("div.bs-gap"),
        fuel: FuelGauge(),
      };
      r.fuel.el.classList.add("bs-fuel");
      r.el = h("div.bs-row", {}, r.pos, r.no, h("div.bs-who", {}, r.name, r.tag), r.laps, r.last, r.gap, r.fuel.el);
      this.rows.set(car.slot, r);
    }
    r.el.style.setProperty("--car", car.color);
    r.no.style.color = inkOn(car.color);
    setText(r.pos, car.position ?? car.grid ?? "–"); // on the grid: the starting place
    setText(r.no, car.slot + 1);
    setText(r.name, car.name);
    // on the grid, the car model: who puts which car on which place, read from across the room
    const model = sess.state === "grid" && car.grid ? store.meta?.drivers?.find((d) => d.slot === car.slot)?.car : "";
    const status = car.eliminated ? t("car.eliminated") : car.finished ? t("car.finished") : car.pit ? t("car.pit") : model;
    // purple = the session's fastest lap, green = a personal best (F1 colours), always said in words
    // here too: the colour alone is not enough
    const fastest = sess.best?.slot === car.slot;
    const best = fastest ? "sb" : car.last_pb ? "pb" : "";
    const who = car.controller === "api" ? t("bot.driver.api") : car.controller === "bot" ? t("bot.tag") : "";
    const tag = status || [best && t(`screen.mark.${best}`), who].filter(Boolean).join(" · ");
    setText(r.tag, tag.toUpperCase());
    r.tag.className = `bs-tag ${car.eliminated ? "stop" : car.pit ? "caution" : car.finished ? "done" : status ? "" : best}`;
    toggle(r.el, "out", car.eliminated);
    setText(r.laps, car.laps);
    setText(r.last, lapTime(car.last_ms));
    const lastSb = car.last_sb && fastest && car.last_ms === sess.best.ms; // purple only while it is still the fastest
    toggle(r.last, "sb", lastSb);
    toggle(r.last, "ten", car.last_ms >= 10000);
    toggle(r.last, "pb", car.last_pb && !lastSb);
    // the leader shows its best lap, the others their gap to it (best-lap sessions: the server
    // already compares best laps) or their own best lap
    const own = !gaps || car.position === 1;
    const text = own ? lapTime(car.best_ms) : gap(car.gap_ms, car.gap_laps);
    if (swap && r.gap.textContent !== text) replay(r.gap, "swap");
    setText(r.gap, text);
    toggle(r.gap, "sb", own && fastest);
    toggle(r.gap, "laps", !own && !!car.gap_laps);
    toggle(r.fuel.el, "hidden", !fuelShown || car.fuel == null);
    r.fuel.update(car.fuel, false); // the tag column already says PIT
    return r.el;
  }

  flash(slot) {
    const r = this.rows.get(slot);
    if (r) replay(r.el, "flash");
  }

  // while waiting: the top 5 of the track in use, readable from the track like the rest
  async loadRecords() {
    this.recordsAsked = true;
    let data;
    try {
      data = await request("records.get");
    } catch {
      return;
    }
    const rows = (data.records[data.layout] || []).slice(0, 5);
    toggle(this.records, "hidden", !rows.length);
    this.records.replaceChildren(
      h("div.bs-records-title", { text: `${t("screen.records")} · ${data.layout || t("records.unnamed")}` }),
      ...rows.map((r, i) => h("div.bs-record", {},
        h("span.bs-record-pos", { text: i + 1 }),
        h("span.bs-record-name", {}, h("i", { style: { background: r.color } }), r.name),
        h("span.bs-record-time", { text: lapTime(r.ms) }))));
  }

  renderPodium(state, finished) {
    toggle(this.podium, "hidden", !finished);
    if (!finished) { this.podiumSig = null; return; }
    const top = state.cars.filter((c) => c.position).sort((a, b) => a.position - b.position).slice(0, 3);
    const sig = top.map((c) => `${c.slot}:${c.position}`).join("|");
    if (sig === this.podiumSig) return;
    this.podiumSig = sig;
    const steps = [top[1], top[0], top[2]].map((car, i) => car ? h(`div.bs-step.p${[2, 1, 3][i]}`, {},
      h("div.bs-step-no", { text: car.slot + 1, style: { background: car.color, color: inkOn(car.color) } }),
      h("div.bs-step-name", { text: car.name }),
      h("div.bs-step-best", { text: car.best_ms ? t("screen.best", { time: lapTime(car.best_ms) }) : "" }),
      h("div.bs-step-block", { text: [2, 1, 3][i] })) : h("div"));
    this.podium.replaceChildren(h("div.bs-podium-title", { text: t("screen.podium") }), h("div.bs-steps", {}, steps));
  }
}
