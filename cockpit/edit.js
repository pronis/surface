// Phase 4: the layout becomes editable. Everything below is inert until
// body[data-edit] is set — app.js's #head-edit click already toggles that
// attribute (Phase 3's seam); this file only reacts to it, through a
// MutationObserver rather than a second click listener on the same button,
// so it never has to race app.js's own handler to see the attribute it just
// flipped.
//
// GridStack.init (layout.js) leaves its instance on the grid element itself —
// GridStack's own convention (`el.gridstack`), not something layout.js has to
// export on purpose — so this file adds no hook there at all: reading
// gridEl.gridstack is the smallest possible one.
(() => {
  const body = document.body;
  const gridEl = document.getElementById("grid");
  const nav = document.getElementById("modes");
  const headControls = document.getElementById("head-controls");
  const G = () => gridEl.gridstack;

  const COLUMNS = 12; // layout.py's own grid width; every x/x+w check below mirrors its ceiling.
  const MAX_SPAN = 4; // "grown to the largest free rectangle up to 4x4" — the owner's own cap on a guessed size.
  const TEXT_TITLE = 64;      // layout.py's own ceilings for a text box's words.
  const TEXT_SUBTITLE = 160;
  const MODE_KEY = "hai.mode"; // modes.js's own localStorage key, kept in step rather than imported.

  // The page showPage() most recently rendered — the same object reference
  // doc.pages holds, so mutating its .items/.rows here mutates the document
  // save() later sends. Refreshed off "hai:layout", which layout.js already
  // dispatches on every page switch (Phase 2), not just on load — nothing new
  // to wire for that.
  let currentPage = null;
  let wired = false;
  let dragging = false;
  let saveTimer = null;

  document.addEventListener("hai:layout", (e) => {
    if (e.detail.current) currentPage = e.detail.current;
    if (wired) return;
    wired = true;
    const g = G();
    // Persisting here, not just on exit, is what makes a crash or a closed
    // tab mid-drag lose at most the last debounce window rather than the
    // whole edit; both guards are needed since showPage() itself calls
    // removeWidget/makeWidget on every ordinary mode switch, edit mode or not.
    g.on("change", () => {
      if (!body.dataset.edit || !currentPage || preview) return;
      syncItems(currentPage);
      persistSoon();
    });
    g.on("dragstart resizestart", () => { dragging = true; hideAdd(); });
    g.on("dragstop resizestop", () => { dragging = false; });
  });

  // -- persistence --------------------------------------------------------

  function persistNow() {
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
    window.HaiLayout.save();
  }

  function persistSoon() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { saveTimer = null; window.HaiLayout.save(); }, 400);
  }

  // The document's own items list is rebuilt from whatever GridStack is
  // currently showing rather than patched field by field: float:true still
  // lets a resize push a neighbour, so re-deriving the whole list is the only
  // way it is never out of step with the screen.
  function syncItems(page) {
    const items = [];
    for (const el of gridEl.children) {
      if (el.hidden || !el.classList.contains("grid-stack-item")) continue;
      const node = el.gridstackNode;
      if (!node) continue;
      const item = { surface: el.dataset.surface, x: node.x, y: node.y, w: node.w, h: node.h };
      // A text box's words live in the item, not the markup (LAYOUT.md), and
      // this list is re-derived from the screen — so they are read back off
      // the element layout.js wrote them onto, or every drag would erase them.
      if (el.dataset.title) item.title = el.dataset.title;
      if (el.dataset.subtitle) item.subtitle = el.dataset.subtitle;
      items.push(item);
    }
    page.items = items;
  }

  function currentId() {
    return currentPage ? currentPage.id : null;
  }

  // -- enter / leave --------------------------------------------------------

  function enterEdit() {
    G().enableMove(true);
    G().enableResize(true);
    decorateItems();
    decorateModeStrip();
  }

  function leaveEdit() {
    G().enableMove(false);
    G().enableResize(false);
    hideAdd();
    closePicker();
    persistNow();
  }

  new MutationObserver(() => {
    if (body.dataset.edit) enterEdit(); else leaveEdit();
  }).observe(body, { attributes: true, attributeFilter: ["data-edit"] });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !body.dataset.edit) return;
    if (!picker.hidden) { closePicker(); return; }
    // <dialog>'s own Escape handling closes it natively; leaving edit mode on
    // the same keystroke would be a second, unrelated effect riding along.
    if (document.querySelector("dialog[open]")) return;
    delete body.dataset.edit;
  });

  // -- delete a panel ---------------------------------------------------------

  // One "x" per surface, built once for every panel in the DOM — hidden ones
  // included, since a page not on screen right now may still be the one being
  // edited next — and left in the markup for the rest of the session;
  // style.css is what makes it inert outside body[data-edit], not a listener
  // added and torn down on every toggle.
  function decorateItems() {
    for (const el of document.querySelectorAll("[data-surface]")) {
      if (el.querySelector(":scope > .edit-del")) continue;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "edit-del";
      btn.title = "Remove from this page";
      btn.textContent = "×";
      // GridStack wires its own drag start on mousedown at the item level
      // (there is no .grid-stack-item-content handle in this markup, so the
      // whole item is the fallback handle, LAYOUT.md); stopping it here is
      // what keeps a click on this button from also arming a drag.
      btn.addEventListener("mousedown", (e) => e.stopPropagation());
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteItem(el);
      });
      el.appendChild(btn);
      // A text box is the one surface whose content is the owner's to write.
      // It says so with a pencil of its own, beside the words it edits: a
      // double-click alone is a gesture nothing on screen advertises, and the
      // box would read as decoration rather than as something to fill in.
      if (el.classList.contains("band")) {
        const pen = document.createElement("button");
        pen.type = "button";
        pen.className = "edit-text";
        pen.title = "Write this box";
        pen.textContent = "✎";
        pen.addEventListener("mousedown", (e) => e.stopPropagation());
        pen.addEventListener("click", (e) => { e.stopPropagation(); retitle(el); });
        el.appendChild(pen);
        el.addEventListener("dblclick", (e) => { e.stopPropagation(); retitle(el); });
      }
    }
  }

  // Native prompts, synchronous, on the owner's own double-click — the same
  // trade renamePage() makes: two fields do not earn an inline editor.
  function retitle(el) {
    if (!currentPage) return;
    const item = currentPage.items.find((it) => it.surface === el.dataset.surface);
    if (!item) return;
    const title = prompt("Title", el.dataset.title || "");
    if (title === null) return;
    const subtitle = prompt("Sentence under it", el.dataset.subtitle || "");
    if (subtitle === null) return;
    item.title = title.trim().slice(0, TEXT_TITLE);
    item.subtitle = subtitle.trim().slice(0, TEXT_SUBTITLE);
    window.HaiLayout.bandText(el, item);
    persistNow();
  }

  function deleteItem(el) {
    if (!currentPage) return;
    G().removeWidget(el, false);
    // Not a global hide: showPage() re-derives every item's hidden state from
    // scratch on the next page it renders, this page or any other, so this
    // is only ever correcting what the eye sees on the page open right now.
    el.hidden = true;
    syncItems(currentPage);
    persistNow();
  }

  // -- add a panel --------------------------------------------------------

  const addBtn = document.createElement("button");
  addBtn.type = "button";
  addBtn.id = "edit-add";
  addBtn.hidden = true;
  addBtn.textContent = "+";
  gridEl.appendChild(addBtn);

  const picker = document.createElement("ul");
  picker.id = "edit-picker";
  picker.hidden = true;
  gridEl.appendChild(picker);

  // -- resize the window ---------------------------------------------------

  // A grip that resizes the *window*, not a panel: bottom-left, because the
  // window is anchored to the work area's top-right corner and that corner
  // must not move under a resize. It posts through the same seam app.js's
  // own header drag already uses (`hai.postMessage`) — the window is what
  // turns the flag into a native resize (hai_window.py's on_page_message +
  // begin_resize_drag), the same way it turns {drag:true} into a move.
  // `.edit-only` is what keeps it invisible, and so inert, outside edit mode
  // — the same gate `#edit-rows`/`#edit-restore` already use, so there is no
  // second listener to add or remove on every toggle.
  const resizeGrip = document.createElement("div");
  resizeGrip.id = "edit-resize";
  resizeGrip.className = "edit-only";
  resizeGrip.title = "Drag to resize the window";
  resizeGrip.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    window.webkit?.messageHandlers?.hai?.postMessage({ resize: "corner" });
  });
  document.body.appendChild(resizeGrip);

  let hoverCell = null;

  gridEl.addEventListener("mousemove", (e) => {
    if (!body.dataset.edit || dragging || !currentPage) { hideAdd(); return; }
    if (e.target.closest(".grid-stack-item")) { hideAdd(); return; }
    const g = G();
    const { x, y } = g.getCellFromPixel({ left: e.clientX, top: e.clientY }, true);
    // A fitting page has a real floor (layout.py: y+h <= rows); a long page
    // has none, and MAX_SPAN alone bounds how tall a freshly added panel
    // grows into it.
    if (x < 0 || x >= COLUMNS || y < 0 || (currentPage.rows && y >= currentPage.rows)
      || !g.isAreaEmpty(x, y, 1, 1) || !availableSurfaces().length) {
      hideAdd();
      return;
    }
    hoverCell = { x, y };
    const cw = g.cellWidth();
    const ch = g.getCellHeight();
    addBtn.style.left = `${x * cw}px`;
    addBtn.style.top = `${y * ch}px`;
    addBtn.style.width = `${cw}px`;
    addBtn.style.height = `${ch}px`;
    addBtn.hidden = false;
  });
  gridEl.addEventListener("mouseleave", hideAdd);

  function hideAdd() {
    addBtn.hidden = true;
    hoverCell = null;
  }

  // Every surface not already placed on this page, by the same heading-text
  // convention modes.js's own palette already uses for the same job.
  function availableSurfaces() {
    if (!currentPage) return [];
    const placed = new Set(currentPage.items.map((it) => it.surface));
    return [...document.querySelectorAll("[data-surface]")]
      .filter((el) => !placed.has(el.dataset.surface))
      .map((el) => {
        const h2 = el.matches("h2") ? el : el.querySelector("h2");
        // decorateItems() appends its own "x"/pencil buttons into every h2, so
        // firstChild alone can land on one of those once edit mode has run;
        // the label is the first actual text node, never an injected control.
        const textNode = [...h2.childNodes].find((n) => n.nodeType === Node.TEXT_NODE);
        const label = textNode ? textNode.textContent.trim() : "";
        // A text box placed nowhere has never been given words, so its own
        // name is the only thing left to call it by in the list.
        return { surface: el.dataset.surface, label: label || el.dataset.surface };
      });
  }

  addBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (!hoverCell || !currentPage) return;
    // The "+" is a toggle: clicking the cell that opened the list is how the
    // owner puts it away again, since the click that opens it is also the one
    // an outside-click would have to be to close it.
    if (!picker.hidden) { closePicker(); return; }
    openPicker(hoverCell);
  });

  function onOutsideClick(e) {
    if (!picker.contains(e.target) && e.target !== addBtn) closePicker();
  }

  function closePicker() {
    dropPreview();
    picker.hidden = true;
    document.removeEventListener("click", onOutsideClick);
  }

  // -- preview ------------------------------------------------------------

  // The element currently on the grid only to be looked at. Every write to
  // the document is gated on this being null, so a preview never reaches the
  // items list, the gateway, or the file — it is on screen and nowhere else.
  let preview = null;

  function showPreview(surface, cell) {
    dropPreview();
    const el = document.querySelector(`[data-surface="${surface}"]`);
    if (!el || !currentPage) return;
    const { w, h } = fitBox(cell);
    el.hidden = false;
    el.classList.add("edit-preview");
    G().makeWidget(el, { x: cell.x, y: cell.y, w, h });
    preview = el;
  }

  function dropPreview() {
    if (!preview) return;
    G().removeWidget(preview, false);
    preview.hidden = true;
    preview.classList.remove("edit-preview");
    preview = null;
  }

  // Picking the panel that is already being previewed keeps the very
  // rectangle on screen rather than removing it and placing it again.
  function keepPreview() {
    if (!preview) return false;
    preview.classList.remove("edit-preview");
    preview = null;
    syncItems(currentPage);
    persistNow();
    return true;
  }

  function openPicker(cell) {
    closePicker();
    picker.replaceChildren(...availableSurfaces().map((s) => {
      const li = document.createElement("li");
      li.textContent = s.label;
      // Hovering a name shows the panel itself, on the grid, at the size and
      // place it would take — the panel's own live content, not a labelled
      // rectangle, because what a name means is exactly what is hard to
      // remember from the name. It is the real element, placed for real and
      // taken back on the way out, so nothing here can drift from what
      // picking it would actually do.
      li.addEventListener("mouseenter", () => showPreview(s.surface, cell));
      li.addEventListener("mouseleave", dropPreview);
      li.addEventListener("click", () => {
        keepPreview() || placeSurface(s.surface, cell);
        closePicker();
        hideAdd();
      });
      return li;
    }));
    picker.style.left = addBtn.style.left;
    picker.style.top = `calc(${addBtn.style.top} + ${addBtn.style.height} + 4px)`;
    picker.hidden = false;
    // A previewed panel grows right and down from this same cell, so a list
    // directly below it covers the very thing it is there to show. Standing
    // to the left of the cell keeps both readable; against the grid's left
    // edge there is nowhere to stand, and the list stays where it was.
    const room = parseFloat(addBtn.style.left) - picker.offsetWidth - 6;
    if (room >= 0) picker.style.left = `${room}px`;
    document.addEventListener("click", onOutsideClick);
  }

  // Greedy width-then-height growth from the picked cell, capped at 4x4.
  // ponytail: not a true largest-empty-rectangle scan — good enough for a
  // panel that never grows past 4x4 anyway; upgrade to a real scan only if a
  // picked spot starts leaving an obviously bigger hole unused.
  function fitBox(cell) {
    const g = G();
    const maxW = Math.min(MAX_SPAN, COLUMNS - cell.x);
    let w = 1;
    while (w < maxW && g.isAreaEmpty(cell.x, cell.y, w + 1, 1)) w++;
    const maxH = currentPage.rows ? Math.min(MAX_SPAN, currentPage.rows - cell.y) : MAX_SPAN;
    let h = 1;
    while (h < maxH && g.isAreaEmpty(cell.x, cell.y, w, h + 1)) h++;
    return { w, h };
  }

  function placeSurface(surface, cell) {
    const el = document.querySelector(`[data-surface="${surface}"]`);
    if (!el || !currentPage) return;
    const { w, h } = fitBox(cell);
    G().makeWidget(el, { x: cell.x, y: cell.y, w, h });
    el.hidden = false;
    syncItems(currentPage);
    persistNow();
  }

  // -- pages ----------------------------------------------------------------

  // Switches the mode shell the same way modes.js's own apply() does, for
  // pages this file creates or removes after modes.js's boot() has already
  // run once and stopped listening for a reason to rebuild its own list.
  function switchTo(id) {
    body.dataset.mode = id;
    window.HaiLayout.showPage(id);
    for (const b of nav.querySelectorAll("button[data-mode]")) {
      b.classList.toggle("active", b.dataset.mode === id);
    }
    try { localStorage.setItem(MODE_KEY, id); } catch { /* private mode: a session-only choice */ }
  }

  function renumberModeStrip() {
    [...nav.querySelectorAll("button[data-mode]")].forEach((b, i) => {
      b.querySelector("kbd").textContent = String(i + 1);
    });
  }

  // Retrofits modes.js's own buttons (built once, at boot) with the "x" and
  // the rename gesture rather than rebuilding the strip: those buttons still
  // carry modes.js's own click listener and its number-key shortcut reads the
  // same live pages array this file mutates, so replacing them would only
  // trade a working seam for a second one that has to reimplement it.
  function decorateModeStrip() {
    for (const b of nav.querySelectorAll("button[data-mode]")) decorateModeButton(b);
    if (!nav.querySelector(".edit-page-add")) {
      const add = document.createElement("button");
      add.type = "button";
      add.className = "edit-page-add";
      add.title = "Add a page";
      add.textContent = "+";
      add.addEventListener("click", addPage);
      nav.insertBefore(add, document.getElementById("palette-open"));
    }
  }

  function decorateModeButton(b) {
    if (b.querySelector(":scope > .edit-del-page")) return;
    const x = document.createElement("span");
    x.className = "edit-del edit-del-page";
    x.title = "Delete this page";
    x.textContent = "×";
    x.addEventListener("click", (e) => { e.stopPropagation(); deletePage(b.dataset.mode); });
    b.appendChild(x);
    b.addEventListener("dblclick", (e) => { e.stopPropagation(); renamePage(b.dataset.mode); });
  }

  function deletePage(id) {
    const pages = window.HaiLayout.pages;
    if (pages.length <= 1) return; // the owner's hard floor: never zero pages.
    const i = pages.findIndex((p) => p.id === id);
    if (i < 0) return;
    const wasCurrent = currentId() === id;
    pages.splice(i, 1);
    const btn = nav.querySelector(`button[data-mode="${id}"]`);
    if (btn) btn.remove();
    renumberModeStrip();
    if (wasCurrent) switchTo(pages[Math.max(0, i - 1)].id);
    persistNow();
  }

  function addPage() {
    const pages = window.HaiLayout.pages;
    // Lowercase-alphanumeric by construction (Date.now/Math.random in base
    // 36), so it already satisfies layout.py's ID pattern with no escaping.
    const id = `page-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
    const page = { id, title: "Untitled", rows: 12, cellHeight: 38, items: [] };
    pages.push(page);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.dataset.mode = id;
    const kbd = document.createElement("kbd");
    btn.append(kbd, page.title);
    btn.addEventListener("click", () => switchTo(id));
    decorateModeButton(btn);
    nav.insertBefore(btn, nav.querySelector(".edit-page-add"));
    renumberModeStrip();
    switchTo(id);
    persistNow();
  }

  function renamePage(id) {
    const page = window.HaiLayout.pages.find((p) => p.id === id);
    if (!page) return;
    // Native and synchronous, for one field on the owner's own click — a
    // custom inline editor buys nothing here a browser doesn't give for free.
    const next = prompt("Rename page", page.title);
    if (!next || !next.trim()) return;
    page.title = next.trim().slice(0, 64); // layout.py's own title length ceiling.
    const btn = nav.querySelector(`button[data-mode="${id}"]`);
    if (!btn) return;
    for (const node of [...btn.childNodes]) {
      if (node.nodeType === Node.TEXT_NODE) node.remove();
    }
    btn.insertBefore(document.createTextNode(page.title), btn.querySelector(".edit-del-page"));
    persistNow();
  }

  // A page's own two kinds (LAYOUT.md), one button each rather than one that
  // flips between them: which of the two a page is on is not visible from the
  // page itself, so a single control never says what it is about to do.
  // Both hand the refit back to showPage(), the same call every mode switch
  // already makes, rather than duplicating fitPage()'s math here.

  function makeFit() {
    if (!currentPage) return;
    // A long page's panels sit wherever its length allowed, which on the
    // Board is dozens of rows down. Fitting it to the window means fitting to
    // what is on it — a flat 12 would leave every panel below row 12 hanging
    // past the floor, and layout.py refuses a document like that outright, so
    // the whole save would be lost rather than this one page.
    currentPage.rows = currentPage.items.reduce((n, it) => Math.max(n, it.y + it.h), 1);
    window.HaiLayout.showPage(currentPage.id);
    persistNow();
  }

  function makeScroll() {
    if (!currentPage || !currentPage.rows) return;
    // The page keeps the cell height it is being looked at right now. Falling
    // back to the document's own 38px instead is what used to shrink every
    // panel on the spot and leave the page too short to scroll at all: a
    // 12-row page in an 816px window is on 67px cells, and 38 is barely half
    // of that.
    currentPage.cellHeight = Math.round(G().getCellHeight());
    currentPage.rows = 0;
    window.HaiLayout.showPage(currentPage.id);
    persistNow();
  }

  // Re-fetches the shipped file and reloads: a full reset is rare enough that
  // reusing the page's own normal boot sequence (layout.js's Promise.all,
  // modes.js's boot()) is simpler and safer than hand-rebuilding the grid and
  // the mode strip's DOM to match a wholesale-different page set in place.
  async function restoreDefaults() {
    const res = await fetch("layout-default.json");
    const def = await res.json();
    // Reloading is what rebuilds the grid and the mode strip, but a reload
    // tears the socket down: wait for the gateway to say it has the document
    // before doing it, or the reset is thrown away half-sent and the page
    // comes back on the layout the owner just asked to be rid of.
    await new Promise((resolve) => {
      const done = () => { clearTimeout(timer); document.removeEventListener("hai:layout-answer", onSaved); resolve(); };
      const timer = setTimeout(done, 2000);
      function onSaved(e) { if (e.detail.name === "layout.saved") done(); }
      document.addEventListener("hai:layout-answer", onSaved);
      if (!window.HaiLayout.save(def)) done();
    });
    location.reload();
  }

  const fitBtn = document.createElement("button");
  fitBtn.type = "button";
  fitBtn.id = "edit-fit";
  fitBtn.className = "head-btn edit-only";
  fitBtn.title = "Fit this page to the window";
  fitBtn.textContent = "⤡";
  fitBtn.addEventListener("click", makeFit);
  headControls.appendChild(fitBtn);

  const scrollBtn = document.createElement("button");
  scrollBtn.type = "button";
  scrollBtn.id = "edit-scroll";
  scrollBtn.className = "head-btn edit-only";
  scrollBtn.title = "Let this page be longer than the window";
  scrollBtn.textContent = "↕";
  scrollBtn.addEventListener("click", makeScroll);
  headControls.appendChild(scrollBtn);

  const restoreBtn = document.createElement("button");
  restoreBtn.type = "button";
  restoreBtn.id = "edit-restore";
  restoreBtn.className = "head-btn edit-only";
  restoreBtn.title = "Restore the shipped layout";
  restoreBtn.textContent = "↺";
  restoreBtn.addEventListener("click", restoreDefaults);
  headControls.appendChild(restoreBtn);
})();
