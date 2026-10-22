/* The Inbox panel: notifications from the apps (and people) the owner picked,
   one card per conversation, with a reply the local model drafted for him to
   edit. Nothing is ever sent from here: approving copies the reply to the
   clipboard and opens the app, where he sends it himself. This module owns the
   DOM inside `[data-surface="inbox"]` only; app.js holds the socket and hands
   in `send`.

   Wire shapes (src/hai_surface/inbox.py), every answer a private CUSTOM frame:
     -> {"type":"inbox"}                                   <- inbox.read View
     -> {"type":"inbox.prefs", apps:[{name, on, draft}], people:[str], read_clears?:bool, tab_count?:bool}   <- inbox.read
     -> {"type":"inbox.draft", id, text}   the owner's edit  <- inbox.read
     -> {"type":"inbox.redraft", id}       a fresh draft, announced by inbox.changed
     -> {"type":"inbox.done", id, how:"replied"|"dismissed", text?}       <- inbox.read
     -> {"type":"inbox.reopen", id}                          <- inbox.read
     -> {"type":"inbox.open", id}          the app's desktop entry
                                           <- inbox.opened {ok, how, error?}
   A thread whose `open.kind` is "messages" opens Cinny's route here instead
   (window.openMessages, chat.js). The gateway pushes a raw
   {"type":"inbox.changed", waiting} on connect and on every change; app.js
   hands it to inboxChanged, which asks again. A refused request answers
   {error}, shown on the note line.
   View: {waiting, threads:[{id, app, who, state, priority, messages:[{at, text,
   from_me?, who?}], draft, notes:[{point, note, from:[message]}], drafting, edited, draft_error,
   stale, replied_text,
   first_at, last_at, open:{kind, cinny?}}], apps:[{name, on, draft, installed,
   messaging, seen, last_at}], people:[str], draft_enabled}
   Message text comes from strangers — textContent only, never innerHTML. */

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

const button = (text, cls, onclick) => {
  const b = node("button", cls, text);
  b.type = "button";
  b.onclick = onclick;
  return b;
};

// What the Morning page's "Waiting on you" holds at most.
const MORNING_ROWS = 8;

let send = null;
let last = null;
// A view that arrived while the owner was typing or mid-click: drawn once he
// lets go, so a repaint never throws away half a reply or eats a click.
let pending = null;
let pressing = false;
// The thread the Morning page asked to see, highlighted on the next paint.
let focusId = null;

function ago(seconds) {
  if (!Number.isFinite(seconds)) return "";
  const s = Math.max(0, Date.now() / 1000 - seconds);
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

function note(text) {
  $("inbox-note").textContent = text || "";
}

function ask(message) {
  if (!send(message)) note("Not connected to the gateway — try again once the dot is green.");
}

/* The clipboard, inside the click that asked for it: the async API first, a
   hidden textarea and execCommand where it is missing or refused. */
function fallbackCopy(text) {
  const area = node("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  area.style.pointerEvents = "none";
  document.body.append(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  area.remove();
  return ok;
}

function copy(text) {
  const failed = () => note("The reply could not be copied: select it under Handled and copy it by hand.");
  try {
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(text).catch(() => { if (!fallbackCopy(text)) failed(); });
      return;
    }
  } catch { /* fall through to the textarea */ }
  if (!fallbackCopy(text)) failed();
}

function openApp(thread) {
  const how = thread.open?.kind;
  if (how === "messages") {
    if (window.openMessages && thread.open.cinny) window.openMessages(thread.open.cinny);
    else note("Messages is not available on this page.");
  } else if (how === "desktop") {
    ask({ type: "inbox.open", id: thread.id });
  }
}

let readClears = true; // the last view's choice, sent back with every prefs save
let tabCount = true; // the same, for the waiting count on the page tab

function savePrefs(apps, people) {
  note("saving…");
  ask({
    type: "inbox.prefs",
    apps: apps.map((a) => ({ name: a.name, on: !!a.on, draft: !!a.draft })),
    people,
    read_clears: readClears,
    tab_count: tabCount,
  });
}

function appRow(app, view) {
  const row = node("li", "inbox-pref" + (app.on ? "" : " off"));
  const on = node("label", "inbox-switch");
  const box = node("input");
  box.type = "checkbox";
  box.checked = !!app.on;
  box.onchange = () => savePrefs(view.apps.map((a) => (a === app ? { ...a, on: box.checked } : a)), view.people || []);
  on.append(box, node("b", null, app.name));
  const draft = node("label", "inbox-draft-pick");
  const dbox = node("input");
  dbox.type = "checkbox";
  dbox.checked = !!app.draft;
  dbox.disabled = !app.on;
  dbox.onchange = () => savePrefs(view.apps.map((a) => (a === app ? { ...a, draft: dbox.checked } : a)), view.people || []);
  draft.title = "Draft a reply the moment a message arrives. Off, the inbox-drafts background job can still draft it.";
  draft.append(dbox, node("span", null, "Instant draft"));
  const hint = [app.messaging ? "messaging" : "", app.installed ? "installed" : "",
    app.seen ? `seen ${app.seen}×` : ""].filter(Boolean).join(" · ");
  const hintEl = node("span", "inbox-hint", hint);
  if (app.last_at) hintEl.title = `last notification ${ago(app.last_at)}`;
  row.append(on, draft, hintEl);
  return row;
}

function renderPrefs(view) {
  const apps = [...(view.apps || [])].sort((a, b) => Number(!!b.messaging) - Number(!!a.messaging));
  const list = $("inbox-apps");
  list.replaceChildren(...(apps.length
    ? apps.map((a) => appRow(a, view))
    : [node("li", "empty", "No app has sent a notification yet.")]));

  readClears = view.read_clears !== false;
  const people = view.people || [];
  const host = $("inbox-people");
  const chips = node("div", "inbox-people-list");
  for (const name of people) {
    const chip = node("span", "chip inbox-person");
    chip.append(node("span", null, name),
      button("×", "inbox-person-drop", () => savePrefs(view.apps || [], people.filter((p) => p !== name))));
    chip.lastChild.title = `stop putting ${name} first`;
    chip.lastChild.setAttribute("aria-label", `Remove ${name}`);
    chips.append(chip);
  }
  const form = node("form", "inbox-person-add");
  const input = node("input");
  input.type = "text";
  input.maxLength = 120;
  input.placeholder = "A name, as the app shows it";
  input.setAttribute("aria-label", "Add a person");
  form.append(input, node("button", null, "Add"));
  form.onsubmit = (e) => {
    e.preventDefault();
    const name = input.value.trim();
    if (!name || people.includes(name)) return;
    input.value = "";
    input.blur();
    savePrefs(view.apps || [], [...people, name]);
  };
  const clears = node("label", "inbox-switch");
  const cbox = node("input");
  cbox.type = "checkbox";
  cbox.checked = readClears;
  cbox.onchange = () => { readClears = cbox.checked; savePrefs(view.apps || [], people); };
  clears.title = "A chat you have read in Messages or on your phone leaves Waiting on you, even if you did not answer. Off, it stays until you answer or dismiss it.";
  clears.append(cbox, node("span", null, "Reading clears it"));
  const counts = node("label", "inbox-switch");
  const tbox = node("input");
  tbox.type = "checkbox";
  tbox.checked = tabCount;
  tbox.onchange = () => { tabCount = tbox.checked; badge(last?.waiting ?? 0); savePrefs(view.apps || [], people); };
  counts.title = "Show how many conversations are waiting on the tab of the page that holds the Inbox.";
  counts.append(tbox, node("span", null, "Count on the page tab"));
  host.replaceChildren(node("p", "inbox-hint", "Messages from these people go first."), chips, form, clears, counts);
}

function messages(thread) {
  const list = node("ol", "inbox-msgs");
  for (const m of thread.messages || []) {
    const li = node("li", "inbox-msg" + (m.from_me ? " me" : ""));
    const who = node("span", "inbox-msg-who", m.from_me ? "You" : m.who || thread.who);
    const when = node("time", "inbox-msg-when", ago(m.at));
    li.append(node("div", "inbox-msg-head"), node("p", "inbox-msg-text", m.text));
    li.firstChild.append(who, when);
    list.append(li);
  }
  return list;
}

/* Who this contact is to the owner: his own note, which the draft reads for its
   tone, and the remembered facts that name them, shown so he sees what it read.
   The note commits when the field lets go of it, like the reply. */
function aboutLine(thread) {
  const box = node("div", "inbox-about");
  const field = node("input", "inbox-about-note");
  field.type = "text";
  field.maxLength = 500;
  field.value = thread.about || "";
  field.placeholder = `Who is ${thread.who} to you?`;
  field.title = "A note for the draft's tone, e.g. 'my manager, keep it short'."
    + " One note covers this name in every app.";
  field.setAttribute("aria-label", `About ${thread.who}`);
  field.onchange = () => {
    if (field.value.trim() === (thread.about || "")) return;
    ask({ type: "inbox.about", who: thread.who, text: field.value });
  };
  box.append(field);
  const known = thread.known || [];
  if (known.length) {
    const more = node("details", "inbox-known");
    more.append(node("summary", null, `Remembered: ${known.length}`));
    const list = node("ul");
    for (const fact of known) list.append(node("li", null, fact));
    more.append(list);
    box.append(more);
  }
  return box;
}

/* What the draft understood: one line per point the other side raised, with the
   model's reading of it, so the owner can check the reply covers each one and see
   what an unclear reference most likely means. Model text — textContent only. */
function notesFor(thread) {
  const more = node("details", "inbox-notes");
  more.append(node("summary", null, `Notes for you: ${thread.notes.length}`));
  more.title = "Each point the draft answers, and what the local model took it to mean.";
  const list = node("ul");
  for (const n of thread.notes) {
    const li = node("li");
    li.append(node("b", null, n.point), node("span", null, ` ${n.note}`));
    // The earlier messages the note rests on, found by the words they share with it.
    for (const m of n.from || []) {
      const from = node("q", "inbox-note-from", m.text);
      from.title = `${m.from_me ? "You" : m.who || thread.who}, ${ago(m.at)}`;
      li.append(from);
    }
    list.append(li);
  }
  more.append(list);
  return more;
}

function card(thread) {
  const el = node("article", "inbox-card" + (thread.priority ? " priority" : ""));
  el.dataset.id = String(thread.id);
  const head = node("div", "inbox-card-head");
  head.append(node("span", "inbox-app", thread.app), node("b", "inbox-who", thread.who));
  if (thread.priority) {
    const star = node("span", "inbox-star", "★");
    star.title = "someone you put first";
    head.append(star);
  }
  head.append(node("time", "inbox-age", ago(thread.last_at)));
  el.append(head, aboutLine(thread), messages(thread));

  const reply = node("textarea", "inbox-reply");
  reply.rows = 3;
  reply.maxLength = 8000;
  reply.value = thread.draft || "";
  reply.placeholder = thread.drafting ? "Drafting with the local model…" : "Write a reply…";
  reply.readOnly = !!thread.drafting;
  reply.setAttribute("aria-label", `Reply to ${thread.who}`);
  el.append(reply);
  if (!thread.drafting && thread.notes?.length) el.append(notesFor(thread));

  if (thread.draft_error) {
    const err = node("p", "inbox-error");
    err.append(node("span", null, thread.draft_error),
      button("Try again", "inbox-redraft", () => ask({ type: "inbox.redraft", id: thread.id })));
    el.append(err);
  }
  if (thread.stale) {
    const stale = node("p", "inbox-stale");
    stale.append(node("span", null, "A new message came after your edit."),
      button("Redraft", "inbox-redraft", () => ask({ type: "inbox.redraft", id: thread.id })));
    el.append(stale);
  }

  // A chat that lives in Messages (a bridged Signal or WhatsApp) is answered there,
  // inside the cockpit: the buttons say so rather than naming the desktop app.
  const app = thread.open?.kind === "messages" ? "Messages" : thread.app;
  const opens = thread.open?.kind === "desktop" || thread.open?.kind === "messages";
  const approve = button(opens ? `Copy reply & open ${app}` : "Copy reply", "approve inbox-approve", () => {
    const text = reply.value.trim();
    if (!text) return;
    copy(text);
    ask({ type: "inbox.done", id: thread.id, how: "replied", text });
    openApp(thread);
  });
  const sync = () => { approve.disabled = !reply.value.trim() || !!thread.drafting; };
  sync();
  reply.oninput = sync;
  // An edit commits once, when the box lets go of it, never per key.
  reply.onchange = () => {
    if (reply.value === (thread.draft || "")) return;
    ask({ type: "inbox.draft", id: thread.id, text: reply.value });
  };

  const actions = node("div", "inbox-actions");
  actions.append(approve);
  if (opens) actions.append(button(`Open ${app}`, "inbox-open", () => openApp(thread)));
  actions.append(button("Dismiss", "inbox-dismiss",
    () => ask({ type: "inbox.done", id: thread.id, how: "dismissed" })));
  el.append(actions);
  return el;
}

function handledRow(thread) {
  const li = node("li", "inbox-done-row");
  const head = node("div", "inbox-card-head");
  head.append(node("span", "inbox-app", thread.app), node("b", "inbox-who", thread.who),
    node("span", "inbox-state", thread.state === "replied" ? "replied" : "dismissed"),
    node("time", "inbox-age", ago(thread.last_at)));
  li.append(head);
  if (thread.replied_text) li.append(node("p", "inbox-replied", thread.replied_text));
  li.append(button("Reopen", "inbox-reopen", () => ask({ type: "inbox.reopen", id: thread.id })));
  return li;
}

function busy() {
  const host = $("inbox");
  const active = document.activeElement;
  const typing = host?.contains(active) && (active.tagName === "TEXTAREA"
    || (active.tagName === "INPUT" && active.type === "text"));
  return pressing || typing;
}

function paint(view) {
  if (busy()) { pending = view; return; }
  pending = null;
  const threads = view.threads || [];
  const waiting = threads.filter((t) => t.state === "waiting");
  const handled = threads.filter((t) => t.state !== "waiting");
  $("inbox-count").textContent = String(view.waiting ?? waiting.length);
  renderPrefs(view);

  const list = $("inbox-list");
  if (waiting.length) list.replaceChildren(...waiting.map(card));
  else {
    const anyOn = (view.apps || []).some((a) => a.on);
    list.replaceChildren(node("p", "empty", anyOn
      ? "Nothing is waiting on you."
      : "Nothing is waiting on you. Pick the apps that matter under Apps & people."));
  }

  $("inbox-handled").hidden = !handled.length;
  $("inbox-handled-count").textContent = String(handled.length);
  $("inbox-handled-list").replaceChildren(...handled.map(handledRow));
  if (focusId != null) reveal(focusId);
}

function flush() {
  if (pending && !busy()) paint(pending);
}

/* The Morning page's "Waiting on you" keeps up with this panel rather than
   waiting for its own five-minute refresh: the same shape morning.read carries. */
function tellMorning(view) {
  const threads = (view.threads || []).filter((t) => t.state === "waiting").slice(0, MORNING_ROWS)
    .map((t) => ({ id: t.id, app: t.app, who: t.who, since: t.first_at,
      preview: t.messages?.length ? t.messages[t.messages.length - 1].text : "" }));
  document.dispatchEvent(new CustomEvent("hai:inbox", { detail: { waiting: view.waiting ?? threads.length, threads } }));
}

// The waiting count on the page tab that holds the panel (modes.js builds the strip).
function badge(count) {
  const pages = window.HaiLayout?.pages || [];
  for (const b of document.querySelectorAll("#modes button[data-mode]")) {
    const page = pages.find((p) => p.id === b.dataset.mode);
    const holds = page?.items.some((it) => it.surface === "inbox");
    if (holds && count > 0 && tabCount) {
      b.dataset.waiting = String(count);
      b.title = `${window.HaiLayout.pageDescription?.(page) || ""} ${count} waiting in the Inbox.`.trim();
    } else if (b.dataset.waiting) {
      delete b.dataset.waiting;
      if (page) b.title = window.HaiLayout.pageDescription?.(page) || "";
    }
  }
  const count0 = $("inbox-count");
  if (count0) count0.textContent = String(count);
}

function reveal(id) {
  const target = $("inbox-list").querySelector(`.inbox-card[data-id="${CSS.escape(String(id))}"]`);
  if (!target) return;
  requestAnimationFrame(() => {
    target.scrollIntoView({ block: "nearest" });
    target.classList.remove("found");
    void target.offsetWidth; // restart the flash when asked twice in a row
    target.classList.add("found");
  });
}

export function initInbox(sendFn) {
  send = sendFn;
  const host = $("inbox");
  host.addEventListener("pointerdown", () => { pressing = true; });
  // Released or let go: draw what arrived meanwhile, after the click has landed.
  const release = () => { if (pressing) { pressing = false; setTimeout(flush, 0); } };
  window.addEventListener("pointerup", release);
  window.addEventListener("pointercancel", release);
  host.addEventListener("focusout", () => setTimeout(flush, 0));
  // After modes.js has built the strip for the same event.
  document.addEventListener("hai:layout", () => setTimeout(() => badge(last?.waiting ?? 0), 0));
  // A row on the Morning page: the page holding this panel, and the card in it.
  document.addEventListener("hai:inbox-focus", (e) => {
    focusId = e.detail?.id;
    document.dispatchEvent(new CustomEvent("hai:jump", { detail: { surface: "inbox" } }));
    reveal(focusId);
  });
}

export function inboxRead(value) {
  if (value.error) {
    note(value.error);
    if (last) paint(last);
    return;
  }
  last = value;
  tabCount = value.tab_count !== false; // before badge(), which a paint may wait behind
  note(value.draft_enabled === false
    ? "The local model is not answering, so no reply is being drafted; you can still write one."
    : "");
  badge(value.waiting ?? 0);
  tellMorning(value);
  paint(value);
}

export function inboxOpened(value) {
  // A card a desktop app raised for a bridged network: the gateway found its chat in
  // Messages, and it opens there instead of the desktop app.
  if (value.how === "messages" && typeof value.cinny === "string" && window.openMessages) {
    window.openMessages(value.cinny);
  }
  if (value.error || value.ok === false) note(value.error || "The app could not be opened.");
}

export function inboxChanged(ev) {
  badge(Number(ev.waiting) || 0);
  send({ type: "inbox" });
}
