/* The Marketplace, opened on top of the cockpit (overlay.js): a menu with three tabs.

   Addons: one card per catalogue addon, from the `addons.read` frame (src/surface/
   marketplace.py), its illustration (`art`) on the card, its screenshot (`image`) in the details.
   The switch (role switch) sends `addons.change`; the gateway clones a missing checkout,
   stores the choice, answers with the rows again and runs the apply in the background: the
   owner stays here, the card says what the change is doing or why it failed (with a Log link), and the
   engine restart apply.sh used to ask about is a button (the header's `stack.refresh`, with
   its busy check). A refusal carries `error`, shown on the card that was clicked.
   Pressing an addon card (not its switch) opens its details in place of the grid: the switch in the
   heading, the picture, the full description, what it adds and needs, and beside them the
   addon's own page (`addons.doc`), rendered in place so reading it never leaves the Marketplace.
   The details of an addon that is on also carry a switch per background job it brings, the Background panel's
   own (`jobs.save`); its card says when all of them are off.
   Companions: one card per companion app of the setup check, its version at the top right and
   one action: Install, "Update to <version>" when the installed copy is older than its pin
   (`outdated`), or a quiet Installed. A press sends `companions.install` (one id, never a list);
   the gateway queues it on the companions run, and while that app is the run's `current` its
   card shows a progress bar (the bytes while downloading, the step in words otherwise), "Waiting"
   while it is in the `queue`, and, from the run's `failed` record, the reason in plain words with a
   Log link. A companion card has no details view: its Docs link opens the project's own documentation
   in a browser tab. The setup card keeps its own ticks and "Save and install" (companions.js).
   Blueprint: docs/blueprint.json drawn by blueprint.js in its own pane, the way the
   reader draws it (library.js mountBlueprintPage): library links, Ask an AI and Share.
   Ways in: openMarketplace(tab) (the window menu's "+"), any `data-open-panel`, and the
   welcome tour's Marketplace steps (tour.js); it never opens by itself. */

import { model, node } from "./model.js";
import { takeOut, putBack } from "./overlay.js";
import { sendQuiet } from "./wire.js";
import { NAME } from "./name.js";
import { renderMarkdown } from "./reader.js";
import { markTerms } from "./lexicon.js";
import { libraryFile, mountBlueprintPage } from "./library.js";
import { seam } from "./seam.js";
import { Panel } from "./panel.js";
import { pressedTwice } from "./jobs.js";

const SURFACE = "marketplace";
const panel = new Panel(SURFACE, { refresh: () => {} });
const TABS = ["addons", "companions", "blueprint"];
let rows = null;      // the last `addons.read` value: { addons: [...] } or { error }
let clicked = null;   // the addon id the last change was asked for, which the reply's error belongs to
let note = "";
let switching = null; // { id, words }: the addon whose switch was pressed here, and what its run is doing
let tab = "addons";
let pending = null;   // the tab the next opening asks for; none means the Addons tab
let blueprintAsked = false;
let blueprintLoaded = false;
let detail = null;    // the addon id whose details replace the grid
const pages = new Map();  // addon id -> its `addons.doc` answer ({text} or {error}); absent while not asked
let pageAsked = null;     // the addon whose page the next `library.file` answer is
let jobRows = new Map();  // job id -> its `jobs.read` row
let jobAsked = false; // a job switch pressed here is waiting for its answer
let jobError = "";    // why the last one was refused
let runs = {};        // the gateway's background runs: { addons: {state, error}, companions: {...} }
let ranKind = null;   // the run this page started, whose result the status line reports
let waitStart = 0;    // polls still allowed to read "idle" right after a start (the run may not have begun)
let logText = null;   // the open log: { kind, text }
let pendingStack = { restarting: [], cuts: [] };  // header.js's last `stack.check`
let armedUntil = 0;
let armedOn = null;   // { id, until }: an addon with a warning whose switch was pressed once; a second press turns it on
const switched = new Set();  // addons whose switch, pressed here, finished: a stale gateway matters only for these
const offered = new Set();   // addons whose switch-on, pressed here, finished: their suggestions show on the card
const later = new Set();     // "addon/app" suggestions the owner put off with Not now; kept in this page only, never stored
let pollTimer = null;
const asked = new Set();     // companion ids pressed here whose install has not finished: "Starting" until the run names them
const ran = new Set();       // every companion this run named `current`: the ones to show Finishing at its end
const settling = new Set();  // installed by a run that just ended, until the re-read setup check says so (or SETTLE_MS)
const SETTLE_MS = 8000;
// `poll-ms` in the URL is for cockpit/selftest.py, whose fake run advances one step per poll; the window never sets it.
const POLL_MS = Number(new URLSearchParams(location.search).get("poll-ms")) || 1500;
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

/** The common card: picture, name and chips, a few plain words, and the control (in a footer, when given). */
function card(id, name, image, description, chips, control, problem, open) {
  const li = node("article", "market-card");
  li.dataset.card = id;
  const body = node("div", "market-body");
  const head = node("div", "market-head");
  // With details to open, the name is the keyboard way in, and its hit area covers the whole card (style.css
  // stretches it under the card's own controls), so focus and hover draw the card, never just the title.
  const title = open ? node("button", "market-name market-open", name) : node("h3", "market-name", name);
  if (open) { title.type = "button"; title.onclick = open; }
  head.append(title, ...chips);
  body.append(head, node("p", "market-desc", description || "No description yet."));
  if (problem) body.append(typeof problem === "string" ? node("p", "market-error", problem) : problem);
  li.append(shot(name, image), body);
  // An addon's switch sits in the head, so its card has no footer and ends with its text.
  if (control.length) {
    const foot = node("div", "market-foot");
    foot.append(...control);
    li.append(foot);
  }
  if (open) li.onclick = (e) => { if (e.target instanceof Element && !e.target.closest("button, a, label, input")) open(); };
  return li;
}

const STABILITY = {
  stable: { tone: "ok", title: "Stable: in daily use, expected to work" },
  beta: { tone: "warn", title: "Beta: works, with rough edges still being fixed" },
  experimental: { tone: "bad", title: "Experimental: not ready, expect it to break" },
};

function addonChips(addon) {
  const chips = [];
  if (addon.new) {
    const mark = node("span", "chip warn market-new", "new");
    mark.title = "You have not looked at this addon yet: switching it, or Keep as is on the setup card, clears this";
    chips.push(mark);
  }
  // How far along it is, on every card that says so: green stable, amber beta, red experimental; an addon
  // this box's git server does not carry (a stranger on the public repos) is still in development, whatever its row says.
  const level = addon.unpublished ? { tone: "bad", title: "In development: not published yet, so it cannot be downloaded from here" }
    : STABILITY[addon.stability];
  if (level) {
    const mark = node("span", `chip ${level.tone} market-stability`,
      addon.unpublished ? "In development" : addon.stability[0].toUpperCase() + addon.stability.slice(1));
    mark.title = level.title;
    chips.push(mark);
  }
  // Every addon the composition ships is supported, so a badge there says nothing: only the exception is marked.
  // An addon not downloaded (or unpublished) has no manifest here to name its tier: no badge rather than "Unknown".
  const tier = addon.tier;
  if (tier && tier !== "supported") {
    const mark = node("span", "chip market-tier", tier[0].toUpperCase() + tier.slice(1));
    mark.title = tier === "community" ? `Made by its community: ${NAME} does not maintain it` : `Tier "${tier}" in the catalogue`;
    chips.push(mark);
  }
  return chips;
}

/** The switch: one press asks the gateway, which stores the choice and runs the apply in the background. */
function addonSwitch(addon) {
  // Disabling is not destructive: it never deletes the checkout, so a single press is enough.
  const on = !!addon.enabled;
  const toggle = node("button", "market-switch");
  toggle.type = "button";
  toggle.setAttribute("role", "switch");
  toggle.setAttribute("aria-checked", String(on));
  toggle.setAttribute("aria-label", `${addon.name} on this box`);
  toggle.title = on ? "Turn off (the checkout stays on disk)" : addon.installed ? "Turn on" : "Download and turn on";
  toggle.disabled = runs.addons?.state === "running" || (addon.unpublished && !on);
  if (addon.unpublished && !on) toggle.title = "In development: not published yet";
  if (armedOn?.id === addon.id) toggle.title = "Press again to turn on";
  toggle.onclick = () => {
    // Turning on an addon with a warning arms first: the card says the risk, a second press within ARM_MS confirms.
    if (!on && addon.warning && !(armedOn?.id === addon.id && Date.now() < armedOn.until)) {
      armedOn = { id: addon.id, until: Date.now() + ARM_MS };
      setTimeout(() => { if (armedOn && Date.now() >= armedOn.until) { armedOn = null; renderAddons(); } }, ARM_MS + 50);
      renderAddons();
      return;
    }
    armedOn = null;
    clicked = addon.id;
    if (!sendQuiet({ type: "addons.change", action: on ? "disable" : "enable", ids: [addon.id] })) return;
    switching = { id: addon.id, enabling: !on,
      words: on ? "Turning off…" : addon.installed ? "Turning on…" : "Downloading and turning on…" };
    // The knob moves at the press; the rows the gateway answers with then say the same.
    toggle.setAttribute("aria-checked", String(!on));
    for (const b of document.querySelectorAll("#market-addons .market-switch")) b.disabled = true;
    beginRun("addons");
    renderAddons();
  };
  return toggle;
}

/** The background jobs an addon that is on brings, as the Background panel lists them. */
const addonJobs = (addon) => (addon.enabled ? addon.adds?.jobs || [] : []).map((j) => jobRows.get(j.id)).filter(Boolean);

/** On the card: an addon whose jobs are all off does nothing in the background, which its own switch cannot say. */
function jobsOff(addon) {
  const jobs = addonJobs(addon);
  if (!jobs.length || jobs.some((j) => j.enabled)) return [];
  return [node("span", "market-state market-jobs-off", jobs.length > 1
    ? `Its ${jobs.length} background jobs are off. Open this card to switch them on.`
    : "Its background job is off. Open this card to switch it on.")];
}

/** In the details: each job with its switch, the same one the Background panel has. */
function jobSwitches(addon) {
  const jobs = addonJobs(addon);
  if (!jobs.length) return [];
  const box = node("section", "market-jobs");
  box.append(node("h4", "market-jobs-title", "Background jobs"));
  for (const job of jobs) {
    const row = node("div", "market-job");
    const toggle = node("button", "market-switch");
    toggle.type = "button";
    toggle.dataset.job = job.id;
    toggle.setAttribute("role", "switch");
    toggle.setAttribute("aria-checked", String(job.enabled));
    toggle.setAttribute("aria-label", `${job.id} background job`);
    toggle.title = job.enabled ? "Turn this job off" : "Turn this job on";
    toggle.onclick = () => {
      if (!job.enabled && !pressedTwice(job, row, toggle)) return;
      if (!sendQuiet({ type: "jobs.save", change: { job: job.id, enabled: !job.enabled } })) return;
      jobAsked = true;
      toggle.setAttribute("aria-checked", String(!job.enabled));
    };
    const text = node("div", "market-job-text");
    text.append(node("b", null, job.id), node("span", "market-state", job.description || ""));
    row.append(text, toggle);
    box.append(row);
  }
  if (jobError) box.append(node("p", "market-error", jobError));
  return [box];
}

/** `jobs.read` and `jobs.saved`: redrawn only when a switch moved or a press here was answered, so the panel's
 *  minute poll never takes away a warning waiting for its second press. */
function marketplaceJobs(value) {
  const answered = jobAsked;
  if (answered) jobError = value.error ? `Not switched: ${value.error}` : "";
  jobAsked = false;
  const before = jobRows;
  if (!value.error) jobRows = new Map((value.jobs || []).map((j) => [j.id, j]));
  if (answered || jobRows.size !== before.size || [...jobRows].some(([id, j]) => before.get(id)?.enabled !== j.enabled)) renderAddons();
}

/** Under the card's text, only what the switch cannot say: what the press is doing, or that on means a download. */
function addonState(addon) {
  const run = runs.addons?.state;
  const text = run === "running" && switching?.id === addon.id ? switching.words
    : run === "failed" && addon.id === clicked ? ""
    // `download`: the size of the apps it needs that are not on the box yet (the Voice engines, 1.7 GB).
    : addon.unpublished && !addon.enabled ? "In development: not published yet"
    : addon.download && !addon.enabled ? `Downloads ${addon.download} when switched on`
    : addon.installed ? "" : "Downloads when switched on";
  // A power the person should know the addon has (the catalogue's `warning`), for as long as it is on.
  const armed = armedOn?.id === addon.id && !addon.enabled;
  const warns = addon.warning && (armed || addon.enabled || (switching?.id === addon.id && switching.enabling))
    ? [node("p", "market-warn", armed ? `Risky: ${addon.warning} Press the switch again to turn it on.` : addon.warning)] : [];
  return [...(text ? [node("span", "market-state", text)] : []), ...warns];
}

/** A failed switch: the run's reason in plain words and its Log, under the card's text like a companion's.
 *  An app the addon brings (the Voice engines) has no Companions card, so its download shows here: its bar while
 *  the companions run holds it, its failure after. */
function addonProblem(addon, failure) {
  if (failure || addon.error) return failure || addon.error;
  for (const id of addon.missing_apps || []) {
    const at = appRun(id);
    if (!at) continue;
    if (at.kind !== "failed") return progress({ label: addon.name }, at);
    const line = node("p", "market-error");
    const log = node("button", "chip market-log", "Log");
    log.type = "button";
    log.title = "Show the output of that download";
    log.onclick = () => askLog("companions");
    line.title = at.error || "";
    line.append(node("span", null, failureWords(at.error, "The download")), log);
    return line;
  }
  const run = runs.addons;
  if (run?.state !== "failed" || addon.id !== clicked) return null;
  const line = node("p", "market-error");
  const log = node("button", "chip market-log", "Log");
  log.type = "button";
  log.title = "Show the output of that run";
  log.onclick = () => askLog("addons");
  line.title = run.error || "";
  line.append(node("span", null, failureWords(run.error, "The change")), log);
  return line;
}

function addonCard(addon, failure) {
  // The card shows the addon's illustration (one style for all, there before a download); the details its screenshot.
  // The switch at the top right, beside the name it switches; its words, when it has any, under the text.
  const li = card(addon.id, addon.name, addon.art || addon.image, addon.description,
    [...addonChips(addon), addonSwitch(addon)], [], addonProblem(addon, failure), () => openDetail(addon.id));
  // Its chips sit on the picture's top left corner, the switch on its right, so the name keeps its line whole.
  const badges = node("div", "market-badges");
  badges.append(...li.querySelectorAll(".market-head > .chip"));
  if (badges.childElementCount) li.prepend(badges);
  // A required app it does not bring itself (Tailscale for Messages) is named too, so it is seen before the switch.
  const needed = (addon.needs || []).filter((a) => !addon.brings?.some((b) => b.id === a.id));
  li.querySelector(".market-desc").after(...withLine(addon.brings), ...withLine(needed, "Needs "), ...addonState(addon), ...jobsOff(addon));
  li.querySelector(".market-body").append(...suggestions(addon), ...(offered.has(addon.id) ? dashboardOffer(addon) : []));
  return li;
}

/** "Comes with Actual Budget": the companions installed with the addon, before and after a clone. An older composition
 *  sends no `brings`, and then nothing is said. */
function withLine(apps, words = "Comes with ") {
  if (!apps?.length) return [];
  const line = node("p", "market-with", words);
  line.append(...appLinks(apps));
  return [line];
}

/** Companions named on an addon, each an appLink, joined the way the sentence reads them ("A and B"). */
function appLinks(apps) {
  return apps.flatMap((a, i) => (i ? [" and ", appLink(a)] : [appLink(a)]));
}

/** A companion an addon names (Comes with, Goes well with): its icon and name, one press from its card on the
 *  Companions tab. The icon is the one its card shows, or the card's initial letter. */
function appLink(app) {
  const go = node("button", "market-app");
  go.type = "button";
  go.dataset.app = app.id;
  go.title = `Show ${app.label} on the Companions tab`;
  go.append(shot(app.label, app.image), node("span", "market-app-name", app.label));
  go.onclick = () => showApp(app.id);
  return go;
}

let found = null;   // the companion card an appLink pressed to: drawn as focused until the focus goes elsewhere
let seek = false;   // that card still to bring into view and focus (renderApps does, once it is drawn)

/** The Companions tab with one app's card in view and focused, now or when the setup check's rows arrive. */
function showApp(id) {
  found = id;
  seek = true;
  showTab("companions");
}

/** Start one companion's install: the request the Companions tab's Install sends, and the same run to follow. */
function installApp(option) {
  if (!sendQuiet({ type: "companions.install", id: option.id, update: !!option.outdated })) return;
  asked.add(option.id);
  beginRun("companions");
  renderAll();
}

/** A suggested companion's Get button (the details' fact and the strip share it). */
function getButton(app) {
  const go = node("button", "market-install market-get", `Get ${app.label}`);
  go.type = "button";
  go.dataset.get = app.id;
  go.title = `Download and install ${app.label}`;
  go.onclick = () => installApp(app);
  return go;
}

/** Right after a switch-on made here succeeds, each companion that goes well with the addon and is not on the box:
 *  Get (the press installs, nothing before it) or Not now (hidden until the page reloads). Its install shows the
 *  Companions tab's own progress. */
function suggestions(addon) {
  if (!addon.enabled || !offered.has(addon.id)) return [];
  return (addon.suggests || []).filter((a) => !a.installed && !later.has(`${addon.id}/${a.id}`)).map((app) => {
    const row = node("div", "market-suggest");
    row.dataset.suggest = app.id;
    const at = appRun(app.id);
    if (at && at.kind !== "failed") { row.append(goesWell(app), progress(app, at)); return row; }
    const defer = node("button", "chip market-later", "Not now");
    defer.type = "button";
    defer.dataset.later = app.id;
    defer.setAttribute("aria-label", `Not now: hide the ${app.label} suggestion`);
    defer.onclick = () => {
      later.add(`${addon.id}/${app.id}`);
      renderAddons();
      document.querySelector(`#market-addons [data-card="${CSS.escape(addon.id)}"] .market-open`)?.focus();
    };
    row.append(goesWell(app), getButton(app), defer);
    const problem = appProblem(app);
    if (problem) row.append(problem);
    return row;
  });
}

function goesWell(app) {
  const text = node("span", "market-suggest-text", "Goes well with ");
  text.append(appLink(app));
  return text;
}

/** A labelled row of the details view: text, or nodes. */
function fact(label, text) {
  const row = node("div", "market-fact");
  const dd = node("dd");
  dd.append(...[text].flat());
  row.append(node("dt", null, label), dd);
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
  // ‹ All at the left, the switch at the right; the name heads the text, beside the picture.
  head.append(back, ...control);
  box.append(head);
  const title = node("div", "market-title");
  title.append(node("h3", "market-name", name), ...chips);
  if (problem) box.append(typeof problem === "string" ? node("p", "market-error", problem) : problem);
  const side = node("div", "market-side");
  const list = node("dl", "market-facts");
  list.append(...facts);
  side.append(zoomable(shot(name, image), name), node("p", "market-desc", description || "No description yet."), list);
  const cols = node("div", "market-cols" + (page ? "" : " single"));
  cols.append(title, side);
  if (page) cols.append(page);
  box.append(cols);
  return box;
}

/** The details' picture opens over the whole Marketplace on a click (or Enter), and a second click shrinks it back. */
function zoomable(box, name) {
  if (!box.querySelector("img")) return box;
  box.classList.add("zoomable");
  box.tabIndex = 0;
  box.setAttribute("role", "button");
  const set = (on) => {
    box.classList.toggle("zoomed", on);
    box.setAttribute("aria-expanded", String(on));
    box.setAttribute("aria-label", on ? `Shrink the picture of ${name}` : `Show the picture of ${name} full size`);
    box.title = on ? "Click to shrink" : "Click to see it full size";
  };
  set(false);
  box.onclick = () => set(!box.classList.contains("zoomed"));
  box.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); box.click(); } };
  return box;
}

/** "panels: a, b" for each kind that has something; `none` when no kind has. */
const kinds = (pairs, none) => {
  const said = pairs.filter(([, items]) => items.length).map(([label, items]) => `${label}: ${items.join(", ")}`);
  return said.length ? said.join(" · ") : none;
};

/** The details' Needs: its addons in words, each required app as its companion link with whether it is on the box
 *  (an older composition sends no `needs`, and an app without a card keeps its id). */
function needsParts(addon) {
  const { addons, apps } = addon.requires;
  const cards = new Map((addon.needs || []).map((a) => [a.id, a]));
  const parts = addons.length ? [node("span", "market-line", `addons: ${addons.join(", ")}`)] : [];
  for (const id of apps) {
    const a = cards.get(id);
    const part = node("span", "market-goes");
    part.append(...(a ? [appLink(a), node("span", a.installed ? "market-installed" : "market-absent",
      a.installed ? "installed" : "not installed")] : [`app: ${id}`]));
    parts.push(part);
  }
  return parts.length ? parts : "nothing else";
}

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
    markTerms(box);
    // The page's own "# Title" repeats the name the details already head the text with.
    if (box.firstElementChild?.matches("h2.md-h")) box.firstElementChild.remove();
  }
  return box;
}

function addonDetails(addon, failure) {
  const adds = addon.adds;
  const needs = addon.requires;
  const facts = [
    fact("Adds", adds ? kinds([["panels", adds.panels.map((p) => p.id)], ["jobs", adds.jobs.map((j) => j.id)],
      ["services", adds.units], ["engine tools", adds.tools]], "nothing to switch on") : "Known once it is downloaded."),
    fact("Needs", needs ? needsParts(addon) : "Known once it is downloaded."),
    fact("In a fresh install", addon.default ? "On" : "Off"),
    ...aboutFacts(addon.about),
  ];
  if (addon.brings?.length) facts.push(fact("Comes with", appLinks(addon.brings)));
  // The parts that are not companions (a server, a bridge) and what it needs on the box, in the catalogue's words.
  const lines = (list) => list.map((t) => node("span", "market-line", t));
  if (addon.includes?.length) facts.push(fact("Also installs", lines(addon.includes)));
  if (addon.uses?.length) facts.push(fact("Uses", lines(addon.uses)));
  if (addon.suggests?.length) {
    const list = addon.suggests.map((a) => {
      const part = node("span", "market-goes");
      const at = appRun(a.id);
      part.append(appLink(a), a.installed ? node("span", "market-installed", "installed")
        : at && at.kind !== "failed" ? node("span", "market-state", "installing…") : getButton(a));
      return part;
    });
    facts.push(fact("Goes well with", list));
  }
  const box = detailShell(addon.name, addon.image || addon.art, addonChips(addon), addon.description, facts,
    [...addonState(addon), addonSwitch(addon)], addonProblem(addon, failure), addonPage(addon));
  box.querySelector(".market-cols").before(...suggestions(addon), ...dashboardOffer(addon), ...jobSwitches(addon));
  return box;
}

/** "6.1 GB", "401 MB", "120 KB": a size in the units a file manager uses. */
function sizeWords(bytes) {
  const [n, unit] = bytes >= 1e9 ? [bytes / 1e9, "GB"] : bytes >= 1e6 ? [bytes / 1e6, "MB"] : [bytes / 1e3, "KB"];
  return `${n >= 10 ? Math.round(n) : n.toFixed(1)} ${unit}`;
}

/** "28 Nov 2026" from the "2026-11-28" addons.py sends (noon, so no time zone moves the day). */
const dayWords = (day) => new Date(`${day}T12:00:00`).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });

/** What a downloaded addon's folder says of it (addons.py about()): its size on disk, its version and when it was
 *  first made and last changed. Before a download there is nothing to read, and the facts say so. */
function aboutFacts(about) {
  if (!about) return [fact("Size on disk", "Known once it is downloaded.")];
  const out = [fact("Size on disk", sizeWords(about.size))];
  if (about.version) out.push(fact("Version", about.updated ? `${about.version}, updated ${dayWords(about.updated)}` : about.version));
  if (about.created) out.push(fact("First made", dayWords(about.created)));
  return out;
}

/** The version, kept at the card's top right whatever the name's length. */
function versionTag(option) {
  const tag = node("span", "market-version", option.version);
  tag.title = `Version ${option.version}`;
  return tag;
}

const PHASES = { download: "Downloading", verify: "Checking the download", unpack: "Unpacking",
  setup: "Setting up", done: "Finishing" };
// Whole megabytes from 10 MB up: the decimal is noise there, and the words share a row with the Docs link.
const megabytes = (n) => (n / 1e6).toFixed(n >= 1e7 ? 0 : 1);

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
    go.onclick = () => installApp(option);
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
export function failureWords(error, what = "The install") {
  const why = (error || "").replace(/\s*https?:\/\/\S+/g, "").trim().replace(/[\s:.]+$/, "");
  if (!why || /\b(exit(ed)?|status|code)\b[^a-z]*\d+$/i.test(why)) return `${what} did not finish.`;
  return `${what} did not finish: ${why}.`;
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

// An installed, switched-on addon's own grid panels live in its details while they are open, moved
// there (a script holds the node) and put back exactly where they were on every redraw and close.
let borrowed = [];  // { section, held }
let own = null;      // the box holding them, kept across redraws of the same details
let lentTo = null;   // the addon whose details hold them
const placeNotes = new Map();  // addon id -> { kind, text, surfaces }: what the last "Add to dashboard" press said
let shownPage = null;
document.addEventListener("pronis:layout", (e) => {
  shownPage = e.detail.current?.id ?? null;  // none while a layout is first read
  // A page switch makes no note untrue, and one can fire mid-press (placeUnplaced shows the page): redraw only if a note changed.
  if (dropStaleNotes()) renderAddons();
});
// A later save the socket took makes "could not be saved" untrue. Read after wire.js has set `sent`.
document.addEventListener("pronis:layout-save", (e) => setTimeout(() => {
  if (!e.detail.sent) return;
  let dropped = false;
  for (const [id, note] of placeNotes) if (note.kind === "unsaved") { placeNotes.delete(id); dropped = true; }
  if (dropped) renderAddons();
}));
// Leaving edit mode ends the refusal it caused.
new MutationObserver(() => { if (dropStaleNotes()) renderAddons(); })
  .observe(document.body, { attributes: true, attributeFilter: ["data-edit"] });

function returnPanels() {
  const any = borrowed.length > 0;
  for (const { section, held } of borrowed) putBack(held, section);
  borrowed = [];
  own = null;
  lentTo = null;
  // The page shown may have changed while they were lent (a shortcut, the tour): each panel goes back to where
  // that page puts it, not where it stood when it was taken.
  if (any && shownPage) window.CockpitLayout.showPage(shownPage);
}

/** Move the addon's grid panels into `box`, above its documentation. A redraw of the same details keeps the
 *  panels already lent where they are and adds only one mounted since (just switched on), so a poll neither
 *  moves nor reopens them. */
function borrowPanels(addon, box) {
  // A redraw of the details inside a closed Marketplace (a run's last poll) must not take panels off the grid.
  if (!addon.enabled || !box.checkVisibility()) return;
  if (lentTo !== addon.id) { returnPanels(); own = node("div", "market-own"); lentTo = addon.id; }
  for (const surface of window.CockpitAddons?.surfacesOf(addon.id) || []) {
    const section = document.querySelector(`#grid > section[data-surface="${CSS.escape(surface)}"]`);
    if (!section) continue;  // already lent, not mounted (its script failed), or on top of the screen
    borrowed.push({ section, held: takeOut(section) });
    own.append(section);
    // Not bubbling: the Marketplace's own listener for this event would read it as the Marketplace opening.
    section.dispatchEvent(new CustomEvent("pronis:panel-open", { detail: { surface } }));
  }
  if (own.children.length) box.querySelector(".market-cols").before(own);
}

/** The addon was just switched on: mount the panels the page has not yet, so its details can show them. The
 *  dashboard's layout is left as the person arranged it; "Add to dashboard" is the only way a panel is placed. */
async function mountSwitchedOn() {
  await window.CockpitAddons?.load();
  renderAddons();
}

/** The addon's panels that are mounted but on no page: a switched-on addon's new panel, or one the person took off. */
const offPage = (addon) => addon.enabled
  ? (window.CockpitAddons?.surfacesOf(addon.id) || []).filter((s) => !window.CockpitLayout.isPlaced(s)) : [];

/** What a press of "Add to dashboard" did, in words: `result` is what `placeUnplaced` answered. */
function placeSaid(result) {
  if (result.pages.length) {
    return result.sent ? { kind: "placed", tail: "." }
      : { kind: "unsaved", tail: ", but the layout could not be sent to the gateway. The page stays until the layout is saved again or the cockpit reloads." };
  }
  return {
    edit: { kind: "edit", text: "Leave edit mode first, then press Add to dashboard again." },
    "no-layout": { kind: "no-layout", text: "Your layout is not loaded yet. Try again in a moment." },
    named: { kind: "named", text: `Already on the page ${result.named.join(", ")}.` },
    missing: { kind: "missing", text: "Its panel is not loaded yet. Reload the cockpit and try again." },
  }[result.why];
}

/** The words of a note that names the page: read from the layout as it is now, so a renamed page is named right. */
const pageWords = (note) => {
  const titles = window.CockpitLayout.pages.filter((p) => p.items.some((it) => note.surfaces.includes(it.surface))).map((p) => p.title);
  return `Added to the page ${titles.join(", ")}${note.tail}`;
};

/** Forget each note whose state no longer holds (the panel left its page, edit mode ended, the layout loaded) and
 *  re-word the ones naming a page; true when a note went or changed. */
function dropStaleNotes() {
  const holds = {
    edit: () => !!document.body.dataset.edit,
    "no-layout": () => !window.CockpitLayout.doc,
    missing: (n) => n.surfaces.some((s) => !document.querySelector(`#grid section[data-surface="${CSS.escape(s)}"]`)),
  };
  let dropped = false;
  for (const [id, note] of placeNotes) {
    if (!(holds[note.kind] || ((n) => n.surfaces.every((s) => window.CockpitLayout.isPlaced(s))))(note)) {
      placeNotes.delete(id);
      dropped = true;
    } else if (note.tail !== undefined && note.text !== pageWords(note)) {
      note.text = pageWords(note);
      dropped = true;
    }
  }
  return dropped;
}

/** The "Add to dashboard" row, one for the card and the details: the button while the addon's panel is on no
 *  page, and under it what the last press said (the page it went to, or why nothing moved), at the control that
 *  was pressed. A press places the panel on the last page that has room, else on a new page after them; nothing
 *  else places a panel, and one the person removed stays off until they press it. */
function dashboardOffer(addon) {
  const surfaces = offPage(addon);
  const said = placeNotes.get(addon.id);
  if (!surfaces.length && !said) return [];
  // A lone status line is a quiet paragraph; the boxed row is for the button and its words.
  const note = said && node("p", "market-placed", said.text);
  if (note) {
    // The button is gone once the panel is placed: the focus moves here, and a reader announces it.
    note.setAttribute("role", "status");
    note.tabIndex = -1;
    note.dataset.placeNote = addon.id;
  }
  if (!surfaces.length) return [note];
  const row = node("div", "market-suggest market-place");
  const add = node("button", "chip market-add-dashboard", "Add to dashboard");
  add.type = "button";
  add.dataset.addon = addon.id;
  add.dataset.place = addon.id;  // the focus finds it again after a redraw
  add.title = "Place this addon's panel on the last page of your dashboard that has room, or on a new page";
  add.onclick = () => {
    const card = add.closest("[data-card]")?.dataset.card;
    const result = window.CockpitLayout.placeUnplaced(surfaces, addon.name);
    // Only the surfaces it placed: one not mounted yet is not on a page, and would end the line at once.
    const note = { ...placeSaid(result), surfaces: result.pages.length ? result.placed : surfaces };
    if (note.tail !== undefined) note.text = pageWords(note);
    placeNotes.set(addon.id, note);
    renderAddons();
    // Looked up by the addon, never by what had the focus: a click may not focus a button on every engine, and a
    // layout event during the press may have redrawn it. The button while it is still there (a refusal), else the line.
    const scope = (card && document.querySelector(`#market-addons [data-card="${CSS.escape(card)}"]`)) || document.getElementById("market-addons");
    (scope.querySelector(`button[data-place="${CSS.escape(addon.id)}"]`) || scope.querySelector(`[data-place-note="${CSS.escape(addon.id)}"]`))?.focus();
  };
  row.append(node("span", "market-suggest-text", `Its panel${surfaces.length > 1 ? "s are" : " is"} not on your dashboard.`), add);
  if (note) row.append(note);
  return [row];
}

function openDetail(id) {
  detail = id;
  jobError = "";
  pages.delete(id);  // each opening reads the page as it is on disk now
  renderAll();
  document.querySelector("#market-addons .market-back")?.focus();
}

function closeDetail() {
  const id = detail;
  detail = null;
  renderAll();
  // Back on the grid, focus returns to the card it came from.
  document.querySelector(`[data-card="${CSS.escape(id || "")}"] .market-open`)?.focus();
}

const NAME_FLOOR = 0.7;  // the smallest a card's name is drawn, as a share of its size; under it the name ends in "…"

/** Each addon card's name on one line: one wider than its card is drawn smaller (to NAME_FLOOR), never wrapped. Run after
 *  each draw and when the panel's width or its fonts change; a hidden tab (no width) waits for its own draw. */
function fitNames(box) {
  for (const name of box?.querySelectorAll(".market-card:not(.app) .market-name") || []) {
    name.style.fontSize = "";
    if (!name.clientWidth || name.scrollWidth <= name.clientWidth) continue;
    const size = parseFloat(getComputedStyle(name).fontSize);
    name.style.fontSize = `${Math.floor(size * Math.max(NAME_FLOOR, name.clientWidth / name.scrollWidth) * 2) / 2}px`;
    if (name.scrollWidth > name.clientWidth) name.title = name.textContent;
  }
}

function renderAll() {
  renderAddons();
  if (!$("market-companions").hidden) renderApps();
}

function renderAddons() {
  const box = $("market-addons");
  if (!box) return;
  dropStaleNotes();
  // Lent panels go back unless the same details are drawn again, which keep them (borrowPanels).
  if (lentTo !== rows?.addons?.find((a) => a.id === detail && a.enabled)?.id) returnPanels();
  if (!rows) { box.replaceChildren(node("p", "market-empty", "Reading the catalogue…")); return; }
  if (rows.error && !rows.addons) { box.replaceChildren(node("p", "market-error", rows.error)); return; }
  if (!rows.addons.length) { box.replaceChildren(node("p", "market-empty", "No addons in the catalogue yet.")); return; }
  const open = rows.addons.find((a) => a.id === detail);
  // The focus survives a redraw (a press and each poll redraw): it goes back to the same control, found by its own market- class
  // (every chip button starts with `chip`, which the card's non-focusable chips share).
  const had = document.activeElement?.closest?.("#market-addons") ? document.activeElement : null;
  const where = had && { id: had.closest("[data-card]")?.dataset.card, cls: [...had.classList].find((c) => c.startsWith("market-")) || had.classList[0],
    key: had.dataset.get || had.dataset.later || had.dataset.job, place: had.dataset.place || had.dataset.placeNote };
  if (open) {
    box.replaceChildren(addonDetails(open, rows.error && open.id === clicked ? rows.error : null));
    borrowPanels(open, box);
  } else {
    const grid = node("div", "market-grid");
    grid.append(...rows.addons.map((a) => addonCard(a, rows.error && a.id === clicked ? rows.error : null)));
    box.replaceChildren(grid);
    fitNames(box);
  }
  if (where?.place) {
    // Pressed Add to dashboard: the button when it is still there (a refusal), else the line that says what happened.
    const scope = (where.id && box.querySelector(`[data-card="${CSS.escape(where.id)}"]`)) || box;
    // Neither left (its line was dropped, or its panel taken off): the card's open button, or the details' back button.
    (scope.querySelector(`button[data-place="${CSS.escape(where.place)}"]`)
      || scope.querySelector(`[data-place-note="${CSS.escape(where.place)}"]`)
      || scope.querySelector(".market-open, .market-back"))?.focus();
  } else if (where?.cls) {
    const scope = where.id ? box.querySelector(`[data-card="${CSS.escape(where.id)}"]`) : box;
    const same = where.key && scope?.querySelector(`.${CSS.escape(where.cls)}[data-get="${CSS.escape(where.key)}"],`
      + `.${CSS.escape(where.cls)}[data-later="${CSS.escape(where.key)}"],.${CSS.escape(where.cls)}[data-job="${CSS.escape(where.key)}"]`);
    (same || scope?.querySelector(`.${CSS.escape(where.cls)}`))?.focus();
  }
}

/** The project's own documentation: another site, so a browser tab, never the Marketplace. */
function docsLink(option) {
  const docs = node("a", "market-docs", "Docs ↗");
  docs.href = option.docs;
  docs.target = "_blank";
  docs.rel = "noopener noreferrer";
  docs.setAttribute("aria-label", `${option.label} documentation (opens in browser)`);
  docs.title = option.docs;
  return docs;
}

function companionCard(option) {
  // An app's picture is its icon: shown at icon size, so many more fit on a screen than addons do. Its details
  // would hold little beyond the card, so there are none: the action, then the project's docs.
  // The docs link on the left, the action on the right where the card's eye ends.
  const control = appAction(option);
  if (option.docs) control.unshift(docsLink(option));
  const li = card(option.id, option.label, option.image, option.why, [versionTag(option)], control, null, null);
  if (option.addon) {
    const owner = rows?.addons?.find((a) => a.id === option.addon)?.name || option.addon;
    li.querySelector(".market-desc").after(node("p", "market-with", `Comes with ${owner}`));
  }
  const problem = appProblem(option);
  if (problem) li.querySelector(".market-foot").before(problem);
  li.classList.add("app");
  if (option.id === found) { li.classList.add("found"); li.tabIndex = -1; }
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
  // The focus survives a redraw (each poll redraws the cards): it goes back to the same card's control.
  const focus = document.activeElement?.closest?.("#market-companions [data-card]");
  const where = focus && { id: focus.dataset.card, docs: document.activeElement.classList.contains("market-docs") };
  // An app that belongs to an addon is installed with it, yet useful alone: its card says which addon brings it.
  // The AI apps and models come last, under their own heading.
  const shown = step.options;
  const grid = node("div", "market-grid");
  grid.append(...shown.filter((o) => o.section !== "ai").map((o) => companionCard(o)));
  const ai = shown.filter((o) => o.section === "ai");
  const parts = [grid];
  if (ai.length) {
    const aiGrid = node("div", "market-grid");
    aiGrid.append(...ai.map((o) => companionCard(o)));
    parts.push(node("h3", "market-group", "AI apps and models"), aiGrid);
  }
  box.replaceChildren(...parts);
  const sought = seek && box.querySelector(`[data-card="${CSS.escape(found)}"]`);
  if (sought) {
    seek = false;
    sought.scrollIntoView({ block: "nearest" });
    (sought.querySelector(".market-install, .market-log, .market-docs") ?? sought).focus({ preventScroll: true });
  } else if (where) {
    const again = box.querySelector(`[data-card="${CSS.escape(where.id)}"]`);
    (again?.querySelector(where.docs ? ".market-docs" : ".market-install, .market-log") ?? again)?.focus();
  }
}

/** An `addons.read` frame: the rows, or the rows after a change. */
export function marketplaceRead(value) {
  rows = value;
  if (value.run) runs = value.run;
  // "hey jarvis" belongs to the Voice addon: its composer choice shows only while that addon is on.
  if (value.addons) {
    // The Blueprint's "This box" is drawn from these: a changed set redraws it on its next opening.
    const on = value.addons.filter((a) => a.enabled).map((a) => a.id);
    if (String(on) !== String(model.addonsOn)) { model.addonsOn = on; blueprintLoaded = false; }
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
    if (kind === "addons" && state === "done" && clicked) {
      switched.add(clicked);
      // Only a switch-on that finished offers its companions; a turn-off or a failed run withdraws them.
      if (switching?.id === clicked && switching.enabling) {
        offered.add(clicked);
        mountSwitchedOn();
      } else {
        offered.delete(clicked);
        placeNotes.delete(clicked);
      }
    }
    // The setup card's switch says "turning on…" until its run ends; the re-read below redraws it.
    if (kind === "addons" && /turning (on|off)…$/.test(model.setupNote)) {
      model.setupNote = state === "failed" ? `not switched: ${runs.addons.error || "see the Marketplace's log"}` : "";
    }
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
    // An addon's failure is said on the card that was switched (addonProblem), when that card is shown.
    if (kind === "addons" && run.state === "failed" && rows?.addons?.some((a) => a.id === clicked)) continue;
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

/** The addons switched here that change what the engine loads as it starts: its tools, or core code reading the switch. */
function needsEngine() {
  return (rows?.addons || []).filter((a) => switched.has(a.id) && (a.adds?.tools?.length || a.adds?.restart));
}

/** Beside the tabs, and only when justified: the gateway is stale and a switch made here changed what it loads. */
function renderRestart() {
  const slot = $("market-restart");
  if (!slot) return;
  const names = needsEngine().map((a) => a.name);
  const show = names.length && ["pronis-gateway"].some((u) => pendingStack.restarting.includes(u))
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
    : "Restart the gateway, so the engine picks up the addons switched here";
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

document.addEventListener("pronis:stack", (e) => {
  const v = e.detail || {};
  pendingStack = v.error ? { restarting: [], cuts: [] } : { restarting: v.restarting || [], cuts: v.cuts || [] };
  renderRun();
});

export function marketplaceAsk() {
  sendQuiet({ type: "addons" });
  sendQuiet({ type: "setup" });
  sendQuiet({ type: "jobs" });
}

/** A `library.file` answer the Marketplace asked for (an addon's page, the Blueprint tab); false when the reader did. */
export function marketplaceFile(value) {
  // An error answer carries no id: it is the page's when one is outstanding, the reader's otherwise.
  if (pageAsked && (value.id === `addon:${pageAsked}` || (value.error && !value.id))) {
    const id = pageAsked;
    pages.set(id, value.error ? { error: value.error } : { text: value.text });
    pageAsked = null;
    // Only the page is redrawn, so the focus (on ‹ All, or the switch) stays where the owner left it.
    const addon = detail === id ? rows?.addons?.find((a) => a.id === id) : null;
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
  try { mountBlueprintPage(host, value); } catch (err) {
    host.replaceChildren(node("p", "market-error", `The blueprint data does not parse: ${err.message}`));
    return true;
  }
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
  if (tab !== "companions") { found = null; seek = false; }
  if (tab === "companions") renderApps();
  if (tab === "blueprint" && !blueprintLoaded && !blueprintAsked
      && sendQuiet({ type: "library.read", id: "blueprint" })) {
    blueprintAsked = true;
    $("market-blueprint").replaceChildren(node("p", "market-empty", "Reading the blueprint…"));
  }
}

/** Open the Marketplace on `name` (Addons by default); a panel already open just changes tab. */
export function openMarketplace(name = "addons") {
  if (window.pronisPanels?.isOpen(SURFACE)) { showTab(name); return; }
  pending = name;
  window.pronisPanels?.open(SURFACE);
}

// A button asking for a tab names it (`data-market-tab`); any other opener lands on Addons, never on a stale tab.
document.addEventListener("click", (e) => {
  const opener = e.target instanceof Element ? e.target.closest(`[data-open-panel="${SURFACE}"]`) : null;
  if (opener) pending = opener.dataset.marketTab || "addons";
}, true);
// The card an appLink pressed to stays drawn as focused until the focus moves to anything outside it.
$("market-companions")?.addEventListener("focusin", (e) => {
  const at = e.target instanceof Element ? e.target.closest("[data-card]") : null;
  if (found && at?.dataset.card !== found) {
    found = null;
    for (const c of document.querySelectorAll("#market-companions .market-card.found")) c.classList.remove("found");
  }
});
// A narrower panel or a theme's font arriving late changes what fits on a name's line.
let fitting = 0;
const refit = () => {
  cancelAnimationFrame(fitting);
  fitting = requestAnimationFrame(() => fitNames($("market-addons")));
};
if ($("market-addons")) new ResizeObserver(refit).observe($("market-addons"));
document.fonts?.addEventListener?.("loadingdone", refit);
for (const b of document.querySelectorAll("#market-tabs .reader-tab")) b.onclick = () => showTab(b.dataset.tab);
$("head-market")?.addEventListener("click", () => openMarketplace("addons"));
// Read when the panel comes up, so the rows are never older than the opening.
$("market-addons")?.closest("section")?.addEventListener("pronis:panel-open", () => {
  marketplaceAsk();
  showTab(pending ?? "addons");
  pending = null;
});
// The Marketplace closing (Esc, Close, a tour) hands the panels back; the next draw would too, but may not come.
$("market-addons")?.closest("section")?.addEventListener("pronis:panel-close", (e) => {
  if (e.target === e.currentTarget) returnPanels();
});
showTab("addons");
renderAddons();

// One listener for both owners of a library file: an addon's blueprint, else the library.
seam.socket.on("library.file", (value) => {
  if (!marketplaceFile(value)) libraryFile(value);
});

panel.on("addons.read", marketplaceRead);
panel.on("jobs.read", marketplaceJobs);
panel.on("jobs.saved", marketplaceJobs);
