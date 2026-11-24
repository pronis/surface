/* The Marketplace, opened on top of the cockpit (overlay.js): a menu with three tabs.

   Addons: one card per catalogue addon, from the `addons.read` frame (src/hai_surface/
   marketplace.py). The switch sends `addons.change`; the gateway clones a missing checkout,
   stores the choice, answers with the rows again and runs the apply in the background: the
   owner stays here, the card says installing, done or failed (with a Log link), and the
   engine restart apply.sh used to ask about is a button (the header's `stack.refresh`, with
   its busy check). A refusal carries `error`, shown on the card that was clicked.
   Pressing a card (not its switch) opens its details in place of the grid: the switch in the
   heading, the picture, the full description, what it adds and needs, and beside them the
   addon's own page (`addons.doc`), rendered in place so reading it never leaves the Marketplace.
   Companions: one card per companion app of the setup check, its version at the top right and
   one action: Install, "Update to <version>" when the installed copy is older than its pin
   (`outdated`), or a quiet Installed. A press sends `companions.install` (one id, never a list);
   the gateway queues it on the companions run, and while that app is the run's `current` its
   card shows a progress bar (the bytes while downloading, the step in words otherwise), "Waiting"
   while it is in the `queue`, and, from the run's `failed` record, the reason in plain words with a
   Log link. The setup card keeps its own ticks and "Save and install" (companions.js).
   Blueprint: docs/hai-os-blueprint.html framed the way the reader frames it, its Ask an AI
   still reaching the Terminal panel (library.js).
   Ways in: openMarketplace(tab) (the header's "+"), any `data-open-panel`, and
   `maybeIntro`, which asks the gateway once per box whether to open by itself. */

import { model, node } from "./model.js";
import { sendQuiet } from "./wire.js";
import { renderDocPage, renderMarkdown } from "./reader.js";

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
const pages = new Map();  // addon id -> its `addons.doc` answer ({text} or {error}); absent while not asked
let pageAsked = null;     // the addon whose page the next `library.file` answer is
let runs = {};        // the gateway's background runs: { addons: {state, error}, companions: {...} }
let ranKind = null;   // the run this page started, whose result the status line reports
let waitStart = 0;    // polls still allowed to read "idle" right after a start (the run may not have begun)
let logText = null;   // the open log: { kind, text }
let pendingStack = { restarting: [], cuts: [] };  // header.js's last `stack.check`
let armedUntil = 0;
const switched = new Set();  // addons whose switch, pressed here, finished: a stale gateway matters only for these
let pollTimer = null;
const asked = new Set();     // companion ids pressed here whose install has not finished: "Starting" until the run names them
const ran = new Set();       // every companion this run named `current`: the ones to show Finishing at its end
const settling = new Set();  // installed by a run that just ended, until the re-read setup check says so (or SETTLE_MS)
const SETTLE_MS = 8000;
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
  // The name is the keyboard way in, and its hit area covers the whole card (style.css stretches it under the
  // card's own controls), so focus and hover draw the card, never just the title.
  const opener = node("button", "market-name market-open", name);
  opener.type = "button";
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

/** The details: heading with the switch, then the picture, description and facts beside the page (if any). */
function detailShell(name, image, chips, description, facts, control, problem, page) {
  const box = node("article", "market-detail");
  const back = node("button", "chip market-back", "‹ All");
  back.type = "button";
  back.title = "Back to the cards";
  back.onclick = closeDetail;
  const head = node("div", "market-head");
  const act = node("div", "market-act");
  act.append(...control);
  head.append(back, node("h3", "market-name", name), ...chips, act);
  box.append(head);
  if (problem) box.append(node("p", "market-error", problem));
  const side = node("div", "market-side");
  const list = node("dl", "market-facts");
  list.append(...facts);
  side.append(shot(name, image), node("p", "market-desc", description || "No description yet."), list);
  const cols = node("div", "market-cols" + (page ? "" : " single"));
  cols.append(side);
  if (page) cols.append(page);
  box.append(cols);
  return box;
}

/** "panels: a, b" for each kind that has something; `none` when no kind has. */
const kinds = (pairs, none) => {
  const said = pairs.filter(([, items]) => items.length).map(([label, items]) => `${label}: ${items.join(", ")}`);
  return said.length ? said.join(" · ") : none;
};

/** The addon's own page, read in place: asked for once per opening, kept for the next. */
function addonPage(addon) {
  const box = node("section", "market-page");
  box.setAttribute("aria-label", `${addon.name} documentation`);
  if (!addon.docs) {
    box.append(node("p", "market-empty", addon.installed ? "This addon has no documentation page yet."
      : "Its documentation arrives with the download."));
    return box;
  }
  const got = pages.get(addon.id);
  if (!got) {
    box.append(node("p", "market-empty", "Reading the documentation…"));
    if (pageAsked !== addon.id && sendQuiet({ type: "addons.doc", id: addon.id })) pageAsked = addon.id;
  } else if (got.error) {
    box.append(node("p", "market-error", got.error));
  } else {
    renderMarkdown(box, got.text);
  }
  return box;
}

function addonDetails(addon, failure) {
  const adds = addon.adds;
  const needs = addon.requires;
  const facts = [
    fact("Adds", adds ? kinds([["panels", adds.panels.map((p) => p.id)], ["jobs", adds.jobs.map((j) => j.id)],
      ["services", adds.units], ["engine tools", adds.tools]], "nothing to switch on") : "Known once it is downloaded."),
    fact("Needs", needs ? kinds([["addons", needs.addons], ["apps", needs.apps]], "nothing else")
      : "Known once it is downloaded."),
    fact("In a fresh install", addon.default ? "On" : "Off"),
  ];
  return detailShell(addon.name, addon.image, addonChips(addon), addon.description, facts,
    [node("span", "market-state", stateText(addon)), toggleButton(addon)], failure || addon.error, addonPage(addon));
}

/** The version, kept at the card's top right whatever the name's length. */
function versionTag(option) {
  const tag = node("span", "market-version", option.version);
  tag.title = `Version ${option.version}`;
  return tag;
}

const PHASES = { download: "Downloading", verify: "Checking the download", unpack: "Unpacking",
  setup: "Setting up", done: "Finishing" };
const megabytes = (n) => (n / 1e6).toFixed(n >= 1e8 ? 0 : 1);

/** Where an app stands in the companions run: installing (its step), waiting, failed, or nothing to say. */
function appRun(id) {
  const run = runs.companions;
  if (run?.state === "running") {
    if (run.current?.id === id) return { kind: "current", ...run.current };
    if ((run.queue || []).includes(id)) return { kind: "waiting" };
    if (asked.has(id)) return { kind: "starting" };
  }
  // A failure is the gateway's per-app record (`failed`), never inferred from which app ran last.
  if (run?.failed?.[id] !== undefined) return { kind: "failed", error: run.failed[id] };
  if (settling.has(id)) return { kind: "current", phase: "done" };
  return null;
}

/** The bar and its words: bytes while downloading (when the size is known), the step in words otherwise. */
function progress(option, at) {
  const box = node("div", "market-progress");
  const words = node("div", "market-progress-words");
  const known = at.kind === "current" && at.phase === "download" && at.total > 0 && at.bytes !== null && at.bytes !== undefined;
  const label = at.kind === "waiting" ? "Waiting" : at.kind === "starting" ? "Starting"
    : (at.update && at.phase === "download" ? "Downloading the update" : PHASES[at.phase] || "Installing");
  words.append(node("span", "market-progress-phase", label));
  if (known) words.append(node("span", "market-progress-size", `${megabytes(at.bytes)} of ${megabytes(at.total)} MB`));
  const bar = node("div", "market-bar" + (known ? "" : at.kind === "waiting" ? " waiting" : " busy"));
  bar.setAttribute("role", "progressbar");
  bar.setAttribute("aria-label", `${option.label}: ${label}`);
  if (known) {
    const done = Math.min(1, at.bytes / at.total);
    bar.setAttribute("aria-valuemin", "0");
    bar.setAttribute("aria-valuemax", "100");
    bar.setAttribute("aria-valuenow", String(Math.round(done * 100)));
    bar.style.setProperty("--done", done.toFixed(3));
  }
  bar.append(node("span", "market-bar-fill"));
  box.append(words, bar);
  return box;
}

/** A companion's one action: its progress while the run holds it, else Install, Update to X, or Installed. */
function appAction(option) {
  const at = appRun(option.id);
  if (at && at.kind !== "failed") return [progress(option, at)];
  const parts = [];
  if (option.installed && !option.outdated) {
    parts.push(node("span", "market-installed", "Installed"));
  } else {
    const go = node("button", "market-install" + (option.outdated ? " update" : ""),
      at ? "Try again" : option.outdated ? `Update to ${option.version}` : "Install");
    go.type = "button";
    go.dataset.install = option.id;
    go.title = option.outdated ? `Replace the installed copy with version ${option.version}`
      : `Download and install ${option.label} ${option.version}`;
    go.onclick = () => {
      if (!sendQuiet({ type: "companions.install", id: option.id, update: !!option.outdated })) return;
      asked.add(option.id);
      beginRun("companions");
      renderApps();
    };
    parts.push(go);
  }
  if (option.needs_sudo) {
    const sudo = node("span", "chip warn market-sudo", "sudo");
    sudo.title = "Its last step is a sudo command, printed in the log for you to run";
    parts.push(sudo);
  }
  return parts;
}

/** A failure in the person's words: an exit code alone (a script's name) says nothing, so only the sentence
 *  stays and the Log has the rest; a real reason is kept, its URL left to the Log and the tooltip. */
export function failureWords(error) {
  const why = (error || "").replace(/\s*https?:\/\/\S+/g, "").trim().replace(/[\s:.]+$/, "");
  if (!why || /\b(exit(ed)?|status|code)\b[^a-z]*\d+$/i.test(why)) return "The install did not finish.";
  return `The install did not finish: ${why}.`;
}

/** The failure under the action: the run's reason and its Log, the same output the run line shows. */
function appProblem(option) {
  const at = appRun(option.id);
  if (at?.kind !== "failed") return null;
  const line = node("p", "market-error");
  const log = node("button", "chip market-log", "Log");
  log.type = "button";
  log.title = "Show the output of that install";
  log.onclick = () => askLog("companions");
  line.title = at.error || "";
  line.append(node("span", null, failureWords(at.error)), log);
  return line;
}

function companionDetails(option) {
  const facts = [
    fact("Version", option.outdated ? `${option.version} (the installed copy is older)` : option.version),
    fact("Needs", option.needs_sudo ? "A sudo command, printed for you to run" : "Nothing beyond the download"),
    fact("State", option.installed ? "Installed on this box" : "Not installed"),
  ];
  const control = appAction(option);
  if (option.docs) {
    // Another project's documentation is its own site: it opens in a browser tab, never in here.
    const docs = node("a", "chip market-docs", "Project docs ↗");
    docs.href = option.docs;
    docs.target = "_blank";
    docs.rel = "noopener noreferrer";
    control.push(docs);
  }
  const box = detailShell(option.label, option.image, [versionTag(option)], option.why, facts, control, null, null);
  const problem = appProblem(option);
  if (problem) box.querySelector(".market-head").after(problem);
  box.classList.add("app");
  return box;
}

function openDetail(kind, id) {
  detail = { kind, id };
  if (kind === "addon") pages.delete(id);  // each opening reads the page as it is on disk now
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

function companionCard(option) {
  // An app's picture is its icon: shown at icon size, so many more fit on a screen than addons do.
  const li = card(option.id, option.label, option.image, option.why, [versionTag(option)], appAction(option),
    null, () => openDetail("companion", option.id));
  const problem = appProblem(option);
  if (problem) li.querySelector(".market-foot").before(problem);
  li.classList.add("app");
  if (appRun(option.id)?.kind === "current") li.classList.add("busy");
  return li;
}

/** The Companions tab: the setup check's companion step, one card per app. */
export function renderApps() {
  const box = $("market-companions");
  if (!box) return;
  const step = model.setup && !model.setup.error ? (model.setup.steps || []).find((s) => s.id === "companions") : null;
  if (!step?.options?.length) {
    box.replaceChildren(node("p", "market-empty", model.setup?.error || (model.setup ? "No companion apps to offer."
      : "Reading the companion apps…")));
    return;
  }
  for (const o of step.options) if (o.installed && !o.outdated) settling.delete(o.id);
  const open = detail?.kind === "companion" ? step.options.find((o) => o.id === detail.id) : null;
  if (open) { box.replaceChildren(companionDetails(open)); return; }
  // The focus survives a redraw (each poll redraws the cards): it goes back to the same card's control.
  const focus = document.activeElement?.closest?.("#market-companions [data-card]");
  const where = focus && { id: focus.dataset.card, opener: document.activeElement.classList.contains("market-open") };
  const grid = node("div", "market-grid");
  grid.append(...step.options.map((o) => companionCard(o)));
  box.replaceChildren(grid);
  if (where) {
    const again = grid.querySelector(`[data-card="${CSS.escape(where.id)}"]`);
    (where.opener ? again?.querySelector(".market-open") : again?.querySelector(".market-install, .market-log"))?.focus();
  }
}

/** An `addons.read` frame: the rows, or the rows after a change. */
export function marketplaceRead(value) {
  rows = value;
  if (value.run) runs = value.run;
  // "hey jarvis" belongs to the Voice addon: its composer choice shows only while that addon is on.
  if (value.addons) {
    const off = !value.addons.some((a) => a.id === "voice" && a.enabled);
    const field = $("compose-wake-phrase");
    if (off && field) field.hidden = true;
    // While the phrase is being typed, the field stands where the select and pen were.
    for (const id of ["compose-wake", "compose-wake-edit"]) if ($(id)) $(id).hidden = off || !!(field && !field.hidden);
  }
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
  runs = { ...runs, [kind]: { ...runs[kind], state: "running", error: null } };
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
  const apps = runs.companions;
  if (apps?.current?.id) ran.add(apps.current.id);
  for (const id of [apps?.current?.id, ...(apps?.queue || [])]) asked.delete(id);
  // An idle answer in the first seconds after a press is the run not begun yet, not its end.
  const begun = !(apps?.state === "idle" && kind === "companions" && Date.now() - waitStart < 5000);
  if (apps && apps.state !== "running" && begun) {
    // Between the run's end and the re-read check, a card that ran and did not fail says Finishing, not Install again.
    for (const id of ran) if (apps.failed?.[id] === undefined) settling.add(id);
    if (settling.size) setTimeout(() => { settling.clear(); renderApps(); }, SETTLE_MS);
    asked.clear();
    ran.clear();
  }
  if (kind && runs[kind]?.log !== undefined) logText = { kind, text: runs[kind].log };
  const state = kind ? runs[kind]?.state : null;
  // The run may not have begun when the first poll lands: idle just after a start is not "finished".
  const starting = state === "idle" && Date.now() - waitStart < 5000;
  if (state === "running" || starting) {
    schedulePoll();
  } else if (kind && state) {
    ranKind = null;
    if (kind === "addons" && state === "done" && clicked) switched.add(clicked);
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
    // A companion's install shows on its own card: the line speaks only for a failure no card claims.
    if (!run || run.state === "idle" || (kind === "companions" && (run.state !== "failed" || Object.keys(run.failed || {}).length))) continue;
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
  box.replaceChildren(...parts);
  box.hidden = parts.length === 0;
  renderRestart();
}

/** The addons switched here whose engine tools only load on a gateway restart. */
function needsEngine() {
  return (rows?.addons || []).filter((a) => switched.has(a.id) && a.adds?.tools?.length);
}

/** Beside the tabs, and only when justified: the gateway is stale and a switch made here changed its tools. */
function renderRestart() {
  const slot = $("market-restart");
  if (!slot) return;
  const names = needsEngine().map((a) => a.name);
  const show = names.length && pendingStack.restarting.includes("hai-gateway")
    && !Object.values(runs).some((r) => r?.state === "running");
  slot.replaceChildren(...(show ? restartControl(names) : []));
  slot.hidden = !show;
}

/** The gateway restart apply.sh used to ask about: the header's `stack.refresh`, with its busy check and two-click arm. */
function restartControl(names) {
  const cuts = pendingStack.cuts || [];
  const armed = Date.now() < armedUntil;
  const say = node("span", "market-restart-note", armed ? `Would cut: ${cuts.join(", ")}`
    : `${names.join(", ")} needs an engine restart`);
  const go = node("button", "chip market-restart", armed ? "Restart anyway" : "Restart engine");
  go.type = "button";
  go.title = cuts.length ? "Something is running that a restart would cut: the first press only asks"
    : "Restart the gateway, so the engine loads the tools of the addons switched here";
  go.onclick = () => {
    if (cuts.length && !armed) {
      armedUntil = Date.now() + ARM_MS;
      renderRestart();
      setTimeout(renderRestart, ARM_MS + 50);
      return;
    }
    go.disabled = true;
    sendQuiet({ type: "stack.refresh" });
  };
  return [say, go];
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

/** A `library.file` answer the Marketplace asked for (an addon's page, the Blueprint tab); false when the reader did. */
export function marketplaceFile(value) {
  // An error answer carries no id: it is the page's when one is outstanding, the reader's otherwise.
  if (pageAsked && (value.id === `addon:${pageAsked}` || (value.error && !value.id))) {
    const id = pageAsked;
    pages.set(id, value.error ? { error: value.error } : { text: value.text });
    pageAsked = null;
    // Only the page is redrawn, so the focus (on ‹ All, or the switch) stays where the owner left it.
    const addon = detail?.kind === "addon" && detail.id === id ? rows?.addons?.find((a) => a.id === id) : null;
    if (addon) document.querySelector("#market-addons .market-page")?.replaceWith(addonPage(addon));
    return true;
  }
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
