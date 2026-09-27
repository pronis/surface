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
}

const when = (iso) => {
  if (!iso) return "";
  const t = typeof iso === "number" ? new Date(iso * 1000) : new Date(iso);
  return Number.isNaN(t.getTime()) ? "" : t.toLocaleString();
};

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
   checkboxes, code and links. What is not handled renders as its own source
   line, which is still readable — that is the whole reason to prefer this
   over a parser that throws. */
export function renderMarkdown(host, text) {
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
  for (const raw of lines) {
    if (raw.trimStart().startsWith("```")) {
      if (fence) { host.append(fence); fence = null; } else { fence = node("pre", "md-code"); }
      continue;
    }
    if (fence) { fence.append(document.createTextNode(raw + "\n")); continue; }

    const line = raw.trimEnd();
    // Source is hard-wrapped at ~80 columns: a plain line under a paragraph or
    // an indented one under a bullet continues it, as Markdown reads it.
    const plain = line.trim() && !/^\s*([-*+]\s|\d+\.\s|#{1,6}\s|>|(-{3,}|\*{3,})\s*$)/.test(line);
    if (plain && open && (!list || /^\s/.test(line))) {
      grow(open.el, open.lead, `${open.text} ${line.trim()}`);
      continue;
    }
    open = null;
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
      host.append(node(`h${Math.min(heading[1].length + 1, 6)}`, "md-h", heading[2]));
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
      } else out.append(document.createTextNode(label));
    }
    at = match.index + token.length;
  }
  if (at < text.length) out.append(document.createTextNode(text.slice(at)));
  return out;
}

export { when as readerWhen };

/* -- an editable file ------------------------------------------------------
   The one thing in the reader that writes: the constitution, opened from the
   face. A textarea and a Save, not a Markdown editor — the file is prose the
   owner wrote and the prompt reads verbatim, so what he edits is what the
   model gets, with nothing rendering in between to disagree about.

   The counter is not decoration. Past `max`, the engine truncates the middle
   out of the constitution on every turn and nothing downstream can see it, so
   the number is live and the gateway refuses the save as well. */
export function renderEditor(host, { text, max, drift, note }, onSave) {
  host.replaceChildren();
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
    count.textContent = `${area.value.length} / ${max} characters`;
    const over = area.value.length > max;
    count.classList.toggle("over", over);
    save.disabled = over || !area.value.trim() || area.value === text;
  };
  area.oninput = tally;
  save.onclick = () => {
    save.disabled = true;
    status.textContent = "Saving…";
    onSave(area.value);
  };
  const foot = node("div", "reader-foot");
  foot.append(count, status, save);
  host.append(area, foot);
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

   The two files under `docs/` are self-contained HTML — their own type scale,
   their own navigation — and running them through the Markdown renderer would
   show their tags. They go in a frame with `sandbox="allow-scripts"` and no
   `allow-same-origin`: their own scripts run, and the frame sits on an opaque
   origin, so nothing in the document can reach this page, its socket or its
   storage. `srcdoc` rather than a URL because the text arrived over the socket;
   the cockpit's static root does not serve the repo. */
export function renderDocPage(host, text) {
  const frame = node("iframe", "reader-frame");
  frame.setAttribute("sandbox", "allow-scripts");
  frame.setAttribute("referrerpolicy", "no-referrer");
  frame.srcdoc = text;
  host.replaceChildren(frame);
  // A page was laid out for a screen, not for an overlay's box.
  host.closest("dialog")?.classList.add("full");
}

export function renderLibrary(host, data, onPick, onApprove, startTab = 0) {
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
      pane.append(node("h3", "reader-group", group.title));
      for (const entry of group.entries || []) {
        const row = node("button", "reader-row");
        row.type = "button";
        row.append(
          node("span", "reader-row-title", entry.title),
          node("span", "reader-row-blurb", entry.blurb || ""),
          node("span", "reader-row-tag", entry.editable ? "editable" : "read-only"),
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
  if (data.skills) {
    const label = node("button", "reader-tab", "Skills");
    label.type = "button";
    const index = panes.length;
    label.onclick = () => select(index);
    strip.append(label);
    panes.push({ label, pane: renderSkills(data.skills, onApprove) });
  }
  host.append(strip, ...panes.map((p) => p.pane));
  select(Math.min(startTab, panes.length - 1));
}

/* The coding lane's skills: one row per skill, its state and where it came
   from, then its record in each context it ran in, as the lane's fold wrote it.
   Approve shows only on a drafted skill the record calls ready; the gateway
   checks that again before it moves anything. */
function renderSkills(data, onApprove) {
  const pane = node("div", "reader-pane");
  if (data.error) {
    pane.append(node("p", "empty", data.error));
    return pane;
  }
  const skills = data.skills || [];
  if (!skills.length) pane.append(node("p", "empty", "The coding lane has not run a skill on this box yet."));
  for (const skill of skills) {
    const row = node("div", "reader-row reader-skill");
    row.append(
      node("span", "reader-row-title", skill.skill),
      node("span", "reader-row-blurb", skill.source + (skill.staged ? ", staged" : "")),
      node("span", `reader-row-tag state-${skill.state}`, skill.state),
    );
    if (skill.state === "ready" && skill.staged) {
      const approve = node("button", "reader-approve", "Approve");
      approve.type = "button";
      approve.onclick = () => { approve.disabled = true; onApprove(skill.skill); };
      row.append(approve);
    }
    pane.append(row);
    const lines = node("ul", "reader-skill-lines");
    for (const line of skill.lines || []) lines.append(node("li", "", line));
    if (!(skill.lines || []).length) lines.append(node("li", "", "not run yet"));
    pane.append(lines);
  }
  return pane;
}

/** A way back to the index from a file, put above whatever was rendered. */
export function readerBack(host, onBack) {
  const back = node("button", "reader-back", "‹ All files");
  back.type = "button";
  back.onclick = onBack;
  host.prepend(back);
}
