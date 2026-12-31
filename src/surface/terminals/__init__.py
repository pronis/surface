"""A real terminal on the gateway's socket, restricted to a named launcher table.

The cockpit's coding mode showed what a coding agent had done and gave no way to
run one. A terminal closes that, and the whole question is what it is allowed to
start.

A shell would be the obvious answer and is the wrong one: the page is reachable
by anything holding the shared token, and a socket that runs an arbitrary
command string turns that one secret into arbitrary code execution on the
owner's account. So the client sends a **key**, never a command line — a
`launch` names an entry, it never carries a command. `terminals.toml` is one
source of those entries, changed only by hand; `user_terminals.toml` beside it
is the other, changed by the cockpit's own `add_custom`/`remove_custom`, and
still not a place the socket can run a command string through: `add_custom`
writes a new fixed `argv` to that file and every later `launch` of its key
starts exactly that argv, unchangeable without first removing the entry. Once
a launcher starts it is a full interactive PTY, because a coding agent that
cannot be typed at is not a coding agent; the boundary is *which program
starts*, not what it may then do.

Two omp entries, because the choice is real and the owner should see it: `omp`
runs the agent as he already has it configured, and `omp-door` runs it through an
isolated profile whose only provider is context, so the turn is metered,
redacted and logged like every other model call. The agents' own token
(principal `omp`, never the sidecar's `surface`) is handed to that child's
environment under the name its profile expects; it is never written to a file
or put on a command line.

Note that `OPENAI_BASE_URL` alone does not do this. Measured 2026-09-08: omp
reads that variable when it lists models and then resolves the model it actually
calls through its own catalogue, so an entry in the profile's `models.yml` is
what routes a turn — the environment variable only steers `/v1/models`.

A terminal used to be a PTY bound to its WebSocket: the socket closing killed
the child outright. That rule is reversed here. A terminal is now a `tmux`
session of our own (socket `cockpit`, config `terminal.tmux.conf`), and a socket
closing only detaches from it — the session keeps running until an explicit
`stop`, or the program inside it exits on its own. Several sessions run at
once, named `<key>-<n>` (`hai-<key>-<n>` from an older surface, read until R7); a socket attaches to at most one at a time. There
is no server-side registry of what is live: `tmux list-sessions` already is
one, and asking it is cheaper than a second source of truth that could drift
from it.

Wire protocol, several live terminals, one socket attached to at most one:

    up    {"launch": "<key>", "cols": n, "rows": n}   start a session, attach;
              an optional "resume": "<session id>" reopens that past Claude Code
              or oh-my-pi conversation (id checked, never a command line)
          {"attach": "<name>", "cols": n, "rows": n}   attach an existing one
          {"stop": "<name>"}   end a session outright, whoever is attached
          {"input": "<text>"}   {"resize": [cols, rows]}   {"cd": "<path>"}
          {"paste_image": {"type": "image/png", "data": "<base64>"}}   an
              image off the page's clipboard, saved under STATE_DIR and typed
              into the attached pane as a path — refused with an {"error"}
              and no attachment if this socket has none
          {"add_custom": {"key","title","command"}}   freeze one fixed
              command into the custom table, once; refused if the key exists
          {"remove_custom": "<key>"}   drop one custom entry, never a shipped one
          {"resume_idle": true}   type "resume" + Enter into every session that is
              `done` or "" without `shells`, only where Claude's input box is up and empty
    down  {"launchers": [{"key", "title", "custom"}, ...]}   on connect, from
              the table, and again to every socket after an add/remove
          {"cwd": "<abs>", "up": bool, "dirs": [...], "used": {...}, "pins": [<abs>...]}
              on connect and per cd; `pins` only in the composition root
          {"sessions": [{"name","key","title","task","state","shells","plain","since","cwd"}]}
              on connect, on change, pushed to every open socket, not only the
              one that caused it, and again whenever a `task` or `state`
              changes; `task` is the title the program set, "" until it does;
              `state` is "working"|"waiting"|"done" from the agent's hooks, or for a
              plain shell from the kernel (`tmux.shell_state`), or "";
              `shells` is true while a done agent or shell still runs a command
              it left in the background; `plain` is true when the state is a
              shell's own and no agent's; `since` is the stamp of the last
              state change, "" before the first
          {"started": "<key>", "session": "<name>", "title": "..."}
          {"attached": "<name>", "key": "<key>", "title": "..."}
          {"output": "<text>"}   history replay, then the live stream
          {"exit": <int|null>, "session": "<name>"}   ended without a `stop`
          {"stopped": "<name>"}
          {"resumed": [<name>...], "idle": n}   the sessions typed into, of n idle
          {"error": "...", "allowed": [...]}   allowed only on a bad key

A tmux session outlives its socket but not a reboot, so what was open is also
written down: `.hai-shared/terminals/sessions-<hostname>.json` in the composition root
holds one record per live session of this box, and the first socket to connect against a tmux server
with nothing in it starts them again. Claude Code comes back as the same
conversation because the id is ours to mint (`--session-id`, then `--resume`);
omp has no such flag, so each tab is given a session directory of its own and
resumes the newest transcript in it. Both places are inside Syncthing folders —
`~/.claude/projects` for one, this repo for the other — so the other box can
resume that conversation by hand, but never restores this box's tabs: it reads
only its own record file.

Where a launcher starts is the one thing the socket does choose. A directory is
not a command, so this does not widen what may run; it is still confined to the
owner's home, because a path from the page has no business naming `/etc`.
"""
