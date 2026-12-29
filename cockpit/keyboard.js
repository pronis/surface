/* Who owns Escape.

   `window.py` reads Escape as "shrink to the orb" and decides it on the
   toplevel, before the key is propagated to the page at all — so
   preventDefault() in this document is downstream of that decision and never
   reaches it. The window stands down only while the page has *claimed* the
   keyboard, which makes that claim the one thing able to keep an Escape here.

   Two things on this page need it: a terminal, where Escape leaves an editor's
   insert mode, and an open overlay, where Escape closes the overlay and nothing
   else. Each posting its own claim from its own events is what used to send
   Escape through both — opening the reader from a focused terminal fires the
   terminal's focusout and the dialog's open in whichever order the browser
   chooses, so a "free" could land after the "claim". There is one claim, so
   there is one place that computes it: everything else only says "something
   changed", and the page is read once the events have settled. */
(() => {
  const TERMINAL = "terminal-screen";
  let pending = false;

  const touring = () => {
    const card = document.getElementById("tour-card");
    return Boolean(card && (card.classList.contains("on") || (card.showPopover && card.matches(":popover-open"))));
  };

  /** Recompute who holds Escape, after the current run of events has settled. */
  const refresh = () => {
    if (pending) return;
    pending = true;
    // A focusout arrives before focus lands, so `activeElement` is only true to
    // the page one turn later; the same deferral folds an overlay opening and
    // the blur that belongs to the same gesture into one message.
    setTimeout(() => {
      pending = false;
      // Edit mode's inline fields (edit.js inlineEdit) and the brief's edit
      // box (morning.js) are the third: Escape there puts the old words back,
      // and in the terminal's "+" form (terminal.js addCustom) it cancels the form. A drawn
      // model menu (model-select.js) is the same: its Escape closes the list and nothing else.
      const held = Boolean(document.querySelector("dialog[open]"))
        || Boolean(document.getElementById(TERMINAL)?.contains(document.activeElement))
        || Boolean(document.activeElement?.closest(".edit-inline, .brief-edit, .term-add, .model-menu"))
        // A tour running (tour.js): Escape ends it. Its card is a popover, not a dialog, and an
        // engine without popovers would throw on the selector, so it is asked only where they exist.
        || touring();
      window.webkit?.messageHandlers?.pronis?.postMessage({ keyboard: held ? "claim" : "free" });
    }, 0);
  };

  // A <dialog> has no open event, and `close` does not bubble: the `open`
  // attribute is what both showModal() and close() move, so one observer over
  // the document sees every overlay on the page without any of them knowing
  // this file exists.
  new MutationObserver(refresh).observe(document.documentElement, {
    subtree: true, attributes: true, attributeFilter: ["open"],
  });

  window.pronisKeyboard = { refresh };

  // Under XWayland (Plasma) the compositor cannot see a focused field, so it never
  // opens its on-screen keyboard here; the window asks KWin for it instead
  // (`kde.show_keyboard`), which opens it only after a touch or a pen, as it would
  // for a native window. A tap on a field already focused asks again, as after
  // the keyboard was dismissed.
  const typed = (el) => el instanceof Element && Boolean(
    el.closest(".xterm") || el.isContentEditable || el.matches("textarea")
    || (el.matches("input") && !/^(button|checkbox|radio|range|submit|reset|color|file|image|hidden)$/.test(el.type)));
  const askKeyboard = (e) => {
    if (typed(e.target)) window.webkit?.messageHandlers?.pronis?.postMessage({ osk: true });
  };
  document.addEventListener("pointerup", askKeyboard, true);
  document.addEventListener("focusin", askKeyboard, true);

  // Whether the owner is in this window: what every clipboard path asks. `document.hasFocus()`
  // alone said no while he typed here (2026-12-29: his image pastes were refused), so on KDE the
  // window passes on KWin's own word (`pronisActive`, window.py), which replaces it. A key or a
  // press the page just got counts too: only the window he is in gets one. A script cannot fake
  // it (`isTrusted`), and leaving the window ends it at once.
  const INPUT_COUNTS_MS = 5000;
  let lastInput = -Infinity;
  for (const kind of ["keydown", "pointerdown", "pointerup"]) {
    window.addEventListener(kind, (e) => { if (e.isTrusted) lastInput = performance.now(); }, true);
  }
  window.addEventListener("blur", () => { lastInput = -Infinity; });
  let active = null; // null: no window has said, so a browser tab, or a desktop other than KDE
  window.pronisActive = (now) => {
    active = now;
    if (!now) lastInput = -Infinity;
    window.dispatchEvent(new Event("pronis:active"));
  };
  window.pronisInWindow = () => (active ?? document.hasFocus()) || performance.now() - lastInput < INPUT_COUNTS_MS;

  // localStorage throws when the profile blocks storage; the page must run
  // without it, so every classic script and app.js reads and writes through here
  // (this is the first script loaded, and the only one all of them can reach).
  const guard = (fn, fallback) => (...args) => { try { return fn(...args); } catch { return fallback; } };
  // Keys are `pronis.<x>`. A browser that saved `hai.<x>` before the rename keeps its state:
  // the first read moves the old value across and removes the old key. With both present
  // the new key wins and the old one is dropped. Writers write only the new key.
  const legacy = (k) => (k.startsWith("pronis.") ? `hai.${k.slice(7)}` : null);
  const read = (k) => {
    const old = legacy(k);
    let v = localStorage.getItem(k);
    if (old !== null) {
      const was = localStorage.getItem(old);
      if (was !== null) {
        if (v === null) { localStorage.setItem(k, was); v = was; }
        localStorage.removeItem(old);
      }
    }
    return v;
  };
  window.pronisStore = {
    get: guard(read, null),
    set: guard((k, v) => { localStorage.setItem(k, v); return true; }, false),
    remove: guard((k) => { localStorage.removeItem(k); const old = legacy(k); if (old !== null) localStorage.removeItem(old); }),
  };
})();
