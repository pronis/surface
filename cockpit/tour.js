/* The tours (tour-steps.js) played over the real cockpit: a ring around what a step is
   about, a card beside it, and the step's words said by the box and written into the live
   talk (`tour.say`, handlers/speech.py), so the tour reads as the box talking.

   Ways in: the gold cue around the face, lit once per box when the gateway hands this page
   the first-run claim (marketplace.js marketplaceIntro, `hai:tour-cue`) and kept across
   reloads in `hai.tour` until the tour is taken or the cue dismissed; a panel's tour button,
   beside its "?"; and the palette (modes.js reads `window.haiTours.list()`).

   The card and the ring are manual popovers, so they sit in the top layer like #tip. A
   modal <dialog> (the reader, the Marketplace) makes everything outside it inert, so while
   one is open both move inside it and are shown again after it, which keeps them on top and
   clickable. The page stays usable underneath: the ring never takes a click.

   Keys while a tour runs: → or Enter next, ← back, Escape ends it (the page claims the
   keyboard through keyboard.js, so the window does not shrink to the orb on that Escape). */

import { TOURS } from "./tour-steps.js";
import { sendQuiet } from "./wire.js";
import { openMarketplace } from "./marketplace.js";

const STORE = "hai.tour";        // "cue" while the cue is lit; "done" once taken or dismissed
const MUTE = "hai.tour.mute";    // "1": the tour is shown and written, never said
const GAP = 14, EDGE = 12, PAD = 6;
const $ = (id) => document.getElementById(id);

function mk(tag, className, text) {
  const n = document.createElement(tag);
  if (className) n.className = className;
  if (text != null) n.textContent = text;
  if (tag === "button") n.type = "button";
  return n;
}
const svg = (path) => `<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" fill="none" `
  + `stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round">${path}</svg>`;
const ICON_PLAY = '<path d="M5.5 3.5v9l7-4.5z" fill="currentColor"/>';
const ICON_SPEAK = '<path d="M2.5 6v4h2.5l3.5 3V3L5 6z"/><path d="M11 5.5a3.5 3.5 0 0 1 0 5"/>';
const ICON_MUTED = '<path d="M2.5 6v4h2.5l3.5 3V3L5 6z"/><path d="M11 6l3 4M14 6l-3 4"/>';

// -- the card and the ring ------------------------------------------------------------
const spot = mk("div", "tour-spot");
spot.id = "tour-spot";
spot.setAttribute("aria-hidden", "true");
const card = mk("section", "tour-card");
card.id = "tour-card";
card.setAttribute("role", "dialog");
card.setAttribute("aria-labelledby", "tour-title");
const ui = {
  name: mk("span", "tour-name"), count: mk("span", "tour-count"),
  mute: mk("button", "tour-icon tour-mute"), end: mk("button", "tour-icon tour-end"),
  title: mk("h3", "tour-title"), text: mk("p", "tour-text"),
  dots: mk("div", "tour-dots"), back: mk("button", "tour-back", "Back"), next: mk("button", "tour-next", "Next"),
  note: mk("p", "tour-note", "Also written in Talk, so you can ask about it."),
};
ui.title.id = "tour-title";
ui.text.setAttribute("aria-live", "polite");
ui.end.innerHTML = svg('<path d="M4 4l8 8M12 4l-8 8"/>');
ui.end.title = "End the tour (Esc)";
ui.end.setAttribute("aria-label", "End the tour");
const top = mk("div", "tour-top");
top.append(ui.name, ui.count, ui.mute, ui.end);
const foot = mk("div", "tour-foot");
foot.append(ui.dots, ui.back, ui.next);
card.append(top, ui.title, ui.text, foot, ui.note);
for (const n of [spot, card]) if (n.showPopover) n.popover = "manual";
document.body.append(spot, card);

let active = null;   // { name, tour, index, run, said: Set<step index>, spoke }
let muted = window.haiStore.get(MUTE) === "1";

const shown = (n) => (n.showPopover ? n.matches(":popover-open") : n.classList.contains("on"));
function show(n) { if (n.showPopover) { if (!shown(n)) n.showPopover(); } else n.classList.add("on"); }
function hide(n) { if (n.showPopover) { if (shown(n)) n.hidePopover(); } else n.classList.remove("on"); }

// The box can speak only while Talk's speak switch is on and enabled (answering.js renderVoice).
const voiceOn = () => {
  const v = $("compose-voice");
  return Boolean(v && !v.disabled && v.getAttribute("aria-pressed") === "true");
};
const topModal = () => [...document.querySelectorAll("dialog[open]")].filter((d) => d.matches(":modal")).pop() || null;
const resolve = (target) => {
  const n = typeof target === "function" ? target() : target ? document.querySelector(target) : null;
  if (!n?.isConnected) return null;
  const r = n.getBoundingClientRect();
  return r.width > 0 && r.height > 0 ? r : null;
};

function paintMute() {
  ui.mute.hidden = !voiceOn();
  ui.mute.innerHTML = svg(muted ? ICON_MUTED : ICON_SPEAK);
  ui.mute.setAttribute("aria-pressed", String(!muted));
  ui.mute.setAttribute("aria-label", muted ? "Read the tour aloud" : "Stop reading the tour aloud");
  ui.mute.title = muted ? "Read the tour aloud" : "Stop reading the tour aloud";
}

// -- playing a tour -------------------------------------------------------------------
function start(name) {
  const tour = TOURS[name];
  if (!tour) return false;
  if (active) finish();
  clearCue();
  active = { name, tour, index: -1, run: Date.now().toString(36), said: new Set(), spoke: false };
  // A panel's tour starts where the panel is (modes.js: its page, or on top of this one).
  if (name !== "welcome") document.dispatchEvent(new CustomEvent("hai:jump", { detail: { surface: name } }));
  document.addEventListener("keydown", onKey, true);
  addEventListener("resize", place);
  go(0);
  return true;
}

function go(index) {
  if (!active || index < 0) return;
  const steps = active.tour.steps;
  if (index >= steps.length) { finish(); return; }
  const prev = steps[active.index], step = steps[index];
  active.index = index;
  undo(prev, step);
  act(step);
  render(step);
  narrate(step, index);
  // A page switch, a dialog opening or a library answer arriving settles over a few frames.
  for (const ms of [60, 250, 700, 1500]) setTimeout(() => active?.tour.steps[active.index] === step && reshow(), ms);
}

function finish() {
  if (!active) return;
  undo(active.tour.steps[active.index], {});
  if (active.spoke && !muted) sendQuiet({ type: "voice.hush" });
  active = null;
  document.removeEventListener("keydown", onKey, true);
  removeEventListener("resize", place);
  hide(card);
  hide(spot);
  window.haiKeyboard?.refresh();
}

// What a step opens, its next step closes, unless that one opens the same kind of thing.
function undo(prev, next) {
  if (!prev) return;
  const reading = (s) => Boolean(s.library || s.doc);
  if (reading(prev) && !reading(next) && $("reader")?.open) $("reader").close();
  if (prev.market && !next.market) window.haiPanels?.close("marketplace");
  if (prev.menu && !next.menu && !$("head-win-menu")?.hidden) $("head-win")?.click();
}

function act(step) {
  if (step.page) document.querySelector(`#modes button[data-mode="${step.page}"]`)?.click();
  if (step.library) document.dispatchEvent(new CustomEvent("hai:library-tab", { detail: step.library }));
  if (step.doc) document.dispatchEvent(new CustomEvent("hai:library", { detail: step.doc }));
  if (step.market) openMarketplace(step.market);
  if (step.menu && $("head-win-menu")?.hidden) $("head-win")?.click();
}

function render(step) {
  const { tour, index } = active;
  const steps = tour.steps;
  ui.name.textContent = tour.title === "Welcome" ? "Tour" : `Tour · ${tour.title}`;
  ui.count.textContent = `${index + 1} / ${steps.length}`;
  ui.title.textContent = step.title;
  ui.text.textContent = step.text;
  ui.back.disabled = index === 0;
  ui.next.textContent = index === steps.length - 1 ? "Done" : "Next";
  ui.dots.replaceChildren(...steps.map((s, i) => {
    const d = mk("button", i === index ? "tour-dot on" : "tour-dot");
    d.setAttribute("aria-label", `Step ${i + 1}: ${s.title}`);
    if (i === index) d.setAttribute("aria-current", "step");
    d.title = s.title;
    d.onclick = () => go(i);
    return d;
  }));
  paintMute();
  reshow();
  ui.next.focus({ preventScroll: true });
}

/* Into the open modal, or back to the page, then shown again in order (ring, then card),
   so both sit above whatever the step just opened. */
function reshow() {
  if (!active) return;
  // A dialog opened after the card sits above it in the top layer; showing the card again
  // inside that dialog puts it back on top.
  const host = topModal() || document.body;
  if (card.parentNode !== host) { hide(card); hide(spot); host.append(spot, card); }
  show(spot);
  show(card);
  place();
  window.haiKeyboard?.refresh();
}

function place() {
  if (!active) return;
  const step = active.tour.steps[active.index];
  const r = resolve(step.target);
  spot.classList.toggle("lit", Boolean(r));
  spot.classList.toggle("dim", Boolean(r) && step.dim !== false);
  if (r) {
    Object.assign(spot.style, { left: `${Math.round(r.left - PAD)}px`, top: `${Math.round(r.top - PAD)}px`,
      width: `${Math.round(r.width + 2 * PAD)}px`, height: `${Math.round(r.height + 2 * PAD)}px` });
  }
  const cw = card.offsetWidth, ch = card.offsetHeight, vw = innerWidth, vh = innerHeight;
  const clampX = (x) => Math.min(Math.max(EDGE, x), vw - cw - EDGE);
  const clampY = (y) => Math.min(Math.max(EDGE, y), vh - ch - EDGE);
  let x = (vw - cw) / 2, y = (vh - ch) / 2;
  if (r) {
    const sides = [
      [r.bottom + PAD + GAP + ch <= vh - EDGE, () => [clampX(r.left + r.width / 2 - cw / 2), r.bottom + PAD + GAP]],
      [r.top - PAD - GAP - ch >= EDGE, () => [clampX(r.left + r.width / 2 - cw / 2), r.top - PAD - GAP - ch]],
      [r.left - PAD - GAP - cw >= EDGE, () => [r.left - PAD - GAP - cw, clampY(r.top)]],
      [r.right + PAD + GAP + cw <= vw - EDGE, () => [r.right + PAD + GAP, clampY(r.top)]],
    ];
    const fit = sides.find(([ok]) => ok);
    // Nothing beside it (the reader fills the window): the bottom-right corner, over its edge.
    [x, y] = fit ? fit[1]() : [vw - cw - EDGE * 2, vh - ch - EDGE * 2];
  }
  card.style.left = `${Math.round(x)}px`;
  card.style.top = `${Math.round(y)}px`;
}

function narrate(step, index) {
  if (active.said.has(index)) return;
  active.said.add(index);
  const speak = !muted && voiceOn();
  // The id is new per run: the same step played twice is two messages, never one rewritten.
  sendQuiet({ type: "tour.say", id: `tour-${active.name}-${index}-${active.run}`, text: step.text, speak });
  if (speak) active.spoke = true;
}

function onKey(e) {
  if (!active || e.ctrlKey || e.metaKey || e.altKey) return;
  const t = e.target;
  // Typing stays typing: a field, an editor, a terminal.
  if (t instanceof HTMLElement && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)
      || $("terminal-screen")?.contains(t))) return;
  if (e.key === "Escape") {
    // The palette, opened over the tour, closes first.
    if ($("palette")?.open) return;
    e.preventDefault();
    e.stopPropagation();
    finish();
  } else if (e.key === "ArrowRight" || (e.key === "Enter" && !card.contains(t))) {
    e.preventDefault();
    go(active.index + 1);
  } else if (e.key === "ArrowLeft") {
    e.preventDefault();
    go(active.index - 1);
  }
}

ui.next.onclick = () => go(active.index + 1);
ui.back.onclick = () => go(active.index - 1);
ui.end.onclick = () => finish();
ui.mute.onclick = () => {
  muted = !muted;
  window.haiStore.set(MUTE, muted ? "1" : "0");
  if (muted && active?.spoke) sendQuiet({ type: "voice.hush" });
  paintMute();
};
// A dialog the step opened and the person closed (or one closing under the card) takes the
// card with it: back onto the page.
new MutationObserver(() => active && setTimeout(reshow, 0)).observe(document.documentElement, {
  subtree: true, attributes: true, attributeFilter: ["open"],
});

// -- the cue ---------------------------------------------------------------------------
const face = $("avatar-canvas");
const ring = mk("span", "tour-ring");
ring.setAttribute("aria-hidden", "true");
face?.after(ring);
const chip = mk("div", "tour-chip");
chip.id = "tour-chip";
const chipGo = mk("button", "tour-chip-go");
chipGo.innerHTML = `${svg(ICON_PLAY)}<span>New here? Take the tour</span>`;
const chipX = mk("button", "tour-icon tour-chip-x");
chipX.innerHTML = svg('<path d="M4 4l8 8M12 4l-8 8"/>');
chipX.title = "Not now: the tour stays in Ctrl+K";
chipX.setAttribute("aria-label", "Dismiss the tour");
chip.append(chipGo, chipX);
chip.hidden = true;
document.body.append(chip);

const cueLit = () => document.body.classList.contains("tour-cue");
function placeChip() {
  if (!face || chip.hidden) return;
  const r = face.getBoundingClientRect();
  chip.style.top = `${Math.round(r.bottom + 12)}px`;
  chip.style.right = `${Math.round(innerWidth - r.right)}px`;
}
function lightCue() {
  if (!face || window.haiStore.get(STORE) === "done" || active) return;
  window.haiStore.set(STORE, "cue");
  document.body.classList.add("tour-cue");
  face.setAttribute("aria-label", "Take the tour");
  chip.hidden = false;
  placeChip();
  addEventListener("resize", placeChip);
}
function clearCue() {
  if (window.haiStore.get(STORE) === "cue") window.haiStore.set(STORE, "done");
  if (!cueLit()) return;
  document.body.classList.remove("tour-cue");
  face?.removeAttribute("aria-label");
  chip.hidden = true;
  removeEventListener("resize", placeChip);
}

// While the cue is lit, the face starts the tour instead of opening the library (library.js).
document.addEventListener("click", (e) => {
  if (cueLit() && e.target === face) { e.stopPropagation(); start("welcome"); }
}, true);
chipGo.onclick = () => start("welcome");
chipX.onclick = () => clearCue();
document.addEventListener("hai:tour-cue", lightCue);
if (window.haiStore.get(STORE) === "cue") lightCue();

// -- a tour button on each touring panel's heading, left of its "?" (library.js docButtons) --
for (const [name, tour] of Object.entries(TOURS)) {
  if (name === "welcome") continue;
  const h2 = document.querySelector(`section[data-surface="${CSS.escape(name)}"] > h2`);
  if (!h2 || h2.querySelector(":scope > .tour-btn")) continue;
  const b = mk("button", "tour-btn");
  b.innerHTML = svg(ICON_PLAY);
  b.title = `A short tour of ${tour.title}, said aloud and written into Talk`;
  b.setAttribute("aria-label", `Tour: ${tour.title}`);
  // GridStack arms a drag on mousedown anywhere on the item in edit mode (as the "?" does).
  b.addEventListener("mousedown", (e) => e.stopPropagation());
  b.onclick = () => start(name);
  const doc = h2.querySelector(":scope > .doc-btn");
  if (doc) doc.before(b); else h2.append(b);
}

window.haiTours = {
  start,
  end: finish,
  list: () => Object.entries(TOURS).map(([key, t]) => ({ key, title: t.title })),
  active: () => active && { name: active.name, index: active.index, steps: active.tour.steps.length },
  cue: lightCue,
};
