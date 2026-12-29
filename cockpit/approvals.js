/* Approvals (R1): the cards, the notices beside them, and the answer back. */

import { clip, el, model, node } from "./model.js";
import { modelConsent } from "./avatar/state.js";
import { link, sendQuiet } from "./wire.js";
import { seam } from "./seam.js";
import { Panel } from "./panel.js";
import { approvalTerminal, fromTerminal, pushRow, rows, setPreview } from "./stream.js";

new Panel("approvals", { refresh: () => {} });

// -- approvals (R1) ---------------------------------------------------------

export function approvalId(value) {
  return String(value.approval_id ?? value.id ?? value.action_id ?? "");
}

// `/v1/approvals/pending` nests the tool, the agent and the arguments inside
// `payload`, and leaves `description` at the top; read payload first, or every
// row reads "action".
export function approvalWhat(value, fallback) {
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
  const consent = modelConsent(value);
  const who = payload.agent || value.agent_name || value.agent || value.agent_id;
  const risk = value.risk ? "risk: " + value.risk : consent && value.tier && "tier: " + value.tier;
  const meta = [who || (consent && "Agent not reported"), risk].filter(Boolean).join(" · ");
  card.append(node("h3", null, consent ? consent.what : String(approvalWhat(value, "action"))),
              node("p", "meta", meta));
  if (consent) {
    card.classList.add("model-consent");
    const review = node("p", "message", consent.message);
    review.tabIndex = 0;
    review.title = "Scroll to review the messages before deciding";
    card.append(review);
  } else {
    // A chat send's arguments name a text file: the asking hook reads it and says
    // who gets what, and that is what the owner approves, so it is shown whole.
    if (payload.preview) card.append(node("pre", "message", String(payload.preview)));
    const detail = payload.arguments ?? value.arguments ?? value.detail ?? value.reason;
    if (detail !== undefined) card.append(node("code", "preview", clip(detail)));
  }
  const buttons = node("div", "buttons");
  const answered = model.answering.has(id);
  card.classList.toggle("answered", answered);
  for (const decision of ["approve", "deny"]) {
    const b = node("button", decision, decision === "approve" ? consent?.approve || "Approve" : "Deny");
    if (consent) b.title = decision === "approve" ? "Approve private data sharing" : "Do not send";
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

export function renderApprovals() {
  el.approvals.replaceChildren();
  el.approvalsCount.textContent = model.approvals.size;
  el.approvalsCount.classList.toggle("hot", model.approvals.size > 0);
  if (!model.approvals.size) el.approvals.append(node("p", "empty", "Nothing waiting."));
  for (const [id, value] of model.approvals) el.approvals.append(approvalCard(id, value));
  renderApprovalNotices();
}

/* A parked call is a question an agent is waiting on, so on a page without the
   approvals panel (coding, research, board) it floats in #notify-stack under
   the header. The orb's own Approve/Deny card cannot stand in: window.py
   draws it only at the orb's size, and this page replaces the avatar page that
   feeds it. Newest first: an older row is usually one its agent already gave up
   waiting on (omp_hook.js's APPROVAL_WAIT_MS), still answerable for its retry.
   On a page that carries the panel the panel is the answer, and a second copy
   would sit over it. */
const NOTICE_APPROVALS_MAX = 3;
// What Claude Code's `permission_prompt` notification says for a held peer message.
export const HELD_NOTICE = "A message from another session needs your approval";

function renderApprovalNotices() {
  const panel = el.approvals.closest("[data-surface]");
  const waiting = panel && !panel.hidden ? [] : [...model.approvals].reverse();
  el.approvalNotices.replaceChildren(
    ...waiting.slice(0, NOTICE_APPROVALS_MAX).map(([id, value]) => approvalCard(id, value)));
  if (waiting.length > NOTICE_APPROVALS_MAX) {
    // The whole list is the Approvals panel, on top of the page (overlay.js).
    const more = node("button", "more", `${waiting.length - NOTICE_APPROVALS_MAX} more waiting`);
    more.type = "button";
    more.dataset.openPanel = "approvals";
    more.title = "Every approval waiting, in the Approvals panel";
    el.approvalNotices.append(more);
  }
}

// layout.js announces every page it shows, and overlay.js the panel coming up on top and
// going back: each is when the panel comes or goes.
for (const name of ["pronis:layout", "pronis:panel-open", "pronis:panel-close"]) {
  document.addEventListener(name, renderApprovalNotices);
}

/** The answer is not an AG-UI event: the gateway POSTs it to
    /v1/approvals/{id}/approve|deny — the same REST every approvals UI uses —
    so the page never holds the upstream key. */
function answer(id, decision) {
  if (!link.isOpen()) return;
  model.answering.add(id);
  renderApprovals();
  const { held, shown } = model.approvals.get(id) || {};
  link.send(held ? { type: "held.answer", terminal: held, decision, shown }
                 : { type: "approval", id, decision });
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

export function approvalRequested(value, ev) {
  const id = approvalId(value);
  if (value.terminal) approvalTerminal.set(id, value.terminal);
  // A replayed request the gateway knows was answered gets its row, never a card.
  if (!ev.settled) {
    model.approvals.set(id, value);
    renderApprovals();
  }
  const consent = modelConsent(value);
  const asked = fromTerminal(pushRow("approval", consent?.what ?? approvalWhat(value, id),
          consent?.message ?? value.payload?.arguments ?? value.arguments ?? value.detail, ev.timestamp,
          "approval:" + id),
    value.terminal, ev.timestamp);
  asked._asked = asked._full;
}

export function approvalResolved(value, ev) {
  const id = approvalId(value);
  model.approvals.delete(id);
  model.answering.delete(id);
  renderApprovals();
  approvalOutcome(id, modelConsent(value)?.what ?? approvalWhat(value, id), value.decision || "resolved", ev.timestamp, true);
}

/* A held message's card stands for a dialog in a terminal, which closes without a word to
   this page: answered there, or dropped by Claude Code after its time limit. The notice also
   comes back on every reload. So the terminal decides: a card exists while its dialog is up. */
const HELD_POLL_MS = 4000;
const HELD_MISSES = 2; // one read can fall in the middle of a redraw
const heldMisses = new Map(); // terminal -> reads in a row that found no dialog
let heldTimer = 0;

const readHeld = (terminal) => sendQuiet({ type: "held.read", terminal });

export function watchHeld(terminal) {
  heldMisses.set(terminal, 0);
  readHeld(terminal);
  heldTimer ||= setInterval(() => [...heldMisses.keys()].forEach(readHeld), HELD_POLL_MS);
}

export function heldMessage(value) {
  const { terminal, message } = value;
  const id = `held:${terminal}`;
  if (!heldMisses.has(terminal) || model.answering.has(id)) return;
  const card = model.approvals.get(id);
  if (!value.open) {
    const misses = heldMisses.get(terminal) + 1;
    heldMisses.set(terminal, misses);
    if (misses < HELD_MISSES) return;
    heldMisses.delete(terminal);
    if (!heldMisses.size) heldTimer = clearInterval(heldTimer) || 0;
    if (!card) return;
    model.approvals.delete(id);
    renderApprovals();
    const now = Date.now() / 1000;
    fromTerminal(pushRow("approval", id,
      "no longer waiting: answered in its terminal, or dropped at Claude Code's time limit", now), terminal, now);
    return;
  }
  heldMisses.set(terminal, 0);
  // Unread behind the transcript view: the text already on the card still stands. The same
  // text again draws nothing, so a message being scrolled keeps its place.
  if (card && (!message || JSON.stringify(card.shown) === JSON.stringify(message))) return;
  model.approvals.set(id, {
    action: "Held message from another session",
    payload: { agent: `${message?.from || "Claude Code"} to ${terminal}`, preview: message?.body },
    detail: message ? "Deliver it to that session's Claude?"
      : "The message could not be read off that terminal: open it to see the message before you answer.",
    held: terminal,
    shown: message || undefined,
  });
  renderApprovals();
}

export function heldAnswered(value, ev) {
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
  fromTerminal(pushRow("approval", id, value.ok ? value.decision : "dialog gone or changed, opened the terminal", ev.timestamp),
    value.terminal, ev.timestamp);
}

export function approvalFailed(value, ev) {
  const id = approvalId(value);
  model.answering.delete(id);
  renderApprovals();
  approvalOutcome(id, id, "retry: " + (value.reason || "failed"), ev.timestamp, false);
}

seam.socket.on("approval.requested", approvalRequested);
seam.socket.on("approval.resolved", approvalResolved);
seam.socket.on("held.message", (value) => { if (!value.error) heldMessage(value); });
seam.socket.on("held.answered", heldAnswered);
seam.socket.on("approval.failed", approvalFailed);
