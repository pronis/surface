/* The Marketplace, opened on top of the cockpit (overlay.js): the addons a box can run and the
   companion apps it can install.

   Addons tab: one row per catalogue addon, from the `addons.read` frame (src/hai_surface/
   marketplace.py). The toggle sends `addons.change`; the gateway clones a missing checkout,
   stores the choice and answers with the rows again, and a success starts the `addons`
   terminal (apply.sh: clone, apply, then the question about restarting the gateway). A
   refusal carries `error`, shown under the row that was clicked.
   Apps tab: the companion picker the setup card uses (companions.js), fed by the setup check. */

import { model, node } from "./model.js";
import { sendQuiet } from "./wire.js";
import { companionPicker } from "./companions.js";

const SURFACE = "marketplace";
let rows = null;      // the last `addons.read` value: { addons: [...] } or { error }
let clicked = null;   // the addon id the last change was asked for, which the reply's error belongs to
let note = "";
let tab = "addons";

const $ = (id) => document.getElementById(id);

function row(addon, failure) {
  const li = node("div", "market-row");
  li.dataset.addon = addon.id;
  const head = node("div", "market-head");
  head.append(node("b", "market-name", addon.name));
  if (addon.new) {
    const mark = node("span", "chip warn market-new", "new");
    mark.title = "You have not looked at this addon yet: switching it, or Keep as is on the setup card, clears this";
    head.append(mark);
  }
  head.append(node("span", "chip" + (addon.tier === "supported" ? " ok" : ""), addon.tier || "unknown"));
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
  head.append(toggle);
  li.append(head);
  if (addon.description) li.append(node("p", "market-desc", addon.description));
  const bits = [addon.slots?.length ? `fills ${addon.slots.join(", ")}` : null,
    addon.default ? "on in a fresh install" : "off in a fresh install",
    addon.installed ? null : "not downloaded yet"].filter(Boolean);
  li.append(node("p", "market-meta", bits.join(" · ")));
  const problem = failure || addon.error;
  if (problem) li.append(node("p", "market-error", problem));
  return li;
}

function renderAddons() {
  const box = $("market-addons");
  if (!box) return;
  if (!rows) { box.replaceChildren(node("p", "market-empty", "Reading the catalogue…")); return; }
  if (rows.error && !rows.addons) { box.replaceChildren(node("p", "market-error", rows.error)); return; }
  if (!rows.addons.length) { box.replaceChildren(node("p", "market-empty", "No addons in the catalogue yet.")); return; }
  box.replaceChildren(...rows.addons.map((a) => row(a, rows.error && a.id === clicked ? rows.error : null)));
}

/** The Apps tab: the setup check's companion step, drawn by the picker the card uses. */
export function renderApps() {
  const box = $("market-apps");
  if (!box) return;
  const step = model.setup && !model.setup.error ? (model.setup.steps || []).find((s) => s.id === "companions") : null;
  if (!step?.options?.length) {
    box.replaceChildren(node("p", "market-empty", model.setup?.error || "No companion apps to offer."));
    return;
  }
  if (step.options.every((o) => o.installed)) {
    box.replaceChildren(node("p", "market-empty", "Every companion app is installed."));
    return;
  }
  const [picker, save] = companionPicker(step, () => { $("market-status").textContent = "saving…"; });
  box.replaceChildren(picker, save);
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
    // A refusal belongs beside the row asked for; one with no such row (a failed read) goes on the status line.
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

function showTab(name) {
  tab = name;
  for (const b of document.querySelectorAll("#market-tabs .reader-tab")) {
    const on = b.dataset.tab === name;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", String(on));
  }
  $("market-addons").hidden = name !== "addons";
  $("market-apps").hidden = name !== "apps";
  if (name === "apps") renderApps();
}

for (const b of document.querySelectorAll("#market-tabs .reader-tab")) b.onclick = () => showTab(b.dataset.tab);
// Read when the panel comes up, so the rows are never older than the opening.
$("market-addons")?.closest("section")?.addEventListener("hai:panel-open", () => { marketplaceAsk(); showTab(tab); });
showTab("addons");
renderAddons();
