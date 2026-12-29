/* Clearance: the models this computer and the boxes plugged in here hold, which kinds of work
   each may be given, the coding rate measured for it, the benches queued to measure more, a
   model's verdict on the whole fleet, and removing a model. Owns the DOM inside #board-clearance,
   in the Local model panel. The rules live in the composition (capabilities.py, clearance.py,
   clearance_bench.py, estimate.py); the gateway spawns them and lists the models itself
   (src/surface/clearance.py), so this file only asks and shows. A row's id is qualified:
   local/<gguf stem> or box/<box>/<catalogue id>.

     -> {"type":"clearance"}
     -> {"type":"clearance.set", model, kinds:[kind]}              one switch (or "use this")
     -> {"type":"clearance.reset", model}                         back to the default
     -> {"type":"clearance.cost", bench:[catalogue id], tasks}    what a benchmark costs
     -> {"type":"clearance.queue", bench, at, box, tasks}
     -> {"type":"clearance.cancel", stamp}
     -> {"type":"clearance.remove", model}                        delete it: the second press only
     -> {"type":"clearance.estimate.cost", model}                 model: reason | cheap | local | box/<box>/<id>
     -> {"type":"clearance.estimate.start", model}
     <- CUSTOM clearance.state {kinds,
          models:{id:{name, label, where, loaded, size_bytes, chat, kinds, source, params_b, outclassed,
                      measured:{setups, verdict, suggested}|null}},
          runs:[{stamp, state, start, box, models, tasks}],
          estimate:{state:none}|{state:running|done|failed, stamp, model, finished, step, verdict,
                                 proposals:{id:{kinds, keep, why}},
                                 research:{id:{ok, digest, claims:[{text, url}]}|{ok:false, error}}, error}|null,
          errors:{runs, kinds, rates, boxes, estimate}, error?, done?, models_costed?, judged?, started?}
        (every write answers with the state read back)

   Every value is untrusted: textContent only, never innerHTML. */

import { $ } from "./model.js";
import { link, sendQuiet } from "./wire.js";
import { seam } from "./seam.js";

const NEEDED_RUNS = 20;
const SOURCE_WORDS = {
  yours: "set by you",
  table: "built-in table",
  size: "by its size (each kind needs a smallest size)",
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

const ui = {
  data: null, ticked: new Set(), at: "", tasks: 20, bench: null, note: "",
  judge: "cheap", judgeCost: null, judgeAsk: false, starting: null, armed: null,
  removing: null, refused: null,  // the remove sent and awaiting its answer; {id, text} of the last refused one
  open: new Set(),  // the judge's folds the owner opened, kept across the re-render each answer causes
};
const ARM_REMOVE_MS = 5000;
const ARM_JUDGE_MS = 8000;
const timers = { remove: 0, judge: 0 };

const ask = () => sendQuiet({ type: "clearance" });
/** Asked on every (re)connect: the page holds none of this connection's state, and a remove
    sent on the dropped one gets no answer here. */
export const askClearance = () => { ui.removing = null; ask(); };
const bareId = (id) => id.split("/").slice(2).join("/");
const rows = () => (ui.data ? Object.entries(ui.data.models).map(([id, row]) => ({ ...row, id })) : []);
const boxRows = () => rows().filter((m) => m.where !== "this computer" && m.chat !== false);

function send(message) {
  if (!link.isOpen()) {
    ui.note = "the gateway is not connected";
    return render();
  }
  link.send(message);
}

export function clearanceState(value) {
  ui.note = value.error ? value.error : "";
  if (value.models) ui.data = value;
  ui.armed = null;
  clearTimeout(timers.remove);
  if (ui.removing && (value.error || value.done)) {
    ui.refused = value.error ? { id: ui.removing, text: value.error } : null;
    ui.removing = null;
  }
  if (value.models_costed && value.done && !value.error) {
    ui.bench = { key: benchKey(value.models_costed, ui.tasks), ...value.done };
  } else if (value.judged && value.done && !value.error) {
    ui.judgeCost = { model: value.judged, ...value.done };
    ui.judgeAsk = false;
    clearTimeout(timers.judge);
    timers.judge = setTimeout(disarmJudge, ARM_JUDGE_MS);
  } else if (value.started && value.done && !value.error) {
    ui.starting = value.done.stamp;
  } else if (value.done && value.done.stamp && !value.error) {
    ui.note = `queued: run ${value.done.stamp}`;
    ui.bench = null;
    ui.ticked.clear();
  } else if (value.done && value.done.removed && !value.error) {
    ui.ticked.delete(value.done.removed);
    ui.note = `removed ${value.done.removed}`;
  }
  if (value.error) {
    ui.judgeAsk = false;
    if (value.judged || value.started) disarmJudge(true);
  }
  render();
}

function disarmJudge(quiet) {
  ui.judgeCost = null;
  ui.judgeAsk = false;
  clearTimeout(timers.judge);
  if (!quiet) render();
}

const benchKey = (ids, tasks) => `${[...ids].sort().join("|")}#${tasks}`;
const tickedBench = () => boxRows().filter((m) => ui.ticked.has(m.id));
const currentKey = () => benchKey(tickedBench().map((m) => bareId(m.id)), ui.tasks);

/** "agent/told: 8/11 (73%), needs 20 runs to judge" for one setup and kind. */
export function rateLine(setup, kind, cell) {
  const pct = cell.runs ? Math.round((100 * cell.passes) / cell.runs) : 0;
  const base = `${setup}, ${kind}: ${cell.passes}/${cell.runs} (${pct}%)`;
  return cell.runs >= NEEDED_RUNS ? base : `${base}, needs ${NEEDED_RUNS} runs to judge`;
}

const gb = (bytes) => (typeof bytes === "number" ? `${(bytes / 1e9).toFixed(1)} GB` : "size unknown");
const placeOf = (m) => (m.where === "this computer" ? "this computer" : `the ${m.where}`);

/** What the second press of a model's remove button will do, said before it does it. */
export function armedText(m) {
  const base = `press again to delete ${m.label} (${gb(m.size_bytes)}) from ${placeOf(m)}`;
  return m.loaded ? `${base}; it is running, so this will be refused` : base;
}

function removeButton(m) {
  const armed = ui.armed === m.id;
  const removing = ui.removing === m.id;
  const button = node("button", `clearance-remove${armed ? " armed" : ""}`,
    removing ? "removing… (it waits for the request the box is answering)" : armed ? armedText(m) : "remove");
  button.dataset.remove = m.id;
  button.disabled = removing;
  button.onclick = () => {
    if (ui.armed === m.id) {
      clearTimeout(timers.remove);
      ui.removing = m.id;
      ui.armed = null;
      send({ type: "clearance.remove", model: m.id });
      render();
      return;
    }
    ui.armed = m.id;
    clearTimeout(timers.remove);
    timers.remove = setTimeout(() => { ui.armed = null; render(); }, ARM_REMOVE_MS);
    render();
  };
  return button;
}

function benchTick(m) {
  const label = node("label", "clearance-kind clearance-bench-tick", "");
  const tick = document.createElement("input");
  tick.type = "checkbox";
  tick.dataset.bench = m.id;
  const onBox = m.where !== "this computer";
  tick.checked = onBox && ui.ticked.has(m.id);
  tick.disabled = !onBox;
  label.title = onBox ? "include this model in the benchmark"
    : "the benchmark runs on a model box; this model is on this computer";
  tick.onchange = () => {
    if (tick.checked) ui.ticked.add(m.id);
    else ui.ticked.delete(m.id);
    render();
  };
  label.append(tick, node("span", null, "benchmark"));
  return label;
}

/** A fold that stays open across re-renders once the owner opened it. */
function fold(cls, key, summary) {
  const box = node("details", cls);
  box.open = ui.open.has(key);
  box.ontoggle = () => (box.open ? ui.open.add(key) : ui.open.delete(key));
  const head = node("summary");
  head.append(...summary);
  box.append(head);
  return box;
}

function sourceLink(url) {
  let host = url;
  try { host = new URL(url).hostname.replace(/^www\./, ""); } catch { return null; }
  if (!/^https?:\/\//i.test(url)) return null;
  const a = node("a", "clearance-source-link", host);
  a.href = url;
  a.title = url;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

/** The judge's word on one model, folded: the suggestion on the line, its reason and the web
    research behind it inside. */
function proposalLine(m) {
  const est = ui.data.estimate;
  const got = est && est.state === "done" && est.proposals && est.proposals[m.id];
  if (!got || !Array.isArray(got.kinds)) return null;
  const said = `suggested: ${got.kinds.length ? got.kinds.join(", ") : "nothing"} · ${got.keep ? "keep" : "could be removed"}`;
  const parts = [node("span", null, said)];
  const same = got.kinds.length === m.kinds.length && got.kinds.every((k) => m.kinds.includes(k));
  if (!same) {
    const use = node("button", "clearance-use", "use this");
    use.onclick = (e) => {
      e.preventDefault();  // a button inside <summary> would also open the fold
      send({ type: "clearance.set", model: m.id, kinds: got.kinds });
    };
    parts.push(" ", use);
  }
  const box = fold("trust-line clearance-suggest", `model:${m.id}`, parts);
  if (got.why) box.append(node("p", "clearance-why", got.why));
  const found = est.research && est.research[m.id];
  if (found && found.ok && found.digest) {
    box.append(node("p", "clearance-found", `On the web: ${found.digest}`));
    const urls = [...new Set((found.claims || []).map((c) => c && c.url).filter(Boolean))];
    const links = urls.map(sourceLink).filter(Boolean);
    if (links.length) {
      const where = node("p", "clearance-sources", "sources: ");
      links.forEach((a, i) => where.append(...(i ? [", ", a] : [a])));
      box.append(where);
    }
  } else if (found && !found.ok) {
    box.append(node("p", "clearance-found", `The web research failed: ${found.error || "no reason given"}`));
  }
  return box;
}

function modelRow(m) {
  const box = node("div", "clearance-model");
  box.dataset.model = m.id;
  const head = node("div", "clearance-head");
  const name = node("strong", "clearance-name", m.label);
  name.title = m.name;
  head.append(name, node("span", "trust-line clearance-where",
    `${m.where}${m.loaded ? ", running" : ""}${m.params_b ? `, ${m.params_b}B` : ""}${m.chat === false ? ", not a chat model" : ""}`),
    (() => { const c = node("span", "clearance-controls"); c.append(...(m.chat === false ? [] : [benchTick(m)]), removeButton(m)); return c; })());
  box.append(head);
  if (ui.refused && ui.refused.id === m.id) box.append(node("p", "trust-line clearance-refused", ui.refused.text));
  if (m.chat === false) return box;  // speech, image, music: status and remove only, no kinds of work
  const switches = node("div", "clearance-kinds");
  for (const kind of ui.data.kinds) {
    const label = node("label", "clearance-kind");
    label.title = KIND_HINTS[kind] || kind;
    const on = document.createElement("input");
    on.type = "checkbox";
    on.checked = m.kinds.includes(kind);
    on.dataset.kind = kind;
    on.onchange = () => {
      const next = ui.data.kinds.filter((k) => (k === kind ? on.checked : m.kinds.includes(k)));
      send({ type: "clearance.set", model: m.id, kinds: next });
    };
    label.append(on, node("span", null, kind));
    switches.append(label);
  }
  box.append(switches);
  const source = node("div", "trust-line clearance-source", SOURCE_WORDS[m.source] || String(m.source));
  source.dataset.source = m.source;
  if (m.source === "yours") {
    const reset = node("button", "clearance-reset", "reset to default");
    reset.onclick = () => send({ type: "clearance.reset", model: m.id });
    source.append(" ", reset);
  }
  box.append(source);
  if (!m.kinds.length) {
    box.append(node("div", "trust-line clearance-nojob", "cleared for nothing: it has no job here"));
  } else if (m.outclassed) {
    box.append(node("div", "trust-line clearance-outclassed",
      "a bigger model you have does all of this; it is only a fallback"));
  }
  if (m.measured) {
    for (const [setup, kinds] of Object.entries(m.measured.setups)) {
      for (const [kind, cell] of Object.entries(kinds)) {
        box.append(node("div", "trust-line clearance-rate", rateLine(setup, kind, cell)));
      }
    }
    if (m.measured.verdict) box.append(node("div", "trust-line clearance-verdict", m.measured.verdict));
  }
  const proposal = proposalLine(m);
  if (proposal) box.append(proposal);
  return box;
}

const JUDGE_TITLE = "a model researches each of your models on the web, then says which kinds of work each fits "
  + "and what your hardware and models can and cannot do; nothing changes until you apply it";

function judgeCostWords(c) {
  const money = c.cloud && c.reserve_usd != null ? `, up to $${c.reserve_usd} (cloud)` : "";
  return `press again: ${c.calls} calls${money}, about ${c.minutes} min`;
}

function estimatorBar() {
  const est = ui.data.estimate;
  const bar = node("div", "clearance-bar clearance-judge");
  const running = (est && est.state === "running") || (ui.starting && !(est && est.stamp === ui.starting));
  const pick = document.createElement("select");
  pick.id = "judge-model";
  pick.title = "the model that judges";
  const options = [["cheap", "DeepSeek V4.1 Flash (cloud)"], ["reason", "DeepSeek V4 Pro (cloud)"],
    // Only a box model already running: picking another would load it and evict the one in use.
    ...boxRows().filter((m) => m.loaded).map((m) => [m.id, `${m.label} (on ${m.where})`]),
    ["local", "this computer's model"]];
  for (const [value, text] of options) {
    const o = node("option", null, text);
    o.value = value;
    pick.append(o);
  }
  pick.value = options.some(([v]) => v === ui.judge) ? ui.judge : "cheap";
  pick.onchange = () => { ui.judge = pick.value; disarmJudge(); };
  pick.disabled = running;
  const button = document.createElement("button");
  button.id = "judge-button";
  button.title = JUDGE_TITLE;
  const armed = ui.judgeCost && ui.judgeCost.model === ui.judge;
  button.disabled = running || ui.judgeAsk;
  button.classList.toggle("armed", Boolean(armed));
  if (running) button.textContent = `judging: ${(est && est.step) || "starting"}`;
  else if (ui.judgeAsk) button.textContent = "asking the cost…";
  else button.textContent = armed ? judgeCostWords(ui.judgeCost) : "Judge my models";
  button.onclick = () => {
    if (armed) {
      const model = ui.judge;
      disarmJudge(true);
      send({ type: "clearance.estimate.start", model });
    } else {
      ui.judgeAsk = true;
      send({ type: "clearance.estimate.cost", model: ui.judge });
      render();
    }
  };
  bar.append(button, pick);
  if (est && est.state === "failed") {
    bar.append(node("div", "trust-line clearance-note", `the judgement failed: ${est.error || "no reason given"}`));
  }
  return bar;
}

function verdictBlock() {
  const est = ui.data.estimate;
  if (!est || est.state !== "done") return null;
  // The first sentence on the line, the rest folded: each model's own reasons sit under its row.
  const text = String(est.verdict || "");
  const cut = text.search(/[.!?]\s/);
  const first = cut < 0 ? text : text.slice(0, cut + 1);
  const rest = cut < 0 ? "" : text.slice(cut + 2).trim();
  const box = node("div", "clearance-verdict-box");
  if (rest) {
    const more = fold("clearance-verdict-fold", `verdict:${est.stamp}`, [node("span", "clearance-fleet-verdict", first)]);
    more.append(node("p", "clearance-fleet-rest", rest));
    box.append(more);
  } else {
    box.append(node("p", "clearance-fleet-verdict", first));
  }
  box.append(node("div", "trust-line", `judged by ${est.model} at ${est.finished}`));
  return box;
}

const BENCH_TITLE = "A model is cleared for code by its size until you measure it. The benchmark gives a model a "
  + "fixed set of coding tasks and counts how many it passes. It runs only at the start time you choose, "
  + "and only when the box is idle. While it runs it pushes other people's work out of the box's cache, "
  + "so pick a quiet hour. A 35B model takes about 5 hours.";

function benchBar() {
  const sec = node("div", "clearance-bar clearance-bench");
  sec.title = BENCH_TITLE;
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
  const cost = node("button", null, "Cost");
  cost.id = "clearance-cost";
  cost.title = "what this benchmark would take; Queue unlocks after you have seen it";
  const picked = tickedBench();
  const boxes = new Set(picked.map((m) => m.where));
  cost.disabled = !picked.length || boxes.size > 1;
  cost.onclick = () => send({ type: "clearance.cost", bench: picked.map((m) => bareId(m.id)), tasks: ui.tasks });
  const queue = node("button", null, "Queue");
  queue.id = "clearance-queue";
  queue.onclick = () => send({
    type: "clearance.queue", bench: picked.map((m) => bareId(m.id)), at: ui.at, box: picked[0].where, tasks: ui.tasks,
  });
  sec.append(at, tasks, cost, queue);
  if (!boxRows().length) sec.append(node("div", "trust-line", "no model box is plugged in, so there is nothing to benchmark"));
  if (boxes.size > 1) sec.append(node("div", "trust-line", "tick models from one box at a time"));
  sec.append(node("div", "trust-line clearance-cost", costText()));
  ui.queueButton = queue;
  syncQueue();
  return sec;
}

const fresh = () => ui.bench && ui.bench.key === currentKey();

function syncQueue() {
  if (ui.queueButton) ui.queueButton.disabled = !(fresh() && ui.at);
}

function costText() {
  if (!fresh()) return "Press Cost first: Queue unlocks once you have seen what this benchmark costs.";
  const e = ui.bench;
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

/** One line per model box: what it is running now, read off the rows (this computer's model is
    the line above, in the snapshot). */
function boxLines() {
  const boxes = new Map();
  for (const m of rows()) {
    if (m.where === "this computer") continue;
    if (!boxes.has(m.where)) boxes.set(m.where, []);
    if (m.loaded) boxes.get(m.where).push(m.label);
  }
  return [...boxes].map(([box, running]) => node("p", "lede clearance-box-line",
    `${box}: ${running.length ? running.join(", ") : "no model running"}`));
}

function render() {
  const root = $("board-clearance");
  if (!root) return;
  root.replaceChildren();
  root.append(node("h3", null, "What each model may do"));
  if (ui.note) root.append(node("div", "trust-line clearance-note", ui.note));
  if (!ui.data) {
    root.append(node("div", "trust-line", "reading the model rules…"));
    return;
  }
  root.prepend(...boxLines());
  root.append(estimatorBar());
  const verdict = verdictBlock();
  if (verdict) root.append(verdict);
  root.append(benchBar());
  for (const [what, text] of Object.entries(ui.data.errors || {})) {
    root.append(node("div", "trust-line clearance-note", `${what} could not be read: ${text}`));
  }
  root.append(node("div", "trust-line",
    "A switch decides which kinds of work this model is given. Until you set one yourself, a rule "
    + "decides, and the line under each model says which."));
  for (const m of rows()) root.append(modelRow(m));
  root.append(runsSection());
}

export function initClearance() {
  render();
  // Runs move on their own; asked again each minute (every 15 s while a judgement runs), unless a
  // field here has the focus.
  let tick = 0;
  setInterval(() => {
    const root = $("board-clearance");
    const est = ui.data && ui.data.estimate;
    tick += 1;
    if (root && !root.contains(document.activeElement) && ((est && est.state === "running") || tick % 4 === 0)) ask();
  }, 15000);
}

seam.socket.on("clearance.state", clearanceState);
