/* Past coding sessions (transcripts.py, over the socket): the list, and reading one. */

import { openReader, readerMessage, renderTurns } from "./reader.js";
import { el, model, node, svg } from "./model.js";
import { link, send } from "./wire.js";
import { Panel } from "./panel.js";

// app.js sends the first history request on every socket open, so this Panel has nothing of its own to ask.
const past = new Panel("history", { refresh: () => {} });

// -- past coding sessions (transcripts.py, over the socket) ------------------
//
// The board can say how many sessions each agent has left behind; it cannot
// say what happened in one, because a transcript may not go in the snapshot
// file (that file is served with no token at all). So the list and the reading
// both come over this socket, on request, and neither is broadcast or logged.

const view = () => `${model.historyOrder} ${model.historyQuery}`;
// The session whose bin is armed: a refresh redraws the list between the two presses.
let armed = null;

export function renderHistory() {
  el.history.replaceChildren();
  // The old view's rows under the new order's name or words read as a broken filter (owner, 2026-12-11).
  if (model.historyShown !== view()) {
    el.historyCount.textContent = "…";
    el.history.append(node("p", "empty", model.historyQuery ? "Searching the sessions…" : "Reading the sessions…"));
    return;
  }
  el.historyCount.textContent = model.history.length;
  if (!model.history.length) {
    el.history.append(node("p", "empty", model.historyQuery
      ? `No ${model.historyOrder === "saved" ? "saved " : ""}session has “${model.historyQuery}” in its title or folder.`
      : model.historyOrder === "saved"
      ? "No saved sessions. The star on a session's row, or the save button left of a terminal tab's stop, keeps one here." :
      "No coding-agent sessions found. Claude Code and oh-my-pi write one log per session; this reads them where they already are."));
    return;
  }
  for (const session of model.history) {
    const row = node("button", "session");
    row.type = "button";
    const title = node("span", "session-title", session.title || "(untitled session)");
    if (model.saved.has(session.id)) {
      title.prepend(node("span", "session-saved", "\u2605"));
      title.title = "Saved for later";
    }
    row.append(title);
    // One line per session, so more fit: the folder's own name and a bare age; the rest is in the tooltip.
    const meta = node("span", "session-meta");
    if (session.agent !== "claude-code") meta.append(node("span", "chip", session.launcher || session.agent));
    meta.append(
      node("span", "session-where", folderName(session.project)),
      node("span", "session-when", session.at ? shortSince(session.at) : ""),
    );
    row.append(meta);
    row.title = `${session.title || session.id}\n${session.launcher || session.agent} · ${session.project || "—"}`
      + (session.at ? ` · ${sinceEpoch(session.at)}` : "");
    row.onclick = () => openSession(session);
    // An open session's log is still being written: its bin is off, and play
    // jumps to the tab it runs in rather than resuming it a second time.
    const tab = window.terminalFor?.(session.id);
    // A bin, two clicks like edit mode's ×: confirm() would freeze WebKitGTK. The
    // log goes to the desktop Trash, its subagents with it.
    const del = node("button", "session-del");
    del.innerHTML = svg("M2.5 4.5h11 M6.5 4.5V2.5h3v2 M4 4.5l.75 9h6.5l.75-9 M6.75 7v4 M9.25 7v4");
    del.setAttribute("aria-label", "Delete session");
    del.type = "button";
    del.title = tab ? "Open in a terminal tab; close it there to delete" : "Move this session to the Trash";
    del.disabled = !!tab;
    if (!tab && armed === session.id) {
      del.classList.add("armed");
      del.title = "Click again to delete";
    }
    del.onclick = () => {
      if (armed !== session.id) {
        armed = session.id;
        del.classList.add("armed");
        del.title = "Click again to delete";
        setTimeout(() => {
          if (armed !== session.id) return;
          armed = null;
          const now = [...el.history.querySelectorAll(".session-del.armed")];
          for (const b of now) { b.classList.remove("armed"); b.title = "Move this session to the Trash"; }
        }, 3000);
        return;
      }
      armed = null;
      link.send({ type: "transcript.delete", agent: session.agent, id: session.id });
    };
    const play = node("button", "session-play", tab ? "\u2197" : "\u25b6");
    play.type = "button";
    // The launcher is the table key the gateway found for the session's profile; none means none passes it.
    const launcher = session.launcher;
    play.title = tab ? "Go to the tab this session is open in"
      : launcher ? "Resume this session in a terminal" : `No launcher passes this session's profile`;
    play.disabled = !tab && !launcher;
    play.onclick = () => tab ? window.openTerminal?.(tab) : window.startTerminal?.(
      launcher, { cd: session.project, resume: session.id });
    // Save or unsave from the list too, the same set as the terminal tab's button.
    const saved = model.saved.has(session.id);
    const star = node("button", saved ? "session-star on" : "session-star", saved ? "\u2605" : "\u2606");
    star.type = "button";
    star.title = saved ? "Saved; click to unsave" : "Save for later";
    star.setAttribute("aria-pressed", String(saved));
    star.onclick = () => window.saveSession(session.id, !saved);
    const children = session.subagents || [];
    const group = node("div", "session-group");
    if (!children.length) {
      group.append(row, play, star, del);
      el.history.append(group);
      continue;
    }
    // The fold is its own button beside the row, never the row's click: the
    // row reads the session, the caret shows what it spawned. Left, because
    // WebKitGTK's overlay scrollbar takes every click on the panel's right edge.
    const open = expandedSessions.has(session.id);
    const fold = node("button", "session-fold", `${open ? "▾" : "▸"} ${children.length}`);
    fold.type = "button";
    fold.title = `${children.length} subagent${children.length > 1 ? "s" : ""} — ${open ? "hide" : "show"}`;
    fold.setAttribute("aria-expanded", String(open));
    fold.onclick = () => {
      if (open) expandedSessions.delete(session.id); else expandedSessions.add(session.id);
      renderHistory();
    };
    group.append(fold, row, play, star, del);
    el.history.append(group);
    if (!open) continue;
    for (const child of children) {
      const sub = node("button", "session subagent");
      sub.type = "button";
      sub.append(node("span", "session-title", child.title || child.id));
      const subMeta = node("span", "session-meta");
      subMeta.append(
        node("span", "chip", child.kind || "subagent"),
        node("span", "session-when", child.at ? shortSince(child.at) : ""),
      );
      sub.append(subMeta);
      sub.title = child.title || child.id;
      sub.onclick = () => openSession({ ...child, agent: session.agent, project: session.project });
      el.history.append(sub);
    }
  }
}

const expandedSessions = new Set();
// The list is a scan of the logs on disk, asked for on open: a session opened, resumed or
// closed in a tab changes it (a new row, a new order), so it is asked again then. A new
// session's log may appear only with its first turn, so while an open one is missing,
// each turn a tab begins or ends asks too. The saved view and a search may never list a new one.
document.addEventListener("pronis:terminal-sessions", () => { renderHistory(); askHistory(); });
document.addEventListener("pronis:terminal-state", () => {
  if (model.historyOrder === "saved" || model.historyQuery) return;
  const listed = new Set(model.history.map((s) => s.id));
  if ((window.terminalSessions?.() || []).some((id) => !listed.has(id))) askHistory();
});

export const askHistory = () => {
  link.send({ type: "transcripts", limit: model.historyLimit, order: model.historyOrder, query: model.historyQuery });
};

// Asked once the typing pauses: the gateway looks through every session's title and folder.
let typing;
el.historySearch.oninput = () => {
  clearTimeout(typing);
  typing = setTimeout(() => {
    const query = el.historySearch.value.trim();
    if (query === model.historyQuery) return;
    model.historyQuery = query;
    renderHistory();
    askHistory();
  }, 250);
};

// The terminal panel's save button (terminal.js) goes through here: one copy
// of the saved set, kept by the gateway, mirrored on this page.
window.sessionSaved = (id) => model.saved.has(id);
window.saveSession = (id, on) => link.send({ type: "transcript.save", id, on });

el.historyCount.onclick = () => {
  model.historyLimit = model.historyLimit === 50 ? 100 : 50;
  el.historyCount.title = `Show the newest ${model.historyLimit === 50 ? 100 : 50}`;
  askHistory();
};

// Started or last used: a session resumed days later sits at the top by use
// and where it began by start; the file's mtime said neither. Saved lists the
// saved sessions alone, by use.
const ORDERS = {
  used: ["by use", "Ordered by when each was last used; click to order by when it started"],
  started: ["by start", "Ordered by when each session started; click to show only the saved ones"],
  saved: ["saved", "Only the sessions saved for later, by use; click to show every session by use"],
};
el.historyOrder.onclick = () => {
  const names = Object.keys(ORDERS);
  model.historyOrder = names[(names.indexOf(model.historyOrder) + 1) % names.length];
  [el.historyOrder.textContent, el.historyOrder.title] = ORDERS[model.historyOrder];
  renderHistory();
  askHistory();
};

// The per-agent store lines (snapshot.js) are reference, not the list: closed
// until asked for, and the choice kept for this viewer.
const DETAILS = "pronis.history.details";
const showDetails = (open) => {
  el.historyDetails.setAttribute("aria-expanded", String(open));
  el.historyDetails.closest(".panel").classList.toggle("details-open", open);
};
showDetails(window.pronisStore.get(DETAILS) === "1");
el.historyDetails.onclick = () => {
  const open = el.historyDetails.getAttribute("aria-expanded") !== "true";
  showDetails(open);
  window.pronisStore.set(DETAILS, open ? "1" : "0");
};

export const sinceEpoch = (seconds) => {
  const mins = Math.round((Date.now() - seconds * 1000) / 60000);
  if (!Number.isFinite(mins)) return "";
  if (mins < 60) return `${mins}m ago`;
  if (mins < 1440) return `${Math.round(mins / 60)}h ago`;
  return `${Math.round(mins / 1440)}d ago`;
};

// "2m", "8h", "3d": the age at a glance, where "2m ago" lost its end to the ellipsis.
const shortSince = (seconds) => sinceEpoch(seconds).replace(/ ago$/, "");
const folderName = (path) => String(path || "").split("/").filter(Boolean).pop() || "—";

const shortProject = (path) => {
  const parts = String(path || "").split("/").filter(Boolean);
  return parts.length > 2 ? parts.slice(-2).join("/") : (path || "—");
};

function openSession(session) {
  openReader(session.title || session.id, `${session.agent} · ${shortProject(session.project)}`);
  readerMessage("Reading the session…");
  send({ type: "transcript", agent: session.agent, id: session.id });
}

export function transcriptList(value) {
  // An answer to an earlier click can land after the latest one's. An error names no view.
  if (value.order && (value.order !== model.historyOrder || value.limit !== model.historyLimit
    || (value.query ?? "") !== model.historyQuery)) return;
  model.historyShown = view();
  model.history = value.sessions || [];
  if (value.saved) setSaved(value.saved);
  renderHistory();
}

export function transcriptSaved(value) {
  if (value.error) return;
  setSaved(value.saved);
  // In the saved view an unsaved row leaves and a saved one may join it.
  if (model.historyOrder === "saved") askHistory(); else renderHistory();
}

function setSaved(ids) {
  model.saved = new Set(ids);
  document.dispatchEvent(new CustomEvent("pronis:sessions-saved"));
}

export function transcriptDeleted(value) {
  if (value.error) readerMessage(value.error);
  else {
    model.history = model.history.filter((s) => !(s.agent === value.agent && s.id === value.id));
    renderHistory();
  }
}

export function transcriptRead(value) {
  if (value.error) readerMessage(value.error);
  else {
    const host = openReader(value.title || value.id,
      `${value.agent} · ${shortProject(value.project)} · ${value.messages} messages`);
    renderTurns(host, value);
  }
}

past.on("transcript.list", transcriptList);
past.on("transcript.saved", transcriptSaved);
past.on("transcript.deleted", transcriptDeleted);
past.on("transcript.read", transcriptRead);
