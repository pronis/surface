/* The cockpit: one AG-UI socket in, nine surfaces out — activity, ledger,
   impaired strip, approvals, senses feed, a2ui panels, an a2ui page
   (PAGE_FORMAT.md), session replay, trust (the dial and the day's budget). No build step and no dependency: the page is
   served as-is from any static root, and every shape it reads is Spec 1's.

   Query parameters, all optional:
     gw=ws://host:port   the surface gateway            (default ws://127.0.0.1:18700)
     doctor=<url>        D5's machine/doctor/last.json  (default doctor/last.json)
     catalog=<url>       the a2ui component catalog     (default a2ui-catalog.json)
     token=<secret>      the shared local token; kept in localStorage, then
                         dropped from the URL so a reload does not carry it.

   A2UI panels (CUSTOM {name:"a2ui.panel"}, Spec 1) and a2ui pages (CUSTOM
   {name:"a2ui.page"}, PAGE_FORMAT.md) both render through the same catalog-driven
   tree builder (a2uiNode, below), not through google/A2UI's own renderers (Lit,
   React, Angular, Flutter — v0.9) or Vercel's json-render: both assume a bundler
   and a UI framework, and this page has neither by design (see above). A catalog
   entry maps one component type to a DOM tag/class/prop, which is the same shape
   A2UI itself describes (a type resolved through a client-side catalog) at a
   fraction of the dependency weight — the lighter renderer that still works. */

import { createAvatarBridge, createReplayGuard } from "./avatar/state.js";
import { createMicrophone } from "./avatar/mic.js";
import { openReader, readerBack, readerMessage, renderDocPage, renderEditor, renderEvents,
  renderLibrary, renderMarkdown, renderTurns } from "./reader.js";
import { initTalk, talkList } from "./talk.js";
import { initResearch, researchList, researchRead, researchStarted, researchDone, researchError } from "./research.js";
import { initCoder, codingList, codingStarted, codingDone, codingError } from "./coder.js";
import { feedModels, mount as mountModelSelect } from "./model-select.js";
import { initJobs, jobsRead, jobsSaved } from "./jobs.js";
import { initInbox, inboxChanged, inboxOpened, inboxRead } from "./inbox.js";
import { calendarsListed } from "./calendars.js";
import { initProspects, prospectsFrame, prospectsOpen } from "./prospects.js";
import { initChat } from "./chat.js";
import { gateRead, initGate } from "./gate.js";
import { initProposals, proposalsRead } from "./proposals.js";
import { briefAsk, briefRead, dayRead, initMorning, journalSaved, mailConnected, mailRanked, memoryRead, morningRead, prospectsRead, setSpeaking, workRead } from "./morning.js";

const qs = new URLSearchParams(location.search);
const GATEWAY = qs.get("gw") || "ws://127.0.0.1:18700";
const DOCTOR = qs.get("doctor") || "doctor/last.json";
const CATALOG = qs.get("catalog") || "a2ui-catalog.json";
const PREVIEW = 140;
// A closed activity row holds this much of its text (one line shows of it);
// clicking the row shows the rest, wrapped.
const ROW_CAP = 300;
const MAX_ROWS = 300;
const MAX_SENSES = 50;
const MAX_RUNS = 200;
const MAX_CHAT = 40; // messages a turn carries as context; the gateway's snapshot is the whole transcript
const MAX_PANELS = 20;
const OK_STATUS = ["ok", "pass", "up", "green", "healthy", "wired"];

const $ = (id) => document.getElementById(id);
const el = { strip: $("strip"), setup: $("setup"), stream: $("stream"), streamCount: $("stream-count"),
  approvals: $("approvals"), approvalsCount: $("approvals-count"), ledger: $("ledger-body"),
  approvalNotices: $("approval-notices"),
  tokens: $("total-tokens"), cost: $("total-cost"), link: $("link"),
  avatarMode: $("avatar-mode"), senses: $("senses-body"), sensesCount: $("senses-count"),
  panels: $("panels"), panelsCount: $("panels-count"),
  replaySession: $("replay-session"), replayLoad: $("replay-load"),
  replayScrubber: $("replay-scrubber"), replayPosition: $("replay-position"),
  replayEvent: $("replay-event"),
  history: $("history"), historyCount: $("history-count"), historyOrder: $("history-order"),
  transcript: $("transcript"), composeForm: $("compose-form"), composeInput: $("compose-input"),
  composeMic: $("compose-mic"), composeMode: $("compose-mode"), headMic: $("head-mic"), headEdit: $("head-edit"),
  headTheme: $("head-theme"), modelSelect: $("model-select"), gpuDot: $("gpu-dot"),
  headDnd: $("head-dnd"), headPower: $("head-power"), headPowerLabel: $("head-power-label"),
  dockDoing: $("dock-doing"), dockSay: $("dock-say"),
  page: $("page"),
  trustDial: $("trust-dial"), trustBar: $("trust-bar"), trustFill: $("trust-fill"),
  trustSoft: $("trust-soft"), trustTokens: $("trust-tokens"), trustMode: $("trust-mode"),
  trustCloud: $("trust-cloud"), trustRuns: $("trust-runs"),
  trustAgents: $("trust-agents"), trustDay: $("trust-day"),
  trustSpend: $("trust-spend"), trustCaps: $("trust-caps"),
  trustCapsNote: $("trust-caps-note"), trustSubscription: $("trust-subscription"),
  trustSubLimit: $("trust-sub-limit") };

// The face itself reacts to raw AG-UI events (thinking on RUN_STARTED, working
// while a tool call is open, ...); the mode badge below it mirrors the
// server-computed state.avatar.mode, so the two agree even if a client
// connects mid-run and only gets the mode via STATE_SNAPSHOT.
const avatar = createAvatarBridge();

const model = {
  state: { avatar: { mode: "idle" }, impaired: {}, activity: {} },
  runs: new Map(),       // runId -> ledger row
  approvals: new Map(),  // approvalId -> request payload
  answering: new Set(),  // approvalIds answered here and not yet resolved: their buttons stay dead
  senses: [],            // Spec 2's ingest contract, triaged, most recent first
  panels: [],            // a2ui.panel values, most recent first
  page: null,            // a2ui.page value, the one authored dashboard page (PAGE_FORMAT.md)
  catalog: {},           // the a2ui component catalog, once loaded
  doctor: null,
  setup: null,        // machine/install/setup_state.py's verdict, relayed by the gateway
  setupTicked: new Set(), // engine-config keys ticked on the setup card, not yet sent
  setupCompanions: new Set(), // companion app ids ticked on the card, not yet sent
  setupNote: "",      // the last add's outcome, shown on the card
  // A finished install run or add, said on the card even when nothing is short
  // any more — the card otherwise hides itself at the very moment it worked.
  // "pending" while the re-check the install tab's end triggered is in flight.
  setupDone: null,
  dialNote: "",       // a dial click the box refused or only half made
  // The three facts the title's dot is: what the socket is, what is impaired,
  // which installer steps are short. Derived, kept here so renderLight() reads
  // them without re-deriving what the two renderers above already have.
  impaired: [],
  setupShort: [],
  // The signature of the short steps last dismissed from the card, or null.
  // In memory only, never persisted: a reload (or the always-on window
  // swapping back from the orb) starts undismissed, which is what keeps a
  // real unfinished install from going quiet forever rather than just for
  // the rest of this page's life.
  setupDismissed: null,
  link: "connecting",
  history: [],           // past coding-agent sessions, listed by transcripts.py
  historyLimit: 50,      // the gateway lists 50 or, after a click on the count, 100
  historyOrder: "used",  // or "started": the button beside the count flips it
  replaySessions: [],    // R8: past sessions the gateway's log can replay
  replayEvents: [],      // the loaded session's full logged sequence
  chatMessages: [],      // {role, content} sent back on the next turn, for context
  models: null,          // what may answer: local GGUFs, cloud routes, and the pick
};

// Diagnostics/test hook, same spirit as the avatar's window.__avatar: read-only
// access to client state from outside, for the gate's browser to assert on.
window.__cockpit = model;

// -- helpers ----------------------------------------------------------------

function readToken() {
  const given = qs.get("token");
  if (given) {
    window.haiStore.set("hai.token", given);
    qs.delete("token");
    const rest = qs.toString();
    history.replaceState(null, "", location.pathname + (rest ? "?" + rest : ""));
  }
  // The window hands its token as `window.haiToken`, never in the URL (hai_window.token_script).
  return window.haiToken || window.haiStore.get("hai.token") || "";
}

const text = (v) => (typeof v === "string" ? v : v === undefined ? "" : JSON.stringify(v));
const clip = (v, cap = PREVIEW) => { const s = text(v); return s.length > cap ? s.slice(0, cap) + "…" : s; };
const clock = (ts) => new Date((ts || Date.now() / 1000) * 1000)
  .toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });

function node(tag, cls, txt) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (txt !== undefined) n.textContent = txt;
  return n;
}

/** JSON Patch (RFC 6902) add/replace/remove — the subset STATE_DELTA carries. */
function applyPatch(target, patch) {
  for (const op of patch || []) {
    const parts = String(op.path || "").split("/").slice(1)
      .map((p) => p.replace(/~1/g, "/").replace(/~0/g, "~"));
    if (!parts.length) continue;
    let cursor = target;
    for (const part of parts.slice(0, -1)) {
      if (typeof cursor[part] !== "object" || cursor[part] === null) cursor[part] = {};
      cursor = cursor[part];
    }
    const key = parts[parts.length - 1];
    if (op.op === "remove") delete cursor[key];
    else cursor[key] = op.value;
  }
}

function tokensOf(result) {
  const t = result.tokens ?? result.usage;
  if (typeof t === "number") return t;
  if (t && typeof t === "object") {
    const summed = (t.prompt_tokens || 0) + (t.completion_tokens || 0);
    return t.total_tokens ?? t.total ?? (summed || null);
  }
  return null;
}

// -- the impaired strip (R12) -----------------------------------------------

/** Doctor parts, read tolerantly: a bare false, or {wired,ok,status,detail}. */
function doctorChips(report) {
  const parts = report?.parts || report?.checks || report?.components || report || {};
  const chips = [];
  for (const [name, value] of Object.entries(parts)) {
    if (value === false) { chips.push({ part: name, detail: "wired:false", source: "doctor" }); continue; }
    if (!value || typeof value !== "object") continue;
    const wired = value.wired !== false;
    const status = value.status === undefined ? null : String(value.status).toLowerCase();
    const ok = value.ok !== false && (status === null || OK_STATUS.includes(status));
    if (wired && ok) continue;
    chips.push({
      part: name,
      detail: value.detail || value.error || status || (wired ? "impaired" : "wired:false"),
      source: "doctor",
    });
  }
  return chips;
}

function renderStrip() {
  const chips = Object.entries(model.state.impaired || {})
    .map(([part, detail]) => ({ part, detail: text(detail), source: "bus" }))
    .concat(doctorChips(model.doctor));
  if (model.link !== "live") {
    chips.unshift({ part: "surface gateway", detail: model.link, source: "link" });
  }
  model.impaired = chips;
  el.strip.className = "strip " + (chips.length ? "bad" : "ok");
  el.strip.replaceChildren();
  // A healthy box draws nothing here. "Every part wired" as a green pill is the
  // light beside the title saying the same thing a second time, in more words
  // and more pixels — the strip is for the exception, the dot is for the state.
  if (chips.length) {
    el.strip.append(node("span", "chip-label", "impaired"));
    for (const c of chips) {
      const chip = node("span", "chip bad");
      chip.dataset.part = c.part;
      chip.dataset.source = c.source;
      chip.append(node("b", null, c.part), node("i", null, clip(c.detail)));
      el.strip.append(chip);
    }
  }
  renderLight();
}

// -- the health light -------------------------------------------------------
/* One dot, three questions: is the socket up, is every part wired, was this box
   ever installed. It is green only when all three answer yes, amber while
   something is merely unfinished, red when something is down — and its tooltip
   spells all three out in words. Nothing else on the page says "healthy": the
   strip and the setup banner draw only what is wrong, so a good box has a
   header with a title in it and nothing more. The avatar window's own dot
   (avatar/link.js) is fed the same three facts, so the small window answers
   the question without opening this one. */
function renderLight() {
  const short = model.setupShort;
  const down = model.link !== "live" || model.impaired.length;
  el.link.dataset.health = down ? "bad" : short.length ? "warn" : "ok";
  el.link.title = [
    model.link === "live" ? "link live"
      : `link ${model.link}${model.linkWhy ? ` (${model.linkWhy})` : ""}`,
    model.impaired.length
      ? `impaired: ${model.impaired.map((c) => c.part).join(", ")}`
      : "every part wired",
    // No setup line at all until the gateway has answered: an absent claim
    // beats a wrong one, and the dot stays keyed off the two facts it has.
    !model.setup || model.setup.error ? null
      : short.length ? `setup short: ${short.map((s) => s.label).join(", ")}`
        : "install.sh has finished here",
    "click: what HAI OS is",
  ].filter(Boolean).join(" · ");
}

// -- the setup notice --------------------------------------------------------
/* The strip above says what is impaired right now; this says whether the box
   was ever finished being installed — a condition, not an event, so it draws
   as a standing card in #notify-stack rather than a line in the strip. hai-os
   grades it off disk (machine/install/setup_state.py) and the gateway relays
   it, so a box with nothing running still gets a straight answer — and the
   button re-runs the installer in the terminal panel, where step 4's key
   prompt and step 6's doctor board are readable while they happen. */

/** What the card is showing right now, so a dismiss can be told apart from a
    genuine change: the label and blocking-ness of every short step, in
    order. Two states with the same short steps are the same notice. */
function setupSignature(short) {
  return short.map((s) => `${s.label}:${s.blocking}`).join("|");
}

function renderSetup() {
  const state = model.setup;
  // B11: a yes to "Do you already have a Matrix account?" shows the second account in Messages.
  const messagesStep = state?.steps?.find((s) => s.id === "messages");
  if (messagesStep) window.haiChat?.setOther(messagesStep.other === true);
  el.setup.replaceChildren();
  // Nothing asked yet, or a gateway that cannot reach the check: no claim is
  // better than a wrong one, and the strip already says the gateway is down.
  const short = !state || state.error ? [] : (state.steps || []).filter((s) => !s.ok);
  model.setupShort = short;
  const signature = setupSignature(short);
  // The *Messages* answer just stored (setup.messages). Own is installed by
  // install.sh, which reads the stored answer: start it the way "Run setup"
  // does. Deleted once acted on, so a repaint never starts a second tab.
  if (state?.chosen) {
    model.setupNote = state.chosen === "own" ? "messages: own server — setting it up in a terminal tab"
      : `messages: ${state.chosen}`;
    if (state.chosen === "own") window.startTerminal(state.launcher || "install");
    delete state.chosen;
  }
  // The companion apps just stored (setup.companions): an app that is missing
  // or needs a sudo command is installed in a terminal tab. Said once, like the above.
  if (state?.companions_chosen) {
    const rows = (state.steps || []).find((s) => s.id === "companions")?.options || [];
    const open = rows.some((o) => state.companions_chosen.includes(o.id) && (!o.installed || o.needs_sudo));
    model.setupNote = open ? "companions: installing in a terminal tab"
      : `companions: ${state.companions_chosen.join(", ") || "none"}`;
    if (open) window.startTerminal("companions");
    delete state.companions_chosen;
  }
  // An error answer has no steps at all, which must not read as "all fine".
  if (model.setupDone === "pending" && state && !state.error) {
    model.setupDone = short.length ? "install.sh finished — the steps above are still short"
      : "install.sh finished — every step checks out";
  } else if (state?.applied && !short.length) {
    model.setupDone = `added ${state.applied.applied.join(", ")} · gateway ${state.applied.gateway} — every step checks out`;
    delete state.applied; // said once: a dismiss must not bring it back
  }
  const done = model.setupDone === "pending" ? null : model.setupDone;
  if (!short.length && done) {
    // Nothing left to fix: the card says so once, and goes when dismissed.
    el.setup.hidden = false;
    el.setup.className = "setup ok";
    const head = node("div", "setup-head");
    head.append(node("span", "chip-label", "setup"));
    const close = node("button", "setup-dismiss", "×");
    close.type = "button";
    close.onclick = () => { model.setupDone = null; renderSetup(); };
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
  el.setup.hidden = !short.length || signature === model.setupDismissed;
  if (el.setup.hidden) { renderLight(); return; }
  const blocking = short.filter((s) => s.blocking);
  el.setup.className = "setup " + (blocking.length ? "bad" : "warn");
  const head = node("div", "setup-head");
  head.append(node("span", "chip-label", "setup"));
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
    else if (step.missing?.length) chip.title = `missing: ${step.missing.join(", ")}`;
    chips.append(chip);
  }
  el.setup.append(chips);
  // An existing engine config is never edited by the installer, so its row
  // offers each absent key as a tick instead: ticking one is the owner's
  // consent to that key, and hai-os's engine_config.py adds exactly those,
  // keeps a backup and restarts hai-gateway (setup.apply, cockpit only).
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
    add.title = "adds the ticked keys (the old file is kept beside it), then restarts hai-gateway";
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
    box.append(node("p", "setup-note", "Messages — chat with other HAI OS boxes:"));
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
  // account in Messages (a second Cinny that never gets the HAI sign-in).
  const other = short.find((s) => s.id === "messages" && s.missing?.includes("an answer"));
  if (other) {
    const box = node("div", "setup-options setup-matrix-other");
    box.append(node("p", "setup-note", "Do you already have a Matrix account?"));
    const row = node("div", "setup-buttons");
    for (const [choice, label] of [["yes", "Yes"], ["no", "No"]]) {
      const pick = node("button", "setup-pick", label);
      pick.type = "button";
      pick.dataset.other = choice;
      pick.title = choice === "yes" ? "Messages gets a switcher to sign in to it" : "Messages shows the HAI account only";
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
    const picked = model.setupCompanions;
    if (!model.setupCompanionsSeeded) {
      for (const id of companions.chosen || []) picked.add(id);
      model.setupCompanionsSeeded = true;
    }
    const box = node("div", "setup-options setup-companions");
    box.append(node("p", "setup-note", "Companion apps — tick what to install:"));
    let save = null;
    for (const option of companions.options.filter((o) => !o.installed)) {
      const row = node("label", "setup-option");
      const tick = document.createElement("input");
      tick.type = "checkbox";
      tick.dataset.companion = option.id;
      tick.checked = picked.has(option.id);
      tick.onchange = () => {
        if (tick.checked) picked.add(option.id); else picked.delete(option.id);
      };
      const bits = [option.version,
        option.needs_sudo ? "prints a sudo command" : null].filter(Boolean);
      row.append(tick, node("b", null, option.label), node("i", null, `${bits.join(" · ")} — ${option.why}`));
      box.append(row);
    }
    el.setup.append(box);
    save = node("button", "setup-save", "Save and install");
    save.type = "button";
    save.onclick = () => {
      if (sendQuiet({ type: "setup.companions", ids: [...picked] })) {
        save.disabled = true;
        model.setupNote = "saving…";
        noteLine.textContent = model.setupNote;
      }
    };
    el.setup.append(save);
  }
  const noteLine = node("p", "setup-note", model.setupNote || "");
  el.setup.append(noteLine);
  const buttons = node("div", "setup-buttons");
  if (add) buttons.append(add);
  // The installer fixes tokens, units and venvs; a config key it only prints.
  if (blocking.some((s) => s !== engine)) {
    const run = node("button", "setup-run", "Run setup");
    run.type = "button";
    run.title = `re-runs ${state.root}/machine/install/install.sh in a terminal tab`;
    // The terminal panel's own allowlist entry, started the way a launcher
    // button starts one: this page never sends a command line.
    run.onclick = () => window.startTerminal(state.launcher || "install");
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

// The installer's tab finishing is the moment to grade the box again — the
// owner should not have to press "check again" to learn whether it worked.
document.addEventListener("hai:terminal-done", (e) => {
  if (e.detail.key !== "install" && e.detail.key !== "companions") return;
  if (sendQuiet({ type: "setup" })) model.setupDone = "pending";
});

async function loadDoctor() {
  // "When present": D5 writes machine/doctor/last.json, and nothing breaks without it.
  try {
    const res = await fetch(DOCTOR, { cache: "no-store" });
    if (!res.ok) return;
    model.doctor = await res.json();
  } catch { return; }
  renderStrip();
}

async function loadCatalog() {
  // "When present": an empty catalog just means every component renders as
  // the a2ui-unknown fallback below, never a thrown error.
  try {
    const res = await fetch(CATALOG, { cache: "no-store" });
    if (!res.ok) return;
    model.catalog = await res.json();
  } catch { return; }
  renderPanels();
  // An a2ui.page CUSTOM frame can arrive over the socket before this fetch
  // resolves and render against an empty catalog; re-render now it's in.
  renderPage();
}

// -- the activity stream ----------------------------------------------------

const rows = new Map(); // toolCallId / messageId -> <li>, for rows that grow in place

/* "priority" lists by the notice's own importance (translate.importance, 0-3),
   newest first within a level; a row the owner has to act on ranks with a
   direct message, every other row with an ordinary notice. "unread" lists the
   rows not yet seen first (.seen), then every other row newest first; only a
   notice or a row from a cockpit terminal can be seen, the engine's own runs
   and tool calls are a log. */
const STREAM_SORT = "hai.activity-sort";
const ACT_ON = new Set(["approval", "error", "security"]);
let streamSort = "time";
const SORTS = ["time", "priority", "unread"];
try { const kept = localStorage.getItem(STREAM_SORT); if (SORTS.includes(kept)) streamSort = kept; } catch { /* private mode */ }
let rowSeq = 0;
const unread = (r) => (r.classList.contains("kind-notice") || r._terminal) && !r.classList.contains("seen");
function ahead(a, b) {
  if (streamSort === "priority" && a._rank !== b._rank) return a._rank > b._rank;
  if (streamSort === "unread" && unread(a) !== unread(b)) return unread(a);
  return a._seq > b._seq;
}

/* A row's kind is a mark, not a word: the word on every notice said nothing.
   Its colour is the kind's, and a notice's is its importance (style.css);
   the word stays on hover and for a screen reader. */
const MARK = { notice: "●", approval: "◆", error: "✕", security: "▲", run: "▸", step: "›",
  tool: "◇", say: "❝", sense: "◉", panel: "▣", page: "▤" };
const IMPORTANCE = ["low", "ordinary", "to a group you are in", "for you"];
/* A notice's mark says what sent it: a messenger (translate.is_message), a
   cockpit terminal, or anything else. Drawn in currentColor, so the importance
   colour still holds. */
const svg = (d) => `<svg viewBox="0 0 16 16" width="1em" height="1em" fill="none" stroke="currentColor"`
  + ` stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="${d}"/></svg>`;
const NOTICE_ICON = {
  message: ["message", svg("M2.5 3.5h11v7.5H7l-3 2.5V11H2.5z")],
  terminal: ["terminal notice", svg("M2 3h12v10H2z M4.5 6l2 2-2 2 M8 10.5h3.5")],
  notice: ["notification", svg("M8 2.5a3.5 3.5 0 0 0-3.5 3.5v3L3 11h10l-1.5-2V6A3.5 3.5 0 0 0 8 2.5z M6.5 13a1.5 1.5 0 0 0 3 0")],
};

/* The filter beside the sort: every row, the messages alone, every notice, or
   the agents' rows (the engine's runs, steps, tool calls and replies, approvals,
   and a notice from a cockpit terminal). style.css hides the rest by
   #stream[data-filter]; the count follows. Each page's Activity keeps its own
   filter, by page id; the old app-wide choice is the default of a page never set. */
const STREAM_FILTER = "hai.activity-filter";
const FILTERS = { all: ".row", messages: '.row[data-notice="message"]', notices: ".row.kind-notice",
  agents: '.row:is(.kind-run, .kind-step, .kind-tool, .kind-say, .kind-approval), .row[data-notice="terminal"]' };
// The pill shows only the filter's icon; its word is the hover and the spoken name.
const FILTER_ICON = { all: svg("M3 4.5h10 M3 8h10 M3 11.5h10"),
  messages: NOTICE_ICON.message[1], notices: NOTICE_ICON.notice[1],
  agents: svg("M5 5h6v6H5z M7 2.5V5 M9 2.5V5 M7 11v2.5 M9 11v2.5 M2.5 7H5 M2.5 9H5 M11 7h2.5 M11 9h2.5") };
let streamFilter = "all";
let streamPage = "";
function keptFilter() {
  let kept = null;
  try {
    kept = localStorage.getItem(`${STREAM_FILTER}.${streamPage}`) ?? localStorage.getItem(STREAM_FILTER);
  } catch { /* private mode */ }
  streamFilter = kept in FILTERS ? kept : "all";
}
keptFilter();
const countStream = () => { el.streamCount.textContent = el.stream.querySelectorAll(FILTERS[streamFilter]).length; };
function filterStream() {
  const btn = $("stream-filter");
  btn.innerHTML = FILTER_ICON[streamFilter];
  btn.title = `Showing ${streamFilter === "all" ? "every row" : streamFilter}; click for all, messages, notices, agents`;
  btn.setAttribute("aria-label", `Filter: ${streamFilter}`);
  el.stream.dataset.filter = streamFilter;
  btn.setAttribute("aria-pressed", String(streamFilter !== "all"));
  countStream();
}
/* Every notice not yet seen is read at once: one frame with their keys, which
   the gateway replays like a click on each line, and no app is clicked. */
$("stream-read").innerHTML = svg("M3 8.5l3 3 7-7");
$("stream-read").addEventListener("click", () => {
  const keys = [];
  for (const li of el.stream.querySelectorAll(".kind-notice:not(.seen)")) {
    li.classList.add("seen");
    keys.push(...(li._keys || [li._key]).filter(Boolean));
  }
  showTopNotice();
  if (keys.length && socket?.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({ type: "notification.open", keys }));
  }
});
$("stream-filter").addEventListener("click", () => {
  const names = Object.keys(FILTERS);
  streamFilter = names[(names.indexOf(streamFilter) + 1) % names.length];
  try { localStorage.setItem(`${STREAM_FILTER}.${streamPage}`, streamFilter); } catch { /* private mode: this session only */ }
  filterStream();
});
document.addEventListener("hai:layout", (e) => {
  if (!e.detail.current) return;
  streamPage = e.detail.current.id;
  keptFilter();
  filterStream();
});
filterStream();

function pushRow(kind, label, preview, ts, key, rank) {
  const li = node("li", "row kind-" + kind);
  li._rank = rank ?? (ACT_ON.has(kind) ? 3 : 1);
  li.dataset.kind = kind;
  li.dataset.rank = li._rank;
  const mark = node("span", "tag", MARK[kind] || "•");
  mark.title = kind === "notice" ? `notice, ${IMPORTANCE[li._rank] || li._rank}` : kind;
  mark.setAttribute("aria-label", mark.title);
  li.append(node("time", null, clock(ts)), mark, node("span", "label", label));
  const code = node("code", "preview");
  li.append(code);
  li._preview = code;
  li._seq = ++rowSeq;
  setPreview(li, preview);
  el.stream.insertBefore(li, [...el.stream.children].find((r) => ahead(li, r)) || null);
  // ponytail: under "priority" the trim drops the lowest-ranked rows, not the oldest.
  while (el.stream.children.length > MAX_ROWS) el.stream.lastElementChild.remove();
  if (key) rows.set(key, li);
  countStream();
  return li;
}

/* A row from a cockpit terminal (a notice, an approval) is seen once that terminal is on screen,
   on the page shown and the window in view; its row fades (style.css .seen).
   The newest one seen per terminal is kept: a reload of the page (a window
   restart) replays the feed, and the replay would bring those rows back lit
   until each tab was shown again. A closed window hides the page, which
   `visibilityState` reports, so nothing is seen while it is closed. */
const TERMINAL_SEEN = "hai.activity.terminal-seen";
const terminalSeenAt = () => { try { return JSON.parse(localStorage.getItem(TERMINAL_SEEN)) || {}; } catch { return {}; } };
function terminalSeen() {
  const screen = document.getElementById("terminal-screen");
  const name = screen?.dataset.tab;
  if (!name || document.visibilityState !== "visible" || !screen.checkVisibility?.()) return;
  let newest = 0;
  for (const li of el.stream.querySelectorAll(".row:not(.seen)")) {
    if (li._terminal === name) {
      li.classList.add("seen");
      newest = Math.max(newest, li._key || 0);
    }
  }
  showTopNotice();
  const map = terminalSeenAt();
  if (newest > (map[name] || 0)) {
    map[name] = newest;
    try { localStorage.setItem(TERMINAL_SEEN, JSON.stringify(map)); } catch { /* private mode: this load only */ }
  }
}
for (const type of ["hai:terminal-shown", "hai:layout", "visibilitychange"]) {
  document.addEventListener(type, terminalSeen);
}
/** Ties a row to the terminal it came from; already seen if that terminal was shown since. */
function fromTerminal(row, terminal, ts) {
  if (!terminal) return row;
  Object.assign(row, { _terminal: terminal, _key: ts });
  if (ts <= (terminalSeenAt()[terminal] || 0)) row.classList.add("seen");
  terminalSeen();
  if (streamSort === "unread") sortStream(); // placed before it could count as unread
  return row;
}
/* An approval's terminal by its id: resolving one deletes it from the
   model, and its resolved row still came from that terminal. */
const approvalTerminal = new Map();
let lastNotice = null; // the newest notice row, which the next one from the same sender joins

/** The row keeps the whole text; the line shows it capped, an open row in full. */
function setPreview(li, v) {
  li._full = text(v);
  li._preview.textContent = li.classList.contains("open") ? li._full : clip(li._full, ROW_CAP);
}

// A click opens the row onto its whole text and closes it again. A click that
// ends a text selection is a copy, not a toggle; a double-click is what leads
// somewhere (below), and its second click toggles nothing.
el.stream.addEventListener("click", (e) => {
  const li = e.target.closest(".row");
  if (!li || e.detail > 1 || String(getSelection())) return;
  // A notice clicked is read. Through the gateway (key only, so the sending app is
  // not clicked too): a reload of the page replays the feed, and the replay
  // of notification.seen is what keeps the row dim.
  if (li.classList.contains("kind-notice") && !li.classList.contains("seen")) {
    li.classList.add("seen");
    showTopNotice();
    if (li._keys?.length > 1 && socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: "notification.open", keys: li._keys }));
    } else if (li._key && socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: "notification.open", key: li._key }));
    }
  }
  // One row open at a time: opening this one closes the last.
  for (const other of el.stream.querySelectorAll(".row.open")) {
    if (other !== li) { other.classList.remove("open"); setPreview(other, other._full); }
  }
  li.classList.toggle("open");
  setPreview(li, li._full);
});

/* The panel a row of each kind leads to when nothing more exact is known: a
   reply is in the chat, a panel or page where it was drawn, an approval in its
   list, a run in the ledger. A notice names its own (gateway `_announce`). */
const KIND_OPENS = { say: "talk", panel: "panels", page: "page", approval: "approvals", run: "ledger" };

// A double-click opens where the row came from, as a click on its popup card does.
el.stream.addEventListener("dblclick", (e) => {
  const li = e.target.closest(".row");
  if (!li) return;
  getSelection().removeAllRanges(); // the word a double-click selects is not a copy
  const opens = li._open || (KIND_OPENS[li.dataset.kind] && { surface: KIND_OPENS[li.dataset.kind] });
  if (li._terminal) window.openTerminal?.(li._terminal);
  else if (li._cinny) window.openMessages?.(li._cinny);
  else if (li._action && li._nid && socket?.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({ type: "notification.open", key: li._key, id: li._nid }));
  } else if (opens) {
    document.dispatchEvent(new CustomEvent("hai:jump", { detail: { surface: opens.surface } }));
    if (opens.slug) sendQuiet({ type: "research.read", slug: opens.slug });
    // The reply itself, not the end of the chat: it may be several turns back.
    if (li.dataset.kind === "say") msgNodes.get(li._msg)?.scrollIntoView({ block: "nearest" });
  }
});

function sortStream() {
  const btn = $("stream-sort");
  btn.textContent = streamSort === "time" ? "newest" : streamSort;
  btn.setAttribute("aria-pressed", String(streamSort !== "time"));
  el.stream.append(...[...el.stream.children].sort((a, b) => (ahead(a, b) ? -1 : 1)));
}
// A row turning seen while sorted by unread drops below the ones still unread.
new MutationObserver(() => { if (streamSort === "unread") sortStream(); })
  .observe(el.stream, { subtree: true, attributeFilter: ["class"] });
$("stream-sort").addEventListener("click", () => {
  streamSort = SORTS[(SORTS.indexOf(streamSort) + 1) % SORTS.length];
  try { localStorage.setItem(STREAM_SORT, streamSort); } catch { /* private mode: this session only */ }
  sortStream();
});
sortStream();

function amend(key, extra, cls) {
  const li = rows.get(key);
  if (!li) return null;
  if (extra !== undefined) setPreview(li, extra);
  if (cls) li.classList.add(cls);
  return li;
}

// -- the run ledger ---------------------------------------------------------

function ledgerRow(runId) {
  let row = model.runs.get(runId);
  if (!row) {
    row = { runId, agent: "", status: "running" };
    model.runs.set(runId, row);
    // Oldest first: a long-lived page would otherwise keep, and redraw, every run it ever saw.
    if (model.runs.size > MAX_RUNS) model.runs.delete(model.runs.keys().next().value);
  }
  return row;
}

// A click opens a folded cell onto its whole text and closes it again; one that
// ends a text selection is a copy, not a toggle.
el.ledger.addEventListener("click", (e) => {
  const td = e.target.closest("td.fold");
  if (td && !String(getSelection())) td.classList.toggle("open");
});

/* A reconnect replays one ACTIVITY_* per run, each asking for a redraw of the whole table: the
   asks are folded into one draw a moment later instead of one table build per row. */
let ledgerTimer = 0;
function renderLedger() {
  if (!ledgerTimer) ledgerTimer = setTimeout(() => { ledgerTimer = 0; drawLedger(); }, 50);
}

function drawLedger() {
  // A cell the owner opened stays open across the rebuild.
  const opened = new Set([...el.ledger.querySelectorAll("td.fold.open")]
    .map((td) => td.parentNode.dataset.run + ":" + td.cellIndex));
  el.ledger.replaceChildren();
  let tokens = 0;
  let cost = 0;
  let costed = false;
  for (const row of [...model.runs.values()].reverse()) {
    const tr = node("tr", "run-" + row.status);
    tr.dataset.run = row.runId;
    const cells = [
      row.runId.replace(/^(run|chatcmpl)-/, ""),
      row.agent || "—",
      row.status,
      row.duration === undefined ? "—" : Number(row.duration).toFixed(1) + "s",
      row.tokens == null ? "—" : Number(row.tokens).toLocaleString(),
      row.cost == null ? "—" : "$" + Number(row.cost).toFixed(4),
    ];
    // run and agent carry free text (a research question): folded to one line, opened by a click.
    cells.forEach((c, i) => {
      const td = node("td", i < 2 ? "fold" : null, c);
      if (opened.has(row.runId + ":" + i)) td.classList.add("open");
      tr.append(td);
    });
    el.ledger.append(tr);
    if (row.tokens != null) tokens += Number(row.tokens);
    if (row.cost != null) { cost += Number(row.cost); costed = true; }
  }
  el.tokens.textContent = tokens.toLocaleString();
  el.cost.textContent = costed ? "$" + cost.toFixed(4) : "—";
}

// -- trust (state.budget: the dial, today's spend against its cap, the cloud ledger)

const usd = (v) => (v == null ? "—" : "$" + Number(v).toFixed(2));

/** Send only on a live socket — a queued write would land on a box whose
    dream.toml may have moved on under it. */
function sendGate(message) {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify(message));
}

// One click, one write: the socket answers `dial.saved`, and the gateway
// republishes the budget right behind it — the click does not paint a guess
// ahead of what the box actually did.
for (const s of el.trustDial.children) {
  s.onclick = () => sendGate({ type: "dial", dial: s.dataset.dial });
}

// The three boxes are the lit level's own money. An edit names the field and
// the level is read on the gateway's side — the page never says which level it
// meant, so a dial that moved between the click and the blur cannot be written
// with the previous level's number. An emptied box clears the override.
const CAP_INPUTS = [...el.trustCaps.querySelectorAll("input[data-cap]")];
for (const input of CAP_INPUTS) {
  input.onchange = () => {
    const raw = input.value.trim();
    sendGate({ type: "cap", field: input.dataset.cap, usd: raw === "" ? null : Number(raw) });
  };
}

// The subscription's own limit (subscription.py): a percent of a usage window, off when empty.
el.trustSubLimit.onchange = () => {
  const raw = el.trustSubLimit.value.trim();
  sendGate({ type: "subscription.limit", percent: raw === "" ? null : Number(raw) });
};

function renderCaps(b) {
  const caps = b.caps || null;
  const own = new Set(b.caps_set_here || []);
  for (const input of CAP_INPUTS) {
    const cap = caps ? caps[input.dataset.cap] : null;
    input.disabled = !caps;
    // Never overwrite the box he is typing in: the poll lands every 30s.
    if (document.activeElement !== input) input.value = cap == null ? "" : cap;
    input.classList.toggle("set", own.has(input.dataset.cap));
  }
  el.trustCapsNote.textContent = !caps
    ? "no caps for this dial"
    : own.size
      ? `${[...own].length} of 3 set by you · empty a box for the preset`
      : "the level's presets";
}

function renderTrust() {
  const b = model.state.budget;
  for (const s of el.trustDial.children) s.classList.toggle("lit", !!b && s.dataset.dial === b.dial);
  if (!b) return;
  renderCaps(b);
  // The bar is the money cap — the dial's daily_usd, which every dial has.
  // The token line below it is the other stop, and Experimental has none.
  const spentUsd = Number(b.spent_usd) || 0;
  const capUsd = Number(b.daily_usd) || 0;
  const pct = capUsd ? Math.min(100, (spentUsd / capUsd) * 100) : 0;
  el.trustFill.style.width = pct.toFixed(1) + "%";
  el.trustFill.dataset.pct = pct.toFixed(1);
  // The soft line marks a fraction of the cap, so it means nothing on a dial
  // this build cannot identify: mark the bar only when there is a cap to mark.
  el.trustSoft.hidden = !capUsd;
  el.trustSoft.style.left = (Number(b.soft_ratio) * 100 || 0) + "%";
  const usdMode = b.usd_mode;
  el.trustBar.className = "bar" + (usdMode === "blocked" ? " bad" : usdMode === "terse" ? " warn" : "");
  // The headline is the day's money: the fenced spend plus the part of the
  // lane's runs no ledger row holds (`sources.budget_frame`). The cloud line
  // below still shows the fenced half on its own, and the agents line stays
  // out of this figure — the owner's own sessions are not work this box
  // decided to do.
  // Terse on purpose: this line shares a row with the mode word, and the day
  // it counts is named in the heading, so "today" is repetition the side
  // column has no width for.
  el.trustSpend.textContent = capUsd
    ? `${usd(spentUsd)}/${usd(capUsd)}`
    : `${usd(spentUsd)} today, no cap for this dial`;
  el.trustSpend.title = "Today's total: the cloud line plus the coder-runs line below it.";
  el.trustMode.textContent = model.dialNote ? "dial: " + model.dialNote : usdMode || "";
  const tokens = Number(b.tokens_spent) || 0;
  const capTokens = Number(b.daily_tokens) || 0;
  // Three token lines, not two: a dial with an allowance, Experimental with
  // none by design, and a dial this build does not recognise.
  el.trustTokens.textContent = capTokens
    ? `${tokens.toLocaleString()} / ${capTokens.toLocaleString()} tokens${b.mode ? " · " + b.mode : ""}`
    : b.unlimited
      ? `${tokens.toLocaleString()} tokens, no daily limit`
      : `${tokens.toLocaleString()} tokens, no allowance for this dial`;
  el.trustTokens.title = "Tokens through hai-context today, local and cloud together."
    + " A count, not money.";
  const c = b.cloud || {};
  el.trustCloud.textContent = c.configured === false
    ? "no cloud route"
    : `cloud ${usd(c.spent_today_usd)} billed today, ${usd(c.spent_this_month_usd)} month · `
      + (c.allow_auto ? "auto allowed" : "asks first");
  el.trustCloud.title = "What OpenRouter billed for calls through hai-context's egress fence,"
    + " the coder lane's omp (Qwen) runs included. The only figure the caps refuse on.";
  // Only the part of the lane's runs the cloud line does not already hold (claude
  // tiers are subscription and never money here, `run_totals`), so
  // the two lines add up to the headline. Printing the whole run figure here
  // counted the omp runs twice, once at OpenRouter's bill and once at omp's
  // own estimate, and no line matched any other. An empty block means a
  // gateway that does not send it yet — say nothing rather than print a zero
  // that reads as "nothing ran today".
  const r = b.runs || {};
  el.trustRuns.textContent = r.spent_today_usd === undefined
    ? ""
    : `+ coder runs ${usd(r.unfenced_today_usd)} today, ${usd(r.unfenced_this_month_usd)} month`
      + ` · ${r.runs_today || 0} runs`;
  el.trustRuns.title = r.spent_today_usd === undefined
    ? ""
    : "Coder-lane and bench runs that paid OpenRouter without going through"
      + " hai-context (before D.43), so the cloud line does not hold them. Claude"
      + " tiers run on the subscription and add nothing here; the count includes them."
      + ` Today's omp runs by omp's own estimate: ${usd(r.spent_today_usd)}`
      + " (~/.local/state/hai/coder/runs.jsonl).";
  const a = b.agents || {};
  const agentsUsd = Number(a.spent_today_usd) || 0;
  // An empty block means this build polled a gateway that does not send the
  // agents' spend yet — say nothing rather than print a zero that reads as
  // "the agents did nothing today".
  // Terser than the cloud line above it and for the same reason: the column is
  // ~47 characters wide and these numbers are the larger ones. "today" is the
  // date in the heading; the caveat the word "uncapped" compresses is on hover.
  el.trustAgents.textContent = a.spent_today_usd === undefined
    ? ""
    : `agents ${usd(agentsUsd)} · ${usd(a.spent_this_month_usd)} month · `
      + (a.unpriced && a.unpriced.length ? `${a.unpriced.length} unpriced` : "uncapped");
  el.trustAgents.title = a.spent_today_usd === undefined
    ? ""
    : "The owner's own Claude Code sessions, valued at list API prices from their"
      + " own transcripts. Subscription work this box did not decide to do: no cap"
      + " refuses it, no invoice bills it, and it is outside the day's budget."
      + (a.unpriced && a.unpriced.length ? ` Not priced: ${a.unpriced.join(", ")}.` : "");
  const sub = b.subscription || {};
  const win = sub.windows || {};
  const share = (w) => `${Math.round(w.used * 100)}%`;
  el.trustSubscription.textContent = r.chat_today === undefined ? "" :
    `subscription chat ${r.chat_today || 0} turns today`
    + (win.five_hour ? ` · 5h ${share(win.five_hour)}` : "") + (win.seven_day ? ` · 7d ${share(win.seven_day)}` : "")
    + (!win.five_hour && !win.seven_day ? " · usage unknown" : "");
  el.trustSubscription.title = r.chat_today === undefined ? "" :
    `Cockpit chat turns answered by a Claude tier (no tools, no memory): list-price equivalent ${usd(r.chat_list_price_today_usd)}`
    + ` today, ${usd(r.chat_list_price_month_usd)} month. A flat subscription, so no money is spent or capped.`
    + " The usage shares come from Claude's own report after a call and count your interactive Claude Code too;"
    + " they are unknown until a call, and a window that has reset is dropped.";
  if (document.activeElement !== el.trustSubLimit) el.trustSubLimit.value = sub.limit_percent || "";
  el.trustDay.textContent = b.day ? `· ${b.day}` : "";
}

// -- replay (R8: pick a past session, scrub through its logged sequence) ----

function renderReplaySessions() {
  el.replaySession.replaceChildren();
  if (!model.replaySessions.length) {
    el.replaySession.append(node("option", null, "no sessions yet"));
    el.replaySession.value = "";
    el.replayLoad.disabled = true;
    return;
  }
  for (const id of model.replaySessions) {
    const opt = node("option", null, id);
    opt.value = id;
    el.replaySession.append(opt);
  }
  el.replaySession.value = model.replaySessions[model.replaySessions.length - 1];
  el.replayLoad.disabled = false;
}

function renderReplayAt(index) {
  const ev = model.replayEvents[index];
  el.replayPosition.textContent = `${index + 1} / ${model.replayEvents.length}`;
  el.replayEvent.textContent = ev ? JSON.stringify(ev, null, 1) : "(empty session)";
}

function loadReplay(sessionId, events) {
  model.replayEvents = events;
  el.replayScrubber.max = Math.max(events.length - 1, 0);
  el.replayScrubber.value = events.length ? events.length - 1 : 0;
  el.replayScrubber.disabled = events.length === 0;
  renderReplayAt(events.length ? events.length - 1 : 0);
  // Loading a session is an act of reading, and reading it a JSON event at a
  // time through a 140px window was the reason nobody did. The scrubber stays
  // for stepping; the whole sequence opens where there is room for it.
  renderEvents(openReader(sessionId, `${events.length} logged events`), events);
}

el.replayLoad.onclick = () => {
  const sessionId = el.replaySession.value;
  if (!sessionId || !socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify({ type: "replay", sessionId }));
};
el.replayScrubber.oninput = () => renderReplayAt(Number(el.replayScrubber.value));

// -- past coding sessions (transcripts.py, over the socket) ------------------
//
// The board can say how many sessions each agent has left behind; it cannot
// say what happened in one, because a transcript may not go in the snapshot
// file (that file is served with no token at all). So the list and the reading
// both come over this socket, on request, and neither is broadcast or logged.

function renderHistory() {
  el.history.replaceChildren();
  el.historyCount.textContent = model.history.length;
  if (!model.history.length) {
    el.history.append(node("p", "empty",
      "No coding-agent sessions found. Claude Code and oh-my-pi write one log per session; this reads them where they already are."));
    return;
  }
  for (const session of model.history) {
    const row = node("button", "session");
    row.type = "button";
    row.append(node("span", "session-title", session.title || "(untitled session)"));
    const meta = node("span", "session-meta");
    meta.append(
      node("span", "chip", session.agent),
      node("span", null, shortProject(session.project)),
      node("span", "session-when", session.at ? sinceEpoch(session.at) : ""),
    );
    row.append(meta);
    row.onclick = () => openSession(session);
    // An open session's log is still being written: its bin is off, and play
    // jumps to the tab it runs in rather than resuming it a second time.
    const tab = window.terminalFor?.(session.id);
    // A bin, two clicks like edit mode's ×: confirm() would freeze WebKitGTK. The
    // log goes to the desktop Trash, its subagents with it.
    const del = node("button", "session-del");
    del.innerHTML = svg("M2.5 4.5h11 M6.5 4.5V2.5h3v2 M4 4.5l.75 9h6.5l.75-9 M6.75 7v4 M9.25 7v4");
    del.setAttribute("aria-label", "Delete session");
    del.type = "button";
    del.title = tab ? "Open in a terminal tab; close it there to delete" : "Move this session to the Trash";
    del.disabled = !!tab;
    del.onclick = () => {
      if (!del.classList.contains("armed")) {
        del.classList.add("armed");
        del.title = "Click again to delete";
        setTimeout(() => { del.classList.remove("armed"); del.title = "Move this session to the Trash"; }, 3000);
        return;
      }
      if (socket?.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: "transcript.delete", agent: session.agent, id: session.id }));
      }
    };
    const play = node("button", "session-play", tab ? "\u2197" : "\u25b6");
    play.type = "button";
    play.title = tab ? "Go to the tab this session is open in" : "Resume this session in a terminal";
    play.onclick = () => tab ? window.openTerminal?.(tab) : window.startTerminal?.(
      session.agent === "claude-code" ? "claude" : "omp",
      { cd: session.project, resume: session.id });
    const children = session.subagents || [];
    const group = node("div", "session-group");
    if (!children.length) {
      group.append(row, play, del);
      el.history.append(group);
      continue;
    }
    // The fold is its own button beside the row, never the row's click: the
    // row reads the session, the caret shows what it spawned. Left, because
    // WebKitGTK's overlay scrollbar takes every click on the panel's right edge.
    const open = expandedSessions.has(session.id);
    const fold = node("button", "session-fold", `${open ? "▾" : "▸"} ${children.length}`);
    fold.type = "button";
    fold.title = `${children.length} subagent${children.length > 1 ? "s" : ""} — ${open ? "hide" : "show"}`;
    fold.setAttribute("aria-expanded", String(open));
    fold.onclick = () => {
      if (open) expandedSessions.delete(session.id); else expandedSessions.add(session.id);
      renderHistory();
    };
    group.append(fold, row, play, del);
    el.history.append(group);
    if (!open) continue;
    for (const child of children) {
      const sub = node("button", "session subagent");
      sub.type = "button";
      sub.append(node("span", "session-title", child.title || child.id));
      const subMeta = node("span", "session-meta");
      subMeta.append(
        node("span", "chip", child.kind || "subagent"),
        node("span", "session-when", child.at ? sinceEpoch(child.at) : ""),
      );
      sub.append(subMeta);
      sub.onclick = () => openSession({ ...child, agent: session.agent, project: session.project });
      el.history.append(sub);
    }
  }
}

const expandedSessions = new Set();
document.addEventListener("hai:terminal-sessions", renderHistory);

const askHistory = () => {
  if (socket?.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({ type: "transcripts", limit: model.historyLimit, order: model.historyOrder }));
  }
};

el.historyCount.onclick = () => {
  model.historyLimit = model.historyLimit === 50 ? 100 : 50;
  el.historyCount.title = `Show the newest ${model.historyLimit === 50 ? 100 : 50}`;
  askHistory();
};

// Started or last used: a session resumed days later sits at the top by use
// and where it began by start; the file's mtime said neither.
el.historyOrder.onclick = () => {
  const byStart = model.historyOrder === "used";
  model.historyOrder = byStart ? "started" : "used";
  el.historyOrder.textContent = byStart ? "by start" : "by use";
  el.historyOrder.title = byStart
    ? "Ordered by when each session started; click to order by when it was last used"
    : "Ordered by when each was last used; click to order by when it started";
  askHistory();
};

const sinceEpoch = (seconds) => {
  const mins = Math.round((Date.now() - seconds * 1000) / 60000);
  if (!Number.isFinite(mins)) return "";
  if (mins < 60) return `${mins}m ago`;
  if (mins < 1440) return `${Math.round(mins / 60)}h ago`;
  return `${Math.round(mins / 1440)}d ago`;
};

const shortProject = (path) => {
  const parts = String(path || "").split("/").filter(Boolean);
  return parts.length > 2 ? parts.slice(-2).join("/") : (path || "—");
};

function openSession(session) {
  openReader(session.title || session.id, `${session.agent} · ${shortProject(session.project)}`);
  readerMessage("Reading the session…");
  send({ type: "transcript", agent: session.agent, id: session.id });
}

// A note is read here rather than handed to Obsidian: snapshot.js draws the
// vault tile with no socket of its own (it must render with the gateway down),
// so it asks for a note by event and this is what answers.
document.addEventListener("hai:note", (e) => {
  openReader(e.detail.title || e.detail.path, "vault note");
  readerMessage("Reading the note…");
  send({ type: "note", path: e.detail.path });
});

// A memory tier clicked on the Memory panel opens on the desktop, in Obsidian or
// the file manager; the gateway finds its store from the tier's name.
document.addEventListener("hai:memory-open", (e) => {
  send({ type: "memory.open", tier: e.detail.tier });
});

// The face is the handle on what the box is running under: the constitution at
// the top of every prompt it builds, the user model beside it, and the files a
// coding agent loads before it touches anything. Clicking the avatar opens the
// index of them rather than one file, so nothing else has to know a path.
let fileEditor = null;
let libraryIndex = null;
// The index is asked for on every socket open (for the panels' doc buttons),
// so its answer draws the reader only when the face asked for it; `libraryTab`
// is the tab it opens on (the first when unset).
let libraryWanted = false;
let libraryTab = null;
const LIBRARY_TITLE = "What this box runs under";
const LIBRARY_SUB = "the files every agent here is handed, and the ones that describe them";

function openLibrary(tabId = null) {
  fileEditor = null;
  libraryWanted = true;
  libraryTab = tabId;
  const host = openReader(LIBRARY_TITLE, LIBRARY_SUB);
  if (libraryIndex) renderLibrary(host, libraryIndex, openGoverning, tabId);
  else readerMessage("Reading what this box runs under…");
  send({ type: "library" });
}

function openGoverning(entry) {
  fileEditor = null;
  libraryWanted = false;
  openReader(entry.title, entry.blurb || "");
  readerMessage("Reading…");
  send({ type: "library.read", id: entry.id });
}

$("avatar-canvas")?.addEventListener("click", () => openLibrary());
// The name top left opens the introduction: what the box is, before any panel.
el.link.addEventListener("click", () => openGoverning({ id: "handbook", title: "HAI OS — Documentation",
  blurb: "What the box is and how its parts fit" }));
// A file's way back is to the tab it is listed under, not the index's first.
const tabOf = (id) => libraryIndex?.tabs.find((t) =>
  t.groups.some((g) => g.entries.some((e) => e.id === id)))?.id ?? null;
// The jobs panel opens a job's config file here, where the library's answers land.
document.addEventListener("hai:library", (e) => openGoverning(e.detail));
// The Morning page's Sources link opens the library on the tab its notes are under.
document.addEventListener("hai:library-tab", (e) => openLibrary(e.detail));
// A button carrying `data-doc` (a library.py id) opens that file the same way.
document.addEventListener("click", (e) => {
  const btn = e.target.closest?.("[data-doc]");
  if (btn) openGoverning({ id: btn.dataset.doc, title: btn.textContent, blurb: btn.title || btn.dataset.tip });
});

// A library entry names the panels it explains (`panels` in library.py), and
// each such panel on this page gets a button on its heading that opens it, so
// a document added to the manifest lights its panels with no change here.
function docButtons(index) {
  for (const entry of index.tabs.flatMap((t) => t.groups.flatMap((g) => g.entries))) {
    for (const surface of entry.panels || []) {
      const h2 = document.querySelector(`section[data-surface="${CSS.escape(surface)}"] > h2`);
      if (!h2 || h2.querySelector(":scope > .doc-btn")) continue;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "doc-btn";
      btn.textContent = "?";
      btn.title = `${entry.title} — ${entry.blurb}`;
      btn.setAttribute("aria-label", `Documentation: ${entry.title}`);
      // GridStack arms a drag on mousedown anywhere on the item in edit mode
      // (edit.js's "x" does the same).
      btn.addEventListener("mousedown", (e) => e.stopPropagation());
      btn.onclick = () => document.dispatchEvent(new CustomEvent("hai:library",
        { detail: { id: entry.id, title: entry.title, blurb: entry.blurb } }));
      h2.append(btn);
    }
  }
}

// Phase 4's editor saves through layout.js, which has no socket of its own.
// Silent when the gateway is down, deliberately: a save is a background write
// the owner did not ask to watch, and layout.js keeps the document in memory
// either way rather than reporting a failure into the reader overlay.
document.addEventListener("hai:layout-save", (e) => {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify({ type: "layout.save", layout: e.detail.layout }));
  // A DOM event dispatches synchronously, so the caller reads this back the
  // moment dispatchEvent returns — that is how layout.js learns whether the
  // socket was even open, without holding one of its own.
  e.detail.sent = true;
});

function send(message) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify(message));
    return true;
  }
  readerMessage("The gateway is not connected, so this cannot be read here yet.");
  return false;
}

// A dot's link, or none: an <a> without href is not a link at all.
function setHref(a, url) {
  if (url) a.href = url;
  else a.removeAttribute("href");
}

// The two dots under the face (index.html #tailnet), re-asked every minute.
// A click opens the person's Forgejo activity (tailnet.py): the owner's for the
// server dot, the newest other committer's for the other one. A tailnet login
// names no Forgejo account, so being online does not pick whose.
function renderTailnet(v) {
  const box = $("tailnet");
  box.hidden = !v || !!v.error || !v.server || !v.others; // an answer with neither: nothing to draw
  if (box.hidden) return;
  const server = $("tailnet-server"), others = $("tailnet-others");
  const state = (n) => n.online ? "online"
    : n.last_seen ? `last seen ${sinceEpoch(Date.parse(n.last_seen) / 1000)}` : "offline";
  server.classList.toggle("on", v.server.online);
  others.classList.toggle("on", v.others.some((n) => n.online));
  const sc = v.server.commit;
  server.title = `${v.server.name}: ${v.server.known ? state(v.server) : "not on the tailnet"}`
    + (sc ? `\nlast commit ${sinceEpoch(Date.parse(sc.at) / 1000)} in ${sc.repo}: ${sc.subject}` : "");
  const nodes = v.others.length
    ? v.others.map((n) => `${n.who} · ${n.host}: ${state(n)}`)
    : ["nobody else on the tailnet"];
  const commits = (v.commits || []).map((c) =>
    `${c.who} committed ${sinceEpoch(Date.parse(c.at) / 1000)} in ${c.repo}: ${c.subject}`);
  others.title = [...nodes, ...commits].join("\n");
  setHref(server, v.server.forgejo);
  setHref(others, (v.commits || [])[0]?.forgejo);
}
setInterval(() => sendQuiet({ type: "tailnet" }), 60000);

/* `send` answers a dead socket by opening the reader, which is the right answer
   only for the three things the reader is the destination for — a transcript, a
   logged run, a note. A press on the research page's own button is not one of
   them: it has a status line to say so in place, and throwing a full-bleed
   overlay over the dashboard instead would bury that line under a modal nobody
   asked for. Same check, no side effect. */
function sendQuiet(message) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify(message));
    return true;
  }
  return false;
}

// -- senses feed (Spec 2's ingest contract, triaged) -------------------------

function renderSenses() {
  el.senses.replaceChildren();
  el.sensesCount.textContent = model.senses.length;
  for (const row of model.senses) {
    const tr = node("tr", "decision-" + (row.decision || "unknown"));
    tr.append(
      node("td", null, row.source ?? "—"),
      node("td", null, row.kind ?? "—"),
      node("td", null, typeof row.urgency === "number" ? row.urgency.toFixed(2) : "—"),
      node("td", "decision", row.decision ?? "—"),
      node("td", "reason", row.reason ?? ""),
    );
    el.senses.append(tr);
  }
}

// -- a2ui panels (Spec 1's generative-panel channel) -------------------------

/** "/a/b" resolves against the page's data model (model.state); a bare name
    ("name") resolves against `scope` — the current item inside an enclosing
    `each` loop. A panel passes no scope and no binding ever needs one. */
function atPath(root, path) {
  const parts = String(path).split("/").filter(Boolean)
    .map((p) => p.replace(/~1/g, "/").replace(/~0/g, "~"));
  let cursor = root;
  for (const part of parts) {
    if (cursor === null || typeof cursor !== "object") return undefined;
    cursor = cursor[part];
  }
  return cursor;
}

function isBinding(v) {
  return v !== null && typeof v === "object" && !Array.isArray(v) && "path" in v;
}

function bind(v, scope) {
  if (!isBinding(v)) return v;
  const path = String(v.path);
  return atPath(path.startsWith("/") ? model.state : scope, path);
}

/** One a2ui node (an a2ui.panel value, or a page authored per PAGE_FORMAT.md)
    -> a DOM tree, keyed off `model.catalog` (cockpit/a2ui-catalog.json — the
    no-code seam: editing that file reshapes every panel or page below with no
    change here). The catalog is a closed vocabulary by design: a node naming a
    component the catalog does not define can never run code, only render a
    placeholder. Three failure modes cross the wire from an untrusted author —
    an unknown component, a {path} binding that resolves to nothing, a node
    that is not even an object — and every one renders a visible placeholder
    marker in place, never throws, so one bad node never blanks the rest of the
    tree. a2uiNode itself is the last line of defense for anything those checks
    miss (e.g. `each` pointed at something that is not an array). */
export function a2uiNode(value, scope) {
  try {
    return a2uiBuild(value, scope);
  } catch (err) {
    return node("span", "a2ui-error", "⚠ " + (err && err.message ? err.message : "render error"));
  }
}

function a2uiBuild(value, scope) {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return node("span", "a2ui-unknown", text(value));
  }
  const rule = typeof value.component === "string" ? model.catalog[value.component] : undefined;
  if (!rule) {
    const n = node("div", "a2ui-unknown");
    n.dataset.unknownComponent = String(value.component);
    return n;
  }
  const n = node(rule.tag, rule.class);
  const props = value.props && typeof value.props === "object" ? value.props : {};
  if (rule.text) {
    const raw = props[rule.text];
    const bound = bind(raw, scope);
    if (bound !== undefined) n.textContent = text(bound);
    else if (isBinding(raw)) { n.textContent = "—"; n.dataset.unresolved = rule.text; }
  }
  for (const key of rule.attrs || []) {
    const bound = bind(props[key], scope);
    if (bound !== undefined) n.dataset[key] = String(bound);
  }
  const children = Array.isArray(value.children) ? value.children : [];
  if (rule.each && typeof props[rule.each] === "string") {
    const items = atPath(model.state, props[rule.each]);
    if (Array.isArray(items)) {
      for (const item of items) for (const child of children) n.append(a2uiNode(child, item));
    } else {
      const ph = node("span", "a2ui-unresolved", "—");
      ph.dataset.unresolved = props[rule.each];
      n.append(ph);
    }
    return n;
  }
  for (const child of children) n.append(a2uiNode(child, scope));
  return n;
}

/** The text of an a2ui tree's first heading, for its Activity row: the root's
    component is always "panel" or "page", which says nothing. */
function a2uiTitle(value) {
  if (!value || typeof value !== "object") return "";
  if (value.component === "heading" && value.props && typeof value.props.text === "string") {
    return value.props.text;
  }
  for (const child of Array.isArray(value.children) ? value.children : []) {
    const found = a2uiTitle(child);
    if (found) return found;
  }
  return "";
}

function renderPanels() {
  el.panels.replaceChildren();
  el.panelsCount.textContent = model.panels.length;
  if (!model.panels.length) {
    el.panels.append(node("p", "empty", "No panels yet."));
    return;
  }
  for (const value of model.panels) el.panels.append(a2uiNode(value));
}

// -- the a2ui page (PAGE_FORMAT.md: a whole custom dashboard, rewritten wholesale) --

/** model.page is structure, authored once and rewritten as a whole; its {path}
    bindings read live values out of model.state, so a STATE_DELTA tick re-runs
    this without the page itself changing (see PAGE_FORMAT.md's round-trip). */
function renderPage() {
  el.page.replaceChildren();
  if (!model.page) { el.page.append(node("p", "empty", "No page yet.")); return; }
  el.page.append(a2uiNode(model.page, model.state));
}

// -- approvals (R1) ---------------------------------------------------------

function approvalId(value) {
  return String(value.approval_id ?? value.id ?? value.action_id ?? "");
}

// `/v1/approvals/pending` nests the tool, the agent and the arguments inside
// `payload`, and leaves `description` at the top; read payload first, or every
// row reads "action".
function approvalWhat(value, fallback) {
  const payload = value.payload || {};
  return payload.tool || value.tool || payload.action || value.action
    || value.capability || value.summary || value.description || fallback;
}

/** One pending approval as a card with its Approve and Deny, the same card in
    the panel and in #notify-stack. */
function approvalCard(id, value) {
  const card = node("div", "approval");
  card.dataset.approval = id;
  const payload = value.payload || {};
  card.append(node("h3", null, String(approvalWhat(value, "action"))));
  const who = payload.agent || value.agent_name || value.agent || value.agent_id;
  const meta = node("p", "meta", [who, value.risk && "risk: " + value.risk].filter(Boolean).join(" · "));
  card.append(meta);
  const detail = payload.arguments ?? value.arguments ?? value.detail ?? value.reason;
  if (detail !== undefined) card.append(node("code", "preview", clip(detail)));
  const buttons = node("div", "buttons");
  const answered = model.answering.has(id);
  card.classList.toggle("answered", answered);
  for (const decision of ["approve", "deny"]) {
    const b = node("button", decision, decision === "approve" ? "Approve" : "Deny");
    b.dataset.decision = decision;
    b.disabled = answered;
    // Clicked, never focused: the card goes the moment it is answered, and the
    // focus it took would fall to <body> with it — out of the terminal the
    // owner was typing in, and freeing Escape to shrink the window.
    b.onmousedown = (e) => e.preventDefault();
    b.onclick = () => answer(id, decision);
    buttons.append(b);
  }
  card.append(buttons);
  return card;
}

function renderApprovals() {
  el.approvals.replaceChildren();
  el.approvalsCount.textContent = model.approvals.size;
  el.approvalsCount.classList.toggle("hot", model.approvals.size > 0);
  if (!model.approvals.size) el.approvals.append(node("p", "empty", "Nothing waiting."));
  for (const [id, value] of model.approvals) el.approvals.append(approvalCard(id, value));
  renderApprovalNotices();
}

/* A parked call is a question an agent is waiting on, so on a page without the
   approvals panel (coding, research, board) it floats in #notify-stack under
   the header. The orb's own Approve/Deny card cannot stand in: hai_window.py
   draws it only at the orb's size, and this page replaces the avatar page that
   feeds it. Newest first: an older row is usually one its agent already gave up
   waiting on (omp_hook.js's APPROVAL_WAIT_MS), still answerable for its retry.
   On a page that carries the panel the panel is the answer, and a second copy
   would sit over it. */
const NOTICE_APPROVALS_MAX = 3;
// What Claude Code's `permission_prompt` notification says for a held peer message.
const HELD_NOTICE = "A message from another session needs your approval";

function renderApprovalNotices() {
  const panel = el.approvals.closest("[data-surface]");
  const waiting = panel && !panel.hidden ? [] : [...model.approvals].reverse();
  el.approvalNotices.replaceChildren(
    ...waiting.slice(0, NOTICE_APPROVALS_MAX).map(([id, value]) => approvalCard(id, value)));
  if (waiting.length > NOTICE_APPROVALS_MAX) {
    el.approvalNotices.append(node("p", "more", `${waiting.length - NOTICE_APPROVALS_MAX} more waiting`));
  }
}

// layout.js announces every page it shows, which is when the panel comes and goes.
document.addEventListener("hai:layout", renderApprovalNotices);

/** The answer is not an AG-UI event: the gateway POSTs it to
    /v1/approvals/{id}/approve|deny — the same REST every approvals UI uses —
    so the page never holds the upstream key. */
function answer(id, decision) {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  model.answering.add(id);
  renderApprovals();
  const held = model.approvals.get(id)?.held;
  socket.send(JSON.stringify(held ? { type: "held.answer", terminal: held, decision }
                                  : { type: "approval", id, decision }));
}

// -- the compose box and the streamed reply (Spec 1's chat frame) -----------

const msgNodes = new Map(); // messageId -> the <div class="msg"> it fills in place

function transcriptReset(messages) {
  msgNodes.clear();
  el.transcript.replaceChildren();
  if (!messages.length) {
    el.transcript.append(node("p", "empty", "Nothing said yet. The box you type into is in the header, with the face."));
    return;
  }
  for (const m of messages) addBubble(m.id, m.role, m.content);
}

function addBubble(id, role, text) {
  const empty = el.transcript.querySelector(".empty");
  if (empty) empty.remove();
  const bubble = node("div", "msg msg-" + (role === "user" ? "user" : "assistant"), text);
  el.transcript.append(bubble);
  if (id) msgNodes.set(id, bubble);
  el.transcript.scrollTop = el.transcript.scrollHeight;
  return bubble;
}

function appendBubble(id, delta) {
  const bubble = msgNodes.get(id);
  if (!bubble) return;
  bubble.textContent += delta;
  el.transcript.scrollTop = el.transcript.scrollHeight;
}

/** The reply is not held here as the source of truth — MESSAGES_SNAPSHOT is,
    same as the run ledger reads off ACTIVITY_* rather than its own count. The
    bubble itself isn't added here either: the gateway now echoes the turn
    back as its own TEXT_MESSAGE_START/CONTENT/END, so drawing it here too
    would double it up. */
el.composeForm.onsubmit = (e) => {
  e.preventDefault();
  const text = el.composeInput.value.trim();
  if (!text || !socket || socket.readyState !== WebSocket.OPEN) return;
  // Not pushed here: the gateway's echo of this turn is folded in on its TEXT_MESSAGE_END,
  // the same way a turn typed on the avatar page reaches this history.
  socket.send(JSON.stringify({ type: "chat", messages: [...model.chatMessages, { role: "user", content: text }] }));
  el.composeInput.value = "";
};

/* A <textarea> inside a form never submits on Enter — the browser inserts a
   newline instead, so the Send button was the only way to send anything at
   all. Enter sends and Shift+Enter breaks the line, which is what every chat
   box does; `isComposing` keeps an IME's own Enter out of it. */
el.composeInput.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.shiftKey || e.isComposing) return;
  e.preventDefault();
  el.composeForm.requestSubmit();
});

// -- which model answers ----------------------------------------------------

/* Two groups, because they are two different acts: picking a local GGUF
   restarts the backend onto it (so the menu is disabled until the gateway
   answers with the model that is live), picking a cloud purpose escalates the
   next turn through hai-context instead. The gateway holds the choice — the
   page only shows it, so a second surface agrees with this one. */
function renderModels() {
  const menu = el.modelSelect;
  if (!menu) return;
  const value = model.models;
  // Every picker is the same module (model-select.js); the gateway sends each its list.
  feedModels(value ? value.choices : null);
  if (!value) return;
  menu.disabled = false;
  menu.title = value.error ? value.error : "Which model answers";
  renderChatMode(value.chat);
}

/* The compose box's switch: how the header's model runs the chat. The gateway holds the
   mode and the modes the pick allows; a model that can only complete has nothing to switch. */
const MODE_LABEL = { agent: "agent", completion: "one completion" };
function renderChatMode(chat) {
  const btn = el.composeMode;
  if (!btn || !chat) return;
  btn.textContent = MODE_LABEL[chat.mode] || chat.mode;
  btn.setAttribute("aria-pressed", String(chat.mode === "agent"));
  btn.dataset.mode = chat.mode;
  const only = chat.modes.length < 2;
  btn.disabled = only;
  btn.title = only
    ? "This model answers in one completion only for now"
    : "agent: tools and memory, approval cards apply. one completion: a single answer, no tools. Click to switch.";
}

if (el.composeMode) {
  el.composeMode.onclick = () => {
    if (!socket || socket.readyState !== WebSocket.OPEN) return;
    const other = el.composeMode.dataset.mode === "agent" ? "completion" : "agent";
    socket.send(JSON.stringify({ type: "chat.mode", mode: other }));
  };
}

if (el.modelSelect) {
  mountModelSelect(el.modelSelect, "header", {
    onpick: (id, menu) => {
      if (!socket || socket.readyState !== WebSocket.OPEN) return;
      // Loading a GGUF takes seconds; the menu says so rather than looking idle.
      menu.disabled = true;
      socket.send(JSON.stringify({ type: "model.select", model: id }));
    },
  });
}

// -- the dock's two lines ---------------------------------------------------

/* What the box is doing right now. The activity feed already carries it — a
   run's steps and tool calls arrive as named events — but that feed only
   exists in two of the five modes, and it scrolls. The dock keeps the newest
   unfinished piece of work on screen everywhere, named: `stepName` and
   `toolCallName` are what the engine calls the thing it is running, which is
   the project or function the owner would recognise. A stack, not a single
   value, so a tool call finishing reveals the step still running underneath
   rather than falsely reporting an idle box. */
const doing = [];

function showDoing() {
  const top = doing[doing.length - 1];
  el.dockDoing.textContent = top ? top.label : "";
  el.dockDoing.classList.toggle("busy", Boolean(top));
}

function startDoing(key, label) {
  if (!key) return;
  doing.push({ key, label });
  showDoing();
}

function endDoing(key) {
  const i = doing.findIndex((d) => d.key === key);
  if (i >= 0) doing.splice(i, 1);
  showDoing();
}

/* The other line: the last thing the system said to you. A reply streams in
   here as it arrives, and a notification — the engine's own push channel,
   which until now reached this page and was dropped on the floor — lands in
   the same place, marked, because both are the system addressing the owner. */
/* The cockpit on screen is every notice so far seen: the orb's orange line
   lets them go (gateway.notice_seen). On connect and each time the page comes
   back into view, never from a tab in the background. */
function noticesSeen() {
  if (document.visibilityState === "visible" && socket?.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({ type: "notification.seen" }));
  }
}
document.addEventListener("visibilitychange", noticesSeen);

const NOTICE_HOLD_MS = 12 * 3600e3;
/* The line keeps the most personal notice of the last twelve hours you have
   not seen, not the newest: a direct message stays up when a build finishing
   arrives after it. Equal ranks go to the newer; a notice seen (its row dims)
   gives the line to the next one. A reply on the line is left alone. */
function showTopNotice(arrived = false) {
  if (!arrived && !el.dockSay.classList.contains("notice")) return;
  let top = null;
  for (const li of el.stream.querySelectorAll(".kind-notice:not(.seen)")) {
    // A quiet notice (a group, mail, do not disturb) keeps its row, never the line.
    if (li._quiet || Date.now() - li._at > NOTICE_HOLD_MS) continue;
    if (!top || li._rank > top._rank || (li._rank === top._rank && li._at > top._at)) top = li;
  }
  showSaid(top?._line || "", !!top);
}
function showSaid(text, notice = false) {
  el.dockSay.textContent = text || "";
  el.dockSay.classList.toggle("notice", notice);
}

/* The window holding this page is undecorated at every size, so the page has to
   say which of its pixels are the title bar. Never a control: a press on a text
   box or a button is that control's own gesture, and a drag started from it
   would take the window along instead of selecting or clicking. */
function dragRegion(region) {
  if (!region) return;
  region.addEventListener("mousedown", (e) => {
    if (e.button === 0 && !e.target.closest("input, textarea, button, a, select")) {
      window.webkit?.messageHandlers?.hai?.postMessage({ drag: true });
    }
  });
}

// The header is this page's title bar when it is the always-on window's page —
// the whole strip, not only the face inside it: the title, the mode row's gaps
// and the status lines are all pixels with no control under them, and a window
// with no chrome has nothing else to be grabbed by.
dragRegion(document.querySelector("header"));

// -- the microphone ---------------------------------------------------------

/* Talk instead of type. The capture, the downsample and the framing are shared
   with the always-on window (avatar/mic.js); what stays here is how this page
   draws it. What comes back lands in the compose box and leaves as a turn in
   the same breath: stopping the recording is the send gesture, so talking to
   the box never needs a second press. */
// Whatever was already in the box when the mic opened, frozen there so a
// growing partial — and then the final transcript — appends after it rather
// than after its own last partial, which would double it up.
let voicePrefix = null;

const microphone = createMicrophone({
  send: (message) => {
    if (!socket || socket.readyState !== WebSocket.OPEN) return false;
    socket.send(JSON.stringify(message));
    return true;
  },
  report: (state, detail) => {
    el.composeMic.classList.toggle("recording", state === "recording");
    el.composeMic.textContent = state === "recording" ? "Stop" : "Talk";
    // One microphone, two buttons: the header one is an icon with no label to
    // swap, so it only ever needs the state a glance can read from across the
    // page — recording or not.
    el.headMic.classList.toggle("recording", state === "recording");
    if (state === "recording") {
      voicePrefix = el.composeInput.value;
      showSaid("Listening…");
    } else if (state === "sending") showSaid("Transcribing…");
    else if (state === "error") showSaid(detail, true);
    else showSaid("");
  },
});

el.composeMic.onclick = () => microphone.toggle();
el.headMic.onclick = () => microphone.toggle();

/* F10 starts and stops it from anywhere on the page, the compose box included:
   talking to the box must not need the pointer, and a function key is one of
   the few a textarea has no use of its own for. Consumed, always — WebKitGTK
   hands a key the page did not use back to the toplevel, and a press that
   arrives twice would start the recorder and stop it again. It only reaches
   the page that has focus; a key that works with another window in front is a
   compositor binding, not a line of JavaScript. */
document.addEventListener("keydown", (e) => {
  if (e.key !== "F10" || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
  e.preventDefault();
  microphone.toggle();
});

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
function renderShutdown(v) {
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

// Do not disturb (index.html #head-dnd). The gateway keeps it (dnd.py); the page
// asks for the flip and draws what comes back, so a reload and the orb agree.
function renderDnd(on) {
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
  return lines.join("\n");
}
function renderGpu(f = gpuFrame) {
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

// -- the socket -------------------------------------------------------------

let socket = null;
let backoff = 500;

/* The socket's state, on the title's own dot — the page's one link indicator.
   The detail is the title's tooltip: the strip already spells an impaired
   gateway out in words, so the header spends no width saying it twice. */
function setLink(status, why) {
  model.link = status;
  model.linkWhy = why || "";
  el.link.dataset.link = status;
  // The tooltip itself is renderLight()'s, which renderStrip() ends in: the dot
  // answers for the socket, the wiring and the installer at once, not just this.
  renderStrip();
  // layout.js is waiting on an answer that will never come when there is no
  // gateway; this is how it learns to stop waiting and paint the shipped
  // default straight away, rather than holding the page blank for its ceiling.
  document.dispatchEvent(new CustomEvent("hai:link", { detail: { status } }));
}

const drawnBefore = createReplayGuard();

function connect() {
  setLink("connecting");
  socket = new WebSocket(GATEWAY);
  socket.onopen = () => {
    // The browser cannot set a header on a WebSocket, so the token goes as the
    // first frame — the form the gateway accepts for exactly this reason.
    socket.send(JSON.stringify({ token: readToken() }));
    // The owner's own arrangement of the panels, if he has ever rearranged
    // them: a private answer on this connection alone, never broadcast and
    // never logged (layout.py). layout.js renders whichever of it and the
    // shipped default arrives, so this is asked for here rather than there —
    // one socket for the page, opened in one place. First, because the
    // gateway answers one connection's frames in order and the dashboard
    // waits on this one: behind `transcripts` (a scan of every session log)
    // it came back 130-180 ms later.
    socket.send(JSON.stringify({ type: "layout" }));
    setLink("live");
    backoff = 500;
    socket.send(JSON.stringify({ type: "sessions" }));
    askHistory();
    // The research page's past pages, the same "ask on open, resend on
    // reconnect" treatment sessions/transcripts/layout already get above —
    // research.js holds none of this connection's state itself.
    socket.send(JSON.stringify({ type: "research.list" }));
    prospectsOpen();
    // The Talk panel's past conversations (talks.py), same treatment.
    socket.send(JSON.stringify({ type: "talk.list" }));
    // The coder panel's past runs, read off the disk by the gateway (coding.py).
    socket.send(JSON.stringify({ type: "coding.list" }));
    // What the metered coding agent is judged against (gate.js), asked on open
    // like the rest: the engine holds it, this socket only relays it.
    socket.send(JSON.stringify({ type: "policy" }));
    // The background jobs panel, same treatment: jobs.js asks again on its own timer.
    socket.send(JSON.stringify({ type: "jobs" }));
    // The Inbox's threads and the owner's picks; inbox.changed asks again.
    socket.send(JSON.stringify({ type: "inbox" }));
    // Whether install.sh ever finished here — asked on open, and again from
    // the banner's own button after a run.
    socket.send(JSON.stringify({ type: "setup" }));
    // Which model answers, for the header's menu.
    socket.send(JSON.stringify({ type: "models" }));
    socket.send(JSON.stringify({ type: "tailnet" }));
    // The Morning page's greeting and mail; morning.js asks again on its own timer.
    socket.send(JSON.stringify({ type: "morning" }));
    // The local model's text for the Morning page, written once a day and cached.
    briefAsk();
    socket.send(JSON.stringify({ type: "shutdown" }));
    // The library's index, for the doc buttons on the panels it names.
    socket.send(JSON.stringify({ type: "library" }));
    // The gateway sends do not disturb and the unread count on connect only while on / above 0.
    renderDnd(false);
    $("chat-toggle").removeAttribute("data-unread");
    noticesSeen();
  };
  socket.onmessage = (m) => {
    let ev;
    try { ev = JSON.parse(m.data); } catch { return; }
    if (!drawnBefore(ev)) {
      avatar.feed(ev);
      handle(ev);
    }
  };
  socket.onclose = (e) => {
    setLink(e.code === 1008 ? "unauthorized" : "offline", e.code === 1008 ? "bad or missing token" : "");
    if (e.code === 1008) return;
    backoff = Math.min(backoff * 2, 10000);
    setTimeout(connect, backoff);
  };
  socket.onerror = () => socket.close();
}

function ingestActivity(id, row) {
  model.state.activity[id] = row;
  if (row.activityType === "run") {
    const led = ledgerRow(id);
    Object.assign(led, {
      agent: row.agent ?? led.agent,
      status: row.status ?? led.status,
      duration: row.duration ?? led.duration,
      tokens: tokensOf(row) ?? led.tokens,
      cost: row.cost ?? led.cost,
    });
    renderLedger();
  }
}

function handle(ev) {
  switch (ev.type) {
    case "STATE_SNAPSHOT": {
      model.state = ev.snapshot || model.state;
      model.state.impaired = model.state.impaired || {};
      model.state.activity = model.state.activity || {};
      model.runs.clear();
      for (const [id, row] of Object.entries(model.state.activity)) ingestActivity(id, row);
      // What is running is what the snapshot says: a RUN_FINISHED missed while offline would pin
      // the dock busy for good. The replay that follows drops a RUN_STARTED already drawn, so the
      // runs still going are put back from the ledger here, and RUN_STARTED never doubles one.
      doing.length = 0;
      for (const [id, row] of model.runs) if (row.status === "running") startDoing("run:" + id, "run " + id);
      el.avatarMode.textContent = model.state.avatar?.mode || "idle";
      // voice.speaking is never replayed: a page opened mid-reply learns it here.
      setSpeaking(model.state.avatar?.mode === "speaking");
      renderLedger();
      renderStrip();
      renderPage();
      renderTrust();
      break;
    }
    case "STATE_DELTA":
      applyPatch(model.state, ev.delta);
      el.avatarMode.textContent = model.state.avatar?.mode || "idle";
      renderStrip();
      renderPage();
      renderTrust();
      break;
    case "MESSAGES_SNAPSHOT":
      // The truth on connect (and reconnect): resume the transcript from here,
      // never from whatever the client happened to send itself meanwhile.
      model.chatMessages = (ev.messages || []).slice(-MAX_CHAT).map((m) => ({ role: m.role, content: m.content }));
      transcriptReset(ev.messages || []);
      break;
    case "ACTIVITY_SNAPSHOT":
      ingestActivity(ev.messageId, { activityType: ev.activityType, ...(ev.content || {}) });
      break;
    case "ACTIVITY_DELTA": {
      const row = model.state.activity[ev.messageId] || { activityType: ev.activityType };
      applyPatch(row, ev.patch);
      ingestActivity(ev.messageId, row);
      break;
    }
    case "RUN_STARTED":
      ledgerRow(ev.runId).status = "running";
      renderLedger();
      if (!doing.some((d) => d.key === "run:" + ev.runId)) startDoing("run:" + ev.runId, "run " + ev.runId);
      pushRow("run", ev.runId, "started on " + ev.threadId, ev.timestamp);
      break;
    case "RUN_FINISHED": {
      const result = ev.result || {};
      const row = ledgerRow(ev.runId);
      Object.assign(row, {
        status: result.status || "done",
        duration: result.duration ?? row.duration,
        tokens: tokensOf(result) ?? row.tokens,
        cost: result.cost ?? row.cost,
      });
      renderLedger();
      endDoing("run:" + ev.runId);
      pushRow("run", ev.runId, ["finished", row.status, row.duration && row.duration + "s",
        row.tokens && row.tokens + " tok", row.cost != null && "$" + row.cost]
        .filter(Boolean).join(" · "), ev.timestamp);
      break;
    }
    case "RUN_ERROR":
      if (ev.runId) { ledgerRow(ev.runId).status = "error"; renderLedger(); endDoing("run:" + ev.runId); }
      pushRow("error", ev.runId || "run", ev.message, ev.timestamp);
      break;
    case "STEP_STARTED":
      startDoing("step:" + ev.stepName, ev.stepName);
      pushRow("step", ev.stepName, "started", ev.timestamp);
      break;
    case "STEP_FINISHED":
      endDoing("step:" + ev.stepName);
      pushRow("step", ev.stepName, "finished", ev.timestamp);
      break;
    case "TOOL_CALL_START":
      startDoing("tool:" + ev.toolCallId, ev.toolCallName + "()");
      pushRow("tool", ev.toolCallName, "", ev.timestamp, ev.toolCallId);
      break;
    case "TOOL_CALL_ARGS":
      amend(ev.toolCallId, ev.delta);
      break;
    case "TOOL_CALL_RESULT":
      endDoing("tool:" + ev.toolCallId);
      amend(ev.toolCallId, ev.content, "done");
      break;
    case "TEXT_MESSAGE_START":
      pushRow("say", ev.role || "assistant", "", ev.timestamp, ev.messageId)._msg = ev.messageId;
      addBubble(ev.messageId, ev.role || "assistant", "");
      break;
    case "TEXT_MESSAGE_CONTENT": {
      const li = rows.get(ev.messageId);
      if (li) setPreview(li, li._full + (ev.delta || ""));
      appendBubble(ev.messageId, ev.delta || "");
      showSaid(msgNodes.get(ev.messageId)?.textContent);
      break;
    }
    case "TEXT_MESSAGE_END": {
      // Folded into model.chatMessages by role, so the next turn carries what the feed
      // shows: this reply, and a user turn typed anywhere (the avatar page's echo too).
      // A replayed one is in the MESSAGES_SNAPSHOT that precedes it already.
      const bubble = msgNodes.get(ev.messageId);
      if (bubble && !ev.replay) {
        model.chatMessages.push({
          role: bubble.classList.contains("msg-user") ? "user" : "assistant",
          content: bubble.textContent,
        });
        model.chatMessages.splice(0, model.chatMessages.length - MAX_CHAT);
      }
      break;
    }
    case "CUSTOM":
      custom(ev);
      break;
    case "gpu.state": // gpu.py: the card's power state and who holds it; resent on connect
      renderGpu(ev);
      break;
    case "dnd": // dnd.py: the box's do not disturb switch
      renderDnd(ev.on);
      break;
    case "matrix.unread": // matrix_notify.py: messages from other people not seen here yet
      // One that lands while Messages is on screen is seen already.
      if (ev.count > 0 && $("chat")?.open && document.visibilityState === "visible") {
        sendQuiet({ type: "matrix.opened" });
        break;
      }
      $("chat-toggle").toggleAttribute("data-unread", ev.count > 0);
      break;
    case "inbox.changed": // inbox.py: a message, a draft or a state change; sent on connect only above 0
      inboxChanged(ev);
      break;
    default:
      break;
  }
}

/* What became of a request lands on the request's own row, which turns green
   once resolved: the request and its answer are one line to read, not two.
   A request that fell off the feed (or came before this page) gets a row here. */
function approvalOutcome(id, what, outcome, ts, resolved) {
  let li = rows.get("approval:" + id);
  if (li?.isConnected) setPreview(li, [outcome, li._asked].filter(Boolean).join(" · "));
  else li = fromTerminal(pushRow("approval", what, outcome, ts, "approval:" + id), approvalTerminal.get(id), ts);
  li.classList.toggle("resolved", resolved);
  li.querySelector(".tag").title = resolved ? "approval, resolved" : "approval";
}

function custom(ev) {
  const value = ev.value || {};
  if (ev.name === "approval.requested") {
    const id = approvalId(value);
    model.approvals.set(id, value);
    if (value.terminal) approvalTerminal.set(id, value.terminal);
    renderApprovals();
    const asked = fromTerminal(pushRow("approval", approvalWhat(value, id),
            (value.payload || {}).arguments ?? value.arguments ?? value.detail, ev.timestamp,
            "approval:" + id),
      value.terminal, ev.timestamp);
    asked._asked = asked._full;
  } else if (ev.name === "approval.resolved") {
    const id = approvalId(value);
    model.approvals.delete(id);
    model.answering.delete(id);
    renderApprovals();
    approvalOutcome(id, approvalWhat(value, id), value.decision || "resolved", ev.timestamp, true);
  } else if (ev.name === "security.event") {
    pushRow("security", value.event || "security", value, ev.timestamp);
  } else if (ev.name === "sense.message") {
    pushRow("sense", value.source || value.channel || "channel", value.reason ?? value.text ?? value.body ?? value, ev.timestamp);
    model.senses.unshift({
      source: value.source, kind: value.kind, urgency: value.urgency,
      decision: value.decision, reason: value.reason,
    });
    model.senses.length = Math.min(model.senses.length, MAX_SENSES);
    renderSenses();
  } else if (ev.name === "dial.saved") {
    // Written straight into dream.toml. The whole panel — lit position, the
    // dial's caps, the mode they imply — moves on the budget
    // STATE_DELTA the gateway republishes right behind this, so nothing here
    // paints a half-frame of its own. A rejected click (bad name, unreadable
    // file, a bar the engine kept) is the one case with nothing else to show
    // it, so it borrows the mode line — held in the model, because the budget
    // repaint right behind this answer would otherwise wipe it at once.
    model.dialNote = value.error || "";
    if (model.dialNote) el.trustMode.textContent = "dial: " + model.dialNote;
  } else if (ev.name === "subscription.saved") {
    // The budget frame behind it repaints the box; only a refusal needs saying.
    if (value.error) el.trustSubscription.textContent = "limit: " + value.error;
  } else if (ev.name === "cap.saved") {
    // Same shape as a dial click: the budget STATE_DELTA behind it repaints
    // the boxes off disk, so a refused number never sits in one looking saved.
    if (value.error) el.trustCapsNote.textContent = "cap: " + value.error;
  } else if (ev.name?.startsWith("layout.")) {
    // layout.js holds the document and every placement decision; this file
    // holds the socket. The frame crosses between them as an event rather
    // than as a second connection of its own, the way hai:note already does
    // in the other direction.
    document.dispatchEvent(new CustomEvent("hai:layout-answer", { detail: { name: ev.name, value } }));
  } else if (ev.name === "a2ui.panel") {
    model.panels.unshift(value);
    model.panels.length = Math.min(model.panels.length, MAX_PANELS);
    renderPanels();
    pushRow("panel", "panel", a2uiTitle(value), ev.timestamp);
  } else if (ev.name === "a2ui.page") {
    // A whole-page rewrite: the previous page is replaced outright, never merged.
    model.page = value;
    renderPage();
    pushRow("page", "page", a2uiTitle(value), ev.timestamp);
  } else if (ev.name === "held.answered") {
    if (value.error) {
      model.answering.forEach((id) => id.startsWith("held:") && model.answering.delete(id));
      renderApprovals();
      pushRow("error", "held message", value.error, ev.timestamp);
      return;
    }
    const id = `held:${value.terminal}`;
    model.approvals.delete(id);
    model.answering.delete(id);
    renderApprovals();
    // Not answered here: the dialog had already gone (answered in the pane,
    // or a newer one replaced it), so the terminal is where to look.
    if (!value.ok) window.openTerminal?.(value.terminal);
    fromTerminal(pushRow("approval", id, value.ok ? value.decision : "dialog gone, opened the terminal", ev.timestamp),
      value.terminal, ev.timestamp);
  } else if (ev.name === "approval.failed") {
    const id = approvalId(value);
    model.answering.delete(id);
    renderApprovals();
    approvalOutcome(id, id, "retry: " + (value.reason || "failed"), ev.timestamp, false);
  } else if (ev.name === "voice.toggle") {
    /* The global hotkey, arriving from the compositor by way of the gateway
       rather than as a key this page could see. Only a visible page answers:
       every attached body is asked, and a cockpit left open in a background
       tab must not start recording the room alongside the window in front. */
    if (document.visibilityState === "visible") microphone.toggle();
  } else if (ev.name === "voice.partial") {
    // The growing hypothesis, into the box the final text lands in — and onto
    // the said line under the face, in the same "Heard: …" words the accurate
    // one uses. One line that refreshes: the partial is what the box has so
    // far, the final overwrites it in place, and the owner reads the same spot
    // throughout rather than watching two of them disagree.
    if (typeof value.text === "string") {
      const prefix = voicePrefix || "";
      el.composeInput.value = prefix && value.text ? `${prefix} ${value.text}` : (value.text || prefix);
      if (value.text) showSaid(`Heard: ${value.text}`);
    }
  } else if (ev.name === "voice.transcript") {
    const prefix = voicePrefix || "";
    voicePrefix = null;
    if (value.error) {
      showSaid(`Could not transcribe that: ${value.error}`, true);
    } else if (value.text) {
      // Into the box and straight out as a turn: stopping the microphone is
      // the owner's send gesture, so nothing else has to be pressed. Whatever
      // was typed before the mic opened rides along in front of it.
      el.composeInput.value = prefix ? `${prefix} ${value.text}` : value.text;
      // No "Heard: …" line of its own: the words are a turn now, and the reply
      // streaming onto this same line is what the owner is waiting for.
      el.composeForm.requestSubmit();
    } else {
      showSaid("Heard nothing.");
    }
  } else if (ev.name === "voice.speaking") {
    /* The box is talking. `listen` is the gateway's open-mic setting: with it
       on the microphone opens by itself so talking over the reply is enough to
       cut it, and the first chunk of that recording is what stops the reply.
       Only a visible page, for the same reason the relayed hotkey checks. */
    showSaid(value.on ? "Speaking…" : "");
    // The music never plays under the box's voice (window/music.py's `hold`).
    window.webkit?.messageHandlers?.hai?.postMessage({ music: { hold: !!value.on } });
    setSpeaking(value.on);
    if (value.on && value.listen && !microphone.recording
        && document.visibilityState === "visible") {
      microphone.toggle();
    }
  } else if (ev.name === "notification.seen") {
    // One notice let go: its card clicked (key) or closed by its app (id).
    // "before" is only this page on screen, which is not having read a row.
    for (const li of el.stream.querySelectorAll(".kind-notice")) {
      // A daemon id counts from 1 again after a restart: only this run's rows carry it.
      if ((value.id && li._nid === value.id && li._thread === ev.threadId)
          || (value.key && li._key === value.key)
          || value.keys?.includes(li._key)) li.classList.add("seen");
    }
    showTopNotice();
  } else if (ev.name === "notification") {
    /* The engine's push channel: a message the system chose to send, rather
       than a reply to a turn. It reached this page already and matched no
       branch here, so it went nowhere — the dock is where it belongs. */
    // A summary that only repeats the app name ("Claude Code") says nothing
    // the label column doesn't already.
    const summary = value.summary === value.app && value.body ? "" : value.summary;
    const said = [summary, value.body].filter(Boolean).join(" — ");
    const rank = value.importance ?? 1;
    // An app that sends the same notice again (a device plugged, a site nagging
    // every second) gets one row, the newest, not one per send.
    const same = `${value.app || "hai"}\n${said}`;
    /* A run of notices from one sender (a messenger's summary is the person or
       the room) is one row, newest text first, until a notice from anyone else
       lands; the run's keys ride along so a click reads all of them. */
    const group = `${value.app || "hai"}\n${value.summary || ""}\n${value.terminal || ""}`;
    const run = lastNotice?.isConnected && lastNotice._group === group ? lastNotice : null;
    const bodies = run ? (run._bodies[0] === value.body ? run._bodies : [value.body, ...run._bodies]) : [value.body];
    const keys = run ? [...run._keys, ev.timestamp] : [ev.timestamp];
    run?.remove();
    for (const li of el.stream.querySelectorAll(".kind-notice")) if (li._same === same) li.remove();
    const shown = bodies.length > 1
      ? [summary && `${summary} ×${bodies.length}`, bodies.join("\n")].filter(Boolean).join(" — ") : said;
    const row = pushRow("notice", value.app || "hai", shown, ev.timestamp, undefined, rank);
    lastNotice = row;
    const sender = value.message ? "message" : value.terminal ? "terminal" : "notice";
    const tag = row.querySelector(".tag");
    row.dataset.notice = sender;
    tag.innerHTML = NOTICE_ICON[sender][1];
    // The icon stands for the app: its name is on hover (style.css hides the label).
    tag.title = `${NOTICE_ICON[sender][0]} from ${value.app || "hai"}, ${IMPORTANCE[rank] || rank}`;
    tag.setAttribute("aria-label", tag.title);
    countStream();
    // A run's row is never a repeat to drop: that would take its earlier messages with it.
    Object.assign(row, { _key: ev.timestamp, _keys: keys, _group: group, _bodies: bodies,
      _nid: value.id, _thread: ev.threadId, _same: bodies.length > 1 ? null : same,
      _at: ev.timestamp ? ev.timestamp * 1000 : Date.now(), _line: `${value.app || "hai"}: ${said}`,
      _quiet: !!value.quiet });
    fromTerminal(row, value.terminal, ev.timestamp);
    showTopNotice(!value.quiet && !row.classList.contains("seen"));
    /* Claude Code holding a peer session's message: a question with no hook
       behind it (terminal.HELD_TITLE), so the card is ours, keyed on the
       terminal, and the gateway answers it with keys into that pane. Only a
       traced terminal gets one — anywhere else there is no pane to answer. */
    if (value.terminal && value.app === "Claude Code" && String(value.body).includes(HELD_NOTICE)) {
      model.approvals.set(`held:${value.terminal}`, {
        action: "Held message from another session",
        payload: { agent: `Claude Code · ${value.terminal}` },
        detail: "Deliver it to that session's Claude?",
        held: value.terminal,
      });
      renderApprovals();
    }
    // What a double-click opens (the stream's dblclick handler), as the toast
    // beside the orb does: the terminal it was sent from, Messages on that
    // message, or else the app itself when it takes a click.
    if (value.terminal) row.title = `Double-click to open ${value.terminal}`;
    // A Messages notice from before routes were sent (9227d8c) opens Messages unchosen.
    if (value.cinny || value.app === "Messages") {
      row._cinny = value.cinny || "/home/";
      row.title = "Double-click to open in Messages";
    } else if (!value.terminal && value.action) {
      row._action = value.action;
      row.title = `Double-click to open ${value.app || "it"}`;
    } else if (!value.terminal && value.open) {
      row._open = value.open;
      row.title = "Double-click to open it";
    }
    if (row.title) row.classList.add("to-terminal");
  } else if (ev.name === "models.list") {
    // A refused pick answers on this same name with an error and no menu (private_async);
    // the menu that is drawn stays, and the gateway is asked what is actually live.
    if (value.error) {
      el.modelSelect.disabled = false;
      el.modelSelect.title = value.error;
      sendQuiet({ type: "models" });
    } else {
      model.models = value;
      renderModels();
    }
  } else if (ev.name === "session.list") {
    model.replaySessions = value.sessions || [];
    renderReplaySessions();
  } else if (ev.name === "session.replay") {
    loadReplay(value.sessionId, value.events || []);
  } else if (ev.name === "transcript.list") {
    model.history = value.sessions || [];
    renderHistory();
  } else if (ev.name === "transcript.deleted") {
    if (value.error) readerMessage(value.error);
    else {
      model.history = model.history.filter((s) => !(s.agent === value.agent && s.id === value.id));
      renderHistory();
    }
  } else if (ev.name === "transcript.read") {
    if (value.error) readerMessage(value.error);
    else {
      const host = openReader(value.title || value.id,
        `${value.agent} · ${shortProject(value.project)} · ${value.messages} messages`);
      renderTurns(host, value);
    }
  } else if (ev.name === "memory.opened") {
    // The opening happened on the desktop; only a failure has anything to show here.
    if (value.error) {
      const p = document.createElement("p");
      p.className = "empty err";
      p.textContent = value.error;
      $("board-memory")?.append(p);
    }
  } else if (ev.name === "library.index") {
    libraryIndex = value.error ? null : value;
    if (!value.error) docButtons(value);
    if (libraryWanted) {
      libraryWanted = false;
      if (value.error) readerMessage(value.error);
      else renderLibrary(openReader(LIBRARY_TITLE, LIBRARY_SUB), value, openGoverning, libraryTab);
    }
  } else if (ev.name === "library.file") {
    if (value.error) readerMessage(value.error);
    else {
      const host = openReader(value.title, value.path);
      const edit = () => {
        fileEditor = renderEditor(
          host,
          { text: value.text, max: value.max_chars, drift: value.drift, note: "The vault rulebook" },
          // The fact store merges against `base`: the engine writes it while this is open.
          (text) => send({ type: "library.save", id: value.id, text,
                           ...(value.id === "facts" && { base: value.text }) }),
        );
        readerBack(host, () => openLibrary(tabOf(value.id)));
      };
      // A file the prompt reads verbatim, or a config file, opens as its source;
      // everything else is read far more than written, so it renders and offers an Edit.
      if (value.max_chars || value.kind === "text") edit();
      else {
        // A page keeps its own layout: it was written as one, and the Markdown
        // renderer would only show its tags.
        if (value.kind === "html") renderDocPage(host, value.text);
        else renderMarkdown(host, value.text);
        readerBack(host, () => openLibrary(tabOf(value.id)), edit);
      }
    }
  } else if (ev.name === "library.saved") {
    // The save answers with the file as it now stands, so a refusal leaves the
    // owner's own text in the box to fix rather than throwing it away.
    if (!fileEditor) return;
    // What the personas line says is what each audience will actually be handed
    // on the next turn — the one part of a save nothing else on the page shows.
    fileEditor.done(value.error
      ? value.error
      : `Saved${value.id === "soul" ? " · rulebook mirrored to the vault" : ""}`
        + (value.personas ? ` · ${value.personas}` : "")
        + (value.commit ? " · committed"
          : value.not_committed ? ` · not committed: ${value.not_committed}` : ""));
  } else if (ev.name === "note.read") {
    if (value.error) readerMessage(value.error);
    else renderMarkdown(openReader(value.title, value.path, value.href), value.text);
  } else if (ev.name === "talk.list") {
    talkList(value);
  } else if (ev.name === "research.list") {
    researchList(value);
  } else if (ev.name === "research.read") {
    researchRead(value);
  } else if (ev.name === "research.started") {
    researchStarted(value);
  } else if (ev.name === "research.done") {
    researchDone(value);
  } else if (ev.name === "research.error") {
    researchError(value);
  } else if (ev.name === "coding.list") {
    codingList(value);
  } else if (ev.name === "coding.started") {
    codingStarted(value);
  } else if (ev.name === "coding.done") {
    codingDone(value);
  } else if (ev.name === "coding.error") {
    codingError(value);
  } else if (ev.name === "policy.read") {
    gateRead(value);
  } else if (ev.name === "dnd.read") {
    if (!value.error) renderDnd(value.on);
  } else if (ev.name === "shutdown.read") {
    renderShutdown(value);
  } else if (ev.name === "tailnet.read") {
    renderTailnet(value);
  } else if (ev.name === "setup.read") {
    model.setup = value;
    renderSetup();
  } else if (ev.name === "jobs.read") {
    jobsRead(value);
  } else if (ev.name === "jobs.saved") {
    jobsSaved(value);
  } else if (ev.name === "inbox.read") {
    inboxRead(value);
  } else if (ev.name === "inbox.opened") {
    inboxOpened(value);
  } else if (ev.name === "morning.read") {
    morningRead(value);
  } else if (ev.name === "calendars.list") {
    calendarsListed(value);
  } else if (ev.name === "prospects.read") {
    prospectsRead(value);
  } else if (ev.name === "prospects.sources" || ev.name === "prospects.log" || ev.name === "prospects.news" || ev.name === "prospects.calendar") {
    prospectsFrame(ev.name, value);
  } else if (ev.name === "brief.read") {
    briefRead(value);
  } else if (ev.name === "mail.ranked") {
    mailRanked(value);
  } else if (ev.name === "mail.connected") {
    mailConnected(value);
  } else if (ev.name === "work.read") {
    workRead(value);
  } else if (ev.name === "day.read") {
    dayRead(value);
  } else if (ev.name === "journal.saved") {
    journalSaved(value);
  } else if (ev.name === "memory.reviewed" || ev.name === "memory.archived") {
    memoryRead(value, ev.name === "memory.archived");
  } else if (ev.name === "proposals.listed") {
    proposalsRead(value);
  }
}

renderStrip();
renderSetup();
renderApprovals();
renderLedger();
renderSenses();
renderPanels();
renderPage();
renderReplaySessions();
renderHistory();
initTalk(sendQuiet);
initResearch(sendQuiet, a2uiNode);
initProspects(sendQuiet);
initCoder(sendQuiet);
initJobs(sendQuiet);
initInbox(sendQuiet);
initChat();
// Messages opened: the gateway lets the unread dot go (matrix_notify.py).
$("chat-toggle")?.addEventListener("click", () => sendQuiet({ type: "matrix.opened" }));
initGate(sendQuiet);
initMorning(sendQuiet);
initProposals(sendQuiet);
loadDoctor();
loadCatalog();
connect();
