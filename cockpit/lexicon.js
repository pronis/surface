/* The lexicon: the words the system uses in its own sense, marked wherever the library draws a page.

   The gateway sends the list with the library index (`lexicon`, read from the composition's
   docs/lexicon.md). A word is marked at its first use under each heading only (a section being the
   text under one heading, or the whole page when it has none): one underline per idea, not a page
   of dotted text. A marked word is a focusable span whose `title` is "word" and its definition on
   the next line, so tip.js draws it: on hover, on keyboard focus (aria-describedby names the word's own hidden
   description, Escape hides the tip), and on a tap (its click handler). A word the lexicon flags `mark: no` (box,
   door: the everyday sense dominates prose) is never marked.

   Marking runs on the DOM a page has already been rendered into, never on its source, and skips
   code, links, headings, controls, editable text and any SVG (a span inside <text> makes the
   label vanish), so it cannot damage them. */

let words = [];
let pattern = null;
let byForm = new Map();

// Code, links, headings and controls keep their own meaning; a term already marked is left alone.
// `#lexicon` is the handbook's own lexicon section, which defines the words rather than uses them.
// A closed details keeps its body off screen; opening it marks the words then.
const CLOSED = "details:not([open]) > :not(summary)";
const SKIP = "code, pre, a, h1, h2, h3, h4, h5, h6, button, kbd, summary, input, textarea, select,"
  + " label, option, script, style, svg, [contenteditable], [role=button], #lexicon, .term, "
  + CLOSED;
const HEADING = /^H[1-6]$/;

const escape = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const lower = (s) => s.charAt(0).toLowerCase() + s.slice(1);

/* The index's `lexicon` list: [{term, forms, text, mark}]. A form that starts lowercase also
   matches its capital (a sentence's first word); one that starts with a capital (Talk, Morning)
   matches as written and only in mid-sentence (after a lowercase word), so "talk" the verb and
   "Talk to us" starting a sentence stay unmarked. */
export function lexiconRead(list) {
  words = (Array.isArray(list) ? list : []).filter((entry) => entry.mark !== false);
  byForm = new Map();
  const alternatives = [];
  for (const entry of words) {
    for (const form of [entry.term, ...(entry.forms || [])]) {
      byForm.set(form, entry);
      const head = form.charAt(0);
      alternatives.push(head === head.toLowerCase() && head !== head.toUpperCase()
        ? `[${head}${head.toUpperCase()}]${escape(form.slice(1))}` : `(?<=\\p{Ll} )${escape(form)}`);
    }
  }
  ids = new Map();
  for (const [at, entry] of words.entries()) {
    const slug = `lex-def-${entry.term.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`;
    ids.set(entry, [...ids.values()].includes(slug) ? `${slug}-${at}` : slug);
  }
  // Words already drawn follow the new index: one whose entry is gone is plain text again, the rest
  // take the entry's current definition. Descriptions of entries that left the index go too.
  const live = new Set(ids.values());
  for (const note of [...(document.getElementById("lex-defs")?.children ?? [])]) if (!live.has(note.id)) note.remove();
  for (const span of document.querySelectorAll(".term[data-term]")) {
    const entry = byForm.get(span.dataset.term);
    if (!entry) { const at = span.parentNode; span.replaceWith(span.textContent); at.normalize(); continue; }
    span.title = `${entry.term}\n${entry.text}`;
    if (span.dataset.tip) span.dataset.tip = span.title;
    span.setAttribute("aria-describedby", describe(entry));
  }
  alternatives.sort((a, b) => b.length - a.length);
  pattern = alternatives.length
    ? new RegExp(`(?<![\\p{L}\\p{N}_-])(?:${alternatives.join("|")})(?![\\p{L}\\p{N}_-])`, "gu") : null;
  // Pages drawn before the index arrived (or under an older one) are marked now.
  for (const host of document.querySelectorAll("[data-lexicon]")) markTerms(host);
}

/* Each entry has one hidden description element, outside any page's text, which its words point at:
   #tip holds only the last text it showed, so it cannot be what a screen reader is sent to. */
// One id per entry: the term's slug, or its place in the list when another term slugs the same
// (case, punctuation, a non-ASCII name), so a description is never written over another's.
let ids = new Map();
const defId = (entry) => ids.get(entry);
const describe = (entry) => {
  let box = document.getElementById("lex-defs");
  if (!box) {
    box = document.createElement("div");
    box.id = "lex-defs";
    box.hidden = true;
    document.body.append(box);
  }
  const id = defId(entry);
  const note = document.getElementById(id) ?? box.appendChild(Object.assign(document.createElement("p"), { id }));
  note.textContent = entry.text;
  return id;
};

const entryOf = (found) => byForm.get(found) ?? byForm.get(lower(found));

/* Mark the first use of each word under every heading of `host`; `skip` names one more subtree to
   leave plain. Safe to run again on the same host (a page open before the index arrived): the
   spans already there count as the section's first use. Returns how many words it marked. */
export function markTerms(host, skip = "") {
  if (!host) return 0;
  // Flagged even before the index arrives: lexiconRead then marks every flagged host.
  host.dataset.lexicon = "";
  if (!pattern) return 0;
  const blocked = skip ? `${SKIP}, ${skip}` : SKIP;
  const nodes = [];
  const walk = document.createTreeWalker(host, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {
    acceptNode: (n) => {
      if (n.nodeType === Node.ELEMENT_NODE) {
        // A heading or a mark inside a closed details body is not on screen: it ends nothing, uses nothing.
        return (HEADING.test(n.tagName) || n.matches(".term")) && !n.closest(CLOSED)
          ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
      }
      return n.parentElement && !n.parentElement.closest(blocked) && n.nodeValue.trim()
        ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
    },
  });
  for (let n = walk.nextNode(); n; n = walk.nextNode()) nodes.push(n);
  let marked = 0;
  let seen = new Set();
  for (const node of nodes) {
    if (node.nodeType === Node.ELEMENT_NODE) {
      if (node.matches(".term")) seen.add(byForm.get(node.dataset.term) ?? node.dataset.term);
      else seen = new Set();
      continue;
    }
    const text = node.nodeValue;
    pattern.lastIndex = 0;
    const out = document.createDocumentFragment();
    let at = 0;
    for (let m = pattern.exec(text); m; m = pattern.exec(text)) {
      const entry = entryOf(m[0]);
      if (!entry || seen.has(entry)) continue;
      seen.add(entry);
      out.append(text.slice(at, m.index));
      const span = document.createElement("span");
      span.className = "term";
      span.tabIndex = 0;
      span.title = `${entry.term}\n${entry.text}`;
      span.dataset.term = entry.term;
      span.setAttribute("aria-describedby", describe(entry));
      span.textContent = m[0];
      out.append(span);
      at = m.index + m[0].length;
      marked += 1;
    }
    if (!at) continue;
    out.append(text.slice(at));
    node.replaceWith(out);
  }
  return marked;
}

// A closed <details> body keeps its words for later: opening it marks them, so they still get a first use.
// Only inside a host markTerms was given (data-lexicon): chat tool calls and the inbox are not pages.
document.addEventListener("toggle", (e) => {
  if (e.target.matches?.("details[open]")) {
    const host = e.target.closest("[data-lexicon]");
    if (host) markTerms(host);
  }
}, true);
