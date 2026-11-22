/* Clearance: which kinds of work each model may be given, the coding rate measured for it, and
   the benches queued to measure more. Owns the DOM inside #board-clearance, in the Local model
   panel. The rules live in hai-os (capabilities.py, clearance.py, clearance_bench.py); the
   gateway spawns them (src/hai_surface/clearance.py), so this file only asks and shows.

     -> {"type":"clearance", models:[id]}
     -> {"type":"clearance.set", model, kinds:[kind], models}     one switch
     -> {"type":"clearance.reset", model, models}                 back to the default
     -> {"type":"clearance.cost", bench:[catalogue id], tasks, models}
     -> {"type":"clearance.queue", bench, at, box, tasks, models}
     -> {"type":"clearance.cancel", stamp, models}
     <- CUSTOM clearance.state {kinds, models:{id:{kinds, source, measured:{setups, verdict, suggested}|null}},
                                runs:[{stamp, state, start, box, models, tasks}], errors:{runs, kinds, rates},
                                error?, done?, models_costed?} (every write answers with the state read back)

   The model ids come from the model picker's own lists (app.js hands both over), so asking
   never wakes a model. Every value is untrusted: textContent only, never innerHTML. */

import { $ } from "./model.js";
import { link, sendQuiet } from "./wire.js";

const NEEDED_RUNS = 20;
const SOURCE_WORDS = {
  yours: "set by you",
  table: "built-in table",
  size: "by size (24B or more codes)",
  default: "default: everything but code",
};
const KIND_HINTS = {
  code: "writing and changing code",
  research: "looking things up and summarising them",
  reasoning: "long problems that need thinking",
  human: "talking with you",
  memory: "remembering and sorting facts",
};

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

const ui = { local: [], box: [], data: null, ticked: new Set(), at: "", tasks: 20, estimate: null, note: "" };

/** A GGUF's key in hai-context's table: the file name without its extension. */
const stem = (path) => path.split("/").pop().replace(/\.gguf$/i, "");

/** The Local model picker's own lists: this computer's files, and the owner's model boxes. */
export function clearanceFeed(name, value) {
  const before = JSON.stringify([ui.local, ui.box]);
  if (name === "models") {
    const options = (value.choices && value.choices.header && value.choices.header.options) || [];
    ui.local = options.filter((o) => o.kind === "local" && /^local:/.test(o.id))
      .map((o) => ({ id: stem(o.id.slice(6)), label: o.label || stem(o.id.slice(6)) }));
  } else if (name === "shared" && !value.error) {
    ui.box = (value.options || []).filter((o) => o.kind === "box" && /^box\/[^/]+\/.+/.test(o.id))
      .map((o) => {
        const [, box, ...rest] = o.id.split("/");
        return { id: rest.join("/"), label: o.label || rest.join("/"), box };
      });
  } else {
    return;
  }
  if (JSON.stringify([ui.local, ui.box]) !== before) ask();
}

const listed = () => [...new Set([...ui.local, ...ui.box].map((m) => m.id))];
const ask = () => sendQuiet({ type: "clearance", models: listed() });

function send(message) {
  if (!link.isOpen()) {
    ui.note = "the gateway is not connected";
    return render();
  }
  link.send({ ...message, models: listed() });
}

export function clearanceState(value) {
  ui.note = value.error ? value.error : "";
  if (value.models) ui.data = value;
  if (value.models_costed && value.done && !value.error) {
    ui.estimate = { key: estimateKey(value.models_costed, ui.tasks), ...value.done };
  } else if (value.done && value.done.stamp && !value.error) {
    ui.note = `queued: run ${value.done.stamp}`;
    ui.estimate = null;
    ui.ticked.clear();
  }
  render();
}

const estimateKey = (ids, tasks) => `${[...ids].sort().join("|")}#${tasks}`;
const tickedBench = () => ui.box.filter((m) => ui.ticked.has(m.id));
const currentKey = () => estimateKey(tickedBench().map((m) => m.id), ui.tasks);

/** "agent/told: 8/11 (73%), needs 20 runs to judge" for one setup and kind. */
export function rateLine(setup, kind, cell) {
  const pct = cell.runs ? Math.round((100 * cell.passes) / cell.runs) : 0;
  const base = `${setup}, ${kind}: ${cell.passes}/${cell.runs} (${pct}%)`;
  return cell.runs >= NEEDED_RUNS ? base : `${base}, needs ${NEEDED_RUNS} runs to judge`;
}

function modelRow(m) {
  const row = ui.data.models[m.id];
  const box = node("div", "clearance-model");
  const head = node("div", "clearance-head");
  head.append(node("strong", "clearance-name", m.label));
  box.append(head);
  if (!row) {
    box.append(node("div", "trust-line", "no answer for this model yet"));
    return box;
  }
  const switches = node("div", "clearance-kinds");
  for (const kind of ui.data.kinds) {
    const label = node("label", "clearance-kind");
    label.title = KIND_HINTS[kind] || kind;
    const on = document.createElement("input");
    on.type = "checkbox";
    on.checked = row.kinds.includes(kind);
    on.dataset.kind = kind;
    on.onchange = () => {
      const next = ui.data.kinds.filter((k) => (k === kind ? on.checked : row.kinds.includes(k)));
      send({ type: "clearance.set", model: m.id, kinds: next });
    };
    label.append(on, node("span", null, kind));
    switches.append(label);
  }
  box.append(switches);
  const source = node("div", "trust-line clearance-source", SOURCE_WORDS[row.source] || String(row.source));
  source.dataset.source = row.source;
  if (row.source === "yours") {
    const reset = node("button", "clearance-reset", "reset to default");
    reset.onclick = () => send({ type: "clearance.reset", model: m.id });
    source.append(" ", reset);
  }
  box.append(source);
  if (row.measured) {
    for (const [setup, kinds] of Object.entries(row.measured.setups)) {
      for (const [kind, cell] of Object.entries(kinds)) {
        box.append(node("div", "trust-line clearance-rate", rateLine(setup, kind, cell)));
      }
    }
    if (row.measured.verdict) box.append(node("div", "trust-line clearance-verdict", row.measured.verdict));
  }
  return box;
}

function benchSection() {
  const sec = node("div", "clearance-bench");
  sec.append(node("h3", null, "Benchmark coding"));
  sec.append(node("div", "trust-line",
    "A model is cleared for code by its size until you measure it. The benchmark gives a model a "
    + "fixed set of coding tasks and counts how many it passes. It runs only at the start time you "
    + "choose, and only when the box is idle. While it runs it pushes other people's work out of the "
    + "box's cache, so pick a quiet hour. A 35B model takes about 5 hours."));
  if (!ui.box.length) {
    sec.append(node("div", "trust-line", "no model box is plugged in, so there is nothing to benchmark"));
  }
  for (const m of ui.box) {
    const label = node("label", "clearance-kind");
    const tick = document.createElement("input");
    tick.type = "checkbox";
    tick.checked = ui.ticked.has(m.id);
    tick.dataset.bench = m.id;
    tick.onchange = () => {
      if (tick.checked) ui.ticked.add(m.id);
      else ui.ticked.delete(m.id);
      render();
    };
    label.append(tick, node("span", null, `${m.label} (on ${m.box})`));
    sec.append(label);
  }
  const form = node("div", "clearance-form");
  const at = document.createElement("input");
  at.type = "text";
  at.id = "clearance-at";
  at.placeholder = "start at, e.g. 02:00";
  at.value = ui.at;
  at.oninput = () => { ui.at = at.value.trim(); syncQueue(); };
  const tasks = document.createElement("input");
  tasks.type = "number";
  tasks.id = "clearance-tasks";
  tasks.min = "1";
  tasks.max = "200";
  tasks.value = String(ui.tasks);
  tasks.title = "tasks per model";
  tasks.onchange = () => { ui.tasks = Number(tasks.value) || 20; render(); };
  const estimate = node("button", null, "Estimate");
  estimate.id = "clearance-estimate";
  const picked = tickedBench();
  const boxes = new Set(picked.map((m) => m.box));
  estimate.disabled = !picked.length || boxes.size > 1;
  estimate.onclick = () => send({ type: "clearance.cost", bench: picked.map((m) => m.id), tasks: ui.tasks });
  const queue = node("button", null, "Queue");
  queue.id = "clearance-queue";
  queue.onclick = () => send({
    type: "clearance.queue", bench: picked.map((m) => m.id), at: ui.at, box: picked[0].box, tasks: ui.tasks,
  });
  form.append(at, tasks, estimate, queue);
  sec.append(form);
  if (boxes.size > 1) sec.append(node("div", "trust-line", "tick models from one box at a time"));
  sec.append(node("div", "trust-line clearance-estimate", estimateText()));
  sec.dataset.queueButton = "clearance-queue";
  ui.queueButton = queue;
  syncQueue();
  return sec;
}

const fresh = () => ui.estimate && ui.estimate.key === currentKey();

function syncQueue() {
  if (ui.queueButton) ui.queueButton.disabled = !(fresh() && ui.at);
}

function estimateText() {
  if (!fresh()) return "Press Estimate first: Queue unlocks once you have seen what this bench costs.";
  const e = ui.estimate;
  const parts = [`${e.tasks} tasks x ${e.repeats} repeats = ${e.cells} runs, about ${e.hours} hours`];
  if (e.tasks_requested > e.tasks) parts.push(`(you asked for ${e.tasks_requested}, only ${e.tasks_available} exist)`);
  const absent = (e.absent || []).join("; ");
  return absent ? `${parts.join(" ")}. Not measured: ${absent}` : parts.join(" ");
}

function runsSection() {
  const sec = node("div", "clearance-runs");
  sec.append(node("h3", null, "Benchmark runs"));
  const runs = ui.data.runs || [];
  if (!runs.length) sec.append(node("div", "trust-line", "no benchmark has been queued yet"));
  for (const r of runs) {
    const line = node("div", "trust-line clearance-run",
      `${r.stamp}: ${r.state}, starts ${r.start}, on ${r.box}, ${(r.models || []).join(", ")}, ${r.tasks} tasks`);
    if (r.state === "queued" || r.state === "running") {
      const cancel = node("button", "clearance-cancel", "cancel");
      cancel.onclick = () => send({ type: "clearance.cancel", stamp: r.stamp });
      line.append(" ", cancel);
    }
    sec.append(line);
  }
  return sec;
}

function render() {
  const root = $("board-clearance");
  if (!root) return;
  root.replaceChildren();
  root.append(node("h3", null, "What each model may do"));
  root.append(node("div", "trust-line",
    "A switch decides which kinds of work this model is given. Until you set one yourself, a rule "
    + "decides, and the line under each model says which."));
  if (ui.note) root.append(node("div", "trust-line clearance-note", ui.note));
  if (!ui.data) {
    root.append(node("div", "trust-line", "reading the model rules…"));
    return;
  }
  for (const [what, text] of Object.entries(ui.data.errors || {})) {
    root.append(node("div", "trust-line clearance-note", `${what} could not be read: ${text}`));
  }
  for (const m of [...ui.local, ...ui.box.filter((b) => !ui.local.some((l) => l.id === b.id))]) {
    root.append(modelRow(m));
  }
  root.append(benchSection(), runsSection());
}

export function initClearance() {
  render();
  // Runs move on their own; asked again each minute unless a field here has the focus.
  setInterval(() => {
    const root = $("board-clearance");
    if (root && !root.contains(document.activeElement)) ask();
  }, 60000);
}
