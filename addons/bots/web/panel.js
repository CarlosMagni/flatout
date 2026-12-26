// Bots plugin, Race page: the bots panel (slot race.panels), one card per car: on/off, how it is
// driven (computer / on screen / external program), the fader, the profile drawer.
import { GATE_LABEL, IDLE_STATES, h, inkOn, lapTime, setText, toggle } from "/ui/js/dom.js";
import { t, tOr } from "/ui/js/i18n.js";
import { botsUnavailable, profileLabel as profileKindLabel, request, store } from "/ui/js/store.js";
import { Fader, Segmented, Spark, Toggle, confirmModal, run, setBots, toast } from "/ui/js/ui/components.js";
import { hub } from "/ui/js/input.js";
import { inputIcon, inputName } from "./controllers.js";
import { openProfileDrawer } from "./drawer.js";

// software drivers ("bots"): shown while the bots plugin is on and a CU is chosen
export function botsPanel() {
  const cards = [];
  const grid = h("div.bots-grid");
  const note = h("span.dim", { title: t("bots.panel.note_title") });
  const off = h("button.btn.sm", {
    title: t("bots.panel.off_title"), onclick: () => setBots(false).catch(() => {}),
  }, t("bots.panel.off"));
  const el = h("section.bots", {},
    h("div.bots-head", {}, h("h2", { text: t("bots.panel.title") }), note, h("span.spacer"),
      h("a.btn.sm", { href: "#/settings" }, t("bots.ctl.open")), off), grid);

  function update(state) {
    const link = state.link;
    const advanced = state.mode === "advanced" && link.transport !== "none";
    const idle = IDLE_STATES.has(state.session?.state);
    toggle(el, "hidden", !advanced);
    if (!advanced) return;
    off.disabled = !idle;
    off.title = idle ? t("bots.panel.off_title") : t("mode.busy");
    for (const bot of state.bots.slice(cards.length)) {
      const card = new BotCard(bot.slot);
      cards.push(card);
      grid.append(card.el);
    }
    let text = "";
    const usable = link.bots_supported !== false;
    if (!usable) text = t("bots.panel.unavailable", { why: botsUnavailable(state) || "" });
    else if (link.state !== "connected") text = t("bots.panel.waiting_cu");
    else if (state.estop) text = t("bots.panel.estop_note");
    else text = t("bots.panel.note");
    setText(note, text);
    for (const card of cards) {
      const bot = state.bots[card.slot];
      toggle(card.el, "hidden", !bot);  // car 7, once on a CU that does not drive it
      if (!bot) { card.stopKeepalive(); continue; }
      const car = state.cars.find((c) => c.slot === card.slot) || store.meta?.drivers?.[card.slot];
      card.update(bot, car, state, usable);
    }
  }

  return { el, update, destroy: () => cards.forEach((c) => c.stop()) };
}

// A car is the computer's when its slot is set to Bot (`driven_by`, the same setting as Session → Drivers):
// the toggle is that setting. A bot slot starts on Auto (its saved profile); the three choices below
// are how it is driven. Built on use: the plugin's texts are registered after this module loads.
const driverOpts = () => [
  { value: "profile", label: t("bots.driver.profile"), title: t("bots.driver.profile_title") },
  { value: "manual", label: t("bots.driver.manual"), title: t("bots.driver.manual_title") },
  { value: "api", label: t("bot.driver.api"), title: t("bots.driver.api_title") },
];

const HOVER = matchMedia("(hover: hover)"); // no keyboard hint on a touch screen

class BotCard {
  constructor(slot) {
    this.slot = slot;
    this.inflight = false;
    this.queued = null;
    this.held = 0;       // last manual value sent; re-sent every KEEPALIVE_MS (the server drops a stale manual value to 0)
    this.keepalive = null;
    this._hide = () => { if (document.hidden) this.stopKeepalive(); };
    document.addEventListener("visibilitychange", this._hide);
    this.carno = h("span.carno");
    this.name = h("span.name");
    this.toggle = Toggle(false, (on) => {
      if (!on) { this.stopKeepalive(); this.held = 0; this.queued = null; }  // no resend racing the hand-back
      run("drivers.update", { drivers: [{ slot, driven_by: on ? "bot" : "human" }] }).catch(() => {});
    });
    this.seg = Segmented(driverOpts(), "profile", (v) => this.setDriver(v));
    this.fader = Fader({ onChange: (v) => this.sendThrottle(v), limit: store.meta?.safety?.confirm_throttle_above ?? 12 });
    this.gasValue = document.createTextNode("–");
    this.gasLabel = h("small");
    this.gas = h("div.gas", {}, this.gasValue, this.gasLabel);
    this.note = h("div.bot-note");
    this.padChip = h("span.pad-chip", { hidden: true, role: "img" });
    this.lane = h("button.btn.sm", { title: t("bots.lane_title"), onclick: () => run("bot.lane", { slot }).catch(() => {}) }, t("bot.lane"));
    this.unlock = h("button.btn.sm.unlock", { title: t("bots.unlock_title"), onclick: () => this.toggleUnlock() }, t("bots.unlock_off"));
    this.gear = h("button.btn.sm", { title: t("bots.settings_title"), onclick: () => this.openProfile() }, t("bot.settings"));
    this.spark = Spark();
    this.el = h("div.bot", { role: "group" },
      h("div.bot-head", {}, this.carno, this.name, this.padChip, this.toggle.el),
      this.seg.el,
      h("div.bot-body", {}, h("div.fader-col", {}, this.fader.el, this.fader.zero), h("div.bot-readout", {}, this.gas, this.note)),
      h("div.bot-actions", {}, this.lane, this.unlock, this.gear),
      this.spark.el);
  }

  update(bot, car, state, usable) {
    this.bot = bot;
    const color = car?.color || "#888";
    this.el.style.setProperty("--car", color);
    this.carno.style.color = inkOn(color);
    setText(this.carno, this.slot + 1);
    setText(this.name, car?.name || t("bots.slot", { n: this.slot + 1 }));
    const player = hub.playerFor(this.slot)?.input ?? null; // the pad or the keyboard that has this car
    if (player !== this.player) {
      this.player = player;
      this.padChip.hidden = !player;
      this.padChip.replaceChildren(...(player ? [inputIcon(player)] : []));
      if (player) this.padChip.title = inputName(player);
    }
    const who = this.name.textContent;
    this.el.setAttribute("aria-label", who);
    this.fader.el.setAttribute("aria-label", t("bots.fader_aria", { name: who }));
    this.fader.zero.setAttribute("aria-label", t("bots.zero_aria", { name: who }));
    this.toggle.input.setAttribute("aria-label", t("bots.toggle_aria", { name: who }));
    this.seg.el.setAttribute("aria-label", t("bots.driver_aria", { name: who }));
    const connected = state.link.state === "connected";
    const driver = bot.driver;
    const isBot = state.driven_by?.[this.slot] === "bot";
    const locked = !IDLE_STATES.has(state.session?.state); // the setting is locked while a session runs
    this.seg.set(driver || "profile");
    // left manual (another mode, car off, bots off), STOP or a lost link (which leave it at 0 afterwards): stop the
    // slider's resend at once, nothing more goes out
    const taken = !!hub.playerFor(this.slot)?.run.here || (bot.manual_by && bot.manual_by !== store.client); // a player's
    if (driver !== "manual" || state.estop || !connected || taken) { this.stopKeepalive(); this.held = 0; this.queued = null; }
    toggle(this.seg.el, "dim-off", !driver);
    this.seg.buttons.forEach((b) => (b.disabled = !usable || !connected || !isBot));
    const enabled = car?.enabled !== false;
    this.toggle.input.checked = isBot;
    this.toggle.input.disabled = !usable || locked || (!isBot && (!connected || !enabled));
    this.toggle.el.title = locked ? t("bots.toggle_locked") : t("bots.toggle_title");
    toggle(this.el, "idle", !driver);

    const shown = driver ? bot.throttle ?? 0 : 0;
    this.gasValue.nodeValue = driver ? String(shown) : "–";
    setText(this.gasLabel, driver ? t("bots.gas") : "");
    if (driver === "manual") {
      this.fader.setMode(state.estop || taken ? "disabled" : "edit");
      this.fader.set(bot.manual);
    } else {
      this.fader.setMode(driver ? "readonly" : "disabled");
      this.fader.set(shown);
    }
    if (driver !== "manual" && this.fader.unlocked) this.fader.setUnlocked(false);
    toggle(this.unlock, "hidden", driver !== "manual");
    toggle(this.unlock, "on", this.fader.unlocked);
    this.unlock.setAttribute("aria-pressed", this.fader.unlocked ? "true" : "false");
    setText(this.unlock, this.fader.unlocked ? t("bots.unlock_on") : t("bots.unlock_off"));
    toggle(this.gear, "hidden", driver !== "profile");
    this.lane.disabled = !driver || !connected;
    // the accessible name keeps the visible text and adds the car
    for (const b of [this.lane, this.unlock, this.gear]) b.setAttribute("aria-label", `${b.textContent}, ${who}`);

    let note;
    if (!driver && !enabled) note = [h("span.faint", { text: t("bots.disabled") })];
    else if (!driver) note = [h("span.faint", { text: t(this.slot < 6 ? "bots.controller_in_charge" : "bots.car7_undriven") })];
    else if (bot.gate) note = [h("span.chip.caution", { text: GATE_LABEL[bot.gate] || bot.gate })];
    else if (bot.fuel_empty) note = [h("span.chip.stop", { text: t("bots.tank_empty") }), h("div.faint", { text: t("bots.tank_hint"), style: { marginTop: "4px" } })];
    else if (driver === "profile") {
      note = [h("span", { text: profileText(bot.profile) })];
      // corners profile: is it driving from the map, or holding the lap pace because positions are missing?
      if (bot.profile?.kind === "corners" && bot.drive) {
        note.push(h(`div.chip.${bot.drive === "map" ? "info" : "caution"}`, { text: t(`bots.drive.${bot.drive === "map" ? "map" : "pace"}`), style: { marginTop: "4px" } }));
      }
      // race brain: what it is doing, and why it cannot do more (i18n key + args from the server)
      if (bot.profile?.kind === "brain" && bot.brain) {
        // a trial: two pilots take turns at this wheel, lap by lap; whoever watches must know which one it is
        if (bot.brain.arm) note[0] = h("span.chip", { text: t("bots.trial_lap", { name: pilotLabel(bot.brain.arm) }) });
        if (bot.brain.pilot_why === "pilot.why.stalled_switch") note.unshift(h("div.chip.stop", { text: t("pilot.why.stalled_switch"), style: { marginBottom: "4px" } }));
        note.push(h(`div.chip.${bot.brain.intent_args?.why ? "caution" : "info"}`, { text: brainIntent(bot.brain, state), style: { marginTop: "4px" } }));
      }
    }
    else if (driver === "api") note = [h("span", { text: bot.agent ? t("bots.agent", { name: bot.agent }) : t("bots.agent_waiting") })];
    else note = [h("span.faint", { text: bot.requested !== bot.throttle ? t("bots.requested", { n: bot.requested })
      : player ? inputName(player) : t(HOVER.matches ? "bots.keyboard_hint" : "bots.slide_hint") })];
    if (bot.lane_pending) note.push(h("div.chip.info", { text: t("bots.lane_requested"), style: { marginTop: "4px" } }));
    const sig = note.map((n) => n.outerHTML).join("");
    if (sig !== this.noteSig) { this.noteSig = sig; this.note.replaceChildren(...note); }
    this.spark.push(driver ? bot.throttle : 0);
  }

  async setDriver(value) {
    try {
      await run("bot.take", { slot: this.slot, driver: value });
      if (value !== "manual") this.fader.setUnlocked(false);
    } catch { /* toast already shown */ }
  }

  stopKeepalive() {
    clearInterval(this.keepalive);
    this.keepalive = null;
  }

  stop() {
    this.stopKeepalive();
    document.removeEventListener("visibilitychange", this._hide);
  }

  sendThrottle(v) {
    // the slot was handed back, or the bots were switched off (the card is no longer updated then):
    // the server would refuse it, so nothing goes out and the resend stops
    if (this.bot?.driver !== "manual" || store.state?.mode !== "advanced") {
      this.stopKeepalive(); this.held = 0; this.queued = null;
      return;
    }
    this.held = v;
    if (v > 0) {
      this.keepalive ||= setInterval(() => {
        if (document.hidden || !this.held) this.stopKeepalive();
        else this.sendThrottle(this.held);
      }, 400);
    } else {
      this.stopKeepalive();
      this.queued = null;
      // a 0 never waits behind a stalled request
      request("bot.throttle", { slot: this.slot, value: 0 }).catch((e) => this.throttleError(e));
      return;
    }
    if (this.inflight) { this.queued = v; return; }
    this.inflight = true;
    request("bot.throttle", { slot: this.slot, value: v })
      .catch((e) => this.throttleError(e))
      .finally(() => {
        this.inflight = false;
        if (this.queued != null) { const q = this.queued; this.queued = null; this.sendThrottle(q); }
      });
  }

  // a refusal that only says the car was handed back meanwhile is not an error for the user
  throttleError(e) {
    if (!this.held || this.bot?.driver !== "manual") return;
    toast(e.message, "error");
  }

  async toggleUnlock() {
    const on = !this.fader.unlocked;
    if (on && !(await confirmModal({
      title: t("bots.unlock_confirm.title"),
      text: t("bots.unlock_confirm.text"),
      confirmLabel: t("bots.unlock_confirm.ok"), danger: true,
    }))) return;
    this.fader.setUnlocked(on);
    if (!on && this.fader.value > (store.meta?.safety?.confirm_throttle_above ?? 12)) {
      this.sendThrottle(store.meta?.safety?.confirm_throttle_above ?? 12);
    }
    toggle(this.unlock, "on", on);
    setText(this.unlock, on ? t("bots.unlock_on") : t("bots.unlock_off"));
  }

  openProfile() {
    openProfileDrawer(this.slot, this.bot?.profile);
  }
}

export function profileText(p) {
  if (!p) return "";
  const label = profileKindLabel(p.kind);
  if (p.kind === "constant") return `${label} · ${p.value}`;
  if (p.kind === "target") return `${label} · ${lapTime(p.target_ms)}`;
  if (p.kind === "rival") return `${label} · #${(p.rival_slot ?? 0) + 1} ${p.margin_pct >= 0 ? "+" : ""}${t("fmt.pct", { v: p.margin_pct })}`;
  if (p.kind === "corners") return `${label} · ${p.a_lat} m/s² · ${t("bots.cap", { n: p.cap })}`;
  if (p.kind === "brain") return [label, pilotLabel(p.pilot), t(`brain.lane.${p.lane?.policy}`), t(`brain.pit.${p.pit?.policy}`)].join(" · ");
  return label;
}

// the brain's pilots come from meta.pilots (a registry on the server): never a hard-coded list here
function pilotLabel(name) {
  const p = (store.meta?.pilots || []).find((x) => x.name === name);
  return p ? tOr(p.label_key, p.label) : name;
}

function brainIntent(b, state) {
  const args = { ...(b.intent_args || {}) };
  if (args.slot != null) args.name = state.cars.find((c) => c.slot === args.slot)?.name || t("bots.slot", { n: args.slot + 1 });
  const text = t(b.intent_key, args);
  return args.why ? `${text} · ${t(args.why)}` : text;
}
