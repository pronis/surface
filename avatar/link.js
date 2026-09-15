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

const qs = new URLSearchParams(location.search);
const GATEWAY = qs.get("gw") || "ws://127.0.0.1:18700";
const RETRY_MAX = 10000;

const $ = (id) => document.getElementById(id);

let socket = null;
let backoff = 500;
const chat = [];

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

function setLink(status) {
  const dot = $("link");
  if (dot) dot.className = status;
}

/* The reply as it streams. Kept per message id because the gateway echoes the
   owner's own turn back on its own id, and the two must not overwrite each
   other's text mid-sentence. */
const said = new Map();

function handle(ev) {
  switch (ev.type) {
    case "RUN_STARTED":
      doing.push({ key: `run:${ev.runId}`, label: "thinking" });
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
      break;
    case "TOOL_CALL_END":
    case "TOOL_CALL_RESULT":
      drop(`tool:${ev.toolCallId}`);
      break;
    case "TEXT_MESSAGE_START":
      said.set(ev.messageId, "");
      break;
    case "TEXT_MESSAGE_CONTENT": {
      const text = (said.get(ev.messageId) || "") + (ev.delta || "");
      said.set(ev.messageId, text);
      showSaid(text);
      break;
    }
    case "CUSTOM":
      // A notification is the system addressing its owner, so it belongs on
      // the same line as a reply, marked — the toast says it once and goes.
      if (ev.name === "notification") showSaid((ev.value || {}).summary || "", true);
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
  if (!input || typeof value.text !== "string") return;
  const prefix = voicePrefix || "";
  input.value = prefix && value.text ? `${prefix} ${value.text}` : (value.text || prefix);
  input.dispatchEvent(new Event("input"));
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
  if (!value.on || !value.listen || !toggleMicrophone) return;
  if (recording && recording()) return;
  if (document.visibilityState !== "visible") return;
  toggleMicrophone();
}

function drop(key) {
  const i = doing.findIndex((d) => d.key === key);
  if (i >= 0) doing.splice(i, 1);
  showDoing();
}

function connect() {
  setLink("connecting");
  socket = new WebSocket(GATEWAY);
  socket.onopen = () => {
    // A browser cannot set a header on a WebSocket, so the token goes as the
    // first frame — the form the gateway accepts for exactly this reason.
    socket.send(JSON.stringify({ token: qs.get("token") || "" }));
    setLink("live");
    backoff = 500;
  };
  socket.onmessage = (m) => {
    let ev;
    try { ev = JSON.parse(m.data); } catch { return; }
    if (typeof window.feedAvatarEvent === "function") window.feedAvatarEvent(ev);
    handle(ev);
  };
  socket.onclose = (e) => {
    setLink(e.code === 1008 ? "unauthorized" : "offline");
    // 1008 is the gateway refusing the token: retrying cannot fix a wrong
    // secret, and a window reconnecting forever hides that it is wrong.
    if (e.code === 1008) return;
    backoff = Math.min(backoff * 2, RETRY_MAX);
    setTimeout(connect, backoff);
  };
  socket.onerror = () => socket.close();
}

/* Typed or spoken, a turn leaves by the same door. No local echo: the gateway
   sends the owner's own turn back as TEXT_MESSAGE_*, and drawing it here too
   would show it twice. */
function say(text) {
  if (!text || !socket || socket.readyState !== WebSocket.OPEN) return false;
  chat.push({ role: "user", content: text });
  socket.send(JSON.stringify({ type: "chat", messages: chat }));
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
        if (!socket || socket.readyState !== WebSocket.OPEN) return false;
        socket.send(JSON.stringify(message));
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
  /* Where the orb ends, in CSS pixels, so the window knows which clicks are
     "grow me" and which belong to the form underneath. Reported rather than
     duplicated: the height is a CSS rule in this file's own page, and a copy
     of it in the window would go stale the first time the layout moves.
     The dock's own top, not the canvas's bottom: the label's line is pulled up
     over the ring's glow, so the canvas ends below it, and reporting that would
     hand the window every click on the microphone sitting there. */
  const orb = document.getElementById("status");
  const reportOrb = () => window.webkit?.messageHandlers?.hai?.postMessage(
    { orb: Math.round(orb.getBoundingClientRect().top) });
  if (orb && window.webkit?.messageHandlers?.hai) {
    reportOrb();
    window.addEventListener("resize", reportOrb);
  }
  // The orb is a handle the window already knows about; the dock's own text is
  // one it does not, which is what makes the closed window draggable by all of
  // itself rather than by its top half.
  dragRegion($("dock"));
  showDoing();
  // Only with something to connect *with*: the checks drive this page from
  // `?events=` and there is no gateway behind them, so a page opened without
  // credentials must not sit retrying a socket that will never answer.
  if (qs.has("token") || qs.has("gw")) connect();
  else setLink("offline");
  // For the checks: what the window believes, without scraping its pixels.
  window.__link = { doing, said, socket: () => socket, feed: handle };
}
