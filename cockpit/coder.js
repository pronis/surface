/* The coder panel: a goal typed here becomes a run of hai-os's coding lane
   (`background/coder.py --goal`) — opus plans it, each task runs on the tier the
   plan names, and what is kept lands on a branch of its own, `hai-coder/<run>`,
   never in the checkout. This module owns the DOM inside `[data-surface="coder"]`.

     -> {"type":"coding.list"}                          <- CUSTOM coding.list    {runs:[...]}
     -> {"type":"coding.run","goal","repo","check"}     <- CUSTOM coding.started {goal, repo}   (broadcast)
                                                        <- CUSTOM coding.done    {goal, ok, branch, kept, tasks, cost_usd, ...}
                                                        <- CUSTOM coding.error   {error}

   Only the cockpit's own token may start a run; any other body gets a
   `coding.error` saying so. Every value above is untrusted network input, so
   nothing here uses innerHTML. */

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

let els = null;
let send = null;
let runs = [];
let running = false;

function elements() {
  if (!els) {
    els = {
      form: $("coder-form"), goal: $("coder-goal"), repo: $("coder-repo"), check: $("coder-check"),
      start: $("coder-start"), status: $("coder-status"), list: $("coder-runs"),
    };
  }
  return els;
}

function setBusy(busy) {
  running = busy;
  const e = elements();
  for (const input of [e.goal, e.repo, e.check, e.start]) input.disabled = busy;
}

function line(run) {
  const done = run.ok ? "kept" : "stopped";
  const cost = typeof run.cost_usd === "number" ? ` · $${run.cost_usd.toFixed(2)}` : "";
  const where = run.branch ? ` · ${run.branch}` : " · no change";
  return `${done} ${run.kept}/${run.tasks}${cost}${where}`;
}

function renderList() {
  const e = elements();
  e.list.replaceChildren();
  if (!runs.length) {
    e.list.append(node("p", "empty", "No coding runs yet."));
    return;
  }
  for (const run of runs) {
    const row = node("div", `coder-run${run.ok ? "" : " coder-run-stopped"}`);
    row.append(node("div", "coder-run-goal", run.goal || "(no goal)"), node("div", "coder-run-line", line(run)));
    row.title = run.reason || run.repo || "";
    e.list.append(row);
  }
}

export function initCoder(sendMessage) {
  send = sendMessage;
  const e = elements();
  e.form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const goal = e.goal.value.trim();
    const repo = e.repo.value.trim();
    if (!goal || !repo || running) return;
    setBusy(true);
    e.status.textContent = "Planning…";
    if (!send({ type: "coding.run", goal, repo, check: e.check.value.trim() })) {
      e.status.textContent = "The gateway is not connected.";
      setBusy(false);
    }
  });
}

export function codingList(value) {
  runs = (value && value.runs) || [];
  renderList();
  if (running) {
    // Asked again on every socket open, so this mid-run means the connection came
    // back; the run goes on in the gateway, and its result reaches this list.
    setBusy(false);
    elements().status.textContent = "The connection dropped during that run. Its result will be listed here.";
  }
}

export function codingStarted(value) {
  // Broadcast: a run started from another window locks this form too.
  setBusy(true);
  elements().status.textContent = `Running: "${(value && value.goal) || ""}" in ${(value && value.repo) || "?"}…`;
}

export function codingDone(value) {
  const e = elements();
  if (value) {
    runs.unshift(value);
    renderList();
  }
  e.status.textContent = value ? line(value) : "";
  e.goal.value = "";
  setBusy(false);
}

export function codingError(value) {
  elements().status.textContent = (value && value.error) || "The coding run failed.";
  setBusy(false);
}
