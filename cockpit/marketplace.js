/* The Marketplace, opened on top of the cockpit (overlay.js): a menu with three tabs.

   Addons: one card per catalogue addon, from the `addons.read` frame (src/hai_surface/
   marketplace.py). The switch sends `addons.change`; the gateway clones a missing checkout,
   stores the choice and answers with the rows again, and a success starts the `addons`
   terminal (apply.sh: clone, apply, then the question about restarting the gateway). A
   refusal carries `error`, shown on the card that was clicked.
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
function card(id, name, image, description, chips, control, problem) {
  const li = node("article", "market-card");
  li.dataset.card = id;
  const body = node("div", "market-body");
  const head = node("div", "market-head");
  head.append(node("b", "market-name", name), ...chips);
  body.append(head, node("p", "market-desc", description || "No description yet."));
  // Reviews come later: the line is kept so a card does not change height when they arrive.
  const rating = node("p", "market-rating");
  rating.setAttribute("aria-hidden", "true");
  body.append(rating);
  if (problem) body.append(node("p", "market-error", problem));
  const foot = node("div", "market-foot");
  foot.append(...control);
  li.append(shot(name, image), body, foot);
  return li;
}

function addonCard(addon, failure) {
  const chips = [];
  if (addon.new) {
    const mark = node("span", "chip warn market-new", "new");
    mark.title = "You have not looked at this addon yet: switching it, or Keep as is on the setup card, clears this";
    chips.push(mark);
  }
  chips.push(node("span", "chip" + (addon.tier === "supported" ? " ok" : ""), addon.tier || "unknown"));
  // Disabling is not destructive: it never deletes the checkout, so a single press is enough.
  const toggle = node("button", "chip market-toggle", addon.enabled ? "On" : "Off");
  toggle.type = "button";
  toggle.setAttribute("aria-pressed", String(addon.enabled));
  toggle.title = addon.enabled ? "Turn off (the checkout stays on disk)"
    : addon.installed ? "Turn on" : "Download and turn on";
  toggle.onclick = () => {
    clicked = addon.id;
    if (sendQuiet({ type: "addons.change", action: addon.enabled ? "disable" : "enable", ids: [addon.id] })) {
      for (const b of document.querySelectorAll("#market-addons .market-toggle")) b.disabled = true;
      note = addon.enabled ? "turning off…" : addon.installed ? "turning on…" : "downloading and turning on…";
      $("market-status").textContent = note;
    }
  };
  const state = node("span", "market-state",
    addon.installed ? (addon.enabled ? "Running on this box" : "Downloaded") : "Not downloaded yet");
  return card(addon.id, addon.name, addon.image, addon.description, chips, [state, toggle], failure || addon.error);
}

function renderAddons() {
  const box = $("market-addons");
  if (!box) return;
  if (!rows) { box.replaceChildren(node("p", "market-empty", "Reading the catalogue…")); return; }
  if (rows.error && !rows.addons) { box.replaceChildren(node("p", "market-error", rows.error)); return; }
  if (!rows.addons.length) { box.replaceChildren(node("p", "market-empty", "No addons in the catalogue yet.")); return; }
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
  return card(option.id, option.label, option.image, option.why, chips, control);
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
  const grid = node("div", "market-grid");
  grid.append(...step.options.map((o) => companionCard(o, picked)));
  box.replaceChildren(grid);
  if (step.options.some((o) => !o.installed)) {
    const save = saveButton(picked, () => { $("market-status").textContent = "saving…"; });
    save.classList.add("market-save");
    box.append(save);
  }
}

/** An `addons.read` frame: the rows, or the rows after a change. */
export function marketplaceRead(value) {
  rows = value;
  // "hey jarvis" belongs to the Voice addon: its composer choice shows only while that addon is on.
  const wake = $("compose-wake");
  if (wake && value.addons) wake.hidden = !value.addons.some((a) => a.id === "voice" && a.enabled);
  // The setup card lists the same addons: a switch or dismiss from either place re-grades it
  // (and a refusal is said there), the way the companions answer re-reads the check.
  if (value.changed || value.dismissed || value.error) {
    if (value.error) model.setupNote = value.error;
    sendQuiet({ type: "setup" });
  }
  if (value.changed) {
    note = "applying in a terminal tab";
    window.startTerminal?.("addons");
    // The terminal sits behind the dialog: close it so the tab is what the owner sees.
    window.haiPanels?.close(SURFACE);
  } else {
    // A refusal belongs beside the card asked for; one with no such card (a failed read) goes on the status line.
    const beside = value.addons?.some((a) => a.id === clicked);
    note = value.error && !beside ? value.error : "";
  }
  const status = $("market-status");
  if (status) status.textContent = note;
  renderAddons();
}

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
