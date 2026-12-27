// Who drives what. The server decides (`state.who`, one word per car, changed by `car.drive`); here: giving a car to a
// pad, a keyboard or the on-screen slider of this page, following what the server says of them, and the words the car
// cards (views/cars.js) and sheets (views/car.js) show. The pads' arrival is views/hello.js.
import { GATE_LABEL, IDLE_STATES } from "./dom.js";
import { t } from "./i18n.js";
import { SCREEN, attended, decide, hub, isKeys, isPad, keyLabel, padName, place } from "./input.js";
import { provider } from "./plugins.js";
import { carOf, driverOn, onEvent, onState, request, store } from "./store.js";
import { run, toast } from "./ui/components.js";
import { keepAwake } from "./wakelock.js";

export const idle = (state = store.state) => IDLE_STATES.has(state?.session.state);
const seen = () => ({ state: store.state, me: store.client, players: hub.players, cars: hub.cars, pads: hub.real() });
export const placeOf = (slot) => place(slot, seen());
export const decideFor = (input) => decide(input, seen());

// what a car is called: its driver's name, or its number as long as nobody gave it one ("Driver 1" is for the timing)
export function carName(slot) {
  const name = carOf(slot)?.name;
  return !name || name === t("driver.n", { n: slot + 1 }) || (slot === 6 && name === "Ghost") ? t("car.n", { n: slot + 1 }) : name;
}

// ------------------------------------------------------------ taking, leaving

// The car for a pad, a keyboard or the on-screen slider of this page. `sure`: the person said yes to taking it from the
// computer or a program. -> null, or why not, in words
export async function take(slot, input, index = null, sure = false) {
  try {
    const { t: since } = await request("car.drive", { slot, who: "hand", sure });
    const left = hub.give(input, index, slot, since);
    if (left != null) leave(left);
    return null;
  } catch (e) { return e.message; }
}

// Its player leaves: to its Carrera controller, or standing until the end of the session (the server knows which)
const leave = (slot) => request("car.drive", { slot, who: "nobody" }).catch(() => {});
export function quit(p) {
  hub.drop(p);
  return leave(p.slot);
}

// Another driver, chosen on the car's sheet: "carrera" | "computer" | "program". Its player, if any, has no car any more
export async function hand(slot, who) {
  try {
    await request("car.drive", { slot, who });
    const p = hub.playerFor(slot);
    if (p) hub.drop(p);
  } catch (e) { toast(e.message, "error"); }
}

// ------------------------------------------------------------ the players and the server

const standsForUs = (slot) => {
  const bot = store.state.bots?.[slot];
  return bot?.driver === "manual" && [null, store.client, store.was].includes(bot.manual_by);
};

// a car that somebody else gave to another driver meanwhile, from this page or any other: its player is told
function follow(state) {
  for (const p of [...hub.players]) {
    if (state.t <= p.since || standsForUs(p.slot)) continue;
    const who = state.who[p.slot];
    hub.drop(p, attended() && p.run.here && who === "carrera"); // given back on purpose, not because its pad was gone
    if (attended() && p.input !== SCREEN) toast(goneText(p.slot, who === "hand" ? "other" : who), "warn", 6000);
  }
}

// Connected again, under another name: the cars of its players are still theirs, unless RaceLab was restarted or somebody
// took them. Each still has to let go of everything first.
function reconnected() {
  for (const p of [...hub.players]) {
    if (!standsForUs(p.slot)) hub.drop(p, false);
    else request("car.drive", { slot: p.slot, who: "hand", was: store.was }).then((r) => { p.since = r.t; hub.renewed(p); }, () => hub.drop(p, false));
  }
}

// "You no longer have car 3. The computer drives it."; `who`: as `place` says it
export const goneText = (slot, who) => `${t("pad.gone", { n: slot + 1 })}. ${t(`has.${who}`)}`;

const lostToasts = new Map(); // slot -> closes its toast
function sayLost() {
  for (const p of hub.players) if (!p.run.here && !lostToasts.has(p.slot)) lostToasts.set(p.slot, toast(t("toast.lost", { n: p.slot + 1 }), "warn", Infinity));
  for (const [slot, close] of lostToasts) if (hub.playerFor(slot)?.run.here !== false) { close(); lostToasts.delete(slot); }
}

// Pads are no mouse: the screen would go to sleep in the middle of a race, the page with it, and the cars would stop.
// Awake as long as somebody drove in the last five minutes.
let driven = false;
function stayAwake() {
  const now = hub.players.some((p) => p.run.sent.t && hub.t - p.run.sent.t < 5 * 60 * 1000);
  if (now !== driven) keepAwake("players", (driven = now));
}

// `arrive(input, pad)`: one without a car is pressed (views/hello.js)
export function startHands(arrive) {
  const on = () => store.state?.mode === "advanced"; // else nothing of ours drives
  let told = null; // the page where the keys were said to scroll, not to drive
  hub.setSinks({
    send: (slot, value, lane, hold) => (on() ? request("bot.throttle", { slot, value, lane, ...(hold === false && { hold }) }) : null),
    press: arrive,
    // a car's sheet, or the Race page and the big screen with nothing over them: a drawer or a dialog has the keys to itself
    shown: () => !!document.querySelector(".car-sheet") || (!!document.querySelector(".race, .bs") && !document.querySelector(".drawer, .modal")),
    elsewhere: () => {
      if (told !== location.hash && !document.querySelector(".race, .bs")) toast(t("toast.keys_elsewhere"), "info", 6000);
      told = location.hash;
    },
    lost: sayLost,
    unfocused: () => toast(t("state.focus"), "warn", 6000),
    estop: () => { if (on()) run("estop").catch(() => {}); },
  });
  hub.start();
  // the cuts the hub cannot see, as events: at once and never missed, a state comes every 100 ms only
  onEvent("estop", (e) => hub.setPaused(!!e.active));
  onEvent("bots_reset", () => hub.letGo()); // the CU's link is back
  onEvent("offline", () => hub.letGo());    // RaceLab's own is lost
  onEvent("hello", reconnected);
  onState((state) => {
    if (!state || !store.online) return;
    hub.setPaused(!!state.estop);
    follow(state);
    sayLost();
    stayAwake();
  });
}

// ------------------------------------------------------------ what a card and a sheet say of a car

const RACE_WAITS = new Set(["grid", "starting"]);

export const keysText = (input) => { const { up, lane } = hub.setup(input); return `${keyLabel(up)} ${keyLabel(lane)}`; };
export function padText(p, pad = hub.padOf(p)) {
  const k = pad ? hub.twin(pad) : 0;
  return padName(p.input) + (k ? ` · ${t("pad.number", { k })}` : "");
}

// { who, icon, label, detail, text and tone: its state line, live: the throttle its driver asks for (null: not known), lane,
// cut: the hand moves, the car does not }
export function carWords(slot, state = store.state) {
  const who = state.who[slot], bot = state.bots[slot] || {}, p = hub.playerFor(slot), car = carOf(slot);
  const w = { slot, who, name: carName(slot), color: car?.color || "#888", on: driverOn(slot), player: p,
    icon: who === "hand" ? "other" : who, label: t(`who.${who === "hand" ? "other" : who}`), detail: "", text: "", tone: "",
    live: bot.driver ? bot.throttle ?? 0 : null, lane: !!bot.lane_pending, cut: false };
  const say = (text, tone = "") => Object.assign(w, { text, tone });
  const linked = state.link.state === "connected";
  if (p) {
    const r = p.run;
    Object.assign(w, isKeys(p.input) ? { icon: "keys", label: t("who.keys", { keys: keysText(p.input) }) }
      : isPad(p.input) ? { icon: "pad", label: t("who.pad"), detail: padText(p) } : { icon: "screen", label: t("who.screen") });
    Object.assign(w, { live: r.live, lane: r.lane, cut: !r.released || !linked || !!bot.gate });
    if (!r.here) return say(t("state.lost"), "caution");
  }
  if (!w.on) return say(t("state.off"));
  if (who === "carrera") return w;
  if (!bot.driver && !p) return who === "computer" ? w : say(t("state.no_controller")); // the CU has not answered yet; car 7
  if (state.estop) return say(t("state.stop"), "stop");
  if (!linked) return say(t("state.link"), "caution");
  if (p && !attended()) return say(t("state.focus"), "caution");
  if (p && hub.busy(p)) return w;
  if (p && hub.late) return say(t("state.slow"), "caution");
  if (p && (!p.run.released || bot.manual_cut)) return say(t("state.release"), "caution");
  if (who === "nobody" && !p) return say(t("state.orphan"), "caution");
  if (who === "computer") {
    const words = provider("bots.profile");
    w.detail = words?.short(bot) || "";
    if (bot.gate === "session") return say(t("state.computer_waits"));
    if (!bot.gate && !bot.fuel_empty && words) return say(...words.doing(bot, state));
  }
  if (who === "program") w.detail = bot.agent || "";
  // a session over, the CU goes on holding every car with its lights: the page has a button for that
  if (bot.gate === "lights" && ["idle", "finished"].includes(state.session.state)) return say(t("state.lights"), "caution");
  if (bot.gate) return say(GATE_LABEL[bot.gate] || bot.gate, "caution");
  if (bot.fuel_empty) return say(t("state.fuel"), "stop");
  if (p && RACE_WAITS.has(state.session.state)) return say(t("state.grid_wait"), "caution"); // it can be driven to its place, no more
  return say(t("state.ready"), "go");
}
