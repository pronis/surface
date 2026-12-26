/* The research page: a question typed here becomes a page in research's
   review directory, never a vault note written straight to the wiki without a
   look. This module owns the DOM inside `[data-surface="research"]` only —
   the socket itself, and the a2ui catalog every panel renders through, both
   live in app.js, so this file is handed a `send` function and app.js's own
   `a2uiNode` rather than opening a second connection or a second renderer
   (PAGE_FORMAT.md already says a new renderer is the wrong answer).

   Wire shapes, the contract three pieces built to together:
     -> {"type":"research.list"}                    <- CUSTOM research.list  {pages:[...]}
     -> {"type":"research.read","slug":...}         <- CUSTOM research.read  {slug,title,updated,panel,markdown}
     -> {"type":"research.run","question":...,"depth"?}  <- CUSTOM research.started {question,where,depth}
                                                     <- CUSTOM research.progress {text}, each step
                                                     <- CUSTOM research.done    {slug,title,updated,panel,markdown,sources,unverified}
                                                     <- CUSTOM research.error   {error}
   The three run frames are broadcast to every attached body, not answered to
   the asker alone: the engine starts a run through research's plugin, over
   a socket that is not the window being watched. Only a refusal (empty or
   overlong question, a run already going) stays private to whoever asked.
   `/avatar/mode` goes to `research` for the same span, which is what the orb
   and the mode badge read.
   Every value above is untrusted network input, so — same rule as reader.js —
   nothing here uses innerHTML; every string lands as a text node or as
   textContent. */

import { openReader, outline, renderMarkdown, shortWhen } from "./reader.js";
import { Panel } from "./panel.js";
import { markTerms } from "./lexicon.js";

// app.js sends research.list on every socket open, so the Panel's own refresh has nothing to ask.
const panel = new Panel("research", { refresh: () => {} });

const $ = (id) => document.getElementById(id);

const node = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
};

let els = null;
let send = null;
let a2uiNode = null;
let pages = [];
let running = false;
let thinkBroken = false;
let selected = { title: "", sub: "", markdown: "" };

function elements() {
  if (!els) {
    els = {
      form: $("research-form"), input: $("research-question"), ask: $("research-ask"),
      deep: $("research-deep"), think: $("research-think"),
      status: $("research-status"), list: $("research-list"), panel: $("research-panel"),
      readFull: $("research-read-full"),
    };
  }
  return els;
}

function setBusy(busy) {
  running = busy;
  const e = elements();
  e.ask.disabled = busy;
  e.input.disabled = busy;
  e.deep.disabled = busy;
  e.think.disabled = busy || thinkBroken;
}

function renderList() {
  const e = elements();
  // Talk's list (talk.js) shows the owner's own pages from this same listing.
  document.dispatchEvent(new CustomEvent("pronis:research-pages", { detail: pages }));
  e.list.replaceChildren();
  if (!pages.length) {
    e.list.append(node("p", "empty",
      "No research pages yet. Ask a question above to start one."));
    return;
  }
  for (const page of pages) {
    const row = node("button", "session");
    row.type = "button";
    row.append(node("span", "session-title", page.title || page.slug || "(untitled)"));
    const meta = node("span", "session-meta");
    meta.append(
      node("span", "chip", page.status || "proposal"),
      node("span", "session-when", page.updated ? shortWhen(page.updated) : ""),
    );
    row.append(meta);
    row.onclick = () => showResearch(page.slug);
    e.list.append(row);
  }
}

/** Read one page into this panel: a row here, a research row in Talk's list. */
export function showResearch(slug) {
  const e = elements();
  e.panel.replaceChildren(node("p", "empty", "Reading…"));
  e.readFull.hidden = true;
  if (!send({ type: "research.read", slug })) {
    e.panel.replaceChildren(node("p", "empty",
      "The gateway is not connected, so this cannot be read here yet."));
  }
}

/** research.read and research.done overlap on this exact shape — one page
    selected, rendered as the same a2ui value every other panel uses. */
function showPage(value) {
  const e = elements();
  if (!value || value.error) {
    e.panel.replaceChildren(node("p", "empty", (value && value.error) || "Could not read that page."));
    e.readFull.hidden = true;
    return;
  }
  e.panel.replaceChildren(a2uiNode(value.panel));
  selected = {
    title: value.title || value.slug || "research",
    sub: value.slug ? `${value.slug} · review proposal` : "review proposal",
    markdown: value.markdown || "",
  };
  e.readFull.hidden = !selected.markdown;
}

/* The model menu's thinking state: a persistent setting the gateway holds, not part of a run. */
export function setThinking(state) {
  const e = elements();
  thinkBroken = !!state.error;
  e.think.checked = state.research === true;
  e.think.disabled = running || thinkBroken;
  const label = e.think.parentElement;
  label.dataset.title ||= label.title; // the page's own wording, kept to restore after an error
  label.title = state.error || label.dataset.title;
}

export function initResearch(sendMessage, panelRenderer) {
  send = sendMessage;
  a2uiNode = panelRenderer;
  const e = elements();
  e.form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const question = e.input.value.trim();
    if (!question || running) return;
    setBusy(true);
    e.status.textContent = `Researching: "${question}"…`;
    const run = { type: "research.run", question };
    if (e.deep.checked) run.depth = "extended";
    if (!send(run)) {
      e.status.textContent = "The gateway is not connected.";
      setBusy(false);
    }
  });
  e.think.addEventListener("change", () => {
    if (!send({ type: "thinking.set", lane: "research", on: e.think.checked })) e.think.checked = !e.think.checked;
  });
  e.readFull.addEventListener("click", () => {
    if (!selected.markdown) return;
    const host = openReader(selected.title, selected.sub);
    renderMarkdown(host, selected.markdown);
    outline(host);
    markTerms(host);
  });
}

function researchList(value) {
  pages = (value && value.pages) || [];
  renderList();
  if (running) {
    // app.js asks for this list on every socket open, so arriving here mid-run
    // means the connection dropped and came back. The gateway answers a run on
    // the socket that asked for it, so that answer can no longer reach us — and
    // a form left disabled waiting for it is dead until the page is reloaded.
    // The run itself may well have finished and written its page, which is why
    // this points at the list rather than claiming the run failed.
    setBusy(false);
    elements().status.textContent =
      "The connection dropped during that run. If it finished, its page is in the list.";
  }
}

function researchRead(value) {
  showPage(value);
}

function researchStarted(value) {
  // Broadcast, not an answer to this page's own submit: a run the engine
  // started through research's plugin lands here too, and the form has to
  // lock for that one as well — the gateway allows only one run at a time.
  setBusy(true);
  const deep = value && value.depth === "extended";
  elements().status.textContent =
    `${deep ? "Deep research" : "Researching"}: "${(value && value.question) || ""}"…`;
}

function researchProgress(value) {
  // Each step as the CLI takes it, under the question line researchStarted wrote.
  if (!value || !value.text) return;
  elements().status.append(document.createElement("br"), value.text);
}

function researchDone(value) {
  const e = elements();
  if (value && value.slug) {
    // research slugs a page from the question itself, so asking the same
    // thing twice updates one page on disk. Dropping the old row first keeps
    // the list a view of the wiki rather than a log of runs.
    pages = pages.filter((p) => p.slug !== value.slug);
    pages.unshift({ slug: value.slug, title: value.title, updated: value.updated,
                    asked_by: value.asked_by || "", modified: value.modified || "" });
    renderList();
  }
  showPage(value);
  e.status.textContent = "";
  e.input.value = "";
  setBusy(false);
}

function researchError(value) {
  elements().status.textContent = (value && value.error) || "The research run failed.";
  setBusy(false);
}

panel.on("research.list", researchList);
panel.on("research.read", researchRead);
panel.on("research.started", researchStarted);
panel.on("research.progress", researchProgress);
panel.on("research.done", researchDone);
panel.on("research.error", researchError);
