// Voice, on this device only (Settings > Voice, off by default): spoken race announcements
// (speechSynthesis) and a spoken "STOP STOP" that engages the emergency stop (SpeechRecognition).
import { h, toggle } from "./dom.js";
import { locale, t } from "./i18n.js";
import { onEvent, onState, rankedByBestLap, readJson, store, writeJson } from "./store.js";
import { run, toast } from "./ui/components.js";

const KEY = "racelab.voice";
export const CATEGORIES = ["start", "final", "best", "winner", "false_start", "estop"];
const DEFAULTS = { announce: false, cats: Object.fromEntries(CATEGORIES.map((c) => [c, true])), stop: false };

export const voiceSettings = () => {
  const saved = readJson(KEY, {});
  return { ...DEFAULTS, ...saved, cats: { ...DEFAULTS.cats, ...saved.cats } };
};
export function saveVoice(patch) {
  writeJson(KEY, { ...voiceSettings(), ...patch });
  applyListening();
}

const synth = typeof speechSynthesis !== "undefined" ? speechSynthesis : null;
const Recognition = typeof window !== "undefined" ? window.SpeechRecognition || window.webkitSpeechRecognition : null;

// why this browser cannot do it (null = it can), in the UI language
export const speakWhy = () => (synth ? null : t("voice.why.no_speech"));
export const listenWhy = () => (!Recognition ? t("voice.why.no_recognition")
  : !window.isSecureContext ? t("voice.why.insecure") : null);

// ------------------------------------------------------------ announcements

const STALE_MS = 3000;     // an announcement not started by then is dropped
const STUCK_MS = 8000;     // one still "speaking" after that is stuck (it happens in Chrome): cancelled
let waiting = null;        // at most one announcement waits; a newer one takes its place
let current = null;        // {u, at}: the one being said, kept (Chrome loses the events of a collected one)
let tapAsked = false;

// what matters more is never pushed out of the waiting place by a newer one that matters less
const PRIORITY = { best: 0, start: 1, final: 1, winner: 2, false_start: 2, estop: 3 };
const URGENT = 3; // cuts what is being said

export function say(text, priority = 1) {
  if (!synth) return;
  const now = performance.now();
  if (priority >= URGENT && current) { synth.cancel(); current = null; }
  if (waiting && waiting.priority > priority && now - waiting.at <= STALE_MS) return;
  waiting = { text, at: now, priority };
  pump();
}

function pump() {
  if (!waiting) return;
  if (current && performance.now() - current.at < STUCK_MS) return;
  if (current) { synth.cancel(); current = null; }
  const { text, at } = waiting;
  waiting = null;
  if (performance.now() - at > STALE_MS) return; // too late to be news
  const u = new SpeechSynthesisUtterance(text);
  u.lang = locale;
  const done = () => { if (current?.u === u) current = null; pump(); };
  u.onend = done;
  u.onerror = (ev) => {
    // Chrome speaks only once the page was clicked or touched (after each reload)
    if (ev.error === "not-allowed" && !tapAsked) { tapAsked = true; toast(t("voice.tap_to_speak"), "warn", 6000); }
    done();
  };
  current = { u, at: performance.now() };
  synth.speak(u);
}

function announce(cat, text) {
  const s = voiceSettings();
  if (s.announce && s.cats[cat]) say(text, PRIORITY[cat]);
}

const nameOf = (slot) => store.state?.cars.find((c) => c.slot === slot)?.name || t("driver.n", { n: slot + 1 });
// 5230 ms -> "5 secondes 23" / "5.23 seconds"
export function spokenTime(ms) {
  const cs = Math.round(ms / 10);
  return t("voice.time", { s: Math.floor(cs / 100), cs: String(cs % 100).padStart(2, "0") });
}

let winnerSaid = false;
onEvent("session", (d) => {
  if (d.state === "grid") winnerSaid = false;
  if (d.state === "running" && (d.prev === "starting" || d.prev === "grid")) announce("start", t("voice.say.start"));
  // a timed session: time is up, everyone finishes the lap in progress
  if (d.state === "finishing" && !store.state?.session.laps) announce("final", t("voice.say.final"));
  if (d.state === "finished" && !winnerSaid) { // the winner already said is the end
    const p1 = store.state?.cars.find((c) => c.position === 1);
    announce("winner", p1 ? t("voice.say.end_winner", { name: p1.name }) : t("voice.say.end"));
  }
});
onEvent("lap", (d) => {
  const laps = store.state?.session.laps;
  if (laps > 1 && d.position === 1 && d.lap === laps - 1) announce("final", t("voice.say.final"));
  if (d.session_best && !d.neutralized) announce("best", t("voice.say.best", { name: nameOf(d.slot), time: spokenTime(d.ms) }));
});
onEvent("finish", (d) => {
  if (d.position !== 1 || winnerSaid || rankedByBestLap(store.state?.session.type)) return;
  winnerSaid = true;
  announce("winner", t("voice.say.winner", { name: nameOf(d.slot) }));
});
onEvent("false_start", () => announce("false_start", t("voice.say.false_start")));
onEvent("estop", (d) => { if (d.active) announce("estop", t("voice.say.estop")); });

// ------------------------------------------------------------ "STOP STOP"

const STOP_WORDS = new Set(["stop", "arrete", "arretez"]);
const STOP_WINDOW_MS = 2000;

// how many stop words a transcript holds ("Stop, stop!" -> 2; "arrête" counts in French)
export function countStops(text) {
  const words = text.toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").split(/[^a-z]+/);
  return words.filter((w) => STOP_WORDS.has(w)).length;
}
// stop when two stop words were heard within 2 s (`times`: when each was heard, ms)
export const shouldStop = (times, now) => times.filter((t0) => now - t0 <= STOP_WINDOW_MS).length >= 2;

const pill = h("a.link-pill.voice-pill.hidden", { href: "#/settings", title: t("voice.listening_title") },
  h("span.dot.ok"), h("span.voice-label", { text: t("voice.listening") }));
document.getElementById("estop")?.before(pill);

let rec = null;       // the recognition running, if any
let startedAt = 0;
let blocked = false;  // the micro was refused: wait for a click or touch before asking again
let heard = [];       // when each stop word was heard (ms)
let counted = [];     // stop words already counted, per result of the running recognition

function onResult(ev) {
  const now = performance.now();
  for (let i = ev.resultIndex; i < ev.results.length; i++) {
    // an interim result grows and is sent again: count only the stop words it did not have yet
    const n = countStops(ev.results[i][0].transcript);
    for (let k = counted[i] || 0; k < n; k++) heard.push(now);
    counted[i] = Math.max(counted[i] || 0, n);
  }
  heard = heard.filter((t0) => now - t0 <= STOP_WINDOW_MS);
  if (!shouldStop(heard, now)) return;
  heard = [];
  // the same path as Escape: engage only, never release
  if (store.state?.mode !== "advanced") return;
  if (!store.state.estop) { run("estop").catch(() => {}); toast(t("voice.stop_heard"), "stop"); }
  else toast(t("estop.already"), "stop");
}

function listen() {
  rec = new Recognition();
  rec.lang = locale;
  rec.continuous = true;
  rec.interimResults = true;
  rec.onresult = onResult;
  rec.onerror = (ev) => {
    if (ev.error !== "not-allowed" && ev.error !== "service-not-allowed") return;
    blocked = true;
    toast(t("voice.mic_denied"), "error");
    document.addEventListener("pointerdown", () => { blocked = false; applyListening(); }, { once: true });
  };
  // the browser ends a continuous recognition now and then (silence, network): start it again,
  // after 3 s if it ended at once (an error that repeats)
  rec.onend = () => { rec = null; paintPill(); setTimeout(applyListening, performance.now() - startedAt < 2000 ? 3000 : 300); };
  counted = [];
  startedAt = performance.now();
  try { rec.start(); } catch { rec = null; }
  paintPill();
}

// listen while it is on here and the STOP button is shown (Bots on, a CU chosen)
function applyListening() {
  const st = store.state;
  const want = voiceSettings().stop && !listenWhy() && !blocked && st?.mode === "advanced" && st.link?.transport !== "none";
  if (want && !rec) listen();
  if (!want && rec) { rec.onend = null; rec.abort(); rec = null; }
  paintPill();
}
const paintPill = () => toggle(pill, "hidden", !rec);

onState(applyListening);
window.addEventListener("storage", (ev) => { if (ev.key === KEY) applyListening(); }); // changed in another tab
