// Session screen: pick a type, set its parameters, put it on the grid, then
// manage the drivers (name, color, car).
import { IDLE_STATES, STATE_LABEL, dateTime, h, inkOn, lapTime, s, setText, toggle } from "../dom.js";
import { t } from "../i18n.js";
import { botSlots, isAdvanced, profileLabel, refreshMeta, request, sessionDescription, sessionLabel, store } from "../store.js";
import { Choice, run, Segmented, Stepper, toast, Toggle } from "../ui/components.js";
import { GaragePanel, carThumb } from "./garage.js";
import { provider } from "../plugins.js";

const DEFAULT_MINUTES = { practice: 10, qualifying: 5, endurance: 30 };
const SAVE_DELAY_MS = 400;
const NAME_MAX = 24;
const CAR_MAX = 40;
const SPECIAL_NAMES = { 6: "Ghost", 7: "Pace car" };

// Car colors on offer. The first six match the server's default colors; the
// purple and the green stay distinct from the "timing" purple / green of the UI.
const PALETTE = [
  { hex: "#e5383b", name: t("color.red") },
  { hex: "#f2994a", name: t("color.orange") },
  { hex: "#f2c94c", name: t("color.yellow") },
  { hex: "#27ae60", name: t("color.green") },
  { hex: "#2bb3c0", name: t("color.turquoise") },
  { hex: "#2f80ed", name: t("color.blue") },
  { hex: "#9b51e0", name: t("color.purple") },
  { hex: "#e86a9f", name: t("color.pink") },
  { hex: "#e0e0e0", name: t("color.white") },
  { hex: "#828282", name: t("color.gray") },
];

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
// the CU drives eight cars: 7 and 8 are drivers like the others, whoever can drive them now
const eightCars = () => !!store.state?.link?.eight;
const driverSlots = () => (eightCars() ? 8 : botSlots());
// a driver's identity is the name, case and surrounding spaces aside (race/records.py name_key)
const nameKey = (name) => String(name || "").trim().toLocaleLowerCase();
const laps = (n) => t("unit.laps", { n });

// client-side port of the server's format_duration(): 90 -> "1 min 30 s" (the placeholders and hints
// follow the steppers live, so they cannot ask the server)
function formatDuration(seconds) {
  const total = Math.round(seconds);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  return [hours && `${hours} h`, minutes && `${minutes} min`, secs && `${secs} s`].filter(Boolean).join(" ") || "0 s";
}

// SessionSettings.default_title() in the UI language (the server builds the real title); which part
// of the settings the detail shows comes from the type's metadata
function defaultTitle(type, v, durationS) {
  const params = type.params || [];
  let detail = "";
  if (type.ends_on === "laps") detail = laps(v.laps);
  else if (type.ends_on === "duration" && durationS != null) detail = formatDuration(durationS);
  else if (params.includes("elim_every")) detail = v.elim_every === 1 ? t("setup.title_detail.every_lap") : t("setup.title_detail.every_n_laps", { n: v.elim_every });
  else if (params.includes("episode_laps")) detail = t("setup.title_detail.episodes", { n: v.episode_laps });
  const label = sessionLabel(type.key);
  return detail ? `${label} · ${detail}` : label;
}

// Radio button group: a single tab stop, arrow keys to change.
function radioGroup(container) {
  container.addEventListener("keydown", (ev) => {
    const current = ev.target.closest?.('[role="radio"]');
    if (!current) return;
    const items = [...container.querySelectorAll('[role="radio"]:not(:disabled)')];
    const i = items.indexOf(current);
    let next = null;
    if (ev.key === "ArrowRight" || ev.key === "ArrowDown") next = items[(i + 1) % items.length];
    else if (ev.key === "ArrowLeft" || ev.key === "ArrowUp") next = items[(i - 1 + items.length) % items.length];
    else if (ev.key === "Home") next = items[0];
    else if (ev.key === "End") next = items[items.length - 1];
    if (!next) return;
    ev.preventDefault();
    next.focus();
    next.click();
  });
}

function setRadios(container, selected) {
  for (const btn of container.querySelectorAll('[role="radio"]')) {
    const on = btn === selected;
    btn.setAttribute("aria-checked", on ? "true" : "false");
    btn.tabIndex = on ? 0 : -1;
  }
}

// labelled field for a composite control (a <label> cannot wrap a stepper:
// it would activate the first button)
let fieldSeq = 0;
function group(label, control, extra) {
  const id = `setup-f${++fieldSeq}`;
  const el = h("div.field", { role: "group", "aria-labelledby": id },
    h("span", { id, text: label }), control, extra);
  return el;
}

// ============================================================ view

export class SetupView {
  constructor(root) {
    this.root = root;
    this.built = false;
    this.dirty = new Set();
    this.timer = null;
    this.saving = false;
    this.again = false;
    this.rows = [];
    this.sig = null;
    this.page = h("div.screen.screen-narrow.setup");
    this.page.append(h("h1.page", { text: t("setup.title") }), h("p.dim.placeholder", { text: t("setup.connecting") }));
    root.append(this.page);
    if (store.meta) this.build();
  }

  destroy() {
    // an edit waiting to be saved must not be lost when leaving the screen (a name still being typed too)
    if (this.timer || this.dirty.size) this.flush();
  }

  hello() {
    if (!this.built) {
      if (store.meta) this.build();
      return;
    }
    this.sig = null;
    if (this.dirty.size || this.saving || this.timer) return; // do not overwrite what is being typed
    for (const d of store.meta?.drivers || []) this.rows[d.slot]?.load(d);
    this.refreshRival();
  }

  update(state) {
    if (!this.built) {
      if (!store.meta) return;
      this.build();
    }
    this.patch(state);
  }

  // ------------------------------------------------------------ construction

  build() {
    const meta = store.meta;
    this.types = Object.entries(meta.session_types || {}).map(([key, info]) => ({ key, ...info }));
    const last = meta.session || {};
    this.v = {
      type: null,
      laps: clamp(last.laps ?? 20, 1, 999),
      minutes: last.duration_s ? clamp(Math.round(last.duration_s / 60), 1, 600) : null,
      limited: last.duration_s != null,
      elim_every: clamp(last.elim_every ?? 3, 1, 20),
      episode_laps: clamp(last.episode_laps ?? 5, 1, 100),
      rival_slot: last.rival_slot ?? null,
      rival_margin_pct: clamp(last.rival_margin_pct ?? 3, -20, 30),
      title: "",
    };

    this.buildLayout();
    this.buildTypes();
    this.buildParams();
    this.buildDrivers();

    this.page.replaceChildren(
      h("h1.page", { text: t("setup.title") }),
      this.layoutPanel,
      h("div.setup-grid", {}, this.typesPanel, this.paramsPanel),
      this.driversPanel);
    this.built = true;
    this.loadRecords();
    this.loadQualifying();

    const allowed = this.types.filter((type) => this.allowed(type));
    const wanted = this.types.find((type) => type.key === last.type && this.allowed(type)) || allowed[0] || this.types[0];
    if (wanted) this.selectType(wanted.key);
    this.refreshRival();
    if (store.state) this.patch(store.state);
  }

  allowed(type) {
    return !type.advanced_only || isAdvanced();
  }

  // ---- track layout: the records are kept per layout

  buildLayout() {
    this.layoutNames = h("datalist", { id: "layout-names" });
    this.layoutInput = h("input.input", {
      type: "text", maxlength: 40, autocomplete: "off", spellcheck: "false", list: "layout-names",
      placeholder: t("setup.layout_placeholder"), "aria-describedby": "layout-hint",
    });
    this.layoutInput.value = store.meta.layout || "";
    this.layoutInput.addEventListener("change", () => this.saveLayout());
    // the track's too-fast lap rule: a lap under the threshold is a wrong one (car put back past the line)
    this.fastMode = Choice(["off", "time", "lap"].map((v) => ({ value: v, label: t(`setup.too_fast.${v}`) })),
      { label: t("setup.too_fast_mode"), onChange: () => this.saveRule() });
    this.fastSecs = h("input.input.num.fast-secs", { type: "number", min: 0.5, max: 600, step: 0.1, "aria-label": t("setup.too_fast_secs") });
    this.fastSecs.addEventListener("change", () => this.saveRule());
    this.layoutPanel = h("section.panel.layout-bar", {},
      h("label.layout-field", {}, h("span.layout-label", { text: t("setup.layout") }), this.layoutInput),
      h("p.dim.small", { id: "layout-hint", text: t("setup.layout_hint") }),
      h("div.fast-rule", {}, h("span.layout-label", { text: t("setup.too_fast_label") }), this.fastSecs,
        h("span.dim", { text: "s" }), this.fastMode.el),
      this.layoutNames);
    this.paintRule();
  }

  paintRule() {
    const rule = store.meta.layout_rule;
    const named = !!(store.meta.layout || "").trim();
    this.fastMode.value = rule ? rule.mode : "off";
    this.fastSecs.value = ((rule?.min_lap_ms ?? 3000) / 1000).toFixed(1);
    this.fastSecs.disabled = !named || !rule;
    this.fastMode.disabled = !named;
    this.fastMode.title = named ? "" : t("setup.too_fast_needs_name");
  }

  async saveRule() {
    const mode = this.fastMode.value;
    const ms = Math.round(Number(this.fastSecs.value) * 1000);
    try {
      await run("layout.rule", mode === "off" ? { rule: null } : { min_lap_ms: ms, mode },
        mode === "off" ? t("setup.too_fast_off_toast") : t("setup.too_fast_toast", { s: (ms / 1000).toFixed(1) }));
    } catch { /* toast shown */ }
    await refreshMeta().catch(() => {});
    this.paintRule();
  }

  async saveLayout() {
    const name = this.layoutInput.value.trim();
    if (name === (store.meta.layout || "")) return;
    try {
      await run("layout.set", { name }, name ? t("setup.layout_saved", { name }) : t("setup.layout_cleared"));
      await refreshMeta().catch(() => {});
      this.paintRule();
      this.loadRecords();
    } catch {
      this.layoutInput.value = store.meta.layout || "";
    }
  }

  async loadRecords() {
    try {
      this.records = await request("records.get");
    } catch {
      return; // the bests next to the saved drivers are a bonus: the page works without them
    }
    this.layoutNames.replaceChildren(...this.records.layouts.filter(Boolean).map((name) => h("option", { value: name })));
    this.renderRoster();
  }

  currentType() {
    return this.types.find((type) => type.key === this.v.type);
  }

  // ---- session types

  buildTypes() {
    this.typeList = h("div.type-list", { role: "radiogroup", "aria-label": t("setup.types") });
    this.typeItems = new Map();
    for (const type of this.types) {
      const chip = h("span.chip.hidden", { text: t("setup.advanced_only") });
      const item = h("button.type-item", {
        type: "button", role: "radio", "aria-checked": "false", tabindex: -1,
        onclick: () => { if (!item.disabled) this.selectType(type.key); },
      },
      h("span.type-dot", { "aria-hidden": "true" }),
      h("span.type-text", {}, h("span.type-label", { text: sessionLabel(type.key) }), h("span.type-desc", { text: sessionDescription(type.key) })),
      chip);
      this.typeItems.set(type.key, { item, chip });
      this.typeList.append(item);
    }
    radioGroup(this.typeList);
    this.typesPanel = h("section.panel.types", {},
      h("div.panel-head", {}, h("h2", { text: t("setup.types") })),
      this.typeList);
  }

  selectType(key) {
    this.v.type = key;
    for (const [k, { item }] of this.typeItems) {
      toggle(item, "on", k === key);
    }
    setRadios(this.typeList, this.typeItems.get(key)?.item);
    // if nothing is keyboard-selectable (everything disabled), a tab stop is kept
    this.applyParams();
  }

  // ---- parameters

  buildParams() {
    const f = (this.fields = {});

    // laps
    this.lapsStepper = Stepper({ label: t("setup.laps"), value: this.v.laps, min: 1, max: 999, onChange: (x) => this.setValue("laps", x) });
    f.laps = group(t("setup.laps"), h("div.control", {}, this.lapsStepper.el, h("span.dim", { text: t("setup.unit_laps") })));

    // duration (optional for practice)
    this.durMode = Segmented(
      [{ value: "free", label: t("setup.free") }, { value: "fixed", label: t("setup.fixed") }],
      this.v.limited ? "fixed" : "free",
      (val) => {
        this.v.limited = val === "fixed";
        this.paintDuration();
        this.applyParams();
      }, t("setup.duration"));
    this.durMode.buttons.forEach((b) => b.setAttribute("aria-pressed", "false"));
    this.durStepper = Stepper({
      label: t("setup.duration"),
      value: this.v.minutes ?? DEFAULT_MINUTES.practice, min: 1, max: 600,
      onChange: (x) => { this.v.minutes = x; this.applyParams(); },
    });
    this.durControl = h("div.control", {}, this.durStepper.el, h("span.dim", { text: t("setup.unit_min") }));
    f.duration = group(t("setup.duration"), h("div.stack", {}, this.durMode.el, this.durControl));

    // elimination
    this.elimStepper = Stepper({ label: t("setup.elim"), value: this.v.elim_every, min: 1, max: 20, onChange: (x) => this.setValue("elim_every", x) });
    f.elim = group(t("setup.elim"), h("div.control", {}, this.elimStepper.el, h("span.dim", { text: t("setup.unit_leader_laps") })));

    // training
    this.epiStepper = Stepper({ label: t("setup.episode"), value: this.v.episode_laps, min: 1, max: 100, onChange: (x) => this.setValue("episode_laps", x) });
    f.episode = group(t("setup.episode"), h("div.control", {}, this.epiStepper.el, h("span.dim", { text: t("setup.unit_laps") })));

    // against the bot
    this.rivalSelect = Choice([], {
      label: t("setup.rival_pace"),
      onChange: (x) => { this.v.rival_slot = parseInt(x, 10); this.applyParams(); },
    });
    f.rival = h("div.field", {}, h("span", { text: t("setup.rival_pace") }), this.rivalSelect.el);
    this.marginStepper = Stepper({ label: t("setup.margin"), value: this.v.rival_margin_pct, min: -20, max: 30, onChange: (x) => this.setValue("rival_margin_pct", x) });
    f.margin = group(t("setup.margin"), h("div.control", {}, this.marginStepper.el, h("span.dim", { text: t("setup.unit_margin") })));


    // title
    this.titleInput = h("input.input", { type: "text", maxlength: 80, autocomplete: "off" });
    this.titleInput.addEventListener("input", () => { this.v.title = this.titleInput.value; });
    f.title = h("label.field.wide", {}, h("span", { text: t("setup.title_field") }), this.titleInput);

    // starting grid: the order of the latest qualifying, for a session that starts on the lights
    this.v.useGrid = true;
    this.gridUse = h("input", { type: "checkbox", checked: true, onchange: () => { this.v.useGrid = this.gridUse.checked; this.renderGrid(); } });
    this.gridUseText = h("span");
    this.gridList = h("ol.grid-list");
    this.gridHint = h("p.dim.small", { text: t("setup.grid_hint") });
    f.grid = h("div.field.wide.grid-field.hidden", {},
      h("span", { text: t("setup.grid") }),
      h("label.switch-row.grid-use", {}, this.gridUse, this.gridUseText),
      this.gridList, this.gridHint);

    this.fieldsBox = h("div.params", {}, f.laps, f.duration, f.elim, f.episode, f.rival, f.margin, f.grid, f.title);

    this.hint = h("p.setup-hint");
    this.busyText = h("span");
    this.goRace = h("a.btn", { href: "#/race" }, t("setup.go_race"));
    this.busyBox = h("div.notice.hidden", { role: "status" }, h("span.dot.warn"), this.busyText, this.goRace);
    this.submit = h("button.btn.primary.lg", { type: "button", onclick: () => this.go() }, t("setup.submit"));
    this.submitNote = h("span.dim.small");
    this.paramsPanel = h("section.panel.params-panel", {},
      h("div.panel-head", {}, h("h2", { text: t("setup.settings") })),
      h("div.panel-body", {},
        this.busyBox,
        this.fieldsBox,
        this.hint,
        // fuel is not a setting: the CU's fuel switch decides, nothing on the serial line can change it
        h("p.setup-hint.dim", { text: t("setup.fuel_cu") }),
        h("div.setup-actions", {}, this.submit, this.submitNote)));
    this.paintDuration();
  }

  setValue(key, value) {
    this.v[key] = value;
    this.applyParams();
  }

  paintDuration() {
    const required = !!this.currentType()?.duration_required;
    const fixed = required || this.v.limited;
    this.durMode.set(this.v.limited ? "fixed" : "free");
    this.durMode.buttons.forEach((b) => b.setAttribute("aria-pressed", b.classList.contains("on") ? "true" : "false"));
    toggle(this.durMode.el, "hidden", required);
    toggle(this.durControl, "hidden", !fixed);
  }

  durationMinutes() {
    return this.v.minutes ?? DEFAULT_MINUTES[this.v.type] ?? 10;
  }

  // shows the fields useful to the chosen type, updates the help text and the automatic title
  applyParams() {
    const type = this.currentType();
    if (!type) return;
    const params = new Set(type.params || []);
    const f = this.fields;
    toggle(f.laps, "hidden", !params.has("laps"));
    toggle(f.duration, "hidden", !params.has("duration_s"));
    toggle(f.elim, "hidden", !params.has("elim_every"));
    toggle(f.episode, "hidden", !params.has("episode_laps"));
    toggle(f.rival, "hidden", !params.has("rival_slot"));
    toggle(f.margin, "hidden", !params.has("rival_margin_pct"));
    if (params.has("duration_s")) {
      if (this.durStepper.value !== this.durationMinutes()) this.durStepper.set(this.durationMinutes());
      this.paintDuration();
    }
    this.titleInput.placeholder = defaultTitle(type, this.v, this.durationSeconds(type));
    this.renderGrid();
    setText(this.hint, this.hintText(type));
  }

  durationSeconds(type) {
    if (!(type.params || []).includes("duration_s")) return null;
    if (!type.duration_required && !this.v.limited) return null;
    return this.durationMinutes() * 60;
  }

  rivalName() {
    const d = this.driverModels().find((m) => m.slot === this.v.rival_slot);
    return d?.name || t("setup.a_driver");
  }

  hintText(type) {
    const v = this.v;
    const lights = type.uses_lights ? t("setup.lights.cu") : t("setup.lights.none");
    const mins = formatDuration(this.durationMinutes() * 60);
    switch (type.key) {
      case "practice":
        return t("setup.hint.practice", { lights, limit: v.limited ? t("setup.hint.practice_limited", { mins }) : t("setup.hint.practice_free") });
      case "qualifying":
        return t("setup.hint.qualifying", { lights, mins });
      case "race":
        return t("setup.hint.race", { lights, laps: laps(v.laps) });
      case "endurance":
        return t("setup.hint.endurance", { lights, mins });
      case "elimination":
        return t("setup.hint.elimination", {
          lights,
          when: v.elim_every === 1 ? t("setup.hint.elim_every_lap") : t("setup.hint.elim_every_n", { n: v.elim_every }),
        });
      case "rival": {
        const m = v.rival_margin_pct;
        const pace = m === 0 ? t("setup.hint.pace_same") : t(m > 0 ? "setup.hint.pace_slower" : "setup.hint.pace_faster", { pct: Math.abs(m) });
        return t("setup.hint.rival", { lights, laps: laps(v.laps), name: this.rivalName(), pace });
      }
      case "training":
        return t("setup.hint.training", { lights, laps: laps(v.episode_laps) });
      default:
        return sessionDescription(type.key);
    }
  }

  // settings sent to the server (all keys; unused ones stay neutral)
  settings() {
    const type = this.currentType();
    const v = this.v;
    return {
      type: type.key,
      laps: v.laps,
      duration_s: this.durationSeconds(type),
      elim_every: v.elim_every,
      episode_laps: v.episode_laps,
      rival_slot: this.enabledSlots().includes(v.rival_slot) ? v.rival_slot : (this.enabledSlots()[0] ?? null),
      rival_margin_pct: v.rival_margin_pct,
      ...this.gridSettings(type),
      // empty: send the automatic title in the UI language (the server's default is English)
      title: v.title.trim() || this.titleInput.placeholder,
    };
  }

  async go() {
    const type = this.currentType();
    if (!type || this.submit.disabled) return;
    this.submit.disabled = true;
    try {
      await run("race.setup", { settings: this.settings() });
      location.hash = "#/race";
    } catch { /* toast already shown */ }
    this.sig = null;
    if (store.state) this.patch(store.state);
  }

  // ---- state (10 Hz: the DOM is only touched when something changes)

  patch(state) {
    if (this.eight !== eightCars()) return this.build(); // drivers 7 and 8 are others (their names: hello, before or after)
    const sess = state.session || {};
    const busy = !IDLE_STATES.has(sess.state);
    const advanced = state.mode === "advanced";
    // who drives each car (`driven_by`, the Race view's toggle too) and the bots' profile summaries
    const driven = state.driven_by || [];
    const profiles = (state.bots || []).map((b) => b.profile);
    const n = botSlots();
    const sig = `${sess.state}|${advanced}|${state.link?.state}|${n}|${this.enabledSlots().length}|${driven}|${JSON.stringify(profiles)}`;
    if (sig === this.sig) return;
    this.sig = sig;
    toggle(this.driversPanel, "adv", advanced);
    // car 7 is a driver like the others where the CU drives it, else its Ghost, among the special cars
    const car7 = this.rows[6]?.el, ordinary = driverSlots() > 6, list = ordinary ? this.mainList : this.extraList;
    if (car7 && car7.parentNode !== list) list[ordinary ? "append" : "prepend"](car7);
    this.rows.forEach((r) => r?.setDrive(r.slot < n && driven[r.slot] === "bot", profiles[r.slot], r.slot < n));

    for (const type of this.types) {
      const { item, chip } = this.typeItems.get(type.key);
      const locked = !this.allowed(type);
      item.disabled = locked;
      toggle(chip, "hidden", !locked);
    }
    const current = this.currentType();
    if (!current || !this.allowed(current)) {
      const fallback = this.types.find((type) => this.allowed(type));
      if (fallback) this.selectType(fallback.key);
    }

    toggle(this.busyBox, "hidden", !busy);
    // a car's laps belong to the driver on its controller: no reassigning during a race (the server refuses too)
    this.rows.forEach((r) => r?.setLocked(busy));
    this.layoutInput.disabled = busy;
    if (busy) this.fastMode.disabled = this.fastSecs.disabled = true;
    else if (this.fastMode.disabled !== !(store.meta.layout || "").trim()) this.paintRule();
    toggle(this.lockedNote, "hidden", !busy);
    setText(this.busyText, t("setup.busy", {
      title: sess.title || t("setup.untitled"),
      state: (STATE_LABEL[sess.state] || sess.state || "").toLowerCase(),
    }));

    const noDriver = this.enabledSlots().length === 0;
    this.submit.disabled = busy || noDriver;
    let note = "";
    if (busy) note = "";
    else if (noDriver) note = t("setup.note.no_driver");
    else if (sess.state === "grid") note = t("setup.note.replace");
    else if (state.link && state.link.state !== "connected") note = t("setup.note.no_link");
    setText(this.submitNote, note);
  }

  // ------------------------------------------------------------ drivers

  buildDrivers() {
    const drivers = (store.meta.drivers || []).slice().sort((a, b) => a.slot - b.slot);
    this.rows = [];
    this.eight = eightCars();
    const main = this.mainList = h("div.drv-list");
    const extra = this.extraList = h("div.drv-list");
    for (const d of drivers) {
      const row = new DriverRow(d, (r, save) => this.touch(r, save), (r, before) => this.pick(r, before));
      this.rows[d.slot] = row;
      (row.special ? extra : main).append(row.el);
    }
    const specialOn = drivers.some((d) => d.slot >= 6 && d.enabled);
    this.saveState = h("span.save-state", { role: "status", "aria-live": "polite" });
    this.retry = h("button.btn.ghost.sm.hidden", { type: "button", onclick: () => this.flush() }, t("common.retry"));
    this.rosterNames = h("datalist", { id: "roster-names" });
    this.lockedNote = h("p.drv-note.locked.hidden", { text: t("setup.locked") });
    this.rosterCount = h("span.faint");
    this.rosterBox = h("div.roster-list");
    this.roster = h("details.drv-extra.roster", { open: true },
      h("summary", {}, h("span", { text: t("setup.roster") }), this.rosterCount),
      this.rosterBox);
    this.garage = new GaragePanel(() => this.rows.forEach((r) => r?.paintThumb()));
    this.driversPanel = h("section.panel.drivers", {},
      h("div.panel-head", {}, h("h2", { text: t("setup.drivers") }), h("span.spacer"), this.saveState, this.retry),
      h("p.drv-note", { text: t("setup.drivers_hint") }),
      this.lockedNote,
      this.rosterNames,
      this.garage.names,
      h("div.drv-head", { "aria-hidden": "true" },
        h("span"), h("span", { text: t("setup.col.no") }), h("span", { text: t("setup.col.name") }), h("span", { text: t("setup.col.car") }), h("span.drv-drive-h", { text: t("setup.col.drive") }), h("span", { text: t("setup.col.color") })),
      main,
      extra.childElementCount
        ? h("details.drv-extra", { open: specialOn },
          h("summary", {}, h("span", { text: t("setup.special") }), h("span.faint", { text: t("setup.special_desc") })),
          extra)
        : null,
      this.roster,
      h("a.btn.sm.garage-link", { href: "#/garage" }, t("setup.garage_link")));
    this.setSave("idle");
    this.renderRoster();
  }

  // a name was typed or picked in a row: a saved driver already on another controller swaps with it,
  // a saved driver brings their car and colour
  pick(row, before) {
    const key = nameKey(row.model.name);
    if (!key || key === nameKey(before.name)) return;
    const other = this.rows.find((r) => r && r !== row && !r.special && nameKey(r.model.name) === key);
    if (other) {
      const moved = { name: other.model.name, color: other.model.color, car: other.model.car };
      other.assign({ name: before.name, color: before.color, car: before.car });
      row.assign(moved);
      this.touch(other);
      toast(t("setup.swapped", { a: moved.name, x: row.slot + 1, b: before.name, y: other.slot + 1 }));
    } else {
      const saved = (store.meta.roster || []).find((p) => nameKey(p.name) === key);
      if (saved) row.assign({ name: saved.name, color: saved.color || row.model.color, car: saved.car || "" });
    }
    this.touch(row);
  }

  renderRoster() {
    if (!this.rosterBox) return;
    const roster = store.meta?.roster || [];
    this.rosterNames.replaceChildren(...roster.map((p) => h("option", { value: p.name })));
    setText(this.rosterCount, t("setup.roster_count", { n: roster.length }));
    const best = new Map((this.records?.records?.[this.records.layout] || []).map((r) => [nameKey(r.name), r.ms]));
    if (!roster.length) {
      this.rosterBox.replaceChildren(h("p.dim.small", { text: t("setup.roster_empty") }));
      return;
    }
    this.rosterBox.replaceChildren(...roster.map((p) => {
      const ms = best.get(nameKey(p.name));
      const forget = h("button.icon-btn", {
        type: "button", title: t("setup.roster_remove", { name: p.name }), "aria-label": t("setup.roster_remove", { name: p.name }),
        onclick: () => this.forget(p.name),
      }, s("svg", { viewBox: "0 0 24 24", width: 14, height: 14, fill: "none", stroke: "currentColor", "stroke-width": 2.2,
        "stroke-linecap": "round", "aria-hidden": "true" }, s("path", { d: "M6 6l12 12M18 6L6 18" })));
      return h("div.roster-chip", {},
        h("span.swatch", { style: { background: p.color || "var(--line-2)" } }),
        h("span.roster-name", { text: p.name }),
        p.car ? h("span.faint", { text: p.car }) : null,
        ms ? h("span.roster-best.num", { text: t("setup.roster_best", { time: lapTime(ms) }) }) : null,
        forget);
    }));
  }

  async forget(name) {
    try {
      await run("roster.remove", { name }, t("setup.roster_removed", { name }));
      await refreshMeta().catch(() => {});
      this.renderRoster();
    } catch { /* toast already shown */ }
  }

  driverModels() {
    return this.rows.filter(Boolean).map((r) => ({ slot: r.slot, ...r.model }));
  }

  enabledSlots() {
    return this.rows.filter((r) => r && r.slot < driverSlots() && r.model.enabled).map((r) => r.slot);
  }

  refreshRival() {
    if (!this.rivalSelect) return;
    const slots = this.enabledSlots();
    this.rivalSelect.setOptions(slots.map((s) => ({ value: s, label: `${s + 1} · ${this.rows[s].model.name}` })));
    if (!slots.includes(this.v.rival_slot)) this.v.rival_slot = slots[0] ?? null;
    if (this.v.rival_slot != null) this.rivalSelect.value = String(this.v.rival_slot);
    this.rivalSelect.disabled = slots.length === 0;
    if (this.currentType()) this.applyParams();
  }

  // ---- starting grid

  async loadQualifying() {
    try {
      this.quali = await request("qualifying.last");
    } catch {
      this.quali = null; // no grid offered: the race starts as before
    }
    if (this.currentType()) this.applyParams();
  }

  // the qualifying's drivers, found again on today's controllers by name (they may have swapped),
  // then the drivers who were not in it, by controller number
  gridOrder() {
    const rows = this.rows.filter((r) => r && r.slot < driverSlots() && r.model.enabled);
    const used = new Set();
    const order = [];
    for (const q of this.quali?.order || []) {
      const row = rows.find((r) => !used.has(r) && nameKey(r.model.name) === nameKey(q.name));
      if (row) { used.add(row); order.push({ row, best: q.best_ms }); }
    }
    for (const row of rows) if (!used.has(row)) order.push({ row, best: null });
    return order;
  }

  renderGrid() {
    const type = this.currentType();
    const shown = !!(type?.uses_lights && this.quali?.order?.length);
    toggle(this.fields.grid, "hidden", !shown);
    if (!shown) return;
    const started = typeof this.quali.started === "number" ? this.quali.started : Date.parse(this.quali.started) / 1000;
    setText(this.gridUseText, t("setup.grid_use", { when: dateTime(started) }));
    toggle(this.gridList, "hidden", !this.v.useGrid);
    toggle(this.gridHint, "hidden", !this.v.useGrid);
    if (!this.v.useGrid) return;
    this.gridList.replaceChildren(...this.gridOrder().map(({ row, best }) => h("li.grid-item", {},
      h("span.swatch", { style: { background: row.model.color } }),
      h("span.grid-name", { text: row.model.name }),
      row.model.car ? h("span.faint", { text: row.model.car }) : null,
      h("span.grid-best.num", { text: best ? lapTime(best) : t("setup.grid_not_qualified") }))));
  }

  gridSettings(type) {
    if (!type.uses_lights || !this.v.useGrid || !this.quali?.order?.length) return { grid: null, grid_from: null };
    return { grid: this.gridOrder().map(({ row }) => row.slot), grid_from: this.quali.session };
  }

  // save = false: shown at once, sent once the field is left (a name typed letter by letter must not
  // reach the server, which saves every new name as a driver profile)
  touch(row, save = true) {
    this.dirty.add(row.slot);
    this.setSave(row.valid() ? "pending" : "invalid");
    this.refreshRival();
    this.sig = null;
    if (store.state) this.patch(store.state);
    if (!save) return;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.flush(), SAVE_DELAY_MS);
  }

  async flush() {
    clearTimeout(this.timer);
    this.timer = null;
    if (this.saving) { this.again = true; return; }
    const rows = [...this.dirty].map((s) => this.rows[s]).filter((r) => r && r.valid());
    if (!rows.length) {
      this.setSave(this.dirty.size ? "invalid" : "idle");
      return;
    }
    const sent = rows.map((row) => ({ row, payload: row.payload() }));
    rows.forEach((r) => this.dirty.delete(r.slot));
    this.saving = true;
    this.setSave("saving");
    let failed = false;
    try {
      await run("drivers.update", { drivers: sent.map((s) => s.payload) });
      sent.forEach(({ row, payload }) => row.markSaved(payload));
      await refreshMeta().catch(() => {});
      this.renderRoster(); // a new name is a new saved driver
    } catch {
      failed = true;
      sent.forEach(({ row }) => this.dirty.add(row.slot));
    }
    this.saving = false;
    if (this.again) {
      this.again = false;
      this.flush();
    } else {
      this.setSave(failed ? "error" : this.dirty.size ? "invalid" : "saved");
    }
  }

  setSave(kind) {
    const text = {
      idle: t("setup.save.idle"),
      pending: t("setup.save.pending"),
      saving: t("setup.save.saving"),
      saved: t("setup.save.saved"),
      invalid: t("setup.save.invalid"),
      error: t("setup.save.error"),
    }[kind];
    setText(this.saveState, text);
    this.saveState.className = `save-state ${kind}`;
    toggle(this.retry, "hidden", kind !== "error");
  }
}

// ============================================================ driver row

class DriverRow {
  constructor(driver, onChange, onPick) {
    this.slot = driver.slot;
    this.onChange = onChange;
    this.special = driver.slot >= 6 && !eightCars();
    const label = (this.special && SPECIAL_NAMES[driver.slot]) || t("driver.n", { n: driver.slot + 1 });
    this.label = label;
    this.customColor = PALETTE.some((p) => p.hex === driver.color) ? null : driver.color;

    this.toggle = Toggle(driver.enabled, (on) => { this.model.enabled = on; this.paint(); this.onChange(this); }, t("driver.enable", { label }));
    this.carno = h("span.carno", { text: driver.slot + 1 });
    this.name = h("input.input", {
      type: "text", maxlength: NAME_MAX, autocomplete: "off", spellcheck: "false",
      list: this.special ? null : "roster-names", "aria-label": t("driver.aria_name", { label }),
    });
    this.thumb = h("span.car-slot");
    this.car = h("input.input", { type: "text", maxlength: CAR_MAX, autocomplete: "off", list: "garage-names", placeholder: t("driver.car_placeholder"), "aria-label": t("driver.aria_car", { label }) });
    this.swatches = h("div.swatches", { role: "radiogroup", "aria-label": t("driver.aria_color", { label }) });
    radioGroup(this.swatches);

    this.name.addEventListener("input", () => {
      this.model.name = this.name.value;
      this.paintName();
      this.onChange(this, false); // saved on "change", once the name is complete
    });
    this.name.addEventListener("focus", () => { this.before = { ...this.model }; this.paintNameText(); });
    this.name.addEventListener("blur", () => this.paintNameText());
    this.name.addEventListener("change", () => {
      // field left empty: go back to the last saved name
      if (!this.name.value.trim()) {
        this.name.value = this.saved.name;
        this.model.name = this.saved.name;
        this.paintName();
        this.onChange(this);
      } else if (onPick && !this.special) {
        onPick(this, this.before || this.saved);
      }
      this.before = { ...this.model };
      this.onChange(this);
    });
    this.car.addEventListener("input", () => { this.model.car = this.car.value; this.paintThumb(); this.paintNameText(); this.onChange(this, false); });
    this.car.addEventListener("change", () => this.onChange(this));

    // who drives it (slots 1..6, and 7 and 8 where the CU drives them, advanced mode): the same `driven_by` as the Race view's toggle, saved at once
    this.bot = false;
    this.profile = null;
    this.drive = h("div.drv-drive");
    this.seg = Segmented([{ value: "human", label: t("drive.human") }, { value: "bot", label: t("drive.bot") }], "human",
      (who) => run("drivers.update", { drivers: [{ slot: this.slot, driven_by: who }] }).catch(() => {}),
      t("drive.aria", { label }));
    this.botSummary = h("span.faint");
    this.botBtn = h("button.btn.sm", { type: "button", "aria-label": `${t("bot.settings")}, ${label}`, onclick: () => provider("bots.profile")?.open(this.slot, this.profile) }, t("bot.settings"));
    this.botInfo = h("div.drv-bot.hidden", {}, this.botSummary, this.botBtn);
    this.drive.append(this.seg.el, this.botInfo);

    this.el = h("div.drv-row", {}, this.toggle.el, this.carno, this.name, h("div.car-cell", {}, this.car, this.thumb), this.drive, this.swatches);
    this.load(driver);
  }

  // name, car and colour from a saved driver or a swap; the controller's on/off stays
  assign({ name, color, car }) {
    Object.assign(this.model, { name, color, car });
    this.customColor = PALETTE.some((p) => p.hex === color) ? null : color;
    this.car.value = car;
    this.paintNameText();
    this.paintThumb();
    this.renderSwatches();
    this.paintName();
    this.paint();
  }

  // a bot slot still on its default name shows "Bot · <car>" (display only: the name saved stays the
  // default, and the field shows it again as soon as it is edited)
  paintNameText() {
    const shown = this.bot && this.model.name === t("driver.n", { n: this.slot + 1 }) && document.activeElement !== this.name;
    this.name.value = shown ? t("drive.bot_name", { car: this.model.car.trim() || this.label }) : this.model.name;
  }

  setDrive(bot, profile, drivable) {
    this.bot = bot;
    this.profile = profile;
    this.seg.set(bot ? "bot" : "human");
    toggle(this.seg.el, "hidden", !drivable);
    // the summary and its drawer come from the bots plugin; without it, the profile's name only
    const bots = provider("bots.profile");
    toggle(this.botInfo, "hidden", !bot);
    toggle(this.botBtn, "hidden", !bots);
    setText(this.botSummary, bots ? bots.text(profile) : profile ? profileLabel(profile.kind) : "");
    this.paintNameText();
  }

  // the garage car of that name, if there is one
  paintThumb() {
    const el = carThumb(this.model.car);
    this.thumb.replaceChildren(...(el ? [el] : []));
  }

  setLocked(locked) {
    if (this.locked === locked) return;
    this.locked = locked;
    this.name.disabled = this.car.disabled = this.toggle.input.disabled = locked;
    this.seg.buttons.forEach((b) => (b.disabled = locked)); // the setting is locked during a session, like the rest
    for (const btn of this.swatches.children) btn.disabled = locked;
  }

  load(driver) {
    this.saved = { name: driver.name, color: driver.color, enabled: !!driver.enabled, car: driver.car || "" };
    this.model = { ...this.saved };
    this.toggle.input.checked = this.model.enabled;
    this.car.value = this.model.car;
    this.paintNameText();
    this.paintThumb();
    this.renderSwatches();
    this.paintName();
    this.paint();
  }

  renderSwatches() {
    const options = PALETTE.slice();
    const custom = this.customColor || (PALETTE.some((p) => p.hex === this.model.color) ? null : this.model.color);
    if (custom) {
      this.customColor = custom;
      options.push({ hex: custom, name: t("color.current") });
    }
    this.swatches.replaceChildren(...options.map((c) => {
      const btn = h("button.sw", {
        type: "button", role: "radio", "aria-checked": "false", tabindex: -1,
        title: c.name, "aria-label": c.name, dataset: { hex: c.hex },
        onclick: () => this.pick(c.hex),
      });
      btn.style.setProperty("--c", c.hex);
      return btn;
    }));
    this.paintSwatches();
  }

  pick(hex) {
    if (hex === this.model.color) return;
    this.model.color = hex;
    this.paint();
    this.onChange(this);
  }

  paintSwatches() {
    let selected = null;
    for (const btn of this.swatches.children) {
      const on = btn.dataset.hex === this.model.color;
      toggle(btn, "on", on);
      if (on) selected = btn;
    }
    setRadios(this.swatches, selected || this.swatches.firstElementChild);
  }

  paint() {
    this.el.style.setProperty("--car", this.model.color);
    this.carno.style.color = inkOn(this.model.color);
    toggle(this.el, "off", !this.model.enabled);
    this.paintSwatches();
  }

  paintName() {
    if (this.valid()) this.name.removeAttribute("aria-invalid");
    else this.name.setAttribute("aria-invalid", "true");
  }

  valid() {
    return this.model.name.trim().length > 0;
  }

  payload() {
    const name = this.model.name.trim().slice(0, NAME_MAX);
    return {
      slot: this.slot,
      // the default name is shown translated ("Pilote 3"): sent back as the server's own ("Driver 3"),
      // which is not saved as a driver profile
      name: name === t("driver.n", { n: this.slot + 1 }) ? `Driver ${this.slot + 1}` : name,
      color: this.model.color,
      enabled: this.model.enabled,
      car: this.model.car.trim(),
    };
  }

  markSaved(payload) {
    const name = payload.name === `Driver ${this.slot + 1}` ? t("driver.n", { n: this.slot + 1 }) : payload.name;
    this.saved = { name, color: payload.color, enabled: payload.enabled, car: payload.car };
  }
}
