# hai-surface — ARCHITECTURE

## What it owns

Spec 1: everything the owner sees. One python process translates OpenJarvis's event bus and chat turns into AG-UI on its own WebSocket, and three static front-ends consume it — the cockpit page, the avatar, and the always-on window. It also owns the session log every model-visible event is replayed from, and the session-bus notification daemon.

Callers do their own work: this repo is a client of the engine, never a plugin inside it. It never decides anything the engine decides — an approval is relayed, not granted.

## Contract

- Spec: Spec 1 (AG-UI over WebSocket). `src/hai_surface/translate.py` is the spec's mapping table as code.
- Port: gateway `127.0.0.1:18700`, WebSocket only — no health path (a plain GET gets a 4xx, which still proves the process is alive). Cockpit static root `127.0.0.1:18704`, served by stdlib `http.server` from `cockpit/`.
- Auth: the shared local token (Spec 2 rule 5), as an `x-hai-token` / `Authorization: Bearer` header or the socket's first message. Without it the socket closes 1008. A browser cannot set a header, so the page takes `?token=`, stores it in `localStorage`, drops it from the URL, and sends it as frame one.

## How it enters OpenJarvis

It does not. Client only, no plugin, no `[plugins] modules` entry: it reads `/v1/agents/events` and relays `/v1/chat/completions` against `HAI_SURFACE_UPSTREAM` (default `http://127.0.0.1:8000`).

## Seams

| seam | direction | contract |
| --- | --- | --- |
| `/v1/agents/events` | in | OpenJarvis's bus, as an async iterator (`sources.py`). A fake must emit the frame shapes `translate.py` maps. |
| `/v1/chat/completions` | in/out | relayed upstream per turn. |
| gateway WebSocket | out | AG-UI, authenticated, **snapshot-first** — `state.py` is the truth, the stream only an optimization of it, so a client that reconnects is correct without replay from the log. The bounded activity feed the two snapshots cannot express rides with them, marked `replay`. |
| session log | out | `sessionlog.py` — every model-visible event persisted for replay (PRD R8). |
| approvals | out | the page POSTs `/v1/approvals/{id}/{decision}` upstream; the surface never grants one. |
| session D-Bus | out | `dbus_daemon.py` owns `org.freedesktop.Notifications` (route 1); `dbus_notify.py` is the shadow monitor (route 2), never route 1; `takeover` (the default) runs both and switches the holding desktop's popups off (`SILENCERS`); `off` reads neither. HAI OS's own notices come in as the socket's `notify` message instead. |

## Modules

| path | what it is |
| --- | --- |
| `src/hai_surface/choices.py` | the one list behind every model picker (header, the Coder's two menus, the jobs panel, Morning), and the kept pick (`surface/model.json`, `brief/settings.json`, atomic). Explained in `docs/models.md` at the composition root. |
| `src/hai_surface/away_mail.py` | an approval still pending 60 s while the desk is idle (`desk_idle.shared`, the same compositor clock the shutdown watch reads) runs the owner's `approval_command` from `~/.config/hai/away.toml` once per id, with tool and agent only; off without that file. Each pass also writes the idle verdict to `$XDG_RUNTIME_DIR/hai/desk.json` for processes outside the gateway (the Claude Code notify hook). |
| `src/hai_surface/llm.py` | one completion on whichever model the owner picked for the caller: `brief.py` and `inbox.py` ask it, and a tier is answered by `coder.py --ask`. |
| `src/hai_surface/subscription.py` | the Claude subscription's usage windows as the last call reported them, and the owner's optional percent limit on chat turns. |
| `src/hai_surface/gateway.py` | the WebSocket on `:18700` — AG-UI out, authenticated, snapshot-first; `/terminal` on the same port and token routes to `terminal.py`. It keeps the connection, the authentication, the resume, the pumps, `_dispatch` (which checks the kind's principal rule in the table, in one place), the chat turn, and the few methods that make their own principal check or that several areas share. `ANY_PRINCIPAL` is derived from the table at the bottom. |
| `src/hai_surface/handlers/` | every message kind, one module per area, each a `@handles(kind, principal=...)` function `(gw, connection, client, message)`. `__init__.py` holds the registry (`HANDLERS`, `handles`, and the rules `OWNER` unless written, `COCKPIT_ONLY` for what only the cockpit may ask, `GATEWAY_OR_COCKPIT` for what the engine's own token or the cockpit may ask (`terminal.spawn`), `TALK` for what the owner's phone may ask as well as the cockpit (`chat`, `chat.stop`, `talk.list`, `talk.new`, `talk.open`, `talk.delete`, and `approval` once, never `always`: the `phone` principal, whose token only hai-context's door holds and uses for the owner's own Tailscale login on its `/talk` route), `ANY` for the four kinds any token may send: `resync`, `notify`, `notify.done` and `research.run`); `gateway.py` re-exports it. The areas: `agents` (coding and research runs), `chat` (resync, chat, approvals, talks, sessions), `inbox` (the inbox, notifications, Matrix), `library` (transcripts, notes, library, layout, jobs), `models` (the model menu and picks), `pages` (Morning, Evening, mail, prospects, brief, journal), `policy` (dial, caps, policy rules), `setup`, `shutdown`, `speech` (the voice channel) and `terminals` (`terminal.spawn`: the engine starts a tab working on a task). `tests/support/message_kinds.txt` lists every kind the pages send; the principals test fails on one with no handler. |
| `src/hai_surface/voice.py` | speech to text for the dock's microphone: the page sends 16 kHz PCM over the socket it already holds, this spawns `hai-voice`'s one-shot CLI and answers only that client. It also carries `LiveTranscriber`, a second long-lived `hai-voice --stream` process fed the same PCM chunk by chunk for a growing partial while he is still speaking. Which of the two answers is the transcript is `HAI_VOICE_DOUBLE_SHOT`: off, the streaming process's own closing line is taken and nothing re-decodes the audio; on, the one-shot pass runs over the whole recording and replaces it, which is what a language the streaming model does not have needs. `HAI_VOICE_PREWARM` keeps one streaming process loaded between utterances rather than starting it inside the press. The spoken reply's `hai-voice --speak` process (`Speaker`) starts when a chat starts, on the turn or the first microphone chunk (`handlers/speech.prewarm`), so Kokoro loads while the model thinks instead of before the first sentence; once loaded it stays for every later reply. The recording is deleted when the call ends, and neither it nor either transcript reaches the session log. |
| `src/hai_surface/transcripts.py` | past coding-agent sessions read on demand: one JSONL per session under `~/.claude/projects` and `~/.omp/agent/sessions`, listed newest first and read a line at a time under a size cap. A Claude Code subagent's log (`<session>/subagents/agent-*.jsonl`) is never a row of its own: it is listed under the session that spawned it, named by the description in its `.meta.json`, and the cockpit folds it out from a caret beside that session, apart from the click that reads it. Both agents' shapes, because they differ — Claude Code writes `tool_use`/`tool_result` blocks, oh-my-pi a `toolCall` block and a `toolResult` message — and each turn's own accounting (tokens, price where the provider quoted one, duration, model) is read rather than estimated. Never enters the snapshot, never enters the session log. |
| `src/hai_surface/notes.py` | one vault note, resolved against the vault root and refused if it leaves it or is not Markdown, so a note can be read in the page instead of launching Obsidian over it. Same two rules as a transcript: not in the snapshot, not in the log. |
| `src/hai_surface/terminal.py` | re-exports `terminals/`, so no caller names the package. A PTY per connection, restricted to the launcher keys in `terminals.toml`. The client sends a key, never a command line; an unknown key is refused and logged, and the child dies with the socket. The working directory is the client's to choose (`cd`), one hop at a time and resolved under `$HOME`, because a directory is not a command. |
| `src/hai_surface/terminals/` | the terminal by job: `table.py` the allowlist (load, the user's own terminals, the shell gate), `tmux.py` tmux, sessions, states and held messages, `records.py` what was open, resume and restore, `serve.py` `Attachment`, the socket and the browse helpers. `spawn.py` checks a `terminal.spawn` (launcher, cwd, task) and starts the tab through `records.launch_session`, the one start the socket's `launch` also uses; `python -m hai_surface.terminals.records --launchers` lists the launchers that take a task. serve imports records, tmux and table; records imports tmux; tmux imports table. A module reaches a sibling as `tmux._tmux(...)`, never a copied name, so a patch on the owner takes effect everywhere. |
| `terminals.toml` | the allowlist: `claude` and `omp` as the owner configures them, `claude-hai` under this composition's own configuration, `omp-hai` through hai-context, plus the doctor, `haictl status` and the smoke test. `token_env` names the variable the shared token is handed to at spawn — the file never holds it. |
| `omp-hai-models.yml` | the copy of record of `~/.omp/profiles/hai/agent/models.yml`, the isolated omp profile whose only provider is hai-context. |
| `src/hai_surface/translate.py` | Spec 1's mapping table as code: bus + chat frames → AG-UI |
| `src/hai_surface/agui.py` | the AG-UI event vocabulary and per-thread numbering |
| `src/hai_surface/state.py` | the truth the stream is only an optimization of |
| `src/hai_surface/sources.py` | the OpenJarvis feeds and the budget poll, as async iterators |
| `src/hai_surface/sessionlog.py` | PRD R8's accountability log |
| `src/hai_surface/config.py` | environment plus the one shared secret file |
| `src/hai_surface/statefile.py` | the one way a small state file is written (unique temp, then rename), read (missing gives the default, corrupt raises) and locked for a read-modify-write |
| `src/hai_surface/dbus_daemon.py` | session-bus notification daemon (route 1, owns the name) |
| `src/hai_surface/dbus_notify.py` | session-bus monitor (route 2, shadow) |
| `src/hai_surface/tailnet.py` | the two dots under the face: whether the server node is on the tailnet (green) and whether anyone else is (blue), with each person's newest commit across the composition's repos. Each dot links to a Forgejo activity feed — every push that person made, in every repo — on the Forgejo behind the root's `forgejo` remote: green to the owner's, blue to the newest other committer's. Forgejo names the accounts itself (`/api/v1/user` for the owner, the commit by hash for anyone else), asked with the credential `git_sync` pushes with, so no box needs a setting; where it cannot answer, the link is Forgejo's user search for the name. |
| `cockpit/` | the page: `app.js`, `modes.js`, `snapshot.js`, `terminal.js`, `style.css`, `a2ui-catalog.json`, `PAGE_FORMAT.md`, `vendor/` (xterm.js, vendored so the page still works offline); `selftest.py` + `check.sh` are its gate |
| `cockpit/gateway.js` | the one gateway socket, used by `app.js` and `avatar/link.js`: the token as the first frame, the replay guard, the reconnect with doubling backoff capped at ten seconds, and the stop on close code 1008 (a refused token). `send` is the only place that checks the socket is open, so a page never has to. Served at `/gateway.js`; the orb page reaches it as `../gateway.js` through the `cockpit/avatar` link. |
| `cockpit/app.js` | what stays of the page after the cut by panel: the `handle(ev)` dispatch of AG-UI events, the `custom(ev)` table of CUSTOM events (each branch a one-line call into the module that owns it), `readToken`, the avatar bridge, the link's creation and its `setLink` dot, and the page startup. No panel lives here; each is one module below. |
| `cockpit/model.js` | the page's shared state and helpers: the `model` object, the `el` and `$` lookups, `node`, `text`, `clip`, `clock`, `svg`, `applyPatch`, `tokensOf` and the caps (`MAX_*`, `ROW_CAP`). Every other module imports from here, never from `app.js`. |
| `cockpit/wire.js` | the link holder: `useLink` is called once by `app.js`, and `link`, `send` and `sendQuiet` are what every panel module sends through. Also the `hai:layout-save` listener. |
| `cockpit/dock.js` | the header dock under the avatar: the one line saying what is running right now (`doing`, `startDoing`, `endDoing`), the last thing the box said (`showSaid`), the top notice (`showTopNotice`) and the notices-seen mark. |
| `cockpit/compose.js` | the transcript bubbles and the only compose box on the page. |
| `cockpit/microphone.js` | Talk instead of type: the microphone, the `F10` key, and the `voice.toggle`, `voice.partial`, `voice.transcript` and `voice.speaking` events. A `voice.partial` grows in place as `prefix + partial`, the prefix frozen when recording starts, and the accurate `voice.transcript` replaces it and leaves as a turn; `voice.toggle` is answered only while the page is visible, so a background tab does not record alongside the window in front. |
| `cockpit/answering.js` | the model picker and the chat-mode switch. |
| `cockpit/stream.js` | the activity stream: rows, sort, filter, `pushRow`, the notice runs (`notification`, `notification.seen`), `amend` and the unread count. |
| `cockpit/approvals.js` | the approval cards and the notices beside them, the answer back, and the `approval.*` and `held.answered` events. Imports `stream.js`, which imports it back; only call-time use crosses, so the cycle is safe. |
| `cockpit/ledger.js` | the run ledger and `ingestActivity`. |
| `cockpit/trust.js` | the trust dial and the day's budget, with the `dial.saved`, `subscription.saved` and `cap.saved` events. |
| `cockpit/replay.js` | the session replay list. |
| `cockpit/health.js` | the impaired strip, the health light and `loadDoctor`. |
| `cockpit/setup.js` | the setup notice: whether `install.sh` ever finished here, and the engine keys it offers. |
| `cockpit/history.js` | past coding sessions and their transcripts. |
| `cockpit/library.js` | the library: the files every agent is handed, the reader, the doc buttons on the panels, and the `hai:note` and `hai:memory-open` events. |
| `cockpit/tailnet.js` | the two dots under the face: who is on the tailnet, asked again every minute. |
| `cockpit/senses.js` | the senses feed, with the `sense.message` event. |
| `cockpit/a2ui.js` | the generative panels and the custom page, both built by `a2uiNode` from the catalog; `loadCatalog` fetches it. |
| `cockpit/header.js` | the header's controls: edit, theme, shut down after activity, do not disturb, the GPU dot, the confirm dialog, the window's own buttons and the stop button. |
| `cockpit/terminal.js` | the coding mode's terminal. Its buttons are the launcher table, announced by the gateway on connect, so there is nowhere to type a command that is not on the allowlist. The directory row under them is the gateway's answer too: a hop is a `cd` asked of it, never a path the page walks on its own. |
| `cockpit/reader.js` | the reader: one full-bleed translucent overlay for the three things the page has to _read_ rather than watch — a past coding session, a logged gateway run, a vault note. It sits over the dashboard it was opened from, so closing it puts you back where you were. Every string in it arrives from a file on disk and is written as a text node; there is no `innerHTML` in the file, and a link is followed only if its scheme is `http(s)` or `obsidian`. |
| `cockpit/snapshot.js` | the `board` mode: thirteen tiles read from `data/snapshot.json`, plus a counts line each on the trust, history and senses panels, a file `hai-os/background/observe.py` writes and `hai-cockpit.service` links in. Grouped into five bands along the path a request takes — running, coming in, thinking, remembering, acting — so the page reads top to bottom as the architecture. Every tile that can be empty renders the command that fills it rather than sitting blank — a fresh box's board is a set of instructions. The only surface that shows something with the composition down, so it is the page's default mode. |
| `avatar/` | the avatar: `body.js`, `state.js`, `rive/`, `BODY-PLAN.md`, `check.sh` |
| `avatar/mic.js` | the microphone, shared by the always-on window and the cockpit: capture, the downsample to the one rate the transcriber takes, and each captured block out live as a `{type:"voice", chunk}` frame, closed with `{type:"voice", end:true}` on stop. The pages differ in how they draw a recording, never in how they make one. |
| `avatar/link.js` | the standalone page's own gateway handlers over `cockpit/gateway.js` — the activity line, the last thing the box said, and the dock's compose box, which grows a `voice.partial` in place as `prefix + partial` and swaps in the accurate `voice.transcript` on top of it. Whenever a line of the dock changes height (the draft wrapping, a reply landing) it tells the window the height it needs, so the closed window grows with the chat up to `DOCK_MAX` and shrinks back once the draft is sent. `F10` toggles its microphone, the same key the cockpit takes, and so does a relayed `voice.toggle` from the global binding. What `cockpit/app.js` does for the cockpit, in a hundred and sixty lines, so the always-on window never has to load the dashboard to be alive. |
| `window/` | the always-on native window: `hai_window.py` (arguments, GTK setup, the window's own show/minimise/summon, mouse and key handlers, and the wiring of the four job classes below), `selftest.py`, `check.sh`. Two sizes — the closed window (an orb over its dock) and the cockpit — each its own web view, both kept loaded once shown (`keepcheck.py` grades that the cockpit survives a close). It is draggable from the orb and from whatever each page declares as its title bar. Options that make the orb less available (small orb, stays put, hide until summoned) are in [window-options.md](window-options.md). |
| `window/shared.py` | the window's constants and pure helpers (`anchored`, `token_script`, `navigation_verdict`, `loopback_base`, ...) and `WindowState`, the one object holding the dicts the jobs share. Free of `gi`, so tests import it without a display; `hai_window.py` re-exports it. |
| `window/placement.py` | `Placement`: where the window sits — anchoring to the work area, following its size, blanking across a swap, stepping aside for a fullscreen window. |
| `window/pages.py` | `Pages`: the orb and cockpit web views — their load, navigation and permission policy, the token hand-off, and the messages the pages post. |
| `window/cards.py` | `Cards`: the notification window — toasts and the question waiting on him, stacked beside the orb. |
| `window/messages.py` | `Messages`: Cinny in views of its own over the cockpit — loading, retry and placement. |
| `integration/` | cross-surface check: `selftest.py`, `check.sh` |
| `dbus/` | install/uninstall of the `org.freedesktop.Notifications` service file |

## Gate

`./.conductor-check` runs `uv sync --locked`, then every leg at once: each directory's `check.sh` (avatar, avatar/rive, cockpit, integration, window) and `python` (`ruff check .` plus `pytest tests`). Each leg writes its own log, and the gate prints them whole once all have finished, so no two interleave. It closes with `OK:` naming what ran, or `FAIL:` naming every leg that failed, or `BUSY:` (exit 75) when the box was too busy to judge: the gate runs at nice 19, so it first waits up to `GATE_BUSY_WAIT` seconds (900) for `GATE_MIN_FREE_CORES` free cores (half the box, at most 6), and a browser leg that fails while the gate's own cgroup waited for a core more than `GATE_MAX_STALL` of the time (0.25) proves nothing about the code. A failed `python` leg is always `FAIL`. Each run prints how much of the time the legs waited for a core (`gate-cpu.sh`).

Name legs to run only those while working: `./.conductor-check cockpit avatar/rive`. That run closes with `PARTIAL OK:`, never `OK:`; only a run with no arguments is the gate.

A browser leg whose inputs have not changed since it last passed on this box is not run again, and the closing line names it `./<leg>/check.sh(unchanged)`. Its inputs are the git trees of the paths it reads (the avatar legs: `avatar/`; the cockpit and integration legs: everything but `window/` and `tests/`; the window leg: everything but `tests/` and `integration/`), plus the gate's own files and the installed browser build. A pass writes that key under `.git/hai-gate/`. The `python` leg always runs, and so does every leg on a dirty tree, on a named-leg run or with `GATE_ALL=1`.

Browser checks drive chrome-headless-shell over CDP, never the real display, and every server and debugging port they open is one the kernel hands out free (`free_port` in `cockpit/selftest.py` and `avatar/checklib.sh`). So the legs share a box with each other and with a second gate. The avatar checks start their browsers side by side too, `HAI_GATE_JOBS` at a time: a third of the cores by default, since each swiftshader Chrome is itself multi-threaded.

## What breaks it

- A Spec 1 change: `translate.py` is the table, so a renamed event name breaks the contract `hai-os/machine/contracts/test_evolve_seams.py` asserts.
- An OpenJarvis rename behind `/v1/agents/events` or the `ws_bridge` payload set.
- The cockpit being served from a port OpenJarvis's engine registry probes — `:18704` exists for that reason (RULES.md). `README.md` still shows the older `python3 -m http.server 8080 --directory cockpit` line; the boot unit is the current answer.
- The token file absent: `hai-cockpit.service` and `hai-surface.service` both skip on `ConditionPathExists`, so the page serves nothing rather than serving a page that can only fail to connect.

## Decisions

`BATCH.md` — the batch reports. `hai-os/machine/SPEC1-OPEN-ITEMS.md` — the replacement text for Spec 1's "Open before building" paragraph, and what is still open in it. `cockpit/PAGE_FORMAT.md`, `avatar/BODY-PLAN.md` — the surface's own design calls.
