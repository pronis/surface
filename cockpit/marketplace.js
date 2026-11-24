/* The Marketplace, opened on top of the cockpit (overlay.js): a menu with three tabs.

   Addons: one card per catalogue addon, from the `addons.read` frame (src/hai_surface/
   marketplace.py). The switch sends `addons.change`; the gateway clones a missing checkout,
   stores the choice, answers with the rows again and runs the apply in the background: the
   owner stays here, the card says installing, done or failed (with a Log link), and the
   engine restart apply.sh used to ask about is a button (the header's `stack.refresh`, with
   its busy check). A refusal carries `error`, shown on the card that was clicked.
   Pressing a card (not its switch) opens its details in place of the grid: the full
   description, what it adds, what it needs, the switch and a Documentation link (the reader, which opens over the Marketplace).
   Companions: one card per companion app of the setup check (the same ticks and the same
   `setup.companions` message the setup card uses, companions.js).
   Blueprint: docs/hai-os-blueprint.html framed the way the reader frames it, its Ask an AI
   still reaching the Terminal panel (library.js).
   Ways in: openMarketplace(tab) (the header's "+"), any `data-open-panel`, and
   `maybeIntro`, which asks the gateway once per box whether to open by itself. */

import { model, node } from "./model.js";
import { sendQuiet } from "./wire.js";
import { saveButton, seedPicks } from "./companions.js";
import { renderDocPage } from "./reader.js";

const SURFACE = "marketplace";
const TABS = ["addons", "companions", "blueprint"];
let rows = null;      // the last `addons.read` value: { addons: [...] } or { error }
let clicked = null;   // the addon id the last change was asked for, which the reply's error belongs to
let note = "";
let tab = "addons";
let pending = null;   // the tab the next opening asks for; none means the Addons tab
let blueprintAsked = false;
let blueprintLoaded = false;
let introAsked = false;
let detail = null;    // { kind: "addon" | "companion", id }: the card whose details replace the grid
let runs = {};        // the gateway's background runs: { addons: {state, error}, companions: {...} }
let ranKind = null;   // the run this page started, whose result the status line reports
let waitStart = 0;    // polls still allowed to read "idle" right after a start (the run may not have begun)
let logText = null;   // the open log: { kind, text }
let pendingStack = { restarting: [], cuts: [] };  // header.js's last `stack.check`
let armedUntil = 0;
let pollTimer = null;
const POLL_MS = 1500;
const ARM_MS = 6000;

const $ = (id) => document.getElementById(id);

/** A card's picture, or the initial letter on the card's own ground when there is none (or it fails to load). */
function shot(name, src) {
  const box = node("div", "market-shot");
  const letter = () => {
    box.classList.add("none");
    box.replaceChildren(node("span", "market-letter", (name || "?").trim().charAt(0).toUpperCase()));
  };
  if (!src) { letter(); return box; }
  const img = node("img");
  img.src = src;
  img.alt = "";
  img.loading = "lazy";
  img.onerror = letter;
  box.append(img);
  return box;
}

/** The common card: picture, name and chips, a few plain words, a line kept for a rating, and the control. */
function card(id, name, image, description, chips, control, problem, open) {
  const li = node("article", "market-card");
  li.dataset.card = id;
  const body = node("div", "market-body");
  const head = node("div", "market-head");
  // The name is the keyboard way in; a press anywhere else on the card (not on its own controls) opens it too.
  const opener = node("button", "market-name market-open", name);
  opener.type = "button";
  opener.title = `Details of ${name}`;
  opener.onclick = open;
  head.append(opener, ...chips);
  body.append(head, node("p", "market-desc", description || "No description yet."));
  // Reviews come later: the line is kept so a card does not change height when they arrive.
  const rating = node("p", "market-rating");
  rating.setAttribute("aria-hidden", "true");
  body.append(rating);
  if (problem) body.append(node("p", "market-error", problem));
  const foot = node("div", "market-foot");
  foot.append(...control);
  li.append(shot(name, image), body, foot);
  li.onclick = (e) => { if (e.target instanceof Element && !e.target.closest("button, a, label, input")) open(); };
  return li;
}

function addonChips(addon) {
  const chips = [];
  if (addon.new) {
    const mark = node("span", "chip warn market-new", "new");
    mark.title = "You have not looked at this addon yet: switching it, or Keep as is on the setup card, clears this";
    chips.push(mark);
  }
  chips.push(node("span", "chip" + (addon.tier === "supported" ? " ok" : ""), addon.tier || "unknown"));
  return chips;
}

/** The switch: one press asks the gateway, which stores the choice and runs the apply in the background. */
function toggleButton(addon) {
  // Disabling is not destructive: it never deletes the checkout, so a single press is enough.
  const toggle = node("button", "chip market-toggle", addon.enabled ? "On" : "Off");
  toggle.type = "button";
  toggle.setAttribute("aria-pressed", String(addon.enabled));
  toggle.title = addon.enabled ? "Turn off (the checkout stays on disk)"
    : addon.installed ? "Turn on" : "Download and turn on";
  toggle.disabled = runs.addons?.state === "running";
  toggle.onclick = () => {
    clicked = addon.id;
    if (sendQuiet({ type: "addons.change", action: addon.enabled ? "disable" : "enable", ids: [addon.id] })) {
      for (const b of document.querySelectorAll("#market-addons .market-toggle")) b.disabled = true;
      note = addon.enabled ? "turning off…" : addon.installed ? "turning on…" : "downloading and turning on…";
      $("market-status").textContent = note;
      beginRun("addons");
    }
  };
  return toggle;
}

const stateText = (addon) => {
  const run = runs.addons;
  if (run?.state === "running" && addon.id === clicked) return "Installing…";
  if (run?.state === "failed" && addon.id === clicked) return "Failed: see the log";
  return addon.installed ? (addon.enabled ? "Running on this box" : "Downloaded") : "Not downloaded yet";
};

function addonCard(addon, failure) {
  const state = node("span", "market-state", stateText(addon));
  return card(addon.id, addon.name, addon.image, addon.description, addonChips(addon), [state, toggleButton(addon)],
    failure || addon.error, () => openDetail("addon", addon.id));
}

/** A labelled row of the details view; nothing when there is nothing to say. */
function fact(label, text) {
  const row = node("div", "market-fact");
  row.append(node("dt", null, label), node("dd", null, text));
  return row;
}

function detailShell(name, image, chips, description, facts, control, problem, docs) {
  const box = node("article", "market-detail");
  const back = node("button", "chip market-back", "‹ All");
  back.type = "button";
  back.title = "Back to the cards";
  back.onclick = closeDetail;
  const head = node("div", "market-head");
  head.append(back, node("h3", "market-name", name), ...chips);
  const list = node("dl", "market-facts");
  list.append(...facts);
  const foot = node("div", "market-foot");
  foot.append(...control);
  if (docs) foot.append(docs);
  box.append(head, shot(name, image), node("p", "market-desc", description || "No description yet."), list);
  if (problem) box.append(node("p", "market-error", problem));
  box.append(foot);
  return box;
}

const listOr = (items, none) => (items.length ? items.join(", ") : none);

function addonDetails(addon, failure) {
  const adds = addon.adds;
  const needs = addon.requires;
  const facts = [
    fact("Adds", adds ? [
      `panels: ${listOr(adds.panels.map((p) => p.id), "none")}`,
      `jobs: ${listOr(adds.jobs.map((j) => j.id), "none")}`,
      `units: ${listOr(adds.units, "none")}`,
      `engine tools: ${listOr(adds.tools, "none")}`].join(" · ") : "Known once it is downloaded."),
    fact("Needs", needs ? `addons: ${listOr(needs.addons, "none")} · apps: ${listOr(needs.apps, "none")}`
      : "Known once it is downloaded."),
    fact("In a fresh install", addon.default ? "On" : "Off"),
    fact("Tier", addon.tier || "unknown"),
    fact("State", stateText(addon)),
  ];
  let docs = null;
  if (addon.docs) {
    docs = node("button", "chip market-docs", "Documentation");
    docs.type = "button";
    docs.title = "Read this addon's page in the reader";
    docs.onclick = () => {
      sendQuiet({ type: "addons.doc", id: addon.id });
    };
  }
  return detailShell(addon.name, addon.image, addonChips(addon), addon.description, facts,
    [node("span", "market-state", stateText(addon)), toggleButton(addon)], failure || addon.error, docs);
}

function companionDetails(option, picked) {
  const chips = [node("span", "chip", option.version)];
  if (option.needs_sudo) chips.push(node("span", "chip warn", "sudo"));
  const facts = [
    fact("Needs", option.needs_sudo ? "A sudo command, printed for you to run" : "Nothing beyond the download"),
    fact("State", option.installed ? "Installed on this box" : "Not installed"),
  ];
  let control;
  if (option.installed) {
    control = [node("span", "market-state", "Installed")];
  } else {
    const tick = document.createElement("input");
    tick.type = "checkbox";
    tick.role = "switch";
    tick.dataset.companion = option.id;
    tick.checked = picked.has(option.id);
    tick.onchange = () => { if (tick.checked) picked.add(option.id); else picked.delete(option.id); };
    const label = node("label", "market-pick");
    label.append(tick, node("span", null, "Install"));
    control = [label];
  }
  let docs = null;
  if (option.docs) {
    docs = node("a", "chip market-docs", "Documentation");
    docs.href = option.docs;
    docs.target = "_blank";
    docs.rel = "noopener noreferrer";
  }
  return detailShell(option.label, option.image, chips, option.why, facts, control, null, docs);
}

function openDetail(kind, id) {
  detail = { kind, id };
  renderAll();
  document.querySelector(`#market-${kind === "addon" ? "addons" : "companions"} .market-back`)?.focus();
}

function closeDetail() {
  const id = detail?.id;
  detail = null;
  renderAll();
  // Back on the grid, focus returns to the card it came from.
  document.querySelector(`[data-card="${CSS.escape(id || "")}"] .market-open`)?.focus();
}

function renderAll() {
  renderAddons();
  if (!$("market-companions").hidden) renderApps();
}

function renderAddons() {
  const box = $("market-addons");
  if (!box) return;
  if (!rows) { box.replaceChildren(node("p", "market-empty", "Reading the catalogue…")); return; }
  if (rows.error && !rows.addons) { box.replaceChildren(node("p", "market-error", rows.error)); return; }
  if (!rows.addons.length) { box.replaceChildren(node("p", "market-empty", "No addons in the catalogue yet.")); return; }
  const open = detail?.kind === "addon" ? rows.addons.find((a) => a.id === detail.id) : null;
  if (open) { box.replaceChildren(addonDetails(open, rows.error && open.id === clicked ? rows.error : null)); return; }
  const grid = node("div", "market-grid");
  grid.append(...rows.addons.map((a) => addonCard(a, rows.error && a.id === clicked ? rows.error : null)));
  box.replaceChildren(grid);
}

function companionCard(option, picked) {
  const chips = [node("span", "chip", option.version)];
  if (option.needs_sudo) chips.push(node("span", "chip warn", "sudo"));
  let control;
  if (option.installed) {
    control = [node("span", "market-state", "Installed"), node("span", "chip ok", "On this box")];
  } else {
    // The same ticks as the setup card's picker; "Save and install" below the grid sends them.
    const tick = document.createElement("input");
    tick.type = "checkbox";
    tick.role = "switch";
    tick.dataset.companion = option.id;
    tick.checked = picked.has(option.id);
    tick.onchange = () => { if (tick.checked) picked.add(option.id); else picked.delete(option.id); };
    const label = node("label", "market-pick");
    label.append(tick, node("span", null, "Install"));
    control = [node("span", "market-state", "Not installed"), label];
  }
  return card(option.id, option.label, option.image, option.why, chips, control, null,
    () => openDetail("companion", option.id));
}

/** The Companions tab: the setup check's companion step, one card per app. */
export function renderApps() {
  const box = $("market-companions");
  if (!box) return;
  const step = model.setup && !model.setup.error ? (model.setup.steps || []).find((s) => s.id === "companions") : null;
  if (!step?.options?.length) {
    box.replaceChildren(node("p", "market-empty", model.setup?.error || "No companion apps to offer."));
    return;
  }
  const picked = seedPicks(step);
  const open = detail?.kind === "companion" ? step.options.find((o) => o.id === detail.id) : null;
  if (open) { box.replaceChildren(companionDetails(open, picked)); return; }
  const grid = node("div", "market-grid");
  grid.append(...step.options.map((o) => companionCard(o, picked)));
  box.replaceChildren(grid);
  if (step.options.some((o) => !o.installed)) {
    // `background`: the install runs on the gateway and shows on the cards, never taking the page to a terminal.
    const save = saveButton(picked, () => { $("market-status").textContent = "saving…"; beginRun("companions"); },
      { background: true });
    save.classList.add("market-save");
    box.append(save);
  }
}

/** An `addons.read` frame: the rows, or the rows after a change. */
export function marketplaceRead(value) {
  rows = value;
  if (value.run) runs = value.run;
  // "hey jarvis" belongs to the Voice addon: its composer choice shows only while that addon is on.
  const wake = $("compose-wake");
  if (wake && value.addons) wake.hidden = !value.addons.some((a) => a.id === "voice" && a.enabled);
  // The setup card lists the same addons: a switch or dismiss from either place re-grades it
  // (and a refusal is said there), the way the companions answer re-reads the check.
  if (value.changed || value.dismissed || value.error) {
    if (value.error) model.setupNote = value.error;
    sendQuiet({ type: "setup" });
  }
  // A change keeps the owner here: the apply runs on the gateway and the cards say how it went.
  if (value.changed) beginRun("addons");
  else if (!ranKind) pollRuns();
  // A refusal belongs beside the card asked for; one with no such card (a failed read) goes on the status line.
  const beside = value.addons?.some((a) => a.id === clicked);
  note = value.error && !beside ? value.error : value.changed ? note : "";
  const status = $("market-status");
  if (status) status.textContent = note;
  renderAll();
  renderRun();
}

// The background runs (the gateway's addons.run): started by a press, polled while one goes.

/** A press started a run of `kind`: poll until the gateway says it ended. */
function beginRun(kind) {
  ranKind = kind;
  waitStart = Date.now();
  logText = null;
  runs = { ...runs, [kind]: { state: "running", error: null } };
  renderRun();
  schedulePoll();
}

function schedulePoll() {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(pollRuns, POLL_MS);
}

function pollRuns() {
  // Without a run of its own, the page still follows one it finds running (a reopened Marketplace).
  const kind = ranKind || Object.keys(runs).find((k) => runs[k]?.state === "running");
  if (!kind) return;
  ranKind = kind;
  sendQuiet({ type: "addons.run", kind });
}

/** The `addons.run` reply: the states, and with `log` the output of the run asked for. */
export function marketplaceRun(value) {
  const kind = ranKind;
  runs = value.run || runs;
  if (kind && runs[kind]?.log !== undefined) logText = { kind, text: runs[kind].log };
  const state = kind ? runs[kind]?.state : null;
  // The run may not have begun when the first poll lands: idle just after a start is not "finished".
  const starting = state === "idle" && Date.now() - waitStart < 5000;
  if (state === "running" || starting) {
    schedulePoll();
  } else if (kind && state) {
    ranKind = null;
    marketplaceAsk();             // the rows and the companion check now say what changed
    sendQuiet({ type: "stack.check" });
    $("market-status").textContent = state === "done" ? "Done." : "";
  }
  renderRun();
  renderAll();
}

function askLog(kind) {
  ranKind = ranKind || kind;
  sendQuiet({ type: "addons.run", kind, log: true });
}

/** The run line under the tabs: progress or result, a Log link on a failure, and the engine restart control. */
function renderRun() {
  const box = $("market-run");
  if (!box) return;
  const parts = [];
  for (const kind of ["addons", "companions"]) {
    const run = runs[kind];
    if (!run || run.state === "idle") continue;
    const what = kind === "addons" ? "Addons" : "Companions";
    const line = node("p", "market-runline " + run.state);
    line.append(node("span", null, run.state === "running" ? `${what}: installing…`
      : run.state === "done" ? `${what}: done.` : `${what}: failed (${run.error || "see the log"}).`));
    if (run.state !== "running") {
      const log = node("button", "chip market-log", "Log");
      log.type = "button";
      log.title = "Show the output of that run";
      log.onclick = () => askLog(kind);
      line.append(log);
    }
    parts.push(line);
  }
  if (logText) {
    const pre = node("pre", "market-logtext", logText.text || "The run wrote nothing.");
    pre.tabIndex = 0;
    parts.push(pre);
  }
  if (pendingStack.restarting.includes("hai-gateway") && !Object.values(runs).some((r) => r?.state === "running")) {
    parts.push(restartControl());
  }
  box.replaceChildren(...parts);
  box.hidden = parts.length === 0;
}

/** The gateway restart apply.sh used to ask about: the header's `stack.refresh`, with its busy check and two-click arm. */
function restartControl() {
  const row = node("p", "market-runline restart");
  const cuts = pendingStack.cuts || [];
  const armed = Date.now() < armedUntil;
  row.append(node("span", null, armed
    ? `Restarting now would cut: ${cuts.join(", ")}. Press again to restart anyway.`
    : "The gateway has to restart to pick up this change."));
  const go = node("button", "chip market-restart", armed ? "Restart anyway" : "Restart gateway");
  go.type = "button";
  go.title = cuts.length ? "Something is running that a restart would cut: the first press only asks" : "Restart the gateway";
  go.onclick = () => {
    if (cuts.length && !armed) {
      armedUntil = Date.now() + ARM_MS;
      renderRun();
      setTimeout(renderRun, ARM_MS + 50);
      return;
    }
    go.disabled = true;
    sendQuiet({ type: "stack.refresh" });
  };
  row.append(go);
  return row;
}

document.addEventListener("hai:stack", (e) => {
  const v = e.detail || {};
  pendingStack = v.error ? { restarting: [], cuts: [] } : { restarting: v.restarting || [], cuts: v.cuts || [] };
  renderRun();
});

export function marketplaceAsk() {
  sendQuiet({ type: "addons" });
  sendQuiet({ type: "setup" });
}

/** The `library.file` answer for the Blueprint tab; false when the reader asked for it instead. */
export function marketplaceBlueprint(value) {
  if (!blueprintAsked || value.id !== "blueprint") return false;
  blueprintAsked = false;
  const host = $("market-blueprint");
  if (value.error) {
    host.replaceChildren(node("p", "market-error", value.error));
    return true;
  }
  renderDocPage(host, value.text, value.id, false);
  blueprintLoaded = true;
  return true;
}

function showTab(name) {
  tab = TABS.includes(name) ? name : "addons";
  for (const b of document.querySelectorAll("#market-tabs .reader-tab")) {
    const on = b.dataset.tab === tab;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", String(on));
  }
  for (const t of TABS) $(`market-${t}`).hidden = t !== tab;
  $("market-status").hidden = tab === "blueprint";
  if (tab === "companions") renderApps();
  if (tab === "blueprint" && !blueprintLoaded && !blueprintAsked
      && sendQuiet({ type: "library.read", id: "blueprint" })) {
    blueprintAsked = true;
    $("market-blueprint").replaceChildren(node("p", "market-empty", "Reading the blueprint…"));
  }
}

/** Open the Marketplace on `name` (Addons by default); a panel already open just changes tab. */
export function openMarketplace(name = "addons") {
  if (window.haiPanels?.isOpen(SURFACE)) { showTab(name); return; }
  pending = name;
  window.haiPanels?.open(SURFACE);
}

/** The setup check says the box is installed (nothing blocking): ask once per page whether this is the box's first look. */
export function maybeIntro() {
  const state = model.setup;
  if (introAsked || !state || state.error) return;
  if ((state.steps || []).some((s) => !s.ok && s.blocking)) return;
  introAsked = sendQuiet({ type: "marketplace.intro" });
}

/** The gateway's answer: open on the Addons tab for the first caller on this box, nothing for any later one. */
export function marketplaceIntro(value) {
  if (value?.open) openMarketplace("addons");
}

// A button asking for a tab names it (`data-market-tab`); any other opener lands on Addons, never on a stale tab.
document.addEventListener("click", (e) => {
  const opener = e.target instanceof Element ? e.target.closest(`[data-open-panel="${SURFACE}"]`) : null;
  if (opener) pending = opener.dataset.marketTab || "addons";
}, true);
for (const b of document.querySelectorAll("#market-tabs .reader-tab")) b.onclick = () => showTab(b.dataset.tab);
$("head-market")?.addEventListener("click", () => openMarketplace("addons"));
// Read when the panel comes up, so the rows are never older than the opening.
$("market-addons")?.closest("section")?.addEventListener("hai:panel-open", () => {
  marketplaceAsk();
  showTab(pending ?? "addons");
  pending = null;
});
showTab("addons");
renderAddons();
