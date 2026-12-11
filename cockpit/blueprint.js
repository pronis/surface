/* The the composition blueprint as a module: the plate (the robot or the wiring schematic, each part a
   slot), the presets, the inspector with its options, the research panel, Ask an AI.

   No imports and no reach outside `host`: the source is inlined into a shared standalone file
   (share.js), several mounts may live at once, and a mount never touches `document.body`,
   `location` or a global id. Its data is docs/hai-os-blueprint.json (the tables the old page held
   in its script); its styles are blueprint.css, under `.blueprint`.

   mountBlueprint(host, { data, state, enabled, name, onDoc, onAsk, standalone, tools }) -> { state() }
     name        the system's display name, passed in because this source is inlined and imports nothing
     state       a selection string as state() makes it ("play=core:oj,router:policy"), restored on mount
     enabled     the addon ids switched on on this box (the Marketplace's rows); given, it opens on "This box",
                 where an option carrying `addon` shows only while that addon is on; none, on "<name> default"
     onDoc(id)   a link to a library page; none (or standalone), and the title is plain text
     onAsk(md)   Ask an AI; none, and the Markdown is downloaded as a .md file
     tools       elements the host adds to the bar, before full screen (the cockpit's Share) */

let mounts = 0;

const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const cut = (s, n) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);
const PIPS = 8;   // the most pips drawn before "+n"

export function mountBlueprint(host, { data, state = "", enabled = null, name = "", onDoc = null, onAsk = null, standalone = false, tools = [] } = {}) {
  const { slots: SLOTS, p0: P0, here: HERE, docs: DOCS, doc: DOC, presets: PRESETS, tag: TAG, body: BODY,
    shapes: SHAPES, calls: CALLS, order: ORDER, research: RESEARCH, schematic: SCH, addons: ADDONS = {}, checked: CHECKED = "" } = data;
  const arrow = `bp-arr-${++mounts}`;   // a marker id is document-global, so each mount owns one
  const linked = !standalone && typeof onDoc === "function";
  const sel = {};   // slot id -> Set of option ids
  const ON = Array.isArray(enabled) ? new Set(enabled) : null;
  const start = ON ? "This box" : `${name} default`;
  let openId = null, hotId = null, presetName = start;
  let view = "figure";
  try { if (localStorage.getItem("hai-play-view") === "schematic") view = "schematic"; } catch { /* storage blocked: the view lasts for the visit */ }
  const build = { gives: "", gaps: "", posture: "" };   // the last summary, reused by the empty-state panels

  host.classList.add("blueprint");
  host.replaceChildren();
  host.innerHTML = `
    <div class="bp-bar">
      <div class="bp-presets" role="tablist" aria-label="Preset build"></div>
      <div class="bp-tools" role="group" aria-label="View">
        <button type="button" class="bp-tool" data-view="figure">Figure</button>
        <button type="button" class="bp-tool" data-view="schematic">Schematic</button>
        <button type="button" class="bp-tool bp-ask" title="Send the build on the plate to your AI chat as a Markdown file, asking how much it would take to build">Ask an AI</button>
        <button type="button" class="bp-fs" title="Full screen ( f ) · Esc to leave" aria-label="Full screen"><svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path class="ex" d="M2 6V2h4M10 2h4v4M14 10v4h-4M6 14H2v-4"/><path class="in" d="M6 2v4H2M14 6h-4V2M10 14v-4h4M2 10h4v4"/></svg></button>
      </div>
    </div>
    <div class="bp-stage">
      <div class="bp-main">
        <div class="bp-sheet">
          <div class="bp-name"></div>
          <div class="bp-svg"></div>
          <p class="bp-note"><b>AI system builder</b> · each part of the robot is a choice: click one to change it, then ask what your build would take</p>
        </div>
        <div class="bp-research"></div>
        <div class="bp-legend"></div>
      </div>
      <aside class="bp-insp" aria-live="polite"></aside>
    </div>
    <div class="bp-tip" role="tooltip"></div>`;
  const q = (s) => host.querySelector(s);
  const [sheet, nameEl, researchEl, legendEl, inspEl, tip, fsBtn, askBtn, presetsEl] =
    [".bp-svg", ".bp-name", ".bp-research", ".bp-legend", ".bp-insp", ".bp-tip", ".bp-fs", ".bp-ask", ".bp-presets"].map(q);
  fsBtn.before(...tools);
  const sheetBox = q(".bp-sheet");

  const slot = (id) => SLOTS.find((s) => s.id === id);
  const chosen = (s) => s.options.filter((o) => sel[s.id].has(o.id));
  const buildHash = () => `play=${SLOTS.map((s) => `${s.id}:${[...sel[s.id]].join("+")}`).filter((x) => !x.endsWith(":")).join(",")}`;

  function picked(name, s, o) {
    const p = PRESETS[name];
    // This box: what a fresh install runs plus what this composition adds, an addon's option only while it is on
    if (p.here && o.addon && ON) return ON.has(o.addon);
    return (p.tags || []).includes(o.tag) || (p.here && (o.tag === "default" || (HERE[s.id] || []).includes(o.id)))
      || (p.ids || []).includes(o.id) || (p.pairs || []).some(([a, b]) => a === s.id && b === o.id);
  }
  function applyPreset(name) {
    presetName = name;
    SLOTS.forEach((s) => { sel[s.id] = new Set(s.options.filter((o) => picked(name, s, o)).map((o) => o.id)); });
  }
  function toggle(s, o) {
    presetName = "custom";
    const set = sel[s.id];
    if (s.multi) { if (set.has(o.id)) set.delete(o.id); else set.add(o.id); } else { set.clear(); set.add(o.id); }
    render();
  }
  function restore(text) {
    const m = String(text || "").match(/play=([^&]*)/);
    if (!m) return false;
    SLOTS.forEach((s) => { sel[s.id] = new Set(); });
    presetName = "shared link";
    m[1].split(",").forEach((part) => {
      const [k, v] = part.split(":"), s = slot(k);
      if (s && v) v.split("+").forEach((id) => { if (s.options.some((o) => o.id === id)) sel[k].add(id); });
    });
    return true;
  }

  // ── the drawing: every slot is a body region (figure) or a box (schematic) ──
  const box = ([id, x, y, w, h]) => {
    const wrap = SCH.wrap.slot === id ? `<rect class="wrap" x="${SCH.wrap.x}" y="${SCH.wrap.y}" width="${SCH.wrap.w}" height="${SCH.wrap.h}" rx="${SCH.wrap.rx}"/>` : "";
    return `<g class="part cl" data-slot="${id}" tabindex="0" role="button" aria-label="${esc(slot(id).name)}"><rect class="sh" x="${x}" y="${y}" width="${w}" height="${h}" rx="6"/>${wrap}<text class="l1" x="${x + 12}" y="${y + 20}"></text><text class="l2" x="${x + 12}" y="${y + 40}"></text><text class="l3" x="${x + 12}" y="${y + 56}"></text></g>`;
  };
  const label = (e) => (e.label ? `<text class="elbl" x="${e.x}" y="${e.y}" text-anchor="${e.anchor || "middle"}">${esc(e.label)}</text>` : "");
  const schematic = () => `<defs><marker id="${arrow}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L8,4 L0,8 Z" class="arrow"/></marker></defs>`
    + SCH.boxes.map(box).join("")
    + SCH.edges.map((e) => `<path class="edge" d="${e.d}" marker-end="url(#${arrow})"/>${label(e)}`).join("")
    + SCH.buses.map((e) => `<path class="bus" d="${e.d}"/>${label(e)}`).join("");

  function buildSheet() {
    const parts = ORDER.map((id) => `<g class="part" data-slot="${id}">${SHAPES[id]}</g>`).join("");
    const calls = CALLS.map(([id, side, ax, ay, ly]) => {
      const left = side === "L", tx = left ? 288 : 712, ex = left ? 298 : 702, elbow = left ? ax - 24 : ax + 24;
      const lead = ay === ly ? `M${ex},${ly} H${ax}` : `M${ex},${ly} H${elbow} L${ax},${ay}`;
      const anchor = left ? "end" : "start";
      return `<g class="cl" data-slot="${id}" tabindex="0" role="button" aria-label="${esc(slot(id).name)}"><rect class="hit" x="${left ? 36 : 704}" y="${ly - 22}" width="260" height="44" rx="6"/><path class="lead" d="${lead}"/><circle class="dot" cx="${ax}" cy="${ay}" r="3"/><text class="l1" x="${tx}" y="${ly - 7}" text-anchor="${anchor}"></text><text class="l2" x="${tx}" y="${ly + 11}" text-anchor="${anchor}"></text><text class="l3" x="${tx}" y="${ly + 26}" text-anchor="${anchor}"></text></g>`;
    }).join("");
    const fig = view === "figure";
    const inner = fig ? `<g transform="translate(0,-20)">${data.frame + parts + calls}</g>` : schematic();
    sheet.innerHTML = `<svg viewBox="0 0 1000 ${fig ? 656 : SCH.height}" xmlns="http://www.w3.org/2000/svg" aria-label="${name} as a ${view}; each part is a slot">${inner}</svg>`;
    nameEl.textContent = `YOUR AI SYSTEM · ${view.toUpperCase()}`;
  }

  function updateSheet() {
    SLOTS.forEach((s) => {
      const ch = chosen(s), on = openId === s.id, hot = hotId === s.id;
      // weak: every pick is what OpenJarvis ships and carries a gap (present in name only) · bad: a rejected pick
      const weak = ch.length > 0 && ch.every((o) => o.tag === "ships" && (o.gap || []).length > 0), bad = ch.some((o) => o.tag === "no");
      const p = sheet.querySelector(`.part[data-slot="${s.id}"]`), c = sheet.querySelector(`.cl[data-slot="${s.id}"]`);
      [p, c].forEach((el) => {
        el.classList.toggle("empty", !ch.length); el.classList.toggle("weak", weak); el.classList.toggle("bad", bad);
        el.classList.toggle("on", on); el.classList.toggle("hot", hot); el.classList.toggle("multi", ch.length > 1);
        el.classList.toggle("n3", ch.length > 2); el.classList.toggle("n5", ch.length > 4);
      });
      pips(c.querySelector(".l1"), (view === "figure" ? `${s.name} · ${BODY[s.id]}` : s.name).toUpperCase(), ch.length);
      const l2 = c.querySelector(".l2");
      l2.classList.toggle("none", !ch.length);
      l2.textContent = ch.length ? cut(ch.map((o) => o.name).join(" · "), view === "figure" ? 32 : (s.id === "core" ? 26 : 23)) : "nothing: empty slot";
      const protos = [...new Set(ch.map((o) => o.proto))];
      c.querySelector(".l3").textContent = ch.length ? cut(protos.join(" · "), view === "figure" ? 34 : 24) : "";
    });
    legendEl.innerHTML = SLOTS.map((s) => {
      const ch = chosen(s), weak = ch.length > 0 && ch.every((o) => o.tag === "ships" && (o.gap || []).length > 0);
      return `<button type="button" class="bp-lg${openId === s.id ? " on" : ""}${weak ? " weak" : ""}" data-slot="${s.id}"><span class="lg-k">${esc(s.name)} · ${esc(BODY[s.id])}<span class="lg-pips" aria-label="${ch.length} chosen">${"<i></i>".repeat(Math.min(ch.length, PIPS))}${ch.length > PIPS ? `+${ch.length - PIPS}` : ""}</span></span><span class="lg-v${ch.length ? "" : " none"}">${esc(ch.length ? cut(ch.map((o) => o.name).join(" · "), 40) : "empty slot")}</span></button>`;
    }).join("");
    presetsEl.querySelectorAll(".bp-tab").forEach((b) => { const on = b.dataset.preset === presetName; b.classList.toggle("on", on); b.setAttribute("aria-selected", String(on)); });
  }

  // One pip per option filling a part, inside the label on its far side from the lead, so how
  // full each part is reads before its names do; the text engine places them, nothing is measured.
  function pips(l1, name, n) {
    l1.textContent = name;
    if (!n) return;
    const t = document.createElementNS("http://www.w3.org/2000/svg", "tspan");
    t.setAttribute("class", "pips");
    t.textContent = "■".repeat(Math.min(n, PIPS)) + (n > PIPS ? `+${n - PIPS}` : "");
    if (l1.getAttribute("text-anchor") === "end") l1.prepend(t, " "); else l1.append(" ", t);
  }

  // ── what the build gives, what it lacks, how it stands on the security basics ──
  function renderPanel() {
    const gives = [], gaps = new Set();
    SLOTS.forEach((s) => {
      const ch = chosen(s);
      if (!ch.length) gaps.add(`${s.name}: empty slot`);
      const g = new Set();
      ch.forEach((o) => { (o.gives || []).forEach((x) => g.add(x)); (o.gap || []).forEach((x) => gaps.add(`${s.name}: ${x}`)); });
      if (g.size) gives.push(`<li><b>${esc(s.name)}</b> — ${esc([...g].join(" · "))}</li>`);
    });
    build.gives = gives.join("") || "<li>nothing yet</li>";
    build.gaps = [...gaps].map((g) => `<li class="gap">${esc(g)}</li>`).join("") || "<li>nothing the blueprint knows of</li>";
    build.posture = P0.map(([id, l]) => `<span class="bp-post ${sel.security.has(id) ? "on" : "off"}">${esc(l)}</span>`).join("");
  }

  function renderResearch() {
    if (!openId) {
      researchEl.innerHTML = `<div class="bp-rs-grid bp-gapgrid"><div class="bp-rs"><div class="bp-lbl warn">Still missing</div><ul class="bp-list">${build.gaps}</ul></div><div class="bp-rs"><div class="bp-lbl warn">Security posture · PRD P0</div><div class="bp-posture">${build.posture}</div></div></div>`;
      return;
    }
    const s = slot(openId), r = RESEARCH[s.id], ch = chosen(s);
    const sec = (k, v) => (v && v !== "—" ? `<div class="bp-rs"><div class="bp-lbl">${k}</div><p>${esc(v)}</p></div>` : "");
    const vault = (file, text) => `<a href="${esc(data.vault + encodeURIComponent(file))}">${text}</a>`;
    // the vault links open the owner's own notes: a shared file has no use for them
    const links = standalone || !data.vault ? [] : [vault("Work/Plans/HAI OS/HAI OS Blueprint", `Blueprint · slot ${SLOTS.indexOf(s) + 1}`)]
      .concat(r.note ? [vault(`Work/Plans/HAI OS/HAI OS Research/${r.note}`, `Research note · ${esc(r.note)}`)] : []);
    researchEl.innerHTML = `<div class="bp-r-hd"><div><div class="bp-lbl">Research · ${esc(s.name)}</div><div class="bp-r-title">${esc(ch.length ? ch.map((o) => o.name).join(" · ") : "empty slot")}</div><div class="bp-r-must">must: ${esc(s.must)}</div></div><div class="bp-r-links">${links.join("")}</div></div>
      <div class="bp-rs-grid">${sec("The field", r.field)}${sec("What fits", r.sizing)}${sec(`Not built yet (checked ${r.checked || CHECKED})`, r.gap)}${sec("Still open", r.open)}</div>`;
  }

  // ── links to library pages: a button asking the host to open the entry, or plain words ──
  const tagLine = Object.entries(TAG).map(([k, v]) => `<b>${k}</b> ${v}`).join(" · ");
  const link = (id, text, title) => (linked
    ? `<button type="button" class="bp-link" data-doc="${esc(id)}" title="${esc(title)}">${esc(text)}</button>`
    : `<span class="bp-link plain">${esc(`${title}, in the ${name} library`)}</span>`);
  const docLink = (id) => link(id, DOC[id][0], DOC[id][0]);
  // why a default is one: pointers only (a DECISIONS.md entry or a library page), never copied text
  const whyLink = (w) => (/^D\.\d+$/.test(w) ? link("decisions", w, `DECISIONS.md, ${w}`) : DOC[w] ? docLink(w) : "");
  function docLinks(s) {
    const ids = (DOCS[s.id] || []).filter((id) => DOC[id]);
    return ids.length ? `<div class="bp-i-docs"><span class="bp-lbl">Open the details</span>${ids.map(docLink).join("")}</div>` : "";
  }
  // where a slot's code lives: the addons whose manifest names it, and the page and path to read before changing it
  function slotFacts(s) {
    const ad = (s.addons || []).filter((id) => ADDONS[id]);
    const addon = ad.length
      ? `<div class="bp-i-fact"><span class="bp-lbl">Filled by</span>${ad.length > 1 ? "the addons " : "the addon "}${ad.map((id) => `<b>${esc(ADDONS[id].name)}</b> (${ON ? (ON.has(id) ? "on on this box" : "off on this box; switch it on in the Marketplace") : ADDONS[id].default ? "on in a fresh install" : "off until you switch it on in the Marketplace"})`).join(", ")}</div>`
      : "";
    const [key, path] = s.change || [];
    const change = DOC[key] && path
      ? `<div class="bp-i-fact"><span class="bp-lbl">To change this part</span>read ${docLink(key)}, then <code>${esc(path)}</code></div>`
      : "";
    return addon + change;
  }
  function whyLinks(s) {
    const ds = s.options.filter((o) => o.tag === "default" && (o.why || []).length);
    return ds.length ? `<div class="bp-i-docs"><span class="bp-lbl">Why the default</span>${ds.map((o) => `<span class="bp-i-why"><b>${esc(o.name)}</b> ${o.why.map(whyLink).join(" ")}</span>`).join("")}</div>` : "";
  }

  function renderInspector() {
    if (!openId) {
      const filled = SLOTS.filter((s) => chosen(s).length).length;
      inspEl.classList.add("start");
      inspEl.innerHTML = `<div class="bp-lbl">Start here · AI system builder</div><div class="bp-i-title">Build your own AI system</div><div class="bp-i-what">The robot is an AI system taken apart: each part is a job (the core, the router, memory, voice…) and you choose what fills it. It starts on <b>${esc(presetName)}</b>, ${filled} of ${SLOTS.length} parts filled; below is what that build gives you.</div><ul class="bp-list">${build.gives}</ul><div class="bp-i-then"><b>Then</b> hover a part of the drawing for what it does today, click it to change what fills it and to open the pages that explain it. <b>${esc(name)} default</b> is what a fresh install runs, each choice with the decision behind it; <b>This box</b> is what this computer runs: the default, what this composition adds, and each addon as it is switched on in the Marketplace; the other presets in the strip above swap the whole build. <b>Ask an AI</b> sends the build you see to your AI chat as a Markdown file, with the question of how much it would take to build.</div>`;
      return;
    }
    inspEl.classList.remove("start");
    const s = slot(openId);
    inspEl.innerHTML = `<div class="bp-lbl">${view === "figure" ? `${esc(BODY[s.id])} · ` : ""}${s.multi ? "pick any number" : "pick one"}</div><div class="bp-i-title">${esc(s.name)}</div><div class="bp-i-what">${esc(s.what)}</div><div class="bp-i-must">must: ${esc(s.must)}</div>${slotFacts(s)}<div class="bp-rows"></div><div class="bp-i-tags">${tagLine}</div>${whyLinks(s)}${docLinks(s)}<div class="bp-i-foot"><span>hover an option for its trade-off</span><button type="button" class="bp-i-close">close</button></div>`;
    const rows = inspEl.querySelector(".bp-rows");
    s.options.forEach((o) => {
      const on = sel[s.id].has(o.id), b = document.createElement("button");
      b.type = "button";
      b.className = `bp-row${s.multi ? " multi" : ""}${o.tag === "no" ? " no" : ""}${on ? " on" : ""}`;
      b.setAttribute("aria-pressed", String(on));
      b.innerHTML = `<span class="bp-r-mark"></span><span class="bp-r-name">${esc(o.name)} <span class="bp-r-proto">${esc(o.proto)}</span><span class="bp-r-plain">${esc(o.plain)}</span></span><span class="bp-r-tag ${o.tag}" title="${esc(TAG[o.tag])}">${o.tag}</span>`;
      b.addEventListener("click", () => toggle(s, o));
      b.addEventListener("mouseenter", (e) => showTip(optionTip(o), e, { el: b, edge: inspEl, prefer: "left" }));
      b.addEventListener("mousemove", moveTip);
      b.addEventListener("mouseleave", hideTip);
      rows.appendChild(b);
    });
    inspEl.querySelector(".bp-i-close").addEventListener("click", () => { openId = null; render(); });
  }

  // ── tooltip: a glance at the part (its first sentence, what fills it, a few gives and gaps); the click shows the rest ──
  const TIP_ITEMS = 2;
  const firstSentence = (t) => t.split(/(?<=[.!?])\s+(?=[A-Z])/)[0];
  // Each filled option's first point, then each one's second…, so the first option alone never fills the card.
  const byTurns = (lists) => [...new Set(Array.from({ length: Math.max(0, ...lists.map((l) => l.length)) },
    (_, i) => lists.map((l) => l[i])).flat().filter(Boolean))];
  const tipList = (cls, mark, xs, cap = xs.length) => (xs.length
    ? `<ul class="t-l ${cls}">${xs.slice(0, cap).map((x) => `<li><span aria-hidden="true">${mark}</span> ${esc(x)}</li>`).join("")}${xs.length > cap ? `<li class="t-more">${xs.length - cap} more when you click</li>` : ""}</ul>`
    : "");
  function slotTip(s) {
    const ch = chosen(s);
    const body = view === "figure" && BODY[s.id] && BODY[s.id].toLowerCase() !== s.name.toLowerCase() ? `${esc(BODY[s.id])} · ` : "";
    let h = `<div class="t-n">${esc(s.name)}</div><div class="t-k">${body}must ${esc(s.must)}</div><div class="t-p t-what">${esc(firstSentence(s.what))}</div>`;
    if (!ch.length) return `${h}<div class="t-p">Nothing fills this part yet. Click to pick.</div>`;
    h += ch.length === 1
      ? `<div class="t-o"><b>${esc(ch[0].name)}</b> <span class="t-k">${esc(ch[0].proto)}</span></div><div class="t-p">${esc(ch[0].plain)}</div>`
      : `<div class="t-h">Filled by ${ch.length}</div><ul class="t-l">${ch.map((o) => `<li><b>${esc(o.name)}</b> <span class="t-k">${esc(o.proto)}</span></li>`).join("")}</ul>`;
    h += tipList("t-g", "+", byTurns(ch.map((o) => o.gives || [])), TIP_ITEMS);
    h += tipList("t-x", "–", byTurns(ch.map((o) => o.gap || [])), TIP_ITEMS);
    return `${h}<div class="t-foot">Click for each choice's trade-off and the pages behind it</div>`;
  }
  function optionTip(o) {
    return `<div class="t-n">${esc(o.name)}</div><div class="t-k">${esc(TAG[o.tag])} · ${esc(o.proto)}</div><div class="t-p t-what">${esc(o.plain)}</div>`
      + tipList("t-g", "+", o.gives || []) + tipList("t-x", "–", o.gap || []);
  }
  let tipDock = null;   // {el, rect?, edge?, prefer, within?}: the card docks beside the element instead of covering what it describes
  function showTip(html, e, dock) {
    if (!matchMedia("(hover:hover)").matches) return;   // a touch has no hover, and a stuck tip would cover the inspector
    tipDock = dock || null;
    tip.classList.toggle("bp-dock", !!tipDock); tip.classList.remove("wide");
    tip.innerHTML = html; tip.classList.add("show");
    moveTip(e);
  }
  // Coordinates are the host's own (the tip is absolute in it), so a host that moves or sits in a
  // transformed ancestor still places it right.
  function moveTip(e) {
    if (!tip.classList.contains("show")) return;
    const H = host.getBoundingClientRect(), vw = H.width, vh = H.height;
    const rel = (r) => ({ left: r.left - H.left, right: r.right - H.left, top: r.top - H.top, bottom: r.bottom - H.top });
    tip.style.left = "0px"; tip.style.top = "0px";   // measure at full available width
    if (tip.offsetHeight > vh - 16) tip.classList.add("wide");
    const w = tip.offsetWidth, h = tip.offsetHeight;
    if (tipDock) {
      const ar = rel(tipDock.rect ? tipDock.rect() : tipDock.el.getBoundingClientRect());
      const er = tipDock.edge ? rel(tipDock.edge.getBoundingClientRect()) : ar;
      const cands = (cw) => (tipDock.prefer === "right" ? [er.right + 14, er.left - cw - 14] : [er.left - cw - 14, er.right + 14]);
      const within = tipDock.within ? rel(tipDock.within.getBoundingClientRect()) : null;
      const inside = (cw) => (within ? cands(cw).find((x) => x >= within.left - 8 && x + cw <= within.right + 8) : undefined);
      let x = inside(w), ww = w, hh = h;
      if (x === undefined && within && !tip.classList.contains("wide")) {   // no room inside the plate at the docked width: try the narrow card
        tip.classList.remove("bp-dock"); ww = tip.offsetWidth; hh = tip.offsetHeight; x = inside(ww);
        if (x === undefined || hh > vh - 16) { tip.classList.add("bp-dock"); ww = w; hh = h; x = undefined; }
      }
      if (x === undefined) x = cands(ww).find((c) => c >= 8 && c + ww <= vw - 8);
      if (x !== undefined) { tip.style.left = `${x}px`; tip.style.top = `${Math.max(8, Math.min(ar.top, vh - hh - 8))}px`; return; }
      tip.classList.add("bp-dock");
    }
    const cx = e.clientX - H.left, cy = e.clientY - H.top;
    let x = cx + 16; if (x + w > vw - 8) x = Math.max(8, cx - w - 12);
    let y = Math.min(cy + 16, vh - h - 8); if (y < 8) y = 8;
    tip.style.left = `${x}px`; tip.style.top = `${y}px`;
  }
  function hideTip() { tip.classList.remove("show"); tipDock = null; }

  function setHot(id) { if (hotId === id) return; hotId = id; updateSheet(); }
  // a part's own shapes, not its whole group: the schematic's Security group also holds the frame drawn around everything
  function shapeRect(g) {
    const rs = [...g.querySelectorAll(".sh")].map((r) => r.getBoundingClientRect());
    if (!rs.length) return g.getBoundingClientRect();
    const l = Math.min(...rs.map((r) => r.left)), t = Math.min(...rs.map((r) => r.top)), r = Math.max(...rs.map((x) => x.right)), b = Math.max(...rs.map((x) => x.bottom));
    return { left: l, top: t, right: r, bottom: b };
  }
  function open(id) { openId = openId === id ? null : id; render(); if (openId) inspEl.scrollTop = 0; }
  sheet.addEventListener("mouseover", (e) => {
    const g = e.target.closest("[data-slot]");
    if (!g) return;
    setHot(g.dataset.slot);
    showTip(slotTip(slot(g.dataset.slot)), e, { el: g, rect: () => shapeRect(g), prefer: "right", within: sheetBox });
  });
  sheet.addEventListener("mousemove", moveTip);
  sheet.addEventListener("mouseout", (e) => {
    const g = e.target.closest("[data-slot]");
    if (!g) return;
    const to = e.relatedTarget?.closest?.("[data-slot]");
    if (to && to.dataset.slot === g.dataset.slot) return;
    setHot(null); hideTip();
  });
  sheet.addEventListener("click", (e) => { const g = e.target.closest("[data-slot]"); if (g) open(g.dataset.slot); else if (openId) open(openId); });
  legendEl.addEventListener("click", (e) => { const g = e.target.closest("[data-slot]"); if (g) open(g.dataset.slot); });
  sheet.addEventListener("keydown", (e) => { const g = e.target.closest(".cl"); if (g && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); open(g.dataset.slot); } });
  sheet.addEventListener("focusin", (e) => { const g = e.target.closest(".cl"); if (g) setHot(g.dataset.slot); });
  sheet.addEventListener("focusout", () => setHot(null));
  if (linked) host.addEventListener("click", (e) => { const a = e.target.closest?.("[data-doc]"); if (a) { e.preventDefault(); onDoc(a.dataset.doc); } });

  Object.keys(PRESETS).forEach((name) => {
    const b = document.createElement("button");
    b.type = "button"; b.className = "bp-tab"; b.dataset.preset = name; b.setAttribute("role", "tab"); b.textContent = name;
    b.addEventListener("click", () => { applyPreset(name); render(); });
    presetsEl.appendChild(b);
  });
  const viewBtns = [...host.querySelectorAll(".bp-tool[data-view]")];
  viewBtns.forEach((b) => {
    b.classList.toggle("active", b.dataset.view === view);
    b.addEventListener("click", () => {
      view = b.dataset.view;
      try { localStorage.setItem("hai-play-view", view); } catch { /* storage blocked */ }
      viewBtns.forEach((x) => x.classList.toggle("active", x === b));
      hotId = null; hideTip(); buildSheet(); render();
    });
  });

  // ── Ask an AI: the build on the plate as Markdown, with the question at its top ──
  // The file names each choice and points at the pages and decisions behind it; it copies none of their text.
  const repoPath = (rel) => (rel.startsWith("../") ? rel.slice(3) : `docs/${rel}`);
  const ptr = (w) => (/^D\.\d+$/.test(w) ? `DECISIONS.md ${w}` : DOC[w] ? repoPath(DOC[w][1]) : w);
  function buildMarkdown() {
    const L = ["# How much would it take to build this system?", "",
      "Below is a build picked on the " + name + " blueprint (the Blueprint tab of the Marketplace; its data is `docs/hai-os-blueprint.json` in the hai-os repository): one or more choices for each of the sixteen parts of a personal AI system. Estimate how much effort it would take to build a system made this way, starting from what a fresh " + name + " install runs today (marked \"" + name + " default\" per part). For each part, say what already exists, what would have to be built or changed, and a rough size; then give a total and the riskiest parts. Read the pointers (`DECISIONS.md` entries and the pages named) before estimating rather than guessing what they say; where a part is unclear, say what you would need to know.", "",
      "## Keeping the blueprint true", "",
      "The blueprint is data kept by hand in `docs/hai-os-blueprint.json`; the cockpit draws whatever it says. Each part (`slots`) lists its options, one line each: `tag` says whether a fresh install runs it (`default`), `why` points at the decision behind a default, and `addon` names the Marketplace addon that carries an option (\"This box\" shows it only while that addon is switched on). `here` lists what this composition runs beyond the defaults. If you go on to build any of this, or find that the system already runs something the blueprint lacks or describes wrongly, update the JSON in the same change: add or correct the option, put its id in `here` when this box runs it, give it `addon` when an addon installs it, and give a new default a `why`. Then run `surface/tests/test_library.py`, which checks that every pointer in the file resolves.", "",
      `Build: ${presetName} · ${new Date().toISOString().slice(0, 10)} · selection: \`${buildHash()}\``, ""];
    SLOTS.forEach((s) => {
      const ch = chosen(s), def = s.options.filter((o) => o.tag === "default");
      L.push(`## ${s.name}`, "", `Must provide: ${s.must}.`, "");
      if (!ch.length) L.push("- Nothing chosen: this part is left empty.");
      ch.forEach((o) => {
        L.push(`- **${o.name}** (${TAG[o.tag]}; ${o.proto}): ${o.plain}`);
        if ((o.gives || []).length) L.push(`  - Gives: ${o.gives.join("; ")}`);
        if ((o.gap || []).length) L.push(`  - Gaps: ${o.gap.join("; ")}`);
        if ((o.why || []).length) L.push(`  - Why it is the default: ${o.why.map(ptr).join(", ")}`);
      });
      const differs = def.filter((o) => !sel[s.id].has(o.id));
      if (differs.length) L.push(`- ${name} default, not chosen here: ${differs.map((o) => o.name).join(", ")}`);
      const docs = (DOCS[s.id] || []).filter((id) => DOC[id]);
      if (docs.length) L.push(`- Pages on this part: ${docs.map((id) => repoPath(DOC[id][1])).join(", ")}`);
      L.push("");
    });
    return L.join("\n");
  }
  const askSaid = (txt) => { askBtn.textContent = txt; setTimeout(() => { askBtn.textContent = "Ask an AI"; }, 2500); };
  askBtn.addEventListener("click", () => {
    const md = buildMarkdown();
    // in the cockpit: the host saves the file and opens the ask agent on it (Terminal panel setting)
    if (typeof onAsk === "function") { onAsk(md); askSaid("Sent to your agent"); return; }
    // on its own: download the file
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([md], { type: "text/markdown" }));
    a.download = "hai-os-build.md";
    host.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    askSaid("Saved hai-os-build.md");
  });

  // ── full screen: the whole blueprint fills the screen; where the browser refuses, a `max` class fills the window ──
  const setMax = (on) => {
    host.classList.toggle("max", on);
    fsBtn.title = on ? "Leave full screen · Esc" : "Full screen ( f ) · Esc to leave";
    fsBtn.setAttribute("aria-label", on ? "Leave full screen" : "Full screen");
  };
  function toggleMax() {
    if (host.classList.contains("max")) { setMax(false); if (document.fullscreenElement === host) document.exitFullscreen().catch(() => {}); return; }
    setMax(true);
    // refused (no permission, an embedder): the `max` class alone has already done the job
    if (host.requestFullscreen) host.requestFullscreen().catch(() => {});
  }
  host.addEventListener("fullscreenchange", () => { if (document.fullscreenElement !== host) setMax(false); });
  host.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && host.classList.contains("max") && !document.fullscreenElement) { toggleMax(); return; }
    if (/^(input|textarea|select)$/i.test(e.target.tagName)) return;
    if (e.key === "f" && !e.ctrlKey && !e.metaKey && !e.altKey) toggleMax();
  });
  fsBtn.addEventListener("click", toggleMax);

  function render() { updateSheet(); renderPanel(); renderInspector(); renderResearch(); }   // panel first: the start card reads build.gives

  buildSheet();
  if (!restore(state)) applyPreset(start);
  render();
  return { state: buildHash };
}
