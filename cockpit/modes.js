// The mode shell: four CSS-grid layouts of the same sections. A section outside
// the current mode is hidden, never removed, so the socket keeps filling it and
// switching back costs nothing. Which sections a mode shows is read off each
// section's data-modes — the page's only copy of that table (selftest.py
// derives its expectation from the same attribute).
(() => {
  const KEY = "hai.mode";
  const DEFAULT = "cockpit";
  const $ = (id) => document.getElementById(id);
  const buttons = [...document.querySelectorAll("#modes button[data-mode]")];
  const modes = buttons.map((b) => b.dataset.mode);
  const sections = [...document.querySelectorAll("[data-modes]")];

  function apply(mode) {
    if (!modes.includes(mode)) mode = DEFAULT;
    document.body.dataset.mode = mode;
    for (const s of sections) s.hidden = !s.dataset.modes.split(" ").includes(mode);
    for (const b of buttons) b.classList.toggle("active", b.dataset.mode === mode);
    try { localStorage.setItem(KEY, mode); } catch { /* private mode: a session-only choice */ }
  }

  // Jump to a surface: stay if the current mode shows it, else the first mode
  // that does, then flash it so the eye lands.
  function jump(surface) {
    const s = document.querySelector(`[data-surface="${surface}"]`);
    if (!s) return;
    const shown = s.dataset.modes.split(" ");
    if (!shown.includes(document.body.dataset.mode)) apply(shown[0]);
    s.scrollIntoView({ block: "nearest" });
    s.classList.remove("jump");
    void s.offsetWidth; // restart the animation when jumped twice in a row
    s.classList.add("jump");
  }

  // -- the ⌘K palette ------------------------------------------------------
  const palette = $("palette");
  const input = $("palette-input");
  const list = $("palette-list");
  const items = [
    ...buttons.map((b) => ({ kind: "mode", key: b.dataset.mode, label: b.textContent.replace(/^\d/, "").trim() })),
    ...sections.filter((s) => s.dataset.surface).map((s) => ({
      kind: "surface", key: s.dataset.surface, label: s.querySelector("h2").firstChild.textContent.trim(),
    })),
  ];
  let cursor = 0;

  function render() {
    const q = input.value.trim().toLowerCase();
    const hits = items.filter((it) => !q || it.label.toLowerCase().includes(q) || it.key.includes(q));
    cursor = Math.min(cursor, Math.max(0, hits.length - 1));
    list.replaceChildren(...hits.map((it, i) => {
      const li = document.createElement("li");
      li.dataset.kind = it.kind;
      li.dataset.key = it.key;
      li.className = i === cursor ? "active" : "";
      const tag = document.createElement("i");
      tag.textContent = it.kind;
      li.append(tag, it.label);
      li.addEventListener("mousedown", (e) => { e.preventDefault(); pick(it); });
      return li;
    }));
    return hits;
  }

  function pick(it) {
    palette.close();
    if (it.kind === "mode") apply(it.key); else jump(it.key);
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
      if (li) pick(items.find((it) => it.kind === li.dataset.kind && it.key === li.dataset.key));
      e.preventDefault();
    }
  });
  palette.addEventListener("click", (e) => { if (e.target === palette) palette.close(); });
  $("palette-open").addEventListener("click", open);
  for (const b of buttons) b.addEventListener("click", () => apply(b.dataset.mode));

  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); open(); return; }
    if (e.metaKey || e.ctrlKey || e.altKey || palette.open) return;
    const t = e.target;
    if (t instanceof HTMLElement && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
    const i = "1234".indexOf(e.key);
    if (i >= 0 && modes[i]) { apply(modes[i]); e.preventDefault(); }
  });

  let stored = null;
  try { stored = localStorage.getItem(KEY); } catch { /* same */ }
  // A launcher outside the page (avatar window, a morning shortcut) opens a
  // mode via the URL; it wins over the stored choice for this one load, then
  // is remembered like a click. An unknown name falls to the stored/default path.
  const wanted = new URLSearchParams(location.search).get("mode");
  apply(modes.includes(wanted) ? wanted : (stored || DEFAULT));
})();
