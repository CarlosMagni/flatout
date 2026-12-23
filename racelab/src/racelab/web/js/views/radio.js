// The ESP32 radio network (racelab/radio/, ops radio.* in docs/api.md): the hub on USB and the devices it hears.
// One RadioPanel, shown in the drawer the top-bar chip opens and in System under the CU link. State is never told
// by colour alone: every dot and every signal bar has its words next to it.
import { h, inkOn, setText, toggle } from "../dom.js";
import { locale, t } from "../i18n.js";
import { authHeaders, driverOf, request, store } from "../store.js";
import { openDrawer, run, toast } from "../ui/components.js";

const ACTIVE = new Set(["queued", "send", "restart", "verify"]);
const STEPS = ["send", "restart", "verify"];
const TX_CHOICES = [5, 8.5, 11, 13, 15, 17, 19.5, 21]; // dBm (2..21 accepted by the nodes)
const RECENT_S = 120; // a finished update's message stays this long
const MONTHS = "JanFebMarAprMayJunJulAugSepOctNovDec";
let uid = 0;

// "Dec-16-2026_19:15:00" (a node's `built=`, the same in its images) -> Date
export function builtDate(built) {
  const m = /^([A-Z][a-z]{2})-+(\d+)-(\d{4})_(\d\d):(\d\d):(\d\d)$/.exec(built || "");
  if (!m || MONTHS.indexOf(m[1]) < 0) return null;
  return new Date(+m[3], MONTHS.indexOf(m[1]) / 3, +m[2], +m[4], +m[5], +m[6]);
}
export function versionText(built) {
  const d = builtDate(built);
  return d ? d.toLocaleString(locale, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : built || "?";
}
const dbm = (v) => `${Number(v).toLocaleString(locale, { maximumFractionDigits: 2 })} dBm`;

export function seenText(s) {
  if (s < 60) return t("radio.seen_s", { n: Math.round(s) });
  if (s < 3600) return t("radio.seen_min", { n: Math.round(s / 60) });
  return t("radio.seen_h", { n: Math.round(s / 3600) });
}

export function radioSummary(radio) {
  const devs = radio?.devices || [];
  return { online: devs.filter((d) => d.online).length, total: devs.length, updates: devs.filter((d) => d.update).length };
}

const isCu = (d) => d.node === 0 || d.role === "cu-node";
const noun = (d) => t(isCu(d) ? "radio.noun.cu" : d.role === "imu-node" ? "radio.noun.car" : "radio.noun.device");

export function deviceName(d) {
  if (isCu(d)) return t("radio.cu");
  if (d.role === "imu-node" && d.slot == null) return t("radio.new");
  if (d.slot == null) return t("radio.device", { n: d.node });
  const { car, name } = driverOf(d.slot) || {};
  if (car) return name ? `${car} · ${name}` : car;
  return name ? t("radio.car_driver", { n: d.node, name }) : t("radio.car", { n: d.node });
}

// the last update of a device (by MAC: it keeps it across a renumbering), if it runs or ended a moment ago
function jobOf(radio, mac) {
  const job = (radio.updates || []).find((u) => u.mac === mac);
  if (!job) return null;
  return ACTIVE.has(job.stage) || (job.finished && Date.now() / 1000 - job.finished < RECENT_S) ? job : null;
}

// one device, by its MAC: the row stays the same when its number changes
class DeviceRow {
  constructor(panel, mac) {
    this.panel = panel;
    this.mac = mac;
    this.d = null; // its last state (its number: this.d.node)
    const detailId = `radio-dev-${++uid}`;
    this.avatar = h("span.radio-avatar", { "aria-hidden": "true" });
    this.name = h("span.radio-name");
    this.dot = h("span.dot");
    this.stateText = h("span");
    this.bars = h("span.radio-bars", { "aria-hidden": "true" }, h("i"), h("i"), h("i"));
    this.sigText = h("span");
    this.updText = h("span.radio-upd");
    this.toggleBtn = h("button.radio-row", { type: "button", "aria-expanded": "false", "aria-controls": detailId,
      onclick: () => this.setOpen(!this.open) },
    this.avatar,
    h("span.radio-who", {}, this.name, h("span.radio-state", {}, this.dot, this.stateText)),
    h("span.radio-right", {}, h("span.radio-sig", {}, this.bars, this.sigText), this.updText));

    // details: what it is, its settings, its update
    const kv = (label) => {
      const value = h("dd");
      const row = [h("dt", { text: label }), value];
      return { row, value };
    };
    this.kEsp = kv(t("radio.kv.esp32"));
    this.kVersion = kv(t("radio.kv.version"));
    this.kTx = kv(t("radio.kv.tx"));
    this.kLoss = kv(t("radio.kv.loss"));
    // a setting kept in the node: its value and "change", which opens a choice and "Apply"
    const editable = (dd, label, args) => {
      const now = h("span");
      const sel = h("select.input.radio-select", { "aria-label": label });
      const ok = h("button.btn.radio-btn", { type: "button", onclick: async () => { if (await this.apply(args(sel.value))) close(); } }, t("radio.apply"));
      const edit = h("span.radio-edit.hidden", {}, sel, ok);
      const change = h("button.radio-link", { type: "button", "aria-label": `${t("radio.change")} : ${label}`,
        onclick: () => { toggle(edit, "hidden", false); toggle(change, "hidden", true); sel.focus(); } }, t("radio.change"));
      const close = () => { toggle(edit, "hidden", true); toggle(change, "hidden", false); };
      dd.append(now, change, edit);
      return { now, sel, ok, change, edit, open: () => { toggle(edit, "hidden", false); toggle(change, "hidden", true); } };
    };
    this.idEdit = editable(this.kEsp.value, t("radio.kv.number"), (v) => ({ number: Number(v) })); // not `id`: the request's own
    this.txEdit = editable(this.kTx.value, t("radio.kv.tx"), (v) => ({ tx_power: Number(v) }));
    this.kv = h("dl.radio-kv", {}, this.kEsp.row, this.kVersion.row, this.kTx.row, this.kLoss.row);

    this.steps = STEPS.map((k) => h("span", { text: t(`radio.step.${k}`) }));
    this.fill = h("i");
    this.say = h("p.radio-say", { role: "status", "aria-atomic": "true" });
    this.progress = h("div.radio-progress.hidden", {},
      h("div.radio-steps", { "aria-hidden": "true" }, this.steps),
      h("div.radio-bar", { "aria-hidden": "true" }, this.fill), this.say);
    this.go = h("button.btn.primary.radio-btn", { type: "button", onclick: () => this.update() });
    this.safe = h("p.radio-safe");
    this.detail = h("div.radio-detail", { id: detailId, hidden: true }, this.kv,
      h("p.radio-ota", { text: t("radio.ota_note") }), this.progress, this.go, this.safe);
    this.el = h("div.radio-dev", {}, this.toggleBtn, this.detail);
    this.setOpen(panel.open.has(mac));
  }

  setOpen(open) {
    this.open = open;
    this.detail.hidden = !open;
    toggle(this.el, "open", open);
    this.toggleBtn.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) this.panel.open.add(this.mac);
    else this.panel.open.delete(this.mac);
  }

  async apply(args) {
    try {
      await request("radio.set", { node: this.d.node, ...args }, 15000); // a renumbering waits for the hub (~2 s)
      if (args.number != null) {
        toast(t("radio.renumbered", { n: args.number }));
      } else toast(t("radio.tx_set", { dbm: dbm(args.tx_power) }));
      return true;
    } catch (e) {
      toast(e.message, "error", 5000);
      return false;
    }
  }

  async update() {
    try { await run("radio.update", { node: this.d.node }); } catch { /* shown by run() */ }
  }

  render(d, radio) {
    this.d = d;
    const job = jobOf(radio, d.mac);
    const active = !!job && ACTIVE.has(job.stage);
    const failed = job?.stage === "failed";

    // who
    setText(this.name, deviceName(d));
    const car = d.slot != null ? driverOf(d.slot) : null;
    const color = isCu(d) ? "#ecebe6" : d.slot == null ? "#e5383b" : car?.color || "#8a8d95";
    setText(this.avatar, isCu(d) ? "CU" : d.slot == null ? "?" : String(d.slot + 1)); // its driver's number (the node's own: below)
    this.avatar.style.background = color;
    this.avatar.style.color = inkOn(color);

    // online state, in words
    const unnumbered = d.role === "imu-node" && d.slot == null;
    this.dot.className = `dot${!d.online ? "" : unnumbered ? " warn" : " ok"}`;
    setText(this.stateText, !d.online ? seenText(d.seen_s)
      : unnumbered ? t("radio.no_number")
        : d.imu_hz > 0 ? t("radio.online_imu", { hz: d.imu_hz }) : t("radio.online"));

    // signal: bars + a word, from the losses of its IMU stream (the hub has no RSSI)
    const level = { good: 3, fair: 2, poor: 1 }[d.signal] || 0;
    this.bars.className = `radio-bars b${level}`;
    toggle(this.bars, "hidden", !d.online || !level);
    setText(this.sigText, !d.online ? t("radio.offline") : level ? t(`radio.signal.${d.signal}`) : "");
    toggle(this.sigText, "faint", !d.online);

    // up to date?
    const upd = active ? t("radio.updating") : failed ? t("radio.update_failed") : unnumbered ? t("radio.give_number")
      : d.update ? t("radio.update_available") : d.elf ? t("radio.up_to_date") : "";
    setText(this.updText, upd);
    toggle(this.updText, "go", !active && !failed && !unnumbered && !!d.update);
    toggle(this.updText, "bad", failed);

    if (!this.open) return;
    const busy = active || !d.online || !radio.hub;
    setText(this.idEdit.now, isCu(d) ? t("radio.esp32_cu") : t("radio.esp32", { n: d.node, mac: d.mac }));
    // the car number: cars only; another device's number is not offered (the hub would mix the two up)
    toggle(this.idEdit.change, "hidden", d.role !== "imu-node" || busy || !this.idEdit.edit.classList.contains("hidden"));
    if (unnumbered && !busy && this.idEdit.sel.dataset.sig === undefined) this.idEdit.open(); // "give it a number"
    const taken = new Set((radio.devices || []).filter((o) => o.mac !== d.mac).map((o) => o.node));
    const idSig = `${d.node}:${[...taken].join(",")}`;
    if (this.idEdit.sel.dataset.sig !== idSig) {
      this.idEdit.sel.dataset.sig = idSig;
      this.idEdit.sel.replaceChildren(...[1, 2, 3, 4, 5, 6, 7, 8].filter((n) => !taken.has(n)).map((n) =>
        h("option", { value: n, text: n === d.node ? t("radio.number_now", { n }) : n <= 6 ? t("radio.car", { n }) : t("radio.number_other", { n }) })));
      this.idEdit.sel.value = String(unnumbered ? [1, 2, 3, 4, 5, 6].find((n) => !taken.has(n)) ?? d.node : d.node);
    }
    // the same stamp on two builds (the library was not recompiled): the build ids tell them apart
    const same = d.update && d.update.built === d.built;
    const ver = (built, elf) => versionText(built) + (same && elf ? ` (${elf.slice(0, 6)})` : "");
    setText(this.kVersion.value, ver(d.built, d.elf) + (d.update ? ` → ${ver(d.update.built, d.update.elf)}` : ""));
    setText(this.txEdit.now, d.tx_power != null ? dbm(d.tx_power) : "?");
    toggle(this.txEdit.change, "hidden", busy || !this.txEdit.edit.classList.contains("hidden"));
    const txs = [...new Set([...TX_CHOICES, ...(d.tx_power != null ? [d.tx_power] : [])])].sort((a, b) => a - b);
    const txSig = txs.join(",");
    if (this.txEdit.sel.dataset.sig !== txSig) {
      this.txEdit.sel.dataset.sig = txSig;
      this.txEdit.sel.replaceChildren(...txs.map((v) => h("option", { value: v, text: dbm(v) })));
      this.txEdit.sel.value = String(d.tx_power ?? 8.5);
    }
    for (const e of [this.idEdit, this.txEdit]) e.sel.disabled = e.ok.disabled = busy;
    const lossKey = { fair: "radio.loss_fair", poor: "radio.loss_poor" }[d.signal] || "radio.loss";
    toggle(this.kLoss.row[0], "hidden", d.loss_pct == null);
    toggle(this.kLoss.row[1], "hidden", d.loss_pct == null);
    if (d.loss_pct != null) setText(this.kLoss.value, t(lossKey, { pct: d.loss_pct.toLocaleString(locale) }));

    // the update: 3 visible steps, a bar, and one status line read out (in 10 % steps, not every chunk)
    toggle(this.progress, "hidden", !job);
    if (job) {
      const at = job.stage === "done" ? STEPS.length : STEPS.indexOf(job.stage);
      this.steps.forEach((el, i) => { el.className = i < at ? "done" : i === at ? "now" : ""; });
      toggle(this.progress, "failed", failed);
      const pct = job.total ? Math.floor((100 * job.done) / job.total) : 0;
      this.fill.style.width = `${job.stage === "send" ? pct : job.stage === "queued" ? 0 : 100}%`;
      const what = noun(d);
      setText(this.say, {
        queued: () => t("radio.say.queued"),
        send: () => t("radio.say.send", { pct: Math.floor(pct / 10) * 10 }),
        restart: () => t("radio.say.restart", { what }),
        verify: () => t("radio.say.verify", { what }),
        done: () => t("radio.say.done", { when: versionText(job.built) }),
        failed: () => t("radio.say.failed", { error: job.error || "?" }),
      }[job.stage]?.() || "");
    }
    toggle(this.go, "hidden", active || !d.online || !(d.update || failed));
    setText(this.go, failed ? t("radio.retry") : t("radio.update_btn"));
    setText(this.safe, t(d.role === "imu-node" ? "radio.safe.car" : "radio.safe.other"));
    toggle(this.safe, "hidden", this.go.classList.contains("hidden") && !active);
  }
}

export class RadioPanel {
  constructor() {
    this.rows = new Map(); // MAC -> DeviceRow
    this.open = new Set(); // MACs whose details are open
    this.order = "";
    this.hubDot = h("span.dot");
    this.hubText = h("span");
    this.list = h("div.radio-list");
    this.empty = h("p.note.radio-empty", { text: t("radio.none") });
    this.note = h("p.note");
    this.allBtn = h("button.btn.radio-btn", { type: "button", onclick: () => this.updateAll() }, t("radio.update_all"));
    this.file = h("input", { type: "file", accept: ".bin", class: "hidden" });
    this.file.addEventListener("change", () => this.upload());
    this.imagesText = h("span.dim");
    this.importBtn = h("button.btn.ghost.radio-btn", { type: "button", onclick: () => this.file.click() }, t("radio.import"));
    this.buildBtn = h("button.btn.ghost.radio-btn", { type: "button", onclick: () => run("radio.build").catch(() => {}) }, t("radio.build"));
    this.buildSay = h("p.note", { role: "status" });
    this.buildLog = h("pre.radio-log");
    this.buildFail = h("details.radio-buildlog.hidden", {}, h("summary", { text: t("radio.build_failed") }), this.buildLog);
    this.el = h("div.radio", {},
      h("div.radio-hub", {}, this.hubDot, this.hubText),
      this.list, this.empty,
      h("div.radio-foot", {}, this.note, this.allBtn),
      h("div.radio-images", {}, this.imagesText, h("span.radio-image-btns", {}, this.importBtn, this.buildBtn), this.file),
      this.buildSay, this.buildFail);
  }

  update(state) {
    const radio = state?.radio || {};
    const hub = radio.hub;
    this.hubDot.className = `dot${hub ? " ok" : ""}`;
    setText(this.hubText, hub
      ? [t("radio.hub"), hub.channel != null ? t("radio.hub_channel", { n: hub.channel }) : null,
        hub.loss_pct != null ? t("radio.hub_loss", { pct: hub.loss_pct.toLocaleString(locale) }) : null].filter(Boolean).join(" · ")
      : t("radio.no_hub"));

    const devices = [...(radio.devices || [])].sort((a, b) => a.node - b.node || a.mac.localeCompare(b.mac));
    const order = devices.map((d) => d.mac).join(",");
    for (const d of devices) if (!this.rows.has(d.mac)) this.rows.set(d.mac, new DeviceRow(this, d.mac));
    for (const [mac, row] of this.rows) {
      if (!devices.some((d) => d.mac === mac)) { row.el.remove(); this.rows.delete(mac); }
    }
    if (order !== this.order) {
      this.order = order;
      this.list.replaceChildren(...devices.map((d) => this.rows.get(d.mac).el));
    }
    for (const d of devices) this.rows.get(d.mac).render(d, radio);
    toggle(this.empty, "hidden", devices.length > 0 || !hub);

    const { updates, total } = radioSummary(radio);
    setText(this.note, updates === 1 ? t("radio.one_update") : updates ? t("radio.n_updates", { n: updates })
      : total ? t("radio.all_up_to_date") : "");
    toggle(this.allBtn, "hidden", !updates);
    this.allBtn.disabled = !hub;

    const latest = Object.values(radio.latest || {});
    setText(this.imagesText, latest.length
      ? latest.map((i) => t("radio.image_latest", { role: t(`radio.role.${i.role}`), when: versionText(i.built) })).join(" · ")
      : t("radio.images_none"));
    const build = radio.build || {};
    toggle(this.buildBtn, "hidden", !radio.can_build);
    this.buildBtn.disabled = build.state === "building";
    setText(this.buildSay, build.state === "building" ? t("radio.building") : build.state === "done" ? t("radio.built") : "");
    toggle(this.buildFail, "hidden", build.state !== "failed");
    if (build.state === "failed") setText(this.buildLog, build.log || "");
  }

  async updateAll() {
    const radio = store.state?.radio || {};
    for (const d of radio.devices || []) {
      if (!d.update || !d.online || ACTIVE.has(jobOf(radio, d.mac)?.stage)) continue;
      try { await request("radio.update", { node: d.node }); } catch (e) { toast(e.message, "error", 5000); return; }
    }
  }

  async upload() {
    const file = this.file.files?.[0];
    this.file.value = "";
    if (!file) return;
    try {
      const res = await fetch(`/api/radio/upload?name=${encodeURIComponent(file.name)}`, {
        method: "POST", body: await file.arrayBuffer(), headers: authHeaders(),
      });
      const body = await res.json();
      if (!body.ok) throw new Error(body.error || t("radio.import_refused"));
      toast(t("radio.imported", { role: t(`radio.role.${body.result.role}`), when: versionText(body.result.built) }));
    } catch (e) {
      toast(e.message, "error", 5000);
    }
  }
}

// the drawer of the top-bar chip (also opened from the imu add-on's sources, through ui/components.js)
export function openRadioDrawer() {
  if (document.querySelector(".radio-drawer")) return;
  const panel = new RadioPanel();
  panel.update(store.state); // filled first: the focus goes to the first device, not to a button below
  openDrawer(t("radio.title"), panel.el);
  panel.el.closest(".drawer")?.classList.add("radio-drawer");
  const tick = () => {
    if (!panel.el.isConnected) return; // closed
    panel.update(store.state);
    setTimeout(tick, 250); // 4 Hz: enough for a progress bar, cheap for the rest
  };
  tick();
}
