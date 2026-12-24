// Bots plugin, Settings: the external controllers (keyboard / gamepad) that drive a car on the
// manual path, exactly like the fader (slot settings.under.bots, under the Bots switch). The input
// hub that reads them and the sinks that send bot.throttle / bot.lane / estop stay in the core
// (input.js, app.js).
import { IDLE_STATES, h, setText } from "/ui/js/dom.js";
import { t } from "/ui/js/i18n.js";
import { botSlots, botsUnavailable } from "/ui/js/store.js";
import { Choice, Segmented, Toggle, toast } from "/ui/js/ui/components.js";
import { firstPressedButton, hub, keyLabel, padList, readControllers, writeControllers } from "/ui/js/input.js";

export function controllers() {
  const c = new Controllers();
  return { el: c.el, update: (state) => c.update(state), destroy: () => c.destroy() };
}

class Controllers {
  constructor() {
    this.sig = null;
    this.list = readControllers();
    this._capture = null;
    this._padsSig = "";
    this._laneSeen = [0, 0];
    this._estopSeen = [0, 0];
    this.el = this.build();
    this.ctlPlayers.forEach((_, i) => this.refreshPlayer(i));
    this._meter = setInterval(() => this.paintMeters(), 80);
  }

  destroy() {
    clearInterval(this._meter);
    this._capture?.();
  }

  build() {
    this.ctlNote = h("p.warn-line", { hidden: true });
    this.ctlPlayers = [0, 1].map((i) => this.buildPlayer(i));
    this.ctlPanel = h("div.ext-sub", {},
      h("h3", { text: t("bots.ctl.panel") }),
      h("div.controllers", {}, this.ctlNote, ...this.ctlPlayers.map((p) => p.el), h("p.note", { text: t("bots.ctl.note") })));
    return this.ctlPanel;
  }

  buildPlayer(i) {
    const save = () => { writeControllers(this.list); hub.setPlayers(this.list); };
    const p = this.list[i];

    const enable = Toggle(!!p.enabled, (on) => { p.enabled = on; save(); this.refreshPlayer(i); }, t("bots.ctl.player", { n: i + 1 }));
    const slotSel = Choice([], { label: t("garage.car"), onChange: (x) => { p.slot = Number(x); save(); } });
    const paintSlots = () => {
      slotSel.setOptions(Array.from({ length: botSlots() }, (_, n) => ({ value: n, label: String(n + 1) })));
      slotSel.value = p.slot;
    };
    paintSlots();
    const typeSeg = Segmented([
      { value: "keyboard", label: t("bots.ctl.keyboard") },
      { value: "gamepad", label: t("bots.ctl.gamepad") },
    ], p.type, (v) => { p.type = v; save(); this.refreshPlayer(i); }, t("bots.ctl.type"));

    // keyboard: capture the next pressed key
    const keyRow = (labelKey, prop) => {
      const btn = h("button.ctl-capture");
      const paint = () => setText(btn, keyLabel(p[prop]));
      paint();
      btn.addEventListener("click", () => this.captureKey(btn, paint, (code) => { p[prop] = code; save(); paint(); }));
      return h("div.ctl-row", {}, h("span.ctl-label", { text: t(labelKey) }), btn);
    };
    const kmSeg = Segmented([
      { value: "hold", label: t("bots.ctl.km_hold") },
      { value: "updown", label: t("bots.ctl.km_updown") },
    ], p.key_mode || "hold", (v) => { p.key_mode = v; save(); this.refreshPlayer(i); }, t("bots.ctl.keymode"));
    const downRow = keyRow("bots.ctl.down", "down");
    const kb = h("div.ctl-block", {},
      h("div.ctl-row", {}, h("span.ctl-label", { text: t("bots.ctl.keymode") }), kmSeg.el),
      keyRow("bots.ctl.up", "up"),
      downRow,
      keyRow("bots.ctl.lane", "lane"),
      h("div.ctl-row", {}, h("span.ctl-label", { text: t("bots.ctl.estop") }),
        h("span.ctl-val.ctl-fixed", { title: t("bots.ctl.estop_fixed_tip") }, t("bots.ctl.estop_fixed"))),
      h("p.note", { text: t("bots.ctl.km_note") }));

    // gamepad: device, throttle axis (auto-detect captures the rest value), buttons
    const padSel = Choice([], { label: t("bots.ctl.pad"), onChange: (x) => { p.pad = x; save(); } });
    const axisOut = h("span.ctl-val");
    const detectBtn = h("button.ctl-capture", {}, t("bots.ctl.detect"));
    detectBtn.addEventListener("click", () => {
      if (hub.detectAxis(i)) setText(detectBtn, t("bots.ctl.detect_wait"));
      else toast(t("bots.ctl.no_pad"), "warn");
    });
    const invert = Toggle(!!p.invert, (on) => { p.invert = on; save(); }, t("bots.ctl.invert"));
    const btnRow = (labelKey, prop) => {
      const btn = h("button.ctl-capture", { text: String(p[prop]) });
      const paint = () => setText(btn, String(p[prop]));
      btn.addEventListener("click", () => this.capturePadButton(btn, paint, (n) => { p[prop] = n; save(); paint(); }));
      return h("div.ctl-row", {}, h("span.ctl-label", { text: t(labelKey) }), btn);
    };
    const pad = h("div.ctl-block", {},
      h("div.ctl-row", {}, h("span.ctl-label", { text: t("bots.ctl.pad") }), padSel.el),
      h("div.ctl-row", {}, h("span.ctl-label", { text: t("bots.ctl.detect") }), detectBtn, axisOut),
      h("div.ctl-row", {}, h("span.ctl-label", { text: t("bots.ctl.invert") }), invert.el),
      btnRow("bots.ctl.lane", "laneButton"),
      btnRow("bots.ctl.estop", "estopButton"));

    // shared sliders
    const slider = (labelKey, prop, min, max, step, fmt) => {
      const val = h("span.ctl-val", { text: fmt(p[prop]) });
      const input = h("input.ctl-range", { type: "range", min: String(min), max: String(max), step: String(step), value: String(p[prop]), "aria-label": t(labelKey) });
      input.addEventListener("input", () => { p[prop] = Number(input.value); setText(val, fmt(input.value)); save(); });
      return h("div.ctl-row", {}, h("span.ctl-label", { text: t(labelKey) }), input, val);
    };
    const dzRow = slider("bots.ctl.deadzone", "deadzone", 0, 0.4, 0.01, (v) => `${Math.round(v * 100)}%`);
    const curveRow = slider("bots.ctl.curve", "curve", 0.6, 2, 0.1, (v) => Number(v).toFixed(1));
    const rampRow = slider("bots.ctl.ramp", "ramp_ms", 100, 1500, 50, (v) => `${v} ms`);

    // live test meter
    const meterFill = h("i");
    const meterVal = h("span.ctl-val");
    const laneDot = h("i.ctl-dot", { title: t("bots.ctl.lane") });
    const estopDot = h("i.ctl-dot", { title: t("bots.ctl.estop") });
    const meter = h("div.ctl-row.ctl-test", {},
      h("span.ctl-label", { text: t("bots.ctl.test") }),
      h("div.ctl-bar", {}, meterFill), meterVal, laneDot, estopDot);

    const body = h("div.ctl-body", {}, kb, pad, dzRow, curveRow, rampRow, meter, h("p.note", { text: t("bots.ctl.test_hint") }));
    const el = h("section.ctl-player", {},
      h("div.ctl-head", {}, enable.el, h("span.ctl-name", { text: t("bots.ctl.player", { n: i + 1 }) }), h("span.ctl-label", { text: t("garage.car") }), slotSel.el, typeSeg.el),
      body);
    return { el, paintSlots, body, kb, pad, rampRow, dzRow, curveRow, meterFill, meterVal, laneDot, estopDot, detectBtn, axisOut, padSel, typeSeg, kmSeg, downRow };
  }

  refreshPlayer(i) {
    const ui = this.ctlPlayers[i];
    if (!ui) return;
    const p = this.list[i];
    ui.body.hidden = !p.enabled;
    ui.kb.hidden = p.type !== "keyboard";
    ui.pad.hidden = p.type !== "gamepad";
    ui.rampRow.hidden = p.type !== "keyboard";
    ui.typeSeg.set(p.type);
    ui.kmSeg.set(p.key_mode || "hold");
    ui.downRow.hidden = (p.key_mode || "hold") !== "updown";
    ui.dzRow.hidden = p.type !== "gamepad";       // dead zone and curve are
    ui.curveRow.hidden = p.type !== "gamepad";    // stick things, not key things
    setText(ui.axisOut, `${t("bots.ctl.axis", { n: p.axis })}  (${Number(p.rest).toFixed(2)})`);
    this.paintPads(i);
  }

  paintPads(i) {
    const ui = this.ctlPlayers[i];
    if (!ui) return;
    const current = this.list[i].pad;
    const pads = padList();
    ui.padSel.setOptions([{ value: "", label: t("bots.ctl.any_pad") },
      ...pads.map((g) => ({ value: g.id, label: g.id.slice(0, 28), title: g.id }))]);
    ui.padSel.value = current && pads.some((g) => g.id === current) ? current : "";
  }

  captureKey(btn, repaint, cb) {
    if (this._capture) this._capture();
    setText(btn, t("bots.ctl.press_key"));
    const onKey = (ev) => {
      if (ev.code === "Escape") { cleanup(); return; } // Escape stays the E-STOP: cancel, let it through
      ev.preventDefault(); ev.stopPropagation(); cleanup(); cb(ev.code); };
    const cleanup = () => {
      removeEventListener("keydown", onKey, true);
      if (this._capture === cleanup) this._capture = null;
      repaint();
    };
    addEventListener("keydown", onKey, true);
    this._capture = cleanup;
    setTimeout(() => { if (this._capture === cleanup) cleanup(); }, 6000);
  }

  capturePadButton(btn, repaint, cb) {
    if (this._capture) this._capture();
    setText(btn, t("bots.ctl.press_btn"));
    const started = performance.now();
    const done = (hit) => {
      clearInterval(iv);
      repaint();
      if (hit) cb(hit.button);
    };
    const iv = setInterval(() => {
      const hit = firstPressedButton();
      if (hit || performance.now() - started > 6000) done(hit);
    }, 60);
    this._capture = () => { clearInterval(iv); repaint(); };
  }

  paintMeters() {
    this.ctlPlayers.forEach((ui, i) => {
      const v = hub.live[i] ?? 0;
      setText(ui.meterVal, `${v}/15`);
      ui.meterFill.style.width = `${Math.round((v / 15) * 100)}%`;
      if ((hub.laneCount[i] || 0) !== this._laneSeen[i]) {
        this._laneSeen[i] = hub.laneCount[i];
        ui.laneDot.classList.add("on");
        setTimeout(() => ui.laneDot.classList.remove("on"), 250);
      }
      if ((hub.estopCount[i] || 0) !== this._estopSeen[i]) {
        this._estopSeen[i] = hub.estopCount[i];
        ui.estopDot.classList.add("on");
        setTimeout(() => ui.estopDot.classList.remove("on"), 800);
      }
    });
  }

  update(state) {
    const connected = state.link.state === "connected";
    const busy = !IDLE_STATES.has(state.session.state);
    const advanced = state.mode === "advanced";
    const why = botsUnavailable(state);   // reason bots cannot run here (null: they can)
    const padsSig = padList().map((g) => g.id).join("|");
    const sig = `${state.mode}|${connected}|${busy}|${padsSig}|${hub.detect?.player ?? ""}|${why ?? ""}|${botSlots()}`;
    if (sig === this.sig) return;
    this.sig = sig;

    // the controllers drive through the software drivers: usable only with a
    // bot-capable CU, connected, in advanced mode
    const drivable = advanced && connected && !why;
    this.ctlNote.hidden = drivable;
    if (!drivable) setText(this.ctlNote, why ? t("mode.advanced_unavailable", { why }) : t("bots.ctl.offline"));
    this.ctlPlayers.forEach((ui, i) => {
      ui.el.classList.toggle("locked", !drivable);
      ui.paintSlots();
      if (padsSig !== this._padsSig) this.paintPads(i);
      if (ui.detectBtn) setText(ui.detectBtn, hub.detect?.player === i ? t("bots.ctl.detect_wait") : t("bots.ctl.detect"));
      setText(ui.axisOut, `${t("bots.ctl.axis", { n: this.list[i].axis })}  (${Number(this.list[i].rest).toFixed(2)})`);
    });
    this._padsSig = padsSig;
  }
}
