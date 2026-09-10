// Phase 2: a panel's rectangle is data now, not a grid-template-areas rule.
// This file owns every placement decision GridStack makes; style.css keeps
// only what makes a panel look like a panel (LAYOUT.md's split). modes.js
// reads the page list off window.HaiLayout rather than carrying its own copy.
window.HaiLayout = { doc: null, pages: [], showPage: () => {} };

(() => {
  const main = document.querySelector("main");
  // GridStack sizes and positions against #grid, not main — see the comment
  // on #grid in index.html for why an absolutely positioned item can't be
  // inset by main's own padding, and why a plain in-flow div is needed.
  const gridEl = document.getElementById("grid");
  let grid = null;
  let doc = null;
  let current = null;

  // Two kinds of page (the owner's hard requirement, not a Board special
  // case): rows:N must fit the window, so maxRow caps it and cellHeight is
  // the container's live height divided by N — the page never scrolls.
  // rows:0 is as long as its content: no maxRow, so a panel placed past the
  // bottom extends the page instead of being clamped, and the document's own
  // pixel cellHeight is used as-is so the page scrolls instead. main's
  // clientHeight, less #grid's own margin, is the fit target: #grid holds
  // nothing but absolutely positioned items, so its own height is whatever
  // GridStack last wrote from this very cellHeight — reading it here would
  // divide the answer by itself and collapse every row to a pixel.
  function fitPage(page) {
    if (page.rows) {
      const gap = parseFloat(getComputedStyle(gridEl).marginTop) || 0;
      const px = Math.max(1, Math.floor((main.clientHeight - gap * 2) / page.rows));
      grid.updateOptions({ maxRow: page.rows, cellHeight: px });
    } else {
      grid.updateOptions({ maxRow: 0, cellHeight: page.cellHeight || doc.cellHeight || 38 });
    }
  }

  function surfaceEl(name) {
    return document.querySelector(`[data-surface="${name}"]`);
  }

  function showPage(id) {
    const page = doc.pages.find((p) => p.id === id) || doc.pages[0];
    // Drop every placed item before laying out the new page: removeWidget's
    // second argument keeps the element (app.js/snapshot.js/terminal.js hold
    // it by id), and float:true means the drop leaves no compaction behind
    // it for whatever this page still carries.
    for (const el of gridEl.children) {
      if (el.classList.contains("grid-stack-item")) grid.removeWidget(el, false);
      el.hidden = true;
    }
    fitPage(page);
    for (const item of page.items) {
      const el = surfaceEl(item.surface);
      if (!el) continue; // a stale surface name in the JSON must not blank the rest of the page
      el.hidden = false;
      grid.makeWidget(el, { x: item.x, y: item.y, w: item.w, h: item.h });
    }
    current = page;
    document.dispatchEvent(new CustomEvent("hai:layout", {
      detail: { doc, pages: doc.pages, current: page },
    }));
  }

  window.HaiLayout.showPage = showPage;

  fetch("layout-default.json")
    .then((r) => r.json())
    .then((json) => {
      doc = json;
      window.HaiLayout.doc = doc;
      window.HaiLayout.pages = doc.pages;
      grid = GridStack.init({
        float: true, column: doc.columns || 12,
        // GridStack's own margin option only styles a `.grid-stack-item-content`
        // wrapper div, and makeWidget below is deliberately called on the
        // surface element itself rather than wrapping it in one (nothing else
        // here expects that extra layer) — so every gutter, edge and
        // between-item alike, is style.css's `.grid-stack-item` margin/width
        // rule instead, not this option.
        disableDrag: true, disableResize: true,
        // Phase 2 renders the layout; Phase 4 makes it editable. Until then
        // every placement comes from the JSON, never from a drag.
      }, gridEl);
      // A fitting page's cellHeight depends on the container's live height,
      // so a window resize (not just a page switch) has to recompute it; a
      // content page's cellHeight is fixed and the container scrolls instead,
      // so a resize never touches it.
      new ResizeObserver(() => { if (current?.rows) fitPage(current); }).observe(main);
      // modes.js (and any later listener) waits on this rather than assuming
      // script order guarantees the fetch above has resolved by the time it
      // runs — it never does, so a synchronous read of window.HaiLayout.pages
      // right after this script tag would still see the empty array.
      document.dispatchEvent(new CustomEvent("hai:layout", {
        detail: { doc, pages: doc.pages, current: null },
      }));
    });
})();
