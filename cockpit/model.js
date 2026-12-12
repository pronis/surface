/* What the cockpit's panels share: the query parameters, the limits, the page's
   elements (`el`), the state they all draw from (`model`) and the small helpers
   several of them use. Nothing here talks to the socket or draws a panel. */

import { NAME } from "./name.js";

export const qs = new URLSearchParams(location.search);
export const GATEWAY = qs.get("gw") || "ws://127.0.0.1:18700";
export const DOCTOR = qs.get("doctor") || "data/doctor.json";
export const CATALOG = qs.get("catalog") || "a2ui-catalog.json";
export const PREVIEW = 140;
// A closed activity row holds this much of its text (one line shows of it);
// clicking the row shows the rest, wrapped.
export const ROW_CAP = 300;
export const MAX_ROWS = 300;
export const MAX_SENSES = 50;
export const MAX_RUNS = 200;
export const MAX_CHAT = 40; // messages a turn carries as context; the gateway's snapshot is the whole transcript
export const STOPPED_REPLY = "(stopped before answering)"; // what a reply stopped before its first word tells the model
export const MAX_PANELS = 20;
export const OK_STATUS = ["ok", "pass", "up", "green", "healthy", "wired"];

export const $ = (id) => document.getElementById(id);
export const el = { strip: $("strip"), setup: $("setup"), stream: $("stream"), streamCount: $("stream-count"),
  approvals: $("approvals"), approvalsCount: $("approvals-count"), ledger: $("ledger-body"),
  approvalNotices: $("approval-notices"),
  tokens: $("total-tokens"), cost: $("total-cost"), link: $("link"),
  senses: $("senses-body"), sensesCount: $("senses-count"),
  sensesDrops: $("senses-drops"),
  panels: $("panels"), panelsCount: $("panels-count"),
  replaySession: $("replay-session"), replayLoad: $("replay-load"),
  replayScrubber: $("replay-scrubber"), replayPosition: $("replay-position"),
  replayEvent: $("replay-event"),
  history: $("history"), historyCount: $("history-count"), historyOrder: $("history-order"), historyDetails: $("history-details"),
  transcript: $("transcript"), composeForm: $("compose-form"), composeInput: $("compose-input"),
  composeSend: $("compose-send"), composeStopResearch: $("compose-stop-research"), researchStop: $("research-stop"),
  composeMic: $("compose-mic"), composeMode: $("compose-mode"), composeThink: $("compose-think"), composeVoice: $("compose-voice"), composeTools: $("compose-tools"), composeToolsMenu: $("compose-tools-menu"), composeToolsList: $("compose-tools-list"), composeWake: $("compose-wake"), composeWakeEdit: $("compose-wake-edit"), composeWakePhrase: $("compose-wake-phrase"), talkFresh: $("talk-fresh"), headMic: $("head-mic"), headEdit: $("head-edit"),
  modelSelect: $("model-select"), gpuDot: $("gpu-dot"),
  headDnd: $("head-dnd"), headPower: $("head-power"), headPowerLabel: $("head-power-label"),
  timeAt: $("time-at"), timeWake: $("time-wake"), timeNote: $("time-note"),
  timeSoft: $("time-soft"), timeSoftRow: $("time-soft-row"),
  timeStatus: $("time-status"), timesToggle: $("head-times-toggle"),
  dockDoing: $("dock-doing"), dockSay: $("dock-say"),
  page: $("page"),
  trustDial: $("trust-dial"), trustBar: $("trust-bar"), trustFill: $("trust-fill"),
  trustSoft: $("trust-soft"), trustTokens: $("trust-tokens"), trustMode: $("trust-mode"),
  trustCloud: $("trust-cloud"), trustRuns: $("trust-runs"),
  trustAgents: $("trust-agents"),
  trustSpend: $("trust-spend"), trustCaps: $("trust-caps"),
  trustMonth: $("trust-month"), trustMonthBar: $("trust-month-bar"), trustMonthFill: $("trust-month-fill"), trustSubscription: $("trust-subscription"),
  trustSubLimit: $("trust-sub-limit"), trustSharing: $("trust-sharing"),
  trustPrivacy: $("trust-privacy"), trustPrivacyNote: $("trust-privacy-note") };

export const model = {
  state: { avatar: { mode: "idle" }, impaired: {}, activity: {} },
  picked: "",            // the face picked on this box, "" for none (header.js); it names the page
  viewing: null,         // the talk on screen when it is not the live one (talk.js)
  liveTalk: null,        // the live talk's id, from the last talk.list (talk.js)
  addonsOn: null,        // the addon ids switched on, from the last addons.read (marketplace.js); null until read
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
  setupRunning: false, // the launcher key of the run pressed ("install" or "update"), its tab not yet ended (setup.js)
  setupCut: false,     // that tab closed before it ended: the card says so in amber
  setupRan: null,      // which run's end the pending re-check answers: "install.sh", "Update" or "companions.sh" (the gateway's background run)
  dialNote: "",       // a dial click the box refused or only half made
  capNote: "",        // a cap the box refused (trust.js)
  // The three facts the title's dot is: what the socket is, what is impaired,
  // which installer steps are short. Derived, kept here so renderLight() reads
  // them without re-deriving what the two renderers above already have.
  impaired: [],
  // Optional programs never installed (the doctor's `missing`): amber, never red.
  missing: [],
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
  historyOrder: "used",  // then "started", then "saved": the button beside the count cycles them
  historyShown: "",      // the order `history` was listed in; another than historyOrder while an answer is awaited
  saved: new Set(),      // session ids saved for later (transcripts.py saved-sessions.json)
  replaySessions: [],    // R8: past sessions the gateway's log can replay
  replayEvents: [],      // the loaded session's full logged sequence
  chatMessages: [],      // {role, content} sent back on the next turn, for context
  models: null,          // what may answer: local GGUFs, cloud routes, and the pick
};

// Diagnostics/test hook, same spirit as the avatar's window.__avatar: read-only
// access to client state from outside, for the gate's browser to assert on.
window.__cockpit = model;

export const text = (v) => (typeof v === "string" ? v : v === undefined ? "" : JSON.stringify(v));
export const clip = (v, cap = PREVIEW) => { const s = text(v); return s.length > cap ? s.slice(0, cap) + "…" : s; };
// The themes the window menu offers, in order, the first the default. A theme is a token
// block, html[data-theme="<id>"] in style.css, and its light mode a second one under
// html[data-mode="light"][data-theme="<id>"]; data-mode is absent in dark. Default's dark block is :root.
// `swatch` (dark) and `light` are its icon there: the ground, then its two signature colours,
// copied from those blocks (a change to a block's colours changes these too).
// shortcut: the orb (avatar/body.js, avatar/index.html) and the window's notice cards
// (window/cards.py) have one light tone for every theme, so a light theme far from it needs its own there.
export const THEMES = [
  { id: "default", name: "Default", swatch: ["#161c24", "#00e5cc", "#94a1ad"], light: ["#dbe8f5", "#60a5fa", "#16324a"] },
  { id: "synthwave", name: "Synthwave", swatch: ["#1a0f2b", "#ff2ec4", "#00f0ff"], light: ["#ecdcf6", "#d6109a", "#0a6f85"] },
  { id: "cyberpunk", name: "Cyberpunk", swatch: ["#0b1618", "#00f0a0", "#8cff3c"], light: ["#d8ede3", "#00a070", "#16a34a"] },
  { id: "pronis", name: NAME, swatch: ["#121a30", "#d4af5f", "#7fd8c8"], light: ["#dfe3ee", "#a8842f", "#1f3f8f"] },
  { id: "aips", name: "AIPS", swatch: ["#1f160f", "#c48c5a", "#ff5a4a"], light: ["#e9dcc8", "#8a5a2f", "#b42318"] },
];

// The face picked on this box names the cockpit (header.js): the wordmark, the page title and the
// link's tooltip (health.js), whose first lines spell the name's letters. A face with no name of its
// own, or no pick at all (a new box, a browser tab), keeps the system's name.
const PERSONAS = {
  classic: { name: "Jarvis", letters: "Journal, Agenda, Reasoning,\nVoice, Insight, Services" },
  axela: { name: "Axela", letters: "Abliterated, Xenial,\nEloquent, Liberated Assistant" },
  lantern: { name: "Lantern", letters: "Local Assistant: Notes, Tasks,\nErrands, Reminders, News" },
  ape: { name: "AIPS", letters: "Augmented Insight\nPersonal System" },
};
export const persona = (face) => PERSONAS[face]
  || { name: NAME, letters: "Personal Reasoning Orchestrator:\nNotices, Interprets, Serves" };

export const clock = (ts) => new Date((ts || Date.now() / 1000) * 1000)
  .toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });

export function node(tag, cls, txt) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (txt !== undefined) n.textContent = txt;
  return n;
}

/* The clipboard, inside the click that asked for it: the async API first, a
   hidden textarea and execCommand where it is missing or refused. `failed` runs
   when neither copied. */
function fallbackCopy(text) {
  const area = node("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  area.style.pointerEvents = "none";
  document.body.append(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  area.remove();
  return ok;
}

export function copyText(text, failed) {
  try {
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(text).catch(() => { if (!fallbackCopy(text)) failed(); });
      return;
    }
  } catch { /* fall through to the textarea */ }
  if (!fallbackCopy(text)) failed();
}

/** JSON Patch (RFC 6902) add/replace/remove — the subset STATE_DELTA carries. */
export function applyPatch(target, patch) {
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

export function tokensOf(result) {
  const t = result.tokens ?? result.usage;
  if (typeof t === "number") return t;
  if (t && typeof t === "object") {
    const summed = (t.prompt_tokens || 0) + (t.completion_tokens || 0);
    return t.total_tokens ?? t.total ?? (summed || null);
  }
  return null;
}

export const svg = (d) => `<svg viewBox="0 0 16 16" width="1em" height="1em" fill="none" stroke="currentColor"`
  + ` stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="${d}"/></svg>`;
