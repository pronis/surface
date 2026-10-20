/* The coder panel: a goal typed here becomes a run of hai-os's coding lane
   (`background/coder.py --goal`) — opus plans it, each task runs on the tier the
   plan names, and what is kept lands on a branch of its own, `hai-coder/<run>`,
   never in the checkout. This module owns the DOM inside `[data-surface="coder"]`.
   The two menus pick, for one run, the tier that plans and the one tier every task
   runs on; left on "auto" the run is exactly the above.

     -> {"type":"coding.list"}                          <- CUSTOM coding.list    {runs:[...], tiers:[...]}
     -> {"type":"coding.run","goal","repo","check",
         "planner","coder"}                             <- CUSTOM coding.started {goal, repo, planner, coder} (broadcast)
                                                        <- CUSTOM coding.done    {goal, ok, branch, kept, tasks, cost_usd, ...}
                                                        <- CUSTOM coding.error   {error}

   Only the cockpit's own token may start a run; any other body gets a
   `coding.error` saying so. Every value above is untrusted network input, so
   nothing here uses innerHTML. */

import { mount, tierName } from "./model-select.js";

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
      planner: $("coder-planner"), coder: $("coder-coder"),
    };
  }
  return els;
}

function setBusy(busy) {
  running = busy;
  const e = elements();
  for (const input of [e.goal, e.repo, e.check, e.planner, e.coder, e.start]) input.disabled = busy;
}

function picks(run) {
  const both = [run.planner && `plan ${run.planner}`, run.coder && `code ${run.coder}`].filter(Boolean);
  return both.length ? ` · ${both.join(", ")}` : "";
}

function line(run) {
  const done = run.ok ? "kept" : "stopped";
  const cost = typeof run.cost_usd === "number" ? ` · $${run.cost_usd.toFixed(2)}` : "";
  const where = run.branch ? ` · ${run.branch}` : " · no change";
  return `${done} ${run.kept}/${run.tasks}${cost}${where}${picks(run)}`;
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
  // The lists come from the gateway's models.list, the same as the header's (model-select.js).
  mount(e.planner, "planner", { auto: "reasoning: auto", fallback: [] });
  mount(e.coder, "coder", { auto: "coding: auto", fallback: [] });
  e.form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const goal = e.goal.value.trim();
    const repo = e.repo.value.trim();
    if (!goal || !repo || running) return;
    setBusy(true);
    e.status.textContent = "Planning…";
    const run = { type: "coding.run", goal, repo, check: e.check.value.trim(), planner: tierName(e.planner.value), coder: tierName(e.coder.value) };
    if (!send(run)) {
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
  elements().status.textContent =
    `Running: "${(value && value.goal) || ""}" in ${(value && value.repo) || "?"}${value ? picks(value) : ""}…`;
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
