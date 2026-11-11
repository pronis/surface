/* The background jobs panel: every job in hai-os's background/jobs.toml,
   switched on or off, the gates it waits for and its cadence floor, plus the
   settings every job shares and the dream jobs' own numbers from dream.toml.
   The list order is the priority: the numbers behind it are never shown, and
   an up or down arrow sends the whole new order. This module owns the DOM inside
   `[data-surface="jobs"]` only; app.js holds the socket and hands in `send`.

   Wire shapes (src/hai_surface/jobs.py):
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
     -> {"type":"jobs.save","change":{dream:{afk_minutes?|max_coding_sessions?|spec_search_every_k?|wrap_timeout_s?}}}
                                                         <- CUSTOM jobs.saved (jobs.read's shape, or {error})
   Nothing paints ahead of the write: every control shows what the gateway
   read back off disk after saving. The runner reads both files on every pass,
   so a change lands on the next timer fire (at most five minutes).
   Every value is untrusted network input — textContent only, never innerHTML. */

import { mount, tierName } from "./model-select.js";

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

// [key, label, hint, step]; both blocks are dream.toml's [operator.gates].
const GENERAL = [
  ["afk_minutes", "away for (min)", "every job's afk gate: how long you must have been idle", "any"],
  ["max_coding_sessions", "coding sessions at most", "a gated job waits while more coding sessions are at work", 1],
];
const DREAM = [
  ["spec_search_every_k", "spec search every", "dream ticks", 1],
  ["wrap_timeout_s", "wrap timeout (s)", "anneal wrap", "any"],
];

// What each gate (`runner.check_job_gates`) asks before the job may run; a gate
// that cannot answer counts as a no. Mirrors docs/dreaming.md's gate table.
const GATE_HELP = {
  afk: (v) => `you have been away from the keyboard for at least ${v?.dream?.afk_minutes ?? "?"} minutes, per ActivityWatch (set in General)`,
  change: () => "something new reached the hai-senses queue since the change gate last said yes; the mark is shared, so another job's run can spend it",
  battery: () => "the machine is on mains power, not on battery",
  "signed-in": () => "a login session is open on this machine (loginctl)",
  "soft-budget": () => "today's cloud dollars and tokens are still under the trust dial's daily cap",
};

function gateTip(g, on) {
  const asks = GATE_HELP[g]?.(last) ?? `the "${g}" gate says yes`;
  return on ? `Waits until ${asks}.\nClick to stop waiting for it.`
    : `Not waiting for this. Click to make it wait until ${asks}.`;
}

let send = null;
let last = null;
// The job whose Stop has been clicked once; the second click sends it.
let armed = null;

function ago(iso) {
  const t = Date.parse(iso);
  if (!iso || Number.isNaN(t)) return null;
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 90) return `${Math.round(s)}s ago`;
  if (s < 5400) return `${Math.round(s / 60)}m ago`;
  if (s < 129600) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

function save(change) {
  $("jobs-note").textContent = "saving…";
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

function jobRow(job, gates, tiers, index, ids) {
  const row = node("div", "job" + (job.enabled ? "" : " off"));
  const head = node("div", "job-head");
  const label = node("label", "job-switch");
  const box = node("input");
  box.type = "checkbox";
  box.checked = job.enabled;
  box.onchange = () => save({ job: job.id, enabled: box.checked });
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
  head.append(moveButtons(index, ids));

  const chips = node("span", "job-gates");
  for (const g of gates) {
    const on = job.gates.includes(g);
    const chip = node("button", "chip" + (on ? " ok" : ""), g);
    chip.type = "button";
    chip.setAttribute("aria-pressed", String(on));
    chip.title = gateTip(g, on);
    chip.onclick = () => save({
      job: job.id,
      gates: on ? job.gates.filter((x) => x !== g) : [...job.gates, g],
    });
    chips.append(chip);
  }
  const floor = field(job.min_interval, { type: "text", placeholder: "no floor", size: 6,
    title: "run at most once per: 30m, 12h, 7d" }, (v) => save({ job: job.id, min_interval: v }));
  const start = field(job.start, { type: "text", placeholder: "any time", size: 5,
    title: "not before this time of day, local: 17:00" }, (v) => save({ job: job.id, start: v }));
  // One wrapping line right of the arrows: each setting flows up while there is room,
  // a label never wraps away from its field, and a wrapped line starts under the switch.
  const rest = node("span", "job-rest");
  rest.append(label, chips, pair("from", start), pair("every", floor));
  // Only a job that calls a model gets the picker; the rest show nothing.
  if (job.model != null) rest.append(pair("model", modelPick(job, tiers)));
  if (job.count != null) rest.append(countPair(job));
  if (job.folder != null) rest.append(folderPair(job));
  const end = node("span", "job-actions");
  if (job.running) end.append(runningNote(job));
  end.append(runNow(job));
  // The last pass shortens before Run now drops to a line of its own.
  const tail = node("span", "job-tail");
  tail.append(status, end);
  rest.append(tail);
  head.append(rest);
  row.append(head);
  if (job.config) row.append(focusLine(job.config));
  return row;
}

function pair(label, control, after) {
  const box = node("span", "job-pair");
  box.append(node("span", "job-floor", label), control);
  if (after) box.append(node("span", "job-floor", after));
  return box;
}

// The list is the priority, top first. Nothing moves here: the arrow sends the
// whole order with this row swapped one place (with Shift, sent to the top or
// the bottom), and the answer redraws the list.
function moveButtons(index, ids) {
  const box = node("span", "job-move");
  for (const [text, by, word] of [["▲", -1, "earlier"], ["▼", 1, "later"]]) {
    const btn = node("button", "chip", text);
    btn.type = "button";
    btn.title = `run before ${word === "earlier" ? "the job above" : "the job below"} when several are due`
      + ` (Shift: ${word === "earlier" ? "first" : "last"})`;
    btn.setAttribute("aria-label", `move ${ids[index]} ${word}`);
    btn.disabled = index + by < 0 || index + by >= ids.length;
    btn.onclick = (event) => {
      const order = [...ids];
      if (event.shiftKey) {
        order.splice(index, 1);
        if (by < 0) order.unshift(ids[index]);
        else order.push(ids[index]);
      } else {
        [order[index], order[index + by]] = [order[index + by], order[index]];
      }
      save({ order });
    };
    box.append(btn);
  }
  return box;
}

// Run now: the runner's `--run`, which skips the gates and the floor. The
// answer carries no `running` until the runner has recorded its child, so the
// page asks again a moment later, as Stop does.
function runNow(job) {
  const btn = node("button", "chip", "Run now");
  btn.type = "button";
  btn.disabled = Boolean(job.running);
  btn.title = job.running ? "already running"
    : "start this job now, without waiting for its gates or its interval";
  btn.onclick = () => {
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
  stop.title = "end this run's process; the job is offered again by its own gates";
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

// How many messages of each inbox the job reads, for this machine only: raised for
// one deep Run now, then cleared back to the job's own default.
function countPair(job) {
  return pair("reads", field(job.count, { type: "number", min: 1, max: 2000, className: "job-count",
      placeholder: "30", title: "how many of the newest unread messages of each inbox it rates; empty is its default, 30" },
    (v) => save({ job: job.id, count: v === "" ? "" : Number(v) })), "per inbox");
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
  edit.onclick = () => document.dispatchEvent(new CustomEvent("hai:library",
    { detail: { id: config.id, title: config.title } }));
  line.append(edit);
  return line;
}

function render(view) {
  const host = $("jobs-list");
  // A re-render while the owner is typing into a field would throw the
  // half-typed value away; the next answer after the field commits repaints.
  if (host.contains(document.activeElement) && document.activeElement.tagName === "INPUT"
      && document.activeElement.type !== "checkbox") return;
  host.replaceChildren();
  if (!view.jobs?.length) {
    host.append(node("p", "empty", "No jobs in background/jobs.toml."));
    return;
  }
  host.append(knobBlock(view, "job-general", "General", GENERAL,
    "set here, not per job: they hold every job that names the gate"));
  const ids = view.jobs.map((j) => j.id);
  // The dream numbers sit right above the first dream job, wherever the
  // owner's order puts it, so the settings are beside what they steer.
  const firstDream = ids.findIndex((id) => id.startsWith("dream-"));
  view.jobs.forEach((job, i) => {
    if (i === firstDream) host.append(dreamBlock(view));
    host.append(jobRow(job, view.gates || [], view.tiers || [], i, ids));
  });
}

// One labelled block of dream.toml numbers; each commits on change.
function knobBlock(view, cls, title, knobs, hint) {
  const block = node("div", cls + " job-knobs");
  const h = node("h3", null, title);
  if (hint) h.title = hint;
  block.append(h);
  for (const [key, text, tip, step] of knobs) {
    const label = node("label", "job-knob");
    label.append(node("span", null, text),
      field(view.dream?.[key], { type: "number", min: 1, step, title: tip },
            (v) => v !== "" && save({ dream: { [key]: Number(v) } })));
    block.append(label);
  }
  return block;
}

function dreamBlock(view) {
  const dream = knobBlock(view, "job-dream", "Dreaming", DREAM,
    "numbers for dream-tick and dream-wrap only");
  // The explanation opens in the same reader the face's library uses, by the
  // library's own id (src/hai_surface/library.py), so the page lives in one place.
  const how = node("button", "chip", "How dreaming works");
  how.type = "button";
  how.onclick = () => document.dispatchEvent(new CustomEvent("hai:library",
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
  if (!value.jobs?.some((j) => j.id === armed && j.running)) armed = null;
  $("jobs-note").textContent = "";
  render(value);
}

export function jobsSaved(value) {
  if (value.error) {
    $("jobs-note").textContent = value.error;
    // The refused click left the control where the click put it; repaint
    // from the last read so it shows the file again.
    if (last) render(last);
    return;
  }
  jobsRead(value);
}
