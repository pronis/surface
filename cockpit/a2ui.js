/* a2ui: the generative panels and the custom page, both built from one catalog-driven tree. */

import { CATALOG, el, MAX_PANELS, model, node, text } from "./model.js";
import { pushRow } from "./stream.js";

// -- a2ui panels (Spec 1's generative-panel channel) -------------------------

/** "/a/b" resolves against the page's data model (model.state); a bare name
    ("name") resolves against `scope` — the current item inside an enclosing
    `each` loop. A panel passes no scope and no binding ever needs one. */
function atPath(root, path) {
  const parts = String(path).split("/").filter(Boolean)
    .map((p) => p.replace(/~1/g, "/").replace(/~0/g, "~"));
  let cursor = root;
  for (const part of parts) {
    if (cursor === null || typeof cursor !== "object") return undefined;
    cursor = cursor[part];
  }
  return cursor;
}

function isBinding(v) {
  return v !== null && typeof v === "object" && !Array.isArray(v) && "path" in v;
}

function bind(v, scope, root) {
  if (!isBinding(v)) return v;
  const path = String(v.path);
  return atPath(path.startsWith("/") ? root : scope, path);
}

/** One a2ui node (an a2ui.panel value, or a page authored per PAGE_FORMAT.md)
    -> a DOM tree, keyed off `model.catalog` (cockpit/a2ui-catalog.json — the
    no-code seam: editing that file reshapes every panel or page below with no
    change here). The catalog is a closed vocabulary by design: a node naming a
    component the catalog does not define can never run code, only render a
    placeholder. Three failure modes cross the wire from an untrusted author —
    an unknown component, a {path} binding that resolves to nothing, a node
    that is not even an object — and every one renders a visible placeholder
    marker in place, never throws, so one bad node never blanks the rest of the
    tree. a2uiNode itself is the last line of defense for anything those checks
    miss (e.g. `each` pointed at something that is not an array).

    `root` is what a "/a/b" binding reads: the page's data model unless a caller
    (a `Panel`, cockpit/panel.js) hands the data its own handler answered. */
export function a2uiNode(value, scope, root = model.state) {
  try {
    return a2uiBuild(value, scope, root);
  } catch (err) {
    return node("span", "a2ui-error", "⚠ " + (err && err.message ? err.message : "render error"));
  }
}

function a2uiBuild(value, scope, root) {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return node("span", "a2ui-unknown", text(value));
  }
  const rule = typeof value.component === "string" ? model.catalog[value.component] : undefined;
  if (!rule) {
    const n = node("div", "a2ui-unknown");
    n.dataset.unknownComponent = String(value.component);
    return n;
  }
  const n = node(rule.tag, rule.class);
  const props = value.props && typeof value.props === "object" ? value.props : {};
  if (rule.text) {
    const raw = props[rule.text];
    const bound = bind(raw, scope, root);
    if (bound !== undefined) n.textContent = text(bound);
    else if (isBinding(raw)) { n.textContent = "—"; n.dataset.unresolved = rule.text; }
  }
  for (const key of rule.attrs || []) {
    const bound = bind(props[key], scope, root);
    // An object (a button's payload) crosses as JSON, read back by whoever wires the node.
    if (bound !== undefined) n.dataset[key] = typeof bound === "object" ? JSON.stringify(bound) : String(bound);
  }
  if (n.tagName === "BUTTON") n.type = "button";
  const children = Array.isArray(value.children) ? value.children : [];
  // A list's child sent as plain text (no listItem) still lands in an <li>: a <ul> holds nothing else.
  const put = (child) => {
    if (n.tagName !== "UL" || child.tagName === "LI") return n.append(child);
    const li = node("li", "a2ui-list-item");
    li.append(child);
    n.append(li);
  };
  if (rule.each && typeof props[rule.each] === "string") {
    const items = atPath(root, props[rule.each]);
    if (Array.isArray(items)) {
      for (const item of items) for (const child of children) put(a2uiNode(child, item, root));
    } else {
      const ph = node("span", "a2ui-unresolved", "—");
      ph.dataset.unresolved = props[rule.each];
      n.append(ph);
    }
    return n;
  }
  for (const child of children) put(a2uiNode(child, scope, root));
  return n;
}

/** The text of an a2ui tree's first heading, for its Activity row: the root's
    component is always "panel" or "page", which says nothing. */
function a2uiTitle(value) {
  if (!value || typeof value !== "object") return "";
  if (value.component === "heading" && value.props && typeof value.props.text === "string") {
    return value.props.text;
  }
  for (const child of Array.isArray(value.children) ? value.children : []) {
    const found = a2uiTitle(child);
    if (found) return found;
  }
  return "";
}

export function renderPanels() {
  el.panels.replaceChildren();
  el.panelsCount.textContent = model.panels.length;
  if (!model.panels.length) {
    el.panels.append(node("p", "empty", "No panels yet."));
    return;
  }
  for (const value of model.panels) el.panels.append(a2uiNode(value));
}

// -- the a2ui page (PAGE_FORMAT.md: a whole custom dashboard, rewritten wholesale) --

/** model.page is structure, authored once and rewritten as a whole; its {path}
    bindings read live values out of model.state, so a STATE_DELTA tick re-runs
    this without the page itself changing (see PAGE_FORMAT.md's round-trip). */
export function renderPage() {
  el.page.replaceChildren();
  if (!model.page) { el.page.append(node("p", "empty", "No page yet.")); return; }
  el.page.append(a2uiNode(model.page, model.state));
}

let catalogLoaded;
/** Settles once the catalog fetch has finished, loaded or not: a Panel draws only after it,
    or every component of its first tree would render as unknown. */
export const catalogReady = new Promise((resolve) => { catalogLoaded = resolve; });

export async function loadCatalog() {
  try {
    await fetchCatalog();
  } finally {
    catalogLoaded();
  }
}

async function fetchCatalog() {
  // "When present": an empty catalog just means every component renders as
  // the a2ui-unknown fallback below, never a thrown error.
  try {
    const res = await fetch(CATALOG, { cache: "no-store" });
    if (!res.ok) return;
    model.catalog = await res.json();
  } catch { return; }
  renderPanels();
  // An a2ui.page CUSTOM frame can arrive over the socket before this fetch
  // resolves and render against an empty catalog; re-render now it's in.
  renderPage();
}

export function a2uiPanel(value, ev) {
  model.panels.unshift(value);
  model.panels.length = Math.min(model.panels.length, MAX_PANELS);
  renderPanels();
  // A research page arrives with its "Research finished" notice, which is its one Activity line.
  if (ev.source !== "research") pushRow("panel", "panel", a2uiTitle(value), ev.timestamp);
}

export function a2uiPage(value, ev) {
  // A whole-page rewrite: the previous page is replaced outright, never merged.
  model.page = value;
  renderPage();
  pushRow("page", "page", a2uiTitle(value), ev.timestamp);
}
