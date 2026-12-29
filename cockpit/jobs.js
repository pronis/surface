/* The background jobs panel: every job in the composition's background/jobs.toml,
   switched on or off, the gates it waits for and its cadence floor, plus the
   settings every job shares and the dream jobs' own numbers from dream.toml.
   The list order is the priority: the numbers behind it are never shown, and
   a row dragged by its grip sends the whole new order. This module owns the DOM inside
   `[data-surface="jobs"]` only; app.js holds the socket and hands in `send`.

   Wire shapes (src/surface/jobs.py):
     -> {"type":"jobs"}                                  <- CUSTOM jobs.read  {gates, jobs:[...], dream:{...}}
        a job's `description` ("" when the manifest has none) is the hover help on its name
        a job's `config` ({id, title, focus}) opens through the library editor, not this panel
     -> {"type":"jobs.save","change":{job, enabled?|gates?|min_interval?|start?|priority?|model?|folder?|count?}}
        `model` is one of jobs.read's `tiers`, offered only on a job whose `model` is not null
        `folder` is a path ("" clears it), offered only on a job whose `folder` is not null
        `count` is a whole number ("" clears it), offered only on a job whose `count` is not null
        a job's `running` ({run, since, pid} or null) is set while its child process is alive
     -> {"type":"jobs.save","change":{order:[every job id, first runs first]}}
     -> {"type":"jobs.stop","job":id}                    <- CUSTOM jobs.saved (cockpit principal only)
     -> {"type":"jobs.start","job":id}                   <- CUSTOM jobs.saved (cockpit principal only)
        runs the job now, skipping its gates and floor; its `running` then appears
     -> {"type":"jobs.save","change":{dream:{afk_minutes?|max_coding_sessions?|min_free_gb?|max_load_per_core?|busy_notice_days?|spec_search_every_k?|wrap_timeout_s?}}}
                                                         <- CUSTOM jobs.saved (jobs.read's shape, or {error})
     -> {"type":"jobs.add","job":{id, description?, command|prompt(+model, edits?)|timer, workdir?,
         min_interval?, start?, gates?}, "replace"?:true}  <- CUSTOM jobs.saved (cockpit principal only)
     -> {"type":"jobs.remove","job":id}                  <- CUSTOM jobs.saved (cockpit principal only)
        a job added on this box carries `own` ({kind, command, prompt, workdir, edits}); others null
        jobs.read's `timers` are run by systemd: [{id, timer, description, systemd:{last, next,
        result, armed, running, since}|null, known, own, enabled, every, observer_phase?, off?}]; Run now and Stop act on the timer's service
        a timer with `every` set (git sync) takes jobs.save {job, enabled?|every?}, every out of `timer_every`
        `unlisted` ([{timer, description, next}] or null when systemd did not answer) are the
        timers installed for this user that no job shows; Add sends jobs.add {id, timer}
        `cron` ([{schedule, command}] or null when unreadable) is the user's crontab; its Add opens the form
        `scheduler` is pronis-scheduler.timer's own systemd row (the header line), or null
   Nothing paints ahead of the write: every control shows what the gateway
   read back off disk after saving. The runner reads both files on every pass,
   so a change lands on the next timer fire (at most five minutes).
   Every value is untrusted network input — textContent only, never innerHTML. */

import { mount, tierName } from "./model-select.js";
import { Panel } from "./panel.js";

// app.js sends the first jobs request on every socket open, so this Panel has nothing of its own to ask.
const jobs = new Panel("jobs", { refresh: () => {} });

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

// [key, label, hint, step, min (1 when left out)]; both blocks are dream.toml's [operator.gates].
const GENERAL = [
  ["afk_minutes", "away for (min)", "every job's afk gate: how long you must have been idle", "any"],
  ["max_coding_sessions", "coding sessions at most", "a gated job waits while more coding sessions are at work", 1],
  ["min_free_gb", "memory to spare (GB)", "every job, gated or not, waits until the machine has free what the job used at its peak over its last ten runs, plus this much", "any", 0.5],
  ["max_load_per_core", "load per core at most", "a gated job waits while the machine's 5-minute load average per core is higher", "any", 0.05],
  ["busy_notice_days", "notice after held (days)", "a job held this many days for lack of memory, a calm machine or a model cleared for its kind of work gets one notice in Activity", "any", 0.5],
];
const DREAM = [
  ["spec_search_every_k", "spec search every", "dream ticks", 1],
  ["wrap_timeout_s", "wrap timeout (s)", "anneal wrap", "any"],
];

// What each gate (`runner.check_job_gates`) asks before the job may run; a gate
// that cannot answer counts as a no. Mirrors docs/dreaming.md's gate table.
const GATE_HELP = {
  afk: (v) => `you have been away from the keyboard for at least ${v?.dream?.afk_minutes ?? "?"} minutes, per ActivityWatch (set in General)`,
  change: () => "something new reached the senses queue since the change gate last said yes; the mark is shared, so another job's run can spend it",
  battery: () => "the machine is on mains power, not on battery",
  "signed-in": () => "a login session is open on this machine (loginctl)",
  "soft-budget": () => "today's cloud dollars and tokens are still under the trust dial's daily cap",
};

// `job` is the row: a job with its own change check says what its `change` waits for.
function gateTip(g, on, job) {
  const asks = (g === "change" && job?.change_help) || (GATE_HELP[g]?.(last) ?? `the "${g}" gate says yes`);
  return on ? `Waits until ${asks}.\nClick to stop waiting for it.`
    : `Not waiting for this. Click to make it wait until ${asks}.`;
}

let send = null;
let last = null;
// The job whose Stop (or Remove: "rm:<id>") has been clicked once; the second click sends it.
let armed = null;
// The Add form: null when closed, {} for a new job, the row for an edit.
let editing = null;
// Set when the form sent its job: the next saved answer without an error closes it.
let pending = false;

function until(iso) {
  const t = Date.parse(iso);
  if (!iso || Number.isNaN(t)) return null;
  const s = Math.max(0, (t - Date.now()) / 1000);
  if (s < 90) return `in ${Math.round(s)}s`;
  if (s < 5400) return `in ${Math.round(s / 60)}m`;
  if (s < 129600) return `in ${Math.round(s / 3600)}h`;
  return `in ${Math.round(s / 86400)}d`;
}

function ago(iso) {
  const t = Date.parse(iso);
  if (!iso || Number.isNaN(t)) return null;
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 90) return `${Math.round(s)}s ago`;
  if (s < 5400) return `${Math.round(s / 60)}m ago`;
  if (s < 129600) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

// No "saving…" line: the note sits above the list, so a line coming and going
// with every click jolts the whole panel down and back. A refusal still shows.
function save(change) {
  send({ type: "jobs.save", change });
}

// A text or number input commits on change (blur or Enter), never per key.
function field(value, attrs, commit) {
  const input = node("input");
  Object.assign(input, attrs);
  input.value = value ?? "";
  input.onchange = () => commit(input.value.trim());
  return input;
}

// A job whose manifest says what it does for good (`warns`) is switched on or run by a second
// press of the same control: the first writes that under its row, for a few seconds. The
// second counts only after a pause, so a double click or a held Enter never passes both. The
// number is read from its field: a save's answer does not redraw a row whose field has focus.
const WARN_MS = 8000;
const PAUSE_MS = 1000;
export function pressedTwice(job, row, control) {
  if (!job.warns) return true;
  const number = row.querySelector(".job-count");
  const shown = row.querySelector(".job-warn");
  // A number the save refused still stands in its field, and the job would use another.
  if (number && !number.reportValidity()) {
    shown?.remove();
    return false;
  }
  const count = (number ? number.value : job.count) || countWords(job).default;
  const says = `${job.warns.replace("{count}", count)} Press again to go on.`;
  const now = performance.now();
  if (shown?.control === control && shown.textContent === says) {
    const paused = now - shown.pressed >= PAUSE_MS;
    shown.pressed = now;
    if (paused) shown.remove();
    return paused;
  }
  shown?.remove();
  const line = node("div", "job-warn", says);
  line.setAttribute("role", "status");
  line.control = control;
  line.pressed = now;
  row.append(line);
  setTimeout(() => line.remove(), WARN_MS);
  return false;
}

function jobRow(job, gates, tiers) {
  const row = node("div", "job" + (job.enabled ? "" : " off"));
  row.dataset.job = job.id;
  const head = node("div", "job-head");
  const label = node("label", "job-switch");
  const box = node("input");
  box.type = "checkbox";
  box.checked = job.enabled;
  box.onchange = () => {
    if (box.checked && !pressedTwice(job, row, box)) {
      box.checked = false;
      return;
    }
    save({ job: job.id, enabled: box.checked });
  };
  label.append(box, node("b", null, job.id));
  if (job.description) label.title = job.description;
  const status = node("span", "job-status");
  // `at` is when the runner last *looked* at this job, not when it last ran: a
  // disabled job is still visited every pass, so that time goes on the hover only.
  // The struck-through name already says "disabled", so that skip reason is dropped.
  const when = ago(job.at);
  const ran = ago(job.ran_at);
  const why = job.status === "skipped (disabled)" && !job.enabled ? "" : job.status;
  status.textContent = why === "ran" ? `ran${when ? " " + when : ""}`
    : [why, ran ? `ran ${ran}` : "never ran"].filter(Boolean).join(" · ");
  // The line shortens with an ellipsis in a narrow panel, so the hover carries all of it.
  status.title = `${status.textContent}\n` + (job.status
    ? `runner's last pass over this job${when ? ": " + when : ""}, ${job.status}`
    : "the runner has not passed over this job yet");
  if (job.status === "FAILED") status.classList.add("bad");
  const move = node("span", "job-move");
  move.append(dragGrip(job.id));
  head.append(move);

  // One cell per gate, in the column under its name in the header: a filled dot
  // waits for it. The name is in the button too, shown when the panel is too narrow
  // for the header and read by a screen reader always.
  const cells = node("span", "job-gates job-gate-cells");
  for (const g of gates) {
    const on = job.gates.includes(g);
    const cell = node("button", "job-gate" + (on ? " on" : ""));
    cell.type = "button";
    cell.append(node("span", "job-gate-dot"), node("span", "job-gate-name", g));
    cell.setAttribute("aria-pressed", String(on));
    cell.title = gateTip(g, on, job);
    cell.onclick = () => save({
      job: job.id,
      gates: on ? job.gates.filter((x) => x !== g) : [...job.gates, g],
    });
    cells.append(cell);
  }
  const floor = field(job.min_interval, { type: "text", placeholder: "—", size: 6, className: "job-every",
    title: "run at most once per: 30m, 12h, 7d; empty runs on every pass" },
    (v) => save({ job: job.id, min_interval: v }));
  const start = field(job.start, { type: "text", placeholder: "—", size: 5, className: "job-start",
    title: "not before this time of day, local: 17:00; empty is any time" },
    (v) => save({ job: job.id, start: v }));
  const timing = node("span", "job-when");
  timing.append(pair("every", floor), pair("from", start));
  // "running since" and Stop share the last pass's column, which shortens, so a run
  // never pushes the gate columns out of line.
  const state = node("span", "job-state");
  if (job.running) state.append(runningNote(job));
  state.append(status);
  const end = node("span", "job-actions");
  end.append(runNow(job, row));
  head.classList.add("job-grid");
  head.append(label, cells, timing, state, end);
  row.append(head);
  // Only a job that calls a model gets the picker, and only one that has a count or a
  // folder gets those: on a line of their own, so the columns above stay one line.
  const more = [];
  if (job.model != null) more.push(pair("model", modelPick(job, tiers)));
  if (job.count != null) more.push(countPair(job));
  if (job.folder != null) more.push(folderPair(job));
  if (more.length) {
    const line = node("div", "job-more");
    line.append(...more);
    row.append(line);
  }
  if (job.config) row.append(focusLine(job.config));
  if (job.own) row.append(ownLine(job));
  return row;
}

// The gate names once, above the rows' dots; the words are short so a column stays narrow.
const GATE_SHORT = { battery: "mains", "signed-in": "login", "soft-budget": "budget" };

function columnHead(gates) {
  const head = node("div", "job-grid job-colhead");
  head.setAttribute("aria-hidden", "true");
  const cells = node("span", "job-gate-cells");
  for (const g of gates) {
    const cell = node("span", "job-gate", GATE_SHORT[g] ?? g);
    cell.title = `${g}: waits until ${GATE_HELP[g]?.(last) ?? `the "${g}" gate says yes`}`;
    cells.append(cell);
  }
  const when = node("span", "job-when");
  when.append(node("span", null, "every"), node("span", null, "from"));
  head.append(node("span", "job-move"), node("span", "job-switch", "job"), cells, when,
    node("span", "job-status", "last pass"), node("span", "job-actions"));
  return head;
}

// What a job added on this box runs, on one shortened line; the hover has all of it.
function ownLine(job) {
  const { kind, command, prompt, workdir, edits } = job.own;
  const line = node("div", "job-own");
  const text = kind === "command" ? command : prompt;
  const what = node("code", "job-own-text", text.replace(/\s+/g, " "));
  what.title = text;
  const where = kind === "command" ? `in ${workdir || "~"}`
    : `${edits ? "may change files" : "reads only"} in ${workdir || "~"}`;
  // Edit and Remove end this line, not the one above: there, beside Run now, they ran
  // past the fixed columns at the panel's usual widths.
  const act = node("span", "job-actions");
  act.append(editButton(job), removeButton(job.id));
  line.append(node("span", "job-floor", kind === "command" ? "runs" : "asks"), what,
    node("span", "job-floor", where), act);
  return line;
}

function editButton(job) {
  const btn = node("button", "chip", "Edit");
  btn.type = "button";
  btn.title = "change what this job runs and when";
  btn.onclick = () => openForm(job);
  return btn;
}

// Two clicks, like Stop: the first arms it, the second removes the job from this machine.
function removeButton(id) {
  const key = "rm:" + id;
  const btn = node("button", "chip" + (armed === key ? " bad" : ""),
    armed === key ? "Click again to remove" : "Remove");
  btn.type = "button";
  btn.title = "take this job off this machine's list";
  btn.onclick = () => {
    if (armed !== key) {
      armed = key;
      render(last);
      return;
    }
    armed = null;
    $("jobs-note").textContent = "removing…";
    send({ type: "jobs.remove", job: id });
  };
  return btn;
}

function pair(label, control, after) {
  const box = node("span", "job-pair");
  box.append(node("span", "job-floor", label), control);
  if (after) box.append(node("span", "job-floor", after));
  return box;
}

// The grip drags a row to another place. The other rows slide aside to show where
// it lands, and the drop puts the row there at once, so the answer finds the list
// already in its order and redraws nothing. From the keyboard, the focused grip
// moves its row one place per arrow key (with Shift, to the top or the bottom),
// and the answer moves the rows.
// Pointer events, not HTML drag and drop, which WebKitGTK handles poorly.
// shortcut: the panel does not scroll while dragging; add edge scrolling when a
// list outgrows the panel's height.
let dragging = false;
function dragGrip(id) {
  const grip = node("span", "job-grip", "⠿");
  grip.title = "drag to run it before or after other jobs when several are due";
  grip.tabIndex = 0;
  grip.setAttribute("role", "button");
  grip.setAttribute("aria-label", `move ${id}: up or down arrow, with Shift to the top or the bottom`);
  grip.onkeydown = (event) => {
    const by = { ArrowUp: -1, ArrowDown: 1 }[event.key];
    if (!by) return;
    event.preventDefault();
    // Read off the list at press time: a drop moves the rows before its answer comes back.
    const order = [...grip.closest(".jobs").querySelectorAll(":scope > .job")].map((r) => r.dataset.job);
    const at = order.indexOf(id);
    if (at < 0 || at + by < 0 || at + by >= order.length) return;
    if (event.shiftKey) {
      order.splice(at, 1);
      if (by < 0) order.unshift(id);
      else order.push(id);
    } else {
      [order[at], order[at + by]] = [order[at + by], order[at]];
    }
    save({ order });
  };
  grip.onpointerdown = (down) => {
    if (down.button !== 0) return;
    down.preventDefault();
    const row = grip.closest(".job"), list = row.parentElement;
    const rows = [...list.querySelectorAll(":scope > .job")];
    const others = rows.filter((r) => r !== row);
    const mids = others.map((r) => { const b = r.getBoundingClientRect(); return (b.top + b.bottom) / 2; });
    const step = row.getBoundingClientRect().height + (parseFloat(getComputedStyle(list).rowGap) || 0);
    const from = rows.indexOf(row);
    let to = from;
    grip.setPointerCapture(down.pointerId);
    dragging = true;
    list.classList.add("sorting");
    row.classList.add("dragging");
    grip.onpointermove = (e) => {
      row.style.transform = `translateY(${e.clientY - down.clientY}px)`;
      to = mids.filter((m) => m < e.clientY).length;
      // A row the dragged one passed steps into the place it left.
      others.forEach((r, i) => {
        const by = i >= from && i < to ? -step : i < from && i >= to ? step : 0;
        r.style.transform = by ? `translateY(${by}px)` : "";
      });
    };
    grip.onpointerup = grip.onpointercancel = (e) => {
      grip.onpointermove = grip.onpointerup = grip.onpointercancel = null;
      dragging = false;
      const moved = e.type !== "pointercancel" && to !== from;
      // The slide ends first: rows dropped into their new place keep still rather
      // than easing out of the offsets that already put them there.
      list.classList.remove("sorting");
      if (moved) list.insertBefore(row, others[to] || others[others.length - 1].nextSibling);
      for (const r of rows) r.removeAttribute("style");
      row.classList.remove("dragging");
      if (!moved) return;
      const order = others.map((r) => r.dataset.job);
      order.splice(to, 0, id);
      save({ order });
    };
  };
  return grip;
}

// Run now: the runner's `--run`, which skips the gates and the floor. The
// answer carries no `running` until the runner has recorded its child, so the
// page asks again a moment later, as Stop does.
function runNow(job, row) {
  const btn = node("button", "chip", "Run now");
  btn.type = "button";
  btn.disabled = Boolean(job.running);
  btn.title = job.running ? "already running"
    : "start this job now, without waiting for its gates or its interval";
  btn.onkeydown = (e) => { if (e.repeat) e.preventDefault(); };  // a held Enter is one press
  btn.onclick = () => {
    if (row && !pressedTwice(job, row, btn)) return;
    $("jobs-note").textContent = `starting ${job.id}…`;
    send({ type: "jobs.start", job: job.id });
    setTimeout(() => send({ type: "jobs" }), 1500);
  };
  return btn;
}

// "running since 22:00" and a Stop that takes two clicks: a confirm() would
// freeze WebKitGTK's renderer. The first click arms it, a second sends it.
function runningNote(job) {
  const since = new Date(job.running.since);
  const clock = Number.isNaN(since.getTime()) ? "?"
    : since.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const stop = node("button", "chip" + (armed === job.id ? " bad" : ""),
    armed === job.id ? "Click again to stop" : "Stop");
  stop.type = "button";
  stop.title = job.timer ? `stop ${job.systemd.service} without changing its timer`
    : "end this run's process; the job is offered again by its own gates";
  stop.onclick = () => {
    if (armed !== job.id) {
      armed = job.id;
      render(last);
      return;
    }
    armed = null;
    $("jobs-note").textContent = "stopping…";
    send({ type: "jobs.stop", job: job.id });
    setTimeout(() => send({ type: "jobs" }), 1500);
  };
  const note = node("span", "job-running");
  note.append(node("span", null, `running since ${clock}`), stop);
  return note;
}

// The tier the job's model calls run on (background/tiers.toml), the same picker as every
// other (model-select.js), narrowed to the mode the job's tier already has (`keepMode`: a job
// changes its model, never one completion into an agent). `view.tiers` only fills it before
// the gateway's lists arrive.
function modelPick(job, tiers) {
  const pick = node("select", "job-model");
  pick.title = "the model this job runs on — a tier from background/tiers.toml";
  mount(pick, "jobs", {
    selected: /^box\//.test(job.model) ? job.model : "tier:" + job.model, fallback: tiers,
    keepMode: true, shared: "box", onopen: () => send({ type: "models.shared" }),
    onpick: (id) => save({ job: job.id, model: tierName(id) }),
  });
  return pick;
}

// The folder this job reads, set for this machine only; the gateway refuses a
// path that is not a folder here, and the refusal shows in the panel's note.
function folderPair(job) {
  const box = pair("folder", field(job.folder, { type: "text", size: 40, className: "job-folder",
      placeholder: "not set on this machine: the job does nothing",
      title: "the folder this job works on, on this machine only: ~/Documents/meetings" },
    (v) => save({ job: job.id, folder: v })));
  box.classList.add("job-pair-wide");
  return box;
}

// The words around a job's one number, from its manifest (`count_words`); without any, it
// is how many messages of each inbox the job reads.
function countWords(job) {
  return { before: "reads", after: "per inbox", default: "30",
    help: "how many of the newest unread messages of each inbox it rates; empty is its default, 30",
    ...job.count_words };
}

// That number, for this machine only.
function countPair(job) {
  const words = countWords(job);
  return pair(words.before, field(job.count, { type: "number", min: 1, max: 2000, className: "job-count",
      placeholder: words.default, title: words.help },
    (v) => save({ job: job.id, count: v === "" ? "" : Number(v) })), words.after);
}

// What a job's own config file steers it toward, and the way into that file:
// the same library editor the face opens, asked for by event because the
// socket's answers land in app.js.
function focusLine(config) {
  const line = node("div", "job-focus");
  line.append(node("span", "job-floor", "looks for "),
    node("span", null, config.focus.length ? config.focus.join(" · ") : "nothing set"));
  const edit = node("button", "chip", "Edit focus");
  edit.type = "button";
  edit.title = `open ${config.title}`;
  edit.onclick = () => document.dispatchEvent(new CustomEvent("pronis:library",
    { detail: { id: config.id, title: config.title } }));
  line.append(edit);
  return line;
}

// What a freshly built row shows, as a string: its markup plus the values of
// its fields, which are properties and so missing from outerHTML.
const shown = new WeakMap();
function look(el) {
  return el.outerHTML + "\u0001" + [...el.querySelectorAll("input, select, textarea")]
    .map((f) => (f.type === "checkbox" ? f.checked : f.value)).join("\u0000");
}

// Puts `fresh` into `host` in order, keeping every node already there whose
// freshly built twin shows the same thing: a save that changed one row (or
// moved two) touches only those, so the rest keep their place, their hover
// and the panel its scroll. `rebuild` replaces every node, for a refused
// save whose control still shows the owner's click rather than the file.
function reconcile(host, fresh, rebuild) {
  const focused = document.activeElement;
  const spare = new Map();
  for (const el of host.children) {
    const key = shown.get(el);
    if (key == null) continue;
    if (!spare.has(key)) spare.set(key, []);
    spare.get(key).push(el);
  }
  const want = fresh.map((el) => {
    const key = look(el);
    const kept = !rebuild && spare.get(key)?.shift();
    if (kept) return kept;
    shown.set(el, key);
    return el;
  });
  // Stale nodes go first: left in place, each one shifted every row under it into a
  // move, and WebKitGTK answers a run of moves by scrolling the panel to its top.
  const keep = new Set(want);
  for (const el of [...host.children]) if (!keep.has(el)) el.remove();
  want.forEach((el, i) => {
    if (host.children[i] !== el) host.insertBefore(el, host.children[i] || null);
  });
  // Moving a node drops its focus: an arrow key pressed twice on a grip keeps it.
  if (focused?.isConnected && document.activeElement !== focused) focused.focus({ preventScroll: true });
}

function render(view, rebuild = false) {
  const host = $("jobs-list");
  // A re-render while the owner is typing into a field would throw the
  // half-typed value away; the next answer after the field commits repaints.
  if (host.contains(document.activeElement) && document.activeElement.tagName === "INPUT"
      && document.activeElement.type !== "checkbox") return;
  // Nor under a row being dragged: the drop sends the order, and the answer to it repaints.
  if (dragging) return;
  reconcile($("jobs-head"), [schedulerLine(view.scheduler)], rebuild);
  renderTimers(view, rebuild);
  if (!view.jobs?.length) {
    reconcile(host, [node("p", "empty", "No jobs in background/jobs.toml.")], rebuild);
    return;
  }
  const rows = [knobBlock(view, "job-general", "General", GENERAL,
    "set here, not per job: they hold every job that names the gate")];
  const ids = view.jobs.map((j) => j.id);
  // The dream numbers sit right above the first dream job, wherever the
  // owner's order puts it, so the settings are beside what they steer.
  const firstDream = ids.findIndex((id) => id.startsWith("dream-"));
  view.jobs.forEach((job, i) => {
    if (i === firstDream) rows.push(dreamBlock(view));
    // The column names sit right above the first row, below a dream block that leads.
    if (i === 0) rows.push(columnHead(view.gates || []));
    rows.push(jobRow(job, view.gates || [], view.tiers || []));
  });
  reconcile(host, rows, rebuild);
}

// systemd's own timers and the check for unlisted ones, below the runner's list.
function renderTimers(view, rebuild) {
  const rows = [];
  if (view.timers?.length) {
    rows.push(sectionHead("On their own timers",
      "systemd runs these on a schedule of their own, not the runner: they wait for no gate and take no rank"));
    for (const t of view.timers) rows.push(timerRow(t, view.timer_every || []));
  }
  if (view.unlisted?.length || view.cron?.length) {
    rows.push(sectionHead("Not in this list",
      "timers installed for you on this machine that no job here shows, and the lines of your crontab: Add puts one on the list"));
    for (const u of view.unlisted || []) rows.push(unlistedRow(u));
    for (const c of view.cron || []) rows.push(cronRow(c));
  }
  if (view.unlisted === null) {
    rows.push(node("p", "job-floor", "systemd did not answer: timers cannot be shown or checked"));
  }
  if (view.cron === null) {
    rows.push(node("p", "job-floor", "your crontab could not be read: its lines cannot be checked"));
  }
  reconcile($("jobs-timers"), rows, rebuild);
}

// A crontab line runs outside the panel; Add opens the form with its command, and the
// line itself stays in the crontab until the owner deletes it there (crontab -e).
function cronRow(c) {
  const row = node("div", "job job-unlisted job-cron");
  const head = node("div", "job-head");
  const rest = node("span", "job-rest");
  const name = node("span", "job-switch");
  name.append(node("b", null, "crontab"), node("span", "job-floor", c.schedule));
  const what = node("code", "job-own-text job-status", c.command);
  what.title = c.command;
  rest.append(name, what);
  const add = node("button", "chip", "Add");
  add.type = "button";
  add.title = "add this command as a job here; then delete its line with crontab -e, or it runs twice";
  add.onclick = () => openForm({ own: { kind: "command", command: c.command } });
  const end = node("span", "job-actions");
  end.append(add);
  rest.append(end);
  head.append(rest);
  row.append(head);
  return row;
}

function sectionHead(title, hint) {
  const h = node("h3", "job-section", title);
  h.title = hint;
  return h;
}

// The runner's own timer: the line every job above waits on.
function schedulerLine(s) {
  const line = node("div", "job-scheduler");
  if (!s) {
    line.textContent = "the runner's timer did not answer";
    return line;
  }
  const bits = [s.armed ? "runner passes every 5 minutes" : "runner stopped: jobs on their own timers are independent"];
  if (ago(s.last)) bits.push(`last ${ago(s.last)}`);
  if (s.armed && until(s.next)) bits.push(`next ${until(s.next)}`);
  if (s.result && s.result !== "success") bits.push(`last pass: ${s.result}`);
  line.textContent = bits.join(" · ");
  line.title = `${s.timer}, driving ${s.service}`;
  if (!s.armed || (s.result && s.result !== "success")) line.classList.add("bad");
  const add = node("button", "chip", "Add a job");
  add.type = "button";
  add.title = "run a command or a prompt regularly, on this machine";
  add.onclick = () => openForm({});
  line.append(add);
  return line;
}

function timerRow(t, periods) {
  const info = t.systemd;
  // `every` is set only for a timer the composition lets the panel switch and re-time (git sync).
  const settable = t.every != null;
  const off = t.off || (settable ? !t.enabled : info?.armed === false);
  const row = node("div", "job job-timer" + (off ? " off" : ""));
  const head = node("div", "job-head");
  const rest = node("span", "job-rest");
  const name = node(settable ? "label" : "span", "job-switch");
  if (settable) {
    const box = node("input");
    box.type = "checkbox";
    box.checked = t.enabled;
    box.onchange = () => save({ job: t.id, enabled: box.checked });
    name.append(box);
  }
  name.append(node("b", null, t.id));
  if (t.description) name.title = t.description;
  rest.append(name, node("span", "job-floor", t.timer));
  if (settable) {
    const pick = node("select");
    pick.title = "how often systemd fires this timer";
    for (const p of periods) {
      const opt = node("option", null, p);
      opt.value = p;
      opt.selected = p === t.every;
      pick.append(opt);
    }
    pick.onchange = () => save({ job: t.id, every: pick.value });
    rest.append(pair("every", pick));
  }
  const status = node("span", "job-status");
  if (t.off) {
    // Even an armed timer may be doing nothing. Its stale result is not a job failure.
    status.textContent = t.off;
  } else if (!info) {
    status.textContent = t.known ? "no such timer on this machine" : "systemd did not answer";
  } else {
    const bits = [];
    if (t.observer_phase) {
      bits.push(`timer ${info.file_state}, ${info.armed ? "active" : "stopped"}`);
      if (t.observer_phase === "trial") bits.push("awaiting first verified publication");
    } else if (settable && !t.enabled) bits.push("off");
    else if (!info.armed) bits.push("timer stopped");
    if (info.result && info.result !== "success") bits.push(`last run failed (${info.result})`);
    bits.push(ago(info.ended || info.last) ? `ran ${ago(info.ended || info.last)}` : "never ran");
    if (info.armed && (!settable || t.enabled) && until(info.next)) bits.push(`next ${until(info.next)}`);
    status.textContent = bits.join(" · ");
    if (info.result && info.result !== "success") status.classList.add("bad");
  }
  status.title = `${status.textContent}\nsystemd's ${t.timer}; its log: journalctl --user -u ${info?.service || t.timer}`;
  const end = node("span", "job-actions");
  if (info?.running) end.append(runningNote({ ...t, running: { since: info.since } }));
  const run = runNow({ ...t, running: info?.running ? {} : null });
  run.disabled = run.disabled || !info || Boolean(t.off);
  if (t.off) run.title = t.off;
  else if (!run.disabled) run.title = `start ${info.service} once without changing its timer`;
  end.append(run);
  if (t.own) end.append(removeButton(t.id));
  const tail = node("span", "job-tail");
  tail.append(status, end);
  rest.append(tail);
  head.append(rest);
  row.append(head);
  return row;
}

function unlistedRow(u) {
  const row = node("div", "job job-unlisted");
  const head = node("div", "job-head");
  const rest = node("span", "job-rest");
  const name = node("span", "job-switch");
  name.append(node("b", null, u.timer));
  rest.append(name, node("span", "job-status", u.description || ""));
  const add = node("button", "chip", "Add");
  add.type = "button";
  add.title = "show this timer here, with its last run and Run now";
  add.onclick = () => {
    $("jobs-note").textContent = `adding ${u.timer}…`;
    send({ type: "jobs.add", job: { id: u.timer.replace(/\.timer$/, "").toLowerCase()
      .replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "timer", timer: u.timer } });
  };
  const end = node("span", "job-actions");
  end.append(add);
  rest.append(end);
  head.append(rest);
  row.append(head);
  return row;
}

// The Add form, outside the list so the minute's re-read never throws a half-typed job away.
function openForm(job) {
  editing = job;
  drawForm();
  $("job-form-id")?.focus();
}

function closeForm() {
  editing = null;
  drawForm();
}

function drawForm() {
  const host = $("jobs-add");
  host.replaceChildren();
  if (!editing) return;
  const own = editing.own || {};
  const isEdit = Boolean(editing.id);
  const form = node("form", "job-form");
  form.append(node("h3", "job-section", isEdit ? `Change ${editing.id}` : "Add a job"));
  const row = (label, control, hint) => {
    const l = node("label", "job-form-row");
    l.append(node("span", "job-floor", label), control);
    if (hint) l.title = hint;
    return l;
  };
  const id = node("input");
  Object.assign(id, { id: "job-form-id", type: "text", required: true, maxLength: 40,
    pattern: "[a-z0-9][a-z0-9-]*", placeholder: "deploy-site", value: editing.id || "",
    disabled: isEdit });
  const description = node("input");
  Object.assign(description, { type: "text", maxLength: 400, value: editing.description || "",
    placeholder: "what it does, for whoever reads this list" });
  const kind = node("span", "job-gates");
  const radios = {};
  for (const [value, text] of [["command", "a command"], ["prompt", "a prompt"]]) {
    const l = node("label", "job-form-kind");
    const r = node("input");
    Object.assign(r, { type: "radio", name: "job-kind", value, checked: (own.kind || "command") === value });
    r.onchange = () => sync();
    radios[value] = r;
    l.append(r, node("span", null, text));
    kind.append(l);
  }
  const text = node("textarea", "job-form-text");
  text.rows = 3;
  text.required = true;
  text.value = own.kind === "prompt" ? own.prompt : own.command || "";
  const model = node("select", "job-model");
  for (const tier of last?.tiers || []) model.append(new Option(tier, tier, false, tier === editing.model));
  const edits = node("input");
  Object.assign(edits, { type: "checkbox", checked: Boolean(own.edits) });
  const editsLabel = node("label", "job-form-kind");
  editsLabel.append(edits, node("span", null, "may change files in its folder"));
  const workdir = node("input");
  Object.assign(workdir, { type: "text", value: own.workdir || "", placeholder: "~ (your home folder)",
    className: "job-folder" });
  const start = node("input");
  Object.assign(start, { type: "text", value: editing.start || "", placeholder: "any time", size: 5 });
  const floor = node("input");
  Object.assign(floor, { type: "text", value: editing.min_interval || "", placeholder: "every pass", size: 6 });
  const gates = node("span", "job-gates");
  const picked = new Set(editing.gates || []);
  for (const g of last?.gates || []) {
    const chip = node("button", "chip" + (picked.has(g) ? " ok" : ""), g);
    chip.type = "button";
    chip.setAttribute("aria-pressed", String(picked.has(g)));
    chip.title = gateTip(g, picked.has(g), editing);
    chip.onclick = () => {
      if (picked.has(g)) picked.delete(g); else picked.add(g);
      chip.classList.toggle("ok", picked.has(g));
      chip.setAttribute("aria-pressed", String(picked.has(g)));
      chip.title = gateTip(g, picked.has(g), editing);
    };
    gates.append(chip);
  }
  const modelRow = row("model", model, "the tier the prompt runs on (background/tiers.toml)");
  const textRow = row("runs", text);
  function sync() {
    const prompt = radios.prompt.checked;
    textRow.firstChild.textContent = prompt ? "asks" : "runs";
    text.placeholder = prompt
      ? "What the model should do each time, e.g. read Focus point.md and list what is overdue"
      : "A shell command, e.g. ./deploy.sh (run by /bin/sh in the folder below)";
    modelRow.hidden = !prompt;
    editsLabel.hidden = !prompt;
  }
  sync();
  const timing = node("span", "job-form-row");
  timing.append(pair("from", start), pair("every", floor), gates);
  const save = node("button", "chip ok", isEdit ? "Save" : "Add");
  save.type = "submit";
  const cancel = node("button", "chip", "Cancel");
  cancel.type = "button";
  cancel.onclick = closeForm;
  const buttons = node("span", "job-form-row");
  buttons.append(save, cancel, node("span", "job-floor",
    "runs on this machine only; the runner offers it on its next pass"));
  form.append(row("name", id, "lowercase letters, digits and dashes"), row("what it does", description),
    row("it runs", kind), textRow, modelRow, editsLabel,
    row("folder", workdir, "where it runs; your home folder when empty"), timing, buttons);
  form.onsubmit = (event) => {
    event.preventDefault();
    const prompt = radios.prompt.checked;
    const job = { id: id.value.trim(), description: description.value.trim(),
      workdir: workdir.value.trim(), start: start.value.trim(), min_interval: floor.value.trim(),
      gates: [...picked] };
    if (prompt) Object.assign(job, { prompt: text.value, model: model.value, edits: edits.checked });
    else job.command = text.value;
    if (isEdit) job.enabled = editing.enabled;
    $("jobs-note").textContent = "saving…";
    pending = true;
    send({ type: "jobs.add", job, ...(isEdit ? { replace: true } : {}) });
  };
  host.append(form);
}

// One labelled block of dream.toml numbers; each commits on change.
function knobBlock(view, cls, title, knobs, hint) {
  const block = node("div", cls + " job-knobs");
  const h = node("h3", null, title);
  if (hint) h.title = hint;
  block.append(h);
  for (const [key, text, tip, step, min = 1] of knobs) {
    const label = node("label", "job-knob");
    label.append(node("span", null, text),
      field(view.dream?.[key], { type: "number", min, step, title: tip },
            (v) => v !== "" && save({ dream: { [key]: Number(v) } })));
    block.append(label);
  }
  return block;
}

function dreamBlock(view) {
  const dream = knobBlock(view, "job-dream", "Dreaming", DREAM,
    "numbers for dream-tick and dream-wrap only");
  // The explanation opens in the same reader the face's library uses, by the
  // library's own id (src/surface/library.py), so the page lives in one place.
  const how = node("button", "chip", "How dreaming works");
  how.type = "button";
  how.onclick = () => document.dispatchEvent(new CustomEvent("pronis:library",
    { detail: { id: "dreaming", title: "Dreaming" } }));
  dream.append(how, node("span", "job-ran", `dial ${view.dream?.dial ?? "?"} — set on Trust`));
  return dream;
}

export function initJobs(sendFn) {
  send = sendFn;
  // The runner's pass is every five minutes; a minute keeps "skipped (afk) ·
  // 3m ago" honest without the panel ever driving the file.
  setInterval(() => send({ type: "jobs" }), 60000);
}

export function jobsRead(value) {
  if (value.error) {
    $("jobs-note").textContent = value.error;
    return;
  }
  last = value;
  // A run that ended since the click leaves nothing armed.
  if (typeof armed === "string" && !armed.startsWith("rm:")
      && !value.jobs?.some((j) => j.id === armed && j.running)
      && !value.timers?.some((t) => t.id === armed && t.systemd?.running)) armed = null;
  $("jobs-note").textContent = "";
  render(value);
}

export function jobsSaved(value) {
  if (pending) {
    // The answer to the form's send: kept open on a refusal, so the typed job is not lost.
    pending = false;
    if (!value.error) closeForm();
  }
  if (value.error) {
    $("jobs-note").textContent = value.error;
    // The refused click left the control where the click put it; repaint
    // from the last read so it shows the file again.
    if (last) render(last, true);
    return;
  }
  jobsRead(value);
}

jobs.on("jobs.read", jobsRead);
jobs.on("jobs.saved", jobsSaved);
