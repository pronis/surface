/* The tours (tour-steps.js) played over the real cockpit: a ring around what a step is
   about, a card beside it, and the step's words said by the box and written into the live
   talk (`tour.say`, handlers/speech.py), so the tour reads as the box talking.

   Ways in: the gold cue around the face, lit in every cockpit on the box until the welcome
   tour is taken or dismissed in any of them (`tour.state`, one file per box, asked on every
   connect: app.js askTour); the play button under the face (#tour-main), for the welcome
   tour again; a panel's tour button, beside its "?"; and the palette
   (modes.js reads `window.pronisTours.list()`).

   A step that rings a control (`press`) says so on the card: clicking that control, or Next,
   moves on, and the next step does what the control does (opens the handbook, the menu,
   edit mode, the Marketplace), so both ways land in the same place. A ringed control
   without `press` keeps its own click.

   The card and the ring are manual popovers, so they sit in the top layer like #tip. A
   modal <dialog> (the reader, the Marketplace) makes everything outside it inert, so while
   one is open both move inside it and are shown again after it, which keeps them on top and
   clickable. The page stays usable underneath: the ring never takes a click.

   Keys while a tour runs: → or Enter next, ← back, Escape ends it (the page claims the
   keyboard through keyboard.js, so the window does not shrink to the orb on that Escape). */

import { TOURS } from "./tour-steps.js";
import { sendQuiet } from "./wire.js";
import { NAME } from "./name.js";
import { openMarketplace } from "./marketplace.js";
import { seam } from "./seam.js";

const MUTE = "pronis.tour.mute";    // "1": the tour is shown and written, never said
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
  press: mk("p", "tour-press", "Click it, or press Next."),
  keep: mk("button", "tour-back tour-keep", "Keep discovering"), ask: mk("button", "tour-next tour-ask", "Ask here"),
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
foot.append(ui.dots, ui.back, ui.next, ui.keep, ui.ask);
card.append(top, ui.title, ui.text, ui.press, foot, ui.note);
for (const n of [spot, card]) if (n.showPopover) n.popover = "manual";
document.body.append(spot, card);

let active = null;   // { name, tour, steps (those whose `when` holds), index, run, said: Set<step index>, spoke }
let muted = window.pronisStore.get(MUTE) === "1";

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
  if (name === "welcome") clearCue();
  const steps = tour.steps.filter((s) => (s.when ? s.when() : true));
  active = { name, tour, steps, index: -1, run: Date.now().toString(36), said: new Set(), spoke: false };
  // A panel's tour starts where the panel is (modes.js: its page, or on top of this one).
  if (document.querySelector(`section[data-surface="${CSS.escape(name)}"]`)) document.dispatchEvent(new CustomEvent("pronis:jump", { detail: { surface: name } }));
  document.addEventListener("keydown", onKey, true);
  addEventListener("resize", place);
  go(0);
  return true;
}

function go(index) {
  if (!active || index < 0) return;
  const steps = active.steps;
  if (index >= steps.length) { finish(); return; }
  const prev = steps[active.index], step = steps[index];
  active.index = index;
  undo(prev, step);
  act(step, prev);
  render(step);
  narrate(step, index);
  // A page switch, a dialog opening or a library answer arriving settles over a few frames.
  for (const ms of [60, 250, 700, 1500]) setTimeout(() => active?.steps[active.index] === step && reshow(), ms);
}

function finish() {
  if (!active) return;
  undo(active.steps[active.index], {});
  if (active.spoke && !muted) sendQuiet({ type: "voice.hush" });
  active = null;
  document.removeEventListener("keydown", onKey, true);
  removeEventListener("resize", place);
  hide(card);
  hide(spot);
  window.pronisKeyboard?.refresh();
}

// What a step opens, its next step closes, unless that one opens the same kind of thing.
function undo(prev, next) {
  if (!prev) return;
  const reading = (s) => Boolean(s.library || s.doc);
  if (reading(prev) && !reading(next) && $("reader")?.open) $("reader").close();
  if (prev.market && !next.market) window.pronisPanels?.close("marketplace");
  if (prev.menu && !next.menu && !$("head-win-menu")?.hidden) $("head-win")?.click();
  if (prev.edit && !next.edit) delete document.body.dataset.edit;
}

function act(step, prev) {
  // Already showing (the step before opened the same): opened again it would read it afresh and lose its scroll.
  const same = (key) => prev?.[key] === step[key] && $("reader")?.open;
  if (step.page) document.querySelector(`#modes button[data-mode="${step.page}"]`)?.click();
  if (step.library && !same("library")) document.dispatchEvent(new CustomEvent("pronis:library-tab", { detail: step.library }));
  if (step.doc && !same("doc")) document.dispatchEvent(new CustomEvent("pronis:library", { detail: step.doc }));
  if (step.market) openMarketplace(step.market);
  if (step.menu && $("head-win-menu")?.hidden) $("head-win")?.click();
  // header.js's pencil toggles the same attribute; edit.js reacts to it, not to the click.
  if (step.edit) document.body.dataset.edit = "on";
}

function render(step) {
  const { tour, steps, index } = active;
  ui.name.textContent = tour.title === "Welcome" ? "Tour" : `Tour · ${tour.title}`;
  ui.count.textContent = `${index + 1} / ${steps.length}`;
  ui.title.textContent = step.title;
  ui.text.textContent = step.text;
  ui.press.hidden = !step.press;
  ui.back.disabled = index === 0;
  ui.next.textContent = index === steps.length - 1 ? "Done" : "Next";
  // The last step hands over: to Talk's box, or back to the page with the way to replay shown.
  ui.back.hidden = ui.next.hidden = Boolean(step.end);
  ui.keep.hidden = ui.ask.hidden = !step.end;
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
  (step.end ? ui.ask : ui.next).focus({ preventScroll: true });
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
  window.pronisKeyboard?.refresh();
}

function place() {
  if (!active) return;
  const step = active.steps[active.index];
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
  // `talk` names a talk nobody has written in yet, which would otherwise be listed untitled.
  const talk = active.name === "welcome" ? `The tour of ${NAME}` : `Tour of ${active.tour.title}`;
  sendQuiet({ type: "tour.say", id: `tour-${active.name}-${index}-${active.run}`, text: step.text, speak, talk });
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

// The ringed control of a `press` step: its click is the step's Next, so the next step opens
// what it opens (a click that also did its own thing would open it twice, or toggle it shut).
function pressed(e) {
  const step = active?.steps[active.index];
  if (!step?.press || !(e.target instanceof Element)) return;
  const t = typeof step.target === "function" ? step.target() : document.querySelector(step.target);
  if (!t?.contains(e.target)) return;
  e.preventDefault();
  e.stopImmediatePropagation();
  go(active.index + 1);
}
document.addEventListener("click", pressed, true);

ui.next.onclick = () => go(active.index + 1);
ui.back.onclick = () => go(active.index - 1);
ui.end.onclick = () => finish();
ui.ask.onclick = () => { finish(); $("compose-input")?.focus(); };
// A still outline, no motion (the cue is the one thing that moves): where the tour waits.
ui.keep.onclick = () => {
  finish();
  tourMain.classList.add("hint");
  clearTimeout(tourMain.hintTimer);
  tourMain.hintTimer = setTimeout(() => tourMain.classList.remove("hint"), 4000);
};
ui.mute.onclick = () => {
  muted = !muted;
  window.pronisStore.set(MUTE, muted ? "1" : "0");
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
// The way back into the welcome tour once the cue is gone: under the face's bottom-right,
// drawn like a panel's tour button, the play sign every tour starts from.
const tourMain = mk("button", "tour-main");
tourMain.id = "tour-main";
tourMain.innerHTML = svg(ICON_PLAY);
tourMain.title = `The tour of ${NAME}, said aloud and written into Talk`;
tourMain.setAttribute("aria-label", "Take the tour");
tourMain.onclick = () => start("welcome");
face?.parentNode.append(tourMain);
const chip = mk("div", "tour-chip");
chip.id = "tour-chip";
const chipGo = mk("button", "tour-chip-go");
chipGo.innerHTML = `${svg(ICON_PLAY)}<span>New here? Take the tour</span>`;
const chipX = mk("button", "tour-icon tour-chip-x");
chipX.innerHTML = svg('<path d="M4 4l8 8M12 4l-8 8"/>');
chipX.title = "Not now: the play button under the face starts it later";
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
  if (!face || active || cueLit()) return;
  document.body.classList.add("tour-cue");
  face.setAttribute("aria-label", "Take the tour");
  chip.hidden = false;
  placeChip();
  addEventListener("resize", placeChip);
}
// Taken or dismissed: said to the gateway, so no other cockpit on the box lights it again.
function clearCue() {
  if (!cueLit()) return;
  sendQuiet({ type: "tour.state", done: true });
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

/** Asked on every connect (app.js): the gateway answers `tour.state`. */
export function askTour() {
  sendQuiet({ type: "tour.state" });
}

/** The gateway's answer: the cue lights until the welcome tour is done on this box. */
export function tourState(value) {
  if (value?.done === false) lightCue();
}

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

window.pronisTours = {
  start,
  end: finish,
  list: () => Object.entries(TOURS).map(([key, t]) => ({ key, title: t.title })),
  active: () => active && { name: active.name, index: active.index, steps: active.steps.length },
  cue: lightCue,
};

seam.socket.on("tour.state", tourState);
