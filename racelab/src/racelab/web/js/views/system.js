// System screen: CU link, CU buttons, garage (car programming), raw console,
// API and log.
import { IDLE_STATES, h, inkOn, setText, toggle, wallTime } from "../dom.js";
import { LANGUAGES, lang, locale, logText, setLang, t } from "../i18n.js";
import { onEvent, readJson, request, store, writeJson } from "../store.js";
import { Choice, Segmented, Stepper, Toggle, confirmModal, copyText, panel, run, toast } from "../ui/components.js";
import { FirmwarePanel } from "./firmware.js";
import { ConnectChooser } from "./connect.js";
import { RadioPanel } from "./radio.js";
import { mountSlot } from "../plugins.js";

const UPDATE_WAIT_MS = 30000;

const TRANSPORT = {
  ble: t("sys.transport.ble"), serial: t("sys.transport.serial"), radio: t("sys.transport.radio"), sim: t("sys.transport.sim"), none: t("sys.transport.none"),
};
const LINK = {
  connected: { dot: "ok", label: t("sys.link.connected") },
  idle: { dot: "", label: t("sys.link.idle") },
  connecting: { dot: "warn", label: t("sys.link.connecting") },
  updating: { dot: "warn", label: t("sys.link.updating") },
  lost: { dot: "bad", label: t("sys.link.lost") },
  closed: { dot: "", label: t("sys.link.closed") },
};
const CU_BUTTONS = {
  race: [
    { id: "pace", label: "Pace car / ESC" },
    { id: "start", label: "Start / Enter" },
  ],
  menu: [
    { id: "speed", label: "Speed" },
    { id: "brake", label: "Brake" },
    { id: "fuel", label: "Fuel" },
    { id: "code", label: "Code" },
  ],
};
const GARAGE_FIELDS = [
  { key: "speed", label: t("garage.speed"), def: 10 },
  { key: "brake", label: t("garage.brake"), def: 10 },
  { key: "fuel", label: t("garage.fuel"), def: 15 },
];
const REFUSED = /^[GEFCB]/; // bootloader, firmware, CU settings, bots
const CONSOLE_MAX = 300;
const LOG_MAX = 200;
const GARAGE_KEY = "racelab.garage";

// ------------------------------------------------------------ small helpers

// a Bluetooth serial port (macOS: "bt:<address>", or an RFCOMM /dev entry), else a cable
const isBluetoothPort = (p) => /^bt:/.test(p.device) || /bluetooth|rfcomm|wireless/i.test(`${p.device} ${p.label}`);

// a titled block inside the folded Advanced options panel
const advBlock = (title, body) => h("div.adv-block", {}, h("div.panel-head", {}, h("h2", { text: title })), body);

function kv(label) {
  const value = h("dd");
  return { row: h("div.kv", {}, h("dt", { text: label }), value), value };
}

// readable display of a raw frame (control bytes escaped)
const printable = (text) => String(text ?? "").replace(/[^\x20-\x7e]/g, (c) => `\\x${c.charCodeAt(0).toString(16).padStart(2, "0")}`);

const clock8 = (epoch = Date.now() / 1000) =>
  new Date(epoch * 1000).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit", second: "2-digit" });

// two cars have one number (race/engine.py): said on every page, whichever is open; the card below changes a number
onEvent("log", (entry) => { if (entry.key === "same_number") toast(logText(entry), "error", 12000); });

// ============================================================ view

export class SystemView {
  constructor(root) {
    this.root = root;
    this.off = [];
    this.sig = null;
    this.metaRef = null;
    this.tracing = false;
    this.history = [];
    this.historyAt = -1;

    this.buildConnection();
    this.buildEight();
    this.buildButtons();
    this.buildGarage();
    this.buildConsole();
    this.buildUpdate();
    // the ESP32 radio devices (views/radio.js), under the CU link: shown once a hub or a device is known
    this.radio = new RadioPanel();
    this.radioPanel = panel(t("radio.title"), this.radio.el);
    this.buildLog();
    this.fwPanel = new FirmwarePanel();
    // Advanced options (folded): the firmware panel, then the raw console and the full debug log
    this.fwPanel.el.querySelector(".panel-body").append(this.consolePanel, this.buildDebug());
    this.buildFoot();

    const pluginPanels = h("div.plugin-panels");
    this.slot = mountSlot("system.panels", pluginPanels);
    root.append(h("div.screen.sys", {},
      h("h1.page", { text: t("nav.system") }),
      h("div.sys-cols", {},
        h("div.sys-col", {}, this.connPanel, this.eightPanel, this.radioPanel, this.ifacePanel, this.buttonsPanel, this.updatePanel),
        h("div.sys-col", {}, this.botsPanel, pluginPanels, this.fwPanel.el)),
      this.logPanel,
      this.foot));

    this.off.push(onEvent("log", (entry) => this.addLog(entry)));
    this.off.push(onEvent("raw", (msg) => this.onRaw(msg)));
    this.applyMeta();
    if (store.state) this.update(store.state);
  }

  destroy() {
    this.slot.destroy();
    this.off.forEach((f) => f());
    // the raw trace must not keep running once the screen is left
    if (this.tracing) request("subscribe", { raw: false }).catch(() => {});
  }

  hello() {
    // new WebSocket connection: the raw frame subscription is lost
    this.tracing = false;
    this.traceToggle.input.checked = false;
    this.metaRef = null;
    this.applyMeta();
    this.renderLog();
    this.fwPanel.hello();
  }

  // ------------------------------------------------------------ connection

  buildConnection() {
    this.dot = h("span.dot");
    this.stateText = h("span");
    const rows = {
      state: kv(t("sys.kv.state")), transport: kv(t("sys.kv.transport")), device: kv(t("sys.kv.device")), version: kv(t("sys.kv.cu_fw")),
      bots: kv(t("sys.kv.bots_fw")), rtt: kv(t("sys.kv.latency")), rate: kv(t("sys.kv.rate")), queue: kv(t("sys.kv.queue")),
      error: kv(t("sys.kv.error")),
    };
    rows.state.value.append(this.dot, this.stateText);
    rows.state.value.classList.add("with-dot");
    this.botsChip = h("span.chip");
    rows.bots.value.append(this.botsChip);
    this.c = rows;
    this.drop = h("button.btn.sm", { type: "button", onclick: () => run("sim.drop_link", { seconds: 3 }).catch(() => {}) }, t("sys.drop"));
    this.simBox = h("div.sim-box.hidden", {}, this.drop,
      h("p.note", { text: t("sys.drop_note") }));
    this.chooser = new ConnectChooser({ compact: true });
    this.sourceSel = Choice(["auto", "interface", "cu"].map((v) => ({ value: v, label: t(`sys.source.${v}`) })),
      { label: t("sys.source.title"), onChange: () => this.setSource() });
    this.sourceNow = h("span");
    this.buildInterface();
    // three blocks, each with its own title: CU link, bots source, controller interface
    const diag = h("details.sys-more", {}, h("summary", { text: t("sys.diag") }),
      h("dl.kv-list", {}, rows.rtt.row, rows.rate.row, rows.queue.row, rows.error.row));
    this.connPanel = panel(t("sys.connection"), [
      h("dl.kv-list", {}, rows.state.row, rows.transport.row, rows.device.row, rows.version.row), diag, this.simBox,
      h("div.eyebrow.sys-sub", { text: t("sys.change_cu") }), this.chooser.el]);
    const sourceRow = kv(t("sys.source.used"));
    sourceRow.value.append(this.sourceNow);
    // left, with the CU: the bots box, something one plugs in. Right: the choice of what the bots' throttle goes through
    const sourceList = h("dl.kv-list", {}, kv(t("sys.source.choice")).row, rows.bots.row, sourceRow.row);
    this.ifacePanel = panel(t("sys.iface.panel"), [this.ifaceBox]);
    this.botsPanel = panel(t("sys.bots_panel"), [h("p.note.sys-lead", { text: t("sys.source.note") }), sourceList]);
    sourceList.querySelector("dd").append(this.sourceSel.el);
  }

  // the controller interface (racelab/drive/, docs/controller-interface.md): hardware on a controller
  // socket that plays the controllers, on its own serial port next to the CU's
  buildInterface() {
    this.ifaceChip = h("span.chip.hidden");
    this.ifaceDevice = h("div.cx-desc");
    this.ifaceReport = h("div.cx-desc.mono.faint.hidden");
    this.ifaceResults = h("div.cx-results.hidden");
    this.ifaceRemove = h("button.btn.ghost.sm.hidden", { type: "button", onclick: () => this.setInterface("") }, t("sys.iface.remove"));
    this.ifaceScan = h("button.btn", { type: "button", onclick: () => this.scanInterface() }, t("connect.search"));
    // how the box reaches the computer: USB cable or Bluetooth (the search lists only that kind)
    this.ifaceMethod = Choice([{ value: "usb", label: t("sys.iface.usb") }, { value: "bt", label: t("sys.iface.bt") }],
      { label: t("connect.how"), onChange: () => toggle(this.ifaceResults, "hidden", true) });
    this.ifaceBox = h("div.cx.compact", {},
      h("p.note.sys-lead", { text: t("sys.iface.text") }),
      h("div.cx-how", {}, h("span.cx-how-label", { text: t("sys.iface.how") }), this.ifaceMethod.el),
      h("div.cx-list", {}, h("div.cx-row", {},
        h("div.cx-text", {}, h("div.cx-title", {}, t("sys.iface.state"), this.ifaceChip), this.ifaceDevice, this.ifaceReport),
        h("div.cx-actions", {}, this.ifaceScan, this.ifaceRemove))),
      this.ifaceResults);
  }

  updateInterface(link) {
    const device = link.interface_device;
    const state = device ? link.interface || "idle" : null;
    toggle(this.ifaceChip, "hidden", !state);
    if (state) {
      const cls = `chip ${{ connected: "go", lost: "stop", connecting: "caution" }[state] || ""}`.trim();
      if (this.ifaceChip.className !== cls) this.ifaceChip.className = cls;
      setText(this.ifaceChip, t(`sys.iface.state_${state}`));
    }
    if (device) this.ifaceMethod.value = isBluetoothPort({ device, label: "" }) ? "bt" : "usb";  // the box in use
    setText(this.ifaceDevice, device ? device + (link.interface_error ? ` · ${link.interface_error}` : "") : t("sys.iface.none"));
    toggle(this.ifaceDevice, "mono", !!device);
    toggle(this.ifaceRemove, "hidden", !device);
    // what the device says about itself (its report line, key=value): shown as it comes
    const info = link.interface_info || {};
    const report = Object.entries(info).filter(([k]) => k !== "name").map(([k, v]) => `${k}=${v}`).join("  ");
    setText(this.ifaceReport, report ? `${info.name ? info.name + ": " : ""}${report}` : "");
    toggle(this.ifaceReport, "hidden", !report || state !== "connected");
  }

  async scanInterface() {
    this.ifaceScan.disabled = true;
    toggle(this.ifaceResults, "hidden", false);
    this.ifaceResults.replaceChildren(h("p.faint", { text: t("sys.iface.scanning") }));
    try {
      const res = await request("interface.scan", {});
      const bt = h("div.cx-results");
      const wantBt = this.ifaceMethod.value === "bt";
      const ports = res.ports.filter((p) => isBluetoothPort(p) === wantBt);
      this.ifaceResults.replaceChildren(...(ports.length
        ? ports.map((p) => h("div.cx-device", {},
          h("div", {}, h("div", { text: p.label }), h("div.mono.faint", { text: p.device })),
          h("button.btn.primary.sm", { type: "button", onclick: () => this.setInterface(p.device) }, t("sys.iface.use"))))
        : [h("p.faint", { text: t(wantBt ? (res.pairing ? "sys.iface.no_ports_pairing" : "sys.iface.no_bt") : "sys.iface.no_ports") })]), bt);
      // Bluetooth: modules in range not paired yet, RaceLab pairs them itself (macOS, blueutil)
      if (wantBt && res.pairing) {
        bt.replaceChildren(h("p.faint", { text: t("sys.iface.bt_scanning") }));
        const found = await request("interface.bt_scan", {}, 45000);
        bt.replaceChildren(...(found.devices.length
          ? found.devices.map((d) => h("div.cx-device", {},
            h("div", {}, h("div", { text: d.name }), h("div.mono.faint", { text: d.address })),
            h("button.btn.primary.sm", { type: "button", onclick: (ev) => this.pairInterface(d, ev.currentTarget) }, t("sys.iface.pair"))))
          : [h("p.faint", { text: t("sys.iface.bt_none") })]));
      }
    } catch (e) {
      toast(e.message, "error", 5000);
    } finally {
      this.ifaceScan.disabled = false;
    }
  }

  async pairInterface(device, button) {
    button.disabled = true;
    setText(button, t("sys.iface.pairing"));
    try {
      await request("interface.pair", { address: device.address, name: device.name }, 90000);
      this.ifaceResults.replaceChildren();
      toggle(this.ifaceResults, "hidden", true);
    } catch (e) {
      toast(e.message, "error", 6000);
      button.disabled = false;
      setText(button, t("sys.iface.pair"));
    }
  }

  async setSource() {
    try {
      await run("bots.source", { source: this.sourceSel.value });
    } catch {
      /* toast already shown */
    }
  }

  async setInterface(port) {
    try {
      await run("interface.set", { port });
      this.ifaceResults.replaceChildren();
      toggle(this.ifaceResults, "hidden", true);
    } catch {
      /* toast already shown */
    }
  }

  updateLink(state) {
    const online = store.online && state;
    const link = state?.link || {};
    let info;
    if (!online) info = { dot: "bad", label: t("topbar.server_down") };
    else info = LINK[link.state] || { dot: "", label: link.state || "—" };
    const cls = `dot ${info.dot}`.trim();
    if (this.dot.className !== cls) this.dot.className = cls;
    setText(this.stateText, info.label);
    setText(this.c.transport.value, TRANSPORT[link.transport] || link.transport || "—");
    setText(this.c.device.value, link.device || "—");
    setText(this.c.version.value, link.version ? `v${link.version}` : "—");

    // bots: the stock CU takes them (C command), or the bot firmware module (B)
    const bots = link.bots_supported;
    const botsCls = bots === true ? "chip go" : bots === false ? "chip caution" : "chip";
    if (this.botsChip.className !== botsCls) this.botsChip.className = botsCls;
    const ready = { C: t("sys.bots_ready_stock"), B: t("sys.bots_ready_module"), I: t("sys.bots_ready_iface") }[link.bot_transport] || t("sys.bots_detected");
    // forced to the controller interface with none set: the interface is missing, not the CU's ability
    const noIface = link.bot_source === "interface" && !link.interface_device;
    setText(this.botsChip, bots === true ? ready : noIface ? t("sys.bots_no_iface")
      : bots === false ? t("sys.bots_stock") : t("sys.bots_unknown"));

    const rtt = link.rtt_ms;
    setText(this.c.rtt.value, rtt != null ? `${Math.round(rtt)} ms` : "—");
    const rx = link.rx_per_s;
    const tx = link.tx_per_s;
    setText(this.c.rate.value, rx != null ? t("sys.kv.rate_value", { rx: Math.round(rx), tx: Math.round(tx ?? 0) }) : "—");
    setText(this.c.queue.value, link.queue != null ? String(link.queue) : "—");
    setText(this.c.error.value, link.error || t("sys.kv.error_none"));
    toggle(this.c.error.value, "faint", !link.error);
    toggle(this.c.error.value, "bad-text", !!link.error);

    const sim = link.transport === "sim";
    const advanced = state?.mode === "advanced";
    toggle(this.simBox, "hidden", !sim || !advanced); // watchdog test of the bots
    // bots source, controller interface: with the Bots extension on, and also whenever the CU cannot
    // take bots itself (hardware 8): the interface is then the way to get them
    // the box: with bots on, on a CU that cannot take bots alone, or once one is set. The source: with bots
    // on, with a box set, or while it is not on Automatic (so a forced choice can always be undone)
    const forced = !!link.bot_source && link.bot_source !== "auto";
    toggle(this.ifacePanel, "hidden", !(advanced || link.bots_supported === false || !!link.interface_device || forced));
    toggle(this.botsPanel, "hidden", !(advanced || !!link.interface_device || forced));
    if (state) this.chooser.update(state);
    if (link.bot_source) this.sourceSel.value = link.bot_source;
    setText(this.sourceNow, ({ C: "CU", E: "CU (Bluetooth)", B: "CU (bot module)", I: t("sys.source.interface") }[link.bot_transport] || t("sys.source.none")));
    this.updateInterface(link);
    this.drop.disabled = !online || link.state !== "connected";
  }

  // ------------------------------------------------------------ eight cars (a CU from 8402 on: firmware/hw8/docs/eight-cars.md)

  buildEight() {
    this.eightSwitch = Toggle(false, (on) => this.setEight(on), t("eight.switch"));
    this.eightBusy = h("p.note", { text: t("eight.busy") });
    this.eightHands = h("p.note");
    this.eightFuel = h("p.warn-line", { text: t("eight.fuel") });
    // the number of a car of ours. One that has a number does not listen: it has to be told to forget it first
    const numbers = [5, 6, 7, 8].map((n) => ({ value: n, label: String(n) }));
    this.wasPick = Choice([{ value: "", label: t("eight.was_none") }, ...numbers], { label: t("eight.was"), onChange: () => this.paintNumber() });
    this.numberPick = Choice(numbers, { label: t("eight.number"), onChange: () => this.paintNumber() });
    this.numberBtn = h("button.btn.primary", { type: "button", onclick: () => this.giveNumber() });
    this.numberSent = h("p.note", { role: "status", "aria-live": "polite" });
    this.fulls = numbers.map(({ value: n }) => Stepper({ label: t("eight.full_aria", { n }), value: 15, min: 1, max: 15,
      onChange: (throttle) => run("car.full_trigger", { slot: n - 1, throttle }).catch(() => {}) }));
    this.fullBox = h("div", {},
      h("div.eyebrow.sys-sub", { text: t("eight.full") }),
      h("p.note.sys-lead", { text: t("eight.full_text") }),
      h("div.eight-full", {}, this.fulls.map((st, i) => h("div.control", {}, h("span.cx-how-label.num", { text: numbers[i].label }), st.el))));
    this.eightOn = h("div.eight", {},
      h("p.warn-line", { text: t("eight.warn") }), this.eightFuel, this.eightHands,
      h("div.eyebrow.sys-sub", { text: t("eight.give") }),
      h("p.note.sys-lead", { text: t("eight.give_text") }),
      h("div.cx-how", {}, h("span.cx-how-label", { text: t("eight.was") }), this.wasPick.el),
      h("div.cx-how", {}, h("span.cx-how-label", { text: t("eight.number") }), this.numberPick.el),
      this.numberBtn, this.numberSent, this.fullBox);
    this.eightPanel = panel(t("eight.title"), [
      h("div.switch-row", {}, this.eightSwitch.el,
        h("span.switch-text", { onclick: () => this.eightSwitch.input.click() },
          h("span", { text: t("eight.switch") }), h("span.dim", { text: t("eight.text") }))),
      this.eightBusy, this.eightOn]);
  }

  updateEight(state) {
    const on = state.link?.eight;
    toggle(this.eightPanel, "hidden", on == null);
    if (on == null) return;
    this.eightFree = store.online && state.link.state === "connected" && IDLE_STATES.has(state.session?.state) && !this.eightWait;
    if (!this.eightWait) this.eightSwitch.input.checked = on;
    this.eightSwitch.input.disabled = !this.eightFree;
    toggle(this.eightBusy, "hidden", IDLE_STATES.has(state.session?.state));
    toggle(this.eightOn, "hidden", !on);
    toggle(this.eightFuel, "hidden", !state.cu?.fuel_mode || !!state.cu?.pit_lane);
    const bots = state.mode === "advanced";
    setText(this.eightHands, t(bots ? "eight.hands" : "eight.hands_bots"));
    toggle(this.fullBox, "hidden", !bots);
    this.fulls.forEach((st, i) => {
      const v = state.bots?.[4 + i]?.full_trigger;
      if (v && !st.el.contains(document.activeElement) && st.value !== v) st.set(v); // not under the user's finger
    });
    this.paintNumber();
  }

  async setEight(on) {
    if (on && !(await confirmModal({ title: t("eight.confirm"), text: t("eight.warn"), confirmLabel: t("eight.confirm_ok") }))) {
      this.eightSwitch.input.checked = false;
      return;
    }
    this.eightWait = true;
    await run("cu.eight", { on }, t(on ? "eight.on" : "eight.off")).catch(() => {});
    this.eightWait = false;
  }

  paintNumber() {
    const n = this.numberPick.value, same = n === this.wasPick.value;
    setText(this.numberBtn, t(same ? "eight.same" : "eight.give_btn", { n }));
    this.numberBtn.disabled = same || !this.eightFree;
  }

  async giveNumber() {
    const n = Number(this.numberPick.value), was = Number(this.wasPick.value) || null;
    setText(this.numberSent, "");
    try {
      await run("car.number", { number: n, was });
      setText(this.numberSent, t("eight.sent", { n }));
    } catch { /* toast already shown */ }
  }

  // ------------------------------------------------------------ CU buttons

  buildButtons() {
    this.cuButtons = [];
    const make = (b) => {
      const el = h("button.btn", { type: "button", onclick: () => run("cu.press", { button: b.id }).catch(() => {}) }, b.label);
      this.cuButtons.push(el);
      return el;
    };
    this.buttonsPanel = panel(t("sys.cu_buttons"), [
      h("div.cu-pad", {},
        h("div.cu-row.two", {}, ...CU_BUTTONS.race.map(make)),
        h("div.cu-row.four", {}, ...CU_BUTTONS.menu.map(make))),
      h("p.note", { text: t("sys.buttons_note") }),
    ]);
  }

  // ------------------------------------------------------------ garage

  buildGarage() {
    this.garageRows = [];
    const memory = readJson(GARAGE_KEY, {});
    const rows = h("div.g-rows");
    for (let slot = 0; slot < 6; slot++) {
      const row = new GarageRow(slot, memory[slot] || {}, (r) => this.program(r));
      this.garageRows.push(row);
      rows.append(row.el);
    }
    this.garagePanel = panel(t("sys.garage"), h("div.garage", {},
      h("div.g-head", { "aria-hidden": "true" },
        h("span", { text: t("garage.car") }), ...GARAGE_FIELDS.map((f) => h("span", { text: f.label })), h("span")),
      rows,
      h("p.warn-line", { text: t("garage.warn") }),
      h("p.note", { text: t("garage.note") })));
  }

  async program(row) {
    const payload = row.payload();
    if (!Object.keys(payload).length) return;
    row.button.disabled = true;
    try {
      await run("car.program", { slot: row.slot, ...payload }, t("garage.programmed", { n: row.slot + 1 }));
      row.saved();
      const memory = readJson(GARAGE_KEY, {});
      memory[row.slot] = row.values();
      writeJson(GARAGE_KEY, memory);
    } catch { /* toast already shown */ }
    this.sig = null;
    if (store.state) this.update(store.state);
  }

  // ------------------------------------------------------------ console

  buildConsole() {
    this.log = h("div.console-log", { role: "log", "aria-label": t("console.frames"), tabindex: 0, "data-empty": t("console.empty") });
    this.input = h("input.input.mono", {
      type: "text", autocomplete: "off", autocapitalize: "off", spellcheck: "false",
      placeholder: t("console.placeholder"), "aria-label": t("console.input_aria"),
    });
    this.input.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowUp" || ev.key === "ArrowDown") {
        if (!this.history.length) return;
        ev.preventDefault();
        this.historyAt = ev.key === "ArrowUp"
          ? Math.min(this.history.length - 1, this.historyAt + 1)
          : Math.max(-1, this.historyAt - 1);
        this.input.value = this.historyAt < 0 ? "" : this.history[this.history.length - 1 - this.historyAt];
      }
    });
    this.sendBtn = h("button.btn", { type: "submit" }, t("console.send"));
    const form = h("form.console-form", { onsubmit: (ev) => { ev.preventDefault(); this.send(); } }, this.input, this.sendBtn);
    this.traceToggle = Toggle(false, (on) => this.setTrace(on), t("console.trace"));
    const trace = h("div.switch-row", {}, this.traceToggle.el,
      h("span.switch-text", { onclick: () => this.traceToggle.input.click() },
        h("span", { text: t("console.trace") }),
        h("span.dim", { text: t("console.trace_desc") })));
    const clear = h("button.btn.ghost.sm", { type: "button", onclick: () => this.log.replaceChildren() }, t("console.clear"));
    this.consolePanel = advBlock(t("sys.console"), [
      form,
      h("div.console-tools", {}, trace, clear),
      this.log,
      h("p.note", { text: t("console.refused_note") }),
    ]);
  }

  line(dir, text, kind = "") {
    const stick = this.log.scrollHeight - this.log.scrollTop - this.log.clientHeight < 28;
    this.log.append(h(`div.cl${kind ? "." + kind : ""}`, {},
      h("span.t", { text: clock8() }), h("span.d", { text: dir }),
      h("span.x", { text: kind === "err" || kind === "note" ? text : printable(text) })));
    while (this.log.childElementCount > CONSOLE_MAX) this.log.firstChild.remove();
    if (stick) this.log.scrollTop = this.log.scrollHeight;
  }

  async send() {
    const frame = this.input.value.trim();
    if (!frame) return;
    if (this.history[this.history.length - 1] !== frame) this.history.push(frame);
    this.historyAt = -1;
    this.line("→", frame, "out");
    this.input.value = "";
    if (REFUSED.test(frame)) {
      this.line("!", t("console.refused"), "err");
      return;
    }
    this.sendBtn.disabled = true;
    try {
      const reply = await request("console.send", { frame });
      this.line("←", reply == null || reply === "" ? t("console.no_reply") : String(reply), "in");
    } catch (e) {
      this.line("!", e.message, "err");
    }
    this.sendBtn.disabled = false;
    this.input.focus();
  }

  async setTrace(on) {
    try {
      await request("subscribe", { raw: on });
      this.tracing = on;
      if (on) this.line("·", t("console.trace_on"), "note");
    } catch (e) {
      toast(e.message, "error", 4500);
      this.traceToggle.input.checked = this.tracing;
    }
  }

  onRaw(msg) {
    if (!this.tracing) return;
    this.line(msg.dir === "rx" ? "rx" : "tx", msg.data, msg.dir === "rx" ? "rx" : "tx");
  }

  // ------------------------------------------------------------ update (update.py)

  buildUpdate() {
    this.updateText = h("p.dim", { text: t("sys.update_checking") });
    this.updateSince = Date.now();  // no answer for UPDATE_WAIT_MS: say so instead of "looking…" forever
    this.updateBtn = h("button.btn.primary.hidden", { type: "button", onclick: () => this.applyUpdate() }, t("sys.update_apply"));
    this.checkBtn = h("button.btn.sm", { type: "button", onclick: () => this.checkUpdate() }, t("sys.update_check"));
    this.updatePanel = panel(t("sys.update"), [this.updateText, this.updateBtn], this.checkBtn);
  }

  // the server checks at launch and every 6 h (state.update); the button checks now. A RaceLab that never answers
  // (an older engine still running behind newer pages, a check stuck on the network) is said after UPDATE_WAIT_MS.
  updateUpdate(info) {
    if (this.updating) return;
    const short = (sha) => (sha ? sha.slice(0, 7) : "?");
    const waited = Date.now() - this.updateSince > UPDATE_WAIT_MS;
    setText(this.updateText, !info ? (waited ? t("sys.update_cant_check", { error: t("sys.update_no_answer") }) : t("sys.update_checking"))
      : info.error ? t("sys.update_cant_check", { error: info.error })
      : t(info.available ? "sys.update_available" : "sys.update_latest", { current: short(info.current), latest: short(info.latest) }));
    toggle(this.updateBtn, "hidden", !info?.available);
  }

  async checkUpdate() {
    try {
      this.updateUpdate(await request("update.check", {}, 30000));
    } catch (e) {
      setText(this.updateText, t("sys.update_error", { error: e.message }));
    }
  }

  async applyUpdate() {
    if (!(await confirmModal({ title: t("sys.update_apply"), text: t("sys.update_confirm") }))) return;
    this.updating = true;
    this.updateBtn.disabled = true;
    setText(this.updateText, t("sys.update_running"));
    try {
      await request("update.apply", {}, 900000);
    } catch (e) {
      this.updating = false;
      this.updateBtn.disabled = false;
      setText(this.updateText, t("sys.update_error", { error: e.message }));
      return;
    }
    setText(this.updateText, t("sys.update_restarting"));
    // reload once the server has gone down and come back: the new version's page
    let down = false;
    const timer = setInterval(async () => {
      try {
        await fetch("/api/state", { cache: "no-store" });
        if (down) { clearInterval(timer); location.reload(); }
      } catch { down = true; }
    }, 1000);
  }

  // ------------------------------------------------------------ full debug log (debuglog.py)

  buildDebug() {
    this.debugInfo = h("p.dim.small.mono", { role: "status" });
    this.debugCopy = h("button.btn.sm", { type: "button", text: t("debug.copy_path"), hidden: true,
      onclick: () => copyText(this.debugPath || "", this.debugCopy) });
    this.debugToggle = Toggle(false, async (on) => {
      try {
        this.paintDebug(await run("debug.set", { on }, on ? t("debug.on_toast") : t("debug.off_toast")));
      } catch {
        this.debugToggle.input.checked = !on;
      }
    }, t("debug.toggle"));
    const load = () => request("debug.status").then((st) => this.paintDebug(st)).catch(() => {});
    if (store.online) load();
    else { const off = onEvent("hello", () => { off(); load(); }); this.off.push(off); }
    return advBlock(t("debug.panel"), h("div.debug-log", {},
      h("label.debug-row", {}, this.debugToggle.el, h("span", { text: t("debug.toggle") })),
      h("p.note", { text: t("debug.note") }),
      this.debugInfo, this.debugCopy));
  }

  paintDebug(st) {
    this.debugToggle.input.checked = !!st.on;
    this.debugPath = st.path || st.folder;
    const size = st.bytes ? ` · ${(st.bytes / 1048576).toFixed(1)} MB` : "";
    setText(this.debugInfo, st.on ? t("debug.writing", { path: st.path, size }) : t("debug.folder", { path: st.folder }));
    this.debugCopy.hidden = !this.debugPath;
  }

  // ------------------------------------------------------------ log

  buildLog() {
    this.feed = h("ul.feed.log");
    // collapsed: a plain timestamped list is noise until something needs explaining
    this.logPanel = h("details.panel.sys-panel.sys-log", {},
      h("summary.panel-head", {}, h("h2", { text: t("sys.log") }), h("span.faint", { text: t("sys.log.hint") })),
      h("div.panel-body", {}, this.feed));
    this.renderLog();
  }

  renderLog() {
    const entries = (store.log || []).slice(-LOG_MAX).reverse();
    this.feed.replaceChildren(...entries.map((e) => this.logItem(e)));
    if (!entries.length) this.feed.append(h("li.faint", {}, h("span.t"), h("span", { text: t("log.empty") })));
  }

  logItem(entry) {
    const cls = { warn: "warn", error: "bad" }[entry.level] || "";
    return h("li", { title: new Date(entry.t * 1000).toLocaleString(locale) },
      h("span.t", { text: wallTime(entry.t) }), h(`span${cls ? "." + cls : ""}`, { text: logText(entry) }));
  }

  addLog(entry) {
    if (!entry) return;
    if (this.feed.firstChild?.classList.contains("faint")) this.feed.replaceChildren();
    this.feed.prepend(this.logItem(entry));
    while (this.feed.childElementCount > LOG_MAX) this.feed.lastChild.remove();
  }

  // ------------------------------------------------------------ meta and state

  applyMeta() {
    const meta = store.meta;
    if (!meta) return;
    this.metaRef = meta;
    setText(this.footVersion, `RaceLab ${meta.version ? "v" + meta.version : ""}`.trim());
    setText(this.footConfig, meta.config_file || t("foot.config_none"));
    setText(this.footData, meta.data_dir || "—");
    // race brain (bots extension): one quiet line, with the install command only when it is missing
    if (meta.extensions?.bots === false) {
      this.footBots.replaceChildren(t("foot.bots_missing"), h("code.mono", { text: 'pip install -e "addons/bots[mpc]"' }));
    } else this.footBots.replaceChildren(t("foot.bots_ok"));

    this.garageRows.forEach((row, slot) => {
      const d = meta.drivers?.find((x) => x.slot === slot);
      row.setDriver(d?.name || t("driver.n", { n: slot + 1 }), d?.color || "#888888");
    });
  }

  async quit() {
    const ok = await confirmModal({
      title: t("foot.quit_confirm.title"),
      text: t("foot.quit_confirm.text"),
      confirmLabel: t("foot.quit_confirm.ok"), danger: true,
    });
    if (!ok) return;
    try {
      await run("app.quit");
      window.racelabQuit?.();
    } catch { /* toast already shown */ }
  }

  // Footer: version, config, data folder, language selector and Quit. Built once (the
  // selector must work even while the server is unreachable); applyMeta() fills the texts.
  buildFoot() {
    this.footVersion = h("span");
    this.footConfig = h("span.mono", { text: "—" });
    this.footData = h("span.mono", { text: "—" });
    this.footBots = h("span");
    this.langSwitch = Segmented(LANGUAGES, lang, (next) => setLang(next));
    this.langSwitch.el.classList.add("lang-switch");
    this.langSwitch.el.setAttribute("aria-label", t("lang.label"));
    this.foot = h("footer.sys-foot", {},
      this.footVersion,
      h("span", {}, t("foot.config"), this.footConfig),
      h("span", {}, t("foot.data"), this.footData),
      this.footBots,
      h("div.foot-actions", {}, this.langSwitch.el,
        h("button.btn.danger.sm.quit-btn", { type: "button", onclick: () => this.quit() }, t("foot.quit"))));
  }

  update(state) {
    this.state = state;
    if (this.metaRef !== store.meta) this.applyMeta();
    this.updateLink(state);
    this.updateEight(state);
    this.fwPanel.update(state);
    this.slot.update(state);
    toggle(this.radioPanel, "hidden", !state.radio?.hub && !state.radio?.devices?.length);
    if (!this.radioPanel.classList.contains("hidden")) this.radio.update(state);
    this.updateUpdate(state.update);

    const sess = state.session || {};
    const busy = !IDLE_STATES.has(sess.state);
    const connected = store.online && state.link?.state === "connected";
    const sig = `${busy}|${connected}`;
    if (sig === this.sig) return;
    this.sig = sig;

    this.cuButtons.forEach((b) => { b.disabled = !connected; });
    this.garageRows.forEach((row) => row.setEnabled(connected && !busy));
    this.garagePanel.classList.toggle("locked", busy);

    this.sendBtn.disabled = !connected;
  }
}

// ============================================================ garage row

class GarageRow {
  constructor(slot, memory, onProgram) {
    this.slot = slot;
    this.dirty = new Set();
    this.enabled = false;
    this.carno = h("span.carno", { text: slot + 1 });
    this.name = h("span.name", { text: t("driver.n", { n: slot + 1 }) });
    this.steppers = {};
    const cells = GARAGE_FIELDS.map((f) => {
      const st = Stepper({
        value: memory[f.key] ?? f.def, min: 0, max: 15,
        onChange: () => { this.dirty.add(f.key); this.sync(); },
      });
      const input = st.el.querySelector("input");
      input.setAttribute("aria-label", t("garage.aria_cell", { label: f.label, n: slot + 1 }));
      const [minus, plus] = st.el.querySelectorAll("button");
      minus.setAttribute("aria-label", t("garage.aria_minus", { label: f.label }));
      plus.setAttribute("aria-label", t("garage.aria_plus", { label: f.label }));
      this.steppers[f.key] = st;
      return h("div.g-cell", {}, h("span.g-label", { text: f.label }), st.el);
    });
    this.button = h("button.btn.sm", { type: "button", onclick: () => onProgram(this) }, t("garage.program"));
    this.el = h("div.g-row", {}, h("div.driver", {}, this.carno, this.name), ...cells, this.button);
    this.sync();
  }

  setDriver(name, color) {
    setText(this.name, name);
    this.el.style.setProperty("--car", color);
    this.carno.style.color = inkOn(color);
  }

  setEnabled(on) {
    this.enabled = on;
    this.sync();
  }

  values() {
    return Object.fromEntries(GARAGE_FIELDS.map((f) => [f.key, this.steppers[f.key].value]));
  }

  // only the values that were touched are sent to the car
  payload() {
    const all = this.values();
    return Object.fromEntries([...this.dirty].map((k) => [k, all[k]]));
  }

  saved() {
    this.dirty.clear();
    this.sync();
  }

  sync() {
    this.button.disabled = !this.enabled || this.dirty.size === 0;
    this.button.title = !this.enabled
      ? t("garage.unavailable")
      : this.dirty.size ? t("garage.program_changed") : t("garage.change_first");
  }
}
