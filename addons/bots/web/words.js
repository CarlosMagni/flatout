// The bots plugin's words about a car the computer drives, for the car's card and sheet on the Race page
// (`bots.profile`, provided by plugin.js): its settings in a line, in a word or two, and what it is doing.
import { lapTime } from "/ui/js/dom.js";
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

// its level and its pilot; in a trial two pilots take turns at this wheel, lap by lap: whoever watches must know which it is
export function short(bot) {
  const p = bot.profile;
  if (p?.kind !== "brain") return p ? profileKindLabel(p.kind) : "";
  if (bot.brain?.arm) return t("bots.trial_lap", { name: pilotLabel(bot.brain.arm) });
  const level = levelOf(p);
  return [level === "custom" ? "" : t(`bots.ai.lv.${level}`), pilotLabel(p.pilot)].filter(Boolean).join(" · ");
}

// what it is doing, and why it cannot do more: [text, tone]
export function doing(bot, state) {
  const { profile: p, brain } = bot;
  if (p?.kind === "corners" && bot.drive) return [t(`bots.drive.${bot.drive === "map" ? "map" : "pace"}`), bot.drive === "map" ? "" : "caution"];
  if (p?.kind !== "brain" || !brain) return [t("state.ready"), "go"];
  if (brain.pilot_why === "pilot.why.stalled_switch") return [t(brain.pilot_why), "stop"];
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
