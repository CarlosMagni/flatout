// Plugin front: loads each plugin's web module and lets it fill the slots the core views offer.
// A plugin module is `export default (ui) => { ui.texts({en, fr}); ui.slot("race.panels", (ctx) => ({ el, update, destroy })); }`.
// Every call into a plugin is wrapped: a broken plugin is logged and skipped, the page keeps working.
import { h } from "./dom.js";
import { addTexts, t } from "./i18n.js";
import { request, store } from "./store.js";
import * as components from "./ui/components.js";

const slots = new Map();   // slot name -> [{ id, factory }]
const loaded = new Set();  // plugin ids already imported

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
    };
    try {
      const mod = await import(p.web_url);
      await mod.default(ui);
    } catch (err) {
      console.error(`[plugin] ${p.id} failed to load`, err);
    }
  }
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
