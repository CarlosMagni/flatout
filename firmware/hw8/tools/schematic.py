#!/usr/bin/env python3
"""Interactive pin/routing map of the hw8 board from docs/hw8-netlist.json + docs/hw8-pins.md.

usage: python3 tools/schematic.py  ->  docs/hw8-schematic.html (open it in a browser)
Click a pin of IC1: the chain of nets it reaches (through resistors and diodes) with the
confidence and the evidence of each hop. Colours = confidence of the pin's first net."""
import html
import json
import re
from pathlib import Path

DOCS = Path(__file__).resolve().parent.parent / "docs"
netlist = json.loads((DOCS / "hw8-netlist.json").read_text())
pins_md = (DOCS / "hw8-pins.md").read_text()

# pin -> (name, seen, role) from the "IC1 pins 1 to 48" table
pins = {}
for m in re.finditer(r"^\| (\d+)(?: to \d+)? \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$", pins_md, re.M):
    n = int(m.group(1))
    if 1 <= n <= 48:
        pins[n] = {k: v.strip().replace("**", "") for k, v in zip(("name", "seen", "role"), m.group(2, 3, 4))}
for n in range(4, 8):
    pins.setdefault(n, {"name": ["VBAT", "VREF+", "VDD/VDDA", "VSS/VSSA"][n - 4], "seen": "supply", "role": "supply"})

data = {"pins": pins, "parts": netlist.get("parts", {}), "nets": netlist.get("nets", [])}

PAGE = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Routage CU hw8</title>
<style>
:root{--bg:#f6f7f9;--fg:#1b1f24;--muted:#5b6470;--card:#fff;--line:#d5dae1;--chip:#2b3138;
--c0:#1f9d55;--c1:#1d7fb8;--c2:#d98a00;--c3:#c8372d;--none:#9aa3ad}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#121418;--fg:#e8ebef;--muted:#9aa3ad;--card:#1b1f25;--line:#2e343c;--chip:#0b0d10}}
:root[data-theme=dark]{--bg:#121418;--fg:#e8ebef;--muted:#9aa3ad;--card:#1b1f25;--line:#2e343c;--chip:#0b0d10}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 -apple-system,system-ui,sans-serif}
main{max-width:1200px;margin:0 auto;padding:16px;display:grid;grid-template-columns:minmax(0,560px) minmax(0,1fr);gap:16px}
@media (max-width:900px){main{grid-template-columns:1fr}}
h1{font-size:20px;margin:16px 16px 0}.sub{color:var(--muted);margin:4px 16px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}
svg{width:100%;height:auto;display:block}.pin{cursor:pointer}.pin:hover rect{stroke:var(--fg);stroke-width:2}
.legend{display:flex;flex-wrap:wrap;gap:10px;font-size:13px;color:var(--muted);margin-top:8px}
.sw{display:inline-block;width:12px;height:12px;border-radius:3px;vertical-align:-2px;margin-right:4px}
.hop{border-left:4px solid var(--none);padding:6px 10px;margin:8px 0;background:var(--bg);border-radius:6px}
.hop b{font-family:ui-monospace,Menlo,monospace}.ev{color:var(--muted);font-size:13px}
.k{font-family:ui-monospace,Menlo,monospace}
</style></head><body>
<h1>Routage de la CU hw8 (STM32G031, LQFP48)</h1>
<p class="sub">Lu sur photos et vidéos, rien de mesuré. Clique une patte. Vert = suivi de bout en bout, bleu = suivi + contrainte ST, orange = contrainte seule, rouge = supposé, gris = rien de vu.</p>
<main><div class="card"><svg id="ic" viewBox="0 0 560 560" role="img" aria-label="IC1 pins"></svg>
<div class="legend"><span><i class="sw" style="background:var(--c0)"></i>bout en bout</span><span><i class="sw" style="background:var(--c1)"></i>suivi + contrainte</span><span><i class="sw" style="background:var(--c2)"></i>contrainte seule</span><span><i class="sw" style="background:var(--c3)"></i>supposé</span><span><i class="sw" style="background:var(--none)"></i>rien</span></div></div>
<div class="card" id="detail"><p>Choisis une patte du MCU à gauche.</p></div></main>
<script>
const D = __DATA__;
const CONF = {"traced end to end":"--c0","traced + pin constraint":"--c1","constraint only":"--c2","guess":"--c3"};
const RANK = {"traced end to end":0,"traced + pin constraint":1,"constraint only":2,"guess":3};
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const netsOf = node => D.nets.filter(n => (n.nodes||[]).includes(node));
const twoPin = p => { const t = ((D.parts[p]||{}).type||"").toUpperCase(); return t.startsWith("R") || t.startsWith("D") || t.includes("DIODE"); };
function chain(pin){ // BFS from IC1.pin through two-terminal parts (R, D), stopping at ICs/transistors
  const out = [], seenN = new Set(), seenNode = new Set(); let q = ["IC1."+pin];
  while(q.length){ const node = q.shift(); if(seenNode.has(node)) continue; seenNode.add(node);
    for(const n of netsOf(node)){ if(seenN.has(n.name)) continue; seenN.add(n.name); out.push(n);
      for(const x of n.nodes){ const [p, k] = x.split("."); if(p !== "IC1" && twoPin(p)){ const other = p + "." + (k === "1" ? "2" : "1"); q.push(other); } } } }
  return out; }
function best(pin){ const ns = netsOf("IC1."+pin); if(!ns.length) return null; return ns.map(n=>n.confidence).sort((a,b)=>RANK[a]-RANK[b])[0]; }
const svg = document.getElementById("ic"), NS = "http://www.w3.org/2000/svg";
function el(t, a, txt){ const e = document.createElementNS(NS, t); for(const k in a) e.setAttribute(k, a[k]); if(txt!==undefined) e.textContent = txt; return e; }
svg.append(el("rect",{x:150,y:150,width:260,height:260,rx:10,fill:"var(--chip)"}));
svg.append(el("text",{x:280,y:275,"text-anchor":"middle",fill:"#cfd6de","font-size":18},"IC1 STM32G031"));
svg.append(el("text",{x:280,y:300,"text-anchor":"middle",fill:"#8d97a3","font-size":13},"logo ST à l'endroit"));
svg.append(el("circle",{cx:168,cy:392,r:5,fill:"#8d97a3"}));
const STEP = 20, W = 16, L = 34;
function place(n){ // pins 1-12 bottom L->R, 13-24 right B->T, 25-36 top R->L, 37-48 left T->B
  if(n<=12) return {x:170+(n-1)*STEP, y:410, w:W, h:L, side:"b"};
  if(n<=24) return {x:410, y:390-(n-13)*STEP, w:L, h:W, side:"r"};
  if(n<=36) return {x:390-(n-25)*STEP, y:150-L, w:W, h:L, side:"t"};
  return {x:150-L, y:170+(n-37)*STEP, w:L, h:W, side:"l"}; }
for(let n=1;n<=48;n++){ const p = place(n), c = best(n), g = el("g",{class:"pin",tabindex:0});
  g.append(el("rect",{x:p.x,y:p.y,width:p.w,height:p.h,rx:3,fill:c?`var(${CONF[c]})`:"var(--none)"}));
  const name = (D.pins[n]||{}).name||"", lab = n+" "+name.split("-")[0];
  const t = p.side==="b"?{x:p.x+W/2,y:p.y+L+8,rot:90}:p.side==="t"?{x:p.x+W/2,y:p.y-8,rot:-90}:p.side==="r"?{x:p.x+L+6,y:p.y+12,rot:0}:{x:p.x-6,y:p.y+12,rot:0};
  g.append(el("text",{x:t.x,y:t.y,"font-size":11,fill:"var(--fg)","text-anchor":p.side==="l"?"end":"start",transform:`rotate(${t.rot} ${t.x} ${t.y})`},lab));
  g.addEventListener("click",()=>show(n)); g.addEventListener("keydown",e=>{if(e.key==="Enter")show(n);}); svg.append(g); }
function show(n){ const P = D.pins[n]||{}, ch = chain(n);
  let h = `<h2 style="margin:0 0 4px">Patte ${n} · <span class="k">${esc(P.name||"")}</span></h2><p><b>Rôle :</b> ${esc(P.role||"?")}</p><p class="ev"><b>Vu :</b> ${esc(P.seen||"")}</p>`;
  if(!ch.length) h += "<p>Aucune liaison relevée depuis cette patte.</p>";
  for(const net of ch){ h += `<div class="hop" style="border-color:var(${CONF[net.confidence]||"--none"})"><b>${esc(net.name)}</b> — ${esc(net.nodes.join(" → "))}<br><span class="ev">${esc(net.confidence)}${net.signal?" · "+esc(net.signal):""}${net.vias?" · vias "+esc(net.vias.join(", ")):""}<br>${esc(net.evidence||"")}</span></div>`; }
  document.getElementById("detail").innerHTML = h; }
</script></body></html>"""

out = DOCS / "hw8-schematic.html"
out.write_text(PAGE.replace("__DATA__", json.dumps(data, ensure_ascii=False)))
print(f"{out}: {len(pins)} pins, {len(data['nets'])} nets")
