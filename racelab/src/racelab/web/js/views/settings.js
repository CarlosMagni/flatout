// Settings screen: the car setup through the CU keys (moved from System) and the
// plugins (switch, status, what a plugin lets you set under its switch).
import { IDLE_STATES, h } from "../dom.js";
import { lang, t } from "../i18n.js";
import { readJson, store, writeJson } from "../store.js";
import { Segmented, Toggle, confirmModal, fillConnectors, panel, run, toast } from "../ui/components.js";
import { mountSlot } from "../plugins.js";
import { CATEGORIES, listenWhy, naturalOn, onVoiceChange, say, saveVoice, speakWhy, takeOver, voiceSettings, voiceStatus } from "../voice.js";

const LIVE_KEY = "racelab.liveprogram";
const LIVE_FIELDS = [
  { id: "speed", def: 10 },  // factory levels (manual): speed 10, brake 10, tank 7
  { id: "brake", def: 10 },
  { id: "fuel", def: 7 },
];

// a range input's filled part (CSS --fill), kept in step with its value
function paintFill(input) {
  const { min, max, value } = input;
  input.style.setProperty("--fill", `${((value - min) / (max - min)) * 100}%`);
}

// A level (1..10) as the CU's five lights show it while SPEED/BRAKE/FUEL is open (V339 state 7):
// the lights before steady, then the level's own light, steady for an even level, blinking for odd.
function LevelLights() {
  const leds = Array.from({ length: 5 }, () => h("i.light"));
  const el = h("div.lights.level-lights", { role: "img" }, leds);
  return {
    el,
    set(level) {
      const k = Math.ceil(level / 2) - 1;
      leds.forEach((led, i) => {
        led.classList.toggle("on", i <= k);
        led.classList.toggle("flash", i === k && level % 2 === 1);
      });
      el.setAttribute("aria-label", t("live.recal_leds", { level }));
    },
  };
}

// a switch with its name, what it does and what it is doing now (`status`, in words); when this browser cannot
// do it, disabled with the reason
function voiceSwitch(name, text, on, why, status, onChange) {
  const sw = Toggle(on && !why, onChange, name);
  sw.input.disabled = !!why;
  return h("div.switch-row", {}, sw.el,
    h("span.switch-text", { onclick: () => sw.input.click() },
      h("span", { text: name }), h("span.dim", { text }),
      why ? h("span.dim.ext-why", { text: why }) : status));
}

const STATUS_TONE = { on: "ok", listening: "ok", paused: "caution", other_tab: "caution", denied: "stop", failing: "stop" };

// a manifest's words ({"en": …, "fr": …}) in the UI language
const words = (byLang) => byLang?.[lang] || byLang?.en || "";

// why a plugin cannot be switched on now (state.plugins[].why), in the UI language
function whyText(why, state) {
  if (why === "busy") return t("mode.busy");
  const reason = t(`mode.why.${why}`, { version: state.link?.version ?? "?" });
  return t("mode.advanced_unavailable", { why: reason });
}

export class SettingsView {
  constructor(root) {
    this.root = root;
    this.sig = null;
    const carPanel = this.buildCarSetup();
    // what a plugin lets you set: slot settings.under.<id>, shown under its switch while it is on
    this.slotHosts = {};
    root.append(h("div.screen.sys", {},
      h("h1.page", { text: t("nav.settings") }),
      h("div.sys-cols", {},
        h("div.sys-col", {}, carPanel, this.buildVoice()),
        h("div.sys-col", {}, this.buildExtensions()))));
  }

  // the host of a plugin's settings slot, built on first use and kept (the rows are redrawn)
  slotHost(id) {
    if (!this.slotHosts[id]) {
      const el = h("div.plugin-settings");
      this.slotHosts[id] = { el, slot: mountSlot(`settings.under.${id}`, el) };
    }
    return this.slotHosts[id].el;
  }

  destroy() {
    Object.values(this.slotHosts).forEach((x) => x.slot.destroy());
  }

  // ------------------------------------------------------------ extensions

  // What goes beyond running a race: the plugins (plugins.py). Drawn from their manifests only
  // (meta.plugins: name, summary, what it adds) and their state (state.plugins); nothing here knows one.
  buildExtensions() {
    this.pluginRows = h("div.ext-list");
    this.pluginSig = "";
    // connector cards (status + link to a plugin's own page), started here or by hand
    this.connectorChips = h("div.connector-chips.left");
    return panel(t("ext.panel"), h("div.ext-list", {}, this.pluginRows, this.connectorChips),
      h("span.faint", { text: t("ext.sub") }));
  }

  paintPlugins(state) {
    const texts = Object.fromEntries((store.meta?.plugins || []).map((m) => [m.id, m]));
    const list = (state.plugins || []).filter((p) => texts[p.id]);
    const sig = JSON.stringify([list, state.link?.version]);
    if (sig === this.pluginSig) return;
    this.pluginSig = sig;
    this.pluginRows.replaceChildren(...list.map((p) => {
      const m = texts[p.id];
      const name = words(m.name);
      const sw = Toggle(p.on || p.installing, (on) => this.setPlugin(p, m, on, sw), name);
      // a reason only blocks switching on, except a running session (bots: the mode is locked)
      const blocked = p.why === "busy" || (!p.on && !!p.why);
      sw.input.disabled = p.installing || blocked;
      // plain words on screen; the technical reason (pip, exit code) only in the tooltip
      const status = p.installing ? t("ext.installing")
        : p.error ? t(p.installed ? "ext.crashed" : "ext.install_failed")
        : blocked ? whyText(p.why, state)
        : p.on && (p.running || m.kind === "python") ? t("ext.running")
        : !p.installed ? t("ext.not_installed") : "";
      return h("div.ext-row", {},
        h("div.switch-row", {}, sw.el,
          h("span.switch-text", { onclick: () => sw.input.click() },
            h("span", { text: name }),
            h("span.dim", { text: words(m.summary) }),
            status ? h(`span.dim${p.error || blocked ? ".ext-why" : ""}`, { text: status, title: p.error || "" }) : null)),
        p.on ? this.slotHost(p.id) : null);
    }));
  }

  async setPlugin(p, m, on, sw) {
    if (on && !p.installed) {
      const adds = (m.adds?.[lang] || m.adds?.en || []);
      const body = h("div.ext-popup", {},
        h("p", { text: words(m.summary) }),
        adds.length ? h("p.ext-adds", { text: t("ext.adds") }) : null,
        adds.length ? h("ul", {}, adds.map((line) => h("li", { text: line }))) : null,
        h("p.dim", { text: [m.download_mb ? t("ext.download_size", { mb: m.download_mb }) : "",
          t(m.kind === "python" ? "ext.install_restart" : "ext.install_no_restart")].filter(Boolean).join(" ") }));
      if (!await confirmModal({ title: t("ext.install_title", { name: words(m.name) }), body, confirmLabel: t("ext.install_go") })) {
        sw.input.checked = false;
        return;
      }
    }
    try {
      // the bots' own words (their switch is the mode), else "Extension on: <name>"
      const done = p.id === "bots" ? t(on ? "mode.set_advanced" : "mode.set_classic")
        : t(on ? "srv.addon_on" : "srv.addon_off", { name: words(m.name) });
      await run("plugin.set", { plugin: p.id, on }, p.installed || !on ? done : null);
    } catch {
      sw.input.checked = !on;
    }
  }

  // ------------------------------------------------------------ voice (this device only: voice.js)

  buildVoice() {
    const v = voiceSettings();
    const cats = h(`fieldset.voice-cats${v.announce && !speakWhy() ? "" : ".hidden"}`, {},
      h("legend", { text: t("voice.cats") }),
      CATEGORIES.map((c) => {
        const box = h("input", { type: "checkbox" });
        box.checked = v.cats[c];
        box.addEventListener("change", () => saveVoice({ cats: { ...voiceSettings().cats, [c]: box.checked } }));
        return h("label", {}, box, t(`voice.cat.${c}`));
      }));
    // the voice: the browser's, or the natural one RaceLab makes (French only, installed on demand)
    const engineSeg = Segmented([{ value: "browser", label: t("voice.engine.browser") },
      { value: "natural", label: t("voice.engine.natural") }], v.engine, (e) => {
      saveVoice({ engine: e });
      paintEngine();
    }, t("voice.engine"));
    const engineNote = h("span.voice-status", { role: "status", "aria-live": "polite" });
    const installBtn = h("button.btn", { type: "button", onclick: () => run("voice.install").catch(() => {}) }, t("voice.natural.install"));
    const fill = h("div.fw-fill");
    const bar = h("div.fw-bar.voice-bar", { role: "progressbar", "aria-label": t("voice.engine") }, fill);
    const testBtn = h("button.btn", { type: "button", onclick: () => say(t("voice.test_phrase")) }, t("voice.test"));
    const engine = h("div.voice-engine", {},
      h("span.voice-engine-label", { text: t("voice.engine") }), engineSeg.el, testBtn, installBtn, bar, engineNote);
    const paintEngine = () => {
      const vs = store.state?.voice, natural = voiceSettings().engine === "natural";
      engineSeg.buttons[1].disabled = lang !== "fr";
      engineSeg.set(lang !== "fr" ? "browser" : voiceSettings().engine);
      const busy = !!vs?.installing, ready = naturalOn();
      let note = "", tone = "";
      if (lang !== "fr") note = t("voice.natural.fr_only");
      else if (busy) {
        note = vs.stage === "package" ? t("voice.natural.package")
          : t("voice.natural.model", { pct: vs.total ? `${Math.floor((vs.done / vs.total) * 100)} %` : "…" });
        tone = "caution";
        fill.style.width = vs.stage === "model" && vs.total ? `${(vs.done / vs.total) * 100}%` : "100%";
      } else if (vs?.error && !vs.available) { note = t("voice.natural.failed", { error: vs.error }); tone = "stop"; }
      else if (natural && ready) { note = t("voice.natural.ready"); tone = "ok"; }
      else if (natural) { note = t("voice.natural.not_ready"); tone = "caution"; }
      engineNote.textContent = note;
      engineNote.className = `voice-status${tone ? ` ${tone}` : ""}${note ? "" : " hidden"}`;
      installBtn.classList.toggle("hidden", lang !== "fr" || !natural || !vs || vs.available || busy);
      bar.classList.toggle("hidden", !busy);
      bar.setAttribute("aria-valuenow", String(Math.round(parseFloat(fill.style.width) || 0)));
    };
    // what each one is doing, in words (never by the switch's colour alone), kept up to date
    const status = () => h("span.voice-status", { role: "status", "aria-live": "polite" });
    const speakState = status(), listenState = status();
    const paint = () => {
      const s = voiceStatus();
      for (const [el, key] of [[speakState, s.speak], [listenState, s.listen]]) {
        el.textContent = key ? t(`voice.state.${key}`) : "";
        el.className = `voice-status${key ? ` ${STATUS_TONE[key]}` : " hidden"}`;
      }
    };
    onVoiceChange(() => { paint(); paintEngine(); });
    paintEngine();
    const announce = voiceSwitch(t("voice.announce"), t("voice.announce_text"), v.announce, speakWhy(), speakState, (on) => {
      saveVoice({ announce: on });
      cats.classList.toggle("hidden", !on);
      if (on) { takeOver(); say(t("voice.test_phrase")); } // this click also lets the browser speak later
    });
    const stop = voiceSwitch(t("voice.stop"), t("voice.stop_text"), v.stop, listenWhy(), listenState, (on) => {
      saveVoice({ stop: on });
      if (on) takeOver();
    });
    paint();
    return h("div.voice-card", {}, panel(t("voice.panel"), h("div.ext-list", {},
      h("div.ext-row", {}, announce, engine, cats),
      h("div.ext-row", {}, stop,
        h("p.warn-line", { text: t("voice.stop_extra") }),
        h("p.note", { text: t("voice.stop_privacy") }))),
    h("span.faint", { text: t("voice.sub") })));
  }

  // ------------------------------------------------------------ car setup (CU keys)

  buildCarSetup() {
    const mem = readJson(LIVE_KEY, {});
    this.liveSliders = {};
    this.liveRecal = {};
    this.liveGo = {};
    const rows = LIVE_FIELDS.map((f) => {
      const start = String(mem[f.id] ?? f.def);
      const value = h("output.live-val", { text: start });
      const slider = h("input.live-slider", {
        type: "range", min: "1", max: "10", step: "1", value: start,
        "aria-label": t(`garage.${f.id}`),
      });
      slider.addEventListener("input", () => { value.textContent = slider.value; paintFill(slider); this.paintPlan(f.id); });
      paintFill(slider);
      // re-sync: move the slider until these lights look like the CU's, then confirm
      const leds = LevelLights();
      const sel = h("input.recal-slider", { type: "range", min: "1", max: "10", step: "1", value: start,
        "aria-label": t("live.recal_tip") });
      const selVal = h("output.live-val", { text: start });
      sel.addEventListener("input", () => { leds.set(Number(sel.value)); selVal.textContent = sel.value; paintFill(sel); });
      leds.set(Number(start));
      const ok = h("button.recal-ok", { type: "button", title: t("live.recal_ok"), onclick: () => this.recalibrate(f.id, true) }, "\u2713");
      const no = h("button.recal-no", { type: "button", title: t("live.recal_cancel"), onclick: () => this.recalibrate(f.id, false) }, "\u2715");
      const edit = h("div.recal-edit", { hidden: true },
        h("span.recal-hint", { text: t("live.recal_match") }), leds.el, sel, selVal, ok, no);
      const recal = h("button.recal-btn", { type: "button", title: t("live.recal_tip"), "aria-label": t("live.recal_tip"), onclick: () => this.recalibrate(f.id) }, "\u21bb");
      // each setting is programmed on its own, at the slider's level, changed or not (re-sends it to the car)
      const go = h("button.btn.sm.primary.live-go", { type: "button", disabled: true, onclick: () => this.liveProgram(f.id) }, t("live.go"));
      this.liveRecal[f.id] = { sel, edit, recal, leds, selVal };
      this.liveSliders[f.id] = slider;
      this.liveGo[f.id] = go;
      return h("div.live-field", {},
        h("div.live-row", {}, h("span.live-name", { text: t(`garage.${f.id}`) }), slider, value, go, recal), edit);
    });
    LIVE_FIELDS.forEach((f) => this.paintPlan(f.id));
    this.livePanel = panel(t("sys.live_program"), h("div.car-setup", {},
      h("p.warn-line", { text: t("live.warn") }),
      ...rows,
      h("p.note", { text: t("live.note") })));
    return this.livePanel;
  }

  // what a press on a row's Programmer does, in its tooltip: from the level last set, the key presses
  paintPlan(field) {
    const from = readJson(LIVE_KEY, {})[field] ?? LIVE_FIELDS.find((f) => f.id === field).def;
    const to = Number(this.liveSliders[field].value);
    this.liveGo[field].title = t("live.plan", { field: t(`garage.${field}`), from, to, n: (to - from + 10) % 10 });
  }

  async recalibrate(field, confirm) {
    const r = this.liveRecal[field];
    if (confirm === undefined) {
      r.edit.hidden = !r.edit.hidden;
      r.recal.classList.toggle("on", !r.edit.hidden);
      if (!r.edit.hidden) {
        r.sel.value = this.liveSliders[field].value;
        paintFill(r.sel);
        r.leds.set(Number(r.sel.value));
        r.selVal.textContent = r.sel.value;
        await run("cu.press", { button: field });  // the CU shows that level display
        toast(t("live.recal_open"));
      }
      return;
    }
    if (confirm) {
      const mem = readJson(LIVE_KEY, {});
      mem[field] = Number(r.sel.value);
      writeJson(LIVE_KEY, mem);
      toast(t("live.recal_done", { field: t(`garage.${field}`), level: r.sel.value }));
    }
    r.edit.hidden = true;
    r.recal.classList.remove("on");
    await run("cu.press", { button: "pace" });     // leave the display, nothing validated
    this.paintPlan(field);
  }

  async liveProgram(field) {
    const mem = readJson(LIVE_KEY, {});
    const current = mem[field] ?? LIVE_FIELDS.find((f) => f.id === field).def;
    const level = Number(this.liveSliders[field].value);
    const go = this.liveGo[field];
    go.disabled = true;
    try {
      await run("car.program_live", { field, level, current },
        t("live.done", { field: t(`garage.${field}`), from: current, to: level }));
      mem[field] = level;
      writeJson(LIVE_KEY, mem);
    } catch { /* toast already shown */ }
    this.paintPlan(field);
    this.sig = null;  // the next update re-enables the buttons
    if (store.state) this.update(store.state);
  }

  // ------------------------------------------------------------ state

  update(state) {
    const connected = state.link.state === "connected";
    const busy = !IDLE_STATES.has(state.session.state);
    fillConnectors(this.connectorChips, state.connectors);
    this.paintPlugins(state);
    Object.values(this.slotHosts).forEach((x) => x.slot.update(state));
    const sig = `${connected}|${busy}`;
    if (sig === this.sig) return;
    this.sig = sig;

    Object.values(this.liveGo).forEach((b) => { b.disabled = !connected || busy; });
    this.livePanel.classList.toggle("locked", busy);
  }
}
