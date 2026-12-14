// The AI panel of a bot's drawer (race brain profile), in four blocks: Localisation (where the
// positions come from), Pilot (corners / target / mpc / copy), Race intelligence (lane and pit
// planners) and Learning (reference laps, recording, what the corners pilot learnt). Every block
// says what it can do right now and, greyed, why not. Not a page: race.js puts it in the drawer.
import { dateTime, h, lapTime, setText, toggle } from "../dom.js";
import { t, tOr } from "../i18n.js";
import { onEvent, onState, store } from "../store.js";
import { Choice, Toggle, confirmModal, fillConnectors, panel, run } from "../ui/components.js";

const LANE_POLICIES = ["keep", "fastest", "overtake", "alternate"];
const PIT_POLICIES = ["off", "auto", "now"];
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

export function aiPanel(v, slot, current) {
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
      apply(await run("ai.record", { on }, t(on ? "ai.learn.record_on" : "ai.learn.record_off")));
    } catch {
      recordToggle.input.checked = !on;
    }
  }, t("ai.learn.record"));
  const refList = h("div", { style: { display: "flex", flexDirection: "column", gap: "6px" } });
  const learned = h("p.dim.small", { style: { margin: 0 } });
  const learnBody = h("div", { style: STACK },
    h("label.debug-row", {}, recordToggle.el, h("span", { text: t("ai.learn.record") })),
    h("p.note", { text: t("ai.learn.record_hint"), style: { margin: 0 } }),
    h("div", {}, h("div.faint", { text: t("ai.learn.refs"), style: { marginBottom: "6px" } }), refList),
    h("div", {}, h("div.faint", { text: t("ai.learn.pilot"), style: { marginBottom: "6px" } }), learned));

  const root = h("div.ai-panel", { style: STACK },
    panel(t("ai.loc.title"), locBody),
    panel(t("ai.pilot.title"), pilotBox),
    panel(t("ai.race.title"), raceBox),
    panel(t("ai.learn.title"), learnBody));

  // ------------------------------------------------------------ the references (server)
  const apply = (data) => {
    refs = data.references || [];
    record = !!data.record;
    recordToggle.input.checked = record;
    refList.replaceChildren(...(refs.length ? refs.map((r) => h("div", { style: { display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" } },
      h("span", { text: r.driver, style: { flex: "1", fontWeight: "560" } }),
      h("span.mono", { text: lapTime(r.ms) }),
      r.date ? h("span.faint.small", { text: dateTime(Date.parse(r.date) / 1000) }) : null,
      h("button.btn.sm.danger", { type: "button", text: t("ai.learn.delete"), "aria-label": t("ai.learn.delete_aria", { name: r.driver }), onclick: () => forget(r) })))
      : [h("p.note.faint", { text: t("ai.learn.refs_none"), style: { margin: 0 } })]));
    renderPilot();
  };
  const load = () => run("ai.references").then(apply).catch(() => {});
  const forget = async (r) => {
    if (await confirmModal({ title: t("ai.learn.delete_title"), text: t("ai.learn.delete_text", { name: r.driver, time: lapTime(r.ms) }), confirmLabel: t("ai.learn.delete"), danger: true })) {
      run("ai.reference.delete", { driver: r.key }, t("ai.learn.deleted")).then(apply).catch(() => {});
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
      v.pilot_params = { ...(pilots.find((p) => p.name === name)?.defaults || {}) };
      renderPilot();
      paint();
    });
    const referencePick = (spec) => {
      const known = new Set(refs.map((r) => r.key));
      const options = [{ value: "best", label: t("ai.ref.best") },
        ...refs.map((r) => ({ value: r.key, label: `${r.driver} · ${lapTime(r.ms)}` }))];
      if (v.pilot_params[spec.key] !== "best" && !known.has(v.pilot_params[spec.key])) {
        options.push({ value: v.pilot_params[spec.key], label: t("ai.ref.missing", { key: v.pilot_params[spec.key] }), disabled: true });
      }
      return field(tOr(spec.label_key, spec.key), select(options, v.pilot_params[spec.key], (x) => { v.pilot_params[spec.key] = x; }));
    };
    // Niveau (simple panel): scales every target speed of the bot, 0.5..1
    const levelText = h("span");
    const level = h("input", { type: "range", min: "0.5", max: "1", step: "0.05", "aria-label": t("ai.level", { pct: "" }) });
    level.value = String(v.pilot_params.level ?? 1);
    const showLevel = () => setText(levelText, t("ai.level", { pct: Math.round(parseFloat(level.value) * 100) }));
    level.addEventListener("input", () => { v.pilot_params.level = parseFloat(level.value); showLevel(); });
    showLevel();
    // Boldness (advanced only, MPC): automatic by default, a number to override it
    const manual = typeof v.pilot_params.risk === "number";
    const riskSel = select([{ value: "auto", label: t("ai.risk.auto") }, { value: "manual", label: t("ai.risk.manual") }], manual ? "manual" : "auto", (x) => {
      v.pilot_params.risk = x === "auto" ? "auto" : 0.5;
      renderPilot();
    });
    const riskBox = v.pilot === "mpc" ? h("details", {}, h("summary", { text: t("ai.risk.title") }),
      h("div", { style: STACK }, field(t("ai.risk.mode"), riskSel),
        manual ? number(v.pilot_params, { key: "risk", min: 0, max: 100, scale: 100 }, tOr("pilot.mpc.risk", "risk")) : null)) : null;
    if (riskBox && manual) riskBox.open = true;
    pilotBox.replaceChildren(
      field(t("brain.pilot"), pilotSel),
      h("label.field", {}, levelText, level, h("span.faint", { text: t("ai.level_hint") })),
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
    const yes = (ok, no) => (ok ? t("ai.yes") : t("ai.no_why", { why: t(no) }));
    const rows = [
      [t("ai.loc.source"), inp.source ? (inp.source === "sim" ? t("ai.loc.sim") : inp.source) : t("ai.loc.none")],
      [t("ai.loc.age"), !inp.source ? "–" : inp.stale_s ? t("ai.loc.stale", { s: inp.stale_s }) : t("ai.loc.live")],
      [t("ai.loc.lanes"), !inp.source ? "–" : inp.lanes ? t("ai.yes") : t("ai.loc.lanes_no")],
      [t("ai.loc.speed"), yes(inp.speed, "brain.why.speed")],
      [t("ai.loc.map"), yes(inp.map && inp.length, inp.map ? "brain.why.length" : "brain.why.map")],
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
    setText(pilotWhy, missing.length ? t("ai.pilot.fallback", { why: whyText(missing) }) : "");
    toggle(pilotWhy, "hidden", !missing.length);
    const lw = lanePlannerWhy(inp), pw = pitPlannerWhy(inp, !!v.pit.zone);
    setText(laneWhy, lw && v.lane.policy !== "keep" ? t("ai.race.stopped", { why: t(lw) }) : "");
    toggle(laneWhy, "hidden", !(lw && v.lane.policy !== "keep"));
    setText(pitWhy, pw && v.pit.policy !== "off" ? t("ai.race.stopped", { why: t(pw) }) : "");
    toggle(pitWhy, "hidden", !(pw && v.pit.policy !== "off"));

    const brain = state?.bots?.find((b) => b.slot === slot)?.brain;
    const mine = brain && current?.kind === "brain" && brain.pilot === v.pilot ? brain.learned : null;
    setText(learned, mine
      ? t("ai.learn.corners", { n: mine.corners ?? "–", faster: mine.faster, slower: mine.slower, unsure: mine.unsure })
      : t(["corners", "mpc"].includes(v.pilot) ? "ai.learn.idle" : "ai.learn.none"));
    toggle(learned, "faint", !mine);
  }

  renderPilot();
  renderRace();
  paint();
  load();
  const off = [
    onState((state) => { if (root.isConnected) paint(state); else off.forEach((f) => f()); }),
    onEvent("log", (entry) => { if (root.isConnected && entry?.key === "reference_saved") load(); }),
  ];
  return root;
}
