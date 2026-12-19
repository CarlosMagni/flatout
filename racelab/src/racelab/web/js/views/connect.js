// CU choice: first "how is it plugged in?" (AppConnect Bluetooth, USB cable, ESP32 radio, virtual CU), then only
// that method's explanation and actions. The radio is offered once its hub (the ESP32 on USB) is plugged in. Used on the welcome screen (no CU yet) and in System.
import { h, setText, toggle } from "../dom.js";
import { t } from "../i18n.js";
import { refreshMeta, request } from "../store.js";
import { Choice, Toggle, run, toast } from "../ui/components.js";
import { seenText } from "./radio.js";

const OPTIONS = [
  {
    transport: "ble",
    title: t("connect.ble.title"),
    text: t("connect.ble.text"),
  },
  {
    transport: "serial",
    title: t("connect.serial.title"),
    text: t("connect.serial.text"),
  },
  {
    transport: "radio",
    title: t("connect.radio.title"),
    text: t("connect.radio.text"),
  },
  {
    transport: "sim",
    title: t("connect.sim.title"),
    text: t("connect.sim.text"),
  },
];

export class ConnectChooser {
  constructor({ compact = false } = {}) {
    this.compact = compact;
    this.busy = false;
    this.rows = new Map();
    this.results = h("div.cx-results.hidden");
    this.message = h("p.cx-message.hidden");
    this.stock = Toggle(false, null, t("connect.stock_aria"));
    const list = h("div.cx-list");
    for (const opt of OPTIONS) {
      const row = this.makeRow(opt);
      this.rows.set(opt.transport, row);
      list.append(row.el);
    }
    this.radioOn = false; // the radio is among the choices: its hub is plugged in, or it is the CU in use
    this.method = Choice(this.choices(),
      { label: t("connect.how"), onChange: (m) => { this.picked = m; this.hideResults(); this.showMethod(); } });
    this.disconnect = h("button.btn.ghost.sm.hidden", { onclick: () => this.connect("none") }, t("connect.disconnect"));
    this.el = h(`div.cx${compact ? ".compact" : ""}`, {},
      h("div.cx-how", {}, h("span.cx-how-label", { text: t("connect.how") }), this.method.el),
      list, this.results, this.message, this.disconnect);
    this.showMethod();
  }

  choices() {
    return OPTIONS.filter((o) => o.transport !== "radio" || this.radioOn).map((o) => ({ value: o.transport, label: o.title }));
  }

  // only the picked method's row; picked = the user's last click, else the CU in use, else Bluetooth
  showMethod(link = {}) {
    let m = this.picked || (this.rows.has(link.transport) ? link.transport : "ble");
    if (m === "radio" && !this.radioOn) m = "ble";
    this.method.value = m;
    for (const [transport, row] of this.rows) toggle(row.el, "hidden", transport !== m);
  }

  makeRow(opt) {
    const status = h("span.chip.hidden");
    const actions = h("div.cx-actions");
    if (opt.transport === "ble") {
      actions.append(
        h("button.btn.primary", { onclick: () => this.connect("ble") }, t("connect.connect")),
        h("button.btn", { onclick: () => this.scan("ble") }, t("connect.search")));
    } else if (opt.transport === "radio") {
      actions.append(h("button.btn.primary", { onclick: () => this.connect("radio") }, t("connect.connect")));
    } else if (opt.transport === "sim") {
      actions.append(
        h("button.btn", { onclick: () => this.connect("sim", "", this.stock.input.checked) }, t("connect.start")),
        h("label.cx-stock", {}, this.stock.el, h("span", { text: t("connect.stock") })));
    } else {
      actions.append(h("button.btn", { onclick: () => this.scan("serial") }, t("connect.search_ports")));
    }
    const text = h("div.cx-text", {}, h("div.cx-title", {}, opt.title, status), h("div.cx-desc", { text: opt.text }));
    if (opt.transport === "radio") { // the CU's ESP32 as the hub hears it: a dot and its words
      this.nodeDot = h("span.dot", { "aria-hidden": "true" });
      this.nodeText = h("span");
      text.append(h("div.cx-node", { role: "status" }, this.nodeDot, this.nodeText));
    }
    const el = h("div.cx-row", {}, text, actions);
    return { el, status, actions };
  }

  update(state) {
    const link = state?.link || {};
    const hub = !!state?.radio?.hub;
    const node = (state?.radio?.devices || []).find((d) => d.node === 0);
    const byRadio = link.transport === "radio";
    const loss = byRadio && link.state === "connected" && link.loss_pct ? Math.round(link.loss_pct) : 0;
    const sig = `${link.transport}|${link.state}|${this.busy}|${hub}|${node?.online}|${node?.online ? "" : Math.round(node?.seen_s ?? -1)}|${loss}`;
    if (sig === this.sig) return;
    this.sig = sig;
    if (this.radioOn !== (hub || byRadio)) {
      this.radioOn = hub || byRadio;
      this.method.setOptions(this.choices());
    }
    this.showMethod(link);
    this.nodeDot.className = `dot ${!hub || !node ? "" : node.online ? "ok" : "warn"}`.trim();
    setText(this.nodeText, !hub ? t("radio.no_hub") : !node ? t("connect.radio.node_none")
      : !node.online ? t("connect.radio.node_offline", { seen: seenText(node.seen_s).toLowerCase() })
        : loss ? t("connect.radio.node_loss", { pct: loss }) : t("connect.radio.node_online"));
    for (const [transport, row] of this.rows) {
      const current = link.transport === transport;
      toggle(row.el, "on", current);
      toggle(row.status, "hidden", !current);
      if (current) {
        const ok = link.state === "connected";
        row.status.className = `chip ${ok ? "go" : link.state === "lost" ? "stop" : "caution"}`;
        setText(row.status, ok ? t("connect.status_connected") : link.state === "lost" ? t("connect.status_lost") : t("connect.status_searching"));
      }
      row.actions.querySelectorAll("button").forEach((b) => (b.disabled = this.busy));
    }
    toggle(this.disconnect, "hidden", !this.compact || link.transport === "none");
  }

  async connect(transport, device = "", stock = false) {
    if (this.busy) return;
    this.busy = true;
    this.sig = null;
    try {
      await run("cu.connect", { transport, device, stock });
      await refreshMeta();
      this.hideResults();
    } catch {
      /* toast already shown */
    } finally {
      this.busy = false;
      this.sig = null;
    }
  }

  async scan(kind) {
    if (this.busy) return;
    this.busy = true;
    this.sig = null;
    toggle(this.results, "hidden", false);
    toggle(this.message, "hidden", true);
    this.results.replaceChildren(h("p.faint", { text: kind === "ble" ? t("connect.scanning_ble") : t("connect.scanning_ports") }));
    try {
      const res = await request("cu.scan", { timeout: 5 }, 30000);
      const devices = res.devices.filter((d) => d.transport === kind);
      // scan errors come from the server (English); Bluetooth ones mention "Bluetooth"
      const isBle = (e) => /bluetooth/i.test(e);
      const errors = kind === "ble" ? res.errors.filter(isBle) : res.errors.filter((e) => !isBle(e));
      this.results.replaceChildren(...(devices.length
        ? devices.map((d) => h("div.cx-device", {},
          h("div", {}, h("div", { text: d.label }), h("div.mono.faint", { text: d.device })),
          h("button.btn.primary.sm", { onclick: () => this.connect(d.transport, d.device) }, t("connect.connect"))))
        : [h("p.faint", { text: kind === "ble" ? t("connect.none_ble") : t("connect.none_serial") })]));
      if (errors.length) {
        setText(this.message, errors.join(" · "));
        toggle(this.message, "hidden", false);
      }
    } catch (e) {
      this.results.replaceChildren();
      toast(e.message, "error", 5000);
    } finally {
      this.busy = false;
      this.sig = null;
    }
  }

  hideResults() {
    toggle(this.results, "hidden", true);
    toggle(this.message, "hidden", true);
  }
}
