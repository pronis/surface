# hai-surface

The desktop surface of HAI OS: the GTK window that holds the orb, the avatar and
the cockpit, and the terminal bridge behind the cockpit's tabs. The composition's
own rules are in `../CLAUDE.md`.

## Compositor and window

- Desktop-facing code detects the compositor, never the distro: `HYPRLAND_INSTANCE_SIGNATURE` for the Hyprland/Omarchy path, `/usr/share/omarchy` only for Omarchy-specific policy (`window/hypr.py`).
- A Wayland session that is not Hyprland (KDE) runs the window through XWayland (`hai_window.gdk_backend`); there every window size, `window.json` included, is in device pixels and the page's `devicePixelRatio` is `Xft.dpi`/96.
- A length the page posts to the window (`orb`, `dock`) is CSS pixels times `devicePixelRatio`; the window divides it by `get_scale_factor()`. `window/selftest.py` runs at `Xft.dpi` 144 so the two units differ.
- Hyprland 0.56+ takes commands as Lua over `hyprctl repl` (which prints the return value; `eval` prints `ok`); `hyprctl keyword windowrule` is rejected outright there.
- Rules go through `hl.window_rule{...}`, never `set_prop`, which accepts any `prop` name and silently does nothing; a rule carrying one unrecognised field is dropped whole, so set one field per rule.
- A binding made at runtime (`hypr.bind`) is dropped by every config reload, and Hyprland reloads whenever a config file is saved: re-ask on the `configreloaded` event, and `hl.unbind` first or the key runs its command twice.
- A window floated by dispatch after it maps is tiled for its first frames, and a tile-sized WebKit frame stays squeezed into the shrunk window until the page repaints: every title the window maps with goes in `popup_rule`, the avatar's included.
- `action = 'set'` toggles rather than sets in Hyprland 0.56.2's `hl.dsp.window.float`: guard every layout dispatch on the state it asks for, or the second placement undoes the first.
- A transparent window on Omarchy is a grey slab until its class is opted out of `decoration.blur` — judge any desktop surface from a `grim` capture, never from the page in a browser.
- Size a window in the monitor's logical pixels (`get_geometry()`), never times `get_scale_factor()`: GTK rounds a fractional scale up (1.25 reads as 2).
- A window manager clamps a move against the size and minimum-size hint it currently knows: place with one `Gdk.Window.move_resize` (hints published first), never `win.move()` after `win.resize()`.
- A GTK window placement reads the size its caller passes: `win.get_size()` answers with the size the window just left until the resize has been through the compositor.
- GTK's `set_size_request` doubles as the window manager's minimum-size hint; a window left with a request equal to its current size can be grown but never shrunk.
- `set_resizable(False)` pins the min and max size hints together, and a window manager honours those over a `begin_resize_drag` request.
- `hai-window.service` runs `window/hai_window.py` straight from this checkout, so an uncommitted edit goes live on the next restart or reboot: change the window in a git worktree and land it only when finished, and never log key events or typed text.
- The avatar and the cockpit are one GTK window at three sizes, skip-taskbar and skip-pager, so the orb is its only handle: nothing may destroy it (`delete-event` collapses to the orb) and `Restart=on-failure` never brings an exit 0 back.
- KWin activates an X11 window that maps with no `_NET_WM_USER_TIME`, and an active keep-above window drops a fullscreen one beneath it: every window here maps with `set_focus_on_map(False)`, which writes 0 (`window/selftest.py` reads it).
- The orb's dock reports the height it needs to the window as `{dock: px}`, and `grow_dock` is what sizes the closed window to it (`window/hai_window.py`).

## The notification stack beside the orb

- The page posts `{ask: {...}|null}` and the window draws that question as a card in its notification stack beside the orb; the answer goes back through the page (`window.answerAsk`), so the window holds no token.
- That stack is one TOPLEVEL with `set_focus_on_map(False)`, never a POPUP: an override-redirect window is never given the keyboard, so its message box could not be typed into.
- It is titled `ASK_TITLE` while a question is in it and `TOAST_TITLE` otherwise — an undecorated window's title is read by nothing but the checks, which need to tell the two apart.
- On Hyprland the stack and the avatar share a pid: any `hypr` lookup passes the window's title too, and the stack floats only through `popup_rule`, a static rule that sees the title it maps with, so it names both `TOAST_TITLE` and `ASK_TITLE`.
- A notification's `terminal` is the tmux session the sender's pid was traced to (the bus caller's, or a socket `notify`'s TCP peer via `dbus_daemon.socket_terminal`), never anything the notification said; the card opens the cockpit at `?terminal=<session>` and `cockpit/terminal.js` selects that tab.
- Any other card carries the bus caller's process chain (`dbus_daemon.traced`, `pids`): a click focuses the nearest process owning a Hyprland window (`hypr.focus_nearest`), since `notify-send` owns none, and opens the cockpit when none does and the app took no default action (HAI OS's own notices).
- Under another window's fullscreen the avatar is hidden and has no frame: the stack is placed from the orb's anchored spot, and a card click that opens something first takes that window out of fullscreen (`uncover`, `hypr.leave_fullscreen`), or what it opens stays underneath.
- A Gtk.Box takes no clicks: a card that must be clickable is wrapped in a `Gtk.EventBox` with `set_visible_window(False)`, and the handler defers the work with `GLib.idle_add` because opening the cockpit destroys the card it fired from.
- A GTK card built and packed with `show()` shows an empty box: `show_all()` on the card, then hide the lines with no text, or the stack draws as padding.
- `/v1/approvals/pending` nests the tool, the agent and the arguments inside `payload` and leaves the sentence in `description`; a surface reading the top level alone names no tool.
- Claude Code's "Held message from another session" dialog fires no `PermissionRequest`, only a `permission_prompt` notification; the cockpit's card for it answers with keys into the traced pane (`terminal.answer_held_message`), cockpit principal only, and only while the pane still shows the dialog.
- With the cockpit open that card is never drawn, so the cockpit floats pending approvals in its own `#notify-stack` — only on a page without the approvals panel, which keeps a page-wide `.approval` count at one card per row (`renderApprovalNotices`).

## WebKitGTK

- The window hands its pages the cockpit token as `window.haiToken` (a top-frame user script, `hai_window.token_script`), never in a URL: WebKit names the load URL as the source of every console line it writes to the journal.
- WebKitGTK hands a key the page did not use back to the toplevel, so one press arrives twice; guard a window-level key handler on `event.time`.
- WebKitGTK keeps a cross-origin frame's localStorage and IndexedDB in memory only: a page whose storage must survive a restart (Cinny) is a top-level view in the same web context, as Messages does (`hai_window.py` `make_cinny`, `chat.js` `place()`; D.81). `window/cinnycheck.py` is its proof.
- A view whose page failed to load keeps WebKit's error page until something loads it again, and the error page arrives as a second load whose STARTED and FINISHED look clean: judge a load by the main resource's HTTP response (`hai_window.served`), never by the load events. The Messages view retries on its own (`on_cinny_failed`), since the window can start before `hai-cinny`.
- Under XWayland the window sets `WEBKIT_DISABLE_DMABUF_RENDERER=1` (`hai_window.main`): the DMA-BUF path saturated Xwayland and made typing in Messages lag; judge a rendering change by Xwayland's CPU while typing.
- With `WEBKIT_DISABLE_DMABUF_RENDERER=1` the page runs without accelerated compositing: every changed rect is repainted on the web process's main thread by Skia on the CPU, with everything under it (gradients, tiled backgrounds, box shadows, blur filters). A canvas frame invalidates its whole CSS box, so it costs that box's full paint, many times a text change's (2026-10-22, live `perf`: `DrawingAreaCoordinatedGraphics::display` 70% of the main thread, background painting 37%; Xvfb: the ring 99% idle, 50% with the backgrounds stripped), so a canvas animation is priced in frames per second, never in strokes: at rest it presents at most 20 a second (`IDLE_TICK_MS` in `avatar/body.js`, `IDLE_FRAME_MS` in `cockpit/morning.js`), every frame only while something the owner watches moves (music, the wake sweep), and none while a text field has the focus (`typing()` in `morning.js`: the journal's input lag fell from ~200 ms to ~11 ms). `cockpit/selftest.py` counts the ring's draws, idle and typing.
- Judge the window's rendering with `window/renderer_ab.py` on the desktop (by hand, never from a check): it prints the frame rate and CPU of one path and one test. On the KDE box every path, a plain GTK3 Wayland window included, gets about 30 frame callbacks a second from KWin on the 120 Hz panel under the `power-saver` power profile and 70 under `balanced` (`powerprofilesctl get`), so read the profile before blaming the page or the path for stutter.
- JavaScriptCore pauses threads for its GC with a signal (SIGUSR1 by default) and the window's toggle owns SIGUSR1: `JSC_SIGNAL_FOR_GC` moves it (`hai_window.JSC_GC_SIGNAL`), and a new signal handler in the window never takes that one, or the main loop deadlocks on the collector.
- `hai-window.service` has a systemd watchdog fed from the GTK main loop (`feed_watchdog`): a loop silent for 30s is killed and restarted, so nothing on the main loop may block that long.
- WebKitGTK keeps media capture off: set `enable-media-stream` and answer `permission-request`, or `getUserMedia` rejects with no visible error.
- The window holds two `WebKit2.WebView`s in one `Gtk.Stack` on the default `WebContext`: the orb's page and the cockpit's, the cockpit loaded on its first open and only shown or hidden after. A hidden view is unmapped and WebKit reports `visibilityState: "hidden"` to its page, which is what stops a hidden cockpit from dimming a notification (`window/keepcheck.py`).
- Only the view on screen speaks for the window: `on_page_message` drops a hidden page's messages, so a page that must be heard on return says it again (`window.haiShown` in `avatar/link.js`, `window.haiKeyboard.refresh()` in the cockpit).
- A notification opens a loaded cockpit through `window.openTerminal(name)`; `?terminal=` is only on the first load. Closing to the orb blurs the cockpit's focused element, so a terminal left focused never keeps Escape on return.
- WebKit keeps painting the old document while the window resizes under it: hide the view across a page swap and show it on `LoadEvent.FINISHED` (the cockpit: on its `{placed}` post from `layout.js`, since it finishes loading as an empty grid), under a timeout that shows it anyway.
- WebKitGTK's overlay scrollbar is a 21px strip over a scroller's right edge that ignores `scrollbar-width` and takes every click under it: a control inside a scrolling panel sits at least 21px in from its border.
- A cockpit panel never scrolls as a whole: its heading stays put and only what is under it scrolls, so the scrollbar starts below the heading's `?` (`layout.js` wraps it in `.panel-body`; `selftest.py` `corner_trouble` fails a panel that overflows).
- `confirm()`, `alert()` and `prompt()` block WebKitGTK's renderer main thread in the cockpit window, freezing the page; an undecorated always-on-top window may never show the modal at all, so arm a button in two clicks or take the text in an inline form instead.

## The cockpit page

- `llama-server` ignores the `model` a chat body names and answers with the GGUF it loaded at startup; switching local models is `LLAMA_MODEL` in the unit's drop-in plus a `try-restart`, never `restart`: the server is `StopWhenUnneeded` (D.65) (`src/hai_surface/models.py`).
- "Load when needed" is a `sleep.conf` drop-in on both llama units setting `LLAMA_SLEEP_ARGS` (`--sleep-idle-seconds`, `HAI_LLAMA_SLEEP_IDLE_S`, default 60, D.89); empty in the unit so an older llama.cpp build still starts. The proxy gets one too, `LLAMA_PROXY_ARGS=--exit-idle-time=N`, which is what stops the server process and frees the NVIDIA card (D.65).
- It is on by default (`machine/boot/install.sh` writes it where the build knows the flag and no `sleep.conf` exists); "off" is an explicit empty drop-in, never a deleted one.
- A `cloud:<purpose>` model name is not an engine's: `sources.chat_frames` sends that turn down hai-context's escalation lane as the `gateway` principal, with no agent loop, tools or memory tiers behind it.
- The title's dot is the page's whole health (link, impaired parts, install.sh), not just the socket's; the strip and the setup banner draw only what is wrong, so nothing on a healthy header says "fine".
- The trust panel shows three spends on three lines: hai-context's fenced ledger, the coder lane's own runs (`~/.local/state/hai/coder/runs.jsonl`), and the owner's interactive Claude Code priced from its transcripts (`src/hai_surface/agent_spend.py`).
- The headline is the fenced ledger plus the runs' `unfenced_today_usd` and nothing else — an omp run is a fenced row too, so adding the whole runs figure would charge the same money twice; the owner's own sessions stay out of it (D.48).
- `spent_usd` is therefore wider than what `Ledger.over_cap` refuses, which is the only allowed direction: a figure read off a file on disk may be displayed, never enforced.
- A dial click, a cap edit and a dream knob write only `dream.local.toml`, the owner's gitignored overlay (`dreamfile.py`), never the tracked `dream.toml`; every read goes through `dreamfile.load`, which merges the two.
- A dial click and a cap edit both publish the lit level's three caps to `config.caps_file`, which hai-context reads per escalation (`caps.py`); a test passing one but not the other writes the owner's real file.
- Every cockpit panel, and every element added to one, is explained in a `docs/*.md` page in the same change; the page's `library.py` entry names the panel in `panels`, which puts the `?` button on its heading.
- Header and dialog controls sit at fixed absolute offsets: before adding or moving one, read the offsets of its neighbours (`.dock-face` children, `.head-deck`, `.head-controls`, a dialog's actions and its heading's `?`) and keep a gap.
- `cockpit/selftest.py` grades this with `OVERLAPPING` (boxes that intersect) and `COVERED` (a control whose centre hits something else) over the header and `#chat`; a new header control or dialog joins those selectors.
- Clicking the face opens the library (`src/hai_surface/library.py`): a fixed id-keyed manifest, never a path from the page, split into How-to, Documentation and Instructions tabs, in that order; the first is the one it opens on.
- Every library entry saves from the cockpit; only an entry with `max_chars` (SOUL.md, USER.md) gets the prompt cap, the audience check and the persona rewrite. A save commits only the file it wrote (`library.commit_saved`, pathspec, never a push); a gitignored file (SOUL.md, USER.md) or a failed commit reports `not_committed` and the save stands.
- A lane joins the run ledger by appending `{id, at, status, seconds, cost_usd?, parent?}` lines to its own `runs.jsonl` and getting a line in `runs.SOURCES`; `parent` is the `HAI_RUN_PARENT` that `background/runner.py` hands a job's child.
- The Coder panel runs hai-os's `background/coder.py --goal` as a subprocess (`src/hai_surface/coding.py`), never an import; its result is read back from `~/.local/state/hai/coder/runs/<run>/result.json`.
- Every socket message but `gateway.ANY_PRINCIPAL` (`resync`, `notify`, `research.run`) is refused to every principal but `cockpit`, and `/terminal` closes 1008 for any other: each omp child the cockpit starts holds the `omp` token and reaches this socket on 127.0.0.1. A new message kind is cockpit-only unless it is added there.
- `morning` (the owner's mail) is refused to every principal but `cockpit` too; read state comes from the folder's `.msf` (`src/hai_surface/mork.py`), never the mbox's `X-Mozilla-Status`, which Thunderbird leaves stale (D.70).
- The engine's mail accounts come from `/v1/mail/recent` and are added through `/v1/connectors/imap/connect`, both under the cockpit token, never `openjarvis_key`; `mail.connect` is cockpit-only like `morning` (D.77).
- A closed `<details>`' content still has client rects in Chrome: a cockpit check grades what is shown with `checkVisibility()`.
- The Morning briefing (`brief.py`) reaches the local model only through hai-context as `surface` with no `x-hai-escalate` header, takes the owner's files as delimited user-message data, and is refused to every principal but `cockpit`; its quotes come from `quotes.json`, never the model.
- Local-model work is split into small calls, one narrow question per source, then one call that brings their notes together: declare it as a `stages.Pipeline` (`brief.PIPELINES` is the example; steps in hai-os `docs/how-to/give-a-panel-text-from-the-local-model.md`), never one prompt over every source.
- A stage prompt is two or three sentences; material already short or already summarised (a calendar, the work summaries) is a stage without `system`, passed through as it is.
- The Morning page's first-open-of-the-day redirect and wake sequence key on `hai.dawn` in localStorage; `cockpit/selftest.py` seeds it on every document so no leg depends on the time of day.
- Only what this box runs on is editable there — `SOUL.md` and `USER.md`; a `CLAUDE.md` governs coding agents and is read-only in the reader, edited in the repo.
- `Remembered facts` is the engine's `memory_facts.jsonl`, outside every repo (`facts.py`): a save sends the text the editor opened with as `base` and is merged against the store under the engine's flock, never written over it.
- Saving `SOUL.md` goes through `soul.py`: a save over `soul_max_chars` (12000) is refused, and `## The owner's rulebook` is mirrored over the vault note `Work/Plans/HAI OS/Hai OS RULEBOOK.md` byte-identical on every write.
- Either save also runs `machine/alignment/compose.py` — `--check` before anything reaches disk, so a text that cannot compose (a D.30 `**Audience:**` line, a heading naming two readers) is refused rather than leaving every persona stale.
- Escape belongs to the window ("shrink to the orb") and the toplevel decides it before the page is offered the key, so `preventDefault()` never reaches it: an open `<dialog>` or a focused terminal keeps Escape only by claiming the keyboard through `cockpit/keyboard.js`.
- A page-wide chord that must work inside a terminal (Ctrl+1..9 picks a tab) listens in the capture phase: xterm handles the key on its textarea and stops it before it bubbles (`cockpit/terminal.js`).
- That claim is computed in one place from the whole page, never posted per event — two owners sending their own claim and free race, and the loser's press closes the overlay and the cockpit behind it.
- A button whose click removes it (an approval card's) cancels its `mousedown`, so it never takes focus: the focus falls to `<body>` with it, out of the terminal and freeing Escape.
- `.terminal-panel.max` sits at z-index 20 over the whole page; `#notify-stack` rises above it only while a terminal is maximised (`style.css`).
- A digit shortcut reads `e.code` (`Digit1`), never `e.key`: on AZERTY the digit row sends `&é"'(` unshifted. Ctrl+digit is a tab while a terminal has focus (`terminal.js`), a page everywhere else (`modes.js`).
- Chrome can leave the focus in a closed `<dialog>`'s field, where the next digit is typed instead of picking a page: blur the field before `close()` (`modes.js` palette `pick`).
- A documentation file written as a page (`docs/*.html`, `kind: "html"` in the manifest) opens in an `iframe` with `sandbox="allow-scripts"` and `srcdoc`, never the Markdown renderer.
- `cockpit/selftest.py` serves a fixed path whitelist, not a directory — a new module the page imports 404s there and the whole page fails to render.
- `integration/selftest.py` serves any `.js`/`.css` under `cockpit/` but drives the real gateway, so whatever `check_render` grades from a fake-gateway fixture (the setup view) is pinned there by env (`HAI_SETUP_CLI`).
- `integration/selftest.py` points `HOME` at an empty directory before importing `hai_surface`; anything the gateway needs from the real home (the Playwright browser) is linked into it there.
- A cockpit panel is itself the grid item, and `.grid-stack-item` forces its size and margin with `!important`; a panel taken out of the grid (`.terminal-panel.max`) overrides all of them.
- GridStack runs only in edit mode (`HaiLayout.setEditing`, a fresh `auto:false` instance each entry); outside it `layout.js` writes the `--gs-*` properties and `gs-*` attributes itself and `style.css` places them, so `el.gridstack` and `gridstackNode` exist only while editing.
- F11 is the window's, at the cockpit level only: fullscreen plus a page zoom (`fullscreen_zoom`), and the screen's size is never persisted as the dashboard's.
- A GridStack container holding only absolutely positioned items has no height of its own; a cell height computed from that container's own height collapses every row to a pixel — compute it from the scrolling parent instead.
- `gs-h` is left off an item one row tall (GridStack's default, and `layout.js` does the same), so the one-row selector is `:not([gs-h])`, and it hides a resize handle until the item is hovered, so an unhovered handle measures as nothing.
- A rows:N page's cell height is main's live height over N and is never floored — a whole-pixel cell throws the remainder away once per row, and at 43 rows that is 40px the deepest panel never reaches (`cockpit/layout.js`).
- Anything added to `<header>` takes that height from main and refits every rows:N page; a browser drops the second ResizeObserver delivery, so grade a fit with `until`, never one read.
- Until `layout.js` places the first page and adds `.grid-stack` to `#grid`, every panel sits stacked in document flow for up to `ANSWER_TIMEOUT`; `style.css` keeps them `visibility: hidden` until then, so a panel measured before the layout lands still has a size.
- Never hand GridStack's `updateOptions` a `maxRow` (not even 0): one the placed rows exceed compacts the whole grid, sliding panels into the page's holes (`cockpit/layout.js` fitPage).
- A grid panel has no padding: `gridstack.min.css`'s `.grid-stack > .grid-stack-item { padding: 0 }` outranks `.panel`'s 12px, so an offset inside a panel is measured from its border.
- A panel's size comes from the layout document, never a CSS `min-height`: one on a grid item holds it taller than its rows and it covers the cells below it.
- A `background` on `<body>` with none on `<html>` is propagated to the canvas and painted square over the whole viewport; give the root its own background or a `border-radius` on `<body>` is never visible.
- A cockpit tab's dot is the tmux pane option `@hai_state`, written only through `machine/policy/pane_state.sh`; callers are `claude_hooks.json`, `omp_state_hook.js` and the omp-hai gate's parked ask, and the gateway re-sends `sessions` when it changes.
- A tab's unread mark compares the pane's `@hai_state_at` (stamped by `pane_state.sh` only when the state changes) against a seen map in localStorage; page memory alone re-lights every tab, since a window restart or a reload lights every tab again (`cockpit/terminal.js`).
- The GPU dot (`gpu.py`) reads only sysfs, `/proc` and llama-server's own backend port (`LLAMA_BACKEND_PORT`, `/props` before `/slots` because `/slots` wakes a sleeping server): never NVML, `nvidia-smi`, a `/dev/nvidia*` open or the socket-activated :18703, each of which wakes the card.
- "Shut down after last activity" is watched by the gateway (`shutdown.py`), never the page, which a window restart reloads; a tab `waiting` on the owner holds the poweroff however long it has waited.
- An agent's background work holds it too, after its turn's `Stop`: `terminal.background_sessions` counts a subagent between its `SubagentStart`/`SubagentStop` hooks (a file per `agent_id` under `~/.local/state/hai/subagents/<pane>/`, ignored after `SUBAGENT_MAX_S`, emptied on SessionStart) and a command running under the pane's program; a dead pane never counts.
- Those hooks are edges, so `working` expires: `terminal.effective_state` reads it as `done` once the pane has drawn nothing for `STALE_WORKING_S`, which is what a Stop hook that never ran leaves behind.
- The orb's resting mode is the server's `/avatar/mode` (`translate.Translator._rest`), and `avatar/state.js` derives one from its own counters only until the first server mode arrives — a replayed `TOOL_CALL_START` whose result fell off the feed's ring pinned the cockpit's face to `working`.
- Every reconnect hands a page the gateway's whole feed again (`replay: true`), restarts included since `save_feed`; a page's socket drops what it already drew through `createReplayGuard` (`avatar/state.js`), or every row doubles.
- Every "and now what" branch of the translator goes through `_rest()`; a branch naming `idle` outright dropped the orb under a coding session, a research run or another agent's turn still going.
- `/avatar/mode` holds `speaking` from `speaking(True)` to `speaking(False)` whatever else happens (`Translator._mode`): a page that connects mid-voice shows its stop button only from that mode.
- Hover help is a plain `title` attribute: `cockpit/tip.js` parks it, and every titled ancestor's, in `data-tip` while hovered and draws it as `#tip`, so code reading `title` on a hovered element reads `title || dataset.tip`.
- xterm.js paints from its own `theme`, never the page's CSS; a cockpit colour token reaches the terminal only through `termTheme()` in `cockpit/terminal.js`.
- xterm.js `convertEol` stays off on a tmux stream: tmux sends a bare LF as "down, same column" (`cud1`), so a text replay such as `capture-pane` output gets its CRs on the gateway instead.

## Terminals

- A systemd user service inherits a system-only PATH, so a launcher whose shebang is `#!/usr/bin/env bun` (`~/.bun/bin/omp`) fails until the child's PATH carries `~/.bun/bin` (`src/hai_surface/terminal.py`).
- tmux 3.7 takes a new pane's PATH from the `new-session` client's environment and ignores `-e PATH=`; a bare argv[0] in `terminals.toml` resolves only because `_spawn` runs that client with `_child_env`'s PATH.
- A launcher that installs outside the repo (`omp`) stays bare in `terminals.toml`: the install moves between `~/.bun/bin` and a mise shim, and a dead pinned path opens a blank tab.
- A systemd user service has no `TERM`, and `tmux attach` under one fails with "open terminal failed: terminal does not support clear" before argv matters; a suite run from a shell inherits a working TERM and never sees it (`src/hai_surface/terminal.py`).
- The gateway's `tmux attach` client has no controlling terminal, so `TIOCSWINSZ` alone never signals it; `Attachment.resize` must send SIGWINCH itself (`src/hai_surface/terminal.py`).
- A `{resize}` handed to a terminal tab's socket before it is open is dropped silently: refit again on the `started`/`attached` ack.
- Claude Code keeps the row heights it wrapped to at any narrower width once the pane widens again, through Ctrl+L too; `tab.refit` never sends a fit under `MIN_COLS`x`MIN_ROWS`, the cockpit's mid-layout sizes (`cockpit/terminal.js`).
- `git_sync` restarts `hai-surface` whenever its code changes, closing every open page's sockets: each cockpit socket reconnects on close, and a terminal tab re-attaches and resets its xterm before the replay (`cockpit/terminal.js`).
- The tmux server starts inside its own systemd scope (`SCOPE_RUN`, on the first `new-session` only): forked from the gateway it sits in `hai-surface.service`'s cgroup, and `systemctl restart hai-surface` then kills every live terminal with the unit (`src/hai_surface/terminal.py`).
- A tmux server hosting an allowlisted launcher must unbind every key table and set both prefixes to `None` — a bound prefix opens a window running a shell, which bypasses `terminals.toml` entirely (`terminal.tmux.conf`).
- tmux's `session_activity` does not move with pane output; `window_activity` does, and it is what tells a working terminal from one sitting at its prompt (`src/hai_surface/terminal.py`).
- Output alone is not "working": `active_sessions` drops a pane whose hooks reported `done` or `waiting`, so the owner scrolling a finished agent's screen no longer lights the orb.
- What arrives on a socket attached to tmux is a screen redraw, not the child's bytes in write order: assert on the accumulated output, never on one frame.
- A Claude tab's conversation id is whatever the pane reports in `@hai_session` (`machine/policy/pane_state.sh session`, on SessionStart): the id it was launched with goes stale when a resume comes back as a copy, and `_sessions_frame` writes the reported one over the record.
- The cockpit tab row is the gateway's session list, oldest first by tmux `session_created` (`_sessions_frame`): a launch takes the lowest free number, so ordering by name put a new tab between older ones.
- What was open is recorded in `STATE_DIR/sessions-<hostname>.json` (this box's own; the old shared `sessions.json` is read once, never deleted) and restarted on the first connect that finds an empty tmux server; a name missing from a *live* server is a program that ended and is never brought back (`src/hai_surface/terminal.py`).
- A poweroff stops the tmux scope before `hai-surface`, so an attached tab's attach ends first: `_pump` forgets the record only while the server still holds sessions, or every open tab is lost on the way down.
- A resumable tab gets its conversation back through flags, not state: Claude Code by an id the gateway mints (`--session-id`, then `--resume`), omp by its own `--session-dir` plus `--resume <path to the newest .jsonl>`.
- That state directory (`.hai-shared/terminals/`) sits in the composition root, not `~/.local/state/hai`, because only the repo is a Syncthing folder and omp's transcripts must reach the other box; a record file is written temp + `os.replace`, and a corrupt one is logged and kept as `.corrupt`, never read as empty.
- `terminals.toml` is re-read at every spawn, `terminal.py` is not: a table-only change is live for the next tab, a code change needs `systemctl --user restart hai-surface` — which the tmux server survives, since it sits in its own scope, while an already-open tab keeps the argv it was started with.
- A PTY read can end inside a UTF-8 character; decode a stream with `codecs.getincrementaldecoder`, never `bytes.decode` per read (`terminal._pump`).
- A running tmux server builds a pane's environment from its own global one, not the client's; anything a pane needs goes in `new-session -e` (`terminal._create_session`).
- A pane's `DISPLAY`/`XAUTHORITY` come from `systemctl --user show-environment` at spawn, because the gateway can start before the desktop does (`terminal._desktop_env`).
- `terminal.tmux.conf` binds the mouse back gesture by gesture, and `tests/test_terminal.py` allows only scroll, select and forward verbs there: a new binding must pass that allowlist.
- tmux's copy-mode OSC 52 is skipped while the client has a redraw pending, so a test that sends a whole drag in one write sees no copy; pace the events.
- The terminal's real path (window, gateway, tmux, X clipboard) is graded by `window/termcheck.sh`; a unit test passing says nothing about the clipboard.
- tmux 3.4 `kill-server` leaves the socket file; a check on its own `-L` socket unlinks it in teardown.
- A launcher's program ending sends no `{exit}` frame (`remain-on-exit` keeps the pane); the page learns it from `sessions` flipping to `done`, which `reconcileTabs` re-announces as `hai:terminal-done`.

## Checks

- A test `Config` speaks by default, so an `await` added inside `Gateway.run_chat` lets `_speak_turn` spawn `hai-voice --speak` and hangs the next test; keep that path's tail free of yields.
- `conftest.no_real_speaker` points `HAI_VOICE_SPEAK` at a missing program for every test, or a plain chat turn loads Kokoro from hai-voice's live venv; a test that listens sets its own fake speaker.
- Every check binds ports the kernel hands out free (`free_port`), never a fixed number: that is what lets the gate run its legs at once and two gates share the box.
- A cockpit check that fails differently on each run under load is a page timer stalled by the swiftshader screenshot: raise that check's `until` bound, never `app.js`'s timing.
- Before blaming your change for a red leg while a peer's gate runs, run that leg on HEAD in a throwaway `git worktree` with its own venv (a shared `.venv` symlink breaks the service); same failure means load, not code.
- A check's browser runs with `--mute-audio` and its window with `--mute` (which also skips `window/music.py`'s player); a new check that opens either does the same.
- `./.conductor-check <leg>...` runs only the named legs and closes `PARTIAL OK`; only the no-argument run is the gate, and only its closing line is quoted.
- The gate skips a browser leg whose inputs are unchanged since it passed (`leg_key` in `.conductor-check`): a check that starts reading a path outside its leg's key list goes into `leg_key` in the same change, or edits there never rerun it.
- A failing cockpit leg still leaves its `python3 selftest.py` and `chrome-headless-shell` running; they no longer block the next run, but kill them by pid.
- A click target can move after the change that revealed it: grade it with `elementFromPoint` and a position held across two polls before clicking (`cockpit/selftest.py`'s maximise leg).
- swiftshader redraws a `backdrop-filter` on the CPU for every screenshot, past the 20s devtools timeout with the reader open; `cockpit/selftest.py` turns it off in every document, so the blur is never graded.
- A cockpit browser check serves fixtures, not the snapshot: render `background/observe.py`'s real output before calling a layout done.
- A cockpit gate assertion read straight after `Page.navigate` answers from the previous document; anchor it on something from the new URL instead.
- A reload or navigate in the middle of `cockpit/selftest.py` drops the layout earlier legs saved into the page (the fake gateway answers `TEST_LAYOUT`) and the board-fit leg fails; a new reload step goes after the final screenshot.
- A rect proves where a control is, never that it is clickable: `#notify-stack`'s setup card floats over the page's top-right corner and swallows clicks meant for the approvals panel — grade a click target with `elementFromPoint`, and dismiss the card first.
- `cockpit/selftest.py` derives the surfaces it asserts from `cockpit/fixtures/layout-gate.json`, which it serves as `layout-default.json` (`gate_layout()`); the real shipped file is graded by `tests/test_layout.py`; a surface named in the check instead dies as a StopIteration at import and takes the gate with it.
- `cockpit/selftest.py`'s `until` returns the last value it polled when it times out, not `None`; a leg that only checks `if not value` reads a never-matching dict as success — re-assert the predicate on what comes back.
- A window check with no window manager grants every move verbatim and grades no placement; `window/selftest.py` starts openbox (`kwin_x11` as fallback) on its virtual display for that reason.
- A check driving a page over a socket re-sends until the current document answers: a reload opens a new socket and the live one may belong to a document already gone (`window/selftest.py`). A close no longer reloads either page.
- A cockpit terminal's app turns mouse reporting on (Claude Code: SGR any-event), so any mouse button the window lets through to the page is forwarded into the pane; the window's right-click shrink gesture swallows its own press and release for that reason (`hai_window.on_press`); the middle button is let through on purpose, since its paste is wanted, and WebKitGTK pastes the clipboard there, not the primary selection (`window/termcheck.py`).
- A synthetic `WheelEvent` never produces a mouse report in xterm.js under Chrome; a check drives the wheel with CDP `Input.dispatchMouseEvent`.
- In edit mode GridStack animates `#grid`'s height for .3s on a refit, and `getCellFromPixel` divides the live height by its row count: a check hovers a cell only once the height has settled (`GRID_SETTLED`).
