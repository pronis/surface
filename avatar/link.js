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
  line.textContent = top ? top.label : "nothing running";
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
      // A transcript lands in the box as a draft, never as a turn: the send is
      // the owner's gesture, because a misheard sentence must not become one.
      else if (ev.name === "voice.transcript") heard(ev.value || {});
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

function heard(value) {
  const input = $("compose-input");
  const mic = $("mic");
  if (mic) mic.disabled = false;
  if (value.error) return showSaid(`could not transcribe that: ${value.error}`, true);
  if (!value.text) return showSaid("heard nothing", true);
  if (!input) return;
  input.value = input.value ? `${input.value} ${value.text}` : value.text;
  input.focus();
  showSaid(`heard: ${value.text}`);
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
    form.onsubmit = (e) => {
      e.preventDefault();
      if (say(input.value.trim())) input.value = "";
    };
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
        if (state === "recording") showSaid("listening…");
        else if (state === "sending") showSaid("transcribing…");
        else if (state === "error") showSaid(detail, true);
      },
    });
    mic.hidden = false;
    mic.onclick = () => microphone.toggle();
  }
  /* Where the orb ends, in CSS pixels, so the window knows which clicks are
     "grow me" and which belong to the form underneath. Reported rather than
     duplicated: the height is a CSS rule in this file's own page, and a copy
     of it in the window would go stale the first time the layout moves. */
  const orb = document.getElementById("avatar-canvas");
  const reportOrb = () => window.webkit?.messageHandlers?.hai?.postMessage(
    { orb: Math.round(orb.getBoundingClientRect().bottom) });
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
