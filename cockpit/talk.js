/* The Talk panel's past conversations, laid out like the research page: the
   list on the left, the live thread (app.js's transcript) on the right. The
   gateway holds every talk (talks.py); this module only asks it to start a
   new one or bring an old one back. The thread itself then arrives as the
   MESSAGES_SNAPSHOT app.js already redraws the transcript from, on every
   attached page at once.

   Wire shapes:
     -> {"type":"talk.list"}           <- CUSTOM talk.list {current, talks:[{id,title,updated,count,answering?}]}
                                          (also sent unasked when a chat's @jarvis turn starts or ends)
     -> {"type":"talk.new"}            <- MESSAGES_SNAPSHOT (broadcast), then CUSTOM talk.list
                                          (also carrying {opened}: the id it made, which `current`
                                          may have moved on from)
     -> {"type":"talk.about",part,date?} <- as talk.new, carrying {about:"part:date"} (also on its
                                          {error}), so morning.js ends its wait on its own press
     -> {"type":"talk.open","id":...}  <- the same two
     -> {"type":"talk.delete","id":...} <- CUSTOM talk.list, the talk gone to the Trash; the one
                                           on screen is first replaced as by talk.new
   A talk a chat's @jarvis turn is writing lists its steps (tool calls started and answered);
   the page viewing it opens it again on each new step and reads the reply so far.
   During an answer talk.open changes nothing live: the reply is talk.list carrying
   {view:{id,messages}} for this page alone, drawn beside the live transcript, which goes on
   filling behind it. When the answer ends the page opens that talk for real, so Send
   always lands in the talk on screen. A refusal (a new talk during a reply, a coding
   agent's token) is talk.list carrying {error}. Titles are the owner's own words, so
   like research.js nothing here uses innerHTML. */

import { drawThread, stopControls } from "./compose.js";
import { el, model } from "./model.js";
import { openPanel } from "./overlay.js";
import { shortWhen } from "./reader.js";
import { showResearch } from "./research.js";
import { Panel } from "./panel.js";

// app.js sends talk.list on every socket open, so this Panel has nothing of its own to ask.
const talk = new Panel("talk", { refresh: () => {} });

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

let send = null;
let shown = null; // the last listing
let leaving = false; // the answer ended and the talk on screen was asked to become live
let turning = false; // the last chat_turn seen
let viewedSteps = null; // how far a running @jarvis turn was when the talk on screen was drawn
let mine = []; // research pages the owner asked for himself (asked_by "owner")
let filter = "all"; // the #talk-filter pick: "all", "chat" (@jarvis talks) or "mine" (the rest)
const FILTER_KEY = "hai-talk-filter";
const opened = new Set(); // the chats whose earlier talks are unfolded, for this visit

// research.js's listing: only his own pages join this list; the rest are behind All research.
document.addEventListener("pronis:research-pages", (e) => {
  mine = (e.detail || []).filter((p) => p.asked_by === "owner");
  drawList();
});

function ask(message) {
  $("talk-status").textContent = send(message) ? "" : "The gateway is not connected.";
}

export function initTalk(sendMessage) {
  send = sendMessage;
  $("talk-new").addEventListener("click", () => ask({ type: "talk.new" }));
  const pick = $("talk-filter");
  try { filter = localStorage.getItem(FILTER_KEY) || "all"; } catch { /* storage blocked: the pick lasts for the visit */ }
  if (![...pick.options].some((o) => o.value === filter)) filter = "all";
  pick.value = filter;
  pick.addEventListener("change", () => {
    filter = pick.value;
    try { localStorage.setItem(FILTER_KEY, filter); } catch { /* storage blocked */ }
    drawList();
  });
}

function view(id, messages) {
  model.viewing = id;
  leaving = false;
  viewedSteps = steps(id);
  const box = $("talk-view");
  box.replaceChildren();
  drawThread(box, messages);
  // A chat's @jarvis turn saves its reply only when it ends: its dots stand in until then.
  if (answering(id)) box.append(node("div", "msg msg-assistant"));
  box.hidden = false;
  el.transcript.hidden = true;
  box.scrollTop = box.scrollHeight;
}

function viewClosed() {
  model.viewing = null;
  if (model.stopTalk) { model.stopTalk = null; stopControls(); }
  leaving = false;
  $("talk-view").hidden = true;
  el.transcript.hidden = false;
  el.transcript.scrollTop = el.transcript.scrollHeight;
}

/** A chat's @jarvis turn is still writing this talk (gateway.talk_listing). */
const answering = (id) => Boolean(shown?.talks?.find((t) => t.id === id)?.answering);
/** How far that turn is: its tool calls started and answered (gateway.talk_listing). */
const steps = (id) => shown?.talks?.find((t) => t.id === id)?.steps ?? null;

function goLive() {
  // A talk @jarvis is writing stays read-only: the list it sends when the turn ends opens it.
  if (!model.viewing || leaving || model.state.chat_turn || answering(model.viewing)) return;
  leaving = true;
  ask({ type: "talk.open", id: model.viewing });
}

/** Read off the state with stopControls, so a reload keeps it. */
export function talkTurn() {
  const now = Boolean(model.state.chat_turn);
  if (now === turning) return;
  turning = now;
  if (shown) drawList();
  goLive();
}

function talkList(value) {
  if (value && value.error) {
    if (leaving) viewClosed();
    $("talk-status").textContent = value.error;
    return;
  }
  shown = value;
  if (value?.view) view(value.view.id, value.view.messages);
  else if (leaving && value?.current === model.viewing) viewClosed();
  // The turn on screen made another tool call: read it again, so each shows as it is made.
  else if (model.viewing && answering(model.viewing) && steps(model.viewing) !== viewedSteps) {
    viewedSteps = steps(model.viewing);
    ask({ type: "talk.open", id: model.viewing });
  }
  if (value?.current) model.liveTalk = value.current;
  drawList();
  goLive();
}

function drawList() {
  const value = shown;
  const stoppable = model.viewing && answering(model.viewing) ? model.viewing : null;
  if (stoppable !== model.stopTalk) { model.stopTalk = stoppable; stopControls(); }
  const onScreen = model.viewing || value?.current;
  const list = $("talk-list");
  $("talk-status").textContent = !model.viewing ? ""
    : answering(model.viewing) ? "Still answering this chat message: its tool calls show here as it makes them, its reply when it ends."
      : "Reading. The answer goes on; this talk takes over when it ends.";
  // The talk on screen stays listed whatever the pick, so New talk never vanishes from the list.
  const chat = (talk) => talk.source?.kind === "jarvis";
  const talks = ((value && value.talks) || []).filter((talk) => filter === "all" || talk.id === onScreen
    || (filter === "chat") === chat(talk));
  const pages = filter === "all" ? mine : [];
  list.replaceChildren();
  if (!talks.length && !pages.length) {
    list.append(node("p", "empty", filter === "chat" ? "No answers to your chat messages yet."
      : filter === "mine" ? "No talks of yours yet." : "No past talks yet. New talk keeps this one here."));
    return;
  }
  // Newest first, talks and his research together; a talk with no time yet is the new one, on top.
  // Chat talks from one chat (room, app and word) fold under their newest, so a person reads as one row.
  const when = (iso) => (iso ? Date.parse(iso) || 0 : Infinity);
  const folds = new Map();
  const rows = [];
  for (const talk of [...talks].sort((x, y) => when(y.updated) - when(x.updated))) {
    const key = chat(talk) && talk.source.room
      ? [talk.source.network, talk.source.room, talk.source.trigger || "jarvis"].join("\u0000") : "";
    if (key && folds.has(key)) { folds.get(key).push(talk); continue; }
    if (key) folds.set(key, [talk]);
    rows.push({ talk, key, at: when(talk.updated) });
  }
  rows.push(...pages.map((page) => ({ page, at: when(page.modified || page.updated) })));
  rows.sort((a, b) => b.at - a.at);
  for (const { talk, page, key } of rows) {
    if (page) { list.append(researchRow(page)); continue; }
    const fold = key ? folds.get(key) : [talk]; // newest first, as the talks were walked
    const head = fold[0];
    const older = fold.slice(1);
    // Open while one of its older talks is on screen, so the highlighted row is never hidden.
    const open = older.length > 0 && (opened.has(key) || older.some((t) => t.id === onScreen));
    list.append(talkRow(head, value, onScreen, { unread: fold.some((t) => t.unread) }));
    if (!older.length) continue;
    // A thin line under the row, like history.js's subagent fold, so the row keeps its width.
    const more = node("button", "session-fold talk-earlier",
      `${open ? "\u25be" : "\u25b8"} ${older.length} earlier`);
    more.type = "button";
    more.setAttribute("aria-expanded", String(open));
    more.title = `${older.length} earlier talk${older.length > 1 ? "s" : ""} of this chat \u2014 ${open ? "hide" : "show"}`;
    more.onclick = () => {
      if (opened.has(key)) opened.delete(key); else opened.add(key);
      drawList();
    };
    list.append(more);
    if (open) for (const t of older) list.append(talkRow(t, value, onScreen, { inner: true }));
  }
}

/** One talk's row and its cross; `inner` is an earlier talk of a chat, under its fold. */
function talkRow(talk, value, onScreen, { unread = talk.unread, inner = false } = {}) {
  const from = talk.source?.kind === "jarvis";
  const row = node("button", inner ? "session session-older" : "session");
  row.type = "button";
  row.setAttribute("aria-current", String(talk.id === onScreen));
  const title = node("span", "session-title", talk.title);
  if (talk.answering || (talk.id === value.current && model.state.chat_turn)) {
    const dot = node("span", "session-answering");
    dot.title = "Answering";
    dot.setAttribute("role", "img");
    dot.setAttribute("aria-label", "Answering");
    title.prepend(dot);
  }
  // `@claude` and `@axela` calls are jarvis talks too; the word says which one was called.
  const word = `@${talk.source?.trigger || "jarvis"}`;
  if (unread) {
    // Static on purpose: a pulse reads as "answering".
    const dot = node("span", "session-unread");
    dot.title = `Unread ${from ? word : "@jarvis"} answer`;
    dot.setAttribute("role", "img");
    dot.setAttribute("aria-label", dot.title);
    title.prepend(dot);
  }
  row.append(title);
  row.title = `${talk.title} · ${talk.count} messages`
    + (from ? ` · from ${word} in ${talk.source.room || "a chat"} on ${talk.source.network || "chat"}` : "");
  const meta = node("span", "session-meta");
  if (from && !inner) {
    meta.append(node("span", "session-source", [word, talk.source.room || talk.source.network || "chat"]
      .join(" \u00b7 ")));
  }
  meta.append(node("span", "session-when", talk.updated ? shortWhen(talk.updated) : ""));
  row.append(meta);
  // The live talk may have no file yet (gateway.talk_listing): opening it would fail,
  // and going back to it is only a matter of showing it again.
  if (talk.id === value.current) row.onclick = () => { if (model.viewing) { viewClosed(); drawList(); } };
  else if (talk.id !== onScreen) row.onclick = () => ask({ type: "talk.open", id: talk.id });
  // Two clicks, like history.js's bin: confirm() would freeze WebKitGTK. The talk on
  // screen may go too (a new one takes its place); one only viewed during an answer,
  // or an empty new one with no file, keeps no cross.
  const del = node("button", "session-del", "\u00d7");
  del.type = "button";
  del.setAttribute("aria-label", "Delete talk");
  del.title = "Move this talk to the Trash";
  del.disabled = talk.id === value.current ? !talk.updated : talk.id === onScreen;
  del.onclick = () => {
    if (!del.classList.contains("armed")) {
      del.classList.add("armed");
      del.title = "Click again to delete";
      setTimeout(() => { del.classList.remove("armed"); del.title = "Move this talk to the Trash"; }, 3000);
      return;
    }
    ask({ type: "talk.delete", id: talk.id });
  };
  const group = node("div", "session-group");
  group.append(row, del);
  return group;
}

/** A research page he asked for: opens the Research panel on top, on that page. */
function researchRow(page) {
  const row = node("button", "session session-research");
  row.type = "button";
  row.append(node("span", "session-title", page.title || page.slug));
  row.title = `Research: ${page.title || page.slug}`;
  const meta = node("span", "session-meta");
  meta.append(node("span", "session-source", "research"),
              node("span", "session-when", shortWhen(page.modified || page.updated || "")));
  row.append(meta);
  row.onclick = () => { openPanel("research"); showResearch(page.slug); };
  const group = node("div", "session-group");
  group.append(row);
  return group;
}

talk.on("talk.list", talkList);
