/* The background jobs panel: every job in hai-os's background/jobs.toml,
   switched on or off, the gates it waits for and its cadence floor, plus the
   dream tick's own numbers from dream.toml. This module owns the DOM inside
   `[data-surface="jobs"]` only; app.js holds the socket and hands in `send`.

   Wire shapes (src/hai_surface/jobs.py):
     -> {"type":"jobs"}                                  <- CUSTOM jobs.read  {gates, jobs:[...], dream:{...}}
        a job's `description` ("" when the manifest has none) is the muted line under its head
        a job's `config` ({id, title, focus}) opens through the library editor, not this panel
     -> {"type":"jobs.save","change":{job, enabled?|gates?|min_interval?|start?|priority?|model?}}
        `model` is one of jobs.read's `tiers`, offered only on a job whose `model` is not null
        a job's `running` ({run, since, pid} or null) is set while its child process is alive
     -> {"type":"jobs.stop","job":id}                    <- CUSTOM jobs.saved (cockpit principal only)
     -> {"type":"jobs.save","change":{dream:{afk_minutes?|spec_search_every_k?|wrap_timeout_s?}}}
                                                         <- CUSTOM jobs.saved (jobs.read's shape, or {error})
   Nothing paints ahead of the write: every control shows what the gateway
   read back off disk after saving. The runner reads both files on every pass,
   so a change lands on the next timer fire (at most five minutes).
   Every value is untrusted network input — textContent only, never innerHTML. */

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

const KNOBS = [
  ["afk_minutes", "away for (min)", "every job's afk gate"],
  ["spec_search_every_k", "spec search every", "dream ticks"],
  ["wrap_timeout_s", "wrap timeout (s)", "anneal wrap"],
  ["max_coding_sessions", "coding sessions at most", "a gated job waits while more coding sessions are at work"],
];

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

function jobRow(job, gates, tiers) {
  const row = node("div", "job" + (job.enabled ? "" : " off"));
  const head = node("div", "job-head");
  const label = node("label", "job-switch");
  const box = node("input");
  box.type = "checkbox";
  box.checked = job.enabled;
  box.onchange = () => save({ job: job.id, enabled: box.checked });
  label.append(box, node("b", null, job.id));
  const status = node("span", "job-status");
  // `at` is when the runner last *looked* at this job, not when it last ran —
  // a disabled job is still visited every pass. Only a pass that ran the job
  // gets the bare timestamp; every other status says "checked", or the line
  // reads as "disabled, ran 3m ago".
  const when = ago(job.at);
  status.textContent = job.status
    ? `${job.status}${when ? (job.status === "ran" ? " · " : " · checked ") + when : ""}`
    : "no pass recorded yet";
  status.title = when ? `runner's last pass over this job: ${when}` : "";
  if (job.status === "FAILED") status.classList.add("bad");
  head.append(label, status);
  if (job.running) head.append(runningNote(job));

  const chips = node("div", "job-gates");
  for (const g of gates) {
    const on = job.gates.includes(g);
    const chip = node("button", "chip" + (on ? " ok" : ""), g);
    chip.type = "button";
    chip.setAttribute("aria-pressed", String(on));
    chip.title = on ? `waits for ${g} — click to drop` : `click to wait for ${g}`;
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
  // The gateway lists jobs highest-priority first, so raising one here moves
  // its row up on the next answer: the list is the running order.
  const rank = field(job.priority, { type: "number", step: 1, className: "job-rank",
    title: "higher runs first when several jobs come due on the same pass" },
    (v) => v !== "" && save({ job: job.id, priority: Number(v) }));
  const ran = ago(job.ran_at);
  chips.append(node("span", "job-floor", "priority"), rank,
               node("span", "job-floor", "from"), start,
               node("span", "job-floor", "at most every"), floor,
               node("span", "job-ran", ran ? `last ran ${ran}` : "never ran"));
  if (job.model != null) chips.append(node("span", "job-floor", "model"), modelPick(job, tiers));
  row.append(head);
  if (job.description) row.append(node("div", "job-desc", job.description));
  row.append(chips);
  if (job.config) row.append(focusLine(job.config));
  return row;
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

// The tier the job's model calls run on (background/tiers.toml). A tier the
// catalogue no longer lists still shows, so the select never lies about the file.
function modelPick(job, tiers) {
  const pick = node("select", "job-model");
  pick.title = "the model this job runs on — a tier from background/tiers.toml";
  for (const t of tiers.includes(job.model) ? tiers : [job.model, ...tiers]) {
    const opt = node("option", null, t);
    opt.value = t;
    pick.append(opt);
  }
  pick.value = job.model;
  pick.onchange = () => save({ job: job.id, model: pick.value });
  return pick;
}

// What a job's own config file steers it toward, and the way into that file:
// the same library editor the face opens, asked for by event because the
// socket's answers land in app.js.
function focusLine(config) {
  const line = node("div", "job-gates");
  line.append(node("span", "job-floor", "looks for"),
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
  for (const job of view.jobs) host.append(jobRow(job, view.gates || [], view.tiers || []));

  const dream = node("div", "job-dream");
  dream.append(node("h3", null, "Dream tick"));
  // The explanation opens in the same reader the face's library uses, by the
  // library's own id (src/hai_surface/library.py), so the page lives in one place.
  const how = node("button", "chip", "How dreaming works");
  how.type = "button";
  how.onclick = () => document.dispatchEvent(new CustomEvent("hai:library",
    { detail: { id: "dreaming", title: "Dreaming" } }));
  dream.append(how);
  for (const [key, text, hint] of KNOBS) {
    const label = node("label", "job-knob");
    label.append(node("span", null, text),
      field(view.dream?.[key], { type: "number", min: 1, step: key === "spec_search_every_k" || key === "max_coding_sessions" ? 1 : "any", title: hint },
            (v) => v !== "" && save({ dream: { [key]: Number(v) } })));
    dream.append(label);
  }
  dream.append(node("span", "job-ran", `dial ${view.dream?.dial ?? "?"} — set on Trust`));
  host.append(dream);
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
