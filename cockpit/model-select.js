/* The one model picker. The header, the Coder's two menus, the Background panel's per-job
   menu and the Morning page's are all this: `mount(select, consumer, {...})` fills a
   <select> from the options the gateway sent for that consumer (src/surface/choices.py),
   and keeps it filled when a fresh list arrives. The options are models; one a picker
   cannot run is left out by the gateway; one the owner's Talk limit rules out (`limited`, the
   reason in words) stays listed, greyed and unpickable. `keepMode` narrows the list to the
   selected option's `mode` (a job keeps the mode its tier has).

   The menu is drawn here, not the platform's (which sizes itself to the longest name, cannot
   cut one with an ellipsis and takes no theme beyond a background): a button beside the
   select (a status dot, the name cut with "…", the wrapper's chevron) opens a listbox in the
   page's own tokens, in the same order as the select's groups, with a dot and a grey word
   (`state`, `meta`) on each row, a hover card with the full name and hint, a filter line
   (name, word and group) and the keyboard of a combobox. The select stays in the page, hidden
   from sight and from the tab order, as the one source of the value and the `change` event
   every caller already reads, so a pick is `select.value = id` and one `change`. The
   header's switches (`group: "power"`, `on`) are drawn next, as rows with a small switch, and
   the Talk limit (`opts.limit`, four rows of one choice) last, kept in view as the list scrolls.

     <- CUSTOM models.list  {choices: {header|planner|coder|jobs|morning:
                                         {options:[{id,label,kind,group,hint,mode,modes,
                                                    state,meta,on}], selected}}}

   An option's id says what picking it does: `tier:<name>`, or the header's `none` /
   `on-demand`. What a pick does is the caller's `onpick`; this module
   draws and never sends. `feedModels` is called by app.js on every models.list. Every value is
   untrusted network input, so nothing here uses innerHTML. */

let store = {};
// The friends' models and the owner's own boxes' (gateway models.shared), asked only when the
// header menu opens and kept between lists so a repaint does not drop them.
let shared = [];
// What each box of the owner's and each friend's box says is loaded now (gateway models.shared
// `now`, choices.box_now): {name: {state: ok|none|down, text, loaded: [id]}}.
let now = {};
// The Talk limit (gateway models.list `ceiling`): {value, friends, choices:[{id,label}]}, or null;
// `friends` is false when privacy mode keeps friends' computers out.
let limit = null;
const mounted = new Set();
// One order everywhere, the subscription always last (the owner, 2026-10-21); each box of the
// owner's own (its group is the box's name) sits directly below the local models, then the
// friends' models.
// "best" (each turn picks its model, surface best.py) heads them all.
const ORDER = ["best", "local", "shared", "cloud", "subscription"];

export const tierName = (id) => (id.startsWith("tier:") ? id.slice(5) : id);

const node = (tag, text) => {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  return el;
};

const GROUP_NAME = { best: "chosen per turn", local: "this computer", power: "settings", limit: "Talk may use" };
const LIMIT_HINT = {
  none: "Talk may use any model, local, friends', paid cloud or the subscription.",
  local: "Models on your own computers and friends' ones; never paid cloud or the subscription.",
  cloud: "Your own computers, friends' and paid cloud models; never the subscription.",
  subscription: "Your own computers, friends' and the subscription; never a model paid per token.",
};
const LIMIT_NOTE = "models only, not web search";
// Said under all four choices, as it holds for each: privacy mode decides on friends, not the limit.
const friendsNote = () => (limit.friends === false
  ? "Privacy mode keeps friends' computers out" : "Friends' computers are included");
const LIMIT_DAMAGED = "The limit's file could not be read, so Talk uses no cloud model. Choose a value to write it again.";
const MENU_W = 340, MENU_H = 600, GAP = 4, EDGE = 8;
const TIP_DELAY = 400;  // ms a pointer rests on a row before its card shows
let serial = 0;

// What a row says: the option's own fields, as the gateway sent them.
const rowOf = (o, group) => ({
  id: o.id, label: String(o.label || o.id), group, state: o.state || "", meta: o.meta || "",
  hint: o.limited || o.hint || "", on: o.on, disabled: !!o.disabled || !!o.limited,
  limited: o.limited || "",
  rest_until: o.rest_until || 0, waiting: o.waiting || 0,
  held_until: o.held_until || 0, gap_waiting: o.gap_waiting || 0,
});

/** The truth about the box the pick is on, as the closed button shows it: `{state, note}`.
 *  `state` is "match" (the pick is what the box runs: no note, a ready dot), "other" (the box runs
 *  another model, which a use of the pick evicts), or the box's own state (none, down, off,
 *  fault) with a short note; "" when the box said nothing. The full sentence goes in the title. */
const boxOf = (id) => (/^(?:shared|box)\/([^/]+)\//.exec(id || "") || [])[1];
const lastPart = (id) => String(id).split("/").pop();
/** A loaded entry's short name: context's own name for it, else the id's last part. */
const shortName = (info, i) => {
  if ((info.names || []).length === info.loaded.length) return info.names[i];
  // A gateway that sends no names: an own computer's id ends in "local", which the rows call this computer.
  const last = lastPart(info.loaded[i]);
  return last === "local" ? GROUP_NAME.local : last;
};
const SHORT = { none: "nothing loaded", down: "not answering", off: "not shared", fault: "not usable" };
function boxTruth(id) {
  const info = now[boxOf(id)];
  if (!info) return { state: "", full: "" };
  const loaded = info.loaded || [];
  // Qualified ids, exactly as the picker's rows name them: a suffix match took a model of
  // another box of the same node for this one.
  if (loaded.includes(id)) return { state: "match", full: "" };
  // An "ok" naming nothing is a box with nothing loaded, never a note that reads "undefined".
  if (info.state === "ok" && !loaded.length) return { state: "none", full: info.text, short: SHORT.none };
  if (info.state === "ok") {
    return { state: "other", full: info.text, short: shortName({ ...info, loaded }, 0), more: loaded.length - 1 };
  }
  return { state: info.state, full: info.text, short: SHORT[info.state] || info.text };
}

/** The box state in one group's heading, set in place: a poll that only changed what a box has
 *  loaded must not rebuild the menu under the pointer. A loaded model is named only when the menu
 *  lists no row for it (one not offered for this use); a listed one already shows "loaded". */
function paintGroupNow(box, listed) {
  const head = box.querySelector(".model-group");
  if (!head) return;
  const info = now[box.dataset.group];
  let span = head.querySelector(".model-group-now");
  const loaded = (info && info.loaded) || [];
  const hidden = loaded.map((id, i) => [id, shortName({ ...info, loaded }, i)]).filter(([id]) => !listed.has(id));
  const words = !info ? [] : info.state !== "ok" ? [info.text] : hidden.length ? ["loaded now:", ...hidden.map(([, n]) => n)] : [];
  if (!words.length) { if (span) span.remove(); return; }
  if (!span) {
    span = node("span");
    span.className = "model-group-now";
    head.append(span);
  }
  // One item per span, never broken inside: the line wraps between them.
  span.replaceChildren(...words.flatMap((w, i) => (i ? [" "] : []).concat(node("span", w))));
  span.dataset.state = info.state;
}
const listedIds = (m, group) => new Set(m.rows.filter((r) => r.group === group).map((r) => r.id));
const paintNow = (m) => m.ui.list.querySelectorAll("[data-group]").forEach((b) => paintGroupNow(b, listedIds(m, b.dataset.group)));

/** A box group's state, for its header: a bench cell holding the box and the friends waiting
 * for the gap after it, the rest left counting down, and who waits it out. */
const restWords = (rows) => {
  const until = Math.max(0, ...rows.map((r) => r.rest_until || 0));
  const waiting = Math.max(0, ...rows.map((r) => r.waiting || 0));
  const left = Math.ceil(until - Date.now() / 1000);
  const words = [];
  if (rows.some((r) => r.held_until > Date.now() / 1000)) words.push("bench running");
  const gap = Math.max(0, ...rows.map((r) => r.gap_waiting || 0));
  if (gap) words.push(`${gap} waiting for a gap`);
  if (left > 0) words.push(`resting ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`);
  if (waiting) words.push(`${waiting} waiting`);
  return words.join(" · ");
};

function paint(m) {
  const { select, consumer, opts } = m;
  const entry = store[consumer];
  const listed = entry ? entry.options : (opts.fallback || []).map((id) => ({
    id: "tier:" + id, label: id, group: "cloud", kind: "cloud",
  }));
  const held = select.value;
  select.replaceChildren();
  const rows = [], power = [];
  if (opts.auto) {
    const auto = node("option", opts.auto);
    auto.value = "";
    select.append(auto);
    rows.push({ id: "", label: opts.auto, group: "", state: "", meta: "", hint: "", disabled: false });
  }
  if (!entry && !opts.fallback) {
    select.append(node("option", "model…"));
    m.rows = rows;
    adopt(m);
    return refresh(m);
  }
  const groups = {};
  const want = opts.selected !== undefined ? opts.selected : ((entry && entry.selected) || held);
  // A job on a box model runs it as one completion (background/coder.py, Catalogue.tier).
  const current = opts.keepMode && (listed.find((o) => o.id === want)
    || (/^box\//.test(want || "") && { mode: "completion" }));
  const add = (o, group, option) => {
    option.value = o.id;
    if (o.hint) option.title = o.hint;
    if (o.disabled) option.disabled = true;
    if (o.on !== undefined) option.dataset.on = String(!!o.on);
    if (group === "power") { select.append(option); power.push(rowOf(o, "power")); return; }
    (groups[group] ||= []).push(option);
    (groups[group].rows ||= []).push(rowOf(o, group));
  };
  for (const o of listed) {
    if (current && current.mode && o.mode && o.mode !== current.mode) continue;
    add(o, o.group, node("option", o.label));
  }
  // `shared: "box"` takes only the models on the box plugged in here, and only for one
  // completion: what a job or the Morning page can run.
  const boxOnly = opts.shared === "box";
  if (opts.shared && !(boxOnly && current && current.mode === "agent")) {
    for (const o of shared) {
      if (boxOnly && !/^box\//.test(o.id)) continue;
      add({ ...o, hint: o.hint || "" }, o.group || "shared", node("option", o.label));
    }
  }
  const own = Object.keys(groups).filter((name) => !ORDER.includes(name));
  for (const name of [...ORDER.slice(0, 2), ...own, ...ORDER.slice(2)]) {
    if (!groups[name]) continue;
    const box = node("optgroup");
    box.label = name;
    box.append(...groups[name]);
    select.append(box);
    rows.push(...groups[name].rows);
  }
  // A job's tier the catalogue no longer lists still shows, so the menu never lies about its file.
  if (want && ![...select.options].some((o) => o.value === want)) {
    const away = /^(shared|box)\//.test(want);
    const text = away ? want.replace(/^(shared|box)\//, "").replace("/", ": ") : tierName(want);
    const gone = node("option", text);
    gone.value = want;
    select.append(gone);
    rows.push({ id: want, label: text, group: "", state: "", meta: "", hint: "", disabled: false });
  }
  select.value = want || "";
  m.rows = [...rows, ...power, ...limitRows(m)];
  adopt(m);
  refresh(m);
}

/** The Talk limit as rows of one choice: the header's picker only, once the gateway sent it. */
const limitRows = (m) => (m.opts.limit && limit ? limit.choices.map((c) => ({
  id: `limit:${c.id}`, label: c.label, group: "limit", state: "", meta: "", hint: LIMIT_HINT[c.id] || "",
  on: c.id === limit.value, disabled: false, limit: c.id,
  ...(limit.damaged && c.id === limit.value ? { hint: LIMIT_DAMAGED, meta: "file damaged" } : {}),
})) : []);

/** The button follows the select (value, disabled, hidden, title); an open list is rebuilt only
 *  when its rows changed, never under the pointer for an equal list. */
function refresh(m) {
  const ui = m.ui;
  if (!ui) return;
  const { select } = m;
  const row = m.rows.find((r) => r.id === select.value && r.group !== "power");
  const text = row ? row.label : (select.selectedOptions[0] || {}).textContent || "";
  ui.name.textContent = text;
  const truth = boxTruth(select.value);
  const note = truth.full;
  // Green says "loaded on its machine": once the box is read, only a match gets it.
  ui.dot.dataset.state = truth.state ? (truth.state === "match" ? "loaded" : "idle") : (row && row.state) || "";
  // The header hides the dot unless the box's truth is on it; a mismatch or a fault warns.
  if (truth.state) ui.dot.dataset.box = truth.state; else delete ui.dot.dataset.box;
  // The loaded model's name shrinks first inside the note; its verdict word never does.
  ui.now.replaceChildren(...(truth.short ? [node("span", truth.short), ...(truth.state === "other" ? [node("span", `${truth.more ? ` +${truth.more}` : ""} loaded`)] : [])] : []));
  ui.now.hidden = !truth.short;
  ui.now.dataset.state = truth.state;
  ui.wrap.dataset.note = truth.short ? "1" : "";
  ui.btn.disabled = select.disabled;
  ui.btn.hidden = select.hidden;
  if (ui.owned) ui.wrap.hidden = select.hidden;
  const label = select.getAttribute("aria-label") || select.title || "model";
  ui.btn.setAttribute("aria-label", `${label}: ${text}${note ? `, ${note}` : ""}`);
  if (ui.list) ui.list.setAttribute("aria-label", ui.btn.getAttribute("aria-label"));
  ui.btn.title = note ? [select.title, note].filter(Boolean).join(" · ") : select.title;
  if (m.open) {
    const sig = JSON.stringify(m.rows) + select.value;
    if (sig !== m.sig) renderList(m);
    else paintNow(m);
  }
}

// -- the drawn menu --------------------------------------------------------

/** Wrap the select once it is in the page: the button beside it, the select out of sight. */
function adopt(m) {
  if (m.ui || !m.select.parentNode) return;
  const { select } = m;
  let wrap = select.parentNode.classList && select.parentNode.classList.contains("model-pick")
    ? select.parentNode : null;
  const owned = !wrap;
  if (owned) {
    wrap = node("span");
    wrap.className = "model-pick";
    wrap.dataset.free = "";
    select.replaceWith(wrap);
    wrap.append(select);
  }
  const btn = node("button");
  btn.type = "button";
  btn.className = "model-btn";
  btn.setAttribute("aria-haspopup", "listbox");
  btn.setAttribute("aria-expanded", "false");
  const dot = node("span");
  dot.className = "model-dot";
  const name = node("span");
  name.className = "model-name";
  const note = node("span");
  note.className = "model-now";
  note.hidden = true;
  btn.append(dot, name, note);
  select.after(btn);
  select.dataset.drawn = "";
  select.tabIndex = -1;
  select.setAttribute("aria-hidden", "true");
  m.ui = { wrap, btn, dot, name, now: note, owned, menu: null };
  btn.onclick = () => (m.open ? close(m, true) : open(m));
  btn.onkeydown = (ev) => {
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") { ev.preventDefault(); open(m); }
  };
  select.addEventListener("change", () => refresh(m));
  new MutationObserver(() => refresh(m)).observe(select, {
    attributes: true, attributeFilter: ["disabled", "hidden", "title", "aria-label"],
  });
  refresh(m);
}

const visible = (m) => {
  const q = m.query.trim().toLowerCase();
  return m.rows.filter((r) => !q || `${r.label} ${r.meta} ${GROUP_NAME[r.group] || r.group}`
    .toLowerCase().includes(q));
};

function open(m) {
  const ui = m.ui;
  if (!ui || ui.btn.disabled || m.open) return;
  for (const other of mounted) if (other.open) close(other, false);
  // `onopen` fires as the menu is opened, so what is only worth knowing then (the friends'
  // models) is never fetched on a poll.
  if (m.opts.onopen) m.opts.onopen();
  m.open = true;
  m.query = "";
  const id = `model-menu-${m.id}`;
  const menu = node("div");
  menu.className = "model-menu";
  const input = node("input");
  input.type = "text";
  input.className = "model-filter";
  input.placeholder = "type to filter";
  input.autocomplete = "off";
  input.spellcheck = false;
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-expanded", "true");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", id);
  input.setAttribute("aria-label", "filter the models");
  const list = node("div");
  list.className = "model-list";
  list.id = id;
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", ui.btn.getAttribute("aria-label"));
  const tip = node("div");
  tip.className = "model-tip";
  tip.hidden = true;
  tip.append(node("div"), node("b"));
  menu.append(input, list, tip);
  document.body.append(menu);
  Object.assign(ui, { menu, input, list, tip });
  ui.btn.setAttribute("aria-expanded", "true");
  m.active = m.select.value;
  input.oninput = () => { m.query = input.value; m.active = ""; renderList(m); };
  input.onkeydown = (ev) => keys(m, ev);
  list.onmousedown = (ev) => ev.preventDefault();  // keeps the focus in the filter
  list.onclick = (ev) => {
    const row = ev.target.closest(".model-row");
    if (row && !row.classList.contains("off")) pick(m, row.dataset.id);
  };
  list.onpointermove = (ev) => {
    const row = ev.target.closest(".model-row");
    if (!row || row.classList.contains("off")) return;
    if (row.dataset.id !== m.active) {
      m.active = row.dataset.id;
      mark(m, false);
    } else if (!tip.hidden || m.tipWait) {
      return;
    }
    // The card waits for the pointer to rest on a row, so passing over rows shows none.
    m.tipWait = setTimeout(() => { m.tipWait = 0; showTip(m); }, TIP_DELAY);
  };
  list.onpointerleave = () => { clearTimeout(m.tipWait); m.tipWait = 0; tip.hidden = true; };
  m.away = (ev) => {
    if (!menu.contains(ev.target) && !ui.btn.contains(ev.target)) close(m, false);
  };
  m.moved = () => place(m);
  document.addEventListener("pointerdown", m.away, true);
  window.addEventListener("resize", m.moved);
  window.addEventListener("scroll", m.moved, true);
  renderList(m);
  // The box's rest counts down while the menu is open; a still text, no motion beyond the digits.
  m.tick = setInterval(() => {
    for (const at of m.ui.list.querySelectorAll(".model-group-state")) {
      at.textContent = restWords(m.rows.filter((r) => r.group === at.dataset.group));
    }
  }, 1000);
  input.focus();
  if (window.pronisKeyboard) window.pronisKeyboard.refresh();
}

function close(m, back) {
  if (!m.open) return;
  m.open = false;
  clearInterval(m.tick);
  clearTimeout(m.tipWait);
  const { ui } = m;
  document.removeEventListener("pointerdown", m.away, true);
  window.removeEventListener("resize", m.moved);
  window.removeEventListener("scroll", m.moved, true);
  ui.menu.remove();
  ui.menu = null;
  ui.btn.setAttribute("aria-expanded", "false");
  if (back) ui.btn.focus();
  if (window.pronisKeyboard) window.pronisKeyboard.refresh();
}

function pick(m, id) {
  const { select } = m;
  const row = m.rows.find((r) => r.id === id);
  if (!row || row.disabled) return;
  const before = select.value;
  close(m, true);
  // The limit is no model: it never touches the pick, only the gateway's next list does.
  if (row.group === "limit") {
    // A damaged file reads as `local`: choosing it again is how it is written back.
    if ((!row.on || limit.damaged) && m.opts.onlimit) m.opts.onlimit(row.limit);
    return;
  }
  if (id === before) return;
  select.value = id;
  select.dispatchEvent(new Event("change", { bubbles: true }));
  // A switch is no model: the pick stays what it was, as the gateway's next list says.
  if (row.group === "power") { select.value = before; refresh(m); }
}

/** Rebuild the rows from `m.rows` and the filter; the active row and the filter text survive. */
function renderList(m) {
  const { list, input } = m.ui;
  const shown = visible(m);
  m.sig = JSON.stringify(m.rows) + m.select.value;
  const live = shown.filter((r) => !r.disabled);
  if (!live.some((r) => r.id === m.active)) {
    const chosen = live.find((r) => r.id === m.select.value && r.group !== "power");
    m.active = chosen ? chosen.id : live[0] ? live[0].id : "";
  }
  // The groups scroll in a body of their own; the Talk limit sits below it, never over a row.
  const body = node("div");
  body.className = "model-body";
  const before = list.querySelector(".model-body");
  const top = before ? before.scrollTop : 0;
  list.replaceChildren(body);
  let group = null, box = null;
  shown.forEach((r, n) => {
    if (r.group !== group || !box) {
      group = r.group;
      box = node("div");
      box.setAttribute("role", "group");
      if (group) {
        const name = GROUP_NAME[group] || group;
        const head = node("div", name);
        head.className = "model-group";
        const inGroup = shown.filter((x) => x.group === group);
        if (inGroup.some((x) => x.rest_until || x.waiting || x.held_until || x.gap_waiting)) {
          const state = node("span", restWords(inGroup));
          state.className = "model-group-state";
          state.dataset.group = group;
          state.title = "Bench running: a benchmark task holds this box; a friend who picked another "
            + "model waits for the gap before its next task. Resting: the box cools down between requests.";
          head.append(state);
        }
        if (group === "limit") {
          const note = node("span", LIMIT_NOTE);
          note.className = "model-note";
          head.append(note);
        }
        head.setAttribute("aria-hidden", "true");
        box.dataset.group = group;
        box.setAttribute("aria-label", group === "limit" ? `${name}: ${LIMIT_NOTE}. ${friendsNote()}` : name);
        box.append(head);
        paintGroupNow(box, listedIds(m, group));
      }
      (group === "limit" ? list : body).append(box);
    }
    const row = node("div");
    row.className = "model-row";
    row.id = `model-opt-${m.id}-${n}`;
    row.dataset.id = r.id;
    row.setAttribute("role", "option");
    const picked = r.group === "limit" ? !!r.on : r.group !== "power" && r.id === m.select.value;
    row.setAttribute("aria-selected", String(picked));
    if (picked) row.classList.add("sel");
    if (r.disabled) { row.classList.add("off"); row.setAttribute("aria-disabled", "true"); }
    const dot = node("span");
    dot.className = "model-dot";
    dot.dataset.state = r.group === "power" ? "switch" : r.state;
    const name = node("span", r.label);
    name.className = "model-name";
    row.append(dot, name);
    // A greyed row says why on the row itself, not only on hover: keys skip it.
    if (r.limited) row.title = r.limited;
    const side = r.limited ? "outside the limit" : r.meta;
    if (side) {
      const meta = node("span", side);
      meta.className = "model-meta";
      row.append(meta);
    }
    if (r.group === "power") {
      row.setAttribute("aria-checked", String(!!r.on));
      row.dataset.on = String(!!r.on);
      const sw = node("span");
      sw.className = "model-switch";
      sw.setAttribute("aria-hidden", "true");
      row.append(sw);
    }
    box.append(row);
  });
  const limits = list.querySelector('[data-group="limit"]');
  if (limits) {
    const note = node("div", friendsNote());
    note.className = "model-friends";
    limits.append(note);
  }
  if (!shown.length) {
    const none = node("div", "no model matches");
    none.className = "model-none";
    body.append(none);
  }
  input.setAttribute("aria-activedescendant", "");
  place(m);
  body.scrollTop = top; // a rebuild under an open menu keeps the reader's place
  const moved = m.lastActive !== m.active;
  m.lastActive = m.active;
  mark(m, !before || moved);
}

/** Show which row is active: the highlight and `aria-activedescendant`; the card is hidden
 * until a hover rests or a key moves (`showTip`), so opening the menu shows none. */
function mark(m, scroll) {
  const { list, input, tip } = m.ui;
  let found = null;
  for (const row of list.querySelectorAll(".model-row")) {
    const is = row.dataset.id === m.active;
    row.classList.toggle("active", is);
    if (is) found = row;
  }
  if (found) {
    input.setAttribute("aria-activedescendant", found.id);
    if (scroll) found.scrollIntoView({ block: "nearest" });
  } else {
    input.removeAttribute("aria-activedescendant");
  }
  clearTimeout(m.tipWait);
  m.tipWait = 0;
  tip.hidden = true;
}

/** The hover card for the active row: its full name and hint, when either says more. */
function showTip(m) {
  const { list, tip, menu } = m.ui;
  if (!menu) return;
  const found = [...list.querySelectorAll(".model-row")].find((x) => x.dataset.id === m.active);
  const r = found && m.rows.find((x) => x.id === m.active);
  const cut = found && found.querySelector(".model-name");
  if (!r || !(r.hint || (cut && cut.scrollWidth > cut.clientWidth))) { tip.hidden = true; return; }
  tip.firstChild.textContent = r.label;
  tip.lastChild.textContent = r.hint;
  tip.lastChild.hidden = !r.hint;
  tip.hidden = false;
  // Kept inside the menu: under the row, or over it when the room below is short.
  const box = menu.getBoundingClientRect(), at = found.getBoundingClientRect();
  const high = tip.offsetHeight;
  let top = at.bottom - box.top + 1;
  if (top + high > box.height - 4) top = at.top - box.top - high - 1;
  tip.style.top = `${Math.max(4, top)}px`;
}

function keys(m, ev) {
  const live = [...m.ui.list.querySelectorAll(".model-row:not(.off)")].map((r) => r.dataset.id);
  const at = live.indexOf(m.active);
  const go = (to) => { m.active = live[to]; mark(m, true); showTip(m); };
  if (ev.key === "Escape") {
    ev.preventDefault(); ev.stopPropagation(); close(m, true);
  } else if (ev.key === "Tab") {
    close(m, true);
  } else if (ev.key === "Enter") {
    ev.preventDefault();
    if (live.includes(m.active)) pick(m, m.active);
  } else if (live.length && ev.key === "ArrowDown") {
    ev.preventDefault(); go(Math.min(at + 1, live.length - 1));
  } else if (live.length && ev.key === "ArrowUp") {
    ev.preventDefault(); go(Math.max(at - 1, 0));
  } else if (live.length && ev.key === "Home") {
    ev.preventDefault(); go(0);
  } else if (live.length && ev.key === "End") {
    ev.preventDefault(); go(live.length - 1);
  }
}

/** Under the button, or over it when there is no room; right-aligned to it near the edge. */
function place(m) {
  const { btn, menu, list } = m.ui;
  if (!menu) return;
  const r = btn.getBoundingClientRect();
  const width = Math.min(MENU_W, window.innerWidth - 2 * EDGE);
  let left = r.left;
  if (left + width > window.innerWidth - EDGE) left = r.right - width;
  left = Math.max(EDGE, Math.min(left, window.innerWidth - EDGE - width));
  menu.style.width = `${width}px`;
  menu.style.left = `${left}px`;
  // Measuring uncapped lets the body grow to its full height, which clamps its scroll to 0.
  const body = menu.querySelector(".model-body"), kept = body ? body.scrollTop : 0;
  menu.style.maxHeight = "none";
  list.style.maxHeight = "none";
  const need = Math.min(menu.scrollHeight, MENU_H);
  const below = window.innerHeight - r.bottom - GAP - EDGE, above = r.top - GAP - EDGE;
  const down = below >= need || below >= above;
  // The scrolling body gives way first, so the filter and the Talk limit stay whole. Where
  // neither side of the button has room even for them, the menu covers the button instead: a
  // fixed menu cut off by the window cannot be scrolled to.
  const chrome = menu.scrollHeight - (body ? body.scrollHeight : 0) + 2;
  const over = (down ? below : above) < chrome;
  menu.style.maxHeight = `${over ? Math.max(0, window.innerHeight - 2 * EDGE) : Math.min(MENU_H, down ? below : above)}px`;
  if (body) body.scrollTop = kept;
  if (over) { menu.style.top = `${EDGE}px`; menu.style.bottom = "auto"; }
  else if (down) { menu.style.top = `${r.bottom + GAP}px`; menu.style.bottom = "auto"; }
  else { menu.style.bottom = `${window.innerHeight - r.top + GAP}px`; menu.style.top = "auto"; }
  menu.dataset.side = over ? "over" : down ? "below" : "above";
}

/** Fill `select` for `consumer`. `opts`: `auto` (label of an empty first choice), `selected`
 *  (the value it holds, when the caller knows it), `fallback` (tier names to offer until the
 *  gateway has answered), `keepMode` (show only the selected option's mode), `shared` (true:
 *  the friends' and the owner's boxes' models too; "box": the box plugged in here only),
 *  `onopen()` and `onpick(id, select)`. */
export function mount(select, consumer, opts = {}) {
  // The jobs list builds every row again each minute and keeps the old ones, so its new
  // selects are never attached: forgotten here, not only on a models push, or each poll's
  // stayed alive (~1,300 DOM nodes a minute in the hidden cockpit, 2026-11-29). Only one
  // past its first microtask, so a select mounted just before its caller appends it stays.
  for (const old of mounted) if (old.settled && !old.select.isConnected) forget(old);
  const m = { select, consumer, opts, id: ++serial, rows: [], query: "", open: false };
  mounted.add(m);
  select.onchange = () => opts.onpick && opts.onpick(select.value, select);
  paint(m);
  // A caller appends the select after mounting it (the jobs list): the button joins it then.
  queueMicrotask(() => { m.settled = true; adopt(m); });
}

function forget(m) {
  if (m.open) close(m, false);
  mounted.delete(m);
}

export function feedModels(choices, ceiling) {
  store = choices || {};
  limit = ceiling && Array.isArray(ceiling.choices) ? ceiling : null;
  for (const m of mounted) {
    // A repainted panel (the jobs list) leaves its old selects behind: forget them.
    if (!m.select.isConnected) forget(m);
    else paint(m);
  }
}

/** The friends' models for the pickers that mount with `shared: true`. A list equal to the
 *  one shown repaints nothing, so an open menu is not rebuilt under the pointer. */
export function feedShared(options, truth) {
  const next = Array.isArray(options) ? options : [];
  // No `truth` (a failed read, an older gateway) keeps what was known: a blank would say nothing.
  const words = truth && typeof truth === "object" ? truth : now;
  if (JSON.stringify([next, words]) === JSON.stringify([shared, now])) return;
  shared = next;
  now = words;
  for (const m of mounted) if (m.opts.shared && m.select.isConnected) paint(m);
}

// The gateway's box poll (gpu.state `box_now`) sent last, so a frame that only repeats it, sent
// for another reason, does not undo a fresher answer the menu fetched meanwhile.
let polled = "";
/** What each plugged-in box has loaded, from the gateway's 30 s poll: merged over what is known. */
export function feedBoxNow(truth) {
  if (!truth || typeof truth !== "object" || JSON.stringify(truth) === polled) return;
  polled = JSON.stringify(truth);
  now = { ...now, ...truth };
  for (const m of mounted) if (m.select.isConnected) refresh(m);
}
