// Phase 4: the layout becomes editable. Everything below is inert until
// body[data-edit] is set — app.js's #head-edit click already toggles that
// attribute (Phase 3's seam); this file only reacts to it, through a
// MutationObserver rather than a second click listener on the same button,
// so it never has to race app.js's own handler to see the attribute it just
// flipped.
//
// GridStack runs only while editing: layout.js's setEditing starts a fresh one
// on the way in and destroys it on the way out. It leaves its instance on the
// grid element itself — GridStack's own convention (`el.gridstack`) — so G()
// reads it there, and is only ever called in edit mode.
(() => {
  const body = document.body;
  const gridEl = document.getElementById("grid");
  const nav = document.getElementById("modes");
  const G = () => gridEl.gridstack;

  const COLUMNS = 12; // layout.py's own grid width; every x/x+w check below mirrors its ceiling.
  const MAX_SPAN = 4; // "grown to the largest free rectangle up to 4x4" — the owner's own cap on a guessed size.
  const TEXT_TITLE = 64;      // layout.py's own ceilings for a text box's words.
  const TEXT_SUBTITLE = 160;
  const DESCRIPTION = 240;    // layout.py's ceiling on a panel's description.
  const MODE_KEY = "pronis.mode"; // modes.js's own localStorage key, kept in step rather than imported.

  // The page showPage() most recently rendered — the same object reference
  // doc.pages holds, so mutating its .items/.rows here mutates the document
  // save() later sends. Refreshed off "pronis:layout", which layout.js already
  // dispatches on every page switch (Phase 2), not just on load — nothing new
  // to wire for that.
  let currentPage = null;
  let dragging = false;
  let saveTimer = null;

  document.addEventListener("pronis:layout", (e) => {
    if (e.detail.current) currentPage = e.detail.current;
  });

  // -- persistence --------------------------------------------------------

  function persistNow() {
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
    window.CockpitLayout.save();
  }

  function persistSoon() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { saveTimer = null; window.CockpitLayout.save(); }, 400);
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
    // A fitted page's rows is left alone: it sizes the cells to the window, so
    // growing it to cover a panel put below squeezed the whole page instead of
    // letting that panel scroll into view. Only Fit (makeFit) changes it.
    page.items = items;
  }

  function currentId() {
    return currentPage ? currentPage.id : null;
  }

  // -- enter / leave --------------------------------------------------------

  function enterEdit() {
    const g = window.CockpitLayout.setEditing(true);
    if (!g) return; // no page placed yet, so nothing to edit
    // A new grid every time, so its listeners are wired every time. Persisting
    // here, not just on exit, is what makes a crash or a closed tab mid-drag
    // lose at most the last debounce window rather than the whole edit; the
    // guard is needed since showPage() calls removeWidget/makeWidget on every
    // page switch made in edit mode.
    g.on("change", () => {
      if (!body.dataset.edit || !currentPage || preview || window.CockpitLayout.placing) return;
      syncItems(currentPage);
      persistSoon();
    });
    g.on("dragstart resizestart", () => { dragging = true; hideAdd(); });
    g.on("dragstop resizestop", () => { dragging = false; });
    g.enableMove(true);
    g.enableResize(true);
    decorateItems();
    decorateModeStrip();
  }

  function leaveEdit() {
    hideAdd();
    closePicker();
    persistNow();
    window.CockpitLayout.setEditing(false);
  }

  new MutationObserver(() => {
    if (body.dataset.edit) enterEdit(); else leaveEdit();
  }).observe(body, { attributes: true, attributeFilter: ["data-edit"] });

  // In edit mode the wheel moves the page, never a panel's own list or terminal:
  // a fitted page is panels wall to wall, so every wheel landed in one of them and
  // the empty rows below (EDIT_SPARE_ROWS) could not be scrolled to. Ctrl+wheel
  // stays the zoom. The open picker scrolls its own list: it is edit mode's own
  // control, not a panel.
  const main = document.querySelector("main");
  main.addEventListener("wheel", (e) => {
    if (!body.dataset.edit || e.ctrlKey || e.target.closest("#edit-picker")) return;
    e.preventDefault();
    e.stopPropagation();
    const unit = e.deltaMode === 1 ? 40 : e.deltaMode === 2 ? main.clientHeight : 1;
    main.scrollBy(0, e.deltaY * unit);
  }, { capture: true, passive: false });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !body.dataset.edit) return;
    if (!picker.hidden) { closePicker(); return; }
    // <dialog>'s own Escape handling closes it natively; leaving edit mode on
    // the same keystroke would be a second, unrelated effect riding along.
    if (document.querySelector("dialog[open]")) return;
    delete body.dataset.edit;
  });

  // -- delete a panel ---------------------------------------------------------

  // One shape for every small control this file builds by hand — a button, a
  // kbd, a picker's <li> — so each is this with different text and handlers,
  // not its own little createElement/set-properties block.
  function mkEl(tag, { id, text, title, className, onclick, stopMousedown } = {}) {
    const el = document.createElement(tag);
    if (tag === "button") el.type = "button";
    if (id) el.id = id;
    if (text != null) el.textContent = text;
    if (title) el.title = title;
    if (className) el.className = className;
    if (stopMousedown) el.addEventListener("mousedown", (e) => e.stopPropagation());
    if (onclick) el.addEventListener("click", onclick);
    return el;
  }

  // One "x" per surface, built once for every panel in the DOM — hidden ones
  // included, since a page not on screen right now may still be the one being
  // edited next — and left in the markup for the rest of the session;
  // style.css is what makes it inert outside body[data-edit], not a listener
  // added and torn down on every toggle.
  function decorateItems() {
    for (const el of document.querySelectorAll("[data-surface]")) {
      if (el.querySelector(":scope > .edit-del")) continue;
      // GridStack wires its own drag start on mousedown at the item level
      // (there is no .grid-stack-item-content handle in this markup, so the
      // whole item is the fallback handle, LAYOUT.md); stopMousedown is what
      // keeps a click on this button from also arming a drag.
      const btn = mkEl("button", {
        className: "edit-del", title: "Remove from this page", text: "×",
        stopMousedown: true, onclick: (e) => { e.stopPropagation(); deleteItem(el); },
      });
      el.appendChild(btn);
      // A text box is the one surface whose content is the owner's to write.
      // It says so with a pencil of its own, beside the words it edits: a
      // double-click alone is a gesture nothing on screen advertises, and the
      // box would read as decoration rather than as something to fill in.
      if (el.classList.contains("band")) {
        const pen = mkEl("button", {
          className: "edit-text", title: "Write this box", text: "✎",
          stopMousedown: true, onclick: (e) => { e.stopPropagation(); retitle(el); },
        });
        el.appendChild(pen);
        el.addEventListener("dblclick", (e) => { e.stopPropagation(); retitle(el); });
      } else if (gridEl.contains(el)) {
        // Grid panels only: the Messages overlay carries a surface too.
        // The description, shown on every panel while editing — on hover alone
        // it would be the one thing about a panel the editor cannot see at a
        // glance — and rewritten by clicking it.
        const desc = mkEl("button", {
          className: "edit-desc", title: "Describe this panel",
          stopMousedown: true, onclick: (e) => { e.stopPropagation(); redescribe(el, desc); },
        });
        el.appendChild(desc);
      }
    }
    for (const desc of document.querySelectorAll("[data-surface] > .edit-desc")) {
      descText(desc, window.CockpitLayout.description(desc.parentElement.dataset.surface));
    }
  }

  const DESC_PLACEHOLDER = "Add a description";

  function descText(desc, text) {
    desc.textContent = text || DESC_PLACEHOLDER;
    desc.classList.toggle("empty", !text);
  }

  function redescribe(el, desc) {
    if (el.querySelector(":scope > .edit-inline")) return;
    const surface = el.dataset.surface;
    desc.hidden = true;
    inlineEdit([{ label: "What this panel is for", value: window.CockpitLayout.description(surface), max: DESCRIPTION }],
      (box) => { box.classList.add("edit-desc-field"); el.appendChild(box); }, (words) => {
        desc.hidden = false;
        if (!words) return;
        window.CockpitLayout.setDescription(surface, words[0]);
        descText(desc, words[0]);
        persistNow();
      });
  }

  // Words are taken in fields on the page itself, never through prompt():
  // WebKitGTK runs a prompt on the renderer's main thread and the whole
  // cockpit freezes behind it. Enter or leaving the fields keeps what was
  // typed; Escape puts the old words back, and the fields hold the keyboard
  // while open (keyboard.js), or the window would read that Escape as "shrink
  // to the orb". `done` gets the trimmed values, or null for Escape.
  function inlineEdit(fields, place, done) {
    const box = mkEl("div", { className: "edit-inline", stopMousedown: true });
    const inputs = fields.map(({ label, value, max }) => {
      const input = document.createElement("input");
      Object.assign(input, { value, maxLength: max, placeholder: label, title: label });
      return input;
    });
    box.append(...inputs);
    let open = true;
    const finish = (keep) => {
      if (!open) return;
      open = false;
      box.remove();
      window.pronisKeyboard?.refresh();
      done(keep ? inputs.map((i) => i.value.trim()) : null);
    };
    box.addEventListener("keydown", (e) => {
      // Stopped here so edit mode's own Escape (leave edit mode) and the
      // mode strip's digit keys never see a key meant for the field.
      e.stopPropagation();
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      if (e.key === "Escape") { e.preventDefault(); finish(false); }
    });
    box.addEventListener("focusout", (e) => { if (!box.contains(e.relatedTarget)) finish(true); });
    // A click in a field must not reach the button or box it sits over.
    for (const type of ["click", "dblclick"]) box.addEventListener(type, (e) => e.stopPropagation());
    place(box);
    inputs[0].focus();
    inputs[0].select();
    window.pronisKeyboard?.refresh();
  }

  function retitle(el) {
    if (!currentPage || el.querySelector(":scope > .edit-inline")) return;
    const item = currentPage.items.find((it) => it.surface === el.dataset.surface);
    if (!item) return;
    inlineEdit([
      { label: "Title", value: el.dataset.title || "", max: TEXT_TITLE },
      { label: "Sentence under it", value: el.dataset.subtitle || "", max: TEXT_SUBTITLE },
    ], (box) => el.appendChild(box), (words) => {
      if (!words) return;
      [item.title, item.subtitle] = words;
      window.CockpitLayout.bandText(el, item);
      persistNow();
    });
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

  const addBtn = mkEl("button", { id: "edit-add", text: "+" });
  addBtn.hidden = true;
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
  // turns the flag into a native resize (window.py's on_page_message +
  // begin_resize_drag), the same way it turns {drag:true} into a move.
  // `.edit-only` is what keeps it invisible, and so inert, outside edit mode
  // — the same gate `#edit-rows`/`#edit-restore` already use, so there is no
  // second listener to add or remove on every toggle.
  const resizeGrip = mkEl("div", {
    id: "edit-resize", className: "edit-only", title: "Drag to resize the window",
  });
  resizeGrip.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    window.webkit?.messageHandlers?.pronis?.postMessage({ resize: "corner" });
  });
  document.body.appendChild(resizeGrip);

  let hoverCell = null;

  gridEl.addEventListener("mousemove", (e) => {
    if (!body.dataset.edit || dragging || !currentPage) { hideAdd(); return; }
    if (e.target.closest(".grid-stack-item")) { hideAdd(); return; }
    const g = G();
    const { x, y } = g.getCellFromPixel({ left: e.clientX, top: e.clientY }, true);
    // No floor on y: a panel below a fitted page's rows extends the page and
    // main scrolls to it, so there is nowhere below the grid a panel cannot go.
    if (x < 0 || x >= COLUMNS || y < 0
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

  // The picker's headings, in the order it lists them. A panel's category is
  // its section's data-category in index.html, written next to its markup; a
  // category missing here sorts last (tests/test_layout.py fails on one).
  const CATEGORIES = ["Your day", "Ask the box", "Coding agents", "Trust and spend",
    "Memory and input", "Background", "System"];
  const UNPLACED_HEADING = "Not on any page";

  // Every surface not already placed on this page, by the same heading-text
  // convention modes.js's own palette already uses for the same job. Text
  // boxes are one entry, not one per box: they are all the same empty heading
  // until written, so picking it makes a new one (surface: null).
  function availableSurfaces() {
    if (!currentPage) return [];
    const placed = new Set(currentPage.items.map((it) => it.surface));
    // Grid children only: the Messages overlay lives in a <dialog>, and
    // GridStack's removeWidget no-ops on an element outside the grid, so its
    // preview left a ghost node that shrank every later preview to one cell.
    return [...gridEl.querySelectorAll(":scope > [data-surface]:not(.band)")]
      .filter((el) => !placed.has(el.dataset.surface))
      .map((el) => {
        const h2 = el.matches("h2") ? el : el.querySelector("h2");
        // decorateItems() appends its own "x"/pencil buttons into every h2, so
        // firstChild alone can land on one of those once edit mode has run;
        // the label is the first actual text node, never an injected control.
        const textNode = [...(h2.querySelector(":scope > .h2-title") || h2).childNodes].find((n) => n.nodeType === Node.TEXT_NODE);
        const label = textNode ? textNode.textContent.trim() : "";
        return { surface: el.dataset.surface, label: label || el.dataset.surface, category: el.dataset.category || "" };
      })
      .concat({ surface: null, label: TEXT_BOX_LABEL });
  }

  const TEXT_BOX_LABEL = "Text box";

  // The box the open picker's "Text box" entry previews and places. Minted on
  // first use so the list can be opened and closed without leaving empty
  // headings in the grid, and dropped again by closePicker() unless it landed.
  let pendingText = null;

  function pendingTextSurface() {
    if (!pendingText) {
      // Same construction as addPage()'s id, so it already satisfies layout.py's ID pattern.
      const id = `text-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
      pendingText = window.CockpitLayout.textBox(id);
      window.CockpitLayout.bandText(pendingText, { surface: id });
      decorateItems();
    }
    return pendingText.dataset.surface;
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
    if (pendingText && !currentPage?.items.some((it) => it.surface === pendingText.dataset.surface)) {
      pendingText.remove();
    }
    pendingText = null;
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
    // Set before makeWidget: its "change" must see a preview, or the panel
    // only hovered is synced into the page and saved.
    preview = el;
    G().makeWidget(el, { x: cell.x, y: cell.y, w, h });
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

  // The flat list grouped so it scans: one heading per category, then the
  // panels placed on no page at all — the ones the owner is not using, which
  // he reaches for least — then the Text box. A heading is an <li> too, so
  // the list stays one scroller; it carries no handlers and is not an option.
  function pickerRows() {
    const onAPage = new Set(window.CockpitLayout.pages.flatMap((p) => p.items.map((it) => it.surface)));
    const all = availableSurfaces();
    const text = all.filter((s) => !s.surface);
    const panels = all.filter((s) => s.surface);
    const rank = (c) => { const i = CATEGORIES.indexOf(c); return i < 0 ? CATEGORIES.length : i; };
    const used = panels.filter((s) => onAPage.has(s.surface));
    const heads = [...new Set(used.map((s) => s.category))].sort((a, b) => rank(a) - rank(b));
    const rows = [];
    for (const head of heads) {
      rows.push({ heading: head || "Other" }, ...used.filter((s) => s.category === head));
    }
    const unused = panels.filter((s) => !onAPage.has(s.surface))
      .sort((a, b) => rank(a.category) - rank(b.category));
    if (unused.length) rows.push({ heading: UNPLACED_HEADING }, ...unused.map((s) => ({ ...s, tagged: true })));
    return rows.concat(text);
  }

  function openPicker(cell) {
    closePicker();
    picker.replaceChildren(...pickerRows().map((s) => {
      if (s.heading) {
        const head = mkEl("li", { className: "picker-group", text: s.heading });
        head.setAttribute("role", "presentation");
        return head;
      }
      const li = mkEl("li", { text: s.label, title: s.surface ? window.CockpitLayout.description(s.surface) : "" });
      // Out of its own group, an unused panel still says what kind it is; the
      // suffix is CSS (::after), so the entry's text stays the panel's name.
      if (s.tagged && s.category) li.dataset.category = s.category;
      if (!s.surface) li.className = "picker-new";
      // Hovering a name shows the panel itself, on the grid, at the size and
      // place it would take — the panel's own live content, not a labelled
      // rectangle, because what a name means is exactly what is hard to
      // remember from the name. It is the real element, placed for real and
      // taken back on the way out, so nothing here can drift from what
      // picking it would actually do.
      const surface = () => s.surface || pendingTextSurface();
      li.addEventListener("mouseenter", () => showPreview(surface(), cell));
      li.addEventListener("mouseleave", dropPreview);
      li.addEventListener("click", () => {
        keepPreview() || placeSurface(surface(), cell);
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
    // Opened from a low cell, the grouped list ran past the window's bottom:
    // lift it until its foot is on screen, never above the grid's top.
    const over = picker.getBoundingClientRect().bottom - window.innerHeight + 6;
    if (over > 0) picker.style.top = `${Math.max(0, picker.offsetTop - over)}px`;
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
    let h = 1;
    while (h < MAX_SPAN && g.isAreaEmpty(cell.x, cell.y, w, h + 1)) h++;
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
    window.CockpitLayout.showPage(id);
    for (const b of nav.querySelectorAll("button[data-mode]")) {
      b.classList.toggle("active", b.dataset.mode === id);
    }
    window.pronisStore.set(MODE_KEY, id); // blocked storage: a session-only choice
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
      const add = mkEl("button", {
        className: "edit-page-add", title: "Add a page", text: "+", onclick: addPage,
      });
      nav.insertBefore(add, document.getElementById("palette-open"));
    }
  }

  // What throws away the owner's work takes two clicks: the first arms the
  // control, the second acts. confirm() would freeze WebKitGTK, and a page's
  // × or Restore is small enough to hit by accident. Left alone, the arming
  // lapses, so a stray click much later is not read as the answer.
  function armed(el, action) {
    if (el.classList.contains("armed")) {
      clearTimeout(el._disarm);
      el.classList.remove("armed");
      action();
      return;
    }
    el.classList.add("armed");
    clearTimeout(el._disarm);
    el._disarm = setTimeout(() => el.classList.remove("armed"), 3000);
  }

  function decorateModeButton(b) {
    if (b.querySelector(":scope > .edit-del-page")) return;
    // A span, not a button: a <button> nested in the page's own button is
    // invalid markup, and the page's click would swallow it.
    const pen = mkEl("span", {
      className: "edit-text edit-text-page", title: "Rename this page", text: "✎",
      onclick: (e) => { e.stopPropagation(); renamePage(b.dataset.mode); },
    });
    b.appendChild(pen);
    const x = mkEl("span", {
      className: "edit-del edit-del-page", text: "×",
      onclick: (e) => { e.stopPropagation(); armed(x, () => deletePage(b.dataset.mode)); },
    });
    b.appendChild(x);
    const page = window.CockpitLayout.pages.find((p) => p.id === b.dataset.mode);
    nameDelete(x, page ? page.title : "");
    const desc = mkEl("span", {
      className: "edit-desc-page", title: "Describe this page", stopMousedown: true,
      onclick: (e) => { e.stopPropagation(); redescribePage(b.dataset.mode); },
    });
    descText(desc, page ? window.CockpitLayout.pageDescription(page) : "");
    b.appendChild(desc);
    b.addEventListener("dblclick", (e) => { e.stopPropagation(); renamePage(b.dataset.mode); });
  }

  // With the strip down to digits (header.js fitHeader) the × is all that says
  // which page goes, so it carries the name in its hover and its armed hint.
  function nameDelete(x, title) {
    x.dataset.page = title;
    x.title = `Delete page ${title} (click twice)`;
  }

  function deletePage(id) {
    const pages = window.CockpitLayout.pages;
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
    const pages = window.CockpitLayout.pages;
    // Lowercase-alphanumeric by construction (Date.now/Math.random in base
    // 36), so it already satisfies layout.py's ID pattern with no escaping.
    const id = `page-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
    const page = { id, title: "Untitled", rows: 12, cellHeight: 38, items: [] };
    pages.push(page);
    const btn = mkEl("button", { onclick: () => switchTo(id) });
    btn.dataset.mode = id;
    btn.append(mkEl("kbd"), page.title);
    decorateModeButton(btn);
    nav.insertBefore(btn, nav.querySelector(".edit-page-add"));
    renumberModeStrip();
    switchTo(id);
    persistNow();
  }

  function renamePage(id) {
    const page = window.CockpitLayout.pages.find((p) => p.id === id);
    const btn = nav.querySelector(`button[data-mode="${id}"]`);
    if (!page || !btn || btn.hidden) return;
    // The field stands in the button's place rather than inside it: a field
    // inside a <button> hands its clicks to the button.
    btn.hidden = true;
    inlineEdit([{ label: "Page name", value: page.title, max: 64 }], // layout.py's title ceiling
      (box) => btn.before(box), (words) => {
        btn.hidden = false;
        const next = words && words[0];
        if (!next) return;
        page.title = next;
        for (const node of [...btn.childNodes]) {
          if (node.nodeType === Node.TEXT_NODE) node.remove();
        }
        btn.insertBefore(document.createTextNode(page.title), btn.querySelector(".edit-text-page"));
        nameDelete(btn.querySelector(".edit-del-page"), page.title);
        persistNow();
      });
  }

  // The page's description, on a line under its tab, rewritten in a field
  // that takes that line's place. The field goes in the strip, not the
  // button: a field inside a <button> hands its clicks to the button.
  function redescribePage(id) {
    const page = window.CockpitLayout.pages.find((p) => p.id === id);
    const btn = nav.querySelector(`button[data-mode="${id}"]`);
    const desc = btn && btn.querySelector(":scope > .edit-desc-page");
    if (!page || !desc || desc.hidden) return;
    desc.hidden = true;
    inlineEdit([{ label: "What this page is for", value: window.CockpitLayout.pageDescription(page), max: DESCRIPTION }],
      (box) => {
        box.classList.add("edit-page-desc-field");
        box.style.left = `${btn.offsetLeft}px`;
        nav.append(box);
      }, (words) => {
        desc.hidden = false;
        if (!words) return;
        page.description = words[0];
        btn.title = words[0];
        descText(desc, words[0]);
        persistNow();
      });
  }

  // Fitting hands the refit back to showPage(), the same call every mode
  // switch already makes, rather than duplicating fitPage()'s math here.

  function makeFit() {
    if (!currentPage) return;
    // A long page's panels sit wherever its length allowed, which on the
    // Board is dozens of rows down. Fitting it to the window means fitting to
    // what is on it — a flat 12 would leave every panel below row 12 hanging
    // below the window, which is the opposite of fitting it.
    currentPage.rows = currentPage.items.reduce((n, it) => Math.max(n, it.y + it.h), 1);
    // Rows alone land only the deepest column flush; a shorter column left a
    // strip of empty window under it. Every panel with nothing beneath it in
    // its own columns grows down to the floor.
    const items = currentPage.items;
    for (const it of items) {
      const below = items.some((o) => o !== it && o.y >= it.y + it.h && o.x < it.x + it.w && it.x < o.x + o.w);
      if (!below) it.h = currentPage.rows - it.y;
    }
    window.CockpitLayout.showPage(currentPage.id);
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
      const done = () => { clearTimeout(timer); document.removeEventListener("pronis:layout-answer", onSaved); resolve(); };
      const timer = setTimeout(done, 2000);
      function onSaved(e) { if (e.detail.name === "layout.saved") done(); }
      document.addEventListener("pronis:layout-answer", onSaved);
      if (!window.CockpitLayout.save(def)) done();
    });
    location.reload();
  }

  const fitBtn = mkEl("button", {
    id: "edit-fit", className: "head-btn edit-only", title: "Fit this page to the window",
    text: "⤡", onclick: makeFit,
  });
  // In the row, before the window menu that holds the pencil: the row is anchored
  // right, so a button added past the menu would slide it out from under the pointer.
  const winMenu = document.getElementById("head-win-wrap");
  winMenu.before(fitBtn);

  const restoreBtn = mkEl("button", {
    id: "edit-restore", className: "head-btn edit-only",
    title: "Restore the shipped layout (click twice)",
    text: "↺", onclick: () => armed(restoreBtn, restoreDefaults),
  });
  winMenu.before(restoreBtn);

  // The way out, next to the menu that holds it: the menu's pencil stays, this one saves
  // opening the menu each time. Same button, same click.
  const pencil = document.getElementById("head-edit");
  const leaveBtn = pencil.cloneNode(true);
  Object.assign(leaveBtn, { id: "edit-leave", title: "Leave edit mode", onclick: () => pencil.click() });
  leaveBtn.setAttribute("aria-label", "Leave edit mode");
  leaveBtn.classList.add("edit-only");
  winMenu.before(leaveBtn);
})();
