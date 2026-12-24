// Bots plugin: a bot's profile drawer (Race page card, Setup driver row), saved with bot.profile.
// A bot drives with the race brain and the MPC pilot by default, and the drawer shows only that: the level
// (prudent / normal / attaque), pit stops, overtaking, the other drivers' data, a live confidence bar and
// one line on where the position comes from. Everything else sits in one folded "Réglages avancés" section:
// the profile kind, the pilot and its numbers, the lane and pit planners, the manual tests, the learning.
// Every advanced block says what it can do right now and, greyed, why not.
import { dateTime, h, lapTime, setText, toggle } from "/ui/js/dom.js";
import { t, tOr } from "/ui/js/i18n.js";
import { botSlots, onEvent, onState, profileLabel as profileKindLabel, store } from "/ui/js/store.js";
import { Choice, Segmented, Stepper, Toggle, confirmModal, fillConnectors, openDrawer, panel, run } from "/ui/js/ui/components.js";

export function openProfileDrawer(slot, current) {
  const profiles = store.meta?.profiles || {};
  let kind = current?.kind || "brain";
  const values = {};
  // deep copies: the editors change nested values (map points, brain sections), never meta's defaults
  for (const [k, p] of Object.entries(profiles)) values[k] = structuredClone({ ...p.defaults, ...(current?.kind === k ? current : {}) });
  // a bot with no brain profile yet starts the brain on the MPC pilot, like a fresh slot does
  if (current?.kind !== "brain" && values.brain) {
    const mpc = (store.meta?.pilots || []).find((p) => p.name === "mpc");
    if (mpc) Object.assign(values.brain, { pilot: "mpc", pilot_params: structuredClone(mpc.defaults || {}) });
  }
  const form = h("div", { style: { display: "flex", flexDirection: "column", gap: "16px" } });
  const seg = Segmented(Object.entries(profiles).map(([k, p]) => ({ value: k, label: profileKindLabel(k) })), kind, (k) => {
    kind = k;
    seg.set(k);
    renderForm();
  });
  seg.el.classList.add("full", "wrap");
  seg.el.setAttribute("aria-label", t("profile.drawer", { n: slot + 1 }));

  const num = (label, key, opts) => {
    const v = values[kind];
    const st = Stepper({ value: v[key], ...opts, label, onChange: (x) => (v[key] = x) });
    return h("label.field", {}, h("span", { text: label }), st.el);
  };
  const seconds = (label, key) => {
    const v = values[kind];
    const input = h("input.input.num", { value: (v[key] / 1000).toFixed(3), inputmode: "decimal" });
    input.addEventListener("change", () => {
      const x = parseFloat(input.value.replace(",", "."));
      if (x > 0) v[key] = Math.round(x * 1000);
      input.value = (v[key] / 1000).toFixed(3);
    });
    return h("label.field", {}, h("span", { text: label }), input);
  };

  // decimal value (m/s²...), between min and max
  const decimal = (label, key, min, max) => {
    const v = values[kind];
    const input = h("input.input.num", { value: v[key], inputmode: "decimal" });
    input.addEventListener("change", () => {
      const x = parseFloat(input.value.replace(",", "."));
      if (Number.isFinite(x)) v[key] = Math.max(min, Math.min(max, x));
      input.value = v[key];
    });
    return h("label.field", {}, h("span", { text: label }), input);
  };

  // the folded advanced section: kept across renders, so it stays open while a kind is picked in it
  const advBody = h("div.panel-body", { style: { display: "flex", flexDirection: "column", gap: "16px" } });
  const adv = h("details.panel.adv", {},
    h("summary", {}, h("div.adv-text", {}, h("h2", { text: t("bots.ai.adv.title") }), h("span.faint", { text: t("bots.ai.adv.hint") }))), advBody);

  function renderForm() {
    const v = values[kind];
    const fields = [];
    if (kind === "constant") fields.push(num(t("profile.throttle"), "value", { min: 0, max: 15 }));
    if (kind === "target") fields.push(seconds(t("profile.target_time"), "target_ms"));
    if (kind === "corners") {
      fields.push(h("div", { style: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(130px, 1fr))", gap: "10px" } },
        decimal(t("profile.a_lat"), "a_lat", 1, 40),
        num(t("profile.corner_margin"), "margin_pct", { min: 0, max: 50 }),
        num(t("profile.cap"), "cap", { min: 0, max: 15 })));
      fields.push(seconds(t("profile.fallback_time"), "target_ms"));
    }
    if (kind === "rival") {
      const drivers = (store.meta?.drivers || []).filter((d) => d.slot < botSlots() && d.slot !== slot);
      const sel = Choice(drivers.map((d) => ({ value: d.slot, label: `#${d.slot + 1} ${d.name}` })),
        { label: t("profile.rival_follow"), onChange: (x) => (v.rival_slot = parseInt(x, 10)) });
      sel.value = v.rival_slot;
      fields.push(h("div.field", {}, h("span", { text: t("profile.rival_follow") }), sel.el));
      fields.push(num(t("profile.margin"), "margin_pct", { min: -20, max: 30 }));
    }
    if (kind === "target" || kind === "rival") {
      fields.push(h("div", { style: { display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: "10px" } },
        num(t("profile.start"), "start", { min: 0, max: 15 }), num(t("profile.min"), "min_value", { min: 0, max: 15 }), num(t("profile.max"), "max_value", { min: 0, max: 15 })));
    }
    if (kind === "map") fields.push(mapEditor(v));
    let top;
    if (kind === "brain") {
      const brain = brainPanel(v, slot, current);
      top = brain.simple;
      fields.push(brain.advanced);
    } else {
      top = h("div", { style: { display: "flex", flexDirection: "column", gap: "10px", alignItems: "flex-start" } },
        h("p.dim", { text: t("bots.ai.other_kind", { kind: profileKindLabel(kind) }), style: { margin: 0 } }),
        h("button.btn.sm", { type: "button", onclick: () => { kind = "brain"; seg.set(kind); renderForm(); } }, t("bots.ai.use_brain")));
      fields.push(h("div", { style: { display: "grid", gridTemplateColumns: "1fr 1fr", gap: "10px" } },
        num(t("profile.lane_every"), "lane_every", { min: 0, max: 50 }),
        num(t("profile.ramp"), "ramp_s", { min: 0, max: 5 })));
    }
    const desc = {
      constant: t("profile.desc.constant"),
      target: t("profile.desc.target"),
      map: t("profile.desc.map"),
      rival: t("profile.desc.rival"),
      corners: t("profile.desc.corners"),
      brain: t("profile.desc.brain"),
    }[kind];
    advBody.replaceChildren(seg.el, h("p.dim", { text: desc, style: { margin: 0 } }), ...fields);
    form.replaceChildren(top, adv);
  }
  renderForm();

  openDrawer(t("profile.drawer", { n: slot + 1 }), form, [
    { label: t("common.cancel") },
    { label: t("common.save"), primary: true, run: () => run("bot.profile", { slot, profile: { ...values[kind], kind } }, t("profile.saved")) },
  ]);
}

function mapEditor(v) {
  const list = h("div", { style: { display: "flex", flexDirection: "column", gap: "6px" } });
  const render = () => {
    list.replaceChildren(...v.points.map((p, i) => {
      const at = h("input.input.num", { value: Math.round(p[0] * 100), style: { width: "70px" } });
      at.addEventListener("change", () => { p[0] = Math.max(0, Math.min(99, parseInt(at.value, 10) || 0)) / 100; });
      const gas = h("input.input.num", { value: p[1], style: { width: "70px" } });
      gas.addEventListener("change", () => { p[1] = Math.max(0, Math.min(15, parseInt(gas.value, 10) || 0)); });
      return h("div", { style: { display: "flex", gap: "8px", alignItems: "center" } },
        h("span.faint", { text: t("profile.map.at"), style: { width: "14px" } }), at, h("span.dim", { text: t("profile.map.unit") }), gas,
        h("button.btn.ghost.sm", { onclick: () => { v.points.splice(i, 1); render(); } }, t("common.remove")));
    }));
  };
  render();
  return h("div.field", {}, h("span", { text: t("profile.map.title") }), list,
    h("button.btn.sm", { style: { alignSelf: "flex-start" }, onclick: () => { v.points.push([0.5, 8]); render(); } }, t("profile.map.add")));
}

const LANE_POLICIES = ["keep", "fastest", "overtake", "alternate"];
const PIT_POLICIES = ["off", "auto", "now"];
// the three levels of the simple view: the pilot's `level` (0.5..1, scales every target speed; under 0.9 the bot
// also gets human slips) and, for the MPC, its `risk` ("auto" = from its confidence and the race, or 0..1)
const BOLD = ["mpc", "table"]; // the pilots that have a `risk`
const LEVELS = { prudent: { level: 0.8, risk: 0 }, normal: { level: 1, risk: "auto" }, attack: { level: 1, risk: 1 } };
const LOW_CONF = 0.6; // under it (a corner not met yet sits at 0.5, one clean pass brings 0.7) the bar says where it is not sure
const GRID = { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(130px, 1fr))", gap: "10px" };
const STACK = { display: "flex", flexDirection: "column", gap: "12px" };

// what the live state offers the car of `slot` (the server's own checks, in brain.py, read the same fields)
function inputs(state, slot) {
  const pos = state?.positions;
  const car = pos?.cars?.find((c) => c.slot === slot);
  const geo = store.meta?.track;
  return {
    source: pos?.source ?? null,
    live: !!pos && !pos.stale,
    stale_s: pos?.stale ? Math.max(1, Math.round((pos.age_ms || 0) / 1000)) : 0,
    lanes: !!pos && (pos.cars || []).every((c) => c.lane_known !== false),
    positions: !!pos && !pos.stale && !!car,
    speed: car?.v != null,
    map: !!geo,
    length: !!geo?.length_m,
    changers: (geo?.changers || []).length > 0,
    pit_zone: !!geo?.pit,
    fuel_mode: !!state?.cu?.fuel_mode,
    pit_lane: !!state?.cu?.pit_lane,
  };
}

// why the pilot cannot drive from its inputs: dictionary keys (the server's, "brain.why.*"), none = all there
function pilotMissing(pilot, inp, refs) {
  const keys = [];
  for (const need of pilot?.needs || []) {
    if (need === "positions" && !inp.positions) keys.push("brain.why.positions");
    else if (need === "speed" && inp.positions && !inp.speed) keys.push("brain.why.speed");
    else if (need === "map" && !inp.map) keys.push("brain.why.map");
    else if (need === "map" && !inp.length) keys.push("brain.why.length");
    else if (need === "reference" && !refs.length) keys.push("brain.why.reference");
  }
  return keys;
}

function lanePlannerWhy(inp) {
  if (!inp.positions) return "brain.why.positions";
  if (!inp.speed) return "brain.why.speed";
  if (!inp.map) return "brain.why.map";
  if (!inp.length) return "brain.why.length";
  return inp.changers ? null : "brain.why.changers";
}

function pitPlannerWhy(inp, zoneSet) {
  if (!inp.fuel_mode) return "brain.why.fuel_mode";
  if (!inp.pit_lane) return "brain.why.pit_lane";
  return lanePlannerWhy({ ...inp, changers: true }) || (inp.pit_zone || zoneSet ? null : "brain.why.pit_zone");
}

const whyText = (keys) => keys.map((k) => t(k)).join("; ");

function brainPanel(v, slot, current) {
  const pilots = store.meta?.pilots || [];
  let refs = [];
  let record = true;
  // a <label> around buttons would click the first one when its text is clicked: a div for the choices
  const field = (label, control) => h(control.classList.contains("choice") ? "div.field" : "label.field", {},
    h("span", { text: label }), control);
  const select = (options, value, onChange) => {
    const choice = Choice(options, { onChange });
    choice.value = value;
    return choice.el;
  };
  // a number of obj[key], shown × scale (ms shown in s), clamped to [min, max]
  const number = (obj, spec, label) => {
    const scale = spec.scale ?? 1;
    const show = (x) => String(Math.round(x * scale * 1000) / 1000);
    const input = h("input.input.num", { value: show(obj[spec.key]), inputmode: "decimal" });
    input.addEventListener("change", () => {
      const x = parseFloat(input.value.replace(",", "."));
      if (Number.isFinite(x)) {
        const y = Math.max(spec.min, Math.min(spec.max, x)) / scale;
        obj[spec.key] = spec.whole ? Math.round(y) : y;
      }
      input.value = show(obj[spec.key]);
    });
    return field(label, input);
  };
  // pit zone override, in % of the lap from the line; both empty = the map's
  const zone = () => {
    const at = (i) => {
      const input = h("input.input.num", { value: v.pit.zone ? String(Math.round(v.pit.zone[i] * 1000) / 10) : "", inputmode: "decimal", placeholder: "–" });
      input.addEventListener("change", () => {
        const x = parseFloat(input.value.replace(",", "."));
        const z = v.pit.zone ? [...v.pit.zone] : [null, null];
        z[i] = Number.isFinite(x) ? Math.max(0, Math.min(99.9, x)) / 100 : null;
        v.pit.zone = z[0] == null && z[1] == null ? null : z;
        paint();
      });
      return field(t(i ? "brain.param.zone_out" : "brain.param.zone_in"), input);
    };
    return h("div", {}, h("div.faint", { text: t("brain.param.zone"), style: { marginBottom: "6px" } }), h("div", { style: GRID }, at(0), at(1)));
  };
  // a line that is only there when something is missing: greyed, with the reason
  const why = () => h("p.note.faint", { style: { margin: 0 } });

  // ------------------------------------------------------------ Localisation (read only)
  const locRows = h("dl.ai-rows");
  const locChips = h("div", { style: { display: "flex", flexWrap: "wrap", gap: "6px" } });
  const locBody = h("div", { style: STACK }, locChips, locRows);

  // ------------------------------------------------------------ Pilot
  const pilotBox = h("div", { style: STACK });
  const pilotWhy = why();

  // ------------------------------------------------------------ Race intelligence
  const raceBox = h("div", { style: STACK });
  const laneWhy = why();
  const pitWhy = why();

  // ------------------------------------------------------------ Learning
  const recordToggle = Toggle(record, async (on) => {
    try {
      apply(await run("ai.record", { on }, t(on ? "bots.ai.learn.record_on" : "bots.ai.learn.record_off")));
    } catch {
      recordToggle.input.checked = !on;
    }
  }, t("bots.ai.learn.record"));
  const refList = h("div", { style: { display: "flex", flexDirection: "column", gap: "6px" } });
  const learned = h("p.dim.small", { style: { margin: 0 } });
  const learnBody = h("div", { style: STACK },
    h("label.debug-row", {}, recordToggle.el, h("span", { text: t("bots.ai.learn.record") })),
    h("p.note", { text: t("bots.ai.learn.record_hint"), style: { margin: 0 } }),
    h("div", {}, h("div.faint", { text: t("bots.ai.learn.refs"), style: { marginBottom: "6px" } }), refList),
    h("div", {}, h("div.faint", { text: t("bots.ai.learn.pilot"), style: { marginBottom: "6px" } }), learned));

  // ------------------------------------------------------------ the simple view
  const levelNow = () => {
    const p = v.pilot_params;
    const mpc = BOLD.includes(v.pilot);
    return Object.keys(LEVELS).find((k) => Math.abs((p.level ?? 1) - LEVELS[k].level) < 0.02 && (!mpc
      || (LEVELS[k].risk === "auto" ? (p.risk ?? "auto") === "auto" : typeof p.risk === "number" && Math.abs(p.risk - LEVELS[k].risk) < 0.05))) || "custom";
  };
  // a choice that shows nothing selected, and says so, when the saved value is one only the advanced section sets
  const simpleChoice = (label, options, onChange) => {
    const choice = Choice(options.map(([value, text, title]) => ({ value, label: text, title })), { label, onChange });
    const custom = h("span.faint.small", { text: t("bots.ai.custom") });
    return { choice, custom, el: h("div.field", {}, h("span", { text: label }), choice.el, custom) };
  };
  const levelField = simpleChoice(t("bots.ai.level_title"), Object.keys(LEVELS).map((k) => [k, t(`bots.ai.lv.${k}`), t(`bots.ai.lv.${k}_hint`)]), (k) => {
    v.pilot_params.level = LEVELS[k].level;
    if (BOLD.includes(v.pilot)) v.pilot_params.risk = LEVELS[k].risk;
    renderPilot();
  });
  const pitField = simpleChoice(t("bots.ai.pit_title"), [["off", t("bots.ai.pit.off")], ["auto", t("bots.ai.pit.auto")]], (x) => { v.pit.policy = x; renderRace(); paint(); });
  const overtakeField = simpleChoice(t("bots.ai.overtake_title"), [["keep", t("bots.ai.no")], ["overtake", t("bots.ai.yes_word")]], (x) => { v.lane.policy = x; renderRace(); paint(); });
  const carData = Toggle(v.pilot_params.car_data !== false, (on) => { v.pilot_params.car_data = on; }, t("bots.ai.car_data"));
  const carDataRow = h("label.debug-row", {}, carData.el, h("span", { text: t("bots.ai.car_data"), style: { fontWeight: "400" } }));
  const stalled = h("p.cx-message", { role: "alert", text: t("pilot.why.stalled_switch"), style: { margin: 0, fontWeight: "600" } });
  const confFill = h("i", { style: { display: "block", height: "100%", width: "0%", borderRadius: "inherit", transition: "width .3s, background-color .3s" } });
  const confBar = h("div", { role: "progressbar", "aria-label": t("bots.ai.conf_title"), "aria-valuemin": "0", "aria-valuemax": "100",
    style: { height: "8px", borderRadius: "4px", background: "var(--raised)", border: "1px solid var(--line-2)", overflow: "hidden" } }, confFill);
  const confPct = h("span.mono.faint", { style: { minWidth: "3.5ch", textAlign: "right" } });
  const confText = h("span.small", { "aria-live": "polite" });
  const confBox = h("div.field", {}, h("span", { text: t("bots.ai.conf_title") }),
    h("div", { style: { display: "flex", alignItems: "center", gap: "10px" } }, h("div", { style: { flex: "1" } }, confBar), confPct), confText);
  const locLine = h("p.dim.small", { style: { margin: 0 } });
  const simple = h("div", { style: { display: "flex", flexDirection: "column", gap: "16px" } },
    h("p.dim", { text: t("bots.ai.simple_desc"), style: { margin: 0 } }),
    stalled, levelField.el, confBox, pitField.el, overtakeField.el, carDataRow, locLine);

  const root = h("div.ai-panel", { style: STACK },
    panel(t("bots.ai.loc.title"), locBody),
    panel(t("bots.ai.pilot.title"), pilotBox),
    panel(t("bots.ai.race.title"), raceBox),
    panel(t("bots.ai.learn.title"), learnBody));

  // ------------------------------------------------------------ the references (server)
  const apply = (data) => {
    refs = data.references || [];
    record = !!data.record;
    recordToggle.input.checked = record;
    refList.replaceChildren(...(refs.length ? refs.map((r) => h("div", { style: { display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" } },
      h("span", { text: r.driver, style: { flex: "1", fontWeight: "560" } }),
      h("span.mono", { text: lapTime(r.ms) }),
      r.date ? h("span.faint.small", { text: dateTime(Date.parse(r.date) / 1000) }) : null,
      h("button.btn.sm.danger", { type: "button", text: t("bots.ai.learn.delete"), "aria-label": t("bots.ai.learn.delete_aria", { name: r.driver }), onclick: () => forget(r) })))
      : [h("p.note.faint", { text: t("bots.ai.learn.refs_none"), style: { margin: 0 } })]));
    renderPilot();
  };
  const load = () => run("ai.references").then(apply).catch(() => {});
  const forget = async (r) => {
    if (await confirmModal({ title: t("bots.ai.learn.delete_title"), text: t("bots.ai.learn.delete_text", { name: r.driver, time: lapTime(r.ms) }), confirmLabel: t("bots.ai.learn.delete"), danger: true })) {
      run("ai.reference.delete", { driver: r.key }, t("bots.ai.learn.deleted")).then(apply).catch(() => {});
    }
  };

  // ------------------------------------------------------------ the controls (rebuilt when a choice changes the fields)
  function renderPilot() {
    const pilot = pilots.find((p) => p.name === v.pilot);
    const pilotSel = select(pilots.map((p) => ({
      value: p.name, disabled: !p.available, title: p.reason || "",
      label: p.available ? tOr(p.label_key, p.label) : t("brain.pilot_unavailable", { name: tOr(p.label_key, p.label) }),
    })), v.pilot, (name) => {
      v.pilot = name;
      // another pilot keeps what was set for this car and means the same to it (the throttle cap, the boldness...)
      const known = pilots.find((p) => p.name === name)?.defaults || {};
      v.pilot_params = { ...known, ...Object.fromEntries(Object.entries(v.pilot_params).filter(([k]) => k in known)) };
      renderPilot();
      paint();
    });
    const referencePick = (spec) => {
      const known = new Set(refs.map((r) => r.key));
      const options = [{ value: "best", label: t("bots.ai.ref.best") },
        ...refs.map((r) => ({ value: r.key, label: `${r.driver} · ${lapTime(r.ms)}` }))];
      if (v.pilot_params[spec.key] !== "best" && !known.has(v.pilot_params[spec.key])) {
        options.push({ value: v.pilot_params[spec.key], label: t("bots.ai.ref.missing", { key: v.pilot_params[spec.key] }), disabled: true });
      }
      return field(tOr(spec.label_key, spec.key), select(options, v.pilot_params[spec.key], (x) => { v.pilot_params[spec.key] = x; }));
    };
    // Niveau (simple panel): scales every target speed of the bot, 0.5..1
    const levelText = h("span");
    const level = h("input", { type: "range", min: "0.5", max: "1", step: "0.05", "aria-label": t("bots.ai.level", { pct: "" }) });
    level.value = String(v.pilot_params.level ?? 1);
    const showLevel = () => setText(levelText, t("bots.ai.level", { pct: Math.round(parseFloat(level.value) * 100) }));
    level.addEventListener("input", () => { v.pilot_params.level = parseFloat(level.value); showLevel(); });
    showLevel();
    // Boldness (advanced only, MPC): automatic by default, a number to override it
    const manual = typeof v.pilot_params.risk === "number";
    const riskSel = select([{ value: "auto", label: t("bots.ai.risk.auto") }, { value: "manual", label: t("bots.ai.risk.manual") }], manual ? "manual" : "auto", (x) => {
      v.pilot_params.risk = x === "auto" ? "auto" : 0.5;
      renderPilot();
    });
    const riskBox = BOLD.includes(v.pilot) ? h("details", {}, h("summary", { text: t("bots.ai.risk.title") }),
      h("div", { style: STACK }, field(t("bots.ai.risk.mode"), riskSel),
        manual ? number(v.pilot_params, { key: "risk", min: 0, max: 100, scale: 100 }, tOr("pilot.mpc.risk", "risk")) : null)) : null;
    if (riskBox && manual) riskBox.open = true;
    pilotBox.replaceChildren(
      field(t("brain.pilot"), pilotSel),
      h("label.field", {}, levelText, level, h("span.faint", { text: t("bots.ai.level_hint") })),
      h("div", { style: GRID }, ...(pilot?.params || []).map((spec) => (spec.type === "reference"
        ? referencePick(spec) : number(v.pilot_params, spec, tOr(spec.label_key, spec.key))))),
      ...(riskBox ? [riskBox] : []),
      pilotWhy);
  }
  function renderRace() {
    const live = current?.kind === "brain";
    const ask = (request, done) => run("bot.brain", { slot, request }, t(done)).catch(() => {});
    const lane = [], pit = [];
    if (v.lane.policy === "alternate") lane.push(number(v.lane, { key: "every", min: 1, max: 50, whole: true }, t("brain.param.every")));
    if (v.lane.policy === "overtake") lane.push(number(v.lane, { key: "gap_m", min: 0.1, max: 5 }, t("brain.param.gap_m")));
    if (v.lane.policy !== "keep") {
      lane.push(number(v.lane, { key: "d_max_m", min: 0.5, max: 10 }, t("brain.param.d_max_m")),
        number(v.lane, { key: "latency_s", min: 0, max: 1 }, t("brain.param.latency_s")));
    }
    if (v.pit.policy === "auto") pit.push(number(v.pit, { key: "reserve_laps", min: 0, max: 10 }, t("brain.param.reserve_laps")));
    if (v.pit.policy !== "off") pit.push(number(v.pit, { key: "throttle", min: 1, max: 15, whole: true }, t("brain.param.throttle")));
    raceBox.replaceChildren(...[
      field(t("brain.lanes"), select(LANE_POLICIES.map((x) => ({ value: x, label: t(`brain.lane.${x}`) })), v.lane.policy, (x) => { v.lane.policy = x; renderRace(); paint(); })),
      lane.length ? h("div", { style: GRID }, ...lane) : null,
      laneWhy,
      field(t("brain.pits"), select(PIT_POLICIES.map((x) => ({ value: x, label: t(`brain.pit.${x}`) })), v.pit.policy, (x) => { v.pit.policy = x; renderRace(); paint(); })),
      pit.length ? h("div", { style: GRID }, ...pit) : null,
      v.pit.policy !== "off" ? zone() : null,
      pitWhy,
      h("div.field", {}, h("span", { text: t("brain.tests") }),
        h("div", { style: { display: "flex", gap: "8px", flexWrap: "wrap" } },
          h("button.btn.sm", { type: "button", disabled: !live, onclick: () => ask("pit", "brain.pit_now_sent") }, t("brain.pit_now")),
          h("button.btn.sm", { type: "button", disabled: !live, onclick: () => ask("lane", "brain.lane_now_sent") }, t("brain.lane_now"))),
        h("span.faint", { text: t(live ? "brain.tests_hint" : "brain.tests_save_first") })),
    ].filter(Boolean));
  }

  // ------------------------------------------------------------ the live parts (text only: no rebuild at 20 Hz)
  function paint(state = store.state) {
    const inp = inputs(state, slot);
    const yes = (ok, no) => (ok ? t("bots.ai.yes") : t("bots.ai.no_why", { why: t(no) }));
    const rows = [
      [t("bots.ai.loc.source"), inp.source ? (inp.source === "sim" ? t("bots.ai.loc.sim") : inp.source) : t("bots.ai.loc.none")],
      [t("bots.ai.loc.age"), !inp.source ? "–" : inp.stale_s ? t("bots.ai.loc.stale", { s: inp.stale_s }) : t("bots.ai.loc.live")],
      [t("bots.ai.loc.lanes"), !inp.source ? "–" : inp.lanes ? t("bots.ai.yes") : t("bots.ai.loc.lanes_no")],
      [t("bots.ai.loc.speed"), yes(inp.speed, "brain.why.speed")],
      [t("bots.ai.loc.map"), yes(inp.map && inp.length, inp.map ? "brain.why.length" : "brain.why.map")],
    ];
    const sig = JSON.stringify(rows);
    if (locRows.dataset.sig !== sig) {
      locRows.dataset.sig = sig;
      locRows.replaceChildren(...rows.map(([k, val]) => h("div", {}, h("dt", { text: k }), h("dd", { text: val }))));
    }
    // the connector cards (name, status, link to their page), unless the virtual CU provides everything
    fillConnectors(locChips, inp.source === "sim" ? [] : state?.connectors || []);
    toggle(locChips, "hidden", !locChips.children.length);
    toggle(locBody, "ai-grey", !inp.source);

    const pilot = pilots.find((p) => p.name === v.pilot);
    const missing = pilotMissing(pilot, inp, refs);
    setText(pilotWhy, missing.length ? t("bots.ai.pilot.fallback", { why: whyText(missing) }) : "");
    toggle(pilotWhy, "hidden", !missing.length);
    const lw = lanePlannerWhy(inp), pw = pitPlannerWhy(inp, !!v.pit.zone);
    setText(laneWhy, lw && v.lane.policy !== "keep" ? t("bots.ai.race.stopped", { why: t(lw) }) : "");
    toggle(laneWhy, "hidden", !(lw && v.lane.policy !== "keep"));
    setText(pitWhy, pw && v.pit.policy !== "off" ? t("bots.ai.race.stopped", { why: t(pw) }) : "");
    toggle(pitWhy, "hidden", !(pw && v.pit.policy !== "off"));

    const brain = state?.bots?.find((b) => b.slot === slot)?.brain;
    const mine = brain && current?.kind === "brain" && brain.pilot === v.pilot ? brain.learned : null;
    setText(learned, mine
      ? t("bots.ai.learn.corners", { n: mine.corners ?? "–", faster: mine.faster, slower: mine.slower, unsure: mine.unsure })
      : t(["corners", "mpc"].includes(v.pilot) ? "bots.ai.learn.idle" : "bots.ai.learn.none"));
    toggle(learned, "faint", !mine);

    // simple view
    const bot = state?.bots?.find((b) => b.slot === slot);
    const running = bot?.driver === "profile" && bot.profile?.kind === "brain" && !!bot.brain;
    const set = (field, value) => { field.choice.value = value ?? "custom"; toggle(field.custom, "hidden", value != null); };
    set(levelField, levelNow() === "custom" ? null : levelNow());
    set(pitField, ["off", "auto"].includes(v.pit.policy) ? v.pit.policy : null);
    set(overtakeField, ["keep", "overtake"].includes(v.lane.policy) ? v.lane.policy : null);
    toggle(carDataRow, "hidden", !("car_data" in v.pilot_params));
    carData.input.checked = v.pilot_params.car_data !== false;
    const stuck = running && bot.brain.pilot_why === "pilot.why.stalled_switch";
    toggle(stalled, "hidden", !stuck);
    const c = running ? bot.brain.confidence : null;
    const known = c ? [c.corner, c.position].filter((x) => x != null) : [];
    const conf = known.length ? Math.min(...known) : null;
    toggle(confBox, "ai-grey", conf == null);
    confFill.style.width = conf == null ? "0%" : `${Math.round(conf * 100)}%`;
    confFill.style.backgroundColor = conf == null ? "transparent" : conf < LOW_CONF ? "var(--caution)" : "var(--go)";
    setText(confPct, conf == null ? "–" : `${Math.round(conf * 100)} %`);
    if (conf == null) confBar.removeAttribute("aria-valuenow"); else confBar.setAttribute("aria-valuenow", String(Math.round(conf * 100)));
    setText(confText, !running ? t("bots.ai.conf.idle") : conf == null ? t("bots.ai.conf.blind")
      : conf >= LOW_CONF ? t("bots.ai.conf.ok") : t(c.position != null && c.position <= (c.corner ?? 1) ? "bots.ai.conf.position" : "bots.ai.conf.corner"));
    toggle(confText, "faint", conf == null || conf >= LOW_CONF);
    setText(locLine, !inp.source ? t("bots.ai.loc.line_none")
      : t(inp.stale_s ? "bots.ai.loc.line_stale" : "bots.ai.loc.line", { src: inp.source === "sim" ? t("bots.ai.loc.sim") : inp.source.toUpperCase(), s: inp.stale_s }));
  }

  renderPilot();
  renderRace();
  paint();
  load();
  const off = [
    onState((state) => { if (root.isConnected) paint(state); else off.forEach((f) => f()); }),
    onEvent("log", (entry) => { if (root.isConnected && entry?.key === "reference_saved") load(); }),
  ];
  return { simple, advanced: root };
}
