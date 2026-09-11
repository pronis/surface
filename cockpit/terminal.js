// The coding mode's terminal: a real PTY on the gateway's `/terminal` path.
//
// The page could show what a coding agent had done and gave no way to run one.
// This runs one: omp as the owner has it configured, or omp through hai-context
// so the coding turn is metered and logged like every other model call. Which
// of the two is a button, not a setting.
//
// What it may start is not decided here. The socket sends a key; the gateway
// looks it up in `terminals.toml` and refuses anything else, and the buttons on
// this panel are built from the list that same file announces on connect. There
// is deliberately no place to type a command into.
(() => {
  const qs = new URLSearchParams(location.search);
  const GATEWAY = (qs.get("gw") || "ws://127.0.0.1:18700").replace(/\/$/, "") + "/terminal";

  const host = document.getElementById("terminal-screen");
  const bar = document.getElementById("terminal-launchers");
  const dirbar = document.getElementById("terminal-dirs");
  const status = document.getElementById("terminal-status");
  if (!host || !bar || !dirbar || !status) return;

  let term = null;
  let fit = null;
  let socket = null;
  let running = false;
  // Where the next launcher starts. Held here because every launch opens its
  // own socket, and the gateway's copy dies with the old one.
  let cwd = null;

  // Same source app.js reads, and in the same order: this script runs first, so
  // on a `?token=` load localStorage has not been written yet and the query
  // parameter is the only copy — app.js strips it from the URL a moment later.
  const token = () => qs.get("token") || localStorage.getItem("hai.token") || "";

  const say = (msg, bad) => {
    status.textContent = msg;
    status.classList.toggle("err", Boolean(bad));
  };

  // Built once and reused: a terminal is expensive to construct and keeping the
  // scrollback across launches is what makes "run it again" useful.
  function screen() {
    if (term) return term;
    term = new window.Terminal({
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
    fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open(host);
    fit.fit();
    term.onData((data) => send({ input: data }));
    new ResizeObserver(() => {
      if (!host.clientHeight) return; // hidden in another mode: nothing to fit to
      fit.fit();
      send({ resize: [term.cols, term.rows] });
    }).observe(host);
    return term;
  }

  const send = (msg) => {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(msg));
  };

  function buttons(launchers) {
    bar.replaceChildren();
    for (const { key, title } of launchers) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = key;
      b.title = title;
      b.onclick = () => launch(key);
      bar.append(b);
    }
  }

  // The directory row: the path, the way back, and one hop per directory under
  // it. Clicking asks the gateway, which answers with the row for wherever it
  // decided we actually are — so an impossible hop corrects the page instead of
  // leaving it pointing somewhere nothing will start.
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
      b.onclick = () => send({ cd: path });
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

  function launch(key) {
    if (running && !confirm(`Stop the running terminal and start ${key}?`)) return;
    const t = screen();
    if (running) { socket.close(); running = false; }
    t.reset();
    connect(() => send({ launch: key, cols: t.cols, rows: t.rows }));
  }

  function connect(then) {
    socket = new WebSocket(GATEWAY);
    socket.onopen = () => {
      // Same first-frame handshake the AG-UI socket uses: a browser cannot set
      // a header on a WebSocket, and the token is already in localStorage.
      socket.send(JSON.stringify({ token: token() }));
      // A fresh socket starts where the table says; tell it where the row has
      // moved to since, before anything is launched on it.
      if (cwd) socket.send(JSON.stringify({ cd: cwd }));
      then?.();
    };
    socket.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.launchers) { buttons(msg.launchers); return; }
      if (msg.cwd) { dirs(msg); return; }
      if (msg.output) { screen().write(msg.output); return; }
      if (msg.started) { running = true; say(`running ${msg.started} — ${msg.title}`); return; }
      if (msg.exit !== undefined) { running = false; say(`exited ${msg.exit}`, msg.exit !== 0); return; }
      if (msg.error) {
        running = false;
        say(msg.error, true);
        screen().writeln(`\r\n\x1b[31m${msg.error}\x1b[0m`);
      }
    };
    socket.onclose = () => {
      if (running) say("the gateway closed the terminal", true);
      running = false;
    };
    socket.onerror = () => say("cannot reach the gateway on /terminal", true);
  }

  // Connected on load, before anything is launched, only to learn what may be
  // launched: the buttons are the allowlist, so they must come from the server.
  connect();
  say("pick a launcher");
})();
