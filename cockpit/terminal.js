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

  const screenHost = document.getElementById("terminal-screen");
  const bar = document.getElementById("terminal-launchers");
  const dirbar = document.getElementById("terminal-dirs");
  const status = document.getElementById("terminal-status");
  const tabbar = document.getElementById("terminal-tabs");
  const stopBtn = document.getElementById("terminal-stop");
  if (!screenHost || !bar || !dirbar || !status || !tabbar || !stopBtn) return;

  // Every open tab, whether attached (has a socket and a live xterm) or only
  // listed (built from a `sessions` frame, not yet clicked). A tab keeps its
  // name null from the moment it is launched until `started` names it, so a
  // `sessions` push during that window neither matches nor duplicates it.
  const openTabs = [];
  let activeTab = null;
  //: Where `activate` records the terminal on screen, so the next load of this
  //: page can go back to it. Per browser profile, which is per window here.
  const LAST_TAB = "hai.terminal.tab";
  // Once per load: a restore must never pull a tab out from under someone who
  // has already picked one, and `reconcileTabs` runs on every broadcast.
  let restored = false;
  let controlSocket = null;
  // Where the next launch starts. Held here, not per-socket, because every
  // launch opens its own fresh socket and has nothing else to tell it.
  let cwd = null;

  // Same source app.js reads, and in the same order: this script runs first, so
  // on a `?token=` load localStorage has not been written yet and the query
  // parameter is the only copy — app.js strips it from the URL a moment later.
  const token = () => qs.get("token") || localStorage.getItem("hai.token") || "";

  const say = (msg, bad) => {
    status.textContent = msg;
    status.classList.toggle("err", Boolean(bad));
  };

  const sendCtl = (msg) => {
    if (controlSocket?.readyState === WebSocket.OPEN) controlSocket.send(JSON.stringify(msg));
  };
  const sendOn = (tab, msg) => {
    if (tab.socket?.readyState === WebSocket.OPEN) tab.socket.send(JSON.stringify(msg));
  };

  // Builds one tab's xterm, once. Its host starts hidden — appended before
  // any fit() — so the very first size measurement happens in activate(),
  // once the tab is actually shown; fitting a hidden box only ever measures 0.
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
      convertEol: true,
      cursorBlink: true,
      // Transparent so the panel's own background shows through and the
      // terminal reads as part of the page rather than a pasted-in box.
      theme: { background: "#00000000" },
    });
    const fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open(host);
    term.onData((data) => sendOn(tab, { input: data }));
    // host.clientHeight is 0 both when this tab is the hidden one among
    // several and when the whole panel is hidden by a mode switch — one
    // guard covers both, the same idiom the single-terminal version used.
    new ResizeObserver(() => {
      if (!host.clientHeight) return;
      fit.fit();
      sendOn(tab, { resize: [term.cols, term.rows] });
    }).observe(host);
    tab.host = host;
    tab.term = term;
    tab.fit = fit;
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
    if (tab === activeTab && tab.name) localStorage.setItem(LAST_TAB, tab.name);
  }

  // Shows one tab and hides whatever was showing. The newly-shown tab is
  // fit here, once, rather than waiting on the ResizeObserver: becoming
  // visible does not itself guarantee a resize event fires before the next
  // paint, and a stale size is what "hidden panel measures zero" looks like
  // in reverse.
  function activate(tab) {
    if (activeTab && activeTab !== tab) {
      activeTab.btn.classList.remove("active");
      activeTab.host.hidden = true;
    }
    activeTab = tab;
    tab.btn.classList.add("active");
    // An arm aimed at the tab we just left must not carry over to this one.
    disarm();
    stopBtn.hidden = false;
    // Between a launch and its `started` ack a tab has no name, and `stop`
    // needs one. Disabled rather than hidden: the button appearing a moment
    // later would move the row under the pointer.
    stopBtn.disabled = !tab.name;
    remember(tab);
    tab.host.hidden = false;
    tab.fit.fit();
    sendOn(tab, { resize: [tab.term.cols, tab.term.rows] });
  }

  // A tab row entry: `name` is null until a launch's `started` names it, so
  // a `sessions` push racing that ack neither matches nor doubles it.
  function makeTab(name, key, title) {
    const tab = { name, key, title, term: null, fit: null, host: null, socket: null };
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = title || name || key;
    b.title = name ? `${name} — ${title}` : title;
    b.onclick = () => select(tab);
    tabbar.append(b);
    tab.btn = b;
    openTabs.push(tab);
    return tab;
  }

  // Click on a tab row entry: attach lazily the first time (a session from
  // yesterday, listed but never opened this load), just show it after that
  // — an already-attached tab never reconnects or resets.
  function select(tab) {
    if (tab.term) { activate(tab); return; }
    screen(tab);
    activate(tab);
    connectTab(tab, (s) => s.send(JSON.stringify({
      attach: tab.name, cols: tab.term.cols, rows: tab.term.rows,
    })));
  }

  function launchNew(key) {
    const tab = makeTab(null, key, key);
    screen(tab);
    activate(tab);
    connectTab(tab, (s) => {
      // A fresh socket knows nothing of where browsing had gotten to; tell
      // it before the launch it is about to run.
      if (cwd) s.send(JSON.stringify({ cd: cwd }));
      s.send(JSON.stringify({ launch: key, cols: tab.term.cols, rows: tab.term.rows }));
    });
  }

  // A session gone from the gateway's own list — stopped, exited, or never
  // acked — leaves this page. Teardown lives only here, driven by that list,
  // rather than duplicated at every message that might imply a session died.
  function removeTab(tab) {
    tab.socket?.close();
    tab.btn.remove();
    tab.host?.remove();
    const i = openTabs.indexOf(tab);
    if (i >= 0) openTabs.splice(i, 1);
    if (tab === activeTab) {
      activeTab = null;
      stopBtn.hidden = true;
      say(openTabs.length ? "pick a tab" : "pick a launcher");
      // Nothing is on screen now, and the session just named there is gone:
      // leaving it recorded would spend the next load looking for a tab that
      // cannot come back, and show nothing rather than say so.
      if (tab.name && localStorage.getItem(LAST_TAB) === tab.name) {
        localStorage.removeItem(LAST_TAB);
      }
    }
  }

  // The one place the tab row is reconciled against the gateway's own list,
  // pushed to every open socket on connect and on every create or stop:
  // add what is missing, drop what is gone, touch nothing already matched.
  function reconcileTabs(sessions) {
    const names = new Set(sessions.map((s) => s.name));
    for (const tab of [...openTabs]) {
      if (tab.name && !names.has(tab.name)) removeTab(tab);
    }
    for (const s of sessions) {
      if (openTabs.some((t) => t.name === s.name)) continue;
      // A launch of our own whose `started` has not landed yet is almost
      // certainly this session: the gateway broadcasts to every socket, and
      // that push can overtake the ack on the tab's own socket. Leaving the
      // naming to `started` costs one reconcile pass; drawing a tab here
      // instead puts two entries on the row for a single terminal, and the
      // second one never goes away because both carry the same name.
      if (openTabs.some((t) => !t.name && t.key === s.key)) continue;
      makeTab(s.name, s.key, s.title);
    }
    if (!restored && !activeTab) {
      restored = true;
      const want = localStorage.getItem(LAST_TAB);
      const tab = want && openTabs.find((t) => t.name === want);
      // `select` is the same path a click takes, so the screen comes back the
      // way any other attach does: history replayed, then the live stream.
      if (tab) select(tab);
    }
  }

  function buttons(launchers) {
    bar.replaceChildren();
    for (const { key, title, custom } of launchers) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = key;
      b.title = title;
      b.onclick = () => launchNew(key);
      // Only a custom entry (terminal.py's user_terminals.toml) gets a
      // remove: a shipped one is edited by hand, never from this page.
      if (custom) {
        const x = document.createElement("span");
        x.className = "custom-remove";
        x.textContent = "×";
        x.title = `Remove ${key}`;
        x.onclick = (e) => {
          e.stopPropagation();
          if (confirm(`Remove the "${key}" terminal? This does not stop a session already running from it.`)) {
            sendCtl({ remove_custom: key });
          }
        };
        b.append(x);
      }
      bar.append(b);
    }
    const add = document.createElement("button");
    add.type = "button";
    add.id = "terminal-add-custom";
    add.title = "Add a custom terminal — a fixed command, frozen once";
    add.textContent = "+";
    add.onclick = addCustom;
    bar.append(add);
  }

  // A fixed command, typed once. There is no later edit: the key already
  // taken is the only feedback loop, and remove-then-add-again is how a
  // command actually changes (terminal.py's add_custom_terminal — "set once,
  // cancel after" is a frozen entry, not an editable one).
  function addCustom() {
    const key = (prompt("Name (lowercase, e.g. lazygit)") || "").trim().toLowerCase();
    if (!key) return;
    const command = (prompt(`Command to run for "${key}" (e.g. lazygit, htop, yazi)`) || "").trim();
    if (!command) return;
    sendCtl({ add_custom: { key, title: key, command } });
  }

  // The directory row: the path, the way back, and one hop per directory under
  // it. Clicking asks the gateway, which answers with the row for wherever it
  // decided we actually are — so an impossible hop corrects the page instead of
  // leaving it pointing somewhere nothing will start. Goes over the control
  // socket: it is the one socket that outlives every launch.
  function dirs(listing) {
    cwd = listing.cwd;
    dirbar.replaceChildren();
    const here = document.createElement("span");
    here.className = "here";
    here.textContent = listing.cwd.replace(/^\/home\/[^/]+/, "~");
    here.title = listing.cwd;
    dirbar.append(here);
    const hop = (label, path, title) => {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = label;
      b.title = title || path;
      b.onclick = () => sendCtl({ cd: path });
      dirbar.append(b);
    };
    if (listing.up) hop("..", listing.cwd.replace(/\/[^/]*$/, "") || "/", "up one");
    for (const name of listing.dirs) hop(name, `${listing.cwd}/${name}`);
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
    if (msg.launchers) { buttons(msg.launchers); return true; }
    if (msg.cwd) { dirs(msg); return true; }
    if (msg.sessions) { reconcileTabs(msg.sessions); return true; }
    return false;
  }

  function connectTab(tab, then) {
    const s = new WebSocket(GATEWAY);
    tab.socket = s;
    s.onopen = () => {
      s.send(JSON.stringify({ token: token() }));
      then(s);
    };
    s.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (handleCommon(msg)) return;
      if (msg.started) {
        tab.name = msg.session;
        if (tab === activeTab) stopBtn.disabled = false;
        remember(tab);
        tab.title = msg.title;
        tab.btn.textContent = msg.title;
        tab.btn.title = `${msg.session} — ${msg.title}`;
        if (tab === activeTab) say(`running ${msg.started} — ${msg.title}`);
        return;
      }
      if (msg.attached) {
        tab.name = msg.attached;
        if (tab === activeTab) stopBtn.disabled = false;
        remember(tab);
        tab.key = msg.key;
        tab.title = msg.title;
        tab.btn.textContent = msg.title;
        tab.btn.title = `${msg.attached} — ${msg.title}`;
        if (tab === activeTab) say(`attached ${msg.attached} — ${msg.title}`);
        return;
      }
      // History replay arrives as output frames before the live stream, in
      // order — writing each one as it comes is all a reattach needs.
      if (msg.output !== undefined) { tab.term.write(msg.output); return; }
      if (msg.exit !== undefined) {
        tab.term.writeln(`\r\n\x1b[2m[exited ${msg.exit}]\x1b[0m`);
        if (tab === activeTab) say(`exited ${msg.exit}`, msg.exit !== 0);
        // The session is gone; the row drops it once the gateway's own
        // `sessions` push says so, not from this frame alone.
        return;
      }
      if (msg.stopped !== undefined) return; // same: the row follows `sessions`, not this ack
      if (msg.error) {
        tab.term?.writeln(`\r\n\x1b[31m${msg.error}\x1b[0m`);
        if (tab === activeTab) say(msg.error, true);
      }
    };
    s.onclose = () => {
      if (tab === activeTab) say("the gateway closed this terminal", true);
    };
    s.onerror = () => {
      if (tab === activeTab) say("cannot reach the gateway on /terminal", true);
    };
  }

  function connectControl() {
    controlSocket = new WebSocket(GATEWAY);
    controlSocket.onopen = () => controlSocket.send(JSON.stringify({ token: token() }));
    controlSocket.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (handleCommon(msg)) return;
      // Only an add_custom/remove_custom refusal lands here unhandled — a
      // tab socket's own launch/attach errors are written into its xterm
      // instead (connectTab's own onmessage), never through this path.
      if (msg.error) say(msg.error, true);
    };
    controlSocket.onerror = () => say("cannot reach the gateway on /terminal", true);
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
    stopBtn.textContent = "stop";
    stopBtn.classList.remove("armed");
  }
  stopBtn.onclick = () => {
    if (!activeTab?.name) return;
    if (!armed) {
      stopBtn.textContent = "stop for good?";
      stopBtn.classList.add("armed");
      // Disarms itself, so a click left half-finished cannot sit there waiting
      // to kill whatever tab happens to be showing later on.
      armed = setTimeout(disarm, 4000);
      return;
    }
    disarm();
    sendOn(activeTab, { stop: activeTab.name });
  };

  // Connected on load, before anything is launched or attached, only to learn
  // what may be launched and what is already running: the launcher buttons
  // are the allowlist and the tab row is the session list, so both must come
  // from the gateway.
  connectControl();
  say("pick a launcher");
})();
