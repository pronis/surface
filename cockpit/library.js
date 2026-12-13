/* The library: the files every agent here is handed, opened in the reader, and the doc
   buttons on the panels they explain. Also a note read, and a memory tier opened. */

import { openReader, readerBack, readerMessage, renderDocPage, outline, renderEditor, renderLibrary, renderMarkdown } from "./reader.js";
import { $, el, model } from "./model.js";
import { send } from "./wire.js";
import { NAME } from "./name.js";
import { mountBlueprint } from "./blueprint.js";
import { renderPage } from "./docpage.js";
import { blueprintDocument, shareButton, standalone } from "./share.js";
import { seam } from "./seam.js";
import { lexiconRead, markTerms } from "./lexicon.js";

// A note is read here rather than handed to Obsidian: snapshot.js draws the
// vault tile with no socket of its own (it must render with the gateway down),
// so it asks for a note by event and this is what answers.
document.addEventListener("pronis:note", (e) => {
  current = null;
  openReader(e.detail.title || e.detail.path, "vault note");
  readerMessage("Reading the note…");
  send({ type: "note", path: e.detail.path });
});

// A memory tier clicked on the Memory panel opens on the desktop, in Obsidian or
// the file manager; the gateway finds its store from the tier's name.
document.addEventListener("pronis:memory-open", (e) => {
  send({ type: "memory.open", tier: e.detail.tier });
});

// The face is the handle on what the box is running under: the constitution at
// the top of every prompt it builds, the user model beside it, and the files a
// coding agent loads before it touches anything. Clicking the avatar opens the
// index of them rather than one file, so nothing else has to know a path.
let fileEditor = null;
let libraryIndex = null;
// The library page or note now open in the reader (null for a list); the lexicon page defines its words, so it is never marked.
// The index is asked for on every socket open (for the panels' doc buttons),
// so its answer draws the reader only when the face asked for it; `libraryTab`
// is the tab it opens on (the first when unset).
let libraryWanted = false;
let libraryTab = null;
const LIBRARY_TITLE = "What this box runs under";
const LIBRARY_SUB = "the files every agent here is handed, and the ones that describe them";

function openLibrary(tabId = null) {
  fileEditor = null;
  trail = [];
  current = null;
  libraryWanted = true;
  libraryTab = tabId;
  const host = openReader(LIBRARY_TITLE, LIBRARY_SUB);
  if (libraryIndex) renderLibrary(host, libraryIndex, openGoverning, tabId);
  else readerMessage("Reading what this box runs under…");
  send({ type: "library" });
}

// The files left by following a link inside the reader, oldest first: the
// file's button walks back through them before it falls back to the index.
let trail = [];
// What a memory save said, shown once on the new page it opens.
let savedNote = "";
let current = null;

function openGoverning(entry) {
  trail = [];
  show(entry);
}

function follow(entry) {
  if (current) trail.push(current);
  show(entry);
}

function back(id) {
  if (trail.length) show(trail.pop());
  else openLibrary(tabOf(id));
}

function show(entry) {
  current = entry;
  fileEditor = null;
  libraryWanted = false;
  openReader(entry.title, entry.blurb || "");
  readerMessage("Reading…");
  send({ type: "library.read", id: entry.id });
}

$("avatar-canvas")?.addEventListener("click", () => openLibrary());
// The name top left opens the introduction: what the box is, before any panel.
el.link.querySelector(".brand").addEventListener("click", () => openGoverning({ id: "handbook", title: `${NAME} — Documentation`,
  blurb: "What the box is and how its parts fit" }));
// A file's way back is to the tab it is listed under, not the index's first.
const tabOf = (id) => libraryIndex?.tabs.find((t) =>
  t.groups.some((g) => g.entries.some((e) => e.id === id)))?.id ?? null;
// The jobs panel opens a job's config file here, where the library's answers land.
// A docs page in the reader asks with `follow`, so its link joins the way back.
document.addEventListener("pronis:library", (e) => (e.detail.follow ? follow : openGoverning)(e.detail));
// The Morning page's Sources link opens the library on the tab its notes are under.
document.addEventListener("pronis:library-tab", (e) => openLibrary(e.detail));
// A button carrying `data-doc` (a library.py id) opens that file the same way.
document.addEventListener("click", (e) => {
  const btn = e.target.closest?.("[data-doc]");
  // A page that opens its own links (docpage.js, blueprint.js) has done so: following it again lost the Back trail.
  if (!btn || e.defaultPrevented) return;
  e.preventDefault();
  const entry = { id: btn.dataset.doc, title: btn.textContent, blurb: btn.title || btn.dataset.tip };
  // A link inside the reader is followed; a button on the page starts afresh.
  (btn.closest("#reader") ? follow : openGoverning)(entry);
});

// A library entry names the panels it explains (`panels` in library.py), and
// each such panel on this page gets a button on its heading that opens it, so
// a document added to the manifest lights its panels with no change here.
function docButtons(index) {
  for (const entry of index.tabs.flatMap((t) => t.groups.flatMap((g) => g.entries))) {
    for (const surface of entry.panels || []) {
      const h2 = document.querySelector(`section[data-surface="${CSS.escape(surface)}"] > h2`);
      if (!h2 || h2.querySelector(":scope > .doc-btn")) continue;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "doc-btn";
      btn.textContent = "?";
      btn.title = `${entry.title} — ${entry.blurb}`;
      btn.setAttribute("aria-label", `Documentation: ${entry.title}`);
      // GridStack arms a drag on mousedown anywhere on the item in edit mode
      // (edit.js's "x" does the same).
      btn.addEventListener("mousedown", (e) => e.stopPropagation());
      btn.onclick = () => document.dispatchEvent(new CustomEvent("pronis:library",
        { detail: { id: entry.id, title: entry.title, blurb: entry.blurb } }));
      h2.append(btn);
    }
  }
}

// An evening-review card opens its memoryfield page here, on the Memory tab's reader.
document.addEventListener("pronis:memory-page", (e) => openGoverning({ id: `memory:${e.detail.id}`, title: e.detail.title || e.detail.id }));

export function memoryOpened(value) {
  // The opening happened on the desktop; only a failure has anything to show here.
  if (value.error) {
    const p = document.createElement("p");
    p.className = "empty err";
    p.textContent = value.error;
    $("board-memory")?.append(p);
  }
}

export function libraryIndexRead(value) {
  libraryIndex = value.error ? null : value;
  if (!value.error) {
    lexiconRead(value.lexicon);
  }
  if (!value.error) docButtons(value);
  if (libraryWanted) {
    libraryWanted = false;
    // Closed before the index landed: the person left, so it must not pop back open.
    if (!$("reader").open) return;
    if (value.error) readerMessage(value.error);
    else {
      renderLibrary(openReader(LIBRARY_TITLE, LIBRARY_SUB), value, openGoverning, libraryTab);
    }
  }
}

export function libraryFile(value) {
  if (value.error) readerMessage(value.error);
  else {
    const host = openReader(value.title, value.path);
    const edit = () => {
      fileEditor = renderEditor(
        host,
        { text: value.text, max: value.max_chars, drift: value.drift, note: "The vault rulebook",
                 // Forgetting every fact is a real edit; every other file empty is a mistake.
                 emptyOk: value.id === "facts" },
        // The fact store and a memory page merge against `base`: another writer changes them while this is open.
        (text) => send({ type: "library.save", id: value.id, text,
                         ...((value.id === "facts" || value.id.startsWith("memory:")) && { base: value.text }) }),
      );
      readerBack(host, () => back(value.id), undefined, trail.length > 0);
    };
    // A file the prompt reads verbatim, or a config file, opens as its source;
    // everything else is read far more than written, so it renders and offers an Edit.
    if (value.max_chars || value.kind === "text") edit();
    else {
      // A page keeps its own layout: it was written as one, and the Markdown
      // renderer would only show its tags. One drawn natively can be shared.
      let share = null;
      if (value.kind === "blueprint") readerBlueprint(host, value);
      else if (value.kind === "html") {
        if (renderDocPage(host, value.text, value.id)) share = shareButton(value.id, () => handbookDocument(value));
        markTerms(host);
      } else {
        // A hub's links to the enabled addons' pages are drawn under it, never saved into it.
        renderMarkdown(host, value.text + (value.addons || ""), value.rel ?? null);
        outline(host);
        // The lexicon page defines its words; marking them there would underline every entry.
        if (value.id !== "lexicon") markTerms(host);
        if (savedNote) {
          const p = document.createElement("p");
          p.className = "reader-saved";
          p.textContent = savedNote;
          host.prepend(p);
          savedNote = "";
        }
      }
      // A document opened from a link is read-only: it has no save path.
      readerBack(host, () => back(value.id), value.editable === false ? undefined : edit, trail.length > 0,
                 share ? [share] : []);
    }
  }
}

/* A fragment page as a shared file: rebuilt without the cockpit's link handling,
   so a library link reads as the page's name and the section list as anchors. */
function handbookDocument(value) {
  const box = document.createElement("div");
  renderPage(box, value.text);
  return standalone({ title: value.title, body: box.innerHTML, css: ["docpage.css"] });
}

/* The blueprint opened in the reader (an "Open the details" link back to it, or
   its ask): the same module the Marketplace's tab mounts. Its Share, or null
   when its data does not parse. */
function readerBlueprint(host, value) {
  host.closest("dialog")?.classList.add("full");
  // Its own box: the module marks the element it is given, and the reader's body outlives this page.
  const box = document.createElement("div");
  box.className = "reader-blueprint";
  host.replaceChildren(box);
  try {
    mountBlueprintPage(box, value);
  } catch (err) {
    readerMessage(`The blueprint's data does not parse: ${err.message}`);
  }
}

/** The blueprint's `library.file` answer drawn in `host`, as the reader and the Marketplace's
    tab both show it: library links open in the reader, Ask an AI reaches the Terminal panel, and
    a Share in its bar saves the selection on the plate. Throws when the data does not parse. */
export function mountBlueprintPage(host, value) {
  const data = JSON.parse(value.text);
  let view = null;
  const share = shareButton(value.id, () => blueprintDocument(value.title || `${NAME} blueprint`, data, view.state()));
  view = mountBlueprint(host, {
    data,
    enabled: model.addonsOn,
    tools: [share],
    onDoc: (id, title) => document.dispatchEvent(new CustomEvent("pronis:library", { detail: { id, title: title || id, follow: true } })),
    onAsk: (text) => document.dispatchEvent(new CustomEvent("pronis:ask", { detail: { id: value.id, text } })),
  });
  return view;
}

export function librarySaved(value) {
  // The save answers with the file as it now stands, so a refusal leaves the
  // owner's own text in the box to fix rather than throwing it away.
  if (!fileEditor) return;
  // A saved page has a new id (its content is hashed into it): the reader opens that one.
  if (!value.error && value.id?.startsWith("memory:")) {
    savedNote = value.note || "";
    fileEditor = null;
    trail = [];
    show({ id: value.id, title: value.title });
    return;
  }
  // What the personas line says is what each audience will actually be handed
  // on the next turn — the one part of a save nothing else on the page shows.
  fileEditor.done(value.error
    ? value.error
    : "Saved" + (value.mirror ? ` · ${value.mirror}` : "")
      + (value.personas ? ` · ${value.personas}` : "")
      + (value.commit ? " · committed"
        : value.not_committed ? ` · not committed: ${value.not_committed}` : ""));
}

// A page's "Ask an AI": the gateway saves its Markdown, then the Terminal
// panel's ask agent (Claude Code by default) opens in the composition on a prefill naming it.
document.addEventListener("pronis:ask", (e) => send({ type: "library.ask", id: e.detail.id, text: e.detail.text }));

export function libraryAsked(value) {
  // A refusal goes in the reader's subtitle: the page stays as the owner left it.
  if (value.error) { $("reader-sub").textContent = `Not asked: ${value.error}`; return; }
  $("reader")?.close();
  window.pronisPanels?.close("marketplace");
  window.startTerminal?.(window.askAgent?.() ?? "claude", { cd: "@composition", prefill: value.prompt });
}

export function noteRead(value) {
  if (value.error) readerMessage(value.error);
  else {
    const host = openReader(value.title, value.path, value.href);
    renderMarkdown(host, value.text);
    outline(host);
    markTerms(host);
  }
}

seam.socket.on("memory.opened", memoryOpened);
seam.socket.on("library.index", libraryIndexRead);
seam.socket.on("library.saved", librarySaved);
seam.socket.on("library.asked", libraryAsked);
seam.socket.on("note.read", noteRead);
