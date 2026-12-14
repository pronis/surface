/* The coder launcher: the "coder" button in the terminal's launcher row opens a form
   under the row, the way "+" opens its own, and a goal typed there becomes a run of
   the composition's coding lane (`background/coder.py --goal`) — opus plans it, each task runs
   on the tier the plan names, and what is kept lands on a branch of its own,
   `hai-coder/<run>`, never in the checkout. It opens no terminal tab. This module owns
   that button (terminal.js puts it in the row it rebuilds) and `#coder-form`.
   The two menus pick, for one run, the tier that plans and the one tier every task
   runs on; left on "auto" the run is exactly the above.

     -> {"type":"coding.list"}                          <- CUSTOM coding.list    {runs:[...], tiers:[...]} (only its arrival is read)
     -> {"type":"coding.run","goal","repo","check",
         "planner","coder","web"}                      <- CUSTOM coding.started {goal, repo, planner, coder, web} (broadcast)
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
let running = false;
let folder = "";

const IDLE_TITLE = "Give the coding lane a goal: it plans it, runs it and lands it on a branch of its own";

function elements() {
  if (!els) {
    els = {
      form: $("coder-form"), goal: $("coder-goal"), check: $("coder-check"),
      start: $("coder-start"), cancel: $("coder-cancel"), status: $("coder-status"),
      availability: $("coder-availability"),
      planner: $("coder-planner"), coder: $("coder-coder"), web: $("coder-web"),
      // One button kept across terminal.js's rebuilds of the row, so its state survives them.
      button: node("button", null, "coder"),
    };
    els.button.type = "button";
    els.button.id = "terminal-coder";
    els.button.title = IDLE_TITLE;
    els.button.setAttribute("aria-pressed", "false");
  }
  return els;
}

function setBusy(busy, goal = "") {
  running = busy;
  const e = elements();
  for (const input of [e.goal, e.check, e.planner, e.coder, e.web, e.start]) input.disabled = busy;
  e.button.textContent = busy ? "coder · running" : "coder";
  e.button.title = busy ? `Running: ${goal || "a coding goal"}` : IDLE_TITLE;
}

function show(open) {
  const e = elements();
  e.form.hidden = !open;
  e.button.setAttribute("aria-pressed", String(open));
  if (open && !running) e.goal.focus();
  // A focused field inside .term-add holds Escape (keyboard.js); closing frees it.
  if (!open && e.form.contains(document.activeElement)) document.activeElement.blur();
  window.pronisKeyboard?.refresh();
}

// A run starts in the folder the terminal is in, like every other launcher: terminal.js
// calls this on every cd, and start's hover names the folder.
function follow(path) {
  if (!path) return;
  folder = path;
  elements().start.title = `Start the goal in ${path.replace(/^\/home\/[^/]+/, "~")}, the folder the terminal is in`;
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

const terminalState = (agents, agent) => {
  const row = Array.isArray(agents) && agents.find((item) => item?.agent === agent);
  return ["available", "unavailable", "not_checked"].includes(row?.availability)
    ? row.availability : "not_checked";
};

export function availabilityText(value) {
  const terminal = value?.terminal?.agents;
  const label = (agent) => ({
    available: "on terminal PATH", unavailable: "not on terminal PATH", not_checked: "not checked",
  })[terminalState(terminal, agent)];
  return "Availability only: provider setup and a runnable agent are not verified. "
    + `Terminal — claude: ${label("claude")}; omp: ${label("omp")}. `
    + "Coding lane: not checked. Live provider test: off.";
}

export function initCoder(sendMessage) {
  send = sendMessage;
  const e = elements();
  e.button.onclick = () => show(e.form.hidden);
  e.cancel.onclick = () => show(false);
  e.form.addEventListener("keydown", (ev) => { if (ev.key === "Escape") show(false); });
  // terminal.js puts the button in each row it builds; a row built before this module ran gets it now.
  window.pronisCoderButton = e.button;
  window.pronisCoderFollow = follow;
  follow($("terminal-here")?.title);
  $("terminal-add-custom")?.before(e.button);
  // The lists come from the gateway's models.list, the same as the header's (model-select.js).
  mount(e.planner, "planner", { auto: "reasoning: auto", fallback: [] });
  mount(e.coder, "coder", { auto: "coding: auto", fallback: [] });
  e.form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const goal = e.goal.value.trim();
    if (!goal || running) return;
    setBusy(true, goal);
    e.status.textContent = "planning…";
    const run = { type: "coding.run", goal, repo: folder, check: e.check.value.trim(), planner: tierName(e.planner.value), coder: tierName(e.coder.value), web: e.web.checked };
    // No folder yet means the gateway has not answered the terminal either.
    if (!folder || !send(run)) {
      e.status.textContent = "The gateway is not connected.";
      setBusy(false);
    }
  });
}

// Past runs are the Run ledger's to list; this only notices a connection that came back mid-run.
export function codingAvailability(value) {
  elements().availability.textContent = availabilityText(value);
}

export function codingList() {
  // `coding.list` arrives after each socket open, so this lookup is never
  // attempted before the connection exists and refreshes after a reconnect.
  send({ type: "coding.availability" });
  if (running) {
    // Asked again on every socket open, so this mid-run means the connection came
    // back; the run goes on in the gateway, and its end arrives as a notification.
    setBusy(false);
    elements().status.textContent = "the connection dropped during that run; its end arrives as a notification";
  }
}

export function codingStarted(value) {
  // Broadcast: a run started from another window locks this form too.
  const goal = (value && value.goal) || "";
  setBusy(true, `"${goal}" in ${(value && value.repo) || "?"}${value ? picks(value) : ""}`);
  const e = elements();
  e.status.textContent = "running";
  e.goal.value = "";
  show(false);
}

export function codingDone(value) {
  const e = elements();
  setBusy(false);
  // Kept for the next open, and on the button's hover until the next run.
  e.status.textContent = value ? line(value) : "";
  if (value) e.button.title = `Last run: ${line(value)}. ${IDLE_TITLE}`;
}

export function codingError(value) {
  const e = elements();
  setBusy(false);
  e.status.textContent = (value && value.error) || "The coding run failed.";
  // A refusal (a repository outside ~/Documents/GitHub, a run already going) is read where it was typed.
  show(true);
}
