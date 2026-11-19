/* avatar/link.js — the always-on window's own connection to the gateway.

   Until this file the avatar page had no transport at all: `state.js` maps
   AG-UI events onto the body, and in the cockpit `app.js` fed it, but the
   window on the desktop loaded this page on its own and nothing ever called
   `feedAvatarEvent`. The face on screen all day was reacting to nothing.

   Deliberately not the cockpit in a small window. That page is 284 KB of
   xterm.js, a 20 KB snapshot poll and twenty-eight panels of DOM, all of it
   loaded to show an orb, one line of text and an input box. This is the same
   socket, the same token and the same event vocabulary in about a hundred
   lines, and the heavy page stays where it is useful — one click away, at a
   size that can actually show it.

   The dock is always on screen: the closed window is an orb over the line
   saying what is running, the last thing said, and a row that takes a sentence
   typed or spoken. The cockpit is one click on the orb away, and is the only
   thing here that loads another page. */

import { createMicrophone } from "./mic.js";
import { noticeOpen } from "./state.js";
import { createLink } from "../gateway.js";

const qs = new URLSearchParams(location.search);
const GATEWAY = qs.get("gw") || "ws://127.0.0.1:18700";

const $ = (id) => document.getElementById(id);

const chat = [];
const MAX_CHAT = 40; // as the cockpit: the last messages a turn carries as context

/* What the box is doing, as a stack rather than a value: a tool call finishing
   reveals the step still running underneath, where a single slot would report
   an idle box the moment anything nested finished. Same derivation the
   cockpit's dock uses — nothing has to announce its own progress. */
const doing = [];

function showDoing() {
  const line = $("doing");
  if (!line) return;
  const top = doing[doing.length - 1];
  // Nothing running is not news: the orb is already drawing idle, and a line
  // saying so under it is the same fact twice in a window this small.
  line.hidden = !top;
  line.textContent = top ? top.label : "";
  line.classList.toggle("busy", Boolean(top));
}

function showSaid(text, notice = false) {
  const line = $("say");
  if (!line) return;
  line.textContent = text || "";
  line.classList.toggle("notice", notice);
}

/* The dot on the orb's ring is this window's whole health readout — the point of
   an always-on window is that the question "is my box fine" is answered without
   opening anything, so it answers the same three questions the cockpit's does:
   is the socket up, is every part wired, did install.sh ever finish here. Green
   is all three; amber is a box that is merely unfinished; red is something down.
   The words are the dot's tooltip, because there is no room here for a strip. */
let linkStatus = "connecting";
const impaired = new Map();   // part -> what impaired it, off STATE_SNAPSHOT/DELTA
let setupShort = null;        // installer steps still short, or null: never asked
let stale = false;            // the window says HEAD moved past what this page loaded

function setLink(status) {
  linkStatus = status;
  showLink();
}

function showLink() {
  const dot = $("link");
  if (!dot) return;
  const down = linkStatus !== "live" || impaired.size;
  // `connecting` keeps its own class: it is the one state that animates, and a
  // still amber dot would read as a box that is only unfinished.
  dot.className = linkStatus === "connecting" ? "connecting"
    : down ? "offline" : setupShort?.length ? "unfinished" : stale ? "stale" : "live";
  dot.title = [
    linkStatus === "live" ? "link live" : `link ${linkStatus}`,
    stale ? "newer code on disk: open and close the cockpit to load it" : null,
    impaired.size ? `impaired: ${[...impaired.keys()].join(", ")}` : "every part wired",
    setupShort === null ? null
      : setupShort.length ? `setup short: ${setupShort.map((s) => s.label).join(", ")}`
        : "install.sh has finished here",
  ].filter(Boolean).join(" · ");
}
// Called by the window each minute (hai_window.py tell_stale).
window.haiStale = (on) => { stale = !!on; showLink(); };

/* How tall the dock's own content is, told to the window so the closed window
   can grow for a card that is taller than the strip it was sized for. The page
   is the only side that knows: the dock's height is this file's own layout.
   Nothing but a number, and only while the window is closed — `hai_window.py`
   ignores it at any other level, and holds the last one it acted on: a page
   that keeps reporting the same height must not resize the window again, and
   the height it needs does not change just because the window resized. */
function reportDock() {
  const dock = $("dock");
  if (!dock) return;
  // The lowest child's bottom, not the dock's box or its `scrollHeight`: the
  // dock fills the window, so both are at least what it was given, and a window
  // grown for a long draft never shrank back once it was sent.
  let need = 0;
  for (const el of dock.children) need = Math.max(need, el.offsetTop + el.offsetHeight);
  need += parseFloat(getComputedStyle(dock).paddingBottom) || 0;
  // In device pixels, as every number sent to the window is: see `reportOrb`.
  // Rounded down: offsets are whole CSS pixels, and rounding a half up again
  // asks a dock that fits for one more pixel of window.
  window.webkit?.messageHandlers?.hai?.postMessage(
    { dock: Math.floor(need * devicePixelRatio) });
}

/* Approvals waiting on the owner, oldest first: the whole point of showing them
   here is that the cockpit is one click away and the orb is what is on screen,
   so a question raised while the window is closed has to be answerable without
   opening anything. Kept as a queue because a second one arriving must not
   overwrite the first, which would lose a question nobody ever answered. */
const asks = new Map();

/* What a parked row says it is. `/v1/approvals/pending` nests the interesting
   half — which agent, which tool, with what arguments — inside `payload`, and
   leaves `description` at the top as the sentence a queue with no UI would
   print; a row reaching this page some other way may carry them flat. Both are
   read, payload first, so the card names the tool rather than "action". */
function askLines(value) {
  const payload = value.payload || {};
  const what = payload.tool || value.tool || payload.action || value.action
    || value.capability || value.summary || value.description || "a tool call";
  const agent = payload.agent || value.agent || value.agent_name || "";
  const detail = payload.arguments ?? value.arguments ?? value.detail ?? value.reason;
  return {
    what: agent ? `${agent}: ${what}` : String(what),
    detail: typeof detail === "string" ? detail : (detail === undefined ? "" : JSON.stringify(detail)),
    // Who gets what, for a chat send: the arguments only name a text file.
    message: typeof payload.preview === "string" ? payload.preview : "",
  };
}

function showAsk() {
  const [id, value] = asks.entries().next().value || [];
  // To the window, which draws the question as a card in the notification
  // stack beside the orb — the one surface that reaches him while he is
  // working in another window entirely, with nothing to open first. Nothing
  // is drawn in the dock: a second copy of the question under the orb is the
  // same question twice, in the half of the screen he is not looking at.
  window.webkit?.messageHandlers?.hai?.postMessage(
    { ask: id ? { id, ...askLines(value), more: asks.size - 1 } : null });
  // For the checks: what the dock believes it is asking, without scraping
  // pixels — the same shape `#out` and `#toast-out` carry for the body.
  const out = $("ask-out");
  if (out) out.textContent = JSON.stringify({ waiting: asks.size, id: id || null, ...(id ? askLines(value) : {}) });
}

/* The window keeps this page loaded but hidden while the cockpit is open, and
   drops what a hidden page posts. It calls this when the orb comes back so the
   dock's height, the button over the orb and a waiting question are said again,
   and the music's state is asked for again: a state request posted while hidden
   was dropped too, and without one the button has nothing to show. */
/* The window's "mini orb" option: the dock is hidden, so the window sizes itself to the
   face and stops listening for the dock's height and the orb's edge. Switching it off
   says them again, which is what the resize event is for (reportOrb, reportHole). */
window.haiMini = (on) => {
  const was = document.documentElement.classList.contains("mini");
  document.documentElement.classList.toggle("mini", !!on);
  if (was && !on) { window.dispatchEvent(new Event("resize")); reportDock(); }
};
// This module can run after the load's FINISHED, whose haiMini call then found no
// handler: the window started small drew the dock and the corner buttons in it.
window.webkit?.messageHandlers?.hai?.postMessage({ window: { state: true } });

window.haiShown = () => {
  // The cockpit's #head-theme may have been flipped while this page was hidden,
  // and index.html reads it only at load: the orb kept the old theme until a restart.
  try {
    if (localStorage.getItem("hai-theme") === "light-blue") document.documentElement.dataset.theme = "light-blue";
    else delete document.documentElement.dataset.theme;
  } catch (_) { /* blocked storage: keep what load chose */ }
  reportDock(); reportHole(); showAsk();
  window.webkit?.messageHandlers?.hai?.postMessage({ music: { state: true } });
};

/* The answer leaves the way the cockpit's does — `{type: "approval"}` on the
   socket, posted to `/v1/approvals/{id}/...` by the gateway — so this page
   never holds the engine's key. A message is a denial that says what to do
   instead, which is the answer that is neither yes nor a dead end. */
function answerAsk(decision, message = "") {
  const id = asks.keys().next().value;
  if (!id) return;
  link.send({ type: "approval", id, decision, message });
  // Not dropped here: the card goes when the queue says the row is resolved,
  // so a POST that failed leaves the question on screen instead of losing it.
}

/* The notices he has not seen, for the orange line under the orb: the most
   personal one (translate.importance), the newer of two equals, from the last
   twelve hours. The cockpit coming on screen clears them all and a click on
   one clears that one (gateway.notice_seen), so the line holds what was missed
   while he was away from it — replayed on reconnect, so a reload keeps it. */
const NOTICE_HOLD_S = 12 * 3600;
let notices = [];

function showNotice() {
  const line = $("notice");
  if (!line) return;
  const now = Date.now() / 1000;
  notices = notices.filter((n) => now - n.key < NOTICE_HOLD_S);
  const top = notices.reduce((a, n) => (!a || n.rank >= a.rank ? n : a), null);
  line.textContent = top ? top.text : "";
  line.onclick = top ? () => clickNotice(top.open, top.terminal) : null;
}

/* A notice clicked, on its toast or on the line: a terminal's opens that terminal;
   anything else is seen (and its app's default action taken), and a Messages
   notice opens the cockpit's Messages on it, and one with a web link (a calendar
   reminder) opens it in the browser. Only the window can grow into the
   cockpit, so the opening is handed to it; a plain browser has none to hand to. */
function clickNotice(open, terminal) {
  const hai = window.webkit?.messageHandlers?.hai;
  if (terminal && hai) return hai.postMessage({ terminal });
  openNotice(open);
  if (open?.cinny && hai) hai.postMessage({ messages: open.cinny });
  if (open?.url) window.open(open.url, "_blank", "noopener");
}

function openNotice(notice) {
  if (!notice) return;
  notices = notices.filter((n) => n.key !== notice.key);
  showNotice();
  link.send({ type: "notification.open", key: notice.key, id: notice.id });
}

/* The reply as it streams. Kept per message id because the gateway echoes the
   owner's own turn back on its own id, and the two must not overwrite each
   other's text mid-sentence. */
const said = new Map();
const roles = new Map(); // message id -> user | assistant, for the history fold

function handle(ev) {
  switch (ev.type) {
    case "RUN_STARTED":
      if (!doing.some((d) => d.key === `run:${ev.runId}`)) doing.push({ key: `run:${ev.runId}`, label: "thinking" });
      showDoing();
      break;
    case "RUN_FINISHED":
    case "RUN_ERROR":
      drop(`run:${ev.runId}`);
      break;
    case "STEP_STARTED":
      doing.push({ key: `step:${ev.stepName}`, label: ev.stepName });
      showDoing();
      break;
    case "STEP_FINISHED":
      drop(`step:${ev.stepName}`);
      break;
    case "TOOL_CALL_START":
      doing.push({ key: `tool:${ev.toolCallId}`, label: ev.toolCallName || "a tool" });
      showDoing();
      // The reply's text so far narrated this step, not the answer (state.py drop_narration):
      // off the line and out of the history the next turn sends.
      for (const [id, role] of roles) {
        if (role === "assistant" && said.get(id)) said.set(id, "");
      }
      break;
    case "TOOL_CALL_END":
    case "TOOL_CALL_RESULT":
      drop(`tool:${ev.toolCallId}`);
      break;
    // What is impaired, the two ways the gateway says it: the whole map on
    // connect, one path per part after that (`translate.py::_impaired`). Only
    // /impaired is read — the rest of the state is the cockpit's business.
    case "STATE_SNAPSHOT":
      // What is running is what the snapshot says: a RUN_FINISHED missed offline would pin the
      // dock busy. A RUN_STARTED the replay drops as drawn is put back here, never doubled below.
      doing.length = 0;
      for (const [id, row] of Object.entries(ev.snapshot?.activity || {})) {
        if (row.activityType === "run" && row.status === "running") doing.push({ key: `run:${id}`, label: "thinking" });
      }
      showDoing();
      impaired.clear();
      for (const [part, why] of Object.entries(ev.snapshot?.impaired || {})) impaired.set(part, why);
      showLink();
      // voice.speaking is never replayed: a page opened mid-reply (the cockpit
      // shrunk to the orb) learns it here, or its stop button would be missing.
      speaking = ev.snapshot?.avatar?.mode === "speaking";
      showHush();
      break;
    case "STATE_DELTA":
      for (const op of ev.delta || []) {
        const part = String(op.path || "").match(/^\/impaired\/(.+)$/)?.[1];
        if (!part) continue;
        if (op.op === "remove") impaired.delete(part);
        else impaired.set(part.replace(/~1/g, "/").replace(/~0/g, "~"), op.value);
      }
      showLink();
      break;
    case "TEXT_MESSAGE_START":
      said.set(ev.messageId, "");
      roles.set(ev.messageId, ev.role === "user" ? "user" : "assistant");
      break;
    case "TEXT_MESSAGE_CONTENT": {
      const text = (said.get(ev.messageId) || "") + (ev.delta || "");
      // Kept for the history, never drawn under the orb: the finished answer comes back as a
      // notice (gateway `_announce_reply`), with a card and a read state.
      said.set(ev.messageId, text);
      break;
    }
    case "TEXT_MESSAGE_END":
      // Fold the finished message into the history by role, as the cockpit does; a replayed
      // one is already in the MESSAGES_SNAPSHOT before it. The entries go so `said` stays small.
      if (said.has(ev.messageId) && !ev.replay) {
        chat.push({ role: roles.get(ev.messageId), content: said.get(ev.messageId) });
        chat.splice(0, chat.length - MAX_CHAT);
      }
      said.delete(ev.messageId);
      roles.delete(ev.messageId);
      break;
    case "MESSAGES_SNAPSHOT":
      chat.splice(0, chat.length, ...(ev.messages || []).slice(-MAX_CHAT).map((m) => ({ role: m.role, content: m.content })));
      break;
    case "dnd":
      showDnd(ev.on);
      break;
    case "CUSTOM":
      // A notification is the system addressing its owner, so it belongs on
      // the same line as a reply, marked — the toast says it once and goes.
      if (ev.name === "setup.read") {
        const value = ev.value || {};
        setupShort = value.error ? null : (value.steps || []).filter((s) => !s.ok);
        showLink();
      }
      else if (ev.name === "dnd.read") {
        if (!(ev.value || {}).error) showDnd(ev.value.on);
      } else if (ev.name === "notification") {
        const v = ev.value || {};
        if (v.quiet) return; // no orange line under the orb
        const said = [v.summary === v.app && v.body ? "" : v.summary, v.body].filter(Boolean).join(" — ");
        const text = `${v.app || "hai"}: ${said}`;
        // The same notice sent again is one notice, the newest (as the cockpit's row).
        notices = notices.filter((n) => n.text !== text);
        notices.push({ key: ev.timestamp, rank: v.importance ?? 1, nid: v.id, thread: ev.threadId,
                       text, open: noticeOpen(ev), terminal: v.terminal || "" });
        showNotice();
      } else if (ev.name === "notification.seen") {
        const v = ev.value || {};
        notices = notices.filter((n) => (v.before ? n.key > v.before
          : v.id ? n.nid !== v.id || n.thread !== ev.threadId
          : v.keys ? !v.keys.includes(n.key) : n.key !== v.key));
        showNotice();
      }
      // A question waiting on him stays on the card until it is answered —
      // anywhere: the cockpit, the terminal the agent is in, or this card.
      else if (ev.name === "approval.requested") {
        const value = ev.value || {};
        asks.set(String(value.id ?? value.action_id ?? value.approval_id ?? ""), value);
        showAsk();
      } else if (ev.name === "approval.resolved") {
        const value = ev.value || {};
        asks.delete(String(value.id ?? value.action_id ?? value.approval_id ?? ""));
        showAsk();
      } else if (ev.name === "approval.failed") {
        // The answer never landed upstream, so the question is still open.
        showAsk();
        showSaid(`approval not recorded: ${(ev.value || {}).reason || "unknown"}`, true);
      }
      // The growing hypothesis while he is still speaking, in the same box
      // the final transcript lands in — never on the status line beside it.
      else if (ev.name === "voice.partial") heardPartial(ev.value || {});
      // A transcript lands in the box and leaves as a turn at once: stopping
      // the microphone is the send gesture.
      else if (ev.name === "voice.transcript") heard(ev.value || {});
      // The global hotkey, relayed by the gateway because the key was pressed
      // with some other window in front. Only a visible page answers it.
      else if (ev.name === "voice.toggle" && document.visibilityState === "visible") {
        if (toggleMicrophone) toggleMicrophone();
      }
      // The box talking. With the gateway's open-mic setting on it also opens
      // the microphone, so talking over the reply cuts it off; the recording's
      // first chunk is what stops it.
      else if (ev.name === "voice.speaking") spoke(ev.value || {});
      else if (ev.name === "sense.listening") serviceListening(ev.value || {});
      break;
    default:
      break;
  }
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

// Whatever was already in the compose box when the mic opened, frozen there
// so a growing partial — and then the final transcript — is appended after
// it rather than after its own last partial, which would double it up.
let voicePrefix = null;
//: The box as it was when the wake word's service began recording (`serviceListening`).
let wakeDraft = null;
/* The page's microphone, reachable from the socket handler: the global hotkey
   arrives as an event rather than as a key, and `handle` is not inside the
   block that builds the recorder. Null wherever there is no microphone to
   open, which is every browser without capture permission. */
let toggleMicrophone = null;
/* The compose row's own send, reachable from the socket handler for the same
   reason: a finished transcript leaves as a turn, and `attachLink` is where
   the box and the socket are both in scope. */
let sendCompose = null;
//: Whether the page is recording right now — the open-mic branch must not open a
//: microphone that is already open.
let recording = null;

function heardPartial(value) {
  const input = $("compose-input");
  const prefix = voicePrefix ?? wakeDraft;
  if (!input || typeof value.text !== "string" || prefix === null) return;
  input.value = prefix && value.text ? `${prefix} ${value.text}` : (value.text || prefix);
  input.dispatchEvent(new Event("input"));
}

/* The wake word's service recording (hai-os D.145): it has no page, so the gateway
   says when it records, and the mic lights as if this page were. A recording of
   this page's own already lit it. */
function serviceListening(value) {
  const mic = $("mic");
  if (!mic || (recording && recording())) return;
  mic.classList.toggle("recording", !!value.active);
  showSaid(value.active ? "listening…" : "");
  // Its words grow in the box as this page's own would; the question goes out without
  // it (the gateway asks), so the box gets back whatever was typed there before.
  const input = $("compose-input");
  if (!input) return;
  if (value.active) wakeDraft ??= input.value;
  else if (wakeDraft !== null) {
    input.value = wakeDraft;
    input.dispatchEvent(new Event("input"));
    wakeDraft = null;
  }
}

function heard(value) {
  const input = $("compose-input");
  const mic = $("mic");
  const prefix = voicePrefix || "";
  voicePrefix = null;
  if (mic) mic.disabled = false;
  if (value.error) return showSaid(`could not transcribe that: ${value.error}`, true);
  if (!value.text) return showSaid("heard nothing", true);
  if (!input) return;
  input.value = prefix ? `${prefix} ${value.text}` : value.text;
  input.dispatchEvent(new Event("input"));
  // Stopping the microphone is the send: the transcript goes out as a turn
  // rather than waiting for Enter on a box the owner is not looking at.
  if (sendCompose) sendCompose();
  else input.focus();
  // No "heard: …" line: the words are in the box, which is the same words twice
  // in a window this small.
  showSaid("");
}

function spoke(value) {
  showSaid(value.on ? "speaking…" : "");
  speaking = !!value.on;
  // The music never plays under the box's voice (window/music.py's `hold`).
  window.webkit?.messageHandlers?.hai?.postMessage({ music: { hold: speaking } });
  showHush();
  if (!value.on || !value.listen || !toggleMicrophone) return;
  if (recording && recording()) return;
  if (document.visibilityState !== "visible") return;
  toggleMicrophone();
}

/* The button above the microphone: a stop square while the box is talking,
   otherwise play/pause for the window's music. It shows as soon as the
   window reports a player (`haiMusic`), even one that has played nothing
   since it started: play then starts the hour's track (`firstTrack`). */
let speaking = false;
let music = null;

function showHush() {
  const button = $("hush");
  if (!button) return;
  const act = speaking ? "stop" : music ? (music.playing ? "pause" : "play") : "";
  button.hidden = !act;
  button.dataset.act = act;
  const label = { stop: "Stop talking", pause: "Pause the music", play: "Play the music" }[act] || "";
  button.title = label;
  button.setAttribute("aria-label", label);
  reportHole();
}

/* The buttons sit over the orb, where every press is the window's "open the
   cockpit": the window leaves these rectangles to the page. Device pixels, as
   `orb` below. A message on mousedown instead arrived after a quick click's
   release, which had already opened the cockpit. */
function reportHole() {
  const rects = ["hush", "dnd"].map($).filter((b) => b && !b.hidden)
    .map((b) => b.getBoundingClientRect())
    .map((r) => [r.left, r.top, r.width, r.height].map((v) => Math.round(v * devicePixelRatio)));
  window.webkit?.messageHandlers?.hai?.postMessage({ hole: rects });
}

/* Do not disturb, as the cockpit's #head-dnd: the gateway keeps the switch
   (dnd.py) and says it on connect only while it is on, so a page assumes off. */
function showDnd(on) {
  const button = $("dnd");
  if (!button) return;
  button.classList.toggle("on", !!on);
  button.setAttribute("aria-pressed", String(!!on));
  button.title = on ? "Do not disturb is on: click to allow popups again"
    : "Do not disturb: no popups, no orange line";
}

function hush() {
  if (speaking) {
    if (link.isOpen()) {
      link.send({ type: "voice.hush" });
    }
  } else if (music) {
    window.webkit?.messageHandlers?.hai?.postMessage(
      { music: music.playing ? { pause: true } : { play: music.src || firstTrack() } });
  }
}

// The Morning page's day and evening tracks (`cockpit/morning.js` TRACKS),
// split at its 17:00 to 04:00 evening.
function firstTrack() {
  const h = new Date().getHours();
  return h >= 17 || h < 4 ? "music/research.mp3" : "music/morning.mp3";
}

function drop(key) {
  const i = doing.findIndex((d) => d.key === key);
  if (i >= 0) doing.splice(i, 1);
  showDoing();
}

const link = createLink({
  url: GATEWAY,
  // In the window the token is `window.haiToken`, kept out of the URL (hai_window.token_script).
  token: () => window.haiToken || qs.get("token") || "",
  onStatus: setLink,
  // One entry point: `attachLink` chains this file's own handler onto the
  // body's, so a scripted check feeding `feedAvatarEvent` drives the dock too.
  onEvent: (ev) => {
    if (typeof window.feedAvatarEvent === "function") window.feedAvatarEvent(ev);
    else handle(ev);
  },
  onOpen: () => {
    showDnd(false);
    // Whether install.sh ever finished here: the third fact the dot is, and the
    // only one that does not arrive on its own. Asked on every reconnect, and
    // on the timer below.
    link.send({ type: "setup" });
  },
});
// A run of the installer need not restart hai-surface (git_sync restarts only
// what changed), so the socket survives it and the dot kept the answer from
// before the run. The check only reads files, so asking each minute is cheap.
setInterval(() => link.send({ type: "setup" }), 60000);

/* Typed or spoken, a turn leaves by the same door. No local echo: the gateway
   sends the owner's own turn back as TEXT_MESSAGE_*, and drawing it here too
   would show it twice. */
function say(text) {
  if (!text || !link.isOpen()) return false;
  // Not pushed: the gateway's echo of this turn is folded in on its TEXT_MESSAGE_END.
  link.send({ type: "chat", messages: [...chat, { role: "user", content: text }] });
  return true;
}

export function attachLink() {
  const form = $("compose");
  const input = $("compose-input");
  if (form && input) {
    // The box grows with what is in it, up to the CSS cap, then scrolls.
    // `scrollHeight` already holds the padding, so the height is set as a
    // border box (index.html) with the border added back — a content-box
    // height of `scrollHeight` counted the padding twice, as empty space
    // under the first line.
    const grow = () => {
      input.style.height = "auto";
      input.style.height = `${input.scrollHeight + input.offsetHeight - input.clientHeight}px`;
    };
    const send = () => {
      if (!say(input.value.trim())) return;
      input.value = "";
      grow();
    };
    form.onsubmit = (e) => { e.preventDefault(); send(); };
    sendCompose = send;
    // Enter sends, shift-Enter is a new line: a textarea is here to grow, not
    // to make the owner reach for a button that is no longer on the row.
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
    });
    input.addEventListener("input", grow);
    grow();
  }
  /* Speak instead of typing, over the same socket and through the same shared
     recorder as the cockpit (mic.js). Shown only where there is a microphone
     to open: a browser with no capture permission, and the checks, get none. */
  const mic = $("mic");
  if (mic && navigator.mediaDevices?.getUserMedia) {
    const microphone = createMicrophone({
      send: (message) => {
        if (!link.send(message)) return false;
        return true;
      },
      report: (state, detail) => {
        mic.classList.toggle("recording", state === "recording");
        mic.disabled = state === "sending";
        if (state === "recording") {
          voicePrefix = input ? input.value : "";
          showSaid("listening…");
        } else if (state === "sending") showSaid("transcribing…");
        else if (state === "error") showSaid(detail, true);
      },
    });
    mic.hidden = false;
    mic.onclick = () => microphone.toggle();
    toggleMicrophone = () => microphone.toggle();
    recording = () => microphone.recording;
    /* F10 starts and stops it without the pointer, the compose box included —
       the same key the cockpit takes, so the gesture is one gesture whichever
       of the two windows has focus. Consumed, always: WebKitGTK hands a key
       the page did not use back to the toplevel, and a press arriving twice
       would start the recorder and stop it again. */
    document.addEventListener("keydown", (e) => {
      if (e.key !== "F10" || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
      e.preventDefault();
      microphone.toggle();
    });
  }
  /* Where the orb ends, so the window knows which clicks are "grow me" and
     which belong to the form underneath. In device pixels: the window
     measures in its own, and only this side knows how many of those a CSS
     pixel is (1.875 on an X screen at 180 dpi, where the window's is 1).
     Reported rather than duplicated: the height is a CSS rule in this file's
     own page, and a copy of it in the window would go stale the first time the
     layout moves.
     The dock's own top, not the canvas's bottom: the label's line is pulled up
     over the ring's glow, so the canvas ends below it, and reporting that would
     hand the window every click on the microphone sitting there. */
  const orb = document.getElementById("status");
  const reportOrb = () => window.webkit?.messageHandlers?.hai?.postMessage(
    { orb: Math.round(orb.getBoundingClientRect().top * devicePixelRatio) });
  if (orb && window.webkit?.messageHandlers?.hai) {
    reportOrb();
    window.addEventListener("resize", reportOrb);
  }
  // A page loaded into a window that is already the wrong height for it — the
  // window resets to the closed size on every collapse — says so once itself,
  // and again whenever a line of the dock changes height: the draft growing a
  // line, a reply landing, a running task's line appearing. The window grows
  // as the chat does and shrinks back when it is sent.
  const dockLines = new ResizeObserver(reportDock);
  for (const el of $("dock")?.children || []) dockLines.observe(el);
  // The orb is a handle the window already knows about; the dock's own text is
  // one it does not, which is what makes the closed window draggable by all of
  // itself rather than by its top half.
  dragRegion($("dock"));
  const hushButton = $("hush");
  if (hushButton) {
    hushButton.onclick = hush;
    window.addEventListener("resize", reportHole);
    reportHole();
    window.haiMusic = (state) => { music = state; showHush(); };
    window.webkit?.messageHandlers?.hai?.postMessage({ music: { state: true } });
  }
  const dndButton = $("dnd");
  if (dndButton) {
    dndButton.onclick = () => {
      if (link.isOpen()) {
        link.send({ type: "dnd.set", on: !dndButton.classList.contains("on") });
      }
    };
  }
  showDoing();
  showAsk();
  // Only with something to connect *with*: the checks drive this page from
  // `?events=` and there is no gateway behind them, so a page opened without
  // credentials must not sit retrying a socket that will never answer.
  if (window.haiToken || qs.has("token") || qs.has("gw")) link.connect();
  else setLink("offline");
  // Everything the body is fed reaches the dock too, in one place: the socket
  // above, and a scripted `?events=` check, both go through this one function.
  const body = window.feedAvatarEvent;
  window.feedAvatarEvent = (ev) => { body?.(ev); handle(ev); };
  // The window's own popup answers through the page, so the socket and the
  // answer's shape stay in one file and the popup holds no credentials.
  window.answerAsk = answerAsk;
  window.openNotice = openNotice;
  window.clickNotice = clickNotice;
  // For the checks: what the window believes, without scraping its pixels.
  window.__link = { doing, said, asks, socket: link.socket, feed: handle, setLink };
}
