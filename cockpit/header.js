/* The header's controls: edit, theme, shut down after activity, do not disturb, the GPU dot,
   the confirmation dialog, the window's own buttons and the stop button. */

import { $, el } from "./model.js";
import { sendQuiet } from "./wire.js";

// Edit mode itself is Phase 4's; this is only the seam it lands on — a data
// attribute so any panel or style can key off "is the layout editable" without
// this file knowing what edit mode does.
el.headEdit.onclick = () => {
  if (document.body.dataset.edit) delete document.body.dataset.edit;
  else document.body.dataset.edit = "on";
};

// On <html>, not <body>: the head's own inline script (index.html) reads
// this same flag before <body> exists, to paint the right theme on first
// frame instead of flashing dark then swapping.
el.headTheme.onclick = () => {
  const on = document.documentElement.dataset.theme === "light-blue";
  if (on) delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = "light-blue";
  try { localStorage.setItem("hai-theme", on ? "dark" : "light-blue"); } catch (_) { /* no-op */ }
};

// "Shut down after last activity" (index.html #head-power). The gateway keeps
// the watch; the page only arms it, cancels it and draws what it answers.
let shutdown = { armed: false, minutes: 5 };
let powerAsking = null;
export function renderShutdown(v) {
  if (!v || v.error) return;
  shutdown = v;
  const label = el.headPowerLabel;
  el.headPower.classList.toggle("armed", !!v.armed);
  el.headPower.classList.toggle("asking", !!powerAsking);
  if (powerAsking) {
    label.textContent = `Shut down once every tab is quiet for ${v.minutes} min? Click again`;
  } else if (!v.armed) {
    label.textContent = "";
  } else if (v.seconds_left != null && !(v.busy && v.busy.length)) {
    const s = Math.ceil(v.seconds_left);
    label.textContent = `shutdown in ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  } else {
    label.textContent = "shutdown armed";
  }
  label.hidden = !label.textContent;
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
setInterval(() => { if (shutdown.armed) sendQuiet({ type: "shutdown" }); }, 5000);

// Restart what changed (index.html #head-refresh). The gateway's answer names the
// units git_sync is restarting; the reload waits for them, since the page's own
// server may be one, and is all it takes when none is.
const REFRESH_WAIT_MS = 6000;
$("head-refresh").onclick = () => {
  $("head-refresh").disabled = true;
  sendQuiet({ type: "stack.refresh" });
};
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
  return lines.join("\n");
}
export function renderGpu(f = gpuFrame) {
  if (!f) return;
  gpuFrame = f;
  const other = (f.holders || []).some((h) => h.kind !== "model");
  el.gpuDot.dataset.state = f.card !== "active" ? "off"
    : f.busy ? "busy" : other ? "other" : "idle";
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

// The window's controls (index.html #head-mini, #head-minimise). Only the always-on
// window hosts a message handler, so a browser tab never shows them. The window answers
// every change with haiWindowOptions, so what is drawn is what the window holds.
const windowHost = window.webkit?.messageHandlers?.hai;
function windowPost(msg) { windowHost?.postMessage({ window: msg }); }
const windowState = { mini: false, summon: "", minutes: 0 };
window.haiWindowOptions = (o) => {
  Object.assign(windowState, { mini: !!o.mini, summon: o.summon || "", minutes: o.minutes || 0 });
  $("head-mini").setAttribute("aria-pressed", String(windowState.mini));
};
function minimiseText() {
  const ways = ["click the HAI OS icon in the system tray"];
  if (windowState.summon) ways.push(`press ${windowState.summon}`);
  const back = windowState.minutes > 0
    ? `, or wait: it returns by itself after ${windowState.minutes} minutes` : "";
  return `The orb disappears from the screen. To bring it back, ${ways.join(", ")}${back}.`;
}
if (windowHost) {
  $("head-mini").hidden = false;
  $("head-minimise").hidden = false;
  $("head-mini").onclick = () => windowPost({ options: { mini: !windowState.mini } });
  windowPost({ state: true }); // the load's own push can land before this module runs
  $("head-minimise").onclick = () => askConfirm(
    "Hide the window?", minimiseText(), "Hide", () => windowPost({ minimise: true }));
}
// Shut down HAI OS (the gateway runs `haictl down`; cockpit principal only), also in a browser.
$("head-stop").onclick = () => askConfirm(
  "Shut down HAI OS?",
  "This stops the whole interface: the window, the cockpit, the gateway and the background "
  + "jobs, and closes the terminals (each is remembered and reopens resumed when a cockpit "
  + "next connects). There is no launcher icon: start it again with `haictl up` in a "
  + "terminal, or log in again.",
  "Shut down", () => sendQuiet({ type: "stack.down" }));

// The face's controls are pinned over the header's top right (style.css
// .head-controls), so the mode strip never learns how wide they are: in a small
// window the tabs ran underneath them. Each step is tried in turn until the strip
// ends left of them — labels but the open page's go, then that one and the model
// name shrinks, then the strip takes a row of its own with its names, then only
// its digits there. Edit mode takes the same steps: a page's × names its page in
// its hover and its second-click hint (edit.js), so a bare digit beside it is safe.
const header = document.querySelector("header");
const modes = $("modes");
const headControls = $("head-controls");
let fitQueued = false;
function fitHeader() {
  fitQueued = false;
  const steps = [0, 1, 2, 3, 4];
  // Read per step: a narrower model menu moves the controls' left edge.
  const clear = (el) => el.getBoundingClientRect().right + 8 <= headControls.getBoundingClientRect().left;
  const fits = (step) => step < 3 ? clear(modes)
    // A row of its own wraps rather than overflows, and leaves the title alone beside them.
    : modes.firstElementChild.offsetTop === $("palette-open").offsetTop && clear(header.querySelector("h1"));
  for (const step of steps) {
    if (step) header.dataset.tight = String(step);
    else delete header.dataset.tight;
    if (step === steps[steps.length - 1] || fits(step)) break;
  }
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
