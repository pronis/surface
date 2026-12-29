/* The activity stream: rows, sort, filter, the notice runs and the unread count. */

import { alertAsk } from "./checks.js";
import { $, clip, clock, el, MAX_ROWS, model, node, ROW_CAP, svg, text } from "./model.js";
import { link, sendQuiet } from "./wire.js";
import { NAME } from "./name.js";
import { HELD_NOTICE, watchHeld } from "./approvals.js";
import { noticesSeen, showTopNotice } from "./dock.js";
import { stackNotice } from "./notice-stack.js";
import { seam } from "./seam.js";
import { Panel } from "./panel.js";
import { a2uiPage, a2uiPanel, a2uiTitle } from "./a2ui.js";

new Panel("activity", { refresh: () => {} });

// -- the activity stream ----------------------------------------------------

export const rows = new Map(); // toolCallId / messageId -> <li>, for rows that grow in place

/* "priority" lists by the notice's own importance (translate.importance, 0-3),
   newest first within a level; a row the owner has to act on ranks with a
   direct message, every other row with an ordinary notice. "unread" lists the
   rows not yet seen first (.seen), then every other row newest first; only a
   notice or a row from a cockpit terminal can be seen, the engine's own runs
   and tool calls are a log. */
const STREAM_SORT = "pronis.activity-sort";
const ACT_ON = new Set(["approval", "error", "security"]);
let streamSort = "time";
const SORTS = ["time", "priority", "unread"];
{ const kept = window.pronisStore.get(STREAM_SORT); if (SORTS.includes(kept)) streamSort = kept; }
let rowSeq = 0;
const unread = (r) => (r.classList.contains("kind-notice") || r._terminal) && !r.classList.contains("seen");
function ahead(a, b) {
  if (streamSort === "priority" && a._rank !== b._rank) return a._rank > b._rank;
  if (streamSort === "unread" && unread(a) !== unread(b)) return unread(a);
  return a._seq > b._seq;
}

/* A row's kind is a mark, not a word: the word on every notice said nothing.
   Its colour is the kind's, and a notice's is its importance (style.css);
   the word stays on hover and for a screen reader. */
const MARK = { notice: "●", approval: "◆", error: "✕", security: "▲", run: "▸", step: "›",
  tool: "◇", panel: "▣", page: "▤" };
const IMPORTANCE = ["low", "ordinary", "to a group you are in", "for you"];
/* A notice's mark says what sent it: a messenger (translate.is_message), a
   mail client (translate.is_mail), a cockpit terminal, or anything else. Drawn
   in currentColor, so the importance colour still holds. */
const NOTICE_ICON = {
  message: ["message", svg("M2.5 3.5h11v7.5H7l-3 2.5V11H2.5z")],
  mail: ["mail", svg("M2 4h12v8.5H2z M2 4l6 5 6-5")],
  work: ["work message", svg("M2 5.5h12v7.5H2z M6 5.5V3.5h4v2 M2 9h12")],
  terminal: ["terminal notice", svg("M2 3h12v10H2z M4.5 6l2 2-2 2 M8 10.5h3.5")],
  // An answer from Talk (gateway `_announce_reply`, an @jarvis one too): the mark replies had.
  talk: ["answer", "\u275d"],
  // A finished research run (gateway `_run_research`): the page mark its panel row had.
  research: ["research page", "\u25a3"],
  notice: ["notification", svg("M8 2.5a3.5 3.5 0 0 0-3.5 3.5v3L3 11h10l-1.5-2V6A3.5 3.5 0 0 0 8 2.5z M6.5 13a1.5 1.5 0 0 0 3 0")],
};
// New mail the dashboard read itself (translate: mail "dashboard"): an inbox tray, not a client's envelope.
const DASHBOARD_MAIL = svg("M2 9.5l2-6h8l2 6v3.5H2z M2 9.5h3.5l1 1.5h3l1-1.5H14");

/* The toggles beside the sort, one per kind of row, each on or off on its own:
   work (Slack's notices, translate.is_work), messages (every other messenger's),
   mail (a mail client's notices and the dashboard's own new mail, translate.is_mail),
   notices (every other notice but a terminal's), and the agents' rows (the engine's runs, steps, tool calls and
   replies, approvals, and a notice from a cockpit terminal). The five never
   overlap; a row in none of them (an error, a security alert, a panel)
   always shows. style.css hides an off kind by #stream[data-hide~=kind]; the
   count follows. Each page's Activity keeps its own toggles, by page id; the
   old app-wide choice is the default of a page never set. */
const STREAM_FILTER = "pronis.activity-filter";
// The toggles' own key: under STREAM_FILTER a lone "messages" also meant the
// cycling button's "messages only", so hiding one kind came back as two others.
const STREAM_HIDDEN = "pronis.activity-hidden";
const FILTERS = { work: '.row[data-notice="work"]', messages: '.row[data-notice="message"]',
  mail: '.row[data-notice="mail"]',
  notices: '.row.kind-notice:not([data-notice="work"], [data-notice="message"], [data-notice="mail"], [data-notice="terminal"], [data-notice="talk"])',
  agents: '.row:is(.kind-run, .kind-step, .kind-tool, .kind-approval), .row:is([data-notice="terminal"], [data-notice="talk"])' };
// Each toggle shows only its icon; its word is the hover and the spoken name.
const FILTER_ICON = { work: NOTICE_ICON.work[1], messages: NOTICE_ICON.message[1], mail: NOTICE_ICON.mail[1],
  notices: NOTICE_ICON.notice[1],
  agents: svg("M5 5h6v6H5z M7 2.5V5 M9 2.5V5 M7 11v2.5 M9 11v2.5 M2.5 7H5 M2.5 9H5 M11 7h2.5 M11 9h2.5") };
// The single cycling filter these replaced stored one name; "notices" then meant messages too.
const OLD_FILTER = { all: [], messages: ["mail", "notices", "agents"], notices: ["agents"],
  agents: ["work", "messages", "mail", "notices"] };
let hidden = new Set();
let streamPage = "";
function keptFilter() {
  let old = false;
  let kept = window.pronisStore.get(`${STREAM_HIDDEN}.${streamPage}`);
  if (kept === null) {
    old = true;
    kept = window.pronisStore.get(`${STREAM_FILTER}.${streamPage}`) ?? window.pronisStore.get(STREAM_FILTER);
  }
  const names = old && kept in OLD_FILTER ? OLD_FILTER[kept] : (kept || "").split(" ");
  hidden = new Set(names.filter((n) => n in FILTERS));
}
keptFilter();
const countStream = () => {
  const off = [...hidden].map((n) => FILTERS[n]).join(", ");
  el.streamCount.textContent = el.stream.querySelectorAll(off ? `.row:not(${off})` : ".row").length;
};
for (const name of Object.keys(FILTERS)) {
  const btn = node("button", "stream-toggle");
  btn.type = "button";
  btn.dataset.filter = name;
  btn.innerHTML = FILTER_ICON[name];
  btn.addEventListener("click", () => {
    if (!hidden.delete(name)) hidden.add(name);
    window.pronisStore.set(`${STREAM_HIDDEN}.${streamPage}`, [...hidden].join(" "));
    filterStream();
  });
  $("stream-filter").append(btn);
}
function filterStream() {
  for (const btn of $("stream-filter").children) {
    const name = btn.dataset.filter, on = !hidden.has(name);
    btn.setAttribute("aria-pressed", String(on));
    btn.setAttribute("aria-label", name);
    btn.title = `${on ? "Showing" : "Hiding"} ${name}; click to ${on ? "hide" : "show"} them`;
  }
  el.stream.dataset.hide = [...hidden].join(" ");
  countStream();
}
/* Every notice not yet seen is read at once: one frame with their keys, which
   the gateway replays like a click on each line, and no app is clicked. */
$("stream-read").innerHTML = svg("M3 8.5l3 3 7-7");
$("stream-read").addEventListener("click", () => {
  const keys = [];
  for (const li of el.stream.querySelectorAll(".kind-notice:not(.seen)")) {
    li.classList.add("seen");
    keys.push(...(li._keys || [li._key]).filter(Boolean));
  }
  showTopNotice();
  if (keys.length) link.send({ type: "notification.open", keys });
});
/* One notice read, as its row clicked. Through the gateway (key only, so the
   sending app is not clicked too): a reload of the page replays the feed, and
   the replay of notification.seen is what keeps the row dim. */
function readNotice(li) {
  li.classList.add("seen");
  showTopNotice();
  if (li._keys?.length > 1) link.send({ type: "notification.open", keys: li._keys });
  else if (li._key) link.send({ type: "notification.open", key: li._key });
}
// The × left of the track reads the orange line's notice; the next one takes the line.
$("deck-read").onmousedown = (e) => e.preventDefault(); // never takes the focus out of a terminal
$("deck-read").addEventListener("click", () => {
  const li = el.dockSay._row;
  if (li && el.dockSay.classList.contains("notice") && !li.classList.contains("seen")) readNotice(li);
});
document.addEventListener("pronis:layout", (e) => {
  if (!e.detail.current) return;
  streamPage = e.detail.current.id;
  keptFilter();
  filterStream();
});
filterStream();

/* WebKitGTK has no scroll anchoring: a row put in above what the owner was
   reading pushed the list down under the wheel, a jump per event. The first
   row in view is kept where it was across every change to the list; at the
   top the list stays at the top, so new rows still show. style.css turns
   Chrome's own anchoring off on .stream, so both engines run this one. */
let anchor = null;
el.stream.addEventListener("scroll", () => {
  anchor = null;
  if (el.stream.scrollTop <= 0) return;
  const box = el.stream.getBoundingClientRect().top;
  for (const row of el.stream.children) {
    const r = row.getBoundingClientRect();
    if (r.bottom > box) { anchor = { row, at: r.top - box }; return; }
  }
}, { passive: true });
new MutationObserver(() => {
  if (!anchor?.row.isConnected || el.stream.scrollTop <= 0) return;
  el.stream.scrollTop += anchor.row.getBoundingClientRect().top - el.stream.getBoundingClientRect().top - anchor.at;
}).observe(el.stream, { childList: true });

export function pushRow(kind, label, preview, ts, key, rank) {
  const li = node("li", "row kind-" + kind);
  li._rank = rank ?? (ACT_ON.has(kind) ? 3 : 1);
  li.dataset.kind = kind;
  li.dataset.rank = li._rank;
  const mark = node("span", "tag", MARK[kind] || "•");
  mark.title = kind === "notice" ? `notice, ${IMPORTANCE[li._rank] || li._rank}` : kind;
  mark.setAttribute("aria-label", mark.title);
  li.append(node("time", null, clock(ts)), mark, node("span", "label", label));
  const code = node("code", "preview");
  li.append(code);
  li._preview = code;
  li._seq = ++rowSeq;
  setPreview(li, preview);
  el.stream.insertBefore(li, [...el.stream.children].find((r) => ahead(li, r)) || null);
  // ponytail: under "priority" the trim drops the lowest-ranked rows, not the oldest.
  while (el.stream.children.length > MAX_ROWS) el.stream.lastElementChild.remove();
  if (key) rows.set(key, li);
  countStream();
  return li;
}

/* A row from a cockpit terminal (a notice, an approval) is seen once that terminal is on screen,
   on the page shown and the window in view; its row fades (style.css .seen).
   The newest one seen per terminal is kept: a reload of the page (a window
   restart) replays the feed, and the replay would bring those rows back lit
   until each tab was shown again. A closed window hides the page, which
   `visibilityState` reports, so nothing is seen while it is closed. */
const TERMINAL_SEEN = "pronis.activity.terminal-seen";
const terminalSeenAt = () => { try { return JSON.parse(window.pronisStore.get(TERMINAL_SEEN)) || {}; } catch { return {}; } };
function terminalSeen() {
  const screen = document.getElementById("terminal-screen");
  const name = screen?.dataset.tab;
  if (!name || document.visibilityState !== "visible" || !screen.checkVisibility?.()) return;
  let newest = 0;
  for (const li of el.stream.querySelectorAll(".row:not(.seen)")) {
    if (li._terminal === name) {
      li.classList.add("seen");
      newest = Math.max(newest, li._key || 0);
    }
  }
  showTopNotice();
  const map = terminalSeenAt();
  if (newest > (map[name] || 0)) {
    map[name] = newest;
    window.pronisStore.set(TERMINAL_SEEN, JSON.stringify(map));
  }
}
for (const type of ["pronis:terminal-shown", "pronis:layout", "visibilitychange"]) {
  document.addEventListener(type, terminalSeen);
}
/** Ties a row to the terminal it came from; already seen if that terminal was shown since. */
export function fromTerminal(row, terminal, ts) {
  if (!terminal) return row;
  Object.assign(row, { _terminal: terminal, _key: ts });
  if (ts <= (terminalSeenAt()[terminal] || 0)) row.classList.add("seen");
  terminalSeen();
  if (streamSort === "unread") sortStream(); // placed before it could count as unread
  return row;
}
/* An approval's terminal by its id: resolving one deletes it from the
   model, and its resolved row still came from that terminal. */
export const approvalTerminal = new Map();

/** The row keeps the whole text; the line shows it capped, an open row in full. */
export function setPreview(li, v) {
  li._full = text(v);
  li._preview.textContent = li.classList.contains("open") ? li._full : clip(li._full, ROW_CAP);
}

// A click opens the row onto its whole text and closes it again. A click that
// ends a text selection is a copy, not a toggle; a double-click is what leads
// somewhere (below), and its second click toggles nothing.
el.stream.addEventListener("click", (e) => {
  const li = e.target.closest(".row");
  // The icon only names its sender on hover: a click on it reads nothing and opens nothing.
  if (!li || e.target.closest(".tag") || e.detail > 1 || String(getSelection())) return;
  // A notice clicked is read.
  if (li.classList.contains("kind-notice") && !li.classList.contains("seen")) readNotice(li);
  // One row open at a time: opening this one closes the last.
  for (const other of el.stream.querySelectorAll(".row.open")) {
    if (other !== li) { other.classList.remove("open"); setPreview(other, other._full); }
  }
  li.classList.toggle("open");
  setPreview(li, li._full);
});

/* The panel a row of each kind leads to when nothing more exact is known: a
   panel or page where it was drawn, an approval in its
   list, a run in the ledger. A notice names its own (gateway `_announce`). */
const KIND_OPENS = { panel: "panels", page: "page", approval: "approvals", run: "ledger" };

// A double-click opens where the row came from, as a click on its popup card does.
el.stream.addEventListener("dblclick", (e) => {
  const li = e.target.closest(".row");
  if (!li || e.target.closest(".tag")) return;
  getSelection().removeAllRanges(); // the word a double-click selects is not a copy
  openRow(li);
});

/** The text typed into a new Claude Code's box for a notice that leads nowhere
    else. The ask comes first: the server makes it one line and cuts its end
    (tmux.clean_prefill). `value.key` names the background job (its prefix) when
    the sender gave one. */
function askAbout(value, timestamp) {
  // An alert about this computer (senses' adapters/machine.py names it so) has a better ask than a job's notice.
  if (String(value.key).startsWith("health:")) {
    return alertAsk({ key: value.key.slice("health:".length), title: value.summary, text: value.body });
  }
  // The first-steps notice (handlers/speech.py): the steps live on the page, past the 700 characters typed.
  if (value.key === "first-steps") {
    return "Follow docs/how-to/get-to-know-this-computer.agent.md with me: look first without changing anything, ask before every change.";
  }
  const job = value.key ? String(value.key).split(":")[0] : "";
  return [
    `Look into this ${NAME} notice${job ? ` from the background job \`${job}\`` : ""} (jobs' code is under background/ in the composition).`,
    `Arrived ${new Date(timestamp * 1000).toLocaleString()}.`,
    value.key && `Key: ${value.key}.`,
    `${value.summary || value.app || NAME}:`,
    value.body,
  ].filter(Boolean).join(" ");
}

/** What a row leads to: its terminal, Messages on its message, its app's own
    action, its web link (the window hands it to the browser), the panel its
    kind belongs to, or a new agent (the Terminal panel's ask setting, Claude Code by default) about a composition notice. Any other
    notice leads nowhere. A row's double-click and its card. */
function openRow(li) {
  const opens = li._open || (KIND_OPENS[li.dataset.kind] && { surface: KIND_OPENS[li.dataset.kind] });
  if (li._terminal) window.openTerminal?.(li._terminal);
  // An alert about this computer: the tab behind it, with what to ask of it typed in. Closed since: a new agent, below.
  else if (li._tab && window.openTerminal?.(li._tab.name)) sendQuiet({ type: "health.tell", key: li._tab.alert, tab: li._tab.name });
  else if (li._cinny) window.openMessages?.(li._cinny);
  else if (li._action && li._nid && link.isOpen()) {
    link.send({ type: "notification.open", key: li._key, id: li._nid });
    // Its app cannot raise itself without an activation token we cannot mint:
    // the window asks the compositor to (cards.focus_source).
    if (li._pids) window.webkit?.messageHandlers?.pronis?.postMessage({ focus: li._pids });
  } else if (li._url) {
    window.open(li._url, "_blank", "noopener");
  } else if (li._ask) {
    window.startTerminal?.(window.askAgent?.() ?? "claude", { cd: "@composition", prefill: li._ask });
  } else if (opens) {
    document.dispatchEvent(new CustomEvent("pronis:jump", { detail: { surface: opens.surface } }));
    if (opens.slug) sendQuiet({ type: "research.read", slug: opens.slug });
    // An @jarvis answer's notice: the talk it was written into (the messages addon's jarvis_live.on_hit).
    if (opens.talk) sendQuiet({ type: "talk.open", id: opens.talk });
  }
}

/* An answer's card beside the orb, clicked: the window opens the cockpit and calls this
   (window.open_talk), the same as its Activity row's double-click. */
window.openTalk = (id) => {
  document.dispatchEvent(new CustomEvent("pronis:jump", { detail: { surface: "talk" } }));
  sendQuiet({ type: "talk.open", id });
};

/* A notice on a page without the Activity panel: the orb's toast would have
   shown it, but the window draws those only at the orb's size, so it floats in
   #notify-stack instead, as a parked approval does (approvals.js). It goes after
   TOAST_MS, on its ×, or once a page with the panel is shown; a click opens what
   its row would and marks it seen. Quiet notices (do not disturb) never come here. */
const TOAST_MS = 12000; // avatar/index.html's own TOAST_MS
const TOASTS_MAX = 3;
const toasts = $("notice-toasts");

function streamShown() {
  const panel = el.stream.closest("[data-surface]");
  return !!panel && !panel.hidden;
}

/* The talk `id` on screen: the live one, shown (`model.viewing` is another one being read). An
   @jarvis answer names its own talk, which is not this one unless it is live. */
function talkWatched(id) {
  const panel = el.transcript.closest("[data-surface]");
  return document.visibilityState === "visible" && !!panel && !panel.hidden && !model.viewing
    && id === model.liveTalk;
}

function toastNotice(row, value) {
  if (!toasts || document.hidden || streamShown()) return;
  for (const old of toasts.children) if (old._row === row || old._same === row._line) old.remove();
  const card = node("div", "notice-toast");
  card._row = row;
  card._same = row._line;
  card.title = row.title ? row.title.replace("Double-click", "Click") : "Click to mark it seen";
  const close = node("button", "close", "×");
  close.title = "Put it away";
  close.onmousedown = (e) => e.preventDefault(); // never takes the focus out of a terminal
  close.onclick = (e) => { e.stopPropagation(); card.remove(); };
  card.append(close, node("p", "app", value.app || NAME));
  if (value.summary && value.summary !== value.app) card.append(node("h3", null, value.summary));
  if (value.body) card.append(node("p", "body", value.body));
  card.onmousedown = (e) => e.preventDefault();
  card.onclick = () => {
    card.remove();
    if (!row._action && link.isOpen()) link.send({ type: "notification.open", key: row._key });
    openRow(row);
  };
  toasts.prepend(card);
  while (toasts.children.length > TOASTS_MAX) toasts.lastElementChild.remove();
  setTimeout(() => card.remove(), TOAST_MS);
}

document.addEventListener("pronis:layout", () => { if (toasts && streamShown()) toasts.replaceChildren(); });

function sortStream() {
  const btn = $("stream-sort");
  btn.textContent = streamSort === "time" ? "newest" : streamSort;
  btn.setAttribute("aria-pressed", String(streamSort !== "time"));
  el.stream.append(...[...el.stream.children].sort((a, b) => (ahead(a, b) ? -1 : 1)));
}
// A row turning seen while sorted by unread drops below the ones still unread.
new MutationObserver(() => { if (streamSort === "unread") sortStream(); })
  .observe(el.stream, { subtree: true, attributeFilter: ["class"] });
$("stream-sort").addEventListener("click", () => {
  streamSort = SORTS[(SORTS.indexOf(streamSort) + 1) % SORTS.length];
  window.pronisStore.set(STREAM_SORT, streamSort);
  sortStream();
});
sortStream();

export function amend(key, extra, cls) {
  const li = rows.get(key);
  if (!li) return null;
  if (extra !== undefined) setPreview(li, extra);
  if (cls) li.classList.add(cls);
  return li;
}

function notificationSeen(value, ev) {
  // One notice let go: its card clicked (key) or closed by its app (id).
  // "before" is only this page on screen, which is not having read a row.
  for (const li of el.stream.querySelectorAll(".kind-notice")) {
    // A daemon id counts from 1 again after a restart: only this run's rows carry it.
    if ((value.id && li._nid === value.id && li._thread === ev.threadId)
        || (value.key && li._key === value.key)
        || value.keys?.includes(li._key)) li.classList.add("seen");
  }
  showTopNotice();
}

export function notificationRead(value, ev) {
  /* The engine's push channel: a message the system chose to send, rather
     than a reply to a turn. It reached this page already and matched no
     branch here, so it went nowhere — the dock is where it belongs. */
  // A summary that only repeats the app name ("Claude Code") says nothing
  // the label column doesn't already.
  const summary = value.summary === value.app && value.body ? "" : value.summary;
  const said = [summary, value.body].filter(Boolean).join(" — ");
  const rank = value.importance ?? 1;
  // An app that sends the same notice again (a device plugged, a site nagging
  // every second) gets one row, the newest, not one per send.
  const same = `${value.app || NAME}\n${said}`;
  /* Notices from one sender (a messenger's summary is the person or the room)
     are one row, newest text first, until that row is seen: the next one then
     starts a new row. The run's keys ride along so a click reads all of them. */
  const group = `${value.app || NAME}\n${value.summary || ""}\n${value.terminal || ""}`;
  const run = [...el.stream.querySelectorAll(".kind-notice:not(.seen)")].find((li) => li._group === group)
    // The same text again, even after its row was seen: the new row carries the old one's count.
    || [...el.stream.querySelectorAll(".kind-notice")].find((li) => li._same === same);
  const { bodies, keys, count } = stackNotice(
    run && { bodies: run._bodies, keys: run._keys, count: run._count || 1, ref: run._ref },
    value.body, ev.timestamp, value.ref);
  run?.remove();
  // A notice its sender named (`ref`) replaces the row it sent under that name before: one row
  // per update, its "started" turned into its "done" (owner, 2026-12-09).
  for (const li of el.stream.querySelectorAll(".kind-notice")) {
    if (li._same === same || (value.ref && li._ref === value.ref)) li.remove();
  }
  const shown = count > 1
    ? [summary ? `${summary} ×${count}` : `×${count}`, bodies.join("\n")].filter(Boolean).join(" — ") : said;
  const row = pushRow("notice", value.app || NAME, shown, ev.timestamp, undefined, rank);
  const sender = value.work ? "work" : value.mail ? "mail" : value.message ? "message"
    : value.terminal ? "terminal" : value.open?.talk ? "talk"
    : value.open?.surface === "research" ? "research" : "notice";
  const tag = row.querySelector(".tag");
  row.dataset.notice = sender;
  const inDashboard = value.mail === "dashboard";
  tag.innerHTML = inDashboard ? DASHBOARD_MAIL : NOTICE_ICON[sender][1];
  // The icon stands for the app: its name is on hover (style.css hides the label).
  tag.title = inDashboard ? `new mail in the dashboard, to ${value.app}, ${IMPORTANCE[rank] || rank}`
    : `${NOTICE_ICON[sender][0]} from ${value.app || NAME}, ${IMPORTANCE[rank] || rank}`;
  tag.setAttribute("aria-label", tag.title);
  countStream();
  // A run's row is never a repeat to drop: that would take its earlier messages with it.
  Object.assign(row, { _key: ev.timestamp, _keys: keys, _group: group, _bodies: bodies, _count: count,
    _nid: value.id, _thread: ev.threadId, _same: bodies.length > 1 ? null : same,
    _at: ev.timestamp ? ev.timestamp * 1000 : Date.now(), _line: `${value.app || NAME}: ${said}`,
    _quiet: !!value.quiet, _ref: value.ref });
  fromTerminal(row, value.terminal, ev.timestamp);
  // An answer that lands while its talk is on screen was read as it was written: no toast, no line.
  if (value.open?.talk && !ev.replay && talkWatched(value.open.talk)) {
    row.classList.add("seen");
    sendQuiet({ type: "notification.open", key: ev.timestamp });
  }
  showTopNotice(!value.quiet && !row.classList.contains("seen"));
  /* Claude Code holding a peer session's message: a question with no hook
     behind it (terminal.HELD_TITLE), so the card is ours (approvals.js), and the
     gateway answers it with keys into that pane. Only a traced terminal gets
     one — anywhere else there is no pane to answer. */
  if (value.terminal && value.app === "Claude Code" && String(value.body).includes(HELD_NOTICE)) {
    watchHeld(value.terminal);
  }
  // What a double-click opens (the stream's dblclick handler), as the toast
  // beside the orb does: the terminal it was sent from, Messages on that
  // message, the app itself when it takes a click, or the link it carries.
  if (value.terminal) row.title = `Double-click to open ${value.terminal}`;
  // A Messages notice from before routes were sent (9227d8c) opens Messages unchosen.
  if (value.cinny || value.app === "Messages") {
    row._cinny = value.cinny || "/home/";
    row.title = "Double-click to open in Messages";
  } else if (!value.terminal && value.action) {
    row._action = value.action;
    row._pids = value.pids;
    row.title = `Double-click to open ${value.app || "it"}`;
  } else if (!value.terminal && value.url) {
    row._url = value.url;
    row.title = "Double-click to open its link";
  } else if (!value.terminal && value.open) {
    row._open = value.open;
    row.title = "Double-click to open it";
  } else if (!row.title && (value.app === NAME || value.app === "HAI OS") && (!value.quiet || value.key) && rank > 0) {
    // Nowhere to lead: the notice itself goes to a new Claude Code, typed into
    // its input box and left for the owner to read and send (openRow). Only this
    // composition's own condition notices: another app's, a quiet report or a low one
    // (a merge done) is nothing for Claude to look into. A keyed one is a job's
    // `notice`, never sent quiet: its quiet is do not disturb, which hides the toast only.
    row._ask = askAbout(value, ev.timestamp);
    row.title = "Double-click to ask about it";
    if (value.key) row.dataset.noticeKey = value.key; // the welcome tour rings the first-steps line by it
    if (value.tab && String(value.key).startsWith("health:")) {
      row._tab = { name: value.tab, alert: value.key.slice("health:".length) };
      row.title = `Double-click to open ${value.tab} with a message typed in, not sent`;
    }
  }
  if (row.title) row.classList.add("to-terminal");
  if (!ev.replay && !value.quiet && !row.classList.contains("seen")) toastNotice(row, value);
}

seam.socket.on("security.event", (value, ev) => pushRow("security", value.event || "security", value, ev.timestamp));
seam.socket.on("notification.seen", notificationSeen);
seam.socket.on("notification", (value, ev) => {
  notificationRead(value, ev);
  // A reply's notice (gateway `_announce_reply`) landing while the cockpit is on screen was read here.
  if (value.open?.talk && (value.app === NAME || value.app === "HAI OS") && !ev.replay) noticesSeen();
});

// The a2ui panels and page are drawn by a2ui.js, which panel.js imports: their Panels and frames sit
// here instead, where a Panel can be built, and each frame's Activity row follows its drawing.
const panels = new Panel("panels", { refresh: () => {} });
const page = new Panel("page", { refresh: () => {} });
panels.on("a2ui.panel", (value, ev) => {
  a2uiPanel(value, ev);
  // A research page arrives with its "Research finished" notice, which is its one Activity line.
  if (ev.source !== "research") pushRow("panel", "panel", a2uiTitle(value), ev.timestamp);
});
page.on("a2ui.page", (value, ev) => {
  a2uiPage(value, ev);
  pushRow("page", "page", a2uiTitle(value), ev.timestamp);
});
