/* The lexicon: the words Pronis uses in its own sense, marked wherever the library draws a page.

   The gateway sends the list with the library index (`lexicon`, read from the composition's
   docs/lexicon.md). A marked word is a focusable span whose `title` is "word" and its definition
   on the next line, so tip.js draws it: on hover, on keyboard focus, and on a tap (its click
   handler). Marking runs on the DOM a page has already been rendered into, never on its source,
   so it cannot land inside code, a link, a heading or a button: those subtrees are skipped. */

let words = [];
let pattern = null;
let byForm = new Map();

// Code, links, headings and controls keep their own meaning; a term already marked is left alone.
const SKIP = "code, pre, a, h1, h2, h3, h4, h5, h6, button, kbd, summary, input, textarea, select, .term";

const escape = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const lower = (s) => s.charAt(0).toLowerCase() + s.slice(1);

/* The index's `lexicon` list: [{term, forms, text}]. A form that starts lowercase also matches
   its capital (a sentence's first word); one that starts with a capital (Talk, Morning) matches
   as written, so "talk" the verb stays unmarked. */
export function lexiconRead(list) {
  words = Array.isArray(list) ? list : [];
  byForm = new Map();
  const alternatives = [];
  for (const entry of words) {
    for (const form of [entry.term, ...(entry.forms || [])]) {
      byForm.set(form, entry);
      const head = form.charAt(0);
      alternatives.push(head === head.toLowerCase() && head !== head.toUpperCase()
        ? `[${head}${head.toUpperCase()}]${escape(form.slice(1))}` : escape(form));
    }
  }
  alternatives.sort((a, b) => b.length - a.length);
  pattern = alternatives.length
    ? new RegExp(`(?<![\\p{L}\\p{N}_-])(?:${alternatives.join("|")})(?![\\p{L}\\p{N}_-])`, "gu") : null;
}

const entryOf = (found) => byForm.get(found) ?? byForm.get(lower(found));

/* Mark every occurrence under `host`; `skip` names a subtree to leave plain (the lexicon page
   itself, and the handbook's lexicon section, which define the words rather than use them). */
export function markTerms(host, skip = "") {
  if (!pattern || !host) return 0;
  const blocked = skip ? `${SKIP}, ${skip}` : SKIP;
  const nodes = [];
  const walk = document.createTreeWalker(host, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => (n.parentElement && !n.parentElement.closest(blocked)
      && n.nodeValue.trim() ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT),
  });
  for (let n = walk.nextNode(); n; n = walk.nextNode()) nodes.push(n);
  let marked = 0;
  for (const node of nodes) {
    const text = node.nodeValue;
    pattern.lastIndex = 0;
    const out = document.createDocumentFragment();
    let at = 0;
    for (let m = pattern.exec(text); m; m = pattern.exec(text)) {
      const entry = entryOf(m[0]);
      if (!entry) continue;
      out.append(text.slice(at, m.index));
      const span = document.createElement("span");
      span.className = "term";
      span.tabIndex = 0;
      span.title = `${entry.term}\n${entry.text}`;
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
