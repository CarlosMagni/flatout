// What the cars' measured physics (garage section "physics", written by an add-on: today "Tracking without a camera")
// looks like in the Garage: the source line of a car, its headline figures, the detail drawer and the comparison.
// Nothing here names the add-on: its name, whether it runs and its page come from the section's `source` and head.
import { h } from "../dom.js";
import { lang, t } from "../i18n.js";
import { request } from "../store.js";
import { Segmented, openDrawer, panel, withLang } from "../ui/components.js";

const LOCAL = new Set(["localhost", "127.0.0.1", "[::1]"]);
const TOL = 0.15; // the absolute figures (m/s², m/s) are known to about 15 %: smaller differences mean nothing
const nf = {}; // decimals -> formatter
const num = (v, dec) => (v == null || !Number.isFinite(v) ? "—"
  : (nf[dec] ||= new Intl.NumberFormat(lang, { minimumFractionDigits: dec, maximumFractionDigits: dec })).format(v));

export const physicsOf = (car) => car.sections?.physics || null;
const addonName = (src) => src?.name?.[lang] || src?.name?.en || t("gphys.addon");

function ago(iso) {
  const s = (Date.now() - Date.parse(iso)) / 1000;
  if (!(s >= 90)) return t("gphys.ago_now");
  if (s < 5400) return t("gphys.ago_min", { n: Math.round(s / 60) });
  if (s < 36 * 3600) return t("gphys.ago_h", { n: Math.round(s / 3600) });
  return t("gphys.ago_d", { n: Math.round(s / 86400) });
}

/** measured: the add-on wrote it; live: and it runs now; frozen: it does not (the profile stays, dated);
 *  waiting / off: not measured yet, the add-on runs / is off; missing: not measured, add-on not installed. */
export function stateOf(sec) {
  const s = sec.source || {};
  if (sec.rev != null) return s.running ? "live" : "frozen";
  if (!s.installed) return "missing";
  return s.running ? "waiting" : "off";
}

/** The source line of a car: a dot, who measured it / what is missing, and the way to the add-on. */
export function sourceLine(sec) {
  const st = stateOf(sec), name = addonName(sec.source), when = sec.updated ? ago(sec.updated) : "";
  const key = st === "frozen" ? (sec.source?.installed ? "frozen" : "gone") : st;
  const settings = h("a", { href: "#/settings" }, t(st === "missing" ? "gphys.add" : "gphys.settings"));
  const page = sec.ui_url, local = LOCAL.has(location.hostname) && /^https?:\/\//i.test(page || "");
  const link = st === "live" ? (local ? h("a", { href: withLang(page), target: "_blank", rel: "noopener" }, t("gphys.open", { name })) : null)
    : st === "waiting" ? null : settings;
  return h(`p.gsrc.${st}`, {}, h("i.gsrc-dot", { "aria-hidden": "true" }),
    h("span", {}, t(`gphys.src.${key}`, { name, ago: when }), link ? " " : "", link));
}

/** The car's calibration sheet (section "calibration": what does not change while it drives): what is measured, what is
 *  missing. Nothing for a car no sensor was ever heard of. */
export function calibLine(car) {
  const sec = car.sections?.calibration;
  if (!sec || (sec.rev == null && physicsOf(car)?.rev == null)) return null;
  const parts = ["sensor", "motor"], done = parts.filter((k) => sec.summary?.[k]), left = parts.filter((k) => !done.includes(k));
  const names = (ks) => ks.map((k) => t(`gcal.${k}`)).join(", ");
  const text = [done.length ? t("gcal.done", { parts: names(done), ago: ago(sec.updated) }) : "",
    left.length ? t("gcal.todo", { parts: names(left) }) : ""].filter(Boolean).join(", ");
  return h(`p.gsrc.${left.length ? "frozen" : "live"}`, { title: t("gcal.why") },
    h("i.gsrc-dot", { "aria-hidden": "true" }), h("span", { text }));
}

const reason = (d) => t("gphys.scale_bad", { v: num(d?.calibration?.rest_accel_ms2, 1) });

// ------------------------------------------------------------ card: headline figures

/** The four figures of a car's card (the add-on's `summary`), plain words. Absolute ones greyed when the sensor scale is off. */
export function headline(sec) {
  const s = sec.summary;
  if (!s) return null;
  const bad = s.scale_ok === false, why = t("gphys.scale_bad_short");
  const stat = (label, value, unit, ci, grey) => h(`div.gstat${grey ? ".grey" : ""}`, { title: grey ? why : "" },
    h("span.gstat-l", { text: label }),
    h("span.gstat-v", {}, h("b", { text: value }), unit ? ` ${unit}` : "", ci ? h("small.faint", { text: ` ± ${ci}` }) : null),
    grey ? h("span.gstat-w", { text: t("gphys.unreliable") }) : null);
  const g = s.grip_held_ms2 || {}, c = s.curve_speed_ms || {};
  return h("div", {},
    h("p.gbasis.faint", { text: t("gphys.basis", { who: t(`gphys.who.${s.basis}`), laps: s.laps ?? 0, min: num(s.drive_min, 0) }) }),
    h("div.gstats", {},
      stat(t("gphys.grip"), num(g.value, 1), "m/s²", g.ci95 != null && num(g.ci95, 1), bad),
      stat(t("gphys.speed"), num(c.value, 2), "m/s", c.ci95 != null && num(c.ci95, 2), bad),
      stat(t("gphys.offs"), num(s.offs_per_lap, 2)),
      stat(t("gphys.best"), s.lap_best_s != null ? `${num(s.lap_best_s, 2)} s` : "—")));
}

// ------------------------------------------------------------ detail drawer

const figs = (d) => d || {};
function row(label, hint, f, unit, dec, grey) {
  const v = typeof f === "number" ? { value: f } : f || {};
  const small = v.n != null && v.n < 20 && v.ci95 !== undefined;
  return h(`div.phy-row${grey ? ".grey" : ""}`, {},
    h("div.phy-name", {}, h("span", { text: label }), hint ? h("small.faint", { text: hint }) : null),
    h("div.phy-val", {}, h("b", { text: num(v.value, dec) }), unit ? ` ${unit}` : "",
      v.ci95 != null ? h("small.faint", { text: ` ± ${num(v.ci95, dec)}` }) : null,
      v.n != null ? h("small.faint.phy-n", { text: `n = ${v.n}` }) : null,
      small ? h("small.phy-few", { text: t("gphys.few") }) : null));
}

function who(d, bad) {
  const slide = figs(d.slide_beta_deg), r = (x, dec = 2) => num(x, dec);
  return [
    h("h4", { text: t("gphys.h.corners") }),
    row(t("gphys.grip"), t("gphys.grip_hint"), d.grip_held_ms2, "m/s²", 2, bad),
    row(t("gphys.grip_in"), "", figs(d.grip_by_radius).inner, "m/s²", 2, bad),
    row(t("gphys.grip_out"), "", figs(d.grip_by_radius).outer, "m/s²", 2, bad),
    row(t("gphys.speed"), t("gphys.speed_hint"), d.curve_speed_ms, "m/s", 2, bad),
    row(t("gphys.slide"), t("gphys.slide_hint", { share: r((slide.share_over_10deg || 0) * 100, 1) }), { value: slide.p90, n: slide.n }, "°", 1),
    row(t("gphys.before_off"), t("gphys.before_off_hint"), d.a_lat_before_off_ms2, "m/s²", 1, bad),
    h("h4", { text: t("gphys.h.laps") }),
    row(t("gphys.best"), "", d.lap_best_s, "s", 2),
    row(t("gphys.median"), "", d.lap_median_s, "s", 2),
    row(t("gphys.offs"), t("gphys.offs_hint", { n: d.offs ?? "?" }), d.offs_per_lap, "", 2),
    row(t("gphys.laps"), "", d.laps, "", 0),
    row(t("gphys.passes"), "", d.curve_passes, "", 0),
    row(t("gphys.minutes"), "", d.drive_min, "min", 0),
  ];
}

function detail(sec) {
  const d = sec.data || {}, bad = d.calibration?.scale_ok === false, rel = d.reliability || {}, vib = d.vibration || {};
  const kinds = ["human", "bot"].filter((k) => d[k]);
  let kind = kinds.includes("human") ? "human" : kinds[0];
  const body = h("div");
  const paint = () => body.replaceChildren(...(kind ? who(d[kind], bad) : [h("p.dim", { text: t("gphys.none") })]));
  const seg = kinds.length > 1 ? Segmented(kinds.map((k) => ({ value: k, label: t(`gphys.who.${k}`) })), kind,
    (v) => { kind = v; seg.set(v); paint(); }, t("gphys.who_label")) : null;
  paint();
  const z = vib.moving_accel_xyz_ms2?.[2];
  return [
    sourceLine(sec),
    bad ? h("p.phy-warn", { text: reason(d) }) : null,
    seg ? h("div.phy-seg", {}, seg.el) : null,
    body,
    h("h4", { text: t("gphys.h.wiring") }),
    h("p.dim.small", { text: t("gphys.wiring_hint") }),
    row(t("gphys.cuts"), t("gphys.cuts_hint"), rel.power_cuts_per_min, t("gphys.per_min"), 1),
    row(t("gphys.drops"), t("gphys.drops_hint"), rel.sensor_dropouts_per_min, t("gphys.per_min"), 1),
    row(t("gphys.vibration"), t("gphys.vibration_hint"), z, "m/s²", 1, bad),
    row(t("gphys.rest"), t("gphys.rest_hint"), d.calibration?.rest_accel_ms2, "m/s²", 1),
    h("p.dim.small.phy-foot", { text: t("gphys.foot") }),
  ].filter(Boolean); // replaceChildren writes a null as the word "null"
}

export function openPhysics(car) {
  const box = h("div.phy", {}, h("p.dim", { text: t("gphys.loading") }));
  openDrawer(t("gphys.title", { name: car.name }), box);
  request("garage.physics", { name: car.name }).then(
    (sec) => box.replaceChildren(...(sec?.rev != null ? detail(sec) : [sourceLine(sec || physicsOf(car))])),
    (e) => box.replaceChildren(h("p.dim", { text: e.message })));
}

// ------------------------------------------------------------ comparison

const full = new Map(); // "name|rev" -> Promise<section>: a section is read again only when its rev moves
const fullOf = (car) => {
  const k = `${car.name}|${physicsOf(car).rev}`;
  if (!full.has(k)) full.set(k, request("garage.physics", { name: car.name }).catch(() => null));
  return full.get(k);
};

// which figure of the profile, whether it is an absolute one (m/s², m/s) and whether near-equal values mean "no difference"
const GROUPS = [
  { id: "grip", get: (d) => d.human?.grip_held_ms2, unit: "m/s²", dec: 1, abs: true },
  { id: "speed", get: (d) => d.human?.curve_speed_ms, unit: "m/s", dec: 2, abs: true },
  { id: "slide", get: (d) => ({ value: d.human?.slide_beta_deg?.p90 }), unit: "°", dec: 1 },
  { id: "offs", get: (d) => ({ value: d.human?.offs_per_lap }), unit: "", dec: 2 },
];
const WIRING = [
  { id: "cuts", get: (d) => ({ value: d.reliability?.power_cuts_per_min }), unit: t("gphys.per_min"), dec: 1 },
  { id: "drops", get: (d) => ({ value: d.reliability?.sensor_dropouts_per_min }), unit: t("gphys.per_min"), dec: 1 },
];

function bars(g, cars) {
  const items = cars.map((c) => ({ c, f: g.get(c.data) || {}, grey: g.abs && c.data?.calibration?.scale_ok === false }))
    .filter((x) => x.f.value != null);
  const ok = items.filter((x) => !x.grey);
  const max = Math.max(...ok.map((x) => x.f.value + (x.f.ci95 || 0)), 1e-9) * 1.08;
  const vals = ok.map((x) => x.f.value);
  const same = g.abs && vals.length > 1 && Math.max(...vals) / Math.min(...vals) <= 1 + TOL;
  const pct = (v) => `${Math.max(0, Math.min(100, (v / max) * 100))}%`;
  return h("div.cmp-group", {},
    h("h3", {}, t(`gphys.cmp.${g.id}`), g.unit ? h("span.faint", { text: ` (${g.unit.trim()})` }) : null),
    h("p.dim.small", { text: t(`gphys.cmp.${g.id}_hint`) }),
    ...items.map(({ c, f, grey }) => {
      const ci = f.ci95 != null && !grey;
      const label = grey ? t("gphys.unreliable") : `${num(f.value, g.dec)}${ci ? ` ± ${num(f.ci95, g.dec)}` : ""}`;
      return h(`div.cmp-row${grey ? ".grey" : ""}`, { title: grey ? reason(c.data) : "" },
        h("span.cmp-car", { text: c.name }),
        h("span.cmp-track", {}, grey ? null : h("i.cmp-bar", { style: `width:${pct(f.value)}` }),
          ci ? h("i.cmp-ci", { style: `left:${pct(f.value - f.ci95)};width:${pct(2 * f.ci95)}` }) : null),
        h("span.cmp-val", { text: label }));
    }),
    same ? h("p.cmp-same", { text: t("gphys.cmp.same") }) : null);
}

/** The cars side by side (human figures only: a bot does not drive like a person). Bars from zero, whisker = ci95,
 *  cars in the garage's order (never sorted by value: the differences are mostly within the uncertainty). */
export function Compare() {
  const el = h("div.cmp", { hidden: true });
  let sig = "";
  async function update(garage) {
    const cars = garage.filter((c) => physicsOf(c)?.rev != null);
    const now = JSON.stringify(cars.map((c) => [c.name, physicsOf(c).rev]));
    if (now === sig) return;
    sig = now;
    const secs = await Promise.all(cars.map(fullOf));
    if (sig !== now) return; // the garage moved on while reading
    const withData = cars.map((c, i) => ({ name: c.name, data: secs[i]?.data })).filter((c) => c.data?.human);
    el.hidden = !cars.length;
    el.replaceChildren(panel(t("gphys.cmp.title"), withData.length < 2
      ? h("p.dim", { text: t("gphys.cmp.need_two") })
      : [h("p.dim.small", { text: t("gphys.cmp.hint") }),
        ...GROUPS.map((g) => bars(g, withData)),
        h("h4", { text: t("gphys.h.wiring") }),
        h("p.dim.small", { text: t("gphys.wiring_hint") }),
        ...WIRING.map((g) => bars(g, withData)),
        h("p.dim.small.phy-foot", { text: t("gphys.foot") })]));
  }
  return { el, update };
}
