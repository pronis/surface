# hai-surface

HAI OS surface: the AG-UI gateway sidecar (`:18700`) translating OpenJarvis bus + chat events into AG-UI, the cockpit page, the avatar face, and its native always-on window. Contract: Spec 1 in the vault's `HAI OS Fabric Specs.md`.

Part of HAI OS — OpenJarvis (fork: EvolveJarvis) is the core; this is a sidecar, swappable behind the AG-UI contract. Build-week rules: `hai-os/RULES.md`.

## The gateway sidecar

`hai-surface` is one python process. It subscribes to OpenJarvis's event bus over
`/v1/agents/events`, relays chat turns through `/v1/chat/completions`, translates
both into AG-UI (`src/hai_surface/translate.py` is Spec 1's mapping table as
code) and serves the result on its own WebSocket.

```sh
uv sync --all-extras
uv run hai-surface
```

Configuration is the environment plus a secret store — `~/.config/hai/tokens/`,
one file per principal, named after the caller it belongs to (Spec 2 rule 5). A
connection presents its own token as an `x-hai-token`/`Authorization: Bearer`
header or as its first message; without a recognised one the socket closes 1008.
Authorization reads the *name* the token resolves to, which is what lets a rule
depend on who is calling — hai-context admits only `gateway` to its cloud
escalation lane. A box that has not re-run `install.sh` has no store, only the
pre-migration `~/.config/hai/token`; that secret loads as `gateway` and every
caller presents it, exactly as before the split.

| variable | default | |
|---|---|---|
| `HAI_TOKEN_DIR` | `~/.config/hai/tokens` | one token file per principal |
| `HAI_TOKEN_FILE` | `~/.config/hai/token` | the pre-migration shared token, read only when the store above is absent |
| `HAI_SURFACE_UPSTREAM` | `http://127.0.0.1:8000` | the OpenJarvis server |
| `HAI_SURFACE_UPSTREAM_KEY` | — | its API key, if it has one |
| `HAI_SURFACE_HOST` / `HAI_SURFACE_PORT` | `127.0.0.1` / `18700` | where the gateway listens |
| `HAI_SURFACE_AGENT_ID` | — | follow one agent instead of all |
| `HAI_SURFACE_RAW` | off | re-emit dropped telemetry as `RAW` for a debug view |
| `HAI_SURFACE_APPROVALS_SOURCE` | `poll` | `poll` or `bus` — see below |
| `HAI_SURFACE_NOTIFICATIONS_ROUTE` | `takeover` | `takeover` (the avatar is the only notification surface), `daemon` (own the name), `monitor` (shadow) or `off` (bus ignored) — see the avatar section |
| `HAI_MESSAGING_APPS` | WhatsApp, Signal, Telegram, … | comma-separated app names or web origins counted as messengers when the dock ranks notifications (`translate.importance`) |
| `HAI_SURFACE_BUDGET_POLL_S` | `30` | how often the budget is read from hai-context |
| `HAI_VOICE_TRANSCRIBE` | `../hai-voice/.venv-live/bin/python -m hai_voice --transcribe` | the speech-to-text command the dock's microphone is handed to; a relative path resolves from this repo |
| `HAI_VOICE_STREAM` | `../hai-voice/.venv-live/bin/python -m hai_voice --stream` | the long-lived sibling fed PCM live for partial transcripts, resolved the same way |
| `HAI_VOICE_DOUBLE_SHOT` | off | re-decode the finished recording with the batch engine and let its answer replace the streaming one |
| `HAI_VOICE_PREWARM` | off | keep one streaming process loaded between utterances, so its model load is not inside the next press |
| `HAI_CLAUDE_PROJECTS` | `~/.claude/projects` | where Claude Code's session logs are read from |
| `HAI_OMP_SESSIONS` | `~/.omp/agent/sessions` | where oh-my-pi's session logs are read from |
| `HAI_VAULT` | `~/Documents/vault` | the vault a note may be read from, and nowhere outside it |
| `HAI_SURFACE_DREAM_TOML` | `~/Documents/GitHub/hai-os/background/dream.toml` | the tracked defaults; the owner's dial and caps are read from and written to `dream.local.toml` beside it |
| `HAI_SURFACE_JOBS_TOML` | `~/Documents/GitHub/hai-os/background/jobs.toml` | the background runner's manifest the Background panel edits |

**Shut down after last activity.** The power button in the cockpit's header asks
once, inline, then arms a watch in the gateway (`shutdown.py`) that runs
`systemctl poweroff` once every terminal tab has been quiet for
`HAI_SHUTDOWN_IDLE_MINUTES` (default 5). That one key is read from hai-os's
`local.env` at every arm, not from this process's environment. A tab counts as
busy while its agent is working, while it waits on a question or a permission
prompt, and while its pane is drawing; any busy tab restarts the clock. A click
while armed cancels it, and an armed watch survives a gateway restart.

**Shut down HAI OS.** The square button beside it in the header asks first, then the
cockpit's `stack.down` frame makes the gateway run `haictl down` in a transient user
unit (`stack.py`, after a 2 s pause so the answer gets out): the window, the cockpit,
this gateway and the background jobs stop, and the terminals close (each is remembered
and reopens resumed when a cockpit next connects). Only the cockpit's principal may ask.
Start it again with `haictl up` in a terminal or at the next login; there is no launcher
icon. `HAI_STACK_DOWN_CLI` replaces the whole command (the tests' stand-in).

**Today's budget is a fourth feed.** Every `HAI_SURFACE_BUDGET_POLL_S` seconds
the sidecar GETs hai-context's `/v1/tokens/spent` and `/v1/cloud/ledger` on
`:18701`, with the same shared local token, and folds both into `/budget` in the
gateway's state — so a client that reconnects sees the current number instead of
having missed the frame that carried it. The owner's trust dial is not on either
endpoint: it is read from `dream.toml`, and its daily-token allowance comes from
a copy of hai-os's `TRUST_TABLE` (a sidecar may not import hai-os). Spend past
0.8 of that allowance reports `mode: "terse"`, past all of it `"blocked"`. An
unreadable `dream.toml`, or hai-context being down, leaves the dial and the mode
`null` and retries — never a guessed zero.

**Approvals have two sources behind that one flag.** `poll` GETs
`/v1/approvals/pending` every couple of seconds and diffs it into the same
`approval_requested`/`approval_resolved` shape a bus frame carries; `bus`
trusts those two types to already be arriving over the existing
`/v1/agents/events` connection. `poll` is the default and, today, the only one
that works: `ws_bridge` forwards a fixed event-type whitelist over that
WebSocket, and approvals are not in it yet, so `bus` sees nothing until that
whitelist changes upstream. Either way an approval **answer** is not an
AG-UI event — the gateway POSTs the client's decision straight to
`/v1/approvals/{id}/approve` or `/deny`, the same REST every other approvals
UI uses.

**The snapshot is the truth, the stream is an optimization.** Every client gets
`STATE_SNAPSHOT` + `MESSAGES_SNAPSHOT` on connect and on reconnect, and a client
that falls behind is resnapshotted rather than replayed — so a dropped event
costs latency and nothing else. A client can ask for the same with
`{"type":"resync"}`, and starts a chat turn with
`{"type":"chat","messages":[…]}`.

The two snapshots carry the state and the transcript, but not the activity
stream: those rows are drawn from the events themselves, so a page that reloads
— a window restart, or the cockpit's first open, does — came back to an empty panel. The last 400 feed events are kept
alongside the snapshots and sent after them, marked `"replay": true` so a body
draws them without re-firing the cue or the toast it already fired. Voice,
layout and terminal frames are left out: they are a live exchange with the one
client that asked.

A client needs to send no `model`: the engine's `/v1/chat/completions` lists it
as required and 422s without one, but routes by its own backend configuration
and never reads the value, so `sources.CHAT_MODEL` fills it in. A client that
does name a model keeps it. The 422 is invisible from the page — the compose
box clears and no reply ever arrives — so the symptom of missing it is a Talk
box that looks like it is sending nothing at all.

## The cockpit page

`cockpit/` is one static page — no build step, no dependency — served from any
static root and pointed at the gateway. Eleven surfaces, all fed by the same
socket. Which surfaces are on screen, and where, is a JSON document too, not
CSS — the shape, the storage path, every placement rule and how the owner
rearranges it from edit mode are `cockpit/LAYOUT.md`.

* **activity** — runs, steps and tool calls, each tool row growing in place from
  its arguments to its truncated result;
* **run ledger** — one row per run, with the duration, tokens and cost that
  arrive on `RUN_FINISHED.result`, and a total. Runs the engine never sees are
  read off each lane's own record by `runs.py`: coding-lane agent runs, research
  questions and background jobs, a run a job started named "(via <job>)";
* **impaired strip** (R12) — every `impaired.*` key of the state, plus every
  part of D5's `machine/doctor/last.json` that is `wired:false` or not ok, in one
  strip. Nothing degrades silently: a dropped socket is a chip on it too;
* **setup banner** — the other question the strip does not answer: whether
  `install.sh` ever finished on this box. hai-os grades its own six steps off
  disk (`machine/install/setup_state.py`, spawned by `src/hai_surface/setup.py`
  the way the research tab spawns hai-research) and the banner names each step
  that is short, with a button that re-runs the installer in the terminal's
  `install` launcher. An existing engine config is one the installer never
  edits, so each key it lacks is a tick box instead: **Add ticked** sends
  `setup.apply` (cockpit principal only), hai-os's
  `machine/install/engine_config.py` adds exactly those keys and restarts
  `hai-gateway`, and the card shows what was added. Hidden while the check has not answered, and the model
  backend — the seventh step `install.sh` never spends 2.9 GB on — is named
  with its own command rather than counted against the box;
* **approvals** (R1) — a card per `approval.requested`, Approve/Deny sending
  `{"type":"approval","id":…,"decision":…}` so the *gateway* POSTs
  `/v1/approvals/{id}/approve|deny`. The page never holds the upstream key;
* **senses feed** (Spec 2) — one row per ingested sense event: source, kind,
  urgency, the decision it drove and why;
* **a2ui panels** (`CUSTOM {name:"a2ui.panel"}`) — a small local model's
  research-note cards, a heading plus claims, each UNVERIFIED one flagged as
  such;
* **a2ui page** (`CUSTOM {name:"a2ui.page"}`) — a whole custom dashboard the
  same kind of model authors, rewrites wholesale, and can read back unchanged —
  the panel format scaled from a card to a page. Format, catalog and the
  graceful-degradation contract are `cockpit/PAGE_FORMAT.md`;
* **coder** — a goal, a repository and a check, handed to hai-os's coding lane
  (`background/coder.py --goal`, spawned by `src/hai_surface/coding.py`). Opus
  plans it, each task runs on the tier the plan names, and what is kept lands on
  a branch of its own, `hai-coder/<run>`, never in the checkout. Only the
  cockpit's own token may start a run; the panel lists the last ten runs'
  results. The whole lane is hai-os `docs/coding-lane.md`;
* **terminal** — a real PTY on the gateway's `/terminal` path, in the coding
  mode. Its buttons are `terminals.toml`, announced on connect; there is no
  field to type a command that is not on the allowlist. The table is Claude
  Code, omp as the owner runs it, omp through hai-context (metered), the
  doctor, `haictl status` and the smoke test — so the agent this system is
  built with starts from the page rather than from somewhere else. A second row
  under the buttons is where the next launcher starts: the path, the way back,
  and one button per directory below it, walked one hop at a time and pinned
  under `$HOME` by the gateway. Each running terminal is a tab named by the
  task its agent is on, with a dot for what the agent is doing: teal while it
  works, amber while it waits on the owner (a permission or a question), green
  once it is done. Claude Code's hooks and omp's `omp_state_hook.js` write that
  state (`machine/policy/pane_state.sh`); other launchers show no dot. The
  mouse works as in a desktop terminal. The wheel scrolls: a program that asked
  for the mouse (Claude Code's fullscreen view) gets the wheel itself, and on
  the normal screen tmux scrolls the history, which any key leaves. A drag
  copies to the desktop clipboard, not to a tmux buffer: tmux passes the copy
  up to the page as OSC 52, and `cockpit/terminal.js` writes it to the
  clipboard. Shift+drag selects in the page itself, Ctrl+Shift+C copies that
  selection and Ctrl+Shift+V pastes text. Every pane is started with the
  desktop's `DISPLAY` and `XAUTHORITY`, read from the user manager when the
  pane starts, so Claude Code's own Ctrl+V finds an image on the clipboard. The
  pane runs as the owner's user and could already read `~/.Xauthority`, so
  this adds no reach. A middle click pastes the clipboard (WebKitGTK pastes the
  clipboard there, not X's primary selection); a right click never pastes
  into a pane. Stopping
  the tab on screen shows the one beside it;
* **session replay** (R8) — the logged event sequence for an auto-picked
  session, Load fetches it and the scrubber walks it;
* **past sessions** — every coding session this box has left behind, both
  agents, by when each was last used or, with the button beside the count, by
  when it started: title (the agent's own, or the first prompt when it
  never wrote one), project, size and when. Picking one reads it
  over the socket and opens it in the reader, with what the session cost
  according to its own log — replies, tokens, the price where the provider
  quoted one, thinking time, tool calls, failures;
* **trust** — `state.budget`, as the gateway's poll of hai-context puts it
  there: the dial with the current position lit, today's tokens as one bar
  over the dial's allowance with the soft line marked (warn past it, bad at
  `blocked`), the cloud spend today and this month or "no cloud route", what the
  coder lane's runs cost, what the owner's own sessions would cost, and the day
  it counts (in the panel's heading). The page fetches nothing itself.
  Clicking a position writes the dial and its caps, then sets the engine's four
  approval bars to that position's values (`dial.BARS`), so the dial moves what
  the agents may run as well as what they may spend. Only the cockpit principal
  may turn it or set a cap. A bar the engine refuses is named on the mode line
  until the next clean click (D.57).

  Three figures, because this box pays for AI in three unrelated ways, and two
  of them are the day's budget. The **cloud** figure is what crossed
  hai-context's egress fence, which is the only money a refusal can act on. The
  **runs** figure is what the composition spent driving agents itself: the coder
  lane and the bench arms, each run recorded by `background/coder.py` as it ends
  and read back by `agent_spend.run_totals`. Since D.43 an `omp` tier reaches its
  model through hai-context, so that money is a fenced row too — the same spend
  seen from the lane's side. The headline adds the two without counting that
  overlap twice: the fenced figure plus only the runs no ledger row holds (an
  arm that ran before D.43 called its provider directly). A `claude` tier runs on
  the subscription and is never money anywhere in the panel (D.55). The runs line prints only that part, prefixed `+`, so
  cloud plus runs is the headline; the lane's full cost is on its hover. Printed
  in full, the omp runs showed twice at two prices — OpenRouter's bill in the
  cloud line, omp's own estimate in the runs line (2026-09-27: $1.21 against
  $1.84 for the same calls). The **agents** figure is the owner's own interactive Claude Code, which
  reaches Anthropic directly on his subscription: `agent_spend.py` reads its
  transcripts and prices the tokens at list API rates. That one is the size of
  the work, not an invoice, not a cap and not part of the day's budget; the word
  `uncapped` (with the whole caveat on hover) says so.

  So the headline is wider than what hai-context enforces, and the bar's
  `normal`/`terse`/`blocked` word with it. That is deliberate and goes one way
  only: a number read off a file on disk is shown to the owner, never allowed to
  refuse a call (D.48).
* **background** — hai-os's background jobs (`jobs.py`): one row per job in
  `background/jobs.toml` with an on/off switch, its gates as chips, its
  cadence floor and its last pass from `jobs_status.json`, plus the dream
  tick's away-minutes, spec-search cadence and wrap timeout. `jobs` reads them
  and `jobs.save` edits one key in place, both answered only to the asker;
  `repo` and `entrypoint` are not editable from the page. The runner picks a
  change up on its next pass.
* **agent gate** — what the metered coding terminal (`omp-hai`) is judged
  against before any tool call runs, read from the engine's `GET /v1/policy`:
  the `autonomous` approval bar as a dial, which command classes that lets run
  unasked, and every remembered always-allow or always-deny rule. `policy`
  reads it; `policy.bar` and `policy.rule` change it (a bar change or a removal
  takes two clicks), and each answers only to the asker with `policy.read`.
  A bar change is live at once and written into `~/.openjarvis/config.toml`;
  the bar is shared by every autonomous lane, not only this terminal. Only a
  socket authenticated with the cockpit's own token may write, because the
  terminal's child holds the surface token and can open this socket too, and
  the engine refuses the write from any principal its
  `security.policy_write_principals` does not name.

**The model menu** sits in the header, beside the face, because the choice is
the box's rather than one panel's: a turn typed in the cockpit and a turn spoken
at the orb go to whatever it names. It lists two different things. A *local*
entry is one of the GGUFs in `~/Documents/models` (`HAI_MODELS_DIR`); picking
one writes `LLAMA_MODEL` into `hai-llama-server.service`'s drop-in and restarts
the unit, because `llama-server` loads a single model at startup and ignores the
`model` a chat body names. A *cloud* entry is one of hai-context's pinned
escalation purposes, listed from the cloud ledger the trust poll already reads
and shown as off, with the reason, when the lane has no key or the box is in
privacy mode; picking one sends the next turns through that lane — the fence,
the ledger and the egress announcement all still apply, but the engine's agent
loop, tools and memory tiers do not, since that lane answers the thread
directly. The pick lives on the gateway (`models` reads the menu,
`model.select` changes it, both the cockpit principal's alone, and a restart
falls back to local).

**The GPU dot** sits just left of the model menu and shows what the NVIDIA card
is doing, read from sysfs and `/proc` (`gpu.py`) and never from the card: opening
`/dev/nvidia*`, NVML or `nvidia-smi` would wake a suspended card, and keeping it
asleep is the point. Near-invisible grey is the card off (runtime-suspended, or
no card); steady teal is on with nothing working; a pulsing teal dot is the
local model generating (llama-server's own `/props` then `/slots` on its backend
port, only while its unit is active, never the socket-activated port); amber is
some other process holding the card. Hover lists how
long the card has been on and each holder by name and pid, and the dot's
`aria-label` carries the same text. The gateway polls every 2 s and pushes a
`gpu.state` frame to cockpit sockets only when it changes.

**The reader** is one overlay, shared by the three things you read rather than
watch: a past coding session, a logged gateway run, and a vault note clicked on
the board. It is translucent and sits over the page it was opened from, so
closing it puts you back exactly where you were — reading a note costs you
neither the dashboard nor a second application over your screen. A note is
rendered here rather than handed to `obsidian://`, which stays on the header as
*Open in Obsidian* for when you actually mean to edit it. Note text and
transcript turns cross the authenticated socket and are sent only to the client
that asked: they are in neither `snapshot.json`, which is served without a
token, nor the session log, which anyone who can open the page can replay.

**The dock** is the header: the avatar, one line saying what the box is doing
right now, one saying the last thing it said, and the only compose box on the
page. It carries no `data-modes`, so every layout keeps it — you can type a
sentence, switch to the board, and finish it there. The Talk panel is the
history of that conversation rather than a second copy of the entry point.

Sending a turn streams the reply into activity — `cockpit/check.sh` drives it
too. **Enter sends, Shift+Enter breaks the line.** It is a `<textarea>`, and a
textarea in a form never submits on Enter by itself: the browser inserts a
newline, which left the Send button as the only way to send anything.

*What it is doing* is derived, not reported: `RUN_STARTED`, `STEP_STARTED` and
`TOOL_CALL_START` push onto a stack and their finishes pop it, so the line shows
the innermost thing running — a step name, a tool name — with no component
having to announce itself. *What it said* is `TEXT_MESSAGE_*`, plus the
`CUSTOM {name:"notification"}` events the engine already emitted and the page
used to drop on the floor.

**Talk** is the microphone beside Send. The page captures the microphone,
downsamples to 16 kHz mono, and streams each captured block over the socket it
already holds as `{"type":"voice", rate, chunk}` — same token, same trust
boundary, no second port — then closes the utterance with
`{"type":"voice", end:true}`. While a chunk is arriving the gateway also feeds
it to a second, long-lived `hai-voice` process (`HAI_VOICE_STREAM`), whose
growing hypothesis comes back as `voice.partial` so the words appear while the
owner is still speaking; if that process cannot start, partials just never
arrive and the recording continues normally. `end` closes that process's
stdin, which is how the streaming protocol says an utterance ended: it pads the
tail, decodes it and prints its own closing line, and that line is the
`voice.transcript` — the streaming model matches the batch engines on English,
so a second decode of the same audio bought nothing but a wait. Set
`HAI_VOICE_DOUBLE_SHOT` to buy it back: the one-shot CLI
(`HAI_VOICE_TRANSCRIBE`) is then run over everything recorded and its answer
replaces the streamed one. That is the setting to turn on for a language the
streaming model does not have, which is every language but English. It is also
the automatic fallback whenever the streaming process never started or never
reached its closing line, so a transcript still arrives when the stream dies.

Both answer **only the connection that recorded them**: a transcript
is a draft in one person's input box, so neither is broadcast, applied to the
shared state, or written to the session log where anyone opening the cockpit
could replay it. It lands in the compose box and waits — pressing send is
still a decision. The recording itself never touches disk in the streaming
process, and the accurate pass writes it to a 0700 temp directory only because
a decoder needs a seekable file, deleted in a `finally` whether the
transcription worked or not.

**F10 toggles the recording**, on the cockpit and on the always-on window
both, so talking to the box never needs the pointer. A key only reaches the
page that has focus, though, and the useful version of this key is the one that
works with something else in front — that is a compositor binding, not
JavaScript. `python -m hai_surface --voice-toggle` is what such a binding runs:
it connects to the gateway already listening, asks it to toggle, and exits. The
gateway relays the press to every attached page, and a page answers it only
while it is visible, so a cockpit forgotten in a background tab does not start
recording the room alongside the window in front.

On Hyprland the always-on window makes that binding itself when it starts, so
there is nothing to install: it asks the compositor to run
`window/hai-voice-toggle` on the key, and asks again after every configuration
reload, because a reload drops each binding that is not written in a config
file. The key is `HAI_VOICE_KEY` (or `--voice-key`), `F10` unless set, in
Hyprland's own spelling (`SUPER + F10`); set it empty and the window binds
nothing.

On KDE it is `window/hai-voice-toggle.desktop`, which carries the key in its
own `X-KDE-Shortcuts` field:

```sh
cp window/hai-voice-toggle.desktop ~/.local/share/applications/
kbuildsycoca5   # kbuildsycoca6 on Plasma 6
```

Note what a *global* F10 costs: the compositor takes that key from every other
application, and in a GTK app F10 opens the menubar. Change it to `Meta+F10`
(the KDE field) or `SUPER + F10` (`HAI_VOICE_KEY`) if that trade is the wrong
way round.

**Modes.** The same sections, five pages of one layout document
(`cockpit/LAYOUT.md`): *Home* (the Morning page, below), *Setup* (background
jobs, gateway, model, run ledger, audit, gate), *Coding* (terminal, activity,
history, trust), *Research* (research, memory, knowledge, vault) and *Cockpit*
(talk, approvals, calls and the rest of the live feed). The snapshot tiles that
used to make up a *Board* page ship on no page; any of them can be added back
from edit mode. Keys `1`–`5` or the header strip switch; `⌘K`/`Ctrl-K` opens a palette
of the modes and the surfaces, and picking a surface jumps to a mode that shows
it. A section outside the current mode is `hidden`, never removed, so the socket
keeps filling it. The choice persists in `localStorage` (`hai.mode`). A
`?mode=<name>` query parameter overrides the stored choice for that one load and
is then remembered like a click; an unknown name falls back to what's stored.

**Morning.** The page for sitting down to the day: a clock inside a ring that
draws the music playing, a greeting, one line about the mail that arrived since
last night, a music deck, and the mail itself. The first time the cockpit opens
before noon it lands here (`hai.dawn` in `localStorage` holds the day) and runs
its wake sequence — the ring sweeps in, the greeting types itself, the mail lands
line by line and the music fades up. Click the clock to run it again. The ring
sits right of centre with the day's quote on its left and the three drawer
handles (Prospects, News, Calendar) beside it; it takes the largest radius the
panel's width and height allow, its stage is no taller than the ring itself, and
the greeting, links and direction sit right under it, the whole block centred
under the heading. The evening's reflection and journal take their room from
the ring, which shrinks to fit. With no music playing the ring repaints 20 times
a second, every frame while music plays or the sequence sweeps in. The music
follows the page: Coding and Research switch to their own playlists
(`cockpit/music/`: the nexus prototype's tracks under the Pixabay licence, and
Kevin MacLeod's from incompetech.com under CC BY 4.0).

Mail is read off Thunderbird's own offline store (`src/hai_surface/morning.py`,
DECISIONS D.70), read-only and with no credential. Two things to know:
- Only accounts Thunderbird keeps offline appear. To add one, open its account
  settings in Thunderbird, then *Synchronization & Storage*, and turn on *Keep
  messages for this account on this computer*. The panel names any account
  that is missing.
- Mail is as fresh as Thunderbird's last fetch. Past three hours the brief says
  how old it is.

The profile is the one whose `prefs.js` Thunderbird wrote last;
`HAI_THUNDERBIRD_PROFILE` names another. The greeting uses `HAI_OWNER_NAME`;
put it in `~/.config/hai/surface.env` (read by `hai-surface.service`), then
restart the service:

```sh
echo 'HAI_OWNER_NAME=YourName' >> ~/.config/hai/surface.env
systemctl --user daemon-reload && systemctl --user restart hai-surface
```

Only the cockpit's own socket may read the mail: a coding agent holds the
`surface` token and is refused.

**Agenda and weather.** The panel under the mail lists today's events from
Thunderbird's calendar cache (`src/hai_surface/agenda.py`; recurring events
included), then the open `- [ ]` lines of a task note dated `@YYYY-MM-DD`
today or earlier. The note is `HAI_TASKS_FILE`. A weather line sits under the
date, from Open-Meteo (`src/hai_surface/weather.py`, no key, refreshed every
half hour). It is sent only the coordinates in `HAI_WEATHER_LAT` and
`HAI_WEATHER_LON`; leave them unset and nothing is fetched. All three go in
`~/.config/hai/surface.env`, followed by a restart of `hai-surface`:

```sh
printf '%s\n' 'HAI_TASKS_FILE=~/notes/Tasks.md' 'HAI_WEATHER_LAT=50.85' 'HAI_WEATHER_LON=4.35' \
  >> ~/.config/hai/surface.env
```

**The briefing.** Under the greeting the local model writes three to six
sentences of direction for the day, and the page shows a quote left of the clock
(`src/hai_surface/brief.py`). The model is the local one (`hai-local`, Nemotron
Nano behind llama-server), reached through hai-context as the `surface`
principal and never with an escalation header, so it cannot reach a paid model
or cost anything. It is grounded in the Markdown files named in
`HAI_BRIEF_FILES` (paths separated by `:`, `~` expanded, each cut to 6000
characters, a missing one skipped and named; never sent whole: the section under
a priority heading passes as written and every other section is its own call,
skipping those named in `HAI_BRIEF_SKIP_SECTIONS`, comma-separated, `Backlog` by
default), yesterday's commits and desk time
and the night's mail count; that text is sent as delimited data, never as
instructions, and never logged. Both texts are told the date and whether it is
a workday or a weekend day. On a weekend day the model is told the owner is not
expected to work: it leads with rest and the owner's own life, and names work
only if the owner set it for that day. The weekend is Saturday and Sunday
unless `HAI_WEEKEND_DAYS` lists other ISO weekday numbers (Monday is 1), for
example `HAI_WEEKEND_DAYS=5,6`. The quote is not the model's: it is picked by
date from `src/hai_surface/quotes.json`, public-domain wording only (Long's
Marcus Aurelius and Epictetus, Gummere's Seneca, Thoreau, Emerson). In the
evening the same model writes a short reflection on the day above the journal
box; saving the journal writes it into a new note as its own section, `##
Reflection #llmwritten`, between *The day* and *Journal*. The evening's Work
list is one local-model summary per repository committed to that day; the
summaries are written by the `work-summary` background job, its start time and
frequency set in the Background panel. Each text is written
once per day and cached in `~/.local/state/hai/brief/YYYY-MM-DD.json`
(`XDG_STATE_HOME` respected); the page shows "Thinking about today…" meanwhile
(about ten seconds on this box once the model is loaded), one plain line when
the model could not answer, and a small ↻ to write it again. Only the cockpit's
socket may ask for it, since the files are private.

```sh
echo 'HAI_BRIEF_FILES=~/path/to/Focus.md:~/path/to/Plan.md' >> ~/.config/hai/surface.env
systemctl --user restart hai-surface
```

**Important mail first.** The same local model sorts the mail panel: it is
shown the newest fourteen messages as numbered sender and subject lines, and
the numbers it answers with (at most four) are listed first, under *Important*.
Only numbers are read from its answer, so a message written to steer the model
can at most change the order. The ranking is cached in
`~/.local/state/hai/brief/mail.json` against the list it was made from, so the
model runs again only when new mail arrives; until it answers, or when it
cannot, the panel stays newest first. While a conversation in the Inbox waits
for an answer, two toggles at the top of the panel show the mail, the threads
*Waiting on you*, or both; the choice is kept in the page's local storage. The
night's count ("2 new since last night") heads the note under the list.

**The drawer beside the clock.** Three buttons right of the clock, Prospects,
News and Calendar, open the side drawer on that tab; pressing the one already
showing closes it. The quote gives the drawer its room while it is open.

**Personal mail before the rest.** Each message also carries `personal`, read
off its headers with no model (`morning.personal`): 2 for a person writing to
three people or fewer, 1 for a thread to more, 0 for anything with a
`List-Id`/`List-Unsubscribe`, a `Precedence: bulk` or `Auto-Submitted` header,
or a no-reply sender. It also carries `urgent` (`morning.urgent`): true for an
`Importance: high`, an `X-Priority` of 1 or 2, a `Priority: urgent`, or a
subject naming a deadline, an overdue bill or a security alert (`URGENT_WORDS`,
English and French). The model is shown both beside each line and told to put
direct and urgent mail first; under its picks, the panel orders *Since last
night* and *Earlier* by `personal` plus one if urgent. Headers and subjects are
the sender's claim, so both only order the list, they never hide a message.

**The music.** The deck at the foot of the clock plays the page's track; the
play button in the header, left of the power button, is the same control and
is there on every page. While the box is talking it turns into the orb's stop
square and sends `voice.hush`; the music comes back on its own once the voice
ends. Inside the window the window process plays it, not the
page (`window/music.py`, a GStreamer playbin): closing the cockpit to the orb
with a right click or Escape loads another page, which would end any sound the
cockpit page owned. It keeps playing through that, follows PipeWire to whatever
output is current when headphones leave for another device, and restarts the
track where it was if the output fails mid-play. The ring under the clock is
drawn from the player's spectrum. In a plain browser the page plays the track
itself.

**The evening.** From 17:00 the same page turns to the end of the day
(`src/hai_surface/day.py`): the ring goes violet, the music changes, the mail
panel becomes *The day* — commits made today in every repository under the
code root (by the checkout's own `user.email`, or by any email listed
comma-separated in `HAI_GIT_AUTHORS` when the owner commits under several, one
per box), time at the desk and the applications it went to (from
ActivityWatch, when it runs), the Brave tabs that held the most time (the window
title ActivityWatch records is the active tab's) and the sites visited most (a
copy of Brave's History, or the file `HAI_BRAVE_HISTORY` names), and the coding
and research runs — and a box asks
how the day was. *Save to journal* writes `YYYY-MM-DD.md` into
`HAI_JOURNAL_DIR`: the first save of a day writes the day's summary and the
entry, later saves add under their own time heading, and nothing already in the
note is replaced. Without `HAI_JOURNAL_DIR` the journal is off and the page says
so. The code root is the directory hai-os is checked out in; `HAI_CODE_ROOT`
names another.

**Memory today.** In the evening the agenda panel becomes a review of the
engine's fact store (`src/hai_surface/facts.py`), because every fact is recalled
into every prompt and a 4B local model pays for each one. It lists the facts
remembered since local midnight, the size each adds, and the store's total
facts and characters. Each fact carries a suggestion, preticked, from plain
rules: a near-duplicate of an older fact, longer than 280 characters, wording
that reads as transient (today, tomorrow, a date), or an automatic fact of
under four words. *Archive selected* moves the ticked facts, as they came plus
`archived_at`, to `memory_facts.archive.jsonl` beside the store, which the
engine never recalls; nothing moves without that click. Gateway kinds
`memory.review` and `memory.archive` (`restore: true` moves them back) are the
cockpit's alone and take the engine's lock. The page has no restore button yet.
A row above the list opens SOUL.md, USER.md, CLAUDE.md, the whole fact store and
the memory doc in the same reader and editor the avatar's library uses; any
button carrying `data-doc="<library id>"` opens that file the same way.

```sh
echo 'HAI_JOURNAL_DIR=~/Documents/Notes/Daily Journal' >> ~/.config/hai/surface.env
systemctl --user restart hai-surface
```

`localStorage` key `hai.phase` set to `dawn` or `dusk` pins the page to one
half whatever the hour.

**Design system.** `cockpit/style.css` opens with one `:root` token block and
every rule below it draws from that block, so the page's look is set in one
place. The palette is the avatar ring's own state hues (`avatar/body.js`):
teal for idle and listening, violet for thinking, amber for working, green,
red and blue for the success, warning and uncertainty cues, each as an RGB
channel triple (`--teal`, `--amber`, …) so a rule can set its own alpha, with
`--ok`/`--warn`/`--bad`/`--accent` resolved from them. Depth is layered
translucent panels (`--layer-1..3`) over the HUD grid with a single hairline
(`--hair`) for every edge, never a drop shadow. Glow (`--live`, `--live-warn`,
`--live-bad`) is spent only on values that are live right now: the link dot,
the lit dial stop, the spend bar, a hot count, a running run. Type is the
system mono stack with tabular figures everywhere (`--num`), six sizes
(`--fs-0..5`). Motion is one duration under 200 ms (`--t`) for value changes
and mode switches, and `prefers-reduced-motion: reduce` turns all of it off.
The design target is 1440x900; under 1100px the side column narrows so Setup
still reads at 1024 on a laptop.

`hai-cockpit.service` serves this on `:18704` under `hai.target`. By hand, same
directory and same port — never `8080`, which is the port OpenJarvis's engine
registry probes for `mlx`:

```sh
python3 -m http.server 18704 --bind 127.0.0.1 --directory cockpit
# then http://127.0.0.1:18704/?token=<the shared token>
```

`?gw=` overrides the gateway (`ws://127.0.0.1:18700`), `?doctor=` the doctor
report URL (`doctor/last.json`, absent is fine), `?token=` is stored in
`localStorage` and dropped from the URL — a browser cannot put the shared token
in a header, so it goes as the socket's first frame.

`cockpit/check.sh` is the gate: it serves the page against a stdlib WebSocket
carrying the real `Translator` output for fake bus frames, drives
chrome-headless-shell over CDP, asserts the ten surfaces, clicks Approve for
real and checks the POST arrived.

## The avatar

`avatar/` is the code-built layered body (`avatar/BODY-PLAN.md`): one canvas,
six layers, no external assets, drawn procedurally so it renders even with no
generated art. It carries the same contract as the Rive body in `avatar/rive/`
— `setAvatarState`/`fireCue`/`setViseme`/`setGaze` and a `window.__avatar`
diagnostics object — and `avatar/state.js` maps AG-UI events to those calls
for either body. `avatar/index.html` is the standalone page (for the native
window); the cockpit embeds `avatar/body.js` directly (reached from
`cockpit/` through the `cockpit/avatar` symlink) and feeds its own socket
events through `state.js` next to the badge that mirrors `state.avatar.mode`.
`avatar/check.sh` is its gate, same shape as `avatar/rive/check.sh`.

A `CUSTOM {name:"notification"}` event (translate.py, from a bus `notification`
frame carrying freedesktop's `app_name`/`summary`/`body`/`urgency`) shows as an
on-screen toast in `avatar/index.html` until it auto-dismisses, and drives the
avatar to fire an acknowledging cue. HAI OS's own notices arrive as a `notify`
message on this socket (`{"type":"notify","summary","body","urgency","app_name"}`,
sent by hai-os's `machine/notify.py` and `machine/policy/omp_hook.js`), whatever
the route. Every other application's notification reaches the avatar through the
desktop bus, by the route `HAI_SURFACE_NOTIFICATIONS_ROUTE` picks.

Each notification carries an `importance` from 0 to 3, set by rule in
`translate.importance` without a model: a critical one or a message sent to you
alone is 3, a message in a group chat 2 (the body starts with its sender,
`Ana: …`), anything else 1, one its sender marked low 0. A messenger is
recognised by its app name or, for a web app such as WhatsApp in Brave, by the
site the browser writes above the text. The cockpit's orange line under the face
keeps the highest-ranked notice of the last twelve hours not yet seen rather
than the newest, so a direct message is still there after a build finishes; once
its activity row dims it gives the line to the next one down. The activity panel
lists every one. A `notify` sent over the socket (`machine/notify.py`) gets its
`terminal` the way a bus caller does: the gateway finds the sending process by
its TCP port in `/proc/net` and walks it to its pane, never trusting the message.

The closed window has the same orange line under the orb, holding the
highest-ranked notice you have not seen. It clears when the cockpit comes on
screen (the page sends `notification.seen`), for one notice when you click
it, and for one its app takes back: the daemon turns an app's
`CloseNotification` into `notification.seen` with that notice's `id`. In the
activity panel a notice dims on that `id` or click `key`, and on its terminal
coming on screen (`terminal.js` names the shown tab on `#terminal-screen`);
the page-wide `before` dims nothing there. A popup card stays twelve seconds. Clicking a card, or the orb's line,
opens the app that sent it: the daemon advertises the `actions` capability, so
an app hands over its `default` action, and the click sends back that
action's `ActionInvoked` signal (`dbus_daemon.invoke_default`). The app decides
what that means: a browser raises the tab, a messenger its chat. Only the
cockpit's own token may clear or click (`gateway.notice_seen`). The click
reaches the app only when this process owns the notifications name, which is
the case on the default `takeover` route.

The default, `takeover`, makes the avatar the only place notifications show,
on whatever desktop this runs on. `hai_surface.dbus_daemon` asks for
`org.freedesktop.Notifications`; where nothing holds it (dunst stopped, a bare
compositor) it wins and answers every `Notify` itself. Where the desktop's own
shell holds the name and never allows replacement, the bus is watched instead
(`hai_surface.dbus_notify`) and the holder's popups are switched off without
taking the name from it. How to switch them off depends on the holder, looked
up by its process name in `SILENCERS` (`dbus_daemon.py`); the command that
undoes it is written to `~/.local/state/hai-surface/silenced.json`, and
`hai-surface.service`'s ExecStopPost (`hai-surface --restore-notifications`)
runs it on every stop, a crash included, so the desktop pops again whenever
HAI OS is down. The one entry today is the Omarchy shell (quickshell): it keeps
the name for its whole lifetime but answers `Notify` headlessly once its
`omarchy.notifications` plugin is off. A holder with no entry — Plasma's
plasmashell, for one — is logged and keeps popping beside the avatar; adding
its pair of commands to `SILENCERS` is the whole port.

`daemon` and `monitor` are the two halves alone; `off` ignores the bus, leaving
HAI OS's own notices as the avatar's only toasts.

A notification sent from inside a cockpit terminal leads back to that terminal.
On route 1 the daemon asks the bus which process sent the call
(`GetConnectionUnixProcessID`) and walks that pid's parents until one of them is
a tmux pane of a cockpit session, so a hook's `notify-send` — a grandchild of
the program in the pane — is traced as well as the program itself. The session
name rides the frame as `terminal`, and because it is read off the process tree
rather than off anything the notification says, a notification cannot point a
click at a terminal it did not come from. Clicking the card beside the orb opens
the cockpit at `?terminal=<session>` (`window/hai_window.py`), and
`cockpit/terminal.js` brings the mode carrying the terminal panel forward and
selects that tab; a notice row in the activity stream takes the same way in
through `window.openTerminal(name)`. Route 2 sees no sender pid, so a
notification watched on the bus carries no terminal and its card stays inert.

Both bodies run on that one module. `avatar/rive/index.html` (Blueprint slot 9)
calls the same `attachAvatarBridge()`, so the cockpit socket, the native window
and a scripted `?events=` sequence drive the Rive body and the blob face
identically; it composites `mouth.riv` as a second Rive instance over the body's
mouth so `setViseme(n)` reaches a real `numViseme` input today, and when the
`.riv` is missing it falls back to the blob face itself rather than a placeholder
line. The authored body — the one thing an agent cannot build, since exporting a
`.riv` needs the Rive editor — is contracted in `avatar/rive/README.md`.

## The always-on window

`window/hai_window.py` is the frame the avatar lives in on the desktop: one
GTK3 window holding one WebKit2 view on `avatar/index.html`, undecorated, off
the taskbar, always on top, anchored `--margin` in from the top-right corner of
a monitor's work area, and transparent wherever the toolkit allows — an RGBA
visual when a compositor is running, plus a transparent WebKit background, so
the page's own `background: transparent` reaches the desktop.

Transparent is not the same as invisible, and on a compositor that blurs what
shows through a window it is very nearly the opposite. Hyprland fills every
see-through pixel with a blurred, brightened copy of the desktop behind it, and
at Omarchy's settings (`decoration.blur` size 8, passes 3, brightness 1.4) the
result is a flat milky slab — the avatar reads as a grey square with an orb in
the middle rather than as an orb. `hypr.no_blur()` opts the window class out
before the window is shown. It has to be a *window rule*: `set_prop` accepts a
`noblur`/`no_blur` name without complaining and does nothing with either, and a
rule carrying any field Hyprland does not recognise is dropped whole, silently,
so that rule sets `no_blur` and nothing else.

```sh
python3 -m http.server 18704 --bind 127.0.0.1 --directory cockpit &
python3 window/hai_window.py --url http://127.0.0.1:18704/avatar/index.html
```

`cockpit/avatar` is a symlink to `../avatar`, so the cockpit's own root serves
the avatar too — one server, and the same one `hai-cockpit.service` runs. That
is also where the cockpit URL comes from when `--cockpit-url` is not given:
the cockpit is the server **root**, one level up from `/avatar/index.html`, not
a `/cockpit/` path under it. Deriving the latter asks for a page that exists
only if someone serves the whole repo, and 404s against the unit that ships.

**Two sizes: the closed window, and the cockpit.** Closed, the window is an orb
over its dock — the line saying what is running, the last thing the box said,
and the row you type or speak into. A click on the orb loads the cockpit at
`--dashboard-size`; Escape and a right click close it again.

The window holds two web views on one web context, one for the orb's page and
one for the cockpit's, and shows one at a time. The cockpit is loaded on its
first open and never unloaded after that: closing to the orb hides its view,
so its terminals, its sockets and the Messages panel stay alive, and opening it
again shows what was there with no reload. The cost is the memory of a second
page kept resident (about 500 MB with Messages open, accepted on 2026-10-10).
A hidden view is not mapped, which WebKit reports to its page as
`document.visibilityState === "hidden"`; that is how the closed cockpit knows
nobody is looking, and why a notification from a terminal does not dim until the
cockpit is on screen again (`docs/notifications.md`). Only the view on screen
speaks for the window, so a message from the hidden page is dropped; the orb
page is asked to say its dock height, its button and a waiting question again
when it returns (`window.haiShown`), and the cockpit to recompute who holds
Escape (`window.haiKeyboard.refresh`). A notification from a terminal tells the
loaded cockpit to select that tab (`window.openTerminal`) and loads it with
`?terminal=` only when it has not been loaded yet. A cockpit file changed on
disk reaches the page when the window restarts, not on the next open.
`window/keepcheck.py` grades all of it.

There is no size in between. There used to be — a bare orb that grew into the
dock on the first click — and it was wrong in the way a middle state usually
is: a face that could not be answered without a click first, and a second click
needed before anything could be read. The dock costs nothing to keep on screen
(it is the page that is already loaded) and it is the whole point of an
always-on window, so it is always on.

Only a click *on the orb* opens the cockpit — `avatar/link.js` reports where the
orb ends and `hai_window.py` treats clicks below that as the page's own, so the
compose box is typeable rather than a growth trigger. Once the cockpit is loaded
every left click belongs to the page, which is why closing is Escape and the
right button. The WebKit context menu is suppressed to keep that button free.
Escape is the one that matters: the window has no chrome, so nothing on screen
can advertise a mouse gesture, and Escape is what a person presses when a panel
has taken over the screen. It is not consumed, so an open palette closes on the
same press.

There is deliberately no key that *grows* it. The window takes keyboard focus
when it maps, and a stray keystroke after launch should not fill the screen.

**Dragging.** Press and move more than six pixels and the move is handed to the
window manager, which owns the pointer grab, the snapping and the screen edges —
on Wayland it is the only thing that may move a window at all. Where it is
dropped becomes the new anchor, so the next resize keeps that corner instead of
snapping back; reading a dropped position back is X11-only, so on Hyprland a
dragged window returns to the anchor at the next resize.

The orb is a handle the window knows about on its own. Everything else has to
ask: the window is undecorated at every size, so each page declares which of its
pixels are its title bar by posting `{"drag": true}` on mousedown — the dock's
status line in `avatar/link.js`, the header in `cockpit/app.js`, and in neither
case a text box or a button, whose own gesture a drag would ruin. That only arms
the move; the six-pixel slop still decides whether the press was a drag or a
click, which is why growing happens on the button coming *up*.

**The microphone.** The dock's mic button records through `avatar/mic.js`, the
same recorder the cockpit uses, and each block goes out live over the socket
that is already open. `hai_surface/voice.py` feeds it to a long-lived
`--stream` process for a growing `voice.partial` as he talks, then on stop
spawns hai-voice's one-shot `--transcribe` over the whole recording for the
accurate `voice.transcript` — both into the compose box as a draft rather than
straight into the conversation, the partial first and the final replacing it.
The window enables WebKitGTK's media stream and answers the permission request
itself, because a chromeless HUD has no chrome to answer one with. No
microphone on the box means no button.

**The button above the microphone.** While the box is talking it is a stop
square: it sends `voice.hush`, the same cut as talking over the reply, for a
room where interrupting out loud is not an option. Otherwise it plays and
pauses the window's music (`window/music.py`); when nothing has played since
the window started, play starts the Morning page's track for the hour (day or
evening). It is hidden only when the window has no music player. It sits over the orb, so the page
reports its rectangle as `{"hole": [x, y, w, h]}` (device pixels, like `orb`)
and the window leaves clicks inside it to the page instead of opening the
cockpit. A claim posted on mousedown was tried first and lost the race to a
quick click's release. Either page also posts `{"music": {"hold": …}}` on
`voice.speaking`: the music pauses while the box speaks and comes back after,
unless it was already paused.

`--dashboard-size` (`HAI_WINDOW_DASHBOARD_SIZE`) is how big "grown" is —
`1280x800` by default, which is most of a 1536x864 desktop.

`--size` (`HAI_WINDOW_SIZE`) is the closed size, and its default is `auto`: the
orb is sized from the monitor it lands on — a twelfth of the panel's width in
real pixels, clamped to 150–300, which is 150 on a 1920-wide screen and 300 on a
4K one. A desktop ornament that keeps its pixel size across monitors is a
different object on each of them; this one is the same object. The scale factor
is included, so a HiDPI panel reporting 1920 logical pixels at 2x is treated as
the 3840-pixel screen it is. The height is that width plus a fixed 100px of dock,
because type does not get bigger with the panel. Only the orb scales —
`--dashboard-size` is fixed, because it holds a layout, not a shape.

The avatar body draws into a fixed 320x320 raster and the canvas scales to the
window (`avatar/index.html`), which is also how the cockpit gets a 34px badge out
of the same body.

The window puts a token on every page it loads, the avatar included, and it is
the **cockpit's** own — `--token-file`, `HAI_TOKEN_FILE`, or
`~/.config/hai/tokens/cockpit` by default, falling back to the shared
`~/.config/hai/token` on a box with no store. A browser page keeps its token in
a URL and then in `localStorage`, the most exposed place any of these secrets
lives, so it is deliberately not the gateway's — the principal that may spend
the owner's cloud budget. `app.js` takes it off the query string once,
keeps it in `localStorage` and strips it back out of the address; nothing else
ever puts it there, so before this the cockpit inside the window was
permanently unauthenticated — the socket closed on connect and the compose box
cleared without sending. A missing token file is a warning on stderr, not a
refusal to open.

`--url`, `--margin` and `--monitor` (index, `-1` is the primary one) all have
`HAI_WINDOW_*` environment equivalents too.

The view holds no HTTP cache. `hai-cockpit.service` is a plain
`python3 -m http.server`, which sends `Last-Modified` and no `Cache-Control`, so
WebKit would cache the avatar page heuristically and keep serving the copy it
read first — an edit to `avatar/index.html` then changes nothing here no matter
how many times the window is restarted.

**The avatar page opens its own socket** (`avatar/link.js`), and until
2026-09-08 it did not: `attachAvatarBridge()` installs a
`window.feedAvatarEvent` hook and waits for a host to drive it, the cockpit
page was the only host that ever did, and the face on the desktop all day was
reacting to nothing. `link.js` is that host in about a hundred and sixty lines
— the same gateway, the same token as the first frame, the same event
vocabulary — feeding the body, deriving the activity line from `RUN_*`,
`STEP_*` and `TOOL_CALL_*`, showing the last thing the box said from
`TEXT_MESSAGE_*`, and sending the dock's compose box as a `chat` message. It
connects only when the page was given something to connect with (`?token=` or
`?gw=`), so a check driving the page from `?events=` does not sit retrying a
socket nothing is answering.

The window loads the page with the token on it, which is also what the cockpit
gets when it grows: `--token-file`, `HAI_TOKEN_FILE`,
`~/.config/hai/tokens/cockpit`.

**Two placement backends, picked from the session, not from a flag.**

On **X11**, always-on-top is `_NET_WM_STATE_ABOVE` and the corner is
`gtk_window_move`. The hints are set before the window is mapped, so they are
on the window itself rather than sent to a window manager that may not be
there — which is why `window/check.sh` can grade them under Xvfb, where no
window manager runs at all.

On **Hyprland** — Omarchy's compositor — none of that exists. A Wayland client
cannot position itself or ask to stay above its neighbours, so `window/hypr.py`
asks the compositor instead: `float` + `pin` (a pinned floating window sits
over the tiled ones and follows every workspace, which is what the X11 hints
bought) and a move dispatch for the corner. It is a dispatch rather than a
window rule precisely so it can be redone when the avatar grows into the
cockpit — a rule only fires when a window is mapped. The X11 calls above stay
in the file and are simply inert there.

Two details Hyprland forces, both handled in `hypr.py`:

- Hyprland 0.56 replaced `hyprctl dispatch <name> <args>` with a Lua API
  (`hl.dispatch(hl.dsp.window.pin{…})`), and `hyprctl keyword windowrule` no
  longer works at all there — it answers *"keyword can't work with non-legacy
  parsers"*. Commands go through `hyprctl repl`, which runs the code **and**
  prints what it returns; `hyprctl eval` runs it and prints `ok`, so nothing
  can be read back through it.
- A monitor's reported size is in physical pixels while windows are positioned
  in logical ones, so a scaled output (Omarchy's laptop default is 1.25) has to
  be divided down before the two can be compared. `hypr.py` does that, and
  subtracts `reserved` — the exclusive zone a bar takes, zero for an overlay
  bar like the Omarchy shell's.

The notification stack beside the orb, questions included, gets the same
treatment. It maps under a window rule (`hypr.popup_rule`: `float`, `pin`,
`no_initial_focus`, matched on both titles the stack can map with), so it is never tiled for a frame and never takes the keyboard
from the window the owner is typing in. It is then moved beside the orb by the
same `place` call. The orb's position comes from the compositor
(`hypr.geometry`), because a Wayland client is never told where its own window
is. The avatar and the stack share one process, so every lookup names a window
by pid **and** title.

Any other Wayland compositor gets the GTK defaults: the window opens and works,
it just lands wherever that compositor puts it. `gtk-layer-shell` is the
portable answer for those — the same window as an `overlay`-layer surface
anchored top+right with `set_exclusive_zone(-1)`. It is a package to install
(`extra/gtk-layer-shell` on Arch, GTK3 because WebKit2GTK 4.1 is), and it is
not installed on this box; the hyprctl route needs nothing an Omarchy install
does not already have, which is why it came first.

`python3 window/hypr.py` runs the module's own self-check and, in a Hyprland
session, prints the work area it computes.

`window/check.sh` is its gate: `xvfb-run` gives it a 1280x900 virtual screen,
`window/selftest.py` launches the window on it and then reads it back from the
outside with `xprop`/`xdotool` — the window exists, carries
`_NET_WM_STATE_ABOVE` and `_NET_WM_STATE_SKIP_TASKBAR`, asks for no
decorations, sits exactly `margin` in from the top-right corner, and grabs a
non-blank frame of the avatar into `window/shots/` (gitignored). The real
display is never touched.

The same gate then runs `window/termcheck.sh`, which checks the terminal the
way the owner uses it: the real window, the real gateway terminal code and a
real tmux server on a private socket, under Xvfb with its own clipboard. A
stand-in program (`tests/tui_fixture.py`) behaves like Claude Code's
fullscreen view and like a classic program, and the check drives both with
`xdotool`. It asserts that the wheel scrolls, that a drag reaches the X
clipboard, that text and image paste arrive, that a middle click pastes the
clipboard, and that a right click
pastes nothing. `HAI_TERMCHECK_REAL_CLAUDE=<session id>` adds legs against the
real `claude` binary, resuming a copy of that conversation.
