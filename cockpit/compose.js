/* The compose box and the streamed reply (Spec 1's chat frame). */

import { el, model, node } from "./model.js";
import { link } from "./wire.js";

// -- the compose box and the streamed reply (Spec 1's chat frame) -----------

export const msgNodes = new Map(); // messageId -> the <div class="msg"> it fills in place

export function transcriptReset(messages) {
  msgNodes.clear();
  el.transcript.replaceChildren();
  if (!messages.length) {
    el.transcript.append(node("p", "empty", "Nothing said yet. The box you type into is in the header, with the face."));
    return;
  }
  for (const m of messages) addBubble(m.id, m.role, m.content);
}

export function addBubble(id, role, text) {
  const empty = el.transcript.querySelector(".empty");
  if (empty) empty.remove();
  const bubble = node("div", "msg msg-" + (role === "user" ? "user" : "assistant"), text);
  el.transcript.append(bubble);
  if (id) msgNodes.set(id, bubble);
  el.transcript.scrollTop = el.transcript.scrollHeight;
  return bubble;
}

export function appendBubble(id, delta) {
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
  if (!text || !link.isOpen()) return;
  // Not pushed here: the gateway's echo of this turn is folded in on its TEXT_MESSAGE_END,
  // the same way a turn typed on the avatar page reaches this history.
  link.send({ type: "chat", messages: [...model.chatMessages, { role: "user", content: text }] });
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
