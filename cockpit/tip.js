/* Hover help in the cockpit's own style.

   Every hover help on this page is a plain `title` attribute, and WebKitGTK
   draws those as GTK tooltips: the desktop theme's box, font and colours,
   nothing CSS can reach. Rather than rewrite each call site, this file takes
   the text over while the pointer is on the element: it parks `title` in
   `data-tip` (which is what stops the native tooltip from showing), draws the
   text in #tip, and puts `title` back when the pointer leaves, so anything
   that sets or reads `title` outside a hover sees it untouched. Every titled
   ancestor is parked too: WebKitGTK falls back to the nearest one, so a
   button in a panel heading would otherwise draw the heading's description as
   a native tooltip beside its own.

   #tip is a manual popover so it sits in the top layer, above an open
   <dialog> (the reader, the palette) that would otherwise cover it. */
(() => {
  const DELAY_MS = 450, GAP = 6, EDGE = 8;
  const tip = document.createElement("div");
  tip.id = "tip";
  tip.setAttribute("role", "tooltip");
  if (tip.showPopover) tip.popover = "manual";
  let host = null, parked = [], timer = 0;

  const place = () => {
    let r = host.getBoundingClientRect();
    // A `display: contents` host (a grid row's label) has no box of its own: place by what it draws.
    if (!r.width && !r.height) { const range = document.createRange(); range.selectNodeContents(host); r = range.getBoundingClientRect(); }
    const t = tip.getBoundingClientRect();
    const left = Math.min(Math.max(EDGE, r.left + r.width / 2 - t.width / 2),
                          innerWidth - t.width - EDGE);
    // Below the element, or above it when the bottom edge would cut it off.
    const top = r.bottom + GAP + t.height > innerHeight - EDGE ? r.top - GAP - t.height : r.bottom + GAP;
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(Math.max(EDGE, top))}px`;
  };

  const show = () => {
    if (!host?.isConnected) return release();
    // A header button whose menu opened on the hover shows the menu: the help would cover it.
    const menu = host.nextElementSibling;
    if (menu?.classList.contains("head-menu") && getComputedStyle(menu).display !== "none") return;
    tip.textContent = host.dataset.tip;
    if (!tip.isConnected) document.body.append(tip);
    if (tip.showPopover) { if (!tip.matches(":popover-open")) tip.showPopover(); }
    tip.classList.add("on");
    place();
  };

  const hide = () => {
    clearTimeout(timer);
    tip.classList.remove("on");
    if (tip.matches?.(":popover-open")) tip.hidePopover();
  };

  const release = () => {
    hide();
    // A `title` set while hovered (a live status line) wins over the parked one.
    for (const el of parked) {
      if (!el.getAttribute("title")) el.setAttribute("title", el.dataset.tip);
      delete el.dataset.tip;
    }
    host = null;
    parked = [];
  };

  const take = (target, delay) => {
    const el = target.closest?.("[title]:not([title='']), [data-tip]");
    if (el === host) return;
    release();
    if (!el || !el.getAttribute("title")) return;
    host = el;
    for (let a = el; a; a = a.parentElement?.closest("[title]:not([title=''])")) {
      a.dataset.tip = a.getAttribute("title");
      a.removeAttribute("title");
      parked.push(a);
    }
    timer = setTimeout(show, delay);
  };
  document.addEventListener("pointerover", (e) => take(e.target, DELAY_MS));
  document.addEventListener("pointerout", (e) => {
    if (host && !host.contains(e.relatedTarget)) release();
  });
  // Tab reaches the same help: shown at once, as the keyboard has no hover to wait out.
  // Only a keyboard focus (:focus-visible); a click's focus is the pointer's, already handled.
  // Only a focus the keyboard moved: a script's focus() (a view putting the cursor on its first control) matches
  // :focus-visible after a key too, and would pop the help up with nobody asking.
  let keyMoved = false;
  document.addEventListener("keydown", (e) => {
    if (!/^(Tab|Arrow|Home|End)/.test(e.key)) return;
    keyMoved = true;
    setTimeout(() => { keyMoved = false; });
  }, true);
  document.addEventListener("focusin", (e) => { if (keyMoved && e.target.matches?.(":focus-visible")) take(e.target, 0); });
  document.addEventListener("focusout", (e) => {
    if (host?.contains(e.target) && !host.contains(e.relatedTarget)) release();
  });
  // A tap has no hover to wait out: a lexicon word (lexicon.js) shows its definition on the click.
  // A second tap on the word whose help is showing closes it; pointerdown's own hide would
  // otherwise leave the click nothing to tell the two taps apart.
  let tapped = false;
  document.addEventListener("pointerdown", (e) => {
    const word = e.target.closest?.(".term");
    tapped = e.pointerType === "touch" && !!word && host === word && tip.classList.contains("on");
  }, true);
  document.addEventListener("click", (e) => {
    const word = e.target.closest?.(".term");
    if (!word) return;
    if (tapped) { tapped = false; release(); return; }
    take(word, 0);
    if (host === word) { clearTimeout(timer); show(); }
  });
  // Acting on the element or moving the page dismisses the help, as a native one does.
  for (const type of ["pointerdown", "keydown", "wheel"]) document.addEventListener(type, hide, true);
  addEventListener("blur", release);
})();
