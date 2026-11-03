/* The compose box and the streamed reply (Spec 1's chat frame). */

import { el, model, node } from "./model.js";
import { renderMarkdown } from "./reader.js";
import { link } from "./wire.js";

// -- the compose box and the streamed reply (Spec 1's chat frame) -----------

export const msgNodes = new Map(); // messageId -> the <div class="msg"> it fills in place

// A Talk turn's tool calls, drawn in the thread between the question and the answer.
// They reach the page off the engine's bus (thread "orchestrator", no run id), so a call
// counts as this conversation's only while its chat run is open on the Talk thread.
// shortcut: an evals chat landing during an owner turn would draw here too; the engine's
// events would need the chat run's id to tell them apart.
const toolNodes = new Map(); // toolCallId -> <details class="msg-tool">
let talkRun = null; // { thread, runId, reply }: the chat run whose tools go in the thread

export function talkRunStarted(thread, runId) {
  talkRun = { thread, runId, reply: null };
}

export function talkRunEnded(runId) {
  if (talkRun && talkRun.runId === runId) talkRun = null;
}

/** The assistant bubble opens before the agent's tools run: they go above it. */
export function talkReplyOpened(thread, id) {
  if (talkRun && talkRun.thread === thread) talkRun.reply = msgNodes.get(id) || null;
}

export function toolCallStarted(id, name) {
  if (!talkRun) return;
  const row = node("details", "msg-tool");
  const summary = node("summary", null);
  summary.append(node("span", "msg-tool-name", name), node("span", "msg-tool-args", ""),
    node("span", "msg-tool-state", "running"));
  row.append(summary, node("div", "msg-tool-result", ""));
  const reply = talkRun.reply;
  if (reply && reply.isConnected && !reply.textContent) el.transcript.insertBefore(row, reply);
  else el.transcript.append(row);
  toolNodes.set(id, row);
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
  toolNodes.clear();
  el.transcript.replaceChildren();
  if (!messages.length) {
    el.transcript.append(node("p", "empty", "Nothing said yet. Type below, or press Talk and speak."));
    return;
  }
  for (const m of messages) addBubble(m.id, m.role, m.content);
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

export function addBubble(id, role, text) {
  const empty = el.transcript.querySelector(".empty");
  if (empty) empty.remove();
  const bubble = node("div", "msg msg-" + (role === "user" ? "user" : "assistant"));
  fill(bubble, text || "");
  el.transcript.append(bubble);
  if (id) msgNodes.set(id, bubble);
  el.transcript.scrollTop = el.transcript.scrollHeight;
  return bubble;
}

export function appendBubble(id, delta) {
  const bubble = msgNodes.get(id);
  if (!bubble) return;
  fill(bubble, (replySource.get(bubble) ?? bubble.textContent) + delta);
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
  if (!text || !link.isOpen()) return;
  // Not pushed here: the gateway's echo of this turn is folded in on its TEXT_MESSAGE_END,
  // the same way a turn typed on the avatar page reaches this history.
  link.send({ type: "chat", messages: [...model.chatMessages, { role: "user", content: text }] });
  el.composeInput.value = "";
  fitInput();
};

// The field grows with what is typed, up to a few lines, then scrolls.
export function fitInput() {
  const box = el.composeInput;
  box.style.height = "auto";
  box.style.height = `${Math.min(box.scrollHeight, 160)}px`;
}
el.composeInput.addEventListener("input", fitInput);

/* A <textarea> inside a form never submits on Enter — the browser inserts a
   newline instead, so the Send button was the only way to send anything at
   all. Enter sends and Shift+Enter breaks the line, which is what every chat
   box does; `isComposing` keeps an IME's own Enter out of it. */
el.composeInput.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.shiftKey || e.isComposing) return;
  e.preventDefault();
  el.composeForm.requestSubmit();
});
