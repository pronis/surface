// The coding mode's terminal: real PTYs on the gateway's `/terminal` path,
// backed by tmux sessions that outlive the socket (contract v2).
//
// A terminal is now a tmux session the gateway keeps running after the socket
// that started it closes. Several can be live at once, so the page is a tab
// switcher over them: one WebSocket and one xterm.js instance per open tab,
// each filling its hidden xterm in the background while another tab is
// shown. A control socket, opened once on load and never touched by a
// launch or an attach, carries the boilerplate every socket gets on connect
// — launchers, the directory row, and the live session list — so the tab row
// stays current even before any tab is opened.
//
// What may be launched is not decided here. The socket sends a key; the
// gateway looks it up in terminals.toml/user_terminals.toml and refuses
// anything else, and the buttons on this panel are built from the list those
// files announce on connect. The "+" types a command, once — it goes to the
// gateway as add_custom, which freezes it into user_terminals.toml and hands
// back a key; nothing here ever sends a command line on a `launch`.
(() => {
  const qs = new URLSearchParams(location.search);
  const GATEWAY = (qs.get("gw") || "ws://127.0.0.1:18700").replace(/\/$/, "") + "/terminal";
  //: The terminal a clicked notification came from: the window loads this page
  //: with `?terminal=<session>` (window.py's `open_terminal`).
  const wantedTab = qs.get("terminal");
  //: Below this the box is mid-layout, not a terminal anyone types in (see
  //: `tab.refit`). ponytail: a panel dragged this small keeps its last size.
  const MIN_COLS = 20;
  const MIN_ROWS = 5;
  // How long a write may go unparsed before the tab counts as frozen (`write`).
  // Generous: a false alarm costs only a re-attach and its replay.
  const STALL_MS = 5000;

  const screenHost = document.getElementById("terminal-screen");
  const bar = document.getElementById("terminal-launchers");
  const dirbar = document.getElementById("terminal-dirs");
  const here = document.getElementById("terminal-here");
  const status = document.getElementById("terminal-status");
  const tabbar = document.getElementById("terminal-tabs");
  const stopBtn = document.getElementById("terminal-stop");
  const saveBtn = document.getElementById("terminal-save");
  if (!screenHost || !bar || !dirbar || !here || !status || !tabbar || !stopBtn || !saveBtn) return;
  // The three rows scroll sideways rather than wrap (style.css), and a mouse
  // wheel only scrolls down: over a row, it scrolls the row sideways instead.
  for (const row of [bar, dirbar, tabbar]) {
    row.addEventListener("wheel", (e) => {
      if (row.scrollWidth <= row.clientWidth || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
      row.scrollLeft += e.deltaY;
      e.preventDefault();
    }, { passive: false });
  }

  // Up close: the panel floats over the page as a window its heading drags and
  // its corner resizes, and goes back on the same button. It opens fitted to the
  // page every time: a box remembered in pixels came back odd on another window size.
  const maxBtn = document.getElementById("terminal-max");
  const panel = screenHost.closest(".terminal-panel");
  const MIN_W = 360, MIN_H = 200;
  let box = null;
  const placeFloat = (b) => {
    const vw = innerWidth, vh = innerHeight;
    const w = Math.min(Math.max(b.w, MIN_W), vw), h = Math.min(Math.max(b.h, MIN_H), vh);
    box = { w, h, x: Math.min(Math.max(b.x, 0), vw - w), y: Math.min(Math.max(b.y, 0), vh - h) };
    for (const k of ["x", "y", "w", "h"]) panel.style.setProperty(`--float-${k}`, `${Math.round(box[k])}px`);
  };
  // A margin, not a fraction: on the coding page the panel is most of the page already.
  const fittedFloat = () => ({ x: 24, y: 24, w: innerWidth - 48, h: innerHeight - 48 });
  // One drag shape for both: the heading moves the box, the grip grows it.
  const dragging = (el, apply) => el?.addEventListener("pointerdown", (e) => {
    if (!panel.classList.contains("max") || e.button !== 0 || e.target.closest("button, input")) return;
    e.preventDefault();
    const start = { ...box }, sx = e.clientX, sy = e.clientY;
    el.setPointerCapture(e.pointerId);
    const move = (m) => placeFloat(apply(start, m.clientX - sx, m.clientY - sy));
    const end = () => {
      for (const [k, f] of [["pointermove", move], ["pointerup", end], ["pointercancel", end]]) el.removeEventListener(k, f);
      activeTab?.term?.focus();
    };
    el.addEventListener("pointermove", move);
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", end);
  });
  if (maxBtn && panel) {
    maxBtn.onclick = () => {
      const on = panel.classList.toggle("max");
      if (on) placeFloat(fittedFloat());
      maxBtn.setAttribute("aria-pressed", String(on));
      activeTab?.term?.focus();
    };
    dragging(panel.querySelector(":scope > h2"), (s, dx, dy) => ({ ...s, x: s.x + dx, y: s.y + dy }));
    dragging(panel.querySelector(".term-grip"), (s, dx, dy) => ({ ...s, w: s.w + dx, h: s.h + dy }));
    addEventListener("resize", () => { if (panel.classList.contains("max")) placeFloat(box); });
  }

  // Folded, the launcher and folder rows give their height to the screen (xterm
  // refits from its ResizeObserver), and the fold moves from the head of the
  // launcher row to the head of the tab row, the top row still shown. Kept per
  // window, like the last tab.
  const FOLD = "pronis.terminal.folded";
  const foldBtn = document.getElementById("terminal-fold");
  const launchRow = foldBtn?.parentElement;
  const tabRow = tabbar.parentElement;
  const fold = (on) => {
    panel.classList.toggle("folded", on);
    (on ? tabRow : launchRow).prepend(foldBtn);
    foldBtn.setAttribute("aria-expanded", String(!on));
    foldBtn.title = `${on ? "Show" : "Hide"} the launchers and folders above the terminal`;
    foldBtn.setAttribute("aria-label", `${on ? "Show" : "Hide"} launchers and folders`);
  };
  if (foldBtn && panel && launchRow) {
    fold(window.pronisStore.get(FOLD) === "1");
    foldBtn.onclick = () => {
      const on = !panel.classList.contains("folded");
      fold(on);
      if (on) window.pronisStore.set(FOLD, "1");
      else window.pronisStore.remove(FOLD);
      activeTab?.term?.focus();
    };
  }

  // Types "resume" into every agent tab that is done or never reported (grey) with
  // nothing running; the gateway re-reads the states and skips a tab whose Claude
  // input box is not up and empty, a plain shell included.
  const resumeBtn = document.getElementById("terminal-resume");
  const idleTabs = () => openTabs.filter((t) => t.name && (t.state === "done" || !t.state) && !t.shells);
  const paintResume = () => {
    if (!resumeBtn) return;
    const n = idleTabs().length;
    resumeBtn.disabled = !n;
    resumeBtn.querySelector(".term-side-n").textContent = n || "";
    resumeBtn.setAttribute("aria-label", n ? `Resume ${n} idle agent${n > 1 ? "s" : ""}` : "No idle agent to resume");
    resumeBtn.title = n ? `Send "resume" to the ${n} agent tab${n > 1 ? "s" : ""} done and idle`
      : "No agent tab is done and idle; this sends \"resume\" to every one that is";
  };
  if (resumeBtn) resumeBtn.onclick = () => sendCtl({ resume_idle: true });

  // Every open tab, whether attached (has a socket and a live xterm) or only
  // listed (built from a `sessions` frame, not yet clicked). A tab keeps its
  // name null from the moment it is launched until `started` names it, so a
  // `sessions` push during that window neither matches nor duplicates it.
  const openTabs = [];
  let activeTab = null;
  //: Where `activate` records the terminal on screen, so the next load of this
  //: page can go back to it. Per browser profile, which is per window here.
  const LAST_TAB = "pronis.terminal.tab";
  // Session name -> the `since` stamp of the finish last seen on screen.
  const SEEN = "pronis.terminal.seen";
  // The launcher an ask opens, and the keys the gateway offers for it (`prefill`).
  const ASK_AGENT = "pronis.askAgent";
  let askKeys = [];
  window.askAgent = () => {
    const key = window.pronisStore.get(ASK_AGENT);
    return askKeys.includes(key) ? key : askKeys.includes("claude") ? "claude" : askKeys[0] || "claude";
  };
  const seenMap = () => { try { return JSON.parse(window.pronisStore.get(SEEN)) || {}; } catch { return {}; } };
  // Once per load: a restore must never pull a tab out from under someone who
  // has already picked one, and `reconcileTabs` runs on every broadcast.
  let restored = false;
  // Conversation id -> tab name, from the panes' own reports: Past sessions
  // reads it to swap an open session's play for a jump to its tab.
  let conversations = new Map();
  let controlSocket = null;
  // Where the next launch starts. Held here, not per-socket, because every
  // launch opens its own fresh socket and has nothing else to tell it.
  let cwd = null;

  // Same source app.js reads, and in the same order: this script runs first, so
  // on a `?token=` load localStorage has not been written yet and the query
  // parameter is the only copy — app.js strips it from the URL a moment later.
  const token = () => window.pronisToken || qs.get("token") || window.pronisStore.get("pronis.token") || "";

  // The chip stays short; `tip`, when given, is the longer hover help.
  const say = (msg, bad, tip) => {
    status.textContent = msg;
    status.title = tip || msg;
    status.classList.toggle("err", Boolean(bad));
  };
  // Each tab keeps its own line, so the chip always speaks for the tab on screen,
  // and a one-off result (opened, resumed, a refusal) shows a moment, then gives way.
  const FLASH_MS = 4000;
  let flashTimer = 0;
  const restore = () => {
    clearTimeout(flashTimer);
    if (!activeTab) say("pick a launcher");
    else say(...(activeTab.line || ["connecting"]));
  };
  const sayTab = (tab, msg, bad, tip) => {
    tab.line = [msg, bad, tip];
    if (tab === activeTab) restore();
  };
  const flash = (msg, bad) => {
    say(msg, bad);
    clearTimeout(flashTimer);
    flashTimer = setTimeout(restore, FLASH_MS);
  };

  const tabTip = (name, title) =>
    `${name} runs ${title}. What you type goes to it; the tab row or Ctrl+1–9 switches tabs, ` +
    "save keeps it under Past sessions and stop ends it. The arrow beside this chip hides the launchers and folders.";

  const sendCtl = (msg) => {
    if (controlSocket?.readyState === WebSocket.OPEN) controlSocket.send(JSON.stringify(msg));
  };
  const sendOn = (tab, msg) => {
    if (tab.socket?.readyState === WebSocket.OPEN) tab.socket.send(JSON.stringify(msg));
  };

  // Escape inside a shell belongs to the shell — leaving an editor's insert
  // mode, cancelling a half-typed prompt — so the window is told to stand down
  // for as long as a terminal holds focus. Focus, not the keystroke, is what is
  // reported: it settles long before a key arrives, where a message sent
  // per-keystroke would race the key it is about. Who ends up holding Escape is
  // keyboard.js's to decide — an open overlay wants it too, and the two must
  // not answer the window separately (see the comment there).
  const claimed = () => window.pronisKeyboard?.refresh();
  screenHost.addEventListener("focusin", claimed);
  screenHost.addEventListener("focusout", claimed);

  // xterm paints text from its own palette, not the page's, and that palette's
  // default foreground is white: typed text vanished on a light ground.
  // The background stays transparent but carries the ground's colour, because
  // the contrast floor measures against it — that floor is what keeps a
  // program's own hard-coded colours (Claude Code's dark theme) legible there.
  const termTheme = () => {
    const css = getComputedStyle(document.documentElement);
    const ink = css.getPropertyValue("--ink").trim();
    const bg = css.getPropertyValue("--bg").trim();
    return {
      background: `${bg}00`, foreground: ink, cursor: ink, cursorAccent: bg,
      selectionBackground: `${ink}40`,
    };
  };
  // The theme toggle lives in app.js; the attribute it flips is the one signal
  // both scripts already share.
  new MutationObserver(() => {
    for (const tab of openTabs) if (tab.term) tab.term.options.theme = termTheme();
  }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "data-mode"] });

  // Builds one tab's xterm, once. Its host starts hidden — appended before
  // any fit() — so the very first size measurement happens in activate(),
  // once the tab is actually shown; fitting a hidden box only ever measures 0.
  // The clipboard write every copy path ends in. An OSC 52 lands a moment
  // after the mouse-up that caused it, still inside that gesture, which is
  // what the async API needs (window/termcheck.py proves it in WebKitGTK);
  // execCommand is only for a browser without the async API. The window's focus
  // is read here, at every write: a program in a background tab does not get
  // the clipboard, and the refusal is said once on the status chip and logged
  // by the gateway, never kept to be replayed when the window is next focused.
  // At most one chip and one log line per tab every REFUSAL_EVERY_MS, with the count since:
  // a program that loops on OSC 52 must not flood the status chip or the gateway's log.
  const REFUSAL_EVERY_MS = 10000;
  let lastRefusal = -Infinity;
  let refusals = 0;
  // The one exception: a mouse release in a tab is the owner's copy, and the program's OSC 52 may
  // come after he left for the window to paste in (2026-12-31: refused, so a copy got lost).
  // That release lets one text through, which the gateway writes: the browser lets no page
  // write out of focus. Only in the cockpit's own window, whose gateway is on his desktop.
  const RELEASE_COUNTS_MS = 5000;
  const ownWindow = () => Boolean(window.webkit?.messageHandlers?.pronis);
  function releasedFor(tab, text) {
    const release = tab?.release;
    if (!release || performance.now() - release.at > RELEASE_COUNTS_MS) return false;
    release.text ??= text; // Claude Code sends the same copy twice, through tmux and by itself
    return release.text === text;
  }
  function copyText(text, via = "a copy", tab = null) {
    if (!text) return;
    const his = releasedFor(tab, text);
    if (!window.pronisInWindow()) {
      if (his && ownWindow()) { sendCtl({ copy: text }); return; }
      refusals += 1;
      if (performance.now() - lastRefusal < REFUSAL_EVERY_MS) return;
      const times = refusals > 1 ? ` (${refusals} times)` : "";
      lastRefusal = performance.now();
      refusals = 0;
      flash(`${via} refused${times}: the cockpit window is not in focus`, true);
      sendCtl({ refused: `${via}${times}` });
      return;
    }
    const fallback = () => {
      const area = document.createElement("textarea");
      area.value = text;
      area.style.cssText = "position:fixed;opacity:0;pointer-events:none";
      const had = document.activeElement;
      document.body.append(area);
      area.select();
      let copied = false;
      try { copied = document.execCommand("copy"); } finally { area.remove(); had?.focus?.(); }
      if (copied) return;
      if (ownWindow()) sendCtl({ copy: text });
      else flash(`${via} did not reach the clipboard`, true);
    };
    if (navigator.clipboard?.writeText) navigator.clipboard.writeText(text).catch(fallback);
    else fallback();
  }

  // An on-screen keyboard (Plasma's on the TV, a phone's) types no keys: it
  // rewrites the word in xterm's hidden textarea, reopening it as a
  // composition, selecting and replacing it, deleting around the caret.
  // xterm's own handling assumes text only ever lands at the box's end, so
  // "still" reached the pane as "sttitiltilltill till" (2026-11-27). Here the
  // box is the record instead: whatever it holds outside a composition is
  // compared with what was already sent, and only the change goes down, one
  // DEL per character the keyboard took back. A real key still goes to xterm,
  // and what it leaves in the box (Chrome puts its character there) counts as
  // sent, so it never reaches the pane twice. Capture
  // phase on the host, an ancestor, so this runs before xterm's listeners on
  // the textarea and stopPropagation keeps them from sending the same text.
  function softKeys(term, host) {
    const box = term.textarea;
    const view = host.querySelector(".composition-view");
    let sent = "";
    let composing = false;
    const unsent = () => {
      const now = box.value;
      let same = 0;
      while (same < now.length && same < sent.length && now[same] === sent[same]) same++;
      return { now, same };
    };
    // A keyboard reads the text before the caret to know the word it is
    // replacing; WebKit and Chrome can leave the caret at the box's start
    // after an insert, so it goes back to the end after every change.
    const toEnd = () => box.setSelectionRange(box.value.length, box.value.length);
    const settle = () => {
      if (composing) return;
      const { now, same } = unsent();
      const change = "\x7f".repeat(sent.length - same) + now.slice(same);
      sent = now;
      toEnd();
      if (change) term.input(change, true);
    };
    // Text a real key put in the box is xterm's: it sent it already.
    let keyed = false;
    const keyedDone = () => {
      keyed = false;
      if (composing) return;
      sent = box.value;
      toEnd();
    };
    // The open word, as far as it is not sent yet, in xterm's composition box
    // at the cursor, so a keyboard that holds the word until the space shows it.
    const preview = () => {
      if (!view) return;
      const { now, same } = unsent();
      const text = composing ? now.slice(same) : "";
      view.classList.toggle("active", !!text);
      view.textContent = text;
      if (!text) return;
      const cells = host.querySelector(".xterm-screen");
      const w = cells.clientWidth / term.cols;
      const h = cells.clientHeight / term.rows;
      const buf = term.buffer.active;
      Object.assign(view.style, {
        left: `${buf.cursorX * w}px`, top: `${(buf.cursorY + buf.baseY - buf.viewportY) * h}px`,
        height: `${h}px`, lineHeight: `${h}px`,
        fontFamily: term.options.fontFamily, fontSize: `${term.options.fontSize}px`,
      });
    };
    const mine = (e) => {
      if (e.target !== box) return false;
      e.stopPropagation();
      return true;
    };
    host.addEventListener("compositionstart", (e) => { if (mine(e)) composing = true; }, true);
    // The box takes the new text only after this event; WebKit and Chrome
    // disagree on whether an input event follows, so the preview waits a tick.
    host.addEventListener("compositionupdate", (e) => { if (mine(e)) setTimeout(preview); }, true);
    host.addEventListener("compositionend", (e) => {
      if (!mine(e)) return;
      composing = false;
      preview();
      setTimeout(settle);
    }, true);
    // A paste reaches the pane only through xterm's paste event. WebKitGTK's middle click
    // fires that with the clipboard, then also inserts the X primary selection into the box
    // (insertFromPaste, probed 2026-12-02), which the input listener below sent on as DELs
    // and the primary's text. Refused here, the box never changes.
    host.addEventListener("beforeinput", (e) => {
      if (e.target === box && e.inputType === "insertFromPaste") {
        e.preventDefault();
        e.stopPropagation();
      }
    }, true);
    host.addEventListener("input", (e) => {
      if (e.target !== box || keyed) return;
      mine(e);
      if (composing) preview();
      else settle();
    }, true);
    host.addEventListener("keydown", (e) => {
      if (e.target !== box) return;
      // A key the input method is handling (229, "Process"): its text arrives
      // as a change to the box, never as the key.
      if (composing || e.isComposing || e.keyCode === 229) {
        e.stopPropagation();
        return;
      }
      // xterm also empties the box on Enter and Ctrl+C, without an input event.
      keyed = true;
      setTimeout(keyedDone);
    }, true);
    host.addEventListener("focusout", (e) => {
      if (e.target !== box) return;
      // Synchronously: xterm's blur listener has emptied the box already, and
      // a word composed right after the next focus must not be compared with
      // the one before (a timer here lost it when a composition began first).
      composing = false;
      preview();
      keyedDone();
    }, true);
  }

  // xterm draws on a blur or a selection change even while its panel is hidden. A character it has
  // not measured yet then measures 0 wide, which it never remembers, so each one restyles the whole
  // page on every draw: leaving a new tab before its first paint froze the page 10-14 s (2026-12-29).
  // xterm has no public switch for this; the vendored build keeps these names.
  function drawOnlyWhenShown(term, host) {
    const service = term._core._renderService;
    const renderer = service._renderer.value;
    const draw = renderer.renderRows;
    renderer.renderRows = (start, end) => {
      if (host.clientHeight) draw.call(renderer, start, end);
      else service._needsFullRefresh = true; // xterm draws it whole once it is on screen again
    };
  }

  function screen(tab) {
    const host = document.createElement("div");
    host.className = "term-tab";
    host.hidden = true;
    screenHost.append(host);
    const term = new window.Terminal({
      // Literal, not `var(--mono)`: xterm measures a cell by writing this
      // string into a font shorthand, where a custom property does not resolve.
      fontFamily: 'ui-monospace, "JetBrains Mono", "SF Mono", Menlo, monospace',
      fontSize: 12,
      // The page sets a 1.45 line-height globally; at xterm's default of 1 the
      // rows overlap and every glyph is clipped top and bottom.
      lineHeight: 1.25,
      // No convertEol: tmux sends a bare LF to mean "one row down, same
      // column" (xterm-256color's cud1, and a linefeed in a scroll region).
      // Turning it into CR+LF drops the cursor to column 0 while tmux believes
      // it stayed, so every later partial redraw lands in the wrong cells —
      // the stale left-hand columns after scrolling. The history replay is
      // given its CRs by the gateway instead (terminal.py, `attach`).
      cursorBlink: true,
      // Transparent so the panel's own background shows through and the
      // terminal reads as part of the page rather than a pasted-in box.
      theme: termTheme(),
      // WCAG AA: xterm lifts any glyph colour short of it against the theme.
      minimumContrastRatio: 4.5,
    });
    const fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open(host);
    drawOnlyWhenShown(term, host);
    term.registerLinkProvider(fileLinks(term, tab));
    term.onData((data) => sendOn(tab, { input: data }));
    softKeys(term, host);
    // An image pasted in a browser other than hai-window's (the cockpit
    // opened from another machine, whose clipboard the pane's `xclip` cannot
    // reach). In hai-window, Claude Code's own Ctrl+V reads the image through
    // the pane's DISPLAY instead, and WebKitGTK hands a page only text/plain
    // for a clipboard image, so this never fires there. The page holds the
    // bytes the moment the owner pastes, so this reads them
    // itself and sends them down the tab's own socket for the gateway to
    // save and type in as a path. Capture phase, on the host rather than the
    // textarea, so this runs before xterm's own paste listener on its
    // textarea (a descendant) ever sees the event; stopPropagation keeps that
    // listener from also pasting the same clipboard as text once this claims
    // it. Plain text paste is untouched — nothing here fires unless the
    // clipboard actually carries an image.
    host.addEventListener("paste", (event) => {
      // A paste carries the clipboard into the page: only from a window the owner is in.
      if (!window.pronisInWindow()) { event.preventDefault(); event.stopPropagation(); return; }
      const item = [...(event.clipboardData?.items || [])].find((i) => i.type.startsWith("image/"));
      if (!item) return;
      event.preventDefault();
      event.stopPropagation();
      const file = item.getAsFile();
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        // readAsDataURL already base64-encodes the bytes for us — this just
        // drops the "data:image/png;base64," prefix off the front.
        const data = String(reader.result).split(",", 2)[1];
        if (data) sendOn(tab, { paste_image: { type: item.type, data } });
      };
      reader.readAsDataURL(file);
    }, true);
    // The wheel is not handled here at all. tmux has the mouse
    // (terminal.tmux.conf), so xterm reports every notch to it and tmux
    // decides: Claude Code scrolls its own conversation, anything else
    // scrolls tmux's history. xterm has nothing to scroll locally — it only
    // ever shows tmux's alternate screen — and a page-side scroll is exactly
    // what left Claude Code's panes unscrollable (322e958).
    //
    // A copy comes back up as OSC 52: tmux sends one when a drag selects in
    // its history, and Claude Code's own copy-on-release sends one through
    // tmux. xterm ignores OSC 52 unless told, which is why nothing ever
    // reached the clipboard. Only a write is honoured; a program asking to
    // *read* the clipboard ("?") gets nothing.
    term.parser.registerOscHandler(52, (data) => {
      const payload = data.slice(data.indexOf(";") + 1);
      if (!payload || payload === "?") return true;
      try {
        const bytes = Uint8Array.from(atob(payload), (c) => c.charCodeAt(0));
        copyText(new TextDecoder().decode(bytes), "OSC 52 copy", tab);
      } catch { /* not base64: nothing to copy */ }
      return true;
    });
    host.addEventListener("pointerup", (e) => {
      if (e.isTrusted && e.button === 0) tab.release = { at: performance.now(), text: null };
    }, true);
    // Shift+drag is xterm's own selection past a program that has the mouse;
    // Ctrl+Shift+C copies it, the way every Linux terminal does. Ctrl+Shift+V
    // is left to the browser, whose paste event xterm turns into a bracketed
    // paste; plain Ctrl+V stays ^V, which is Claude Code's own key for
    // pasting an image out of the clipboard.
    //
    // Ctrl+Enter and Shift+Enter are a new line rather than a send: xterm
    // sends both as a plain CR, the same as Enter, so they go out as a line
    // feed (Ctrl+J), which Claude Code and omp read as a newline in any terminal.
    term.attachCustomKeyEventHandler((event) => {
      if (event.type === "keydown" && event.ctrlKey !== event.shiftKey && !event.altKey && event.key === "Enter") {
        sendOn(tab, { input: "\n" });
        event.preventDefault();
        return false;
      }
      if (event.type !== "keydown" || !event.ctrlKey || !event.shiftKey) return true;
      if (event.code === "KeyC") {
        if (term.hasSelection()) copyText(term.getSelection());
        event.preventDefault();
        return false;
      }
      return event.code !== "KeyV";
    });
    // Fit to the box, then tell the far end how big it now is. The gateway
    // sizes the tmux window from what arrives here, and `sendOn` drops
    // anything handed to a socket that is not open yet — so a fit that
    // happens while the tab is still connecting tells nobody, and tmux keeps
    // painting at the size it was last told while xterm has already grown
    // taller. The unwritten rows underneath the last line of output are
    // exactly that gap. Repeated rather than trusted once, for that reason.
    //
    // host.clientHeight is 0 both when this tab is the hidden one among
    // several and when the whole panel is hidden by a mode switch — one
    // guard covers both, the same idiom the single-terminal version used.
    //
    // A box too small to be a terminal is a layout still settling, not a
    // size: opening the cockpit measured 9x24, then 154x3, then 154x30 within
    // 70 ms (logged from tmux's window-resized hook, 2026-10-04). Handed on,
    // the 9-column moment made Claude Code wrap every line and keep those row
    // heights once the window widened again — blank rows under each line of
    // its history, for good. So it is never fitted, never sent; the next
    // real size is.
    tab.refit = () => {
      if (!host.clientHeight) return;
      const dims = fit.proposeDimensions();
      if (!dims || dims.cols < MIN_COLS || dims.rows < MIN_ROWS) return;
      fit.fit();
      sendOn(tab, { resize: [term.cols, term.rows] });
    };
    // A mode switch back to this panel resizes the host from zero, which is
    // also the moment a finished tab on it gets looked at.
    new ResizeObserver(() => { tab.refit(); paint(tab); }).observe(host);
    tab.host = host;
    tab.term = term;
  }

  // Which terminal was on screen is the one piece of this panel a reload
  // cannot rebuild from the gateway: the sessions outlive the page, the choice
  // between them does not. Recording it is what puts the window back where it
  // was — after a minimise, after the orb round trip (which loads the cockpit
  // fresh every time), after a mode swap.
  //
  // Called from `activate` and again from `started`/`attached`, because those
  // are two different moments: a launched tab has no name yet when it is first
  // shown, and writing only in `activate` recorded nothing at all for the tab
  // most likely to be the one being watched.
  function remember(tab) {
    if (tab === activeTab && tab.name) window.pronisStore.set(LAST_TAB, tab.name);
  }

  // Shows one tab and hides whatever was showing. The newly-shown tab is
  // fit here, once, rather than waiting on the ResizeObserver: becoming
  // visible does not itself guarantee a resize event fires before the next
  // paint, and a stale size is what "hidden panel measures zero" looks like
  // in reverse.
  function activate(tab, take = true) {
    if (activeTab && activeTab !== tab) {
      activeTab.btn.classList.remove("active");
      activeTab.host.hidden = true;
    }
    activeTab = tab;
    tab.btn.classList.add("active");
    // The tab row scrolls sideways (style.css .terminal-panel .launchers);
    // only the row, where scrollIntoView would also scroll the page to the panel.
    const r = tab.btn.getBoundingClientRect(), t = tabbar.getBoundingClientRect();
    if (r.left < t.left) tabbar.scrollLeft -= t.left - r.left;
    else if (r.right > t.right) tabbar.scrollLeft += r.right - t.right;
    // An arm aimed at the tab we just left must not carry over to this one.
    disarm();
    stopBtn.hidden = false;
    // Between a launch and its `started` ack a tab has no name, and `stop`
    // needs one. Disabled rather than hidden: the button appearing a moment
    // later would move the row under the pointer.
    stopBtn.disabled = !tab.name;
    paintSave();
    remember(tab);
    tab.host.hidden = false;
    paint(tab);
    restore();
    // app.js fades the notices this terminal sent once it is on screen.
    screenHost.dataset.tab = tab.name || "";
    document.dispatchEvent(new CustomEvent("pronis:terminal-shown"));
    tab.refit();
    // Picking a tab by hand means "I am about to type here", so it takes
    // focus: without this the terminal gets no keystrokes until an extra click
    // into it. A tab restored on load is not that gesture — it takes focus
    // only when asked for, because focus here claims Escape off the window
    // (see `claimKeyboard`), and reopening the cockpit must not quietly cost
    // the owner the gesture that closes it again.
    if (take) tab.term.focus();
    announce();
  }

  // The window's title carries the terminal on screen as "<dir> : <launcher>",
  // the shape a terminal emulator's title has, so ActivityWatch can count time
  // per project (batman-time). Re-sent on a timer as well as on a switch: the
  // panel can be hidden by another page or a shrunk window without telling this
  // file, and the window drops a title it already has.
  function announce() {
    const tab = activeTab;
    const onScreen = tab?.host?.clientHeight && !document.hidden;
    const dir = onScreen && tab.cwd ? (tab.cwd.replace(/\/+$/, "").split("/").pop() || "/") : "";
    const home = onScreen && tab.cwd && /^\/home\/[^/]+\/?$/.test(tab.cwd);
    window.webkit?.messageHandlers?.pronis?.postMessage({
      project: dir ? `${home ? "~" : dir} : ${tab.key}` : "" });
  }
  setInterval(announce, 5000);

  // A tab row entry: `name` is null until a launch's `started` names it, so
  // a `sessions` push racing that ack neither matches nor doubles it.
  function makeTab(name, key, title, task = "", state = "", shells = false, since = "", failed = false) {
    const tab = { name, key, title, task, state, shells, since, failed, term: null, refit: null, host: null, socket: null };
    tab.btn = mkEl("button", "", "", () => select(tab));
    paint(tab);
    tabbar.append(tab.btn);
    openTabs.push(tab);
    return tab;
  }

  // What a tab reads as: the title its program set, else the launcher's name
  // alone — a table title's description after " — " belongs on the launcher's
  // tooltip, not on a tab.
  function paint(tab) {
    // Written only when it changes: every socket's list repaints every tab, and setting the
    // same text again still lays the row out and shows a frame.
    const text = tab.task || tab.title?.split(" — ")[0] || tab.name || tab.key;
    if (tab.btn.textContent !== text) tab.btn.textContent = text;
    tab.btn.title = [tab.name, tab.title, tab.task, tab.failed ? "failed" : tab.state, tab.shells && "command running"]
      .filter(Boolean).join(" — ");
    // The dot before the name (style.css): working, waiting on the owner, done.
    if (tab.state) tab.btn.dataset.state = tab.state;
    else delete tab.btn.dataset.state;
    // A finished tab stays bright until it has been on screen, then dims: an
    // unread mark, cleared by looking rather than by a click. On screen means
    // the shown tab, in a visible panel (hidden measures zero, as in refit),
    // on a page the owner is on. Kept against the hooks' stamp of that finish
    // (`since`, terminal.py) in localStorage, because a reload of this page
    // (a window restart, a deploy) must not light every tab again. A
    // done agent that left a command running in the background (`shells`) is
    // not finished with, so it stays bright until the command ends.
    let seen = false;
    if (tab.state === "done" && tab.name) {
      const map = seenMap();
      if (tab === activeTab && tab.host?.clientHeight && !document.hidden && map[tab.name] !== tab.since) {
        map[tab.name] = tab.since;
        window.pronisStore.set(SEEN, JSON.stringify(map));
      }
      seen = map[tab.name] === tab.since;
    }
    tab.btn.toggleAttribute("data-seen", seen && !tab.shells);
    tab.btn.toggleAttribute("data-shells", tab.state === "done" && !!tab.shells);
    tab.btn.toggleAttribute("data-failed", tab.state === "done" && !!tab.failed);
  }
  document.addEventListener("visibilitychange", () => { if (activeTab) paint(activeTab); });

  // Click on a tab row entry: attach lazily the first time (a session from
  // yesterday, listed but never opened this load), just show it after that
  // — an already-attached tab never reconnects or resets.
  function select(tab, take = true) {
    if (tab.term) { activate(tab, take); return; }
    screen(tab);
    activate(tab, take);
    attach(tab);
  }

  function attach(tab) {
    connectTab(tab, (s) => s.send(JSON.stringify({
      attach: tab.name, cols: tab.term.cols, rows: tab.term.rows,
    })));
  }

  function launchNew(key, opts = {}) {
    const tab = makeTab(null, key, key);
    screen(tab);
    activate(tab);
    connectTab(tab, (s) => {
      // A fresh socket knows nothing of where browsing had gotten to; tell
      // it before the launch it is about to run.
      const dir = opts.cd || cwd;
      if (dir) s.send(JSON.stringify({ cd: dir }));
      s.send(JSON.stringify({
        launch: key, cols: tab.term.cols, rows: tab.term.rows,
        ...(opts.resume ? { resume: opts.resume } : {}),
        ...(opts.prefill ? { prefill: opts.prefill } : {}),
      }));
    });
  }

  // A session gone from the gateway's own list — stopped, exited, or never
  // acked — leaves this page. Teardown lives only here, driven by that list,
  // rather than duplicated at every message that might imply a session died.
  function removeTab(tab) {
    // Read before the host goes: removing the focused element drops the focus.
    const typing = tab.host?.contains(document.activeElement) || document.activeElement === stopBtn;
    tab.socket?.close();
    tab.btn.remove();
    tab.host?.remove();
    const i = openTabs.indexOf(tab);
    if (i >= 0) openTabs.splice(i, 1);
    if (tab === activeTab) {
      activeTab = null;
      // The session just named there is gone: leaving it recorded would spend
      // the next load looking for a tab that cannot come back.
      if (tab.name && window.pronisStore.get(LAST_TAB) === tab.name) {
        window.pronisStore.remove(LAST_TAB);
      }
      // Closing the tab on screen shows its neighbour, as a browser's tab row
      // does: the one that slid into its place, else the one before it.
      const next = i >= 0 && openTabs[Math.min(i, openTabs.length - 1)];
      if (next) { select(next, typing); return; }
      stopBtn.hidden = true;
      paintSave();
      restore();
    }
  }

  // The one place the tab row is reconciled against the gateway's own list,
  // pushed to every open socket on connect and on every create or stop:
  // add what is missing, drop what is gone, and of a tab already matched
  // refresh only its title and state, which the gateway re-sends as they move.
  function reconcileTabs(sessions) {
    const names = new Set(sessions.map((s) => s.name));
    const live = new Map(sessions.filter((s) => s.session_id).map((s) => [s.session_id, s.name]));
    if ([...live].join() !== [...conversations].join()) {
      conversations = live;
      paintSave();
      document.dispatchEvent(new CustomEvent("pronis:terminal-sessions"));
    }
    // A session gone from the list takes its seen mark with it.
    const map = seenMap();
    if (Object.keys(map).some((n) => !names.has(n))) {
      for (const n of Object.keys(map)) if (!names.has(n)) delete map[n];
      window.pronisStore.set(SEEN, JSON.stringify(map));
    }
    for (const tab of [...openTabs]) {
      if (!tab.name || names.has(tab.name)) continue;
      // A launcher closed before it finished never flips to `done`: setup.js says so on its card.
      document.dispatchEvent(new CustomEvent("pronis:terminal-gone", {
        detail: { name: tab.name, key: tab.key, state: tab.state } }));
      removeTab(tab);
    }
    for (const s of sessions) {
      const known = openTabs.find((t) => t.name === s.name);
      if (known) {
        // A one-shot launcher finishing, seen live on this page: the pane
        // stays (remain-on-exit), so the flip to `done` is the only sign.
        // app.js re-runs the setup check off it when the key is `install`.
        if (s.state === "done" && known.state !== "done") {
          document.dispatchEvent(new CustomEvent("pronis:terminal-done", {
            detail: { name: s.name, key: s.key } }));
        }
        known.task = s.task ?? known.task;
        // A turn begun or ended: a new session's log may exist only from its first turn on (history.js).
        if (s.state && s.state !== known.state) document.dispatchEvent(new CustomEvent("pronis:terminal-state"));
        known.state = s.state ?? known.state;
        known.shells = !!s.shells;
        known.failed = !!s.failed;
        known.since = s.since ?? "";
        known.cwd = s.cwd;
        paint(known);
        continue;
      }
      // A launch of our own whose `started` has not landed yet is almost
      // certainly this session: the gateway broadcasts to every socket, and
      // that push can overtake the ack on the tab's own socket. Leaving the
      // naming to `started` costs one reconcile pass; drawing a tab here
      // instead puts two entries on the row for a single terminal, and the
      // second one never goes away because both carry the same name.
      if (openTabs.some((t) => !t.name && t.key === s.key)) continue;
      makeTab(s.name, s.key, s.title, s.task, s.state, s.shells, s.since ?? "", !!s.failed).cwd = s.cwd;
    }
    // The row reads in the gateway's order — oldest session first — however the tabs
    // got here. Appending each new one instead put a tab launched into a gap in
    // the numbering at the end of the row, where it stayed until the next page
    // load sorted it back into the middle: terminals appearing to move on their
    // own between visits. A tab still waiting for its `started` has no name to
    // sort by and trails the row until it gets one.
    const order = [
      ...sessions.map((s) => openTabs.find((t) => t.name === s.name)?.btn),
      ...openTabs.filter((t) => !t.name).map((t) => t.btn),
    ].filter(Boolean);
    if (order.some((btn, i) => tabbar.children[i] !== btn)) tabbar.replaceChildren(...order);
    paintResume();
    if (!restored && !activeTab) {
      restored = true;
      if (wantedTab && window.openTerminal(wantedTab)) return;
      const want = window.pronisStore.get(LAST_TAB);
      const tab = want && openTabs.find((t) => t.name === want);
      // `select` is the same path a click takes, so the screen comes back the
      // way any other attach does: history replayed, then the live stream —
      // but without the focus, which nobody asked for on a restore.
      if (tab) select(tab, false);
    }
  }

  // One shape for every text control this row shows — a launcher, its
  // remove, the trailing "+" — so each is just this with different text and
  // a handler, not its own little block of createElement/set-properties.
  function mkEl(tag, text, title, onclick, className) {
    const el = document.createElement(tag);
    if (tag === "button") el.type = "button";
    el.textContent = text;
    if (title) el.title = title;
    if (onclick) el.onclick = onclick;
    if (className) el.className = className;
    return el;
  }

  // The row starts with one button per agent, claude and omp; each variant below
  // shows once the owner turns it on from its agent's card (`runnerCard`), which the
  // agent's first click opens, and a shift-click opens again.
  // The system's name lives in a module (`name.js`) and this is a classic script that cannot import it, so
  // the note starts generic and is rewritten once the module loads: only a click on the agent's card reads it.
  const claudeHaiNote = (name) => `Claude Code with the shared ${name} setup (instructions, rules, hooks and plugins) ` +
    "in place of your own settings, MCP servers and CLAUDE.md. Same login, same cost.";
  const VARIANTS = {
    "claude-shared": ["claude", claudeHaiNote("this system")],
    "omp-door": ["omp", "omp through context, on your own local model (the Tiiny, or this computer's): " +
      "every turn counted, redacted and logged, every tool call checked by the permission gate first."],
    "omp-cloud": ["omp", "omp on your ChatGPT plan, straight to OpenAI, its tool calls still checked by the gate. " +
      "Sign in once per computer: omp --profile cloud login openai-codex."],
  };
  import("./name.js").then(({ NAME }) => { VARIANTS["claude-shared"][1] = claudeHaiNote(NAME); });
  const SHOWN_VARIANTS = "pronis.terminal.variants";
  const CARD_SEEN = "pronis.terminal.runnerCardSeen";
  const storedList = (k) => { try { return JSON.parse(window.pronisStore.get(k)) || []; } catch { return []; } };
  const card = document.getElementById("terminal-runner-card");
  let lastLaunchers = [];

  // The show/hide switch for one variant, in its agent's card and in the "+" form;
  // `after` runs once the row is rebuilt, for a caller the rebuild took away.
  function variantToggle(key, after) {
    const t = mkEl("button", "", VARIANTS[key][1]);
    const paint = () => {
      const on = storedList(SHOWN_VARIANTS).includes(key);
      t.textContent = `${on ? "hide" : "show"} ${key}`;
      t.setAttribute("aria-pressed", String(on));
    };
    t.onclick = () => {
      const now = storedList(SHOWN_VARIANTS);
      window.pronisStore.set(SHOWN_VARIANTS, JSON.stringify(
        now.includes(key) ? now.filter((k) => k !== key) : [...now, key]));
      paint();
      buttons(lastLaunchers);
      after?.();
    };
    paint();
    return t;
  }

  /** Sends the install of companion `app` to the gateway and keeps `offer` saying how it goes: the
      gateway's run answers through "pronis:companions-run" (setup.js), a failure re-enables the button. */
  function installOffer(offer, app) {
    const idle = offer.textContent;
    const show = (e) => {
      const run = e.detail;
      const failed = run.failed?.[app];
      if (run.current?.id === app) {
        const pct = run.current.phase === "download" && run.current.total
          ? ` ${Math.floor((100 * run.current.bytes) / run.current.total)}%` : "";
        offer.textContent = `installing ${app} (${run.current.phase}${pct})`;
      } else if (failed) {
        offer.textContent = `${app} failed: ${failed}`;
        offer.disabled = false;
        document.removeEventListener("pronis:companions-run", show);
      } else if (run.state === "done") {
        offer.textContent = `${app} installed, click its button again`;
        document.removeEventListener("pronis:companions-run", show);
      } else if (run.waiting) offer.textContent = `${app}: waiting for the box's own update to finish`;
      else if (run.queue?.includes(app)) offer.textContent = `${app} is queued`;
    };
    document.addEventListener("pronis:companions-run", show);
    offer.disabled = true;
    offer.textContent = `installing ${app}`;
    window.installCompanion?.(app);
    offer.title = `${idle}: running in the background, no tab opens`;
  }

  function runnerCard(base) {
    const own = lastLaunchers.find((l) => l.key === base);
    const variants = lastLaunchers.filter((l) => VARIANTS[l.key]?.[0] === base);
    const close = mkEl("button", "×", "Close", () => { card.hidden = true; }, "runner-card-close");
    const head = document.createElement("p");
    head.append(own?.installed === false
      ? `${base} is not installed on this computer.`
      : `${base} also comes in ${variants.length} variant${variants.length === 1 ? "" : "s"}; turn one on to give it a button.`);
    if (own?.installed === false && own.install) {
      const offer = mkEl("button", `Install ${base}`,
        `Download ${base} into ~/.local/bin in the background, then click its button again`, null, "term-install");
      offer.onclick = () => {
        installOffer(offer, own.install);
        // The frame said missing before the install; the next click launches, and a tab
        // that still finds nothing offers the install again.
        for (const l of lastLaunchers) if (l.install === own.install) delete l.installed;
        buttons(lastLaunchers);
      };
      head.append(" ", offer);
    }
    const rows = variants.map(({ key }) => {
      const row = document.createElement("p");
      const name = document.createElement("strong");
      name.textContent = key;
      row.append(variantToggle(key), " ", name, " — ", VARIANTS[key][1]);
      return row;
    });
    card.replaceChildren(close, head, ...rows);
    card.hidden = false;
    const seen = storedList(CARD_SEEN);
    if (!seen.includes(base)) window.pronisStore.set(CARD_SEEN, JSON.stringify([...seen, base]));
  }

  function buttons(launchers) {
    lastLaunchers = launchers;
    // Only an agent this box has: a notice asked with a missing one opens a refused tab.
    askKeys = launchers.filter((l) => l.prefill && l.installed !== false).map((l) => l.key);
    paintAsk();
    bar.replaceChildren();
    const shown = storedList(SHOWN_VARIANTS);
    const bases = new Set(Object.values(VARIANTS).map(([b]) => b));
    for (const { key, title, custom, installed } of launchers) {
      if (VARIANTS[key] && !shown.includes(key)) continue;
      const base = VARIANTS[key]?.[0] || key;
      const hasCard = bases.has(base);
      const missing = installed === false;
      const b = mkEl("button", key, missing ? `${title} — not installed here; click to install it` : title, (e) => {
        // A missing program opens only the card: a launch would end at the same refusal.
        if (hasCard && (missing || e.shiftKey || !storedList(CARD_SEEN).includes(base))) runnerCard(base);
        if (!missing || !hasCard) launchNew(key);
      });
      if (missing) b.classList.add("missing");
      if (hasCard && !missing) b.title += " (shift-click: its variants)";
      // Only a custom entry (terminal.py's user_terminals.toml) gets a
      // remove: a shipped one is edited by hand, never from this page.
      if (custom) {
        const x = mkEl("span", "×", `Remove ${key}`, null, "custom-remove");
        // Two clicks rather than confirm(), for the reason the stop button
        // below already gives: a script dialog blocks WebKit's main thread
        // until something answers it, and in an undecorated always-on-top
        // window there may be nothing on screen to answer with.
        x.onclick = (e) => {
          e.stopPropagation();
          if (x.dataset.armed) {
            sendCtl({ remove_custom: key });
            return;
          }
          x.dataset.armed = "1";
          x.textContent = "remove?";
          x.title = "click again to remove; a session already running from it keeps running";
          // Disarms itself, so a click left half-finished cannot sit there
          // waiting for a stray second click much later.
          setTimeout(() => {
            delete x.dataset.armed;
            x.textContent = "×";
            x.title = `Remove ${key}`;
          }, 4000);
        };
        b.append(x);
      }
      bar.append(b);
    }
    // The coding lane's launcher (coder.js): opens a goal form, never a tab. Absent until that module ran.
    if (window.pronisCoderButton) bar.append(window.pronisCoderButton);
    const add = mkEl("button", "+", "Add a custom terminal — a fixed command, frozen once");
    add.id = "terminal-add-custom";
    add.onclick = () => addCustom(add);
    bar.append(add);
  }

  // A fixed command, typed once. There is no later edit: the key already
  // taken is the only feedback loop, and remove-then-add-again is how a
  // command actually changes (terminal.py's add_custom_terminal — "set once,
  // cancel after" is a frozen entry, not an editable one).
  //
  // Both fields are typed into the launcher row itself rather than into a
  // prompt(): a script dialog blocks WebKit's main thread until something
  // answers it, and an undecorated always-on-top window may never put one on
  // screen at all — so the dialog returns nothing, the name reads as empty,
  // and the whole flow silently gives up before the command is ever asked
  // for. Same reason the stop button arms in two clicks instead of calling
  // confirm().
  function addCustom(addBtn) {
    const form = document.createElement("form");
    form.className = "term-add";
    const field = (placeholder) => {
      const el = document.createElement("input");
      el.type = "text";
      el.placeholder = placeholder;
      el.autocomplete = "off";
      return el;
    };
    const key = field("name, e.g. lazygit");
    const command = field("command, e.g. lazygit");
    const ok = document.createElement("button");
    ok.type = "submit";
    ok.textContent = "add";
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.textContent = "cancel";
    const close = () => {
      form.remove();
      addBtn.hidden = false;
      claimed();
    };
    cancel.onclick = close;
    // Escape belongs to whoever is typing, here as much as in a terminal: the
    // window is told to stand down for as long as this form is open, and the
    // key cancels the form instead of shrinking the cockpit.
    form.addEventListener("keydown", (e) => {
      if (e.key === "Escape") close();
    });
    form.onsubmit = (e) => {
      e.preventDefault();
      const k = key.value.trim().toLowerCase();
      const c = command.value.trim();
      // The gateway is what decides whether a key is free; an empty field is
      // the one refusal worth making here, since it has nothing to send.
      if (!k || !c) {
        (k ? command : key).focus();
        return;
      }
      sendCtl({ add_custom: { key: k, title: k, command: c } });
      close();
    };
    // First the variants the row starts without, then the command: each switch rebuilds the
    // row, which drops this form, so it goes back in place of the new "+".
    const toggles = lastLaunchers.filter((l) => VARIANTS[l.key]).map(({ key: v }) => variantToggle(v, () => {
      addBtn = document.getElementById("terminal-add-custom");
      addBtn.hidden = true;
      bar.append(form);
    }));
    form.append(...toggles, key, command, ok, cancel);
    addBtn.hidden = true;
    bar.append(form);
    claimed();
    key.focus();
  }

  // The path itself opens the folder in the file manager; the gateway holds it to the home.
  here.onclick = () => cwd && sendCtl({ open_dir: cwd });
  here.onkeydown = (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); here.click(); }
  };

  // A file a tab's output names (`src/app.py:12`, `~/notes.md`, `/home/…/x.ts`) opens in
  // the editor at that line on Ctrl+click. The page only proposes: the gateway checks it is
  // a file under the home and picks the editor (desktop.editor_argv). A relative path is
  // read against the tab's own folder, where the agent in it started.
  // Route folders like SvelteKit's `(app)` and `[slug]` are path segments too, or the match
  // restarts at `/+page.svelte` and reads as an absolute path outside the home.
  const FILE_REF = /(?:~|\.{1,2})?\/?(?:(?:\(\w[\w.-]*\)|\[{1,2}[\w.=-]+\]{1,2}|[\w.@+-]+)\/)*[\w@+-][\w.@+-]*\.[A-Za-z]\w{0,9}(?::(\d+))?/g;
  function fileLinks(term, tab) {
    // Opened on the press, not through xterm's `activate`: xterm activates on release only the
    // link it saw at the press, and the press re-renders the cursor's row, which drops and
    // re-asks that row's links, so a path on the row the cursor sits on (a prompt's) never opened.
    let hovered = null;
    term.element.addEventListener("mousedown", (e) => {
      if (hovered && e.button === 0 && (e.ctrlKey || e.metaKey)) hovered();
    }, true);
    return {
      provideLinks(y, callback) {
        // shortcut: one row at a time and string index as column, so a path wrapped over two
        // rows, or after a wide glyph on its row, is not linked; join `isWrapped` rows if it bites.
        const text = term.buffer.active.getLine(y - 1)?.translateToString(true) || "";
        const links = [];
        for (const m of text.matchAll(FILE_REF)) {
          // A bare `name.ext` is too often a word ("e.g.", a version); a URL's path is no file.
          if (!m[0].includes("/") && !m[1]) continue;
          if (/[\w:/.~)\]-]/.test(text[m.index - 1] || "")) continue;
          const ref = m[1] ? m[0].slice(0, -m[1].length - 1) : m[0];
          const path = /^[~/]/.test(ref) ? ref : `${tab.cwd || cwd}/${ref}`;
          const open = () => sendCtl({ open_file: path, line: m[1] ? Number(m[1]) : null });
          links.push({
            text: m[0],
            range: { start: { x: m.index + 1, y }, end: { x: m.index + m[0].length, y } },
            decorations: { underline: true, pointerCursor: false },
            hover: () => { hovered = open; },
            leave: () => { if (hovered === open) hovered = null; },
            activate: () => {},
          });
        }
        callback(links.length ? links : undefined);
      },
    };
  }

  // The directory row: the path, the way back, and one hop per directory under
  // it. Clicking asks the gateway, which answers with the row for wherever it
  // decided we actually are — so an impossible hop corrects the page instead of
  // leaving it pointing somewhere nothing will start. Goes over the control
  // socket: it is the one socket that outlives every launch.
  function dirs(listing) {
    cwd = listing.cwd;
    dirbar.replaceChildren();
    here.firstElementChild.textContent = listing.cwd.replace(/^\/home\/[^/]+/, "~");
    here.title = listing.cwd;
    window.pronisCoderFollow?.(listing.cwd);
    const hop = (label, path, title, className) =>
      dirbar.append(mkEl("button", label, title || path, () => sendCtl({ cd: path }), className));
    if (listing.up) hop("..", listing.cwd.replace(/\/[^/]*$/, "") || "/", "up one");
    // Favourite places and the folders agents ran in most, wherever they are, at the
    // composition root; anywhere else the root itself. Named by their last part, the whole path on hover.
    for (const path of listing.pins || []) {
      const label = /^\/home\/[^/]+$/.test(path) ? "~" : path.split("/").pop() || "/";
      hop(label, path, `${path.replace(/^\/home\/[^/]+/, "~")} — a favourite`, "used");
    }
    const used = listing.used || {};
    // The ones agents ran in most come first, so a scrolled row starts with them.
    const names = [...listing.dirs].sort((a, b) => (used[b] || 0) - (used[a] || 0));
    for (const name of names) {
      const n = used[name];
      const path = `${listing.cwd}/${name}`;
      hop(name, path, n ? `${path} — ${n} recent agent session${n > 1 ? "s" : ""}` : path,
        n ? "used" : undefined);
    }
    if (!listing.up && !listing.dirs.length) {
      const none = document.createElement("span");
      none.className = "here";
      none.textContent = "nothing below this";
      dirbar.append(none);
    }
  }

  // The three frames every socket gets on connect, and `sessions` again on
  // every later change — shared because the contract makes no distinction
  // between the control socket and a tab's, and a tab socket getting a
  // `sessions` push the control socket missed must still update the row.
  function handleCommon(msg) {
    if (msg.clipboard_refused) { flash(msg.clipboard_refused, true); return true; }
    if (msg.launchers) { buttons(msg.launchers); return true; }
    if (msg.cwd) { dirs(msg); return true; }
    if (msg.sessions) { reconcileTabs(msg.sessions); return true; }
    return false;
  }

  // xterm 5.5 never recovers from an exception inside its own parser: the
  // chunk that threw stays at the head of its write queue, nothing schedules
  // the queue again, and every later write piles up behind it. The tab froze
  // on its last frame while keystrokes still reached the session (2026-10-27,
  // a TypeError on `isWrapped` in xterm's cursor clamp). A write whose
  // callback has not come back in STALL_MS is that, so the tab gets a fresh
  // xterm and attaches again; the gateway's replay redraws it from tmux.
  function write(tab, data) {
    const term = tab.term;
    tab.pending = (tab.pending || 0) + 1;
    tab.stall ??= setTimeout(() => rebuild(tab), STALL_MS);
    term.write(data, () => {
      if (tab.term !== term) return;
      clearTimeout(tab.stall);
      tab.stall = null;
      if (--tab.pending) tab.stall = setTimeout(() => rebuild(tab), STALL_MS);
    });
  }

  function rebuild(tab) {
    if (!tab.term || !openTabs.includes(tab)) return;
    const typing = tab.host.contains(document.activeElement);
    const s = tab.socket;
    tab.socket = null;
    s?.close();
    clearTimeout(tab.stall);
    tab.stall = null;
    tab.pending = 0;
    try { tab.term.dispose(); } catch { /* the broken instance may throw again */ }
    tab.host.remove();
    tab.term = tab.host = null;
    // A tab not on screen comes back the way an unopened one does, on its next click.
    if (tab === activeTab) select(tab, typing);
  }

  function connectTab(tab, then) {
    const s = new WebSocket(GATEWAY);
    tab.socket = s;
    s.onopen = () => {
      s.send(JSON.stringify({ token: token() }));
      then(s);
    };
    s.onmessage = (ev) => {
      // A socket `rebuild` let go of can still deliver what it had buffered.
      if (tab.socket !== s) return;
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      // A tab socket's first list is the snapshot the gateway took when it connected: older than
      // whatever the control socket has pushed since, and no socket orders its frames against
      // another's, so applying it could put the row back to a state already left. The control
      // socket carries the list; a tab socket's later pushes are changes, and still apply.
      if (msg.sessions && !s.heardList) { s.heardList = true; return; }
      if (handleCommon(msg)) return;
      if (msg.started) {
        tab.name = msg.session;
        if (tab === activeTab) stopBtn.disabled = false;
        remember(tab);
        tab.title = msg.title;
        paint(tab);
        sayTab(tab, `running ${msg.session}`, false, tabTip(msg.session, msg.title));
        // The socket is open now, which it was not when this tab was first
        // shown: whatever size it settled at in the meantime has never
        // reached the session behind it.
        tab.refit();
        return;
      }
      if (msg.attached) {
        tab.retry = 0;
        // A re-attach after the socket dropped: the gateway replays the whole
        // pane next, so the screen the old socket left behind goes first or
        // the replay lands on top of it.
        tab.term.reset();
        tab.name = msg.attached;
        if (tab === activeTab) stopBtn.disabled = false;
        remember(tab);
        tab.key = msg.key;
        tab.title = msg.title;
        paint(tab);
        sayTab(tab, `attached ${msg.attached}`, false, tabTip(msg.attached, msg.title));
        // Same as `started`: a reopened cockpit fits its terminal before the
        // socket exists, so the session is still the size it was left at.
        tab.refit();
        return;
      }
      // History replay arrives as output frames before the live stream, in
      // order — writing each one as it comes is all a reattach needs.
      if (msg.output !== undefined) { write(tab, msg.output); return; }
      if (msg.exit !== undefined) {
        tab.term.writeln(`\r\n\x1b[2m[exited ${msg.exit}]\x1b[0m`);
        sayTab(tab, `exited ${msg.exit}`, msg.exit !== 0);
        // The session is gone; the row drops it once the gateway's own
        // `sessions` push says so, not from this frame alone.
        return;
      }
      if (msg.stopped !== undefined) return; // same: the row follows `sessions`, not this ack
      if (msg.error) {
        tab.term?.writeln(`\r\n\x1b[31m${msg.error}\x1b[0m`);
        sayTab(tab, msg.error, true);
        // A launcher whose program a companion app installs (omp): offer it here,
        // through the gateway's companions run, whose progress the button shows.
        if (msg.install && tab.host && !tab.host.querySelector(".term-install")) {
          const offer = document.createElement("button");
          offer.type = "button";
          offer.className = "term-install";
          offer.textContent = `Install ${msg.install}`;
          offer.title = `Download ${msg.install} into ~/.local/bin in the background and open it again from its launcher`;
          offer.onclick = () => installOffer(offer, msg.install);
          tab.host.append(offer);
        }
      }
    };
    // The gateway restarts under an open page — git_sync restarts
    // pronis-surface whenever its code changes — and the tmux session behind the
    // tab lives through that. Unanswered, the xterm froze on its last frame
    // until the cockpit was reopened, so a named tab still on the row
    // re-attaches instead. A removed tab (stopped, or gone from `sessions`)
    // closed its own socket and is off the row by the time this runs.
    s.onclose = (e) => {
      if (tab.socket !== s || !openTabs.includes(tab)) return;
      if (e.code === 1008 || !tab.name) {
        sayTab(tab, "the gateway closed this terminal", true);
        return;
      }
      sayTab(tab, "gateway gone — reattaching", true);
      tab.retry = Math.min((tab.retry || 500) * 2, 10000);
      setTimeout(() => {
        if (tab.socket === s && openTabs.includes(tab)) attach(tab);
      }, tab.retry);
    };
    s.onerror = () => {
      sayTab(tab, "cannot reach the gateway on /terminal", true);
    };
  }

  // The gateway lets a pane's `xclip` through only while it was told, a moment ago, that this
  // window is focused (`terminals/clipboard.py`): said at every change and repeated while
  // true, so a page that stops saying it, or reloads, reads as unfocused there.
  const FOCUS_BEAT_MS = 2000;
  let toldInWindow = false, toldAt = -Infinity;
  const reportFocus = () => {
    toldInWindow = window.pronisInWindow();
    toldAt = performance.now();
    sendCtl({ focus: toldInWindow });
  };
  window.addEventListener("pronis:active", reportFocus); // the window's word (keyboard.js)
  window.addEventListener("focus", reportFocus);
  window.addEventListener("blur", reportFocus);
  document.addEventListener("visibilitychange", reportFocus);
  // Before the key goes to the pane (capture, and keyboard.js has counted it already): a Ctrl+V
  // makes Claude Code read the clipboard at once, so the next beat would be too late.
  for (const kind of ["keydown", "pointerdown", "pointerup"]) {
    window.addEventListener(kind, () => {
      if (!toldInWindow || performance.now() - toldAt > FOCUS_BEAT_MS) reportFocus(); // a late beat too
    }, true);
  }
  setInterval(() => { if (toldInWindow || window.pronisInWindow()) reportFocus(); }, FOCUS_BEAT_MS);

  let controlRetry = 500;
  function connectControl() {
    controlSocket = new WebSocket(GATEWAY);
    controlSocket.onopen = () => {
      controlSocket.send(JSON.stringify({ token: token() }));
      reportFocus();
    };
    controlSocket.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      controlRetry = 500; // the gateway answered: the next drop starts the backoff over
      if (handleCommon(msg)) return;
      if (msg.resumed) {
        const skipped = msg.idle - msg.resumed.length;
        flash(`resumed ${msg.resumed.length}${skipped ? `, ${skipped} skipped (no empty Claude input box)` : ""}`);
        return;
      }
      // Only an add_custom/remove_custom or open refusal lands here unhandled — a
      // tab socket's own launch/attach errors are written into its xterm
      // instead (connectTab's own onmessage), never through this path.
      if (msg.opened) { flash(`opened ${msg.opened.replace(/^\/home\/[^/]+/, "~")}`); return; }
      if (msg.error) flash(msg.error, true);
    };
    controlSocket.onerror = () => say("cannot reach the gateway on /terminal", true);
    // Same restart as a tab's: without it the launchers, the directory row and
    // add/remove custom all went dead until the page was reloaded.
    controlSocket.onclose = (e) => {
      // The tab sockets' backoff: a gateway that stays down is not asked every 2s for good.
      if (e.code === 1008) return;
      controlRetry = Math.min(controlRetry * 2, 10000);
      setTimeout(connectControl, controlRetry);
    };
  }

  // The only thing that kills a terminal now, so a stray click may not: the
  // button arms on the first click and only sends on the second. This is not
  // `confirm()` on purpose — a script dialog blocks WebKit's main thread until
  // something answers it, and in an undecorated always-on-top window there may
  // be nothing on screen to answer with, which hangs the whole page rather
  // than the one panel.
  let armed = null;
  function disarm() {
    clearTimeout(armed);
    armed = null;
    stopBtn.classList.remove("armed");
  }
  stopBtn.onclick = () => {
    if (!activeTab?.name) return;
    if (!armed) {
      disarm();
      stopBtn.classList.add("armed");
      // Disarms itself, so a click left half-finished cannot sit there waiting
      // to kill whatever tab happens to be showing later on.
      armed = setTimeout(disarm, 4000);
      return;
    }
    disarm();
    sendOn(activeTab, { stop: activeTab.name });
  };

  // Save for later: one click marks the conversation in the active tab, so
  // Past sessions lists it under "saved" (history.js holds the set) to resume
  // later; a second click unmarks it. The tab keeps running either way. Only
  // an agent's tab reports a conversation id; a plain shell has nothing to save.
  function activeConversation() {
    return [...conversations].find(([, name]) => name === activeTab?.name)?.[0];
  }
  function paintSave() {
    const id = activeConversation();
    const saved = !!id && !!window.sessionSaved?.(id);
    saveBtn.hidden = !activeTab;
    saveBtn.disabled = !id;
    saveBtn.textContent = saved ? "saved" : "save";
    saveBtn.classList.toggle("on", saved);
    saveBtn.setAttribute("aria-pressed", String(saved));
    saveBtn.title = !id ? "Only an agent's conversation can be saved"
      : saved ? "Saved in Past sessions; click to unsave"
      : "Keep this session in Past sessions under saved";
  }
  document.addEventListener("pronis:sessions-saved", paintSave);
  saveBtn.onclick = () => {
    const id = activeConversation();
    if (id) window.saveSession?.(id, !window.sessionSaved?.(id));
  };

  // Which agent a composition notice's "ask" opens (stream.js): a per-window setting,
  // Claude Code until the owner picks another. Only the launchers the gateway says
  // take an ask are offered, and a stored pick that is no longer one falls back.
  const askSelect = document.getElementById("terminal-ask-agent");
  // A select is as wide as its longest option plus the engine's own margin (WebKitGTK
  // left a gap after "Claude Code"): sized to the name it shows, as wide text would be.
  const askMeasure = document.createElement("canvas").getContext("2d");
  function fitAsk() {
    const cs = getComputedStyle(askSelect);
    askMeasure.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
    const text = askSelect.selectedOptions[0]?.text || "";
    const pad = ["paddingLeft", "paddingRight", "borderLeftWidth", "borderRightWidth"].reduce((a, k) => a + parseFloat(cs[k]), 0);
    // +1: the canvas and the select may round the same text a pixel apart.
    askSelect.style.width = `${Math.ceil(askMeasure.measureText(text).width + pad) + 1}px`;
  }
  function paintAsk() {
    askSelect.replaceChildren(...askKeys.map((k) => new Option(k === "claude" ? "Claude Code" : k, k)));
    askSelect.value = window.askAgent();
    askSelect.parentElement.hidden = askKeys.length < 2;
    fitAsk();
  }
  askSelect.onchange = () => { window.pronisStore.set(ASK_AGENT, askSelect.value); fitAsk(); };
  document.fonts?.ready.then(fitAsk);

  // Following a notification back to the terminal it came from — `?terminal=`
  // on load, or a notice row in the activity stream (app.js). The mode that
  // carries this panel comes forward first, through its own button so the
  // switch is remembered like a click, and the tab takes the keyboard: whoever
  // followed a notification here is about to answer it. False when no such
  // session is open, so a caller can fall back.
  function showPanel() {
    const pages = window.CockpitLayout?.pages || [];
    if (!pages.length) {
      // Layout not fetched yet; modes.js builds its buttons on this same event
      // and registered first, so they exist by the time this one runs.
      document.addEventListener("pronis:layout", showPanel, { once: true });
      return;
    }
    const carrying = pages.filter((p) => p.items.some((it) => it.surface === "terminal")).map((p) => p.id);
    if (!carrying.length || carrying.includes(document.body.dataset.mode)) return;
    document.querySelector(`#modes button[data-mode="${carrying[0]}"]`)?.click();
  }
  // Starting a launcher from somewhere else on the page — the setup banner's
  // button (app.js) is the first. The key is one of the gateway's own
  // allowlist entries, the same thing a launcher button sends: nothing here
  // widens what may be started.
  window.startTerminal = (key, opts) => {
    showPanel();
    launchNew(key, opts);
  };
  // Why something asked of a tab from elsewhere on the page did not happen, said where the person now looks.
  window.terminalSays = (text) => flash(text, true);
  window.terminalFor = (sessionId) => conversations.get(sessionId);
  window.terminalSessions = () => [...conversations.keys()];
  window.openTerminal = (name) => {
    const tab = openTabs.find((t) => t.name === name);
    if (!tab) return false;
    showPanel();
    select(tab, true);
    return true;
  };

  // Ctrl+1..9 jumps to that tab of the row while a terminal has the focus;
  // anywhere else on the page the same chord is modes.js's page key. Capture
  // phase, because xterm's textarea handles the key and stops it before it
  // bubbles. The physical key, not e.key: on AZERTY the digit row types
  // "&é\"'(" unshifted.
  document.addEventListener("keydown", (e) => {
    if (!e.ctrlKey || e.altKey || e.metaKey || e.shiftKey) return;
    if (!screenHost.contains(document.activeElement)) return;
    const i = /^Digit[1-9]$/.test(e.code) ? Number(e.code[5]) - 1 : -1;
    const tab = i >= 0 && openTabs.find((t) => t.btn === tabbar.children[i]);
    if (!tab) return;
    e.preventDefault();
    e.stopPropagation();
    showPanel();
    select(tab, true);
  }, true);

  // Connected on load, before anything is launched or attached, only to learn
  // what may be launched and what is already running: the launcher buttons
  // are the allowlist and the tab row is the session list, so both must come
  // from the gateway.
  connectControl();
  say("pick a launcher");
})();
