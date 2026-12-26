// Shell: router, top bar, keyboard shortcuts.
import { h, setText, toggle } from "./dom.js";
import { t, translateStatic } from "./i18n.js";
import { connect, onEvent, onState, refreshMeta, request, store } from "./store.js";
import { estopButton, noteEstop, run, toast } from "./ui/components.js";
import { RaceView } from "./views/race.js";
import { SetupView } from "./views/setup.js";
import { HistoryView } from "./views/history.js";
import { SystemView } from "./views/system.js";
import { SettingsView } from "./views/settings.js";
import { loadPlugins } from "./plugins.js";
import { hub } from "./input.js";
import { ScreenView } from "./views/screen.js";
import { TrackView } from "./views/track.js";
import { GarageView } from "./views/garage.js";
import "./voice.js"; // spoken announcements and "stop stop" (Settings > Voice, this device only)
import { openRadioDrawer, radioSummary } from "./views/radio.js";

// `ecran` is the former (French) name of the big-screen route, kept for old bookmarks
const ROUTES = { race: RaceView, setup: SetupView, track: TrackView, garage: GarageView, history: HistoryView, settings: SettingsView, system: SystemView, screen: ScreenView, ecran: ScreenView };
const viewRoot = document.getElementById("view");
translateStatic(); // static texts of index.html
let current = null;
let currentName = null;

function route() {
  const [name, ...rest] = (location.hash.replace(/^#\/?/, "") || "race").split("/");
  const View = ROUTES[name] || RaceView;
  const key = ROUTES[name] ? name : "race";
  document.querySelectorAll("#tabs a").forEach((a) => {
    toggle(a, "active", a.dataset.route === key);
    if (a.dataset.route === key) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  // phone: the tab strip scrolls sideways; after this turn, once the top bar is shown again (hidden on the big screen)
  setTimeout(() => document.querySelector("#tabs a.active")?.scrollIntoView?.({ inline: "center", block: "nearest" }), 0);
  if (currentName === key && current?.route) {
    current.route(rest);
    return;
  }
  current?.destroy?.();
  viewRoot.replaceChildren();
  currentName = key;
  current = new View(viewRoot, rest);
  if (store.state) current.update?.(store.state);
  window.scrollTo(0, 0);
}

// ------------------------------------------------------------ top bar

const pill = document.getElementById("link-pill");
const pillDot = pill.querySelector(".dot");
const pillLabel = pill.querySelector(".label");
const botsBadge = document.getElementById("bots-badge");
const estopBtn = document.getElementById("estop");
const radioChip = document.getElementById("radio-chip");
const radioWord = radioChip.querySelector(".word");
const radioCount = radioChip.querySelector(".count");
radioChip.addEventListener("click", () => openRadioDrawer());
let offlineBanner = null;
const fwBanner = h("a.fw-banner.hidden", { href: "#/system" });
document.body.append(fwBanner);
fwBanner.addEventListener("click", () => { // a new version: down to its card, at the bottom of System
  if (store.state?.update?.available) setTimeout(() => document.getElementById("updates")?.scrollIntoView({ block: "center" }), 60);
});

const updating = () => !!store.state?.update?.step; // RaceLab went away on purpose, and comes back

function updateTopbar(state) {
  if (!store.online || !state) {
    pillDot.className = "dot bad";
    setText(pillLabel, t("topbar.server_down"));
    pill.setAttribute("aria-label", pillLabel.textContent);
    if (!offlineBanner) {
      offlineBanner = h("div.offline", { text: t(updating() ? "topbar.updating_banner" : "topbar.offline_banner") });
      document.body.append(offlineBanner);
    }
    return;
  }
  offlineBanner?.remove();
  offlineBanner = null;

  const link = state.link;
  const transport = {
    ble: t("topbar.transport.ble"), serial: t("topbar.transport.serial"), radio: t("topbar.transport.radio"), sim: t("topbar.transport.sim"),
  }[link.transport] || link.transport;
  if (link.transport === "none") {
    pillDot.className = "dot";
    setText(pillLabel, t("topbar.no_cu"));
  } else if (link.state === "connected") {
    pillDot.className = `dot ${link.bots_supported === false && state.mode === "advanced" ? "warn" : "ok"}`;
    setText(pillLabel, t("topbar.cu", { transport, version: link.version ?? "?" }));
  } else {
    pillDot.className = `dot ${link.state === "lost" ? "bad" : "warn"}`; // updating / connecting: orange
    setText(pillLabel, { lost: t("topbar.lost"), updating: t("topbar.updating") }[link.state] || t("topbar.searching"));
  }
  pill.setAttribute("aria-label", pillLabel.textContent); // the label is hidden on narrow screens
  pill.title = link.error ? t("topbar.last_error", { error: link.error }) : t("topbar.link_title");
  pill.href = link.transport === "none" ? "#/race" : "#/system";

  // firmware update, then a new RaceLab version: banner on every screen (System has both)
  const fw = state.firmware || {};
  const flashing = fw.state === "running" || fw.state === "verifying";
  const newVersion = !!state.update?.available && !state.update.step;
  toggle(fwBanner, "hidden", !flashing && !newVersion);
  toggle(document.body, "fw-on", flashing || newVersion);
  if (flashing) {
    setText(fwBanner, fw.state === "verifying"
      ? t("topbar.fw_verifying")
      : t("topbar.fw_progress", { done: fw.done, total: fw.total }));
  } else if (newVersion) {
    setText(fwBanner, t("topbar.update_available"));
  }

  // the radio devices: only while a hub is plugged in
  const radio = state.radio;
  toggle(radioChip, "hidden", !radio?.hub);
  if (radio?.hub) {
    const n = radioSummary(radio);
    setText(radioWord, t("radio.chip_word"));
    setText(radioCount, `${n.online}/${n.total}` + (n.updates ? t("radio.chip_upd", { n: n.updates }) : ""));
    radioChip.setAttribute("aria-label", t("radio.chip_label", n) + (n.updates ? t("radio.chip_label_upd", { n: n.updates }) : ""));
    toggle(radioChip, "new", n.updates > 0);
    radioChip.setAttribute("aria-expanded", document.querySelector(".radio-drawer") ? "true" : "false");
  }

  const advanced = state.mode === "advanced";
  toggle(botsBadge, "hidden", !advanced);
  toggle(estopBtn, "hidden", !advanced || link.transport === "none");
  const live = (state.bots || []).some((b) => b.active);
  toggle(estopBtn, "live", live && !state.estop);
  toggle(estopBtn, "engaged", !!state.estop);
  noteEstop(!!state.estop);
  estopBtn.setAttribute("aria-pressed", state.estop ? "true" : "false");
  setText(estopBtn, state.estop ? t("estop.engaged") : t("estop.stop"));
  estopBtn.title = state.estop ? t("estop.title_engaged") : t("estop.title");
}

estopBtn.addEventListener("click", () => estopButton()); // engage at once; release asks first (components.js)

// Escape = emergency stop, ALWAYS: under a drawer or a dialog (which also close), in a text field,
// in a select. Engage only: releasing is a deliberate click on STOP. If it is already on, say so.
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "Escape" || store.state?.mode !== "advanced") return;
  if (ev.repeat) return;
  if (!store.state.estop) run("estop").catch(() => {});
  else toast(t("estop.already"), "stop");
});

// Space = start / pause / resume the session, on the race page and on the big screen. Not on a
// control (Space presses it) nor while typing; a press right after a change is a double tap.
const SPACE_OPS = { grid: "race.start", running: "race.pause", paused: "race.resume" };
const SPACE_QUIET_MS = 2000;
let sessionState = null;
let sessionChangedAt = -Infinity;
let metaPending = false; // a meta refresh in flight (the mode changed)
document.addEventListener("keydown", (ev) => {
  if (ev.key !== " " || ev.repeat || !(current instanceof RaceView || current instanceof ScreenView)) return;
  if (ev.target.closest("input, textarea, select, button, a, summary, [tabindex], .fader") || document.querySelector(".drawer, .modal")) return;
  const op = SPACE_OPS[store.state?.session.state];
  if (!op) return;
  ev.preventDefault();
  if (performance.now() - sessionChangedAt >= SPACE_QUIET_MS) run(op).catch(() => {});
});

// external controllers: keyboard / gamepad drive a slot on the manual path
// (advanced mode: the bot commands are what actually moves the car)
hub.setSinks({
  throttle: (slot, value, lane) => { if (store.state?.mode === "advanced") request("bot.throttle", { slot, value, lane }).catch(() => {}); },
  lane: (slot) => { if (store.state?.mode === "advanced") request("bot.lane", { slot }).catch(() => {}); },
  estop: () => { if (store.state?.mode === "advanced") run("estop").catch(() => {}); },
  status: (key) => toast(t(key), "warn"),
});
hub.start();

// ------------------------------------------------------------ startup

onState((state) => {
  const sess = state?.session.state;
  if (sess && sess !== sessionState) {
    if (sessionState) sessionChangedAt = performance.now();
    sessionState = sess;
  }
  updateTopbar(state);
  // bots on/off: meta's plugin parts (pilots, rival / training) follow the mode
  if (state && store.meta && state.mode !== store.meta.mode && !metaPending) {
    metaPending = true;
    refreshMeta().catch(() => {}).finally(() => { metaPending = false; });
  }
  if (state) hub.setPaused(!!state.estop);
  if (state) current?.update?.(state);
});
// first hello: load the plugins (their slots must exist before a view is built), then route
let routed = false, code = null;
onEvent("hello", async () => {
  // RaceLab was updated since this page was loaded: its files too
  if (code && store.meta.code && store.meta.code !== code) { location.reload(); return; }
  code = store.meta.code;
  await loadPlugins(store.meta, store.state);
  if (routed) current?.hello?.();
  else { routed = true; route(); }
});
onEvent("connection", async () => {
  try { await refreshMeta(); } catch { /* reconnection in progress */ }
  current?.hello?.();
});
onEvent("offline", () => { if (!updating()) toast(t("toast.offline"), "error"); });
onEvent("false_start", () => toast(t("state.false_start"), "error", 5000));
window.addEventListener("hashchange", route);

// shutdown requested from System: end screen, no more reconnecting
export function showQuitScreen() {
  store.quit = true;
  document.body.append(h("div.quit-screen", {},
    h("div", {}, h("h2", { text: t("quit.title") }),
      h("p", { text: t("quit.text") }))));
}
window.racelabQuit = showQuitScreen;

connect();
