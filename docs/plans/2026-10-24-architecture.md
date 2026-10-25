# hai-surface architecture, 2026-10-24

The audit (`2026-10-24-audit.md`) left three structural proposals to the
owner. On 2026-10-24 he chose all three: the shared socket module first
("agreed for 2 and start with it"), the gateway handler table ("the kind of
thing that only gets worse in the long run and I want to run this system for
life"), and the splits of `terminal.py` and `hai_window.py` ("seems cleaner").
He also asked what the shell gate covers; chunk S answers that in code.

Every chunk keeps behaviour: the same frames on the socket, the same pages,
the same checks passing. A chunk changes files no other chunk touches, lands
one logical step per commit with a pathspec, and runs its own tests before
the gate (`./.conductor-check`, unsandboxed; nothing is committed while it
runs). Every chunk from 1b on is made in a git worktree and merged `--no-ff`:
`hai-window.service` and `hai-surface.service` both run this checkout live,
and git_sync restarts a unit on every commit, so an agent's half-written
`gateway.py` took the gateway down for 23 s on 2026-10-24 (the restart after
chunk S loaded it mid-edit). The window is tested only through the xvfb
launchers.

## S. The shell gate covers custom terminals too

`terminal.py`'s `load_table` drops the shipped `shell` launcher unless the
gateway's environment has `HAI_TERMINAL_SHELL=1`, because a raw shell runs
whatever arrives on the socket with nobody asking; `claude` and `omp` ask the
owner before each command. A custom terminal (`add_custom`, the cockpit's
"+") is checked only for a valid key and a non-empty command, so typing
`bash` there is the same raw shell with no opt-in.

- Files: `src/hai_surface/terminal.py`, `tests/test_terminal.py`,
  `terminals.toml` (the comment above `[terminals.shell]`).
- Rule: `add_custom_terminal` refuses an `argv[0]` whose basename is a shell
  (`sh`, `bash`, `zsh`, `dash`, `fish`, `ksh`) unless `HAI_TERMINAL_SHELL=1`,
  with the same reason the shipped entry gives. One set, `SHELLS`, used by
  both places. Anything else stays allowed: a custom command is a program
  the owner typed in, and the gate is about the one program that asks nothing.
- Done: a test adds `bash` as a custom terminal and sees `TerminalError`, then
  sets the variable and sees it accepted; `load_table` and the existing shell
  test unchanged.

## 1. One socket module for the cockpit and the orb page

`cockpit/app.js` (connect at line 1960) and `avatar/link.js` (line 510) each
hold a connect, a token-as-first-frame, a reconnect with doubling backoff
capped at 10 s, a stop on close code 1008, and a replay guard. The two have
already drifted once (the chat history bug fixed in the audit). The cockpit
serves `avatar/` as `cockpit/avatar` (a symlink), so one module is reachable
from both pages at `/gateway.js` and `/avatar/../gateway.js`.

**1a. `cockpit/gateway.js`** (new), `app.js`, `avatar/link.js`, the cockpit
and window checks that drive the socket (`cockpit/selftest.py`,
`window/*check.py`: read, not changed, unless an assertion names a symbol
that moved).

- The module exports one `createLink({ url, token, onEvent, onStatus, onOpen })`
  returning `{ connect, send, isOpen, socket }`. `send` is the one place
  that checks `readyState === OPEN` (app.js tests it in 20 places today);
  `onStatus` gets `connecting | live | offline | unauthorized` and the reason;
  `onOpen` is the page's list of asks after the token frame; the replay guard
  (`createReplayGuard` from `avatar/state.js`) runs inside `onEvent`.
- Both pages keep their own `setLink` rendering and their own `handle`; only
  the socket plumbing moves. `window.__link.socket` in link.js and
  `window.hai...` hooks the checks read keep working.
- Done: `cockpit/check.sh` and the window legs pass; `grep -c "new WebSocket"`
  over `cockpit/*.js avatar/*.js` is 2 (gateway.js and terminal.js's own
  per-pane sockets, which stay).

**1b. `app.js` cut by panel.** Its section comments already name the parts:
helpers, the impaired strip, the health light, the setup notice, the activity
stream, the run ledger, trust, replay, past coding sessions, senses, a2ui
panels and page, approvals, the compose box, which model answers, the dock's
two lines, the microphone, the socket. Each becomes `cockpit/<panel>.js`, an
ES module importing what it needs from a small `cockpit/model.js` (the
`model` and `el` objects, `$`) and registering its event kinds with the
dispatcher in `app.js`, which keeps only the model, the dispatch and the
page's startup. Existing panel files (`inbox.js`, `jobs.js`, ...) show the
house shape.

- Files: `cockpit/app.js`, new `cockpit/*.js`, `cockpit/index.html` (a module
  script needs no new tags: `app.js` imports them).
- Constraint: one section per commit, the page working after each; a section
  moves verbatim, no rewrite inside it.
- Done: `cockpit/check.sh` and `window/check.sh` pass after each commit;
  `app.js` is under 500 lines at the end; `docs/ARCHITECTURE.md`'s modules
  table names each new file.

## 2. The gateway's handler table

`gateway.py`'s `_dispatch` (line 643) is one `if/elif` over 72 branches (88 message
kinds); the principal rule is a module-level `ANY_PRINCIPAL` set plus
39 `if client.principal != COCKPIT: raise PermissionError` lines inside the
handlers they protect. A kind added without its check is open to
every token holder, and nothing enumerates the set.

**2a. The table in `gateway.py`.** A `HANDLERS: dict[str, Handler]` filled by
a decorator `@handles("dial", principal=COCKPIT)` on methods; `_dispatch`
looks the kind up, checks the kind's principal rule in one place, calls the
handler, and answers `refused`/`error` as today. `principal` takes `OWNER`
(the default, today's `owner()` rule), `COCKPIT` (the 49 stricter
ones) or `ANY` (today's `ANY_PRINCIPAL`). The per-handler `raise
PermissionError` lines go, their tests stay and still pass because the
refusal now comes from the table.

- Files: `src/hai_surface/gateway.py`, `tests/test_gateway.py`,
  `tests/test_gateway_spine.py`.
- Constraint: no handler body changes; the branch's code becomes the
  method's body unchanged. The `voice` kind has three branches on message
  shape; they become one handler that branches inside.
- Done: a property test enumerates `HANDLERS` and asserts every kind the
  cockpit sends (`grep -oh 'type: "[a-z._]*"' cockpit/*.js avatar/*.js`,
  committed as a fixture list) has a handler, and every kind with a
  `COCKPIT` rule refuses the `evals` principal; the existing 54 + spine
  tests pass unchanged.

**2b. Handlers by area.** The table lets handler groups leave `gateway.py`:
`src/hai_surface/handlers/<area>.py` (terminals, chat and voice, panels,
policy and dial, setup, shutdown) each registering into the table at import.
`Gateway` keeps connection handling, the resume, the pumps and the chat
turn.

- Files: `gateway.py`, new `src/hai_surface/handlers/*.py`, tests moved with
  their handlers.
- Done: `gateway.py` under 1,000 lines; the 2a property test still passes;
  `docs/ARCHITECTURE.md` names the package.

## 3. `terminal.py` and `hai_window.py` by job

**3a. `terminal.py`** (1,545 lines) holds four jobs: the allowlist
(`CUSTOM_KEY_RE` through `remove_custom_terminal`, lines 254 to 426), tmux
(`_tmux`, sessions, `runs_shell`, held messages, lines 534 to 795), the
session records and restore (lines 853 to 1,145), and the attachment and the
control socket (`Attachment`, `serve`, `_pump`). They become
`terminals/table.py`, `terminals/tmux.py`, `terminals/records.py` and
`terminals/serve.py`, with `terminal.py` re-exporting what `gateway.py`,
`__main__.py` and the tests import, so no caller changes in the same commit.

- Files: `src/hai_surface/terminal.py`, new `src/hai_surface/terminals/`,
  `tests/test_terminal.py` split to match.
- Done: `tests/test_terminal*.py` pass; the integration leg passes; a live
  terminal attaches after the restart (`tmux -L hai ls` shows the client).

**3b. `hai_window.py`** (2,401 lines). `main()` is one closure from line 692
to the end, so the split is by what each group of inner functions holds:
placement (`anchor*`, `follow_fullscreen`, `place_beside*`, `rescale`,
`resize_to`), pages and permissions (`make_view`, `on_permission`,
`navigation_verdict`, `token_script`, `wire`, `on_page_message`), cards
(`new_card`, `show_toast`, `show_ask`, `drop_card`, `restack`) and Cinny
(`make_cinny`, `on_cinny*`). Each becomes a class in `window/<job>.py` taking
the window and the state it reads; `main()` wires them. `music.py`, `tray.py`
and `hypr.py` already have this shape.

- Files: `window/hai_window.py`, new `window/*.py`, `tests/test_window.py`.
- Constraint: in a worktree, merged `--no-ff`; one job per commit; the pure
  functions above `main()` (lines 148 to 690) stay where the tests import them.
- Done: `window/check.sh` (all four xvfb launchers) passes; after the
  restart the orb shows, a terminal notification opens the cockpit, and the
  journal has no traceback.

## Order

S, 1a, 1b, 2a, 2b, 3a, 3b. The owner asked for 1 first; S is a one-commit
security fix that answers his question; 3b is last because it changes the
most code that runs live and gains only testability.

## Status

- 1a: done (`a760858`). `onStatus("live")` now fires before `onOpen`, so the
  cockpit's `layout` ask follows the live event; nothing reads the order.
- 2a: done (`de4fb62`). 88 kinds, 49 cockpit-only, 3 any; eleven inner
  checks stay in methods that tests or other code call directly.
- 1b: done (merge of `arch-1b`, 21 commits, from a worktree). `app.js` is 440
  lines (from 2557); the sections are `cockpit/{model,wire,dock,compose,
  answering,ledger,trust,replay,health,setup,history,library,tailnet,
  approvals,stream,senses,a2ui,microphone,header}.js`, each preloaded in
  `index.html` and routed in both selftests. Not verbatim: a `custom()`
  branch that assigned a module's own `let` moved into that module as a
  one-line call (an importer cannot assign an imported binding); the socket
  handle is `wire.js`'s exported `let`, set once by `useLink()`. The handler
  table for `app.js` was not needed: the file is under 500 lines without it.
  Gate all OK (1389 passed, 1 skipped). Intermediate commits ran only the
  cockpit leg, the preload test and `node --check`; the window and avatar
  legs ran on the first two and the last.
- 2b: done (`4f716b4`, merged `--no-ff` from a worktree). `gateway.py` is 826
  lines; the areas are `handlers/{chat,inbox,speech,models,policy,setup,
  shutdown,agents,pages,library}.py`. Handlers are module-level
  `on_<kind>(gw, ...)`, so `__main__.py` binds the inbox pumps with
  `functools.partial`; the eleven methods with inner principal checks stay on
  `Gateway`. Gate all OK (1388 passed, 1 skipped); the unit restarted clean.
- 3a: done (`a471f79`, merged `--no-ff` from a worktree). `terminal.py` is 72
  lines re-exporting 50 names; `terminals/{table,tmux,records,serve}.py` are
  218, 466, 263 and 608 lines; the tests split to match, patching the owning
  module, with the shared fixtures in `tests/support/terminal_kit.py` and
  `conftest.py`. The split surfaced a shadowed constant: `SHELLS` was defined
  twice, and `runs_shell`'s set (with `bwrap`, without `ksh`) was the one the
  custom-terminal gate used since chunk S; the gate now has its own set and
  `runs_shell`'s is `SHELL_PROGRAMS`. `STATE_DIR` and `TMUX_SOCKET` are not
  re-exported, so a stale patch on `terminal` raises instead of patching a
  dead alias. Gate all OK (1389 passed, 1 skipped); the unit restarted clean
  and the six live tmux sessions survived it.
- 3b: done (`fea8aba`, merged `--no-ff` from a worktree). `hai_window.py` is
  903 lines; `window/{placement,pages,cards,messages}.py` are 353, 289, 337
  and 252, and `window/shared.py` (613) holds `WindowState` and the pure
  helpers, re-exported by `hai_window` for the tests and `selftest.py`. The
  closure had no `nonlocal`: its shared dicts are `WindowState` fields.
  `main()` builds the four objects, assigns their cross-references as
  attributes before `show_all()`, and starts the Hyprland fullscreen thread
  after that wiring. Gate: every leg OK, 1389 passed, 1 skipped (the closing
  line was a dirty-tree FAIL on sandbox stub files under `.claude/`, not
  code). `hai-window.service` restarted clean at 10:00 on 2026-10-25. Not
  verified live: the Hyprland-only placement paths, which only the other box
  runs.
- S: done. `sh -c '...'` stays allowed: the help page documents it for pipes
  and static pages and the socket test freezes one; only a shell with no
  `-c` script (`bash`, `zsh -l`, `sh -i`) is gated.
