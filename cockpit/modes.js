// The mode shell: one page per mode, GridStack-laid-out by layout.js. A panel
// outside the current page is hidden, never removed, so the socket keeps
// filling it and switching back costs nothing. Which page carries which
// panel is read off layout.js's fetched document — the page's only copy of
// that table now (selftest.py derives its expectation from the same object)
// — so everything here waits on the "hai:layout" event that says it arrived.
(() => {
  const KEY = "hai.mode";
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

  document.addEventListener("hai:layout", boot, { once: true });

  function boot() {
    const pages = window.HaiLayout.pages;
    // The strip's buttons, in the layout document's own order — this file
    // carries no list of mode names any more, only how to turn one into UI.
    const buttons = pages.map((p, i) => {
      const b = mkEl("button");
      b.dataset.mode = p.id;
      b.append(mkEl("kbd", { text: String(i + 1) }), p.title);
      b.title = window.HaiLayout.pageDescription(p);
      nav.insertBefore(b, paletteOpenBtn);
      return b;
    });

    function apply(mode) {
      if (!pages.some((p) => p.id === mode)) mode = pages[0].id;
      document.body.dataset.mode = mode;
      window.HaiLayout.showPage(mode);
      for (const b of buttons) b.classList.toggle("active", b.dataset.mode === mode);
      try { localStorage.setItem(KEY, mode); } catch { /* private mode: a session-only choice */ }
    }

    // Jump to a surface: stay if the current page carries it, else the first
    // page that does, then flash it so the eye lands.
    function jump(surface) {
      const el = document.querySelector(`[data-surface="${surface}"]`);
      if (!el) return;
      const shownIn = pages.filter((p) => p.items.some((it) => it.surface === surface)).map((p) => p.id);
      // On no page at all it comes up on top of this one (overlay.js): Research, Prospects.
      if (!shownIn.length) { window.haiPanels?.open(surface); return; }
      if (!shownIn.includes(document.body.dataset.mode)) apply(shownIn[0]);
      el.scrollIntoView({ block: "nearest" });
      el.classList.remove("jump");
      void el.offsetWidth; // restart the animation when jumped twice in a row
      el.classList.add("jump");
    }
    // Another module's way in (the Morning page's "Waiting on you" rows).
    document.addEventListener("hai:jump", (e) => { if (e.detail?.surface) jump(e.detail.surface); });

    // -- the ⌘K palette ----------------------------------------------------
    const palette = $("palette");
    const input = $("palette-input");
    const list = $("palette-list");
    const items = [
      ...buttons.map((b) => ({ kind: "mode", key: b.dataset.mode, label: b.textContent.replace(/^\d/, "").trim() })),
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
    const all = () => [...items, ...(window.haiTours?.list() || []).map((t) => ({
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
      else if (it.kind === "tour") window.haiTours?.start(it.key);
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

    let stored = null;
    try { stored = localStorage.getItem(KEY); } catch { /* same */ }
    // A launcher outside the page (avatar window, a morning shortcut) opens a
    // mode via the URL; it wins over the stored choice for this one load, then
    // is remembered like a click. An unknown name falls to the stored/default path.
    const wanted = new URLSearchParams(location.search).get("mode");
    // The first open of the day, before noon, lands on Morning; morning.js
    // stamps `hai.dawn` when its wake sequence runs, so this happens once.
    let dawned = true;
    try { dawned = localStorage.getItem("hai.dawn") === new Date().toDateString(); } catch { /* same */ }
    const hour = new Date().getHours();
    const dawn = !dawned && hour >= 4 && hour < 12 && pages.some((p) => p.id === "morning");
    apply(pages.some((p) => p.id === wanted) ? wanted : dawn ? "morning" : (stored || pages[0].id));
  }
})();
