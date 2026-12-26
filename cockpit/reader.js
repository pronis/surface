/* The reader: one full-bleed overlay for everything the page has to *read*
   rather than watch — a past coding session, a logged gateway run, a note.

   It exists because those three had nowhere to go. A transcript is thousands
   of turns, a note is a page of prose, and the cockpit's grid cells are tiles
   sized for a number and a trend. Replay lived in one of them: a 140px box of
   raw JSON in the bottom-right corner, which is a debugger, not a way to read
   what happened.

   Deliberately an overlay and not a panel or a new window. It sits over the
   dashboard it was opened from, translucent, so the page underneath is still
   visible and closing it puts you back exactly where you were — a note should
   not cost you the dashboard, and it should certainly not throw a second
   application on top of your screen.

   Nothing here trusts its input. Every string arrives from a file on disk —
   somebody's transcript, somebody's vault — and is put in the document as a
   text node. There is no innerHTML in this file, on purpose. */

import { renderPage } from "./docpage.js";

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

let dialog = null;

function elements() {
  if (!dialog) {
    dialog = {
      root: $("reader"), title: $("reader-title"), sub: $("reader-sub"),
      body: $("reader-body"), open: $("reader-open"), close: $("reader-close"),
    };
    dialog.close.onclick = () => dialog.root.close();
    // The backdrop is part of the dialog element, so a click lands on it only
    // when it missed the panel: outside-to-close, without a second overlay.
    dialog.root.onclick = (e) => { if (e.target === dialog.root) dialog.root.close(); };
  }
  return dialog;
}

/** Open the reader with a heading, and return the body to render into. */
export function openReader(title, sub, href) {
  const d = elements();
  d.title.textContent = title;
  d.sub.textContent = sub || "";
  d.open.hidden = !href;
  if (href) d.open.href = href;
  d.body.replaceChildren();
  // Marking was for the page that was here; a details opened in the next one is not a page of words.
  delete d.body.dataset.lexicon;
  d.root.querySelector(".reader-head > .reader-nav")?.remove();
  // Only a page fills the window (renderDocPage); anything opened after it is
  // back to the overlay.
  d.root.classList.remove("full");
  if (!d.root.open) d.root.showModal();
  d.body.scrollTop = 0;
  return d.body;
}

export function readerMessage(text) {
  const d = elements();
  d.body.replaceChildren(node("p", "empty", text));
  delete d.body.dataset.lexicon;
}

/* An instant for a list row, where the seconds and this year are noise:
   "14:05" today, "Yesterday 18:00", "9 Oct 09:00", the year only when it differs. */
export function shortWhen(iso, now = new Date()) {
  const t = typeof iso === "number" ? new Date(iso * 1000) : new Date(iso || NaN);
  if (Number.isNaN(t.getTime())) return "";
  const clock = t.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  const day = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((day(now) - day(t)) / 86400000);
  if (days === 0) return clock;
  if (days === 1) return `Yesterday ${clock}`;
  const date = t.toLocaleDateString(undefined, {
    day: "numeric", month: "short", ...(t.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }) });
  return `${date} ${clock}`;
}

/* -- a coding session ------------------------------------------------------
   Roles read as a conversation; the machinery of one is folded away. A tool
   call and its result are what the turn *did*, and thinking is how it got
   there — both worth having, neither worth scrolling past a hundred times to
   find the sentence you came for, so they open on demand. */
export function renderTurns(host, data) {
  const turns = data.turns || [];
  const bill = meterLine(data.meter);
  if (bill) host.append(node("p", "reader-note", bill));
  if (data.dropped) {
    host.append(node("p", "reader-note",
      `Showing the last ${turns.length} of ${data.messages} messages — ${data.dropped} earlier turns not loaded.`));
  }
  for (const turn of turns) {
    const row = node("div", `turn turn-${turn.kind} ${turn.sidechain ? "sidechain" : ""}`);
    const label = turn.kind === "tool" ? turn.tool
      : turn.kind === "result" ? (turn.tool ? `${turn.tool} ⇢` : "result")
      : turn.kind === "thinking" ? "thinking"
      : turn.role;
    row.append(node("span", `turn-role ${turn.error ? "turn-error" : ""}`, label));
    if (turn.kind === "text") {
      row.append(node("div", "turn-text", turn.text));
    } else {
      const fold = node("details", "turn-fold");
      // The agent's own sentence about why it made the call beats the first
      // line of its arguments, which is usually a path.
      const summary = node("summary", null, turn.intent || first(turn.text));
      fold.append(summary, node("pre", "turn-raw", turn.text));
      row.append(fold);
    }
    host.append(row);
    const m = turn.meter;
    const took = m && answerMeter({ read: m.input + m.cached, wrote: m.output, cached: m.cached,
      seconds: m.seconds, steps: m.replies, cost: m.cost, model: m.models.join(", ") });
    if (took) host.append(took);
  }
  if (!turns.length) host.append(node("p", "empty", "This session has no messages in it."));
}

/* What the session cost, from the numbers the agent wrote down itself. A
   missing number is left out rather than shown as zero: only oh-my-pi's
   provider quotes a price, and a free-looking session is worse than a silent
   one. */
function meterLine(meter) {
  if (!meter || !meter.replies) return "";
  const parts = [`${meter.replies} replies`];
  const tokens = meter.input + meter.output;
  if (tokens) {
    parts.push(`${(tokens / 1000).toFixed(1)}k tokens`
      + (meter.cached ? ` (+${(meter.cached / 1000).toFixed(0)}k cached)` : ""));
  }
  if (meter.cost != null) parts.push(`$${meter.cost.toFixed(2)}`);
  if (meter.seconds != null) parts.push(`${Math.round(meter.seconds)}s thinking`);
  if (meter.tools) parts.push(`${meter.tools} tool calls`);
  if (meter.errors) parts.push(`${meter.errors} failed`);
  if (meter.models?.length) parts.push(meter.models.join(", "));
  return parts.join(" · ");
}

const short = (n) => n < 1000 ? String(n) : n < 1e6 ? `${(n / 1000).toFixed(1)}k` : `${(n / 1e6).toFixed(1)}M`;

/** What one answer took, closed to its token count; a click opens the rest. Talk and a coding
    session draw the same one. Null without counts: a zero would read as a free answer. */
export function answerMeter({ read, wrote, cached, seconds, steps, cost, model }) {
  if (!read && !wrote) return null;
  const fold = node("details", "answer-meter");
  fold.append(node("summary", null, `${short(read + wrote)} tokens`));
  const rows = node("dl");
  const add = (name, value) => rows.append(node("dt", null, name), node("dd", null, value));
  add("Read", `${read.toLocaleString()} tokens${cached ? `, ${cached.toLocaleString()} of them from its cache` : ""}`);
  add("Wrote", `${wrote.toLocaleString()} tokens`);
  if (steps > 1) add("Steps", String(steps));
  if (seconds) add("Time", seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} s`);
  if (cost) add("Price", cost < 0.01 ? "under $0.01" : `$${cost.toFixed(2)}`);
  if (model) add("Model", model);
  fold.append(rows, node("p", null,
    "A token is about three quarters of a word. Read counts everything sent to the model: the conversation, its instructions and what its tools returned, again at each step."));
  return fold;
}

const first = (text) => {
  const line = String(text || "").split("\n").find((l) => l.trim()) || "";
  return line.length > 120 ? line.slice(0, 120) + "…" : line;
};

/* -- a logged gateway run --------------------------------------------------
   The session log is AG-UI events, and reading one as JSON means reading the
   protocol instead of the conversation. Each event gets the one line it
   actually means; the JSON stays one click away for when the protocol *is*
   the question. */
export function renderEvents(host, events) {
  if (!events.length) {
    host.append(node("p", "empty", "Nothing was logged in this session."));
    return;
  }
  for (const ev of events) {
    const row = node("div", "turn turn-event");
    row.append(node("span", "turn-role", String(ev.type || "?").toLowerCase().replace(/_/g, " ")));
    const line = summarise(ev);
    const fold = node("details", "turn-fold");
    fold.append(node("summary", null, line), node("pre", "turn-raw", JSON.stringify(ev, null, 1)));
    row.append(fold);
    host.append(row);
  }
}

function summarise(ev) {
  if (typeof ev.delta === "string") return ev.delta;
  // A STATE_DELTA carries JSON-patch operations, and a list of objects
  // stringifies to [object Object] — the paths are what a reader wants.
  if (Array.isArray(ev.delta)) return ev.delta.map((o) => `${o.op} ${o.path}`).join(", ");
  if (ev.toolCallName) return `${ev.toolCallName}${ev.toolCallId ? ` (${ev.toolCallId})` : ""}`;
  if (ev.stepName) return ev.stepName;
  if (ev.name) return `${ev.name} ${JSON.stringify(ev.value ?? {})}`.slice(0, 200);
  if (ev.role) return ev.role;
  return JSON.stringify(ev).slice(0, 200);
}

/* -- a vault note ----------------------------------------------------------
   Enough Markdown to read a note by, and no library: the page ships no
   dependency and loads nothing from a CDN, and a note is headings, lists,
   checkboxes, code, links and tables. What is not handled renders as its own source
   line, which is still readable — that is the whole reason to prefer this
   over a parser that throws. */
export function renderMarkdown(host, text, base = null) {
  linkBase = base;
  const lines = String(text || "").split("\n");
  let list = null;
  // The paragraph or list item a wrapped line continues: its element, what
  // leads it (a task's checkbox) and its text so far, re-inlined whole so a
  // code span broken across two source lines still closes.
  let open = null;
  const grow = (el, lead, text) => {
    open = { el, lead, text };
    el.replaceChildren(...lead, inline(text));
  };
  let fence = null;
  // The table a run of `| a | b |` rows builds; the `|---|` row under the
  // first one makes that one its header.
  let table = null;
  const cells = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
  for (const raw of lines) {
    if (raw.trimStart().startsWith("```")) {
      if (fence) { host.append(fence); fence = null; } else { fence = node("pre", "md-code"); }
      continue;
    }
    if (fence) { fence.append(document.createTextNode(raw + "\n")); continue; }

    const line = raw.trimEnd();
    // Source is hard-wrapped at ~80 columns: a plain line under a paragraph or
    // an indented one under a bullet continues it, as Markdown reads it.
    const plain = line.trim() && !/^\s*([-*+]\s|\d+\.\s|#{1,6}\s|>|\||(-{3,}|\*{3,})\s*$)/.test(line);
    if (plain && open && (!list || /^\s/.test(line))) {
      grow(open.el, open.lead, `${open.text} ${line.trim()}`);
      continue;
    }
    open = null;
    if (/^\s*\|/.test(line)) {
      list = null;
      if (!table) {
        table = node("table", "md-table");
        // The wrapper scrolls a table wider than the reader, not the reader.
        const wrap = node("div", "md-table-wrap");
        wrap.append(table);
        host.append(wrap);
      }
      if (/^\s*\|[\s:|-]+\|?\s*$/.test(line) && table.rows.length === 1 && !table.tHead) {
        const first = table.rows[0];
        const head = table.createTHead().insertRow();
        for (const td of [...first.cells]) {
          const th = node("th");
          th.append(...td.childNodes);
          head.append(th);
        }
        first.remove();
        continue;
      }
      const tr = (table.tBodies[0] || table.createTBody()).insertRow();
      for (const cell of cells(line)) {
        const td = node("td");
        td.append(inline(cell));
        tr.append(td);
      }
      continue;
    }
    table = null;
    const bullet = /^\s*([-*+]|\d+\.)\s+(.*)$/.exec(line);
    if (bullet) {
      if (!list) { list = node("ul", "md-list"); host.append(list); }
      const item = node("li");
      const task = /^\[([ xX])\]\s+(.*)$/.exec(bullet[2]);
      if (task) {
        const box = node("input");
        box.type = "checkbox";
        box.checked = task[1].toLowerCase() === "x";
        // Read-only on purpose: this is a view of a file on disk, and a tick
        // that does not write back is a lie the next reload exposes.
        box.disabled = true;
        grow(item, [box], task[2]);
      } else grow(item, [], bullet[2]);
      list.append(item);
      continue;
    }
    list = null;

    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      const h = node(`h${Math.min(heading[1].length + 1, 6)}`, "md-h", heading[2]);
      h.dataset.slug = slug(heading[2]);
      host.append(h);
      continue;
    }
    if (/^\s*>/.test(line)) {
      host.append(node("blockquote", "md-quote", line.replace(/^\s*>\s?/, "")));
      continue;
    }
    if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) { host.append(node("hr", "md-rule")); continue; }
    if (!line.trim()) continue;
    const p = node("p", "md-p");
    grow(p, [], line.trim());
    host.append(p);
  }
  if (fence) host.append(fence);
}

/* A heading's anchor as GitHub writes it, so a `[..](#on-a-mac)` written for the
   repo's web view lands on the same heading here. */
const slug = (text) => text.toLowerCase().trim().replace(/[^\p{L}\p{N}\s_-]/gu, "").replace(/\s/g, "-");

/* Show a heading: unfold every section around it, then scroll it to the top. */
function reveal(heading) {
  for (let d = heading.closest("details"); d; d = d.parentElement?.closest("details")) d.open = true;
  (heading.closest("summary") || heading).scrollIntoView({ block: "start" });
}

/* -- a long page's outline --------------------------------------------------
   A documentation page runs to a dozen sections and is read one part at a time.
   Each `##` section folds under its heading, and the page opens on a contents
   list linking every `##` and `###` heading, so the reader sees what the page
   covers and lands on the part they came for. A page with one section stays
   as written: a contents list of one line says nothing. */
export function outline(host) {
  const tops = [...host.children].filter((el) => el.matches("h3.md-h"));
  if (tops.length < 2) return;
  const contents = node("nav", "md-toc");
  const list = node("ol", "md-toc-list");
  contents.append(node("p", "md-toc-title", "On this page"), list);
  const entry = (heading) => {
    const li = node("li");
    const a = node("a", null, heading.textContent);
    a.href = "#";
    a.onclick = (e) => { e.preventDefault(); reveal(heading); };
    li.append(a);
    return li;
  };
  for (const heading of tops) {
    const section = node("details", "md-section");
    section.open = true;
    heading.before(section);
    const summary = node("summary");
    summary.append(heading);
    section.append(summary);
    while (section.nextElementSibling && !section.nextElementSibling.matches("h3.md-h")) {
      section.append(section.nextElementSibling);
    }
    const li = entry(heading);
    const subs = [...section.children].filter((el) => el.matches("h4.md-h"));
    if (subs.length) {
      const sub = node("ol", "md-toc-list");
      sub.append(...subs.map(entry));
      li.append(sub);
    }
    list.append(li);
  }
  host.querySelector(":scope > .md-section").before(contents);
}

/* A library document's path from the composition root, set for one synchronous
   render: its relative links to another document open that document in the
   reader (`data-doc`, library.js), which the gateway serves only if git tracks it. */
let linkBase = null;

function docLink(href) {
  if (linkBase === null || /^[a-z][\w+.-]*:|^[#/]/i.test(href)) return null;
  let path;
  try { path = decodeURIComponent(new URL(href, `http://root/${linkBase}`).pathname.slice(1)); } catch { return null; }
  // `../` past the root collapses to it here; the gateway refuses what is not tracked anyway.
  return /\.(md|html)$/.test(path) ? path : null;
}

/* Inline spans as a fragment of text nodes and elements — never a string of
   HTML, because every character of this came out of a file. */
function inline(text) {
  const out = document.createDocumentFragment();
  const pattern = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\[[^\]]+\]\([^)]+\))|(\[\[[^\]]+\]\])/g;
  let at = 0;
  let match;
  while ((match = pattern.exec(text))) {
    if (match.index > at) out.append(document.createTextNode(text.slice(at, match.index)));
    const token = match[0];
    if (token.startsWith("`")) out.append(node("code", "md-inline", token.slice(1, -1)));
    else if (token.startsWith("**")) out.append(node("strong", null, token.slice(2, -2)));
    else if (token.startsWith("[[")) out.append(node("span", "md-wiki", token.slice(2, -2)));
    else {
      const [, label, href] = /\[([^\]]+)\]\(([^)]+)\)/.exec(token);
      // http(s) and obsidian only: a note can carry any scheme, and a
      // javascript: link in a document the page did not write is a way in.
      if (/^(https?|obsidian):/i.test(href)) {
        const a = node("a", null, label);
        a.href = href;
        a.target = "_blank";
        a.rel = "noreferrer";
        out.append(a);
      } else if (href.startsWith("#")) {
        // A link to a heading on this page: the nearest render around the link holds it.
        const a = node("a", null, label);
        a.href = "#";
        a.onclick = (e) => {
          e.preventDefault();
          const want = `.md-h[data-slug="${CSS.escape(href.slice(1).toLowerCase())}"]`;
          for (let p = a.parentElement; p; p = p.parentElement) {
            const heading = p.querySelector(want);
            if (heading) { reveal(heading); return; }
          }
        };
        out.append(a);
      } else if (docLink(href)) {
        const a = node("a", null, label);
        a.href = "#";
        a.dataset.doc = docLink(href);
        out.append(a);
      } else out.append(document.createTextNode(label));
    }
    at = match.index + token.length;
  }
  if (at < text.length) out.append(document.createTextNode(text.slice(at)));
  return out;
}

/* -- an editable file ------------------------------------------------------
   The one thing in the reader that writes: any file in the library, opened
   from the face. A textarea and a Save, not a Markdown editor — the files are
   prose the owner wrote and an agent reads verbatim, so what he edits is what
   the model gets, with nothing rendering in between to disagree about.

   The counter is not decoration. Past `max`, the engine truncates the middle
   out of the constitution on every turn and nothing downstream can see it, so
   the number is live and the gateway refuses the save as well. */
export function renderEditor(host, { text, max, drift, note, emptyOk }, onSave) {
  host.replaceChildren();
  // The count and Save sit in one row above the text, where readerBack puts its
  // button too, so the box below takes the rest and Save never scrolls away.
  const foot = node("div", "reader-foot");
  host.append(foot);
  if (drift) {
    host.append(node("p", "reader-note",
      `${note} has drifted from this file — an edit in Obsidian. Saving here overwrites it.`));
  }
  const area = node("textarea", "reader-edit");
  area.value = text;
  area.spellcheck = false;
  const count = node("span", "reader-count");
  const save = node("button", "reader-save", "Save");
  save.type = "button";
  const status = node("span", "reader-note");
  const tally = () => {
    // No `max` means no prompt reads the file, so there is no cap to count to.
    count.textContent = max ? `${area.value.length} / ${max} characters` : `${area.value.length} characters`;
    const over = max > 0 && area.value.length > max;
    count.classList.toggle("over", over);
    save.disabled = over || (!emptyOk && !area.value.trim()) || area.value === text;
    if (save.classList.contains("armed")) disarm();
  };
  // Saving a file empty (only where `emptyOk`: the fact store) erases all of it,
  // so it takes two clicks; the arming lapses after a few seconds.
  const disarm = () => { clearTimeout(save._disarm); save.classList.remove("armed"); save.textContent = "Save"; };
  area.oninput = tally;
  save.onclick = () => {
    if (!area.value.trim() && !save.classList.contains("armed")) {
      save.classList.add("armed");
      save.textContent = "Click again to empty it";
      save._disarm = setTimeout(disarm, 3000);
      return;
    }
    disarm();
    save.disabled = true;
    status.textContent = "Saving…";
    onSave(area.value);
  };
  foot.append(count, status, save);
  host.append(area);
  tally();
  return { status, done: (msg) => { status.textContent = msg; text = area.value; tally(); } };
}

/* -- the library -----------------------------------------------------------
   What the box is governed by, as an index rather than a file: two tabs —
   what an agent is handed, and what a person goes looking for — and under
   each one a few named groups. The index carries names and one line each,
   never text; a file is fetched only when it is picked.

   The tabs are buttons and not links: the reader is an overlay over a
   dashboard, and a URL change would take the page out from under it. */
/* A document that was written as a page rather than as prose.

   A fragment (one `<article class="doc">`, the handbook) is rebuilt into this
   page's DOM by docpage.js, element by allowed element, so it wears the
   theme and opens without a frame; it returns true then.

   A whole HTML document with its own styles and scripts (the guest guide) goes
   in a frame with `sandbox="allow-scripts"` and no `allow-same-origin`: its own
   scripts run, and the frame sits on an opaque origin, so nothing in the
   document can reach this page, its socket or its storage. `srcdoc` rather
   than a URL because the text arrived over the socket; the cockpit's static
   root does not serve the repo. */
/* `full: false` draws the page inside a box that is already sized. */
let onDoc = null; // the listener of the framed page on screen: at most one, the last opened

const openDoc = (id, title) =>
  document.dispatchEvent(new CustomEvent("pronis:library", { detail: { id, title: String(title || id), follow: true } }));

export function renderDocPage(host, text, id, full = true) {
  if (full) host.closest("dialog")?.classList.add("full");
  if (renderPage(host, text, { onDoc: openDoc, scroller: host })) return true;
  const frame = node("iframe", "reader-frame");
  frame.setAttribute("sandbox", "allow-scripts");
  frame.setAttribute("referrerpolicy", "no-referrer");
  // A page's own full-screen button (the blueprint's plate) is refused without it.
  frame.setAttribute("allow", "fullscreen");
  frame.srcdoc = text;
  host.replaceChildren(frame);
  // The page's two ways back in: a link carrying a library id asks for that
  // entry, and an ask hands Markdown for an agent to read (the gateway saves it
  // under this page's own id, never one the page names). Only this frame's own
  // window is heard. Opening another page takes the previous page's listener
  // off first, so they never pile up.
  if (onDoc) window.removeEventListener("message", onDoc);
  onDoc = (e) => {
    if (!frame.isConnected) { window.removeEventListener("message", onDoc); return; }
    if (e.source !== frame.contentWindow) return;
    if (e.data?.hai === "doc" && typeof e.data.id === "string") {
      openDoc(e.data.id, e.data.title);
    } else if (e.data?.hai === "ask" && typeof e.data.text === "string" && id) {
      document.dispatchEvent(new CustomEvent("pronis:ask", { detail: { id, text: e.data.text } }));
    }
  };
  window.addEventListener("message", onDoc);
  return false;
}

export function renderLibrary(host, data, onPick, tabId) {
  host.replaceChildren();
  const strip = node("div", "reader-tabs");
  const panes = [];
  const select = (want) => panes.forEach((p, i) => {
    p.label.classList.toggle("on", i === want);
    p.pane.hidden = i !== want;
  });
  (data.tabs || []).forEach((tab, index) => {
    const label = node("button", "reader-tab", tab.title);
    label.type = "button";
    label.onclick = () => select(index);
    const pane = node("div", "reader-pane");
    for (const group of tab.groups || []) {
      // A sub page stays in the index (its panel's `?` opens it) but is reached from its hub.
      const listed = (group.entries || []).filter((entry) => !entry.hub);
      if (!listed.length) continue;
      pane.append(node("h3", "reader-group", group.title));
      for (const entry of listed) {
        const row = node("button", "reader-row");
        row.type = "button";
        row.append(
          node("span", "reader-row-title", entry.title),
          node("span", "reader-row-blurb", entry.blurb || ""),
        );
        row.onclick = () => onPick(entry);
        pane.append(row);
      }
    }
    if (!(tab.groups || []).length) {
      pane.append(node("p", "empty", "Nothing here on this box."));
    }
    strip.append(label);
    panes.push({ label, pane });
  });
  host.append(strip, ...panes.map((p) => p.pane));
  select(Math.max(0, (data.tabs || []).findIndex((t) => t.id === tabId)));
}

/** A way back from a file (to the file a link was followed from, else the index), put above whatever was rendered,
    and an Edit beside it when the file is shown rendered rather than as source.
    A page filling the window gets them in the heading row instead, so the page
    keeps the height a row of its own would take. `extra` joins them there (a
    page's Share). */
export function readerBack(host, onBack, onEdit, toFile = false, extra = []) {
  const back = node("button", "reader-back", toFile ? "‹ Back" : "‹ All files");
  back.type = "button";
  back.onclick = onBack;
  const row = host.querySelector(":scope > .reader-foot");
  if (row) {
    // The editor's row: the rendered page's buttons in the heading are stale now.
    host.closest("dialog")?.querySelector(".reader-head .reader-nav")?.remove();
    return row.prepend(back);
  }
  const head = host.closest("dialog.full")?.querySelector(".reader-head");
  if (!onEdit && !head) return host.prepend(back);
  const bar = node("div", "reader-bar");
  bar.append(back);
  if (onEdit) {
    const edit = node("button", "reader-back", "Edit");
    edit.type = "button";
    edit.onclick = onEdit;
    bar.append(edit);
  }
  bar.append(...extra);
  if (!head) return host.prepend(bar);
  bar.classList.add("reader-nav");
  head.querySelector(".reader-nav")?.remove(); // Edit on a page renders again in place
  head.prepend(bar);
}
