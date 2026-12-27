// The bots plugin's words about a car the computer drives, for the car's card and sheet on the Race page
// (`bots.profile`, provided by plugin.js): its settings in a line (for the advanced corner), in a word, and what it is doing,
// said so that a child reads it.
import { lapTime } from "/ui/js/dom.js";
import { carName } from "/ui/js/driving.js";
import { t, tOr } from "/ui/js/i18n.js";
import { profileLabel as profileKindLabel, store } from "/ui/js/store.js";
import { levelOf } from "./drawer.js";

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

// its level; in a trial two pilots take turns at this wheel, lap by lap: whoever watches must know which it is
export function short(bot) {
  const p = bot.profile;
  if (p?.kind !== "brain") return p ? profileKindLabel(p.kind) : "";
  if (bot.brain?.arm) return t("bots.trial_lap", { name: pilotLabel(bot.brain.arm) });
  const level = levelOf(p);
  return t(level === "custom" ? "bots.ai.lv.custom" : `bots.ai.lv.${level}`);
}

const WAITS_M = 2.5;
const DRIVES = new Set(["brain.intent.map", "brain.intent.pace", "brain.intent.copy"]); // nothing special: how, the settings say

// the car that one standing waits behind: the closest in front, in its lane before the other (bots/profiles.py stops it there)
function inFront(car, cars) {
  const length = [store.meta?.track?.length_m].flat()[0] || 0, gap = (o) => ((o.s - car.s + 1) % 1) * length;
  const near = cars.filter((o) => o.slot !== car.slot && gap(o) < WAITS_M).sort((a, b) => (a.lane !== car.lane) - (b.lane !== car.lane) || gap(a) - gap(b));
  return near[0];
}

// what it is doing, and why it stands or cannot do more: [text, tone]
export function doing(bot, state) {
  const { profile: p, brain } = bot, car = state.positions?.stale ? null : state.positions?.cars?.find((c) => c.slot === bot.slot);
  if (car?.off) return [t("state.off_track"), "caution"];
  if (brain?.pilot_why === "pilot.why.stalled_switch") return [t(brain.pilot_why), "stop"];
  if (p?.kind !== "brain" || !brain || (DRIVES.has(brain.intent_key) && !brain.pilot_why)) {
    const front = car && !bot.throttle && !(car.v > 0.05) && inFront(car, state.positions.cars);
    return front ? [t("state.car_ahead", { name: carName(front.slot) }), ""] : [t("state.drives"), "go"];
  }
  const args = { ...(brain.intent_args || {}) };
  if (args.slot != null) args.name = state.cars.find((c) => c.slot === args.slot)?.name || t("car.n", { n: args.slot + 1 });
  const text = t(brain.intent_key, args);
  return args.why ? [`${text} · ${t(args.why)}`, "caution"] : [text, ""];
}

// the brain's pilots come from meta.pilots (a registry on the server): never a hard-coded list here
function pilotLabel(name) {
  const p = (store.meta?.pilots || []).find((x) => x.name === name);
  return p ? tOr(p.label_key, p.label) : name;
}
