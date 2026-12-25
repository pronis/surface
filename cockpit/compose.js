/* The compose box and the streamed reply (Spec 1's chat frame). */

import { NAME } from "./name.js";
import { copyText, el, model, node } from "./model.js";
import { setMusicSpeaking } from "./morning.js";
import { answerMeter, renderMarkdown } from "./reader.js";
import { link } from "./wire.js";
import { seam } from "./seam.js";

// -- the compose box and the streamed reply (Spec 1's chat frame) -----------

export const msgNodes = new Map(); // messageId -> the <div class="msg"> it fills in place

// A Talk turn's tool calls, drawn in the thread between the question and the answer.
// They reach the page off the engine's bus (thread "orchestrator", no run id), so a call
// counts as this conversation's only while a reply is open, the rule `SurfaceState` keeps
// them by. The rows of a finished turn come back with its message in every snapshot.
// shortcut: an evals chat landing during an owner turn would draw here too; the engine's
// events would need the chat run's id to tell them apart.
const toolNodes = new Map(); // toolCallId -> <details class="msg-tool">, while it runs
let openReply = null; // the assistant bubble still being written
let openId = null; // its message id
// A reply is drawn as one bubble per stretch of text between its tool rows; this is the whole
// reply's source, which the history reads.
const said = new Map(); // messageId -> its text so far
let thinking = null; // { id, row }: the reasoning being written, open until the step ends

/** The assistant bubble opens before the agent's tools run: they go above it. */
export function talkReplyOpened(id) {
  openReply = msgNodes.get(id) || null;
  openId = id;
  spokenFrom = null; // a new reply is what gets read next
}

export function saidSoFar(id) {
  return said.get(id) ?? "";
}

export function talkReplyClosed(id) {
  if (openReply === msgNodes.get(id)) openReply = null;
  thoughtDone();
  const bubble = msgNodes.get(id);
  if (bubble?.classList.contains("msg-assistant")) answerActions(bubble, said.get(id) ?? "", el.transcript);
}

/** Under a finished answer: Copy, Speak, and on the live thread's last answer, Regenerate. The row is
    beside the bubble, never in it: the history reads the bubble's text. */
function answerActions(bubble, text, box, { routed, meter } = {}) {
  if (!text) return;
  const row = node("div", "msg-actions");
  const copied = node("button", "msg-action", "Copy");
  copied.type = "button";
  copied.title = "Copy this answer's text";
  copied.onclick = () => {
    copyText(text, () => { copied.textContent = "Not copied"; });
    copied.textContent = "Copied";
    setTimeout(() => { copied.textContent = "Copy"; }, 1500);
  };
  const speak = node("button", "msg-action msg-speak", "Speak");
  speak.type = "button";
  speak.onclick = () => {
    if (el.composeVoice?.disabled) speak.textContent = "This box does not speak";
    else if (!link.isOpen()) return;
    else if (speak.dataset.speaking) link.send({ type: "voice.hush" });
    else {
      spokenFrom = speak;
      link.send({ type: "voice.say", text });
    }
  };
  row.append(copied, speak);
  if (box === el.transcript) {
    for (const old of box.querySelectorAll(".msg-regen")) old.remove();
    const again = node("button", "msg-action msg-regen", "Regenerate");
    again.type = "button";
    again.title = "Ask the last question again; this answer is replaced";
    again.onclick = regenerate;
    row.append(again);
  }
  if (routed) row.append(routedNote(routed));
  const took = meter && answerMeter(meter);
  if (took) row.append(took);
  bubble.after(row);
  showSpeaking();
}

/* Under "best", which model answered, with context's reason on hover (surface best.py). */
function routedNote(routed) {
  const said = node("span", "msg-routed", `via ${routed.model || "the loaded model"}`);
  said.title = routed.text || "";
  said.tabIndex = 0;
  return said;
}

/** The row under the last answer: none when that answer came out empty, never an earlier one's. */
function lastActions() {
  const next = [...el.transcript.querySelectorAll(".msg-assistant")].at(-1)?.nextElementSibling;
  return next?.matches(".msg-actions") ? next : null;
}

/** `talk.routed` comes once the answer has closed: it belongs to the last answer's row. */
function answerRouted(routed) {
  const row = lastActions();
  if (row && !row.querySelector(".msg-routed")) row.append(routedNote(routed));
}

/** `talk.meter`, what the answer took, comes the same way. */
function answerMetered(meter) {
  const row = lastActions();
  const took = row && !row.querySelector(".answer-meter") && answerMeter(meter);
  if (took) row.append(took);
}

/* While the box talks, the Speak of the answer being said reads Stop: the one pressed (kept across
   the hush that voice.say starts with), else the last answer, which is what a spoken reply reads. */
let speaking = false;
let spokenFrom = null;

export function setSpeaking(on) {
  speaking = !!on;
  showSpeaking();
  setMusicSpeaking(speaking);
}

function showSpeaking() {
  const all = [...el.transcript.querySelectorAll(".msg-speak")];
  const live = speaking ? (spokenFrom?.isConnected ? spokenFrom : all.at(-1)) : null;
  for (const button of new Set([...all, spokenFrom].filter(Boolean))) {
    if (button.textContent === "This box does not speak") continue;
    button.textContent = button === live ? "Stop" : "Speak";
    button.title = button === live ? "Stop talking"
      : "Read this answer aloud; whatever is being said stops";
    if (button === live) button.dataset.speaking = "1";
    else delete button.dataset.speaking;
  }
}

function regenerate() {
  if (model.state.chat_turn || model.viewing || !link.isOpen()) return;
  const last = model.chatMessages.findLastIndex((m) => m.role === "user");
  if (last < 0) return;
  link.send({ type: "chat.regenerate", messages: model.chatMessages.slice(0, last + 1) });
}

/** The owner cut this turn: its bubble says so (style.css) and its running tools with it. */
function replyStopped(id) {
  msgNodes.get(id)?.classList.add("stopped", "ended");
  for (const row of toolNodes.values()) row.querySelector(".msg-tool-state").textContent = "stopped";
  toolNodes.clear();
  thoughtDone();
  el.transcript.scrollTop = el.transcript.scrollHeight;
}

/** Read off the state, not off a press, so a reload or a second page keeps the same buttons. */
export function stopControls() {
  const stopping = model.stopTalk || model.state.chat_turn;
  el.composeSend.textContent = stopping ? "Stop" : "Send";
  // The talk on screen wins: Stop there ends the chat's answer, not the cockpit's own turn.
  el.composeSend.title = model.stopTalk
    ? "Stop the answer being written in this chat talk. What it wrote so far is kept, marked stopped, and nothing more is sent to the chat."
    : model.state.chat_turn ? "Stop the answer being written" : "Send your message";
  el.composeStopResearch.hidden = !model.state.researching;
  el.researchStop.hidden = !model.state.researching;
}

function thoughtDone() {
  if (!thinking) return;
  thinking.row.open = false;
  thinking.row.querySelector(".msg-tool-state").textContent = "done";
  thinking = null;
}

function toolRow(name, args, state, result) {
  const row = node("details", "msg-tool");
  const summary = node("summary", null);
  summary.append(node("span", "msg-tool-name", name), node("span", "msg-tool-args", args),
    node("span", "msg-tool-state", state));
  row.append(summary, node("div", "msg-tool-result", result));
  return row;
}

/** Before the first word the bubble only has its dots: a long prompt takes a minute to read. */
function modelReading(percent) {
  if (!openReply) return;
  if (percent < 100) openReply.dataset.reading = `Reading the conversation… ${percent}%`;
  else delete openReply.dataset.reading;
}

function placeRow(row) {
  delete openReply.dataset.reading;
  if (openReply.isConnected && !openReply.textContent) el.transcript.insertBefore(row, openReply);
  else {
    // The reply had begun: what it writes after this call goes in a bubble under the row.
    el.transcript.append(row);
    if (openReply.isConnected) {
      openReply = addBubble(openId, "assistant", "");
      openReply.classList.add("msg-more");
    }
  }
  el.transcript.scrollTop = el.transcript.scrollHeight;
}

/** True when it cut narration out of the open reply, so the dock's line drops it too. */
export function toolCallStarted(id, name) {
  if (!openReply) return false;
  thoughtDone();
  // The text before a tool call is the model narrating its step, not the answer (state.py
  // drop_narration): it leaves the bubble and the history, and the row goes above the answer.
  const narration = said.get(openId) || "";
  const narrated = Boolean(narration);
  if (narrated) {
    said.set(openId, "");
    fill(openReply, "");
  }
  // The voice has read it aloud already: it stays on the page, dimmed, outside the history.
  if (narration.trim()) placeRow(node("p", "msg-said", narration.trim()));
  const row = toolRow(name, "", "running", "");
  placeRow(row);
  toolNodes.set(id, row);
  return narrated;
}

/** One model call's reasoning: `id` is its exchange, a new one closes the last. */
function thoughtWritten(value) {
  if (!openReply) return;
  const id = "thinking-" + value.exchange;
  if (thinking?.id !== id) {
    thoughtDone();
    const row = toolRow("thinking", "", "writing", "");
    row.open = true;
    placeRow(row);
    thinking = { id, row };
  }
  thinking.row.querySelector(".msg-tool-result").textContent += value.delta || "";
  el.transcript.scrollTop = el.transcript.scrollHeight;
}

export function toolCallArgs(id, delta) {
  const args = toolNodes.get(id)?.querySelector(".msg-tool-args");
  if (args) args.textContent += delta || "";
}

export function toolCallDone(id, content) {
  const row = toolNodes.get(id);
  if (!row) return;
  row.querySelector(".msg-tool-state").textContent = "done";
  row.querySelector(".msg-tool-result").textContent = content || "(no result)";
  toolNodes.delete(id);
}

export function transcriptReset(messages) {
  msgNodes.clear();
  said.clear();
  toolNodes.clear();
  openReply = null;
  thinking = null;
  el.transcript.replaceChildren();
  drawThread(el.transcript, messages);
}

/** `box` is the live transcript, or talk.js's read-only view, which holds no open message. */
export function drawThread(box, messages) {
  if (!messages.length) {
    box.append(node("p", "empty", "Nothing said yet. Type below, or press Talk and speak."));
    return;
  }
  for (const m of messages) {
    if (m.role === "note") {
      box.append(node("p", "msg-note", m.content));
      continue;
    }
    const text = m.content || "";
    let from = 0; // where the text not yet drawn starts: a row's `at` (state.py) cuts it
    for (const t of m.tools || []) {
      const at = Math.min(t.at || 0, text.length);
      if (at > from) {
        addBubble(null, m.role, text.slice(from, at), box).classList.toggle("msg-more", from > 0);
        from = at;
      }
      if (t.said?.trim()) box.append(node("p", "msg-said", t.said.trim()));
      const running = t.result === null;
      const row = toolRow(t.name, t.args, !running ? "done" : m.open ? "running" : m.stopped ? "stopped" : "no result",
        t.result || (running ? "" : "(no result)"));
      box.append(row);
      if (running && m.open) toolNodes.set(t.id, row);
      if (t.kind === "thinking" && m.open && t === m.tools.at(-1)) {
        row.open = true;
        row.querySelector(".msg-tool-state").textContent = "writing";
        thinking = { id: t.id, row };
      }
    }
    const bubble = addBubble(box === el.transcript ? m.id : null, m.role, text.slice(from), box);
    if (box === el.transcript) said.set(m.id, text);
    if (from) bubble.classList.add("msg-more");
    if (!m.open) bubble.classList.add("ended");
    if (m.open && m.role !== "user") {
      openReply = bubble;
      openId = m.id;
    }
    if (m.stopped) bubble.classList.add("stopped", "ended");
    if (m.role === "assistant" && !m.open) answerActions(bubble, text, box, m);
  }
}

// A reply's Markdown source: a streamed delta can close a `**` the last one opened, so the
// whole reply is drawn again from it. What the owner typed stays plain text.
const replySource = new WeakMap();

function fill(bubble, text) {
  if (!bubble.classList.contains("msg-assistant")) {
    bubble.textContent = text;
    return;
  }
  replySource.set(bubble, text);
  bubble.replaceChildren();
  renderMarkdown(bubble, text);
}

export function addBubble(id, role, text, box = el.transcript) {
  const empty = box.querySelector(".empty");
  if (empty) empty.remove();
  const bubble = node("div", "msg msg-" + (role === "user" ? "user" : "assistant"));
  fill(bubble, text || "");
  box.append(bubble);
  if (id) msgNodes.set(id, bubble);
  if (id && !said.has(id)) said.set(id, text || "");
  box.scrollTop = box.scrollHeight;
  return bubble;
}

export function appendBubble(id, delta) {
  const bubble = msgNodes.get(id);
  if (!bubble) return;
  said.set(id, (said.get(id) ?? "") + delta);
  fill(bubble, (replySource.get(bubble) ?? bubble.textContent) + delta);
  el.transcript.scrollTop = el.transcript.scrollHeight;
}

/** A research run's end, in the talk that started it. Not a message: the model's history leaves it out. */
function noteAdded(text) {
  el.transcript.append(node("p", "msg-note", text));
  el.transcript.scrollTop = el.transcript.scrollHeight;
}

/** The reply is not held here as the source of truth — MESSAGES_SNAPSHOT is,
    same as the run ledger reads off ACTIVITY_* rather than its own count. The
    bubble itself isn't added here either: the gateway now echoes the turn
    back as its own TEXT_MESSAGE_START/CONTENT/END, so drawing it here too
    would double it up. */
el.composeForm.onsubmit = (e) => {
  e.preventDefault();
  if (model.stopTalk) {
    if (e.submitter === el.composeSend) link.send({ type: "chat.stop", talk: model.stopTalk });
    return;
  }
  if (model.state.chat_turn) {
    // Enter is a submit with no button: during a reply it keeps what is typed and stops nothing.
    if (e.submitter === el.composeSend) link.send({ type: "chat.stop" });
    return;
  }
  // The answer just ended and the talk on screen is not live yet: this would land in the other.
  if (model.viewing) return;
  const text = el.composeInput.value.trim();
  if (!text || !link.isOpen()) return;
  if (researchMode()) {
    // The Research panel's own form runs it, so its busy guard, length check and deep box apply.
    if (document.getElementById("research-ask").disabled) {
      noteAdded("A research run is already going: one runs at a time. Stop it or wait, then send again.");
      return;
    }
    document.getElementById("research-question").value = text;
    document.getElementById("research-form").requestSubmit();
    noteAdded(`Researching "${text}". When it is written it joins the list on the left.`);
    el.composeInput.value = "";
    fitInput();
    return;
  }
  // Not pushed here: the gateway's echo of this turn is folded in on its TEXT_MESSAGE_END,
  // the same way a turn typed on the avatar page reaches this history.
  link.send({ type: "chat", messages: [...model.chatMessages, { role: "user", content: text }] });
  el.composeInput.value = "";
  fitInput();
};

// The field grows with what is typed, up to a few lines, then scrolls. Below the cap it shows no
// bar: at a fractional zoom its scrollHeight rounds a pixel over the height it was just given.
export function fitInput() {
  const box = el.composeInput;
  // Hidden (Talk on another page, filled by "hey jarvis"), it measures 0 and would stay half a
  // line tall: it is measured again once it shows.
  if (!box.offsetParent) return;
  box.style.height = "auto";
  box.style.height = `${Math.min(box.scrollHeight, 160)}px`;
  box.style.overflowY = box.scrollHeight > 161 ? "auto" : "hidden";
}
el.composeInput.addEventListener("input", fitInput);
new IntersectionObserver(fitInput).observe(el.composeInput);

/* Talk's research switch. deep and think stand in for the Research panel's two
   checkboxes, which stay the only state: a press clicks the box, so its own handler
   (think's thinking.set) runs. shortcut: the stand-ins re-read the boxes only on a
   press, so a think change from another window shows on the next press. */
const researchBtn = document.getElementById("compose-research");
const proxies = [["compose-deep", "research-deep"], ["compose-rthink", "research-think"]]
  .map(([b, box]) => [document.getElementById(b), document.getElementById(box)]);
const chatOnly = [el.composeMode, el.composeThink];
const researchMode = () => researchBtn?.getAttribute("aria-pressed") === "true";
function showResearchMode() {
  const on = researchMode();
  for (const [b, box] of proxies) { b.hidden = !on; b.setAttribute("aria-pressed", String(box.checked)); }
  for (const b of chatOnly) if (b) b.hidden = on;
  el.composeInput.placeholder = on ? "Ask a research question…" : `Message ${NAME}…`;
}
if (researchBtn) {
  researchBtn.onclick = () => {
    researchBtn.setAttribute("aria-pressed", String(!researchMode()));
    showResearchMode();
  };
  for (const [b, box] of proxies) b.onclick = () => { box.click(); showResearchMode(); };
}

for (const button of [el.composeStopResearch, el.researchStop]) {
  button.onclick = () => link.send({ type: "research.stop" });
}

/* A <textarea> inside a form never submits on Enter — the browser inserts a
   newline instead, so the Send button was the only way to send anything at
   all. Enter sends and Shift+Enter breaks the line, which is what every chat
   box does; `isComposing` keeps an IME's own Enter out of it. */
el.composeInput.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.shiftKey || e.isComposing) return;
  e.preventDefault();
  el.composeForm.requestSubmit();
});

seam.socket.on("talk.thinking", thoughtWritten);
seam.socket.on("talk.note", (value) => noteAdded(value.text));
seam.socket.on("talk.reading", (value) => modelReading(value.reading));
seam.socket.on("talk.stopped", (value) => replyStopped(value.id));
seam.socket.on("talk.routed", answerRouted);
seam.socket.on("talk.meter", answerMetered);
