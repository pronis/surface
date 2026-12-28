// Phase 2: a panel's rectangle is data now, not a grid-template-areas rule.
// This file owns every placement decision; style.css keeps
// only what makes a panel look like a panel (LAYOUT.md's split). modes.js
// reads the page list off window.CockpitLayout rather than carrying its own copy.
//
// Phase 3: the document itself is no longer only the shipped default — on
// load the page asks the gateway for the owner's own rearrangement
// (src/surface/layout.py) and renders that instead when there is one;
// save() is the write side, for Phase 4's editor to call.
window.CockpitLayout = { doc: null, pages: [], showPage: () => {}, save: () => {} };

(() => {
  const main = document.querySelector("main");
  // GridStack sizes and positions against #grid, not main — see the comment
  // on #grid in index.html for why an absolutely positioned item can't be
  // inset by main's own padding, and why a plain in-flow div is needed.
  const gridEl = document.getElementById("grid");
  // GridStack, only while edit mode is on (setEditing below).
  let grid = null;
  let doc = null;
  let current = null;
  // A fitting page's cellHeight depends on the container's live height,
  // so a window resize (not just a page switch) has to recompute it; a
  // content page's cellHeight is fixed and the container scrolls instead,
  // so a resize never touches it. Made once: renderDoc runs up to twice a load.
  new ResizeObserver(() => { if (current?.rows) fitPage(current); }).observe(main);

  // page.rows sets the cell height only, never a ceiling: "Fit" (edit.js)
  // writes it as a one-time squeeze — cellHeight is the container's live
  // height divided by N, so the deepest panel lands flush with the window —
  // but maxRow stays 0 always, so a panel dropped past that squeeze extends
  // the page and main (style.css's unconditional overflow-y) just scrolls to
  // it instead of being refused. rows:0 skips the squeeze and uses the
  // document's own pixel cellHeight as-is. main's clientHeight, less #grid's
  // own margin, is the fit target: #grid holds nothing but absolutely
  // positioned items, so its own height is whatever GridStack last wrote from
  // this very cellHeight — reading it here would divide the answer by itself
  // and collapse every row to a pixel.
  function fitPage(page) {
    const cellHeight = page.rows
      ? (() => {
          const gap = parseFloat(getComputedStyle(gridEl).marginTop) || 0;
          // Not floored: a whole-pixel cell throws away the remainder once
          // per row, and at 43 rows that is 40px of window the deepest panel
          // never reaches — the squeeze's whole point is landing flush.
          return Math.max(1, (main.clientHeight - gap * 2) / page.rows);
        })()
      : page.cellHeight || doc.cellHeight || 38;
    // Nothing to drop a panel below the deepest one, or scroll to, unless
    // edit mode keeps a tail of empty rows past it: room to add downwards,
    // the way there is always room to add to the right.
    const deep = page.items.reduce((n, it) => Math.max(n, it.y + it.h), 0);
    // Outside edit mode, the two things GridStack would write on #grid: the
    // row height every item's top and height are computed from (style.css),
    // and the grid's own height, which is what a long page scrolls.
    if (!grid) {
      gridEl.style.setProperty("--gs-cell-height", `${cellHeight}px`);
      gridEl.style.height = deep ? `${deep * cellHeight}px` : "";
      return;
    }
    // No maxRow here, not even the 0 it always is: GridStack's updateOptions
    // compacts the whole grid whenever it is handed a maxRow the placed rows
    // exceed, and 0 is exceeded by any panel at all, so every refit after the
    // first slid panels into whatever holes the page left, and edit mode then
    // saved the repacked page.
    grid.updateOptions({
      cellHeight,
      minRow: Math.max(page.rows || 0, deep) + EDIT_SPARE_ROWS,
    });
  }

  // The tail is what a page in edit mode scrolls into: deep enough to drop
  // something below what is already there, shallow enough not to read as a
  // second empty screen.
  const EDIT_SPARE_ROWS = 6;

  // Outside edit mode an item is placed the way GridStack's _writePosAttr
  // would place it, minus GridStack: its class, its --gs-* properties (read by
  // gridstack.min.css, style.css's `.grid-stack-item` size rule and its view
  // placement rule) and its gs-* attributes (`[gs-h]` is the one-row
  // selector, and the checks read gs-x/gs-y). The inline left/top an edit
  // session's GridStack leaves behind would win over the CSS, so they go.
  function place(el, item) {
    el.classList.add("grid-stack-item");
    for (const k of ["x", "y", "w", "h"]) {
      el.style.setProperty(`--gs-${k}`, item[k]);
      if (k === "x" || k === "y" || item[k] > 1) el.setAttribute(`gs-${k}`, item[k]);
      else el.removeAttribute(`gs-${k}`);
    }
    el.style.left = el.style.top = el.style.width = el.style.height = "";
  }

  // A panel never scrolls as a whole: everything under its heading moves into
  // one .panel-body, the panel's only scroller (style.css). WebKitGTK's
  // overlay scrollbar then starts below the heading, as the activity list's
  // does, and the heading's "?" and "x" keep the panel's corner whether or
  // not it overflows. The edit controls edit.js appends stay outside it.
  function bodied(el) {
    if (el.tagName !== "SECTION") return;
    titled(el.querySelector(":scope > h2"));
    if (el.querySelector(":scope > .panel-body")) return;
    const body = document.createElement("div");
    body.className = "panel-body";
    body.append(...[...el.children].filter((c) => c.tagName !== "H2" && !c.matches(".edit-del, .edit-desc")));
    el.append(body);
  }

  // A heading's words go in .h2-title, the only part of it that shrinks
  // (style.css): a narrow panel cuts its name to "…" and keeps its controls.
  // The text node itself moves, so code holding it keeps writing the label.
  function titled(h2) {
    if (!h2 || h2.querySelector(":scope > .h2-title")) return;
    const words = [...h2.childNodes].find((n) => n.nodeType === Node.TEXT_NODE && n.textContent.trim());
    if (!words) return;
    const title = document.createElement("span");
    title.className = "h2-title";
    words.replaceWith(title);
    title.append(words);
  }

  function put(el, item) {
    bodied(el);
    if (grid) grid.makeWidget(el, { x: item.x, y: item.y, w: item.w, h: item.h });
    else place(el, item);
  }

  function surfaceEl(name) {
    return document.querySelector(`[data-surface="${name}"]`);
  }

  // A text box the owner added has no line in index.html: every one is the
  // same empty heading, so a `text-…` surface is built the first time a page
  // places it rather than shipped as a fixed number of spares. edit.js mints
  // the id; layout.py's own ID pattern is all that constrains it.
  const TEXT_BOX = /^text-/;

  function textBox(name) {
    const el = document.createElement("h2");
    el.className = "band";
    el.dataset.surface = name;
    el.hidden = true;
    gridEl.appendChild(el);
    return el;
  }

  window.CockpitLayout.textBox = textBox;

  // A text box carries no words of its own: `h2.band` is empty in the markup
  // and its title and sentence come from the layout item, so the same element
  // reads differently on two pages and edit mode can rewrite it by writing
  // the document. The dataset copy is what edit.js's syncItems() reads back
  // out when it re-derives the page from the screen.
  const BAND_PLACEHOLDER = "Text";

  // What the shipped document (layout-default.json) says a text box holds, by
  // surface. A stored layout arranged before text boxes existed places the
  // board's bands with no words at all: falling back to the shipped ones is
  // what keeps that page reading "Running" rather than five boxes saying
  // "Text". An owner who clears a title writes "" and gets "" — only a
  // missing key falls back.
  const shipped = new Map();

  function shippedWords(surface) {
    return shipped.get(surface) || {};
  }

  function bandText(el, item) {
    const fallback = shippedWords(item.surface);
    const title = (item.title === undefined ? fallback.title || "" : item.title).trim();
    const subtitle = (item.subtitle === undefined ? fallback.subtitle || "" : item.subtitle).trim();
    el.dataset.title = title;
    el.dataset.subtitle = subtitle;
    const nodes = [document.createTextNode(title || BAND_PLACEHOLDER)];
    if (subtitle) {
      const span = document.createElement("span");
      span.textContent = subtitle;
      nodes.push(span);
    }
    // Only the words and the sentence are this function's: edit.js decorates
    // every surface with its own controls (the "x", a text box's pencil) and
    // GridStack puts its resize handles in the item itself. A rewrite that ate
    // the handles left the box unresizable, and its "x" no longer removed it.
    for (const n of [...el.childNodes]) {
      if (n.nodeType === Node.TEXT_NODE || n.nodeName === "SPAN") n.remove();
    }
    el.prepend(...nodes);
  }

  window.CockpitLayout.bandText = bandText;

  // What each panel is for, one sentence per surface (the document's
  // `descriptions`, LAYOUT.md). Per panel, not per placement: the same panel
  // reads the same on every page. The shipped sentence is the fallback the way
  // a text box's shipped words are, so a layout stored before descriptions
  // existed still explains itself; "" is one the owner cleared.
  const shippedDescriptions = new Map();

  function description(surface) {
    const own = doc && doc.descriptions && doc.descriptions[surface];
    return own !== undefined ? own : shippedDescriptions.get(surface) || "";
  }

  // The heading carries it as a tooltip, not the whole panel: the owner wants
  // it on the panel's name, and a tooltip over every pause in a terminal or a
  // list would be noise.
  function describe(el) {
    const h2 = el.querySelector(":scope > h2");
    if (!h2) return;
    const text = description(el.dataset.surface);
    if (text) h2.title = text;
    else h2.removeAttribute("title");
  }

  // A page's own sentence, shown on its tab (modes.js), with the shipped page
  // of the same id as the fallback, like a panel's.
  const shippedPageDescriptions = new Map();
  function pageDescription(page) {
    return page.description !== undefined ? page.description
      : shippedPageDescriptions.get(page.id) || "";
  }

  function setDescription(surface, text) {
    doc.descriptions = { ...doc.descriptions, [surface]: text };
    const el = surfaceEl(surface);
    if (el) describe(el);
  }

  Object.assign(window.CockpitLayout, { description, setDescription, pageDescription });

  function showPage(id) {
    const page = doc.pages.find((p) => p.id === id) || doc.pages[0];
    // In edit mode every removeWidget/makeWidget below fires GridStack's
    // "change" while edit.js still holds the page being left: syncing then
    // wrote the new page's first panels over the old page's items.
    window.CockpitLayout.placing = true;
    // Drop every placed item before laying out the new page: removeWidget's
    // second argument keeps the element (app.js/snapshot.js/terminal.js hold
    // it by id), and float:true means the drop leaves no compaction behind
    // it for whatever this page still carries.
    for (const el of gridEl.children) {
      if (grid && el.classList.contains("grid-stack-item")) grid.removeWidget(el, false);
      el.hidden = true;
    }
    fitPage(page);
    // window.py's own gotcha (see its win.get_size() comment): a resize
    // is asked for before the page loads, but the compositor settles it
    // asynchronously, so this fitPage can measure main at its old, smaller
    // size the moment the cockpit reappears — cellHeight comes out too
    // small and a row-based page's last row sits short of the real bottom.
    // The one extra measurement, once the browser has actually painted a
    // frame at whatever size main is now, is what catches that up; it costs
    // nothing when the first measurement was already right.
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (current === page && page.rows) fitPage(page);
    }));
    for (const item of page.items) {
      const el = surfaceEl(item.surface);
      if (!el) continue; // a stale surface name in the JSON must not blank the rest of the page
      if (el.closest(".market-own")) continue; // lent to an addon's Marketplace details: it goes back to this place when they close
      el.hidden = false;
      if (el.classList.contains("band")) bandText(el, item);
      put(el, item);
    }
    window.CockpitLayout.placing = false;
    // GridStack's own class, kept as the mark that a page is placed: it is
    // what gridstack.min.css positions items under, and style.css keeps every
    // panel invisible until it is there.
    gridEl.classList.add("grid-stack");
    // The window keeps its view hidden across the swap to this page until now
    // (window.py's `on_page_message`): a finished load is still an empty
    // grid, and this is the first moment there is something worth showing.
    if (!current) window.webkit?.messageHandlers?.pronis?.postMessage({ placed: true });
    current = page;
    document.dispatchEvent(new CustomEvent("pronis:layout", {
      detail: { doc, pages: doc.pages, current: page },
    }));
  }

  window.CockpitLayout.showPage = showPage;
  // overlay.js gives a panel it lifts on top of the screen the same heading-stays body.
  window.CockpitLayout.bodied = bodied;

  // The size a panel nobody sized is given: edit.js's "up to 4x4" cap, one copy.
  const MAX_SPAN = 4;

  /** The first free w x h rectangle on a page, scanning rows top to bottom and columns left to right, as {x, y};
      null when none fits. `rows` is how deep the page may go: a fitting page's own row count, and for a long
      page (rows 0) as far as its deepest item plus the new panel, so a long page always has room below. */
  function freeSpot(items, columns, w, h, rows) {
    const depth = items.reduce((deepest, it) => Math.max(deepest, it.y + it.h), 0);
    const limit = rows || depth + h;
    const taken = (x, y) => items.some((it) => x >= it.x && x < it.x + it.w && y >= it.y && y < it.y + it.h);
    for (let y = 0; y + h <= limit; y++) {
      for (let x = 0; x + w <= columns; x++) {
        let free = true;
        for (let dy = 0; dy < h && free; dy++) for (let dx = 0; dx < w && free; dx++) free = !taken(x + dx, y + dy);
        if (free) return { x, y };
      }
    }
    return null;
  }

  /** Whether some page names `surface`: a panel no page names is not on the dashboard. */
  const isPlaced = (surface) => !!doc && doc.pages.some((p) => p.items.some((it) => it.surface === surface));

  /** Give each of `surfaces` that no page names a place: the last page where a free rectangle fits, else a new
      last page titled `title`. Saved, and the current page drawn again when it took one. Edit mode is the person's
      own hand on the layout, so nothing is placed while it runs. Answers `{ pages, sent, why, named }`: the titles of
      the pages used, whether the save was sent and `placed`, the surfaces
      it put on them (one not mounted is skipped); when nothing was placed, `why` is "edit" (edit mode is on),
      "no-layout" (no layout read yet), "named" (a page already holds them, `named` are those pages' titles) or
      "missing" (the panel is not on this page). Only an explicit press calls it (the Marketplace's "Add to
      dashboard"): a layout the person arranged is never changed by something switching on. */
  function placeUnplaced(surfaces, title) {
    const none = (why, named = []) => ({ pages: [], sent: false, why, named, placed: [] });
    if (document.body.dataset.edit) return none("edit");
    if (!doc) return none("no-layout");
    const named = new Set(doc.pages.flatMap((p) => p.items.map((it) => it.surface)));
    const used = [];
    const placed = [];
    const already = [];
    let redraw = false;
    for (const surface of surfaces) {
      if (named.has(surface)) {
        for (const p of doc.pages) if (p.items.some((it) => it.surface === surface) && !already.includes(p.title)) already.push(p.title);
        continue;
      }
      if (!surfaceEl(surface)) continue;
      let page = doc.pages[doc.pages.length - 1];
      let spot = page && freeSpot(page.items, doc.columns || 12, MAX_SPAN, MAX_SPAN, page.rows);
      if (!spot) {
        page = window.CockpitLayout.addPage(title);
        spot = { x: 0, y: 0 };
      }
      page.items.push({ surface, ...spot, w: MAX_SPAN, h: MAX_SPAN });
      named.add(surface);
      placed.push(surface);
      if (!used.includes(page.title)) used.push(page.title);
      redraw ||= page === current;
    }
    if (!used.length) return none(already.length ? "named" : "missing", already);
    if (redraw) showPage(current.id);
    return { pages: used, sent: window.CockpitLayout.save(), named: already, placed };
  }
  Object.assign(window.CockpitLayout, { MAX_SPAN, freeSpot, placeUnplaced, isPlaced });

  // GridStack runs only while the layout is being edited: placing a page's
  // panels through makeWidget cost 100-160ms in WebKitGTK (loadtime.py) on every
  // open, for drag and resize nobody can use outside edit mode. edit.js calls
  // this on entering and leaving; the page is placed again either way, so
  // leaving is the same CSS placement every page switch gets. Returns the grid.
  window.CockpitLayout.setEditing = (on) => {
    if (!current || !!grid === on) return grid;
    if (on) {
      grid = GridStack.init({
        float: true, column: doc.columns || 12,
        // Not the panels already carrying .grid-stack-item: every page's are,
        // hidden or not, and showPage adds exactly this page's.
        auto: false,
        // GridStack's own margin option only styles a `.grid-stack-item-content`
        // wrapper div, and makeWidget is deliberately called on the surface
        // element itself rather than wrapping it in one (nothing else here
        // expects that extra layer) — so every gutter, edge and between-item
        // alike, is style.css's `.grid-stack-item` margin/width rule instead.
        disableDrag: true, disableResize: true,
      }, gridEl);
    } else {
      grid.destroy(false);
      grid = null;
    }
    // Placed again where they stand, not through showPage: re-showing a
    // panel replays its surface-in animation, and the page would flicker on
    // every toggle. Entering grows the tail on a fitted page too: without it
    // main has nothing to scroll until a page switch refits. WebKitGTK's
    // scrollbar is an overlay, so growing it narrows no column.
    fitPage(current);
    for (const item of current.items) {
      const el = surfaceEl(item.surface);
      if (el && !el.hidden) put(el, item);
    }
    return grid;
  };

  // {} (no file on disk yet) and anything that fails to parse as a layout
  // both mean "there is no stored document to prefer" — the one place that
  // distinction is made, so every caller falls back the same way.
  function isDoc(v) {
    return !!v && typeof v === "object" && Array.isArray(v.pages) && v.pages.length > 0;
  }

  // app.js owns the page's one socket and asks for the stored layout the
  // moment it connects; the answer arrives here as an event. The gateway is
  // on this machine and the answer is one small file read, so it comes back
  // in milliseconds when there is a gateway at all — this ceiling is how long
  // a box whose gateway is down holds a blank dashboard before painting the
  // shipped default, and that is the number worth keeping small. A gateway
  // that is alive but slower than this loses its stored layout for that one
  // load; a refused socket is not what reports it, since the browser can take
  // several seconds to admit a connection failed. `answer-timeout` in the URL
  // is for cockpit/selftest.py, whose swiftshader page under the gate's load
  // missed 1.5 s in 3 of 6 runs (2026-10-07); the window never sets it.
  const ANSWER_TIMEOUT =
    Number(new URLSearchParams(location.search).get("answer-timeout")) || 1500;

  // `ceiling` false: a cached copy is already on screen, so nothing is blank
  // and a late answer is still worth having — it may replace a stale copy.
  function storedLayout(ceiling) {
    return new Promise((resolve) => {
      const done = (value) => {
        clearTimeout(timer);
        document.removeEventListener("pronis:layout-answer", onAnswer);
        document.removeEventListener("pronis:link", onLink);
        resolve(value);
      };
      const timer = ceiling ? setTimeout(() => done(null), ANSWER_TIMEOUT) : null;
      function onAnswer(e) {
        if (e.detail.name === "layout.read") done(e.detail.value && e.detail.value.layout);
      }
      // A socket that failed or was refused answers nothing, ever: stop
      // waiting on it the moment app.js says so, so a box with the gateway
      // down paints the shipped default at once instead of after the ceiling.
      function onLink(e) {
        if (e.detail.status !== "connecting" && e.detail.status !== "live") done(null);
      }
      document.addEventListener("pronis:layout-answer", onAnswer);
      document.addEventListener("pronis:link", onLink);
    });
  }

  function renderDoc(document_) {
    doc = document_;
    window.CockpitLayout.doc = doc;
    window.CockpitLayout.pages = doc.pages;
    for (const el of document.querySelectorAll("section[data-surface]")) describe(el);
    // Built here for every page, not only in showPage(): modes.js lists its
    // jump targets off the DOM once, on the event below.
    for (const page of doc.pages) {
      for (const item of page.items) {
        if (TEXT_BOX.test(item.surface) && !surfaceEl(item.surface)) textBox(item.surface);
      }
    }
    // modes.js (and any later listener) waits on this rather than assuming
    // script order guarantees a document has resolved by the time it runs —
    // it never does, so a synchronous read of window.CockpitLayout.pages right
    // after this script tag would still see the empty array.
    document.dispatchEvent(new CustomEvent("pronis:layout", {
      detail: { doc, pages: doc.pages, current: null },
    }));
  }

  // The last document the gateway confirmed, kept in this browser so the next
  // open paints it at once instead of an empty window for the socket's round
  // trip. Only a copy: the gateway's answer is still what the page ends up
  // showing. Storage can throw (private mode, a full quota), and then the page
  // simply waits the way it does with no copy at all.
  const CACHE_KEY = "pronis.layout";

  function cachedDoc() {
    try {
      const v = JSON.parse(window.pronisStore.get(CACHE_KEY));
      return isDoc(v) ? v : null;
    } catch { return null; }
  }

  function remember(d) {
    return window.pronisStore.set(CACHE_KEY, JSON.stringify(d));
  }

  // The owner's own rearrangement wins over the shipped default when there is
  // one; waiting for the gateway's answer and fetching the shipped file run
  // together, so a slow or absent gateway costs nothing beyond the ceiling
  // above. Exactly one render per document, from this one place, so modes.js's
  // `{ once: true }` listener never sees a second "pronis:layout" and builds its
  // mode strip twice. A cached copy only moves that render earlier; when the
  // gateway then answers with something else, the page reloads and renders the
  // answer (now the cached copy) through this same single path, rather than
  // teaching every "pronis:layout" listener to be torn down and rebuilt for a
  // case that only follows an edit made in another window.
  const early = cachedDoc();
  // Called now, not after the fetch: the listener has to be in place before
  // app.js's socket can deliver the answer.
  const answered = storedLayout(!early);
  // Every "pronis:layout" listener lives in a script after this one (edit.js
  // wires its change handler on the first event, app.js is a module). The
  // gateway's answer can only come after app.js has run, but a cached render
  // could otherwise fire while the parser still waits on one of them.
  const parsed = document.readyState === "loading"
    ? new Promise((r) => document.addEventListener("DOMContentLoaded", r, { once: true }))
    : null;
  Promise.all([fetch("layout-default.json").then((r) => r.json()), parsed]).then(([defaultDoc]) => {
    // Before any render, the cached one included: the shipped words are what a
    // text box with none of its own falls back to.
    for (const page of defaultDoc.pages || []) {
      if (page.description !== undefined) shippedPageDescriptions.set(page.id, page.description);
      for (const item of page.items || []) {
        if (item.title !== undefined || item.subtitle !== undefined) shipped.set(item.surface, item);
      }
    }
    for (const [surface, text] of Object.entries(defaultDoc.descriptions || {})) {
      shippedDescriptions.set(surface, text);
    }
    if (early) renderDoc(early);
    return answered.then((stored) => {
      // null/undefined: no answer (gateway down, timed out, or a read error),
      // which says nothing about the layout, so a cached copy stays up.
      const truth = stored == null ? null : isDoc(stored) ? stored : defaultDoc;
      if (!early) {
        renderDoc(truth || defaultDoc);
        if (truth) remember(truth);
      } else if (truth && JSON.stringify(truth) !== JSON.stringify(early)) {
        // Only when the copy was written: otherwise the reload would render
        // the same stale copy and find it stale again, forever.
        if (remember(truth)) location.reload();
      }
    });
  });

  // Phase 4's write side. The document stays exactly as the editor left it
  // whatever the gateway does with it: a normalised echo is no reason to
  // redraw a grid the editor already knows the state of, and a refusal must
  // never blank a page the owner is looking at. A refusal is worth a line in
  // the console, since it means the file on disk no longer matches the
  // screen.
  window.CockpitLayout.save = function save(newDoc = doc) {
    const detail = { layout: newDoc, sent: false };
    document.dispatchEvent(new CustomEvent("pronis:layout-save", { detail }));
    return detail.sent;
  };

  document.addEventListener("pronis:layout-answer", (e) => {
    if (e.detail.name !== "layout.saved" || !e.detail.value) return;
    if (e.detail.value.error) {
      console.error("the gateway refused the layout; the page keeps the one on screen:",
        e.detail.value.error);
    } else if (isDoc(e.detail.value.layout)) {
      // What the gateway wrote is what it will answer next load, so the copy
      // follows it and that load has nothing to replace.
      remember(e.detail.value.layout);
    }
  });

})();
