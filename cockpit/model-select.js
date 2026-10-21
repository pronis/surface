/* The one model picker. The header, the Coder's two menus, the Background panel's per-job
   menu and the Morning page's are all this: `mount(select, consumer, {...})` fills a
   <select> from the options the gateway sent for that consumer (src/hai_surface/choices.py),
   and keeps it filled when a fresh list arrives. The options are models; one a picker
   cannot run is left out by the gateway, never greyed. `keepMode` narrows the list to the
   selected option's `mode` (a job keeps the mode its tier has).

     <- CUSTOM models.list  {choices: {header|planner|coder|jobs|morning:
                                         {options:[{id,label,kind,group,hint,mode,modes}], selected}}}

   An option's id says what picking it does: `tier:<name>`, or the header's `none` /
   `on-demand`. What a pick does is the caller's `onpick`; this module
   draws and never sends. `feedModels` is called by app.js on every models.list. Every value is
   untrusted network input, so nothing here uses innerHTML. */

let store = {};
const mounted = new Set();
// One order everywhere, the subscription always last (the owner, 2026-10-21).
const ORDER = ["local", "cloud", "subscription"];

export const tierName = (id) => (id.startsWith("tier:") ? id.slice(5) : id);

const node = (tag, text) => {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  return el;
};

function paint(m) {
  const { select, consumer, opts } = m;
  const entry = store[consumer];
  const listed = entry ? entry.options : (opts.fallback || []).map((id) => ({
    id: "tier:" + id, label: id, group: "cloud", kind: "cloud",
  }));
  const held = select.value;
  select.replaceChildren();
  if (opts.auto) {
    const auto = node("option", opts.auto);
    auto.value = "";
    select.append(auto);
  }
  if (!entry && !opts.fallback) {
    select.append(node("option", "model…"));
    return;
  }
  const groups = {};
  const want = opts.selected !== undefined ? opts.selected : ((entry && entry.selected) || held);
  const current = opts.keepMode && listed.find((o) => o.id === want);
  for (const o of listed) {
    if (current && current.mode && o.mode && o.mode !== current.mode) continue;
    const option = node("option", o.label);
    option.value = o.id;
    if (o.hint) option.title = o.hint;
    if (o.group === "power") { select.append(option); continue; }
    (groups[o.group] ||= []).push(option);
  }
  for (const name of ORDER) {
    if (!groups[name]) continue;
    const box = node("optgroup");
    box.label = name;
    box.append(...groups[name]);
    select.append(box);
  }
  // A job's tier the catalogue no longer lists still shows, so the menu never lies about its file.
  if (want && ![...select.options].some((o) => o.value === want)) {
    const gone = node("option", tierName(want));
    gone.value = want;
    select.append(gone);
  }
  select.value = want || "";
}

/** Fill `select` for `consumer`. `opts`: `auto` (label of an empty first choice), `selected`
 *  (the value it holds, when the caller knows it), `fallback` (tier names to offer until the
 *  gateway has answered), `keepMode` (show only the selected option's mode) and
 *  `onpick(id, select)`. */
export function mount(select, consumer, opts = {}) {
  const m = { select, consumer, opts };
  mounted.add(m);
  select.onchange = () => opts.onpick && opts.onpick(select.value, select);
  paint(m);
}

export function feedModels(choices) {
  store = choices || {};
  for (const m of mounted) {
    // A repainted panel (the jobs list) leaves its old selects behind: forget them.
    if (!m.select.isConnected) mounted.delete(m);
    else paint(m);
  }
}
