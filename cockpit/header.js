/* The header's controls: edit, theme, shut down after activity, do not disturb, the GPU dot,
   the confirmation dialog, the window menu (this page's tools, the window's own buttons and
   the stop button). */

import { $, el, model, persona, THEMES } from "./model.js";
import { renderLight } from "./health.js";
import { sendQuiet } from "./wire.js";
import { NAME } from "./name.js";

// The system's name in index.html's static text: an element's `data-tpl-text` / `data-tpl-<attribute>`
// holds its words with `{name}` and `{lname}` (the brand and the page title are lowercase on purpose).
for (const node of document.querySelectorAll("*")) {
  for (const { name: attr, value } of [...node.attributes]) {
    if (!attr.startsWith("data-tpl-")) continue;
    const text = value.replaceAll("{name}", NAME).replaceAll("{lname}", NAME.toLowerCase());
    if (attr === "data-tpl-text") node.textContent = text;
    else node.setAttribute(attr.slice("data-tpl-".length), text);
  }
}

// Edit mode itself is Phase 4's; this is only the seam it lands on — a data
// attribute so any panel or style can key off "is the layout editable" without
// this file knowing what edit mode does.
el.headEdit.onclick = () => {
  if (document.body.dataset.edit) delete document.body.dataset.edit;
  else document.body.dataset.edit = "on";
};

// The look, in the window menu (index.html #head-themes): a Light/Dark switch, then the themes
// as swatches drawn in the mode on, the ones in use pressed. On <html>, not <body>: the head's
// own inline script (index.html) reads these same flags before <body> exists, to paint the
// right look on first frame instead of flashing dark then swapping. The choice is this
// browser's; the orb's page reads it too.
const themeRow = $("head-themes");
const root = document.documentElement;
function paintTheme() {
  const mode = root.dataset.mode === "light" ? "light" : "dark";
  for (const b of modeGroup.querySelectorAll("[data-mode]")) b.setAttribute("aria-pressed", String(b.dataset.mode === mode));
  for (const b of themeRow.querySelectorAll(".theme-swatch")) {
    const theme = THEMES.find((t) => t.id === b.dataset.theme);
    b.setAttribute("aria-pressed", String(theme.id === root.dataset.theme));
    theme[mode === "light" ? "light" : "swatch"].forEach((colour, i) => b.style.setProperty(`--sw-${i}`, colour));
  }
}
function setTheme(theme) {
  root.dataset.theme = theme.id;
  window.haiStore.set("hai-theme", theme.id);
  paintTheme();
}
function setMode(mode) {
  if (mode === "light") root.dataset.mode = "light";
  else delete root.dataset.mode;
  window.haiStore.set("hai-mode", mode);
  paintTheme();
}
// A sun and a moon, each with its word: the switch must read as light/dark at a glance.
const MODES = [
  ["light", "Light", '<circle cx="8" cy="8" r="2.8"/><path d="M8 1.5v1.8M8 12.7v1.8M1.5 8h1.8M12.7 8h1.8'
    + 'M3.4 3.4l1.3 1.3M11.3 11.3l1.3 1.3M3.4 12.6l1.3-1.3M11.3 4.7l1.3-1.3"/>'],
  ["dark", "Dark", '<path d="M13 9.6A5.5 5.5 0 1 1 6.4 3a4.4 4.4 0 0 0 6.6 6.6z"/>'],
];
const modeGroup = document.createElement("div");
Object.assign(modeGroup, { className: "theme-mode", role: "group" });
modeGroup.setAttribute("aria-label", "Light or dark");
for (const [mode, name, glyph] of MODES) {
  const b = document.createElement("button");
  Object.assign(b, { type: "button", className: "head-btn", title: `${name} mode`, onclick: () => setMode(mode),
                     innerHTML: '<svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true" fill="none"'
                       + ' stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round">'
                       + `${glyph}</svg><span>${name}</span>` });
  b.dataset.mode = mode;
  modeGroup.append(b);
}
themeRow.before(modeGroup);
// Ground, a half in the first colour, a dot of the second (style.css .theme-swatch).
const SWATCH = '<svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">'
  + '<circle cx="8" cy="8" r="6.5"/><path d="M8 2.5a5.5 5.5 0 0 1 0 11z"/>'
  + '<circle cx="5.3" cy="8" r="1.7"/></svg>';
for (const theme of THEMES) {
  const b = document.createElement("button");
  Object.assign(b, { type: "button", className: "head-btn theme-swatch", title: `Theme: ${theme.name}`,
                     innerHTML: SWATCH, onclick: () => setTheme(theme) });
  b.setAttribute("aria-label", b.title);
  b.dataset.theme = theme.id;
  themeRow.append(b);
}
paintTheme();
// The theme and face rows scroll sideways (style.css): the wheel turns them, and opening the menu
// brings the picked one into view.
const lookRows = [themeRow, $("head-faces")];
for (const row of lookRows) {
  row.addEventListener("wheel", (e) => {
    if (row.scrollWidth <= row.clientWidth || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
    row.scrollLeft += e.deltaY;
    e.preventDefault();
  }, { passive: false });
}
function showPicked() {
  requestAnimationFrame(() => {
    for (const row of lookRows) {
      const b = row.querySelector('[aria-pressed="true"]');
      if (!b) continue;
      const left = b.offsetLeft - row.offsetLeft;
      if (left < row.scrollLeft || left + b.offsetWidth > row.scrollLeft + row.clientWidth) {
        row.scrollLeft = left + b.offsetWidth - row.clientWidth;
      }
    }
  });
}

// "Shut down after last activity" (index.html #head-power). The gateway keeps
// the watch; the page only arms it, cancels it and draws what it answers.
let shutdown = { armed: false, minutes: 5 };
// The last time each daily row was on at, shown dimmed while it is off.
const LAST_TIMES_KEY = "pronis.timesLast";
const lastTimes = { at: "20:00", wake: "08:00" };
try { Object.assign(lastTimes, JSON.parse(window.haiStore.get(LAST_TIMES_KEY))); } catch { /* defaults */ }
const setTimeRow = (input, on) => {
  input.closest("label").classList.toggle("off", !on);
  const sw = input.closest("label").querySelector(".time-switch");
  sw.setAttribute("aria-checked", String(on));
  sw.title = on ? `On at ${input.value}: click to turn off` : `Off: click to turn on at ${input.value}`;
};
let powerAsking = null;
export function renderShutdown(v) {
  if (!v || v.error) return;
  shutdown = v;
  const label = el.headPowerLabel;
  el.headPower.classList.toggle("armed", !!v.armed);
  el.headPower.classList.toggle("asking", !!powerAsking);
  if (powerAsking) {
    label.textContent = `Shut down once every tab and the desktop are quiet for ${v.minutes} min? Click again`;
  } else if (!v.armed) {
    label.textContent = "";
  } else if (v.seconds_left != null && !(v.busy && v.busy.length)) {
    const s = Math.ceil(v.seconds_left);
    label.textContent = `shutdown in ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  } else {
    label.textContent = "shutdown armed";
  }
  label.hidden = !label.textContent;
  el.timeStatus.textContent = label.textContent;
  el.timeStatus.hidden = label.hidden;
  // Off keeps the last time set, dimmed, so switching back on brings it back.
  for (const [input, key] of [[el.timeAt, "at"], [el.timeWake, "wake"]]) {
    if (v[key] && v[key] !== lastTimes[key]) {
      lastTimes[key] = v[key];
      window.haiStore.set(LAST_TIMES_KEY, JSON.stringify(lastTimes));
    }
    if (document.activeElement !== input) input.value = v[key] || lastTimes[key];
    setTimeRow(input, !!v[key]);
  }
  const explain = !!v.at && !window.haiStore.get(AT_EXPLAINED_KEY);
  const explainEl = $("time-explain");
  explainEl.hidden = !explain;
  explainEl.textContent = explain
    ? `At ${v.at}, it waits until every tab and the desktop have been quiet for ${v.minutes} min, then shuts down`
    : "";
  const needSetup = !!v.wake && !v.wake_ready;
  el.timeNote.hidden = !needSetup;
  el.timeNote.textContent = needSetup ? "Turn-on needs the one-time root setup from install.sh" : "";
  el.headPower.title = v.armed ? "Cancel the shutdown" : "Shut down after last activity";
}
el.headPower.onclick = () => {
  if (shutdown.armed) {
    sendQuiet({ type: "shutdown.cancel" });
  } else if (powerAsking) {
    clearTimeout(powerAsking);
    powerAsking = null;
    sendQuiet({ type: "shutdown.arm" });
  } else {
    powerAsking = setTimeout(() => { powerAsking = null; renderShutdown(shutdown); }, 5000);
  }
  renderShutdown(shutdown);
};
// The daily times: one schedule message carries both, so a change to one resends the other as it is.
const setTime = (key, value) => {
  shutdown = { ...shutdown, [key]: value };
  renderShutdown(shutdown);
  sendQuiet({ type: "shutdown.schedule", at: shutdown.at || null, wake: shutdown.wake || null });
};
// The soft shutdown is a file of its own in the Claude Code profile, shared by both boxes.
let packUp = { at: null, hour: "19:00" };
const setSoft = (at) => sendQuiet({ type: "packup.set", at });
const TIMES = {
  "time-at": { on: () => !!shutdown.at, set: (on) => setTime("at", on ? el.timeAt.value || lastTimes.at : null) },
  "time-wake": { on: () => !!shutdown.wake, set: (on) => setTime("wake", on ? el.timeWake.value || lastTimes.wake : null) },
  "time-soft": { on: () => !!packUp.at, set: (on) => setSoft(on ? el.timeSoft.value || packUp.hour : null) },
};
for (const [id, t] of Object.entries(TIMES)) {
  const input = document.getElementById(id);
  input.onchange = () => t.set(!!input.value);
  // A click on a switched-off time turns it on at that time.
  input.addEventListener("click", () => { if (!t.on()) t.set(true); });
  document.querySelector(`.time-switch[data-for="${id}"]`).onclick = () => t.set(!t.on());
}
// The hook counts whole hours, so the gateway answers with the hour it stored.
export function renderPackUp(v) {
  if (!v || v.error) { sendQuiet({ type: "packup" }); return; }
  packUp = v;
  el.timeSoftRow.hidden = !v.hooked;
  if (document.activeElement !== el.timeSoft) el.timeSoft.value = v.at || v.hour || "";
  setTimeRow(el.timeSoft, !!v.at);
}
// The times drawer stays as the owner left it, across reloads too (a restart reloads the page).
const TIMES_OPEN_KEY = "pronis.timesOpen";
// The Auto shut down note is said once: closing the drawer while it shows marks it read.
const AT_EXPLAINED_KEY = "pronis.autoShutdownExplained";
const setTimesOpen = (open) => {
  if (!open && !$("time-explain").hidden) { window.haiStore.set(AT_EXPLAINED_KEY, "1"); renderShutdown(shutdown); }
  el.timesToggle.setAttribute("aria-expanded", String(open));
  el.headPower.closest(".power-wrap").classList.toggle("times-open", open);
  window.haiStore.set(TIMES_OPEN_KEY, open ? "1" : "");
};
el.timesToggle.onclick = () => setTimesOpen(el.timesToggle.getAttribute("aria-expanded") !== "true");
// A press anywhere outside the drawer and its power button closes it.
document.addEventListener("pointerdown", (e) => {
  if (el.timesToggle.getAttribute("aria-expanded") === "true" && !el.headPower.closest(".power-wrap").contains(e.target)) setTimesOpen(false);
});
setTimesOpen(window.haiStore.get(TIMES_OPEN_KEY) === "1");
// Read even while disarmed: the scheduled time arms the watch from the gateway side.
setInterval(() => sendQuiet({ type: "shutdown" }), 5000);

// Restart what changed (index.html #head-refresh). The gateway's answer names the
// units git_sync is restarting; the reload waits for them, since the page's own
// server may be one, and is all it takes when none is.
const REFRESH_WAIT_MS = 6000;
// While it would cut work off (amber, `cuts` below), the first click only arms it and says
// what it would cut, under the button; a second click within ARM_MS restarts. confirm()
// would freeze WebKitGTK, so this is the cockpit's usual two clicks (jobs.js Stop).
const ARM_MS = 6000;
let armedUntil = 0;
function disarm() {
  armedUntil = 0;
  $("head-refresh").classList.remove("armed");
  titleRefresh();
}
$("head-refresh").onclick = () => {
  const button = $("head-refresh");
  if (cuts.length && Date.now() > armedUntil) {
    armedUntil = Date.now() + ARM_MS;
    button.dataset.warn = `Click again to restart and cut off: ${cuts.join("; ")}`;
    button.classList.add("armed");
    setTimeout(() => { if (Date.now() >= armedUntil) disarm(); }, ARM_MS);
    return;
  }
  armedUntil = 0;
  button.classList.remove("armed");
  button.disabled = true;
  sendQuiet({ type: "stack.refresh" });
};
// The setup card's Restart now (setup.js): the same restart, armed on the card itself, since this
// button's armed note sits in a closed window menu.
export const stackCuts = () => cuts;
export function refreshStack() {
  $("head-refresh").disabled = true;
  sendQuiet({ type: "stack.refresh" });
}
// Called by the window each minute (window.py tell_stale): this page is older
// than the checkout, and the button is what loads the new one.
// The button forces past work a timer's restart would wait for, so it says what it would cut
// before it is pressed: the gateway's `stack.check` (git_sync's dry run) every few seconds.
const CHECK_MS = 10000;
let staleNow = false;
// git_sync's dry run would restart a unit: its code or a settings file it reads at start
// (surface.env) changed after it started. The window's check sees only new commits.
let restartingNow = false;
let cuts = [];
function titleRefresh() {
  const button = $("head-refresh");
  if (button.disabled) return;
  const base = staleNow ? "Newer code on disk: restart what changed and reload"
    : restartingNow ? "Changed code or settings not loaded yet: restart what changed and reload"
    : "Restart what changed and reload";
  const label = cuts.length ? `${base}. Pressing it now cuts off: ${cuts.join("; ")}` : base;
  button.title = label;
  button.setAttribute("aria-label", label);
}
// The refresh button sits in the window menu, so the menu's button wears its look too.
const refreshLooks = (cls, on) => { for (const id of ["head-refresh", "head-win"]) $(id).classList.toggle(cls, on); };
window.haiStale = (on) => {
  staleNow = !!on;
  refreshLooks("stale", staleNow || restartingNow);
  titleRefresh();
};
export function stackChecked(v) {
  cuts = v.error ? [] : v.cuts || [];
  restartingNow = !v.error && (v.restarting || []).length > 0;
  refreshLooks("cuts", cuts.length > 0);
  refreshLooks("stale", staleNow || restartingNow);
  titleRefresh();
  // The Marketplace shows its own restart control from the same check (marketplace.js).
  document.dispatchEvent(new CustomEvent("pronis:stack", { detail: v }));
}
const checkStack = () => {
  if (document.visibilityState === "visible") sendQuiet({ type: "stack.check" });
};
setInterval(checkStack, CHECK_MS);
document.addEventListener("visibilitychange", checkStack);
export function stackRefreshed(v) {
  const button = $("head-refresh");
  if (v.error) {
    button.disabled = false;
    button.title = `Restart failed: ${v.error}`;
    return;
  }
  button.title = v.restarting.length ? `Restarting ${v.restarting.join(", ")}…` : "Reloading…";
  setTimeout(() => location.reload(), v.restarting.length ? REFRESH_WAIT_MS : 0);
}

// Do not disturb (index.html #head-dnd). The gateway keeps it (dnd.py); the page
// asks for the flip and draws what comes back, so a reload and the orb agree.
export function renderDnd(on) {
  el.headDnd.classList.toggle("on", !!on);
  el.headDnd.setAttribute("aria-pressed", String(!!on));
  el.headDnd.title = on ? "Do not disturb is on: click to allow popups again"
    : "Do not disturb: no popups, no orange line";
}
// The GPU dot (gpu.py): the gateway sends a frame when the reading changes, and the
// elapsed time is computed here, so it needs no frame of its own.
let gpuFrame = null;
function gpuSummary(f) {
  const since = f.since ? Math.max(0, Math.round(Date.now() / 1000 - f.since)) : 0;
  const on = since >= 3600 ? `${Math.floor(since / 3600)} h ${Math.floor(since % 3600 / 60)} min`
    : since >= 60 ? `${Math.floor(since / 60)} min` : `${since} s`;
  const lines = [f.card === "absent" ? "GPU: no NVIDIA card"
    : f.card === "active" ? `GPU: card on for ${on}` : `GPU: card off (${f.card})`];
  if (f.busy) lines.push("local model generating");
  for (const h of f.holders || []) lines.push(`${h.name}, pid ${h.pid}`);
  if (f.asked?.length) lines.push(`asked by ${f.asked.join(", ")}`);
  for (const b of f.box || []) lines.push(b.text);
  return lines.join("\n");
}
export function renderGpu(f = gpuFrame) {
  if (!f) return;
  gpuFrame = f;
  const other = (f.holders || []).some((h) => h.kind !== "model");
  el.gpuDot.dataset.state = f.card !== "active" ? "off"
    : f.busy ? "busy" : other ? "other" : "idle";
  // A second ring for the owner's box (gateway box rows): teal while it serves a request, grey
  // while a model is only loaded; any other state is only in the hover (the owner, 2026-11-14).
  const rows = f.box || [];
  if (rows.some((b) => b.busy)) el.gpuDot.dataset.box = "working";
  else if (rows.some((b) => b.state === "running")) el.gpuDot.dataset.box = "loaded";
  else delete el.gpuDot.dataset.box;
  const text = gpuSummary(f);
  el.gpuDot.title = text;
  el.gpuDot.setAttribute("aria-label", text.replaceAll("\n", ", "));
}
// The card-on time moves without a frame.
setInterval(() => renderGpu(), 60000);
window.__renderGpu = renderGpu; // the browser check drives the dot with a frame of its own

el.headDnd.onclick = () => sendQuiet({ type: "dnd.set", on: !el.headDnd.classList.contains("on") });

// A confirmation in the page's own dialog (index.html #confirm). Confirm runs `ok`, and
// Cancel, Escape and a click outside do nothing.
function askConfirm(title, body, okLabel, ok) {
  const d = $("confirm");
  $("confirm-title").textContent = title;
  $("confirm-body").textContent = body;
  $("confirm-ok").textContent = okLabel;
  $("confirm-ok").onclick = () => { d.close(); ok(); };
  $("confirm-cancel").onclick = () => d.close();
  d.onclick = (e) => { if (e.target === d) d.close(); };
  d.showModal();
  $("confirm-cancel").focus();
}

// The window's controls (index.html #head-full, #head-mini, #head-minimise). Only the always-on
// window hosts a message handler, so a browser tab never shows them. The window answers
// every change with haiWindowOptions, so what is drawn is what the window holds.
const windowHost = window.webkit?.messageHandlers?.hai;
function windowPost(msg) { windowHost?.postMessage({ window: msg }); }
const windowState = { full: false, mini: false, summon: "", minutes: 0 };
// The orb's face (index.html #head-faces): the window saves it for this box and redraws the
// orb and this page's face at once (window/pages.py set_face), then answers with it here.
const faceButtons = $("head-faces").querySelectorAll("button[data-face]");
window.haiWindowOptions = (o) => {
  Object.assign(windowState, { full: !!o.full, mini: !!o.mini, summon: o.summon || "",
                               minutes: o.minutes || 0 });
  $("head-full").setAttribute("aria-pressed", String(windowState.full));
  $("head-mini").setAttribute("aria-pressed", String(windowState.mini));
  for (const b of faceButtons) b.setAttribute("aria-pressed", String(b.dataset.face === (o.face || "classic")));
  if ((o.picked || "") !== model.picked) {
    model.picked = o.picked || "";
    const lname = persona(model.picked).name.toLowerCase();
    document.querySelector("h1 .brand").textContent = lname;
    document.title = `${lname} cockpit`;
    renderLight();
  }
};
function minimiseText() {
  const ways = [`click the ${NAME} icon in the system tray`];
  if (windowState.summon) ways.push(`press ${windowState.summon}`);
  const back = windowState.minutes > 0
    ? `, or wait: it returns by itself after ${windowState.minutes} minutes` : "";
  return `The orb disappears from the screen. To bring it back, ${ways.join(", ")}${back}.`;
}
if (windowHost) {
  $("head-full").hidden = false;
  $("head-full").onclick = () => windowPost({ options: { full: !windowState.full } });
  $("head-mini").hidden = false;
  $("head-minimise").hidden = false;
  $("head-faces").hidden = false;
  $("head-faces-break").hidden = false;
  for (const b of faceButtons) b.onclick = () => windowPost({ face: b.dataset.face });
  $("head-mini").onclick = () => windowPost({ options: { mini: !windowState.mini } });
  windowPost({ state: true }); // the load's own push can land before this module runs
  $("head-minimise").onclick = () => askConfirm(
    "Hide the window?", minimiseText(), "Hide", () => windowPost({ minimise: true }));
}
// Shut down HAI OS (the gateway runs `pronis down`; cockpit principal only), also in a browser.
$("head-stop").onclick = () => askConfirm(
  `Shut down ${NAME}?`,
  "This stops the whole interface: the window, the cockpit, the gateway and the background "
  + "jobs, and closes the terminals (each is remembered and reopens resumed when a cockpit "
  + "next connects). There is no launcher icon: start it again with `pronis up` in a "
  + "terminal, or log in again.",
  "Shut down", () => sendQuiet({ type: "stack.down" }));

// The face's controls are pinned over the header's top right (style.css
// .head-controls), so the mode strip never learns how wide they are: in a small
// window the tabs ran underneath them. Each step is tried in turn until the strip
// ends left of them — labels but the open page's go, then that one and the model
// name shrinks, then step 3 folds the controls that are not for every minute (do
// not disturb, shutdown, the GPU dot) behind one menu button and cuts the model
// names to their first word, so the digits stay beside the face as long as they can.
// Step 4 is retired: it folded the window's controls, which now sit behind their own
// hover menu at every width with refresh, edit and the Marketplace's + (index.html
// #head-win-wrap). Only then does the strip take a row of its own
// with its names (5), then only its digits there (6); step 7 folds the pages into the
// ⌘K button when the digits still wrap. Edit mode takes the same steps but the names'
// own row: a page's × names its page in its hover and its second-click hint (edit.js),
// so a bare digit beside it is safe. It stops at 6: its pencils and × need the page
// buttons on screen.
const header = document.querySelector("header");
const modes = $("modes");
const headControls = $("head-controls");
const paletteBtn = $("palette-open");
// Moved, never copied: this file and app.js hold these elements' handlers. A comment
// node keeps each one's place in the row for the way back.
const folds = [
  ["head-more", [el.headDnd, el.headPower.closest(".power-wrap"), el.gpuDot]],
].map(([id, nodes]) => ({
  wrap: $(`${id}-wrap`), btn: $(id), menu: $(`${id}-menu`),
  nodes: nodes.map((node) => ({ node, mark: document.createComment("") })),
}));
const moreWrap = folds[0].wrap;
// The window's controls never fold: the hover opens their menu (style.css), a click pins it.
const menus = [...folds, { wrap: $("head-win-wrap"), btn: $("head-win"), menu: $("head-win-menu") }];
function setMenu(f, open) {
  f.menu.hidden = !open;
  f.btn.setAttribute("aria-expanded", String(open));
}
// One menu open at a time: both drop from the same spot under the controls, the hover too.
// The hover outlives the pointer by half a second (.hover, style.css), so the straight
// line from the button to the menu's far buttons, which leaves both, does not close it.
const winWrap = menus[1].wrap;
let winLeave = 0;
winWrap.onpointerenter = () => {
  clearTimeout(winLeave);
  if (!winWrap.classList.contains("hover")) showPicked();
  winWrap.classList.add("hover");
  setMenu(folds[0], false);
};
winWrap.onpointerleave = () => {
  winLeave = setTimeout(() => winWrap.classList.remove("hover"), 500);
};
for (const f of menus) {
  f.btn.onclick = () => {
    const open = f.menu.hidden;
    for (const g of menus) setMenu(g, g === f && open);
    if (open) showPicked();
  };
}
// A menu a click pinned open closes on a press anywhere outside it and its button. The tour's
// card is not outside: its steps hold the window menu open while Next is pressed.
document.addEventListener("pointerdown", (e) => {
  if (e.target.closest?.("#tour-card")) return;
  for (const f of menus) if (!f.menu.hidden && !f.wrap.contains(e.target)) setMenu(f, false);
});
// A model's whole name is for the wide header: beside the fold its first word is what
// fits. The picker repaints its options, so they are cut again when it does.
function cutModelNames() {
  for (const o of el.modelSelect.options) {
    if (!o.dataset.full) o.dataset.full = o.textContent;
    const text = moreWrap.hidden ? o.dataset.full : o.dataset.full.split(/\s+/)[0];
    if (o.textContent !== text) o.textContent = text;
  }
}
// The select's own children only, not its options' text, so cutting a name never re-fires it.
new MutationObserver(cutModelNames).observe(el.modelSelect, { childList: true });
// How many of the menus are folded: 1 the settings.
function foldControls(count) {
  folds.forEach((f, i) => {
    const on = i < count;
    if (on === !f.wrap.hidden) return;
    f.wrap.hidden = !on;
    for (const n of f.nodes) {
      if (on) { n.node.before(n.mark); f.menu.append(n.node); }
      else n.mark.replaceWith(n.node);
    }
    if (!on) setMenu(f, false);
  });
  cutModelNames();
}
// At step 7 the button names the open page by its number, as the strip did at step 6.
function paintPalette(step) {
  const kbd = paletteBtn.querySelector("kbd");
  const page = step === 7 && modes.querySelector("button.active kbd")?.textContent;
  // Only on a change: the strip's observer below watches this text, so a rewrite refits forever.
  if (kbd.textContent !== (page || "⌘K")) kbd.textContent = page || "⌘K";
  if (page) {
    paletteBtn.title = "Pages: open the page menu (Ctrl+K)";
    paletteBtn.setAttribute("aria-label", `Pages, page ${page} is open`);
  } else {
    paletteBtn.removeAttribute("title");
    paletteBtn.removeAttribute("aria-label");
  }
}
let fitQueued = false;
// A refit moves the folded controls out of their menu and back, and a button taken out
// of the page between press and release never gets its click: a press that started a
// refit (seen on a theme click in the menu) lost the click. Refits wait for the release.
let pressed = false, fitHeld = false;
addEventListener("pointerdown", () => { pressed = true; }, true);
for (const type of ["pointerup", "pointercancel"]) {
  addEventListener(type, () => {
    pressed = false;
    if (fitHeld) { fitHeld = false; queueFit(); }
  }, true);
}
function fitHeader() {
  fitQueued = false;
  if (pressed) { fitHeld = true; return; }
  const last = document.body.dataset.edit ? 6 : 7;
  // Read per step: a narrower model menu moves the controls' left edge.
  const clear = (el) => el.getBoundingClientRect().right + 8 <= headControls.getBoundingClientRect().left;
  const fits = (step) => step < 5 ? clear(modes)
    // A row of its own wraps rather than overflows, and leaves the title alone beside them.
    : modes.firstElementChild.offsetTop === paletteBtn.offsetTop && clear(header.querySelector("h1"));
  // The walk starts at step 0 with the controls out, which closes the menu: a refit that
  // lands on the same step (a theme flip, a chip appearing) must give it back open.
  const wasOpen = menus.find((f) => !f.menu.hidden);
  let step = 0;
  for (; step <= last; step++) {
    // Step 5 gives the names back on a row of their own; edit mode keeps its digits as the
    // rest of the cockpit does there, as the owner asked, and goes on to step 6.
    if (step === 4 || (step === 5 && document.body.dataset.edit)) continue;
    if (step) header.dataset.tight = String(step);
    else delete header.dataset.tight;
    foldControls(step >= 3 ? 1 : 0);
    if (step === last || fits(step)) break;
  }
  if (wasOpen && !wasOpen.wrap.hidden) setMenu(wasOpen, true);
  paintPalette(step);
}
const queueFit = () => { if (!fitQueued) { fitQueued = true; requestAnimationFrame(fitHeader); } };
// The page's own width and the controls' (an armed shutdown label, the window's
// buttons appearing); the strip's buttons arrive after layout.js boots.
new ResizeObserver(queueFit).observe(header);
new ResizeObserver(queueFit).observe(headControls);
// Not a page's × arming: its hint widens the strip, and a refit then moved the
// strip out from under the pointer before the second click.
new MutationObserver((ms) => { if (ms.some((m) => !m.target.classList?.contains("edit-del-page"))) queueFit(); })
  .observe(modes, { childList: true, subtree: true, attributes: true, attributeFilter: ["class"] });
new MutationObserver(queueFit).observe(document.body, { attributes: true, attributeFilter: ["data-edit"] });
