// The mode shell: one page per mode, GridStack-laid-out by layout.js. A panel
// outside the current page is hidden, never removed, so the socket keeps
// filling it and switching back costs nothing. Which page carries which
// panel is read off layout.js's fetched document — the page's only copy of
// that table now (selftest.py derives its expectation from the same object)
// — so everything here waits on the "pronis:layout" event that says it arrived.
(() => {
  const KEY = "pronis.mode";
  const $ = (id) => document.getElementById(id);
  const nav = $("modes");
  const paletteOpenBtn = $("palette-open");

  // One shape for every small control this file builds by hand — the mode
  // strip's buttons, a palette row's kind tag — so each is this with
  // different text and class, not its own little createElement call.
  function mkEl(tag, { text, className } = {}) {
    const el = document.createElement(tag);
    if (tag === "button") el.type = "button";
    if (text != null) el.textContent = text;
    if (className) el.className = className;
    return el;
  }

  document.addEventListener("pronis:layout", boot, { once: true });

  function boot() {
    const pages = window.CockpitLayout.pages;
    // The strip's buttons, in the layout document's own order — this file
    // carries no list of mode names any more, only how to turn one into UI.
    const stripButton = (p, i) => {
      const b = mkEl("button");
      b.dataset.mode = p.id;
      b.append(mkEl("kbd", { text: String(i + 1) }), p.title);
      b.title = window.CockpitLayout.pageDescription(p);
      // Before edit.js's "+" when it is on the strip, so a page added later still sits among the pages.
      nav.insertBefore(b, nav.querySelector(".edit-page-add") || paletteOpenBtn);
      return b;
    };
    const buttons = pages.map(stripButton);

    function apply(mode) {
      if (!pages.some((p) => p.id === mode)) mode = pages[0].id;
      document.body.dataset.mode = mode;
      window.CockpitLayout.showPage(mode);
      // Read live: edit.js adds and removes tabs after this boot.
      for (const b of nav.querySelectorAll("button[data-mode]")) b.classList.toggle("active", b.dataset.mode === mode);
      window.pronisStore.set(KEY, mode); // blocked storage: a session-only choice
    }
    window.CockpitLayout.switchTo = apply; // edit.js's way in, for the pages it adds and removes

    /** A new last page and its button on the strip, not shown; edit.js's "+" and the Marketplace's placement both add one. */
    window.CockpitLayout.addPage = (title = "Untitled") => {
      // Lowercase-alphanumeric by construction (Date.now/Math.random in base
      // 36), so it already satisfies layout.py's ID pattern with no escaping.
      const id = `page-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
      const page = { id, title: title.slice(0, 64), rows: 12, cellHeight: 38, items: [] };
      pages.push(page);
      stripButton(page, pages.length - 1).addEventListener("click", () => apply(id));
      return page;
    };

    // Jump to a surface: stay if the current page carries it, else the first
    // page that does, then flash it so the eye lands.
    function jump(surface) {
      const el = document.querySelector(`[data-surface="${surface}"]`);
      if (!el) return;
      const shownIn = pages.filter((p) => p.items.some((it) => it.surface === surface)).map((p) => p.id);
      // On no page at all it comes up on top of this one (overlay.js): Research, Prospects.
      if (!shownIn.length) { window.pronisPanels?.open(surface); return; }
      if (!shownIn.includes(document.body.dataset.mode)) apply(shownIn[0]);
      el.scrollIntoView({ block: "nearest" });
      el.classList.remove("jump");
      void el.offsetWidth; // restart the animation when jumped twice in a row
      el.classList.add("jump");
    }
    // Another module's way in (the Morning page's "Waiting on you" rows).
    document.addEventListener("pronis:jump", (e) => { if (e.detail?.surface) jump(e.detail.surface); });

    // -- the ⌘K palette ----------------------------------------------------
    const palette = $("palette");
    const input = $("palette-input");
    const list = $("palette-list");
    const items = [
      // Every surface the layout places, band headings included — a band is
      // as much a jump target as a panel is, and this list has no reason to
      // know the difference.
      ...[...document.querySelectorAll("[data-surface]")].map((el) => ({
        kind: "surface", key: el.dataset.surface, el,
      })),
    ];
    let cursor = 0;

    // A text box's heading is written by the layout document and rewritten
    // from edit mode, so a surface's label is read at the moment the list is
    // drawn rather than frozen when this array was built — which is before
    // the first page has been rendered at all.
    function label(it) {
      if (!it.el) return it.label;
      const h2 = it.el.matches("h2") ? it.el : it.el.querySelector("h2");
      // edit.js's decorateItems() appends its own "x"/pencil buttons into
      // every h2, so firstChild can land on one of those; the label is the
      // first actual text node, never an injected control.
      const textNode = h2 && [...(h2.querySelector(":scope > .h2-title") || h2).childNodes].find((n) => n.nodeType === Node.TEXT_NODE);
      const text = textNode ? textNode.textContent.trim() : "";
      return text || it.key;
    }

    // The tours (tour.js), read when the list is drawn: that module may load after this boot.
    // The pages too: edit.js adds, renames and removes them.
    const all = () => [...pages.map((p) => ({ kind: "mode", key: p.id, label: p.title })), ...items, ...(window.pronisTours?.list() || []).map((t) => ({
      kind: "tour", key: t.key, label: t.key === "welcome" ? "Take the tour" : `Tour: ${t.title}`,
    }))];

    function render() {
      const q = input.value.trim().toLowerCase();
      const hits = all().filter((it) => !q || label(it).toLowerCase().includes(q) || it.key.includes(q));
      cursor = Math.min(cursor, Math.max(0, hits.length - 1));
      list.replaceChildren(...hits.map((it, i) => {
        const li = mkEl("li", { className: i === cursor ? "active" : "" });
        li.dataset.kind = it.kind;
        li.dataset.key = it.key;
        li.append(mkEl("i", { text: it.kind }), label(it));
        li.addEventListener("mousedown", (e) => { e.preventDefault(); pick(it); });
        return li;
      }));
      return hits;
    }

    function pick(it) {
      // Chrome can leave the focus in the closed dialog's field, where the
      // next digit key would be typed rather than pick a page.
      input.blur();
      palette.close();
      if (it.kind === "mode") apply(it.key);
      else if (it.kind === "tour") window.pronisTours?.start(it.key);
      else jump(it.key);
    }

    function open() {
      if (palette.open) return;
      input.value = "";
      cursor = 0;
      render();
      palette.showModal();
      input.focus();
    }

    input.addEventListener("input", () => { cursor = 0; render(); });
    input.addEventListener("keydown", (e) => {
      const hits = [...list.children];
      if (e.key === "ArrowDown") { cursor = Math.min(cursor + 1, hits.length - 1); render(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { cursor = Math.max(cursor - 1, 0); render(); e.preventDefault(); }
      else if (e.key === "Enter") {
        const li = hits[cursor];
        if (li) pick(all().find((it) => it.kind === li.dataset.kind && it.key === li.dataset.key));
        e.preventDefault();
      }
    });
    palette.addEventListener("click", (e) => { if (e.target === palette) palette.close(); });
    paletteOpenBtn.addEventListener("click", open);
    for (const b of buttons) b.addEventListener("click", () => apply(b.dataset.mode));

    document.addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); open(); return; }
      if (e.metaKey || e.altKey || palette.open) return;
      // Ctrl+digit reaches a page from inside a text field too; inside a
      // terminal that chord is terminal.js's tab key.
      const t = e.target;
      if (e.ctrlKey ? e.shiftKey || document.getElementById("terminal-screen")?.contains(t)
        : t instanceof HTMLElement && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
      // The physical key, not e.key: on AZERTY the digit row types "&é\"'(" unshifted.
      const i = /^Digit[1-9]$/.test(e.code) ? Number(e.code[5]) - 1 : -1;
      if (i >= 0 && pages[i]) { apply(pages[i].id); e.preventDefault(); }
    });

    const stored = window.pronisStore.get(KEY);
    // A launcher outside the page (avatar window, a morning shortcut) opens a
    // mode via the URL; it wins over the stored choice for this one load, then
    // is remembered like a click. An unknown name falls to the stored/default path.
    const wanted = new URLSearchParams(location.search).get("mode");
    // The first open of the day, before noon, lands on Morning; morning.js
    // stamps `pronis.dawn` when its wake sequence runs, so this happens once.
    const dawned = window.pronisStore.get("pronis.dawn") === new Date().toDateString();
    const hour = new Date().getHours();
    const dawn = !dawned && hour >= 4 && hour < 12 && pages.some((p) => p.id === "morning");
    apply(pages.some((p) => p.id === wanted) ? wanted : dawn ? "morning" : (stored || pages[0].id));
  }
})();
