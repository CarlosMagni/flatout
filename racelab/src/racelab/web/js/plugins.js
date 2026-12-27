// Plugin front: loads each plugin's web module and lets it fill the slots the core views offer.
// A plugin module is `export default (ui) => { ui.texts({en, fr}); ui.slot("race.panels", (ctx) => ({ el, update, destroy })); }`.
// `ui.provide(name, value)` hands a core screen something it calls in place (Setup: the bots' profile drawer).
// Every call into a plugin is wrapped: a broken plugin is logged and skipped, the page keeps working.
import { h } from "./dom.js";
import { addTexts, lang, t } from "./i18n.js";
import { request, store } from "./store.js";
import * as components from "./ui/components.js";

const slots = new Map();   // slot name -> [{ id, factory }]
const loaded = new Set();  // plugin ids already imported
const provided = new Map(); // name -> { id, value }

const logged = new Set(); // update runs at 10 Hz: say each failure once
const safe = (what, fn) => {
  try { return fn(); } catch (err) {
    if (!logged.has(what)) { logged.add(what); console.error(`[plugin] ${what}`, err); }
  }
};
const isOn = (id) => !!store.state?.plugins?.find((p) => p.id === id)?.on;

export async function loadPlugins(meta, state) {
  for (const p of meta?.plugins || []) {
    if (!p.web_url || loaded.has(p.id)) continue;
    loaded.add(p.id);
    const ui = {
      id: p.id,
      slot: (name, factory) => { slots.set(name, [...(slots.get(name) || []), { id: p.id, factory }]); },
      texts: (dict) => addTexts(p.id, dict),
      provide: (name, value) => { provided.set(name, { id: p.id, value }); },
    };
    try {
      const mod = await import(p.web_url);
      await mod.default(ui);
    } catch (err) {
      console.error(`[plugin] ${p.id} failed to load`, err);
    }
  }
}

// a manifest's words ({"en": …, "fr": …}) in the UI language
export const words = (byLang) => byLang?.[lang] || byLang?.en || "";

// The first time a plugin is switched on: what it adds and what is downloaded, then it installs itself in the background
// (state.plugins[].installing). -> false when the person said no
export async function install(id) {
  const m = store.meta.plugins.find((p) => p.id === id), adds = m.adds?.[lang] || m.adds?.en || [];
  const body = h("div.ext-popup", {},
    h("p", { text: words(m.summary) }),
    adds.length ? h("p.ext-adds", { text: t("ext.adds") }) : null,
    adds.length ? h("ul", {}, adds.map((line) => h("li", { text: line }))) : null,
    h("p.dim", { text: [m.download_mb ? t("ext.download_size", { mb: m.download_mb }) : "",
      t(m.kind === "python" ? "ext.install_restart" : "ext.install_no_restart")].filter(Boolean).join(" ") }));
  if (!await components.confirmModal({ title: t("ext.install_title", { name: words(m.name) }), body, confirmLabel: t("ext.install_go") })) return false;
  await components.run("plugin.set", { plugin: id, on: true });
  return true;
}

// What a plugin provides under `name`, while it is on (null otherwise)
export function provider(name) {
  const x = provided.get(name);
  return x && isOn(x.id) ? x.value : null;
}

// Builds every factory registered for `name` into `host`; each one is shown only while its plugin is on.
export function mountSlot(name, host) {
  const items = [];
  for (const { id, factory } of slots.get(name) || []) {
    const ctx = { store, request, run: components.run, t, h, components, on: () => isOn(id) };
    const inst = safe(`${id} slot ${name}`, () => factory(ctx));
    if (!inst?.el) continue;
    host.append(inst.el);
    items.push({ id, inst });
  }
  return {
    update(state) {
      for (const { id, inst } of items) {
        const on = isOn(id);
        inst.el.classList.toggle("hidden", !on);
        if (on) safe(`${id} update ${name}`, () => inst.update?.(state));
      }
    },
    destroy() {
      for (const { id, inst } of items) safe(`${id} destroy ${name}`, () => inst.destroy?.());
    },
  };
}
