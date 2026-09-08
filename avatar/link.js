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

   The dock's markup is in the page and hidden by CSS until the window is tall
   enough to hold it, so growing the window reveals the chat rather than
   loading anything: idle is an orb, dock is an orb that talks back, and both
   are the same document. */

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
      break;
    default:
      break;
  }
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

export function attachLink() {
  const form = $("compose");
  const input = $("compose-input");
  if (form && input) {
    form.onsubmit = (e) => {
      e.preventDefault();
      const text = input.value.trim();
      if (!text || !socket || socket.readyState !== WebSocket.OPEN) return;
      chat.push({ role: "user", content: text });
      socket.send(JSON.stringify({ type: "chat", messages: chat }));
      input.value = "";
      // No local echo: the gateway sends the owner's own turn back as
      // TEXT_MESSAGE_*, and drawing it here too would show it twice.
    };
  }
  /* The window owns the size, so the page asks rather than navigates: loading
     the cockpit into a 340x420 view would render a five-column dashboard as a
     single column. `hai_window.py` grows the window and loads it there. */
  const open = $("open-cockpit");
  if (open) {
    open.onclick = () => window.webkit?.messageHandlers?.hai?.postMessage({ open: "cockpit" });
    open.hidden = !window.webkit?.messageHandlers?.hai;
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
  showDoing();
  // Only with something to connect *with*: the checks drive this page from
  // `?events=` and there is no gateway behind them, so a page opened without
  // credentials must not sit retrying a socket that will never answer.
  if (qs.has("token") || qs.has("gw")) connect();
  else setLink("offline");
  // For the checks: what the window believes, without scraping its pixels.
  window.__link = { doing, said, socket: () => socket, feed: handle };
}
