/* The setup notice: whether the box was ever finished being installed. */

import { clip, el, model, node } from "./model.js";
import { renderLight } from "./health.js";
import { sendQuiet } from "./wire.js";
import { NAME } from "./name.js";
import { companionPicker } from "./companions.js";
import { refreshStack, stackCuts } from "./header.js";

// The card moves by its head (see "moving the card out of the way" below).
const MOVE_HINT = "Drag to move · double-click to put it back";
const PLACE_KEY = "pronis.setup.place";

// -- the setup notice --------------------------------------------------------
/* The strip above says what is impaired right now; this says whether the box
   was ever finished being installed — a condition, not an event, so it draws
   as a standing card in #notify-stack rather than a line in the strip. The composition
   grades it off disk (machine/install/setup_state.py) and the gateway relays
   it, so a box with nothing running still gets a straight answer — and the
   button re-runs the installer in the terminal panel, where step 4's key
   prompt and step 6's doctor board are readable while they happen. */

/** What the card is showing right now, so a dismiss can be told apart from a
    genuine change: the label and blocking-ness of every short step, in
    order. Two states with the same short steps are the same notice. */
function setupSignature(short, unkeyed) {
  return [...short.map((s) => `${s.label}:${s.blocking}`), ...unkeyed.map((b) => `box:${b.name}`)].join("|");
}

export function renderSetup() {
  const state = model.setup;
  // B11: a yes to "Do you already have a Matrix account?" shows the second account in Messages.
  const messagesStep = state?.steps?.find((s) => s.id === "messages");
  if (messagesStep) window.haiChat?.setOther(messagesStep.other === true);
  el.setup.replaceChildren();
  // Nothing asked yet, or a gateway that cannot reach the check: no claim is
  // better than a wrong one, and the strip already says the gateway is down.
  const short = !state || state.error ? [] : (state.steps || []).filter((s) => !s.ok);
  model.setupShort = short;
  // A box found on the USB link whose API key was never pasted: the card offers the field.
  const unkeyed = state && !state.error ? (state.boxes || []).filter((b) => !b.keyed) : [];
  const signature = setupSignature(short, unkeyed);
  // Only services still on the old code: the run is over and the sync restarts them by itself,
  // so the card says it is finished rather than short (owner, 2026-12-08: "is it done or what").
  const settling = short.length > 0 && !unkeyed.length && short.every((s) => s.id === "restarts");
  // The *Messages* answer just stored (setup.messages). Own is installed by
  // install.sh, which reads the stored answer: start it the way "Run setup"
  // does. Deleted once acted on, so a repaint never starts a second tab.
  if (state?.chosen) {
    model.setupNote = state.chosen === "own" ? "messages: own server — setting it up in a terminal tab"
      : `messages: ${state.chosen}`;
    if (state.chosen === "own") window.startTerminal(state.launcher || "install");
    delete state.chosen;
  }
  // The companion apps just stored (setup.companions): the gateway installs them in the
  // background, so the card follows that run and shows its state. Said once, like the above.
  if (state?.companions_chosen) {
    if (state.companions_chosen.length) {
      model.setupNote = "companions: starting the install in the background";
      followCompanions();
    } else model.setupNote = "companions: none";
    delete state.companions_chosen;
  }
  // An error answer has no steps at all, which must not read as "all fine".
  if (model.setupDone === "pending" && state && !state.error) {
    const ran = model.setupRan || "install.sh";
    // A box that updates itself says a clean run on its tab turning green, never a card
    // (owner, 2026-12-11: "I don't need this showing up if I have auto updates").
    model.setupDone = state.auto_update === true && (settling || !short.length) ? null
      : settling ? `${ran} finished`
      : short.length ? `${ran} finished — the steps above are still short`
      : `${ran} finished — every step checks out`;
  } else if (state?.applied && !short.length) {
    model.setupDone = `added ${state.applied.applied.join(", ")} · gateway ${state.applied.gateway} — every step checks out`;
    delete state.applied; // said once: a dismiss must not bring it back
  }
  const done = model.setupDone === "pending" ? null : model.setupDone;
  if (!short.length && done) {
    // Nothing left to fix: the card says so once, and goes when dismissed.
    el.setup.hidden = false;
    // Green for a run that finished; amber for one closed before its end.
    el.setup.className = "setup " + (model.setupCut ? "warn" : "ok");
    const head = node("div", "setup-head");
    head.append(node("span", "chip-label", "setup"));
    head.title = MOVE_HINT;
    const close = node("button", "setup-dismiss", "×");
    close.type = "button";
    close.onclick = () => { model.setupDone = null; model.setupCut = false; renderSetup(); };
    head.append(close);
    el.setup.append(head, node("p", "setup-note", done));
    renderLight();
    return;
  }
  if (done) {
    // A run that left steps short still answers the owner who started it,
    // dismissed card or not.
    model.setupNote = done;
    model.setupDismissed = null;
    model.setupDone = null;
  }
  // A finished box draws nothing either — the light beside the title is where
  // "installed" is said, and its tooltip is where it is said in words. The
  // card exists for the box that is short, which is the box that needs it —
  // and stays gone for a short box the owner already dismissed, until the
  // steps that are short actually change (see model.setupDismissed above).
  // A run still going keeps it up, its note saying so, even once the steps it fixed check out.
  // A quiet step (updates and restarts on a box that updates itself) is listed, never a reason to open the card:
  // "Update automatically means no card on my face" (owner, 2026-12-09).
  el.setup.hidden = !model.setupRunning
    && ((!short.some((s) => !s.quiet) && !unkeyed.length) || signature === model.setupDismissed);
  if (el.setup.hidden) { renderLight(); return; }
  const blocking = short.filter((s) => s.blocking);
  el.setup.className = "setup " + (blocking.length ? "bad" : settling && !model.setupRunning ? "ok" : "warn");
  const head = node("div", "setup-head");
  head.append(node("span", "chip-label", "setup"));
  head.title = MOVE_HINT;
  const dismiss = node("button", "setup-dismiss", "×");
  dismiss.type = "button";
  dismiss.title = "Dismiss until the setup steps that are short change";
  dismiss.onclick = () => { model.setupDismissed = signature; renderSetup(); };
  head.append(dismiss);
  el.setup.append(head);
  const chips = node("div", "setup-chips");
  for (const step of short) {
    // A non-blocking step is the model backend: install.sh never spends its
    // 2.9 GB, so it is named with its own command rather than counted against
    // the card — `fix` is that command when the check knows one.
    const chip = node("span", "chip " + (step.blocking ? "bad" : ""));
    chip.append(node("b", null, step.label), node("i", null, clip(step.detail)));
    if (step.fix) chip.title = `run: ${step.fix}`;
    // The updates step: the newest commit titles waiting in each repository (D.192).
    else if (step.titles?.length) chip.title = step.titles.join("\n");
    else if (step.missing?.length) chip.title = `missing: ${step.missing.join(", ")}`;
    chips.append(chip);
  }
  el.setup.append(chips);
  // An existing engine config is never edited by the installer, so its row
  // offers each absent key as a tick instead: ticking one is the owner's
  // consent to that key, and the composition's engine_config.py adds exactly those,
  // keeps a backup and restarts pronis-gateway (setup.apply, cockpit only).
  const engine = short.find((s) => s.id === "engine" && s.options?.length);
  const ticked = model.setupTicked;
  // The answer to an add, read before the boxes are drawn so they draw cleared.
  if (state.apply_error) model.setupNote = `not added: ${state.apply_error}`;
  else if (state.applied) {
    model.setupNote = `added ${state.applied.applied.join(", ")} · gateway ${state.applied.gateway}`;
    ticked.clear();
  }
  for (const id of [...ticked]) {
    if (!engine?.options.some((o) => o.id === id)) ticked.delete(id);
  }
  let add = null;
  if (engine) {
    const box = node("div", "setup-options");
    box.append(node("p", "setup-note", "Tick what to add to the engine config:"));
    for (const option of engine.options) {
      const row = node("label", "setup-option");
      row.title = Object.entries(option.lines || {})
        .map(([key, value]) => `[${option.table}] ${key} = ${value}`).join("\n");
      const tick = document.createElement("input");
      tick.type = "checkbox";
      tick.checked = ticked.has(option.id);
      tick.onchange = () => {
        if (tick.checked) ticked.add(option.id); else ticked.delete(option.id);
        add.disabled = !ticked.size;
      };
      row.append(tick, node("b", null, option.id), node("i", null, option.why));
      box.append(row);
    }
    el.setup.append(box);
    add = node("button", "setup-add", "Add ticked");
    add.type = "button";
    add.disabled = !ticked.size;
    add.title = "adds the ticked keys (the old file is kept beside it), then restarts pronis-gateway";
    add.onclick = () => {
      if (sendQuiet({ type: "setup.apply", keys: [...ticked] })) {
        add.disabled = true;
        model.setupNote = "adding…";
        noteLine.textContent = model.setupNote;
      }
    };
  }
  // Messages (D.76): asked once on every box, one button per answer. Off is
  // the default and a full answer; the card stops asking once one is stored.
  const messages = short.find((s) => s.id === "messages" && s.chosen == null && s.options?.length);
  if (messages) {
    const box = node("div", "setup-options setup-messages");
    box.append(node("p", "setup-note", `Messages — chat with other ${NAME} boxes:`));
    const labels = { off: "Off", own: "My own server", friend: "A friend's server" };
    const row = node("div", "setup-buttons");
    for (const option of messages.options) {
      const pick = node("button", "setup-pick", labels[option.id] || option.id);
      pick.type = "button";
      pick.dataset.choice = option.id;
      pick.title = option.why;
      pick.onclick = () => {
        if (sendQuiet({ type: "setup.messages", choice: option.id })) {
          for (const b of row.querySelectorAll("button")) b.disabled = true;
          model.setupNote = "saving…";
          noteLine.textContent = model.setupNote;
        }
      };
      row.append(pick);
    }
    box.append(row);
    el.setup.append(box);
  }
  // B11: asked once the own server is set up; Yes shows the owner's other Matrix
  // account in Messages (a second Cinny that never gets the main sign-in).
  const other = short.find((s) => s.id === "messages" && s.missing?.includes("an answer"));
  if (other) {
    const box = node("div", "setup-options setup-matrix-other");
    box.append(node("p", "setup-note", "Do you already have a Matrix account?"));
    const row = node("div", "setup-buttons");
    for (const [choice, label] of [["yes", "Yes"], ["no", "No"]]) {
      const pick = node("button", "setup-pick", label);
      pick.type = "button";
      pick.dataset.other = choice;
      pick.title = choice === "yes" ? "Messages gets a switcher to sign in to it" : "Messages shows this box's own account only";
      pick.onclick = () => {
        if (sendQuiet({ type: "setup.other", choice })) {
          for (const b of row.querySelectorAll("button")) b.disabled = true;
          model.setupNote = "saving…";
          noteLine.textContent = model.setupNote;
        }
      };
      row.append(pick);
    }
    box.append(row);
    el.setup.append(box);
  }
  // Companion apps: asked until answered once, then short only for a ticked
  // app that is not installed. Only absent apps are rows: one already on the
  // box has nothing to install, and offering it reads as a reinstall.
  const companions = short.find((s) => s.id === "companions" && s.options?.length);
  if (companions) {
    // The ticks are the setup card's own (companions.js); the button opens the Marketplace, where each app installs from its card.
    const [box, save] = companionPicker(companions, () => {
      model.setupNote = "saving…";
      noteLine.textContent = model.setupNote;
    });
    el.setup.append(box);
    const market = node("button", "setup-again", "Marketplace");
    market.type = "button";
    market.dataset.openPanel = "marketplace";
    market.title = "Open the Marketplace: addons and companion apps";
    el.setup.append(save, market);
  }
  // New addons: the catalogue addons this box never addressed, each with its switch (the
  // enabled state pre-set). A flip sends the Marketplace's own addons.change, which marks it
  // addressed; "Keep as is" marks the rest addressed without changing anything.
  const newAddons = short.find((s) => s.id === "addons" && s.options?.length);
  if (newAddons) {
    const box = node("div", "setup-options setup-addons");
    box.append(node("p", "setup-note", "New addons — switch any on or off:"));
    const lock = () => { for (const b of [...box.querySelectorAll("input"), keep]) b.disabled = true; };
    for (const option of newAddons.options) {
      const row = node("label", "setup-addon");
      row.dataset.addon = option.id;
      const tick = document.createElement("input");
      tick.type = "checkbox";
      tick.role = "switch";
      tick.checked = option.enabled;
      tick.onchange = () => {
        if (sendQuiet({ type: "addons.change", action: tick.checked ? "enable" : "disable", ids: [option.id] })) {
          lock();
          model.setupNote = tick.checked ? (option.installed ? "turning on…" : "downloading and turning on…") : "turning off…";
          noteLine.textContent = model.setupNote;
        } else tick.checked = !tick.checked;
      };
      row.append(tick, node("b", null, option.name), node("i", null, option.description || ""));
      box.append(row);
    }
    const keep = node("button", "setup-save", "Keep as is");
    keep.type = "button";
    keep.title = "Leaves every listed addon as it is now and stops listing it here";
    keep.onclick = () => {
      if (sendQuiet({ type: "addons.change", action: "dismiss", ids: newAddons.options.map((o) => o.id) })) {
        lock();
        model.setupNote = "saving…";
        noteLine.textContent = model.setupNote;
      }
    };
    // Outside the list, like the companions' Save: a long list scrolls, its button stays in view.
    el.setup.append(box, keep);
  }
  // A Tiiny (or any box) on the USB link: its key is the one thing that cannot be found.
  // The key goes to the gateway as typed and is never kept on the page.
  if (state.box_error) model.setupNote = `not saved: ${state.box_error}`;
  else if (state.box_saved) { model.setupNote = `key saved for ${state.box_saved}`; delete state.box_saved; }
  for (const found of unkeyed) {
    const box = node("div", "setup-options setup-box");
    box.dataset.box = found.name;
    box.append(node("p", "setup-note",
      "A Tiiny is plugged in by USB. Paste its API key to use its models here: run `tiiny auth key` in a terminal (the Tiiny CLI; the ? page says how to install it)."));
    const field = document.createElement("input");
    field.type = "password";
    field.autocomplete = "off";
    field.spellcheck = false;
    field.placeholder = `API key for ${found.name}`;
    const store = node("button", "setup-save", "Save key");
    store.type = "button";
    store.onclick = () => {
      if (sendQuiet({ type: "setup.box_key", name: found.name, key: field.value })) {
        field.value = "";
        store.disabled = true;
        model.setupNote = "saving…";
        noteLine.textContent = model.setupNote;
      }
    };
    box.append(field, store);
    el.setup.append(box);
  }
  const noteLine = node("p", "setup-note", model.setupNote || "");
  el.setup.append(noteLine);
  // Code updates wait for Update unless this box takes them by itself (D.192); the tick
  // shows beside them, and stays on any card drawn while it is on, so it can be turned off.
  const updates = short.find((s) => s.id === "updates");
  if (updates || state.auto_update) {
    const row = node("label", "setup-option");
    row.title = "the daily sync then pulls code and restarts what changed, with no one pressing Update";
    const tick = document.createElement("input");
    tick.type = "checkbox";
    tick.checked = state.auto_update === true;
    tick.onchange = () => {
      if (!sendQuiet({ type: "setup.auto_update", on: tick.checked })) tick.checked = !tick.checked;
    };
    row.append(tick, node("span", null, "Update automatically from now on"));
    el.setup.append(row);
  }
  if (settling && !model.setupRunning) {
    const units = short[0].missing.join(", ");
    el.setup.append(node("p", "setup-note",
      `Nothing to do now: ${units} switch${short[0].missing.length > 1 ? "" : "es"} to the new code by `
      + "itself at the next daily sync. You can close this card."));
    const row = node("div", "setup-buttons");
    const now = node("button", "setup-run", "Restart now");
    now.type = "button";
    now.title = "restarts what changed and reloads this page";
    let armed = 0;
    now.onclick = () => {
      // Work it would cut off: the first press only says what, like the window menu's button.
      const cuts = stackCuts();
      if (cuts.length && Date.now() > armed) {
        armed = Date.now() + 6000;
        now.textContent = "Restart anyway";
        noteLine.textContent = `Press again to restart and cut off: ${cuts.join("; ")}`;
        setTimeout(() => { if (Date.now() >= armed) { now.textContent = "Restart now"; noteLine.textContent = model.setupNote || ""; } }, 6000);
        return;
      }
      now.disabled = true;
      noteLine.textContent = "restarting…";
      refreshStack();
    };
    const later = node("button", "setup-again", "Later");
    later.type = "button";
    later.title = "Closes this card; the sync restarts them by itself";
    later.onclick = () => { model.setupNote = ""; model.setupDismissed = signature; renderSetup(); };
    row.append(now, later);
    el.setup.append(row);
    renderLight();
    return;
  }
  const buttons = node("div", "setup-buttons");
  if (add) buttons.append(add);
  // Each run is the terminal panel's own allowlist entry, started the way a launcher button starts
  // one: this page never sends a command line. Both end on restarts that print nothing for minutes,
  // so the card says the run is still going until its tab ends (pronis:terminal-done below).
  const start = (key, note) => {
    window.startTerminal(key);
    model.setupRunning = key;
    model.setupNote = note;
    renderSetup();
  };
  // Update pulls the waiting code and restarts what changed, without the installer (D.192).
  if (updates) {
    const pull = node("button", "setup-run", "Update");
    pull.type = "button";
    pull.title = "pulls the waiting code into each checkout and restarts what changed, in a terminal tab";
    pull.onclick = () => start("update", "Update is running in its tab: this card says when it has finished");
    pull.disabled = Boolean(model.setupRunning);
    buttons.append(pull);
  }
  // The installer fixes tokens, units and venvs; a config key it only prints.
  if (blocking.some((s) => s !== engine)) {
    const run = node("button", "setup-run", "Run setup");
    run.type = "button";
    run.title = `re-runs ${state.root}/machine/install/install.sh in a terminal tab`;
    run.onclick = () => start(state.launcher || "install",
      "install.sh is running in its tab: this card says when it has finished");
    run.disabled = Boolean(model.setupRunning);
    buttons.append(run);
  }
  const again = node("button", "setup-again", "check again");
  again.type = "button";
  again.title = `last checked ${state.checked || "—"}`;
  again.onclick = () => sendQuiet({ type: "setup" });
  buttons.append(again);
  el.setup.append(buttons);
  renderLight();
}

// The card's two runs, by launcher key: what the card calls each, and the button that starts it again.
const RUNS = { install: ["install.sh", "Run setup"], update: ["Update", "Update"] };

// A run's tab finishing is the moment to grade the box again — the
// owner should not have to press "check again" to learn whether it worked.
document.addEventListener("pronis:terminal-done", (e) => {
  if (!RUNS[e.detail.key]) return;
  model.setupRunning = false;
  model.setupCut = false;
  model.setupNote = "";
  model.setupRan = RUNS[e.detail.key][0];
  if (sendQuiet({ type: "setup" })) model.setupDone = "pending";
});

// install.sh finished, whoever started it (a tab, a terminal, the sync's own run): its last step stamps
// the box and the gateway says so (setup.finished_runs). A tab closed earlier no longer reads as cut short.
export function setupFinished() {
  model.setupRunning = false;
  model.setupCut = false;
  model.setupNote = "";
  model.setupRan = "install.sh";
  if (sendQuiet({ type: "setup" })) model.setupDone = "pending";
  renderSetup();
}

// A run's tab closed before it finished: its last steps (the restarts onto the new code,
// the closing summary) never ran, and the box can look set up while services still run old code.
document.addEventListener("pronis:terminal-gone", (e) => {
  const run = RUNS[e.detail.key];
  if (!run || e.detail.state === "done") return;
  model.setupRunning = false;
  model.setupNote = "";
  model.setupCut = true;
  model.setupDone = `${run[0]} was closed before it finished, so some services may still run `
    + `the old code: ${run[1]} again and leave its tab open until it ends`;
  renderSetup();
});

// -- the companions run ------------------------------------------------------
/* "Save and install" and the terminal's install offers run companions.sh on the gateway (marketplace.py),
   never in a terminal tab. Whoever starts one calls followCompanions(): it asks the gateway for the run's
   state until it ends, writes the card's note line, and tells the page's other parts through the
   "pronis:companions-run" event (the terminal's offer buttons listen for it). */
let follow = null; // {timer, seen, idle}: the poll of the run being followed

export function followCompanions() {
  if (follow) { follow.idle = 0; return; }
  follow = { timer: setInterval(() => sendQuiet({ type: "addons.run", kind: "companions" }), 1500), seen: false, idle: 0 };
  sendQuiet({ type: "addons.run", kind: "companions" });
}

/** One sentence for the run as the gateway reports it: what is installing, how far, or why it failed. */
export function companionsRunLine(run) {
  const failed = Object.entries(run.failed || {}).map(([id, why]) => `${id}: ${why}`);
  if (run.state === "failed") return `companions: failed — ${failed.join("; ") || run.error || "see the Marketplace log"}`;
  if (run.state === "done") return failed.length ? `companions: finished, but ${failed.join("; ")}` : "companions: installed";
  if (run.waiting) return "companions: waiting for the box's own update to finish";
  const cur = run.current;
  if (!cur) return "companions: starting the install in the background";
  const pct = cur.phase === "download" && cur.total ? ` ${Math.floor((100 * cur.bytes) / cur.total)}%` : "";
  return `companions: ${cur.update ? "updating" : "installing"} ${cur.id} (${cur.phase}${pct})`
    + (run.queue?.length ? `, then ${run.queue.join(", ")}` : "");
}

/** Every `addons.run` reply (app.js): while a run is followed, show it and re-grade the box when it ends. */
export function setupRunUpdate(value) {
  const run = value?.run?.companions;
  if (!follow || !run) return;
  document.dispatchEvent(new CustomEvent("pronis:companions-run", { detail: run }));
  if (run.state === "running") { follow.seen = true; follow.idle = 0; }
  const over = run.state === "done" || run.state === "failed" || (run.state === "idle" && !follow.seen && ++follow.idle > 3);
  if (run.state !== "idle") {
    model.setupNote = companionsRunLine(run);
    renderSetup();
  }
  if (!over) return;
  clearInterval(follow.timer);
  follow = null;
  model.setupRan = "companions.sh";
  if (sendQuiet({ type: "setup" })) model.setupDone = "pending";
}

// -- where the notices float -------------------------------------------------
/* On a page that shows the Activity panel, #notify-stack floats in that panel's column: just under
   its heading, at its width, as tall as its cards. Anchored under the header's right edge it was
   360px wide and covered the Stop of the terminal beside Activity. Elsewhere it keeps style.css's
   place. Only top, left and width are set here: other code hides the stack with its own style. */
const stack = document.getElementById("notify-stack");
const activity = document.querySelector('.panel[data-surface="activity"]');
function placeStack() {
  const box = activity.getBoundingClientRect();
  const shown = !activity.hidden && box.width > 0 && box.height > 0;
  stack.classList.toggle("in-activity", shown);
  if (!shown) {
    for (const key of ["top", "left", "width"]) stack.style.removeProperty(key);
    return;
  }
  const head = activity.querySelector(":scope > h2")?.getBoundingClientRect();
  stack.style.top = `${(head ? head.bottom : box.top) + 6}px`;
  stack.style.left = `${box.left + 6}px`;
  stack.style.width = `${box.width - 12}px`;
}
if (stack && activity) {
  new ResizeObserver(placeStack).observe(activity);
  // A page switch, a saved edit or a scrolled page moves the panel without resizing it.
  for (const kind of ["pronis:layout", "pronis:layout-save"]) {
    document.addEventListener(kind, () => requestAnimationFrame(placeStack));
  }
  addEventListener("resize", placeStack);
  document.querySelector("main")?.addEventListener("scroll", placeStack, { passive: true });
}

// -- moving the card out of the way ------------------------------------------
/* The owner drags the card by its head to anywhere on the screen, and it stays there across reloads
   (localStorage), pulled back on screen when the window shrinks. A double-click on the head puts it
   back in the stack. #setup listens, not the head: renderSetup rebuilds the head on every update. */
function placeSetup() {
  let place = null;
  try { place = JSON.parse(localStorage.getItem(PLACE_KEY)); } catch { localStorage.removeItem(PLACE_KEY); }
  const moved = Number.isFinite(place?.left) && Number.isFinite(place?.top) && Number.isFinite(place?.width);
  el.setup.toggleAttribute("data-moved", moved); // not a class: renderSetup resets className
  if (!moved) {
    for (const key of ["left", "top", "width"]) el.setup.style.removeProperty(key);
    return;
  }
  const width = Math.min(place.width, innerWidth - 16);
  el.setup.style.width = `${width}px`;
  el.setup.style.left = `${Math.max(8, Math.min(place.left, innerWidth - width - 8))}px`;
  el.setup.style.top = `${Math.max(8, Math.min(place.top, innerHeight - 40))}px`;
}
let grab = null;
const onHead = (e) => e.target.closest(".setup-head") && !e.target.closest("button");
el.setup.addEventListener("pointerdown", (e) => {
  if (e.button !== 0 || !onHead(e)) return;
  const box = el.setup.getBoundingClientRect();
  grab = { id: e.pointerId, x: e.clientX, y: e.clientY, left: box.left, top: box.top, width: box.width, moved: false };
});
el.setup.addEventListener("pointermove", (e) => {
  if (grab?.id !== e.pointerId) return;
  const dx = e.clientX - grab.x, dy = e.clientY - grab.y;
  // A few pixels of wobble is a click or a double-click, not a move.
  if (!grab.moved && Math.hypot(dx, dy) < 4) return;
  // Captured only once it is a drag: a capture retargets the click and dblclick to #setup.
  if (!grab.moved) el.setup.setPointerCapture(e.pointerId);
  grab.moved = true;
  el.setup.toggleAttribute("data-moved", true);
  el.setup.style.width = `${grab.width}px`;
  el.setup.style.left = `${grab.left + dx}px`;
  el.setup.style.top = `${grab.top + dy}px`;
});
const drop = (e) => {
  if (grab?.id !== e.pointerId) return;
  if (grab.moved) {
    const box = el.setup.getBoundingClientRect();
    localStorage.setItem(PLACE_KEY, JSON.stringify({ left: box.left, top: box.top, width: box.width }));
    placeSetup();
  }
  grab = null;
};
el.setup.addEventListener("pointerup", drop);
el.setup.addEventListener("pointercancel", drop);
el.setup.addEventListener("dblclick", (e) => {
  if (!onHead(e)) return;
  localStorage.removeItem(PLACE_KEY);
  placeSetup();
});
addEventListener("resize", placeSetup);
placeSetup();
