/* A documentation page written as an HTML fragment (library kind "html"),
   built into the reader's own DOM so it wears the cockpit's theme and opens
   without a frame.

   The fragment is one `<article class="doc">` of `<section data-label>` blocks
   in a small vocabulary (the composition's docs/plans/2026-11-25-native-doc-pages.md,
   checked by tests/test_doc_pages.py). Its text came over the socket from a
   file on disk, so it is never put in the page as HTML: DOMParser parses it
   into an inert document, and each element of the allowed vocabulary is
   created anew here with only the allowed attributes copied across. A script,
   a handler attribute, a style or a link anywhere but a library page or the
   web never reaches the cockpit. Only the system's name is imported (`name.js`):
   share.js inlines the HTML this builds, not this source, so the shared file needs no module. */

import { NAME } from "./name.js";

const HTML_TAGS = new Set([
  "article", "section", "h2", "h3", "p", "ul", "ol", "li", "table", "thead", "tbody", "tr",
  "th", "td", "pre", "code", "figure", "figcaption", "div", "aside", "a", "strong", "em",
  "kbd", "br", "span",
]);
const SVG_TAGS = new Set([
  "svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text",
  "tspan", "title", "desc", "defs", "marker",
]);
const HTML_ATTRS = new Set(["id", "class", "data-label", "data-title", "data-doc", "href",
  "colspan", "rowspan", "aria-label", "role"]);
const SVG_ATTRS = new Set([
  "id", "class", "viewBox", "role", "aria-label", "d", "x", "y", "x1", "y1", "x2", "y2", "cx",
  "cy", "r", "rx", "ry", "width", "height", "points", "transform", "text-anchor",
  "dominant-baseline", "fill", "stroke", "stroke-width", "stroke-dasharray", "stroke-linecap",
  "stroke-linejoin", "marker-end", "marker-start", "markerWidth", "markerHeight", "refX", "refY",
  "orient", "font-size", "font-weight", "opacity", "dx", "dy",
]);
const SVG_NS = "http://www.w3.org/2000/svg";

/* One element of the fragment, rebuilt; null for anything outside the vocabulary (dropped whole). */
function rebuild(source) {
  const tag = source.localName;
  const svg = source.namespaceURI === SVG_NS;
  if (svg ? !SVG_TAGS.has(tag) : !HTML_TAGS.has(tag)) return null;
  const el = svg ? document.createElementNS(SVG_NS, tag) : document.createElement(tag);
  for (const { name, value } of source.attributes) {
    if (!(svg ? SVG_ATTRS : HTML_ATTRS).has(name)) continue;
    // The web over https only; a library page is named by data-doc, never by href.
    if (name === "href" && (tag !== "a" || !/^https:\/\//i.test(value))) continue;
    // `url(#marker)` is the only paint server a diagram needs.
    if (/^(fill|stroke|marker-end|marker-start)$/.test(name) && /url\(/i.test(value)
        && !/^url\(#[\w-]+\)$/.test(value)) continue;
    el.setAttribute(name, value);
  }
  if (tag === "a" && el.hasAttribute("href")) {
    el.target = "_blank";
    el.rel = "noreferrer";
  }
  for (const child of source.childNodes) {
    if (child.nodeType === 3) el.append(child.data);
    else if (child.nodeType === 1) {
      const built = rebuild(child);
      if (built) el.append(built);
    }
  }
  return el;
}

/** The fragment's article rebuilt, or null when the text holds none. */
export function buildArticle(text) {
  const parsed = new DOMParser().parseFromString(String(text || ""), "text/html");
  const source = parsed.querySelector("article.doc");
  return source ? rebuild(source) : null;
}

/* The section list beside the article: one entry per `section[data-label]`, the
   one being read marked as it scrolls. Links are `#id`, so a shared copy with no
   script still jumps; in the cockpit the click scrolls the reader instead of
   changing the cockpit's own URL. */
function sectionNav(article, scroller) {
  const nav = document.createElement("nav");
  nav.className = "doc-nav";
  nav.setAttribute("aria-label", "On this page");
  const list = document.createElement("ol");
  const links = new Map();
  for (const section of article.querySelectorAll(":scope > section[id][data-label]")) {
    const li = document.createElement("li");
    const a = document.createElement("a");
    a.href = `#${section.id}`;
    a.textContent = section.dataset.label;
    if (scroller) {
      a.addEventListener("click", (e) => {
        e.preventDefault();
        section.scrollIntoView({ block: "start" });
      });
    }
    li.append(a);
    list.append(li);
    links.set(section, a);
  }
  nav.append(list);
  if (scroller && links.size) {
    // The section whose top last passed the upper third of the view is the one being read.
    const seen = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        for (const [section, a] of links) a.toggleAttribute("aria-current", section === entry.target);
      }
    }, { root: scroller, rootMargin: "0px 0px -66% 0px" });
    for (const section of links.keys()) seen.observe(section);
    links.values().next().value.setAttribute("aria-current", "true");
  }
  return nav;
}

/** Draw the fragment `text` into `host`: the section list and the article.
    `onDoc(id, title)` opens a library page; null leaves those links as their
    text (a shared copy, where the library is not there to open).
    Returns the article, or null when the text held none. */
export function renderPage(host, text, { onDoc = null, scroller = null } = {}) {
  const article = buildArticle(text);
  if (!article) return null;
  for (const a of article.querySelectorAll("a[data-doc]")) {
    if (onDoc) {
      a.href = "#";
      a.addEventListener("click", (e) => {
        e.preventDefault();
        onDoc(a.dataset.doc, a.textContent);
      });
    } else {
      a.replaceWith(`${a.textContent}, in the ${NAME} library`);
    }
  }
  const page = document.createElement("div");
  page.className = "doc-page";
  page.append(sectionNav(article, scroller), article);
  host.replaceChildren(page);
  return article;
}
