// Voice, on this device only (Settings > Voice, off by default): spoken race announcements
// (speechSynthesis) and a spoken "STOP STOP" that engages the emergency stop (SpeechRecognition).
import { h, toggle } from "./dom.js";
import { lang, locale, t } from "./i18n.js";
import { onEvent, onState, rankedByBestLap, readJson, request, store, writeJson } from "./store.js";
import { run, toast } from "./ui/components.js";

const KEY = "racelab.voice";
export const CATEGORIES = ["start", "final", "best", "winner", "false_start", "estop"];
const DEFAULTS = { announce: false, cats: Object.fromEntries(CATEGORIES.map((c) => [c, true])), stop: false, engine: "browser" };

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

// One tab of this browser talks and listens (the settings are shared by its tabs): the first one opened, or
// the one where it was last switched on (takeOver); the others wait their turn. No Web Locks (plain http on
// another address): every tab.
let leader = !navigator.locks;
let queued = null; // the AbortController of this tab's waiting lock request
function lead(steal = false) {
  if (!navigator.locks) return;
  queued?.abort();
  const ctl = steal ? null : (queued = new AbortController());
  navigator.locks.request("racelab.voice", steal ? { steal: true } : { signal: ctl.signal },
    () => { leader = true; applyListening(); return new Promise(() => {}); })
    .catch(() => {
      if (ctl?.signal.aborted) return; // our own waiting request, replaced
      leader = false; // another tab took it over: wait for our turn again
      applyListening();
      lead();
    });
}
lead();
// this tab talks and listens from now on (switched on here: the person is in front of this one)
export function takeOver() { if (!leader) lead(true); }

// why this browser cannot do it (null = it can), in the UI language
export const speakWhy = () => (synth || naturalOn() ? null : t("voice.why.no_speech"));
export const listenWhy = () => (!Recognition ? t("voice.why.no_recognition")
  : !window.isSecureContext ? t("voice.why.insecure") : null);

// ------------------------------------------------------------ announcements

const STALE_MS = 3000;     // an announcement not started by then is dropped
const STUCK_MS = 8000;     // one still "speaking" after that is stuck (it happens in Chrome): cancelled
let waiting = null;        // at most one announcement waits; a newer one takes its place
let current = null;        // {u, at, audio?}: the one being said, kept (Chrome loses the events of a collected one)
let tapAsked = false;

// what matters more is never pushed out of the waiting place by a newer one that matters less
const PRIORITY = { best: 0, start: 1, final: 1, winner: 2, false_start: 2, estop: 3 };
const URGENT = 3; // cuts what is being said

// The natural voice (Piper, on the RaceLab computer, French only): used when chosen, installed and the UI is French
export const naturalOn = () => lang === "fr" && voiceSettings().engine === "natural" && !!store.state?.voice?.available;

function stopCurrent() {
  if (!current) return;
  if (current.audio) current.audio.pause(); else synth?.cancel();
  current = null;
}

export function say(text, priority = 1) {
  if (!synth && !naturalOn()) return;
  const now = performance.now();
  if (priority >= URGENT && current) stopCurrent();
  if (waiting && waiting.priority > priority && now - waiting.at <= STALE_MS) return;
  waiting = { text, at: now, priority };
  pump();
}

function pump() {
  if (!waiting) return;
  if (current && performance.now() - current.at < STUCK_MS) return;
  stopCurrent();
  const { text, at } = waiting;
  waiting = null;
  if (performance.now() - at > STALE_MS) return; // too late to be news
  if (naturalOn()) speakNatural(text); else speakBrowser(text);
}

// RaceLab makes the sound (voice.say: a WAV), this tab plays it; if that fails, the browser voice says this phrase
async function speakNatural(text) {
  const mine = { u: null, at: performance.now(), audio: null };
  mine.u = mine;
  current = mine;
  const done = () => { if (current === mine) current = null; pump(); };
  try {
    const { wav } = await request("voice.say", { text }, 6000);
    if (current !== mine) return; // cut meanwhile (emergency stop, stuck)
    mine.audio = new Audio(`data:audio/wav;base64,${wav}`);
    mine.audio.onended = done;
    mine.audio.onerror = () => { if (current === mine) { current = null; if (synth) speakBrowser(text); } };
    await mine.audio.play();
  } catch (e) {
    if (current !== mine) return;
    current = null;
    if (e?.name === "NotAllowedError") { // the page was not clicked yet
      if (!tapAsked) { tapAsked = true; toast(t("voice.tap_to_speak"), "warn", 6000); }
      pump();
    } else if (synth) speakBrowser(text);
    else pump();
  }
}

function speakBrowser(text) {
  const u = new SpeechSynthesisUtterance(text);
  u.lang = locale;
  // a voice of the device itself (macOS has them), never one sent over the network, when there is one
  const local = synth.getVoices().filter((v) => v.localService && v.lang.replace("_", "-").startsWith(locale.slice(0, 2)));
  u.voice = local.find((v) => v.default) || local.find((v) => v.lang.replace("_", "-") === locale) || local[0] || null;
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
  if (leader && s.announce && s.cats[cat]) say(text, PRIORITY[cat]);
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
    const best = rankedByBestLap(d.type) ? "end_best" : "end_winner";
    announce("winner", p1 ? t(`voice.say.${best}`, { name: p1.name }) : t("voice.say.end"));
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
let retryAt = 0;      // no new recognition before this time (ms)
let fails = 0;        // recognitions in a row that ended at once (network, no micro…)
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
  rec.onresult = (ev) => { fails = 0; onResult(ev); };
  rec.onerror = (ev) => {
    if (ev.error !== "not-allowed" && ev.error !== "service-not-allowed") return;
    blocked = true;
    toast(t("voice.mic_denied"), "error");
    document.addEventListener("pointerdown", () => { blocked = false; applyListening(); }, { once: true });
  };
  // the browser ends a continuous recognition now and then (silence, network): start it again, at once
  // after a long one, 3 s after one that ended at once (an error that repeats: after 3, the pill goes)
  rec.onend = () => {
    rec = null;
    const quick = performance.now() - startedAt < 2000;
    fails = quick ? fails + 1 : 0;
    if (fails === FAILS_SHOWN) toast(t("voice.not_listening"), "error");
    retryAt = performance.now() + (quick ? 3000 : 300);
    setTimeout(applyListening, quick ? 3000 : 300);
    paintPill();
  };
  counted = [];
  startedAt = performance.now();
  try { rec.start(); } catch { rec = null; fails++; retryAt = startedAt + 3000; setTimeout(applyListening, 3000); }
}

// listen while it is on here and the STOP button is shown (Bots on, a CU chosen)
const FAILS_SHOWN = 3;
let wanted = false;
function applyListening() {
  const st = store.state;
  wanted = leader && voiceSettings().stop && !listenWhy() && !blocked && st?.mode === "advanced" && st.link?.transport !== "none";
  if (wanted && !rec && performance.now() >= retryAt) listen();
  if (!wanted && rec) { rec.onend = null; rec.abort(); rec = null; }
  if (!wanted) fails = 0;
  paintPill();
}
// shown while it listens, through the short gaps when the browser restarts it; not once it keeps failing
const watchers = [];
function paintPill() {
  toggle(pill, "hidden", !wanted || fails >= FAILS_SHOWN);
  watchers.forEach((fn) => fn());
}
// called whenever what voiceStatus() says may have changed (the settings card repaints)
export const onVoiceChange = (fn) => watchers.push(fn);

// what each feature is doing on this device, for the settings card (null = off)
export function voiceStatus() {
  const s = voiceSettings(), st = store.state;
  const speak = !s.announce || speakWhy() ? null : leader ? "on" : "other_tab";
  let listen = null;
  if (s.stop && !listenWhy()) {
    if (!leader) listen = "other_tab";
    else if (st?.mode !== "advanced" || st.link?.transport === "none") listen = "paused"; // nothing to stop
    else if (blocked) listen = "denied";
    else if (fails >= FAILS_SHOWN) listen = "failing";
    else listen = "listening";
  }
  return { speak, listen };
}

onState(applyListening);
window.addEventListener("storage", (ev) => { if (ev.key === KEY) applyListening(); }); // changed in another tab
