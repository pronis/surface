/* The one model picker. The header, the Coder's two menus, the Background panel's per-job
   menu and the Morning page's are all this: `mount(select, consumer, {...})` fills a
   <select> from the options the gateway sent for that consumer (src/hai_surface/choices.py),
   and keeps it filled when a fresh list arrives.

     <- CUSTOM models.list  {choices: {header|planner|coder|jobs|morning:
                                         {options:[{id,label,kind,group,hint,disabled}], selected}}}

   An option's id says what picking it does: `local:<path>`, `cloud:<purpose>`, `tier:<name>`,
   or the header's `none` / `on-demand`. What a pick does is the caller's `onpick`; this module
   draws and never sends. `feedModels` is called by app.js on every models.list. Every value is
   untrusted network input, so nothing here uses innerHTML. */

let store = {};
const mounted = new Set();
// The subscription first for the Coder, as it always was; the header lists the models it
// can load before the lanes that leave the box.
const ORDER = { header: ["local", "cloud", "subscription"], morning: ["local", "subscription", "cloud"] };
const DEFAULT_ORDER = ["subscription", "local", "cloud"];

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
  const order = ORDER[consumer] || DEFAULT_ORDER;
  for (const o of listed) {
    const option = node("option", o.label);
    option.value = o.id;
    if (o.hint) option.title = o.hint;
    if (o.disabled) option.disabled = true;
    if (o.group === "power" || o.disabled) { select.append(option); continue; }
    (groups[o.group] ||= []).push(option);
  }
  for (const name of order) {
    if (!groups[name]) continue;
    const box = node("optgroup");
    box.label = name;
    box.append(...groups[name]);
    select.append(box);
  }
  // A job's tier the catalogue no longer lists still shows, so the menu never lies about its file.
  const want = opts.selected !== undefined ? opts.selected : ((entry && entry.selected) || held);
  if (want && ![...select.options].some((o) => o.value === want)) {
    const gone = node("option", tierName(want));
    gone.value = want;
    select.append(gone);
  }
  select.value = want || "";
}

/** Fill `select` for `consumer`. `opts`: `auto` (label of an empty first choice), `selected`
 *  (the value it holds, when the caller knows it), `fallback` (tier names to offer until the
 *  gateway has answered) and `onpick(id, select)`. */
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
