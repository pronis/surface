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
runs the agent as he already has it configured, and `omp-hai` runs it through an
isolated profile whose only provider is hai-context, so the turn is metered,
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
session of our own (socket `hai`, config `terminal.tmux.conf`), and a socket
closing only detaches from it — the session keeps running until an explicit
`stop`, or the program inside it exits on its own. Several sessions run at
once, named `hai-<key>-<n>`; a socket attaches to at most one at a time. There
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
    down  {"launchers": [{"key", "title", "custom"}, ...]}   on connect, from
              the table, and again to every socket after an add/remove
          {"cwd": "<abs>", "up": bool, "dirs": [...]}   on connect and per cd
          {"sessions": [{"name","key","title","task","state","shells","since","cwd"}]}
              on connect, on change, pushed to every open socket, not only the
              one that caused it, and again whenever a `task` or `state`
              changes; `task` is the title the program set, "" until it does;
              `state` is "working"|"waiting"|"done" from the agent's hooks, or "";
              `shells` is true while a done agent still runs a command it
              left in the background; `since` is the hooks' stamp of the
              last state change, "" before the first
          {"started": "<key>", "session": "<name>", "title": "..."}
          {"attached": "<name>", "key": "<key>", "title": "..."}
          {"output": "<text>"}   history replay, then the live stream
          {"exit": <int|null>, "session": "<name>"}   ended without a `stop`
          {"stopped": "<name>"}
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

from __future__ import annotations

import asyncio
import base64
import binascii
import codecs
import contextlib
import fcntl
import json
import logging
import os
import pty
import re
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import termios
import time
import tomllib
import uuid
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from websockets.exceptions import ConnectionClosed

from hai_surface import statefile, transcripts
from hai_surface.sources import read_dial

logger = logging.getLogger(__name__)

DEFAULT_TABLE = Path(__file__).resolve().parent.parent.parent / "terminals.toml"
# One read is one frame to the browser; xterm.js is happy with far more than
# this, and a smaller buffer only means more frames for the same bytes.
READ_BYTES = 65536
# A child that ignores SIGHUP still dies: the socket closing is the owner
# leaving, and nothing may outlive that.
KILL_GRACE_S = 2.0
# Where the owner's own tools live, prepended to the child's PATH.
USER_BIN = (Path.home() / ".bun" / "bin", Path.home() / ".local" / "bin")
# The directory tree the page may walk. Everything a coding agent is started on
# lives under it, and a path the socket sends is pinned inside it.
BROWSE_ROOT = Path.home()
# One row of buttons, not a file manager: past this many the list is cut.
BROWSE_LIMIT = 60
# How long the row's "used lately" counts are reused: each refresh opens the
# heads of the newest agent logs, and a row is redrawn on every hop.
USAGE_TTL_S = 300.0
_usage: tuple[float, list[str]] = (float("-inf"), [])
# Our own tmux server, never the owner's interactive one: every session this
# module creates lives behind this socket name, under this config, so a
# `kill-server` in a test's teardown can never reach a real session. Tests
# monkeypatch TMUX_SOCKET; nothing here needs its own copy of the config.
TMUX_SOCKET = "hai"
TMUX_CONF = Path(__file__).resolve().parent.parent.parent / "terminal.tmux.conf"
# `<key>` is whatever terminals.toml allows, which may itself contain hyphens
# (`omp-hai`); the trailing `-<n>` is what a launch or attach is checked
# against, so the group is greedy and lets the final `-\d+` claim the digits.
SESSION_RE = re.compile(r"^hai-(?P<key>[a-z0-9_-]+)-(?P<n>\d+)\Z")

#: What every terminal this module opens calls itself. Never inherited: a
#: systemd user service has no TERM at all, and `tmux attach` under one fails
#: with "open terminal failed: terminal does not support clear" — which is
#: every launcher broken, since the attach happens before argv matters. A test
#: run from a shell inherits a working TERM and so cannot see this.
TERM_NAME = "xterm-256color"

#: A session's title for the tab row: whatever the program in it set (Claude
#: Code sets its task there), or empty while it has set none — tmux's own
#: default is the host name, which names nothing.
TITLE_FORMAT = "#{?#{==:#{pane_title},#{host}},,#{pane_title}}"

#: The pane option Claude Code's SessionStart hook writes the conversation id
#: into (`machine/policy/pane_state.sh session`). The id a tab was launched with
#: goes stale on its own: a resume of a session Claude still considers running
#: comes back as a copy under a new id, and the record then resumes a
#: conversation that does not exist — three tabs were unresumable that way on
#: 2026-09-17. What the pane reports is the truth, so it is written back over
#: the record every time the two differ.
SESSION_ID_OPTION = "@hai_session"

#: The pane option an agent's hooks set to say what it is doing, and the only
#: values the page is handed from it. hai-os `machine/policy/pane_state.sh` is
#: the writer; anything else a program in the pane puts there reads as none.
STATE_OPTION = "@hai_state"

#: When `STATE_OPTION` last changed value (same writer), handed to the page as
#: `since`: a finished tab's "seen" is keyed to it, so it survives a reload and
#: resets on the next finish (`cockpit/terminal.js` paint).
STATE_AT_OPTION = "@hai_state_at"
STATES = frozenset({"working", "waiting", "done"})

#: How often an open socket re-reads the session list. Titles and states are
#: written from inside the panes, never through a socket, so nothing else here
#: would notice them change.
WATCH_S = 1.0


#: The Claude Code launchers: `[terminals.claude]`, the owner's own as he runs it
#: everywhere else, and `[terminals.claude-hai]`, the same binary with this
#: composition's configuration and none of his. Both mint and resume a session id
#: and both follow the dial — the difference between them is which settings,
#: setting sources and MCP servers load, which argv already carries.
CLAUDE_KEYS = frozenset({"claude", "claude-hai"})
#: What Experimental buys that no other dial position does (`trust.py`'s
#: `skip_local_permissions`) — dropped into this launcher's argv, never into
#: `omp`/`omp-hai`'s, which keep their own gate (`--hook`) regardless of dial.
SKIP_PERMISSIONS_FLAG = "--dangerously-skip-permissions"


class TerminalError(RuntimeError):
    """The launcher table cannot be used as given."""


#: Where a terminal's own resumable state lives: the record of what was open
#: (`sessions-<hostname>.json`, plus the old shared `sessions.json` read once
#: as a migration) and, for omp, one session directory per tab. It sits
#: inside the composition root rather than under `~/.local/state/hai` because
#: this directory is a Syncthing folder and that one is not — omp's
#: transcripts have to reach the other box for `--resume` to have anything to
#: read there. Claude Code needs
#: nothing here: `~/.claude/projects` already syncs.
STATE_DIR = Path(
    os.environ.get("HAI_TERMINAL_STATE")
    or Path(__file__).resolve().parents[3] / ".hai-shared" / "terminals"
)
#: Name to `{key, cwd, session_id}` for every session meant to survive the
#: tmux server dying. tmux itself is still the truth about what is *live*
#: (`_list_sessions`); this file only says what should be brought back.
#: The pre-per-host name; only ever read, as a one-time migration.
SESSIONS_FILE = "sessions.json"

#: A pasted image's own directory, one per live session so two tabs' pastes
#: can never land in, or overwrite, the same place.
PASTE_DIR = "pastes"
#: Accepted clipboard media types and the extension each is written with —
#: chosen here, never taken from the client's own `type` string, so nothing
#: the page sends can put an arbitrary suffix on a file this process writes.
PASTE_MEDIA_TYPES = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
}
#: Refused outright past this, never truncated: a partial image on disk is
#: worse than none, since Claude Code would read the truncated bytes as a
#: real, merely-corrupt file rather than nothing at all.
MAX_PASTE_BYTES = 10 * 1024 * 1024
#: The launchers that carry a conversation worth resuming. Everything else in
#: the table is a command that is cheap to simply run again.
OMP_KEYS = frozenset({"omp", "omp-hai"})


#: A custom terminal's own key: lowercase, short, no path or shell characters
#: — it becomes both a TOML table name and a tmux session-name component
#: (`SESSION_RE`), so the same shape that keeps a launcher key safe there
#: keeps one typed in from the cockpit safe here too.
CUSTOM_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")
#: The programs that run whatever text arrives on the socket with nobody asking
#: first. `claude` and `omp` ask the owner before each command, so a stolen
#: token still needs him in the loop; these do not, and so they exist in the
#: table only for a run that opted in with HAI_TERMINAL_SHELL=1 — whether the
#: entry is the shipped `shell` or one typed into the cockpit's "+".
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "fish", "ksh"})


def shell_opted_in() -> bool:
    return os.environ.get("HAI_TERMINAL_SHELL") == "1"


def reads_commands_interactively(argv: list[str]) -> bool:
    """A shell with nothing to run but what is typed into it. `sh -c '...'` is
    a fixed script, the documented way to put a pipe or a static file in a
    tab, and runs only what was frozen, so it passes.

    shortcut: `sh -c 'bash'` still opens a shell; the owner typed that one
    on purpose and the gate is for the one-click entry, not for him."""
    if Path(argv[0]).name not in SHELLS:
        return False
    return not any(
        a == "--command" or (a.startswith("-") and not a.startswith("--") and "c" in a)
        for a in argv[1:]
    )


def _expand_home(arg: str) -> str:
    """`~/x` expanded — in a bare argument, and after a `--flag=` too.

    `--hook=~/…` is one argv entry, so testing only the first character left it
    unexpanded and the table had to carry an absolute path, which is then the
    author's home directory on everyone else's box.
    """
    if arg.startswith("~"):
        return str(Path(arg).expanduser())
    flag, sep, rest = arg.partition("=")
    if sep and rest.startswith("~"):
        return f"{flag}={Path(rest).expanduser()}"
    return arg


def _parse_terms(raw_terms: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """One file's `[terminals.*]` tables, expanded and checked.

    Shared by `terminals.toml` and the custom table so both are held to the
    one rule that makes either trustworthy: an entry that cannot be parsed
    raises rather than being dropped.
    """
    table: dict[str, dict[str, Any]] = {}
    for key, spec in raw_terms.items():
        argv = spec.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise TerminalError(f"terminals.{key}.argv must be a non-empty list of strings")
        table[key] = {
            # `~` expanded here rather than written out, so the table is the
            # same file on every box, not only the one it was written on.
            "argv": [_expand_home(a) for a in argv],
            "cwd": str(Path(spec.get("cwd", "~")).expanduser()),
            "env": {str(k): str(v) for k, v in (spec.get("env") or {}).items()},
            "title": spec.get("title") or key,
            # Named rather than pasted, so the table never holds the secret and
            # a reader of this file can see exactly which launchers get it.
            "token_env": spec.get("token_env"),
        }
    return table


def _user_table_path(default_path: Path) -> Path:
    """Beside `terminals.toml` itself, never a fixed repo path: a test that
    points `load_table` at a `tmp_path` copy must not also pick up whatever
    custom entries this machine's real cockpit has saved."""
    return default_path.parent / "user_terminals.toml"


def _load_user_terms(user_path: Path) -> dict[str, Any]:
    if not user_path.exists():
        return {}
    try:
        raw = tomllib.loads(user_path.read_text())
    except tomllib.TOMLDecodeError as exc:
        raise TerminalError(f"{user_path} is not valid TOML: {exc}") from exc
    return raw.get("terminals") or {}


def load_table(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """The allowlist, parsed and checked: the shipped table plus whatever the
    cockpit has frozen into the custom one beside it (`add_custom_terminal`).

    Raises rather than silently dropping a malformed entry: a launcher table
    that half-loads is a table whose contents nobody can predict from reading
    it, which is the one property it exists to have.
    """
    path = path or Path(os.environ.get("HAI_SURFACE_TERMINALS") or DEFAULT_TABLE)
    try:
        raw = tomllib.loads(path.read_text())
    except FileNotFoundError as exc:
        raise TerminalError(f"no launcher table at {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise TerminalError(f"{path} is not valid TOML: {exc}") from exc

    table = _parse_terms(raw.get("terminals") or {})
    # A custom key never shadows a shipped one: the shipped table is edited by
    # hand and reviewed like any other file here, the custom one is written by
    # this process on the owner's own say-so, and the two must never resolve
    # to the same launcher by write order.
    user_terms = _parse_terms(_load_user_terms(_user_table_path(path)))
    table.update({k: v for k, v in user_terms.items() if k not in table})
    # `shell` runs a login shell with no allowlist inside it (`SHELLS`): it
    # stays in the table only when the owner has opted in for this run.
    if "shell" in table and not shell_opted_in():
        del table["shell"]
    return table


def _render_user_table(terms: dict[str, Any]) -> str:
    parts = [
        "# Custom terminals, added from the cockpit's own \"+\" and frozen here.\n"
        "# Edited by hai-surface when you add or remove one there — hand-editing\n"
        "# this file works too, but the cockpit never re-reads a key it already\n"
        "# wrote, so change a command by removing the entry and adding it again.\n"
    ]
    for key in sorted(terms):
        spec = terms[key]
        argv_toml = ", ".join(json.dumps(a, ensure_ascii=False) for a in spec["argv"])
        parts.append(
            f"\n[terminals.{key}]\n"
            f"title = {json.dumps(spec.get('title') or key, ensure_ascii=False)}\n"
            f"argv = [{argv_toml}]\n"
            f"cwd = {json.dumps(spec.get('cwd') or '~', ensure_ascii=False)}\n"
        )
    return "".join(parts)


def _save_user_table(user_path: Path, terms: dict[str, Any]) -> None:
    """Write the custom table, only if what is written reads back: a file
    `load_table` cannot parse leaves no terminal able to open on any connect."""
    text = _render_user_table(terms)
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise TerminalError(f"refusing to write a custom table that does not parse: {exc}") from exc
    statefile.write_text(user_path, text)


def add_custom_terminal(
    key: str, title: str, argv: list[str], *, default_path: Path | None = None
) -> dict[str, dict[str, Any]]:
    """Freeze one fixed command into the custom table, once.

    There is deliberately no "edit": a key already in the shipped or the
    custom table is refused outright, so the only way to change a command is
    `remove_custom_terminal` then this again — "set once, cancel after" is a
    write-then-frozen entry, not an editable one, since an editable command
    reopens the exact hole `terminals.toml`'s own header warns about: the
    socket choosing what runs rather than only which allowed thing does.
    """
    default_path = default_path or Path(os.environ.get("HAI_SURFACE_TERMINALS") or DEFAULT_TABLE)
    if not CUSTOM_KEY_RE.match(key):
        raise TerminalError(f"{key!r} is not a valid terminal name")
    if not argv or not all(isinstance(a, str) and a.strip() for a in argv):
        raise TerminalError("a custom terminal needs a command")
    # The same gate the shipped `shell` entry passes: a custom `bash` is that
    # entry under another name, and the "+" must not be the way around it.
    if reads_commands_interactively(argv) and not shell_opted_in():
        raise TerminalError(
            f"{argv[0]!r} is a shell, which runs commands with nobody asking first; "
            "give it a fixed script with -c, or set HAI_TERMINAL_SHELL=1 in the "
            "gateway's environment to allow one"
        )
    if key in load_table(default_path):
        raise TerminalError(f"{key!r} is already a terminal")
    user_path = _user_table_path(default_path)
    terms = _load_user_terms(user_path)
    terms[key] = {"title": (title or key).strip()[:80], "argv": argv, "cwd": "~"}
    _save_user_table(user_path, terms)
    return load_table(default_path)


def remove_custom_terminal(
    key: str, *, default_path: Path | None = None
) -> dict[str, dict[str, Any]]:
    """Drop one entry the cockpit itself added. Never touches `terminals.toml`
    — a custom terminal is the only kind the socket may ever remove."""
    default_path = default_path or Path(os.environ.get("HAI_SURFACE_TERMINALS") or DEFAULT_TABLE)
    user_path = _user_table_path(default_path)
    terms = _load_user_terms(user_path)
    if key not in terms:
        raise TerminalError(f"{key!r} is not a custom terminal")
    del terms[key]
    _save_user_table(user_path, terms)
    return load_table(default_path)


#: What a program in a pane needs to reach the owner's desktop: Claude Code
#: copies a selection with `xclip` and reads a pasted image with it, and both
#: find nothing without these. They are read fresh at every spawn, because the
#: gateway is started by the user manager before the desktop session has
#: exported them — a value taken from this process's own environment is the one
#: it booted with, which is none, and a pane started from it said "copied to
#: tmux buffer" for every copy on 2026-09-21.
DESKTOP_VARS = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY")


def _desktop_env() -> dict[str, str]:
    """The desktop's display variables as the user manager holds them now,
    over whatever this process started with."""
    found = {k: os.environ[k] for k in DESKTOP_VARS if os.environ.get(k)}
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        listed = subprocess.run(
            ["systemctl", "--user", "show-environment"],
            capture_output=True, text=True, timeout=3, check=False,
        ).stdout
        for line in listed.splitlines():
            name, _, value = line.partition("=")
            if name in DESKTOP_VARS and value:
                found[name] = value
    return found


def _child_env(spec: dict[str, Any], token: str) -> dict[str, str]:
    env = {**os.environ, **spec["env"], "TERM": TERM_NAME}
    # systemd's user manager hands a service a PATH of system directories only,
    # and the launchers here are tools installed under the owner's home: `omp`
    # is a bun script whose `#!/usr/bin/env bun` fails outright without them.
    path = [str(d) for d in USER_BIN] + (env.get("PATH") or os.defpath).split(os.pathsep)
    env["PATH"] = os.pathsep.join(dict.fromkeys(p for p in path if p))
    if spec["token_env"]:
        env[spec["token_env"]] = token
    return env


def _resolve(path: str) -> Path:
    """A directory the socket asked for, pinned under `BROWSE_ROOT`.

    Anything outside it, or not a directory, silently becomes the root: the page
    offers buttons built from what this returns, so there is nothing to report.
    """
    here = Path(path).expanduser()
    with contextlib.suppress(OSError):
        here = here.resolve()
        if (here == BROWSE_ROOT or BROWSE_ROOT in here.parents) and here.is_dir():
            return here
    return BROWSE_ROOT


def _recent_cwds() -> list[str]:
    global _usage
    at, cwds = _usage
    if time.monotonic() - at > USAGE_TTL_S:
        _usage = (time.monotonic(), cwds := transcripts.recent_cwds())
    return cwds


def _listing(here: Path) -> dict[str, Any]:
    """Where we are and the one hop from it, for the page's directory row.

    `used` counts, per hop, the newest agent sessions that ran in it or under it,
    so the page can pick out the directories the owner actually works in.
    """
    try:
        names = sorted(p.name for p in here.iterdir() if p.is_dir() and p.name[0] != ".")
    except OSError:
        names = []
    names = names[:BROWSE_LIMIT]
    used: Counter[str] = Counter()
    for cwd in _recent_cwds():
        rest = cwd.removeprefix(f"{here}/")
        if rest != cwd and (name := rest.split("/", 1)[0]) in names:
            used[name] += 1
    return {"cwd": str(here), "up": here != BROWSE_ROOT, "dirs": names, "used": dict(used)}


def _default_cwd(table: dict[str, dict[str, Any]]) -> Path:
    """Where the row starts: the directory most of the table already names."""
    counts = Counter(spec["cwd"] for spec in table.values())
    return _resolve(counts.most_common(1)[0][0]) if counts else BROWSE_ROOT


def _dim(value: Any, default: int | None = None) -> int | None:
    """A terminal side from whatever the socket sent, clamped to 2..1000; `default`
    for what is not a number (null, a string, Infinity)."""
    try:
        return max(2, min(int(value), 1000))
    except (TypeError, ValueError, OverflowError):
        return default


def _set_size(fd: int, cols: Any, rows: Any) -> None:
    cols, rows = _dim(cols), _dim(rows)
    if cols is None or rows is None:
        raise ValueError("not a terminal size")
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


#: How the first session is started, and the reason terminals survive a restart
#: of this gateway. A tmux server forked from here lands in
#: `hai-surface.service`'s cgroup, and systemd's default `KillMode=control-group`
#: kills that whole cgroup on stop — so `systemctl restart hai-surface` took six
#: live agent sessions with it on 2026-09-17. Starting the server inside a
#: transient scope of its own puts it outside this unit: the scope is the
#: server's own cgroup, systemd collects it when the server exits, and restarting,
#: reloading or crashing this gateway no longer reaches a single terminal.
SCOPE_RUN = (
    "systemd-run", "--user", "--scope", "--quiet", "--collect",
    "--description=HAI OS terminal tmux server",
)


def _tmux(
    *args: str,
    env: dict[str, str] | None = None,
    timeout: float = 5.0,
    scope: bool = False,
) -> subprocess.CompletedProcess[str]:
    """One call against our own tmux server. Never raises on a refusal — the
    caller reads `returncode`, because "no server running yet" and "no such
    session" are both ordinary answers here, not failures of this function.

    `scope=True` asks for this call to run inside a systemd scope of its own,
    which matters for exactly one call: the one that starts the server (see
    `SCOPE_RUN`). Anything systemd cannot do — no `systemd-run` on PATH, no user
    manager, a scope it refuses to make — falls back to running the same command
    plainly, because a terminal that starts in the wrong cgroup is still better
    than no terminal.
    """
    argv = ["tmux", "-L", TMUX_SOCKET, "-f", str(TMUX_CONF), *args]
    if scope:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            scoped = subprocess.run(  # noqa: S603 - argv is built entirely from literals and validated names
                [*SCOPE_RUN, *argv],
                capture_output=True,
                text=True,
                env=env,
                timeout=timeout,
            )
            if scoped.returncode == 0:
                return scoped
    try:
        return subprocess.run(  # noqa: S603 - argv is built entirely from literals and validated names
            argv,
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
        )
    except FileNotFoundError:
        # No tmux on this box at all. The docstring's promise is that a caller
        # reads `returncode`, and every one of them treats non-zero as "no
        # sessions" — so answer that rather than raising into them. Raising took
        # the whole surface gateway down: `poll_terminal_activity` is one of the
        # pumps `__main__.run` gathers, so the FileNotFoundError left the
        # `async with gateway.serve()` block, closed :18700 and left the process
        # alive polling, which reads as a crash-loop on a box with no tmux.
        return subprocess.CompletedProcess(argv, 127, "", "tmux: not installed\n")
    except subprocess.TimeoutExpired:
        # A wedged tmux must not raise out of `_sessions_frame` and end the
        # `_watch_sessions` task for good; 124 is `timeout(1)`'s own code.
        return subprocess.CompletedProcess(argv, 124, "", "tmux: timed out\n")


def _list_sessions() -> dict[str, str]:
    """Session name to its cwd, straight from tmux — the one source of truth
    for what is live, so nothing here can drift from it the way a cached
    registry would the moment a session ends outside our own code path."""
    result = _tmux("list-sessions", "-F", "#{session_name}\t#{session_path}")
    if result.returncode != 0:
        # No server has ever been started on this socket, which is the
        # ordinary state before the first launch, not an error.
        return {}
    sessions: dict[str, str] = {}
    for line in result.stdout.splitlines():
        name, _, cwd = line.partition("\t")
        if SESSION_RE.match(name):
            sessions[name] = cwd
    return sessions


#: How recently a window has to have written something for its session to count
#: as busy. A coding agent redraws while it works and goes quiet at its prompt,
#: so this separates "running a turn" from "sitting there waiting for input".
ACTIVE_WITHIN_S = 8.0

#: How long a pane the hooks marked `working` may stay quiet before the tab
#: stops believing it. A hook that never ran — an agent killed, a Stop
#: swallowed behind a background task — left the dot teal for the rest of the
#: day, and nothing else ever rewrote the option. Longer than ACTIVE_WITHIN_S
#: because this overrules what an agent said about itself, not just silence.
STALE_WORKING_S = 20.0


def _stamp(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


#: What a command an agent runs looks like from its pane: Claude Code's Bash
#: tool runs each one as `$SHELL -c`, a sandboxed one under `bwrap`. The agent's
#: other children, its MCP servers (npm, uv, node, socat, python), never match.
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "fish", "bwrap"})


def runs_shell(pid: str, proc: Path = Path("/proc")) -> bool:
    """Whether the pane's program `pid` has a command running under it.

    Only a direct child counts, and only while the agent is done: then it is a
    command left in the background (a watch loop, a dev server), and the tab
    keeps its unread green until it ends (`cockpit/terminal.js` paint).
    """
    try:
        children = " ".join(
            f.read_text() for f in (proc / pid / "task").glob("*/children")
        ).split()
    except OSError:
        return False
    for child in children:
        try:
            # `comm (state` — a zombie has ended and only waits to be reaped.
            comm, _, rest = (proc / child / "stat").read_text().partition("(")[2].rpartition(")")
        except OSError:
            continue
        if comm in SHELLS and rest.split()[:1] != ["Z"]:
            return True
    return False


#: Where `machine/policy/pane_state.sh` records a pane's running subagents, one
#: file per agent, and how long such a file is believed. A subagent that died
#: without its stop hook (the agent killed, the hook swallowed) stops counting
#: after this; nothing else would ever remove its file.
SUBAGENT_DIR = Path.home() / ".local" / "state" / "hai" / "subagents"
SUBAGENT_MAX_S = 4 * 3600.0


def has_subagents(pane_id: str, *, now: float, root: Path | None = None) -> bool:
    """Whether a subagent started under `pane_id` and has not stopped, within `SUBAGENT_MAX_S`."""
    try:
        files = list(((root or SUBAGENT_DIR) / pane_id).iterdir())
    except OSError:
        return False
    for f in files:
        with contextlib.suppress(OSError):  # one removed under us is not the rest
            if now - f.stat().st_mtime <= SUBAGENT_MAX_S:
                return True
    return False


def background_sessions(
    *, now: float, proc: Path = Path("/proc"), root: Path | None = None
) -> list[str]:
    """Sessions whose agent has work running after its turn ended.

    An agent that has said anything (`@hai_state` set) and is still alive, with
    a subagent between its start and stop hooks, or a command under it (a
    background Bash). Both end by themselves, and a dead pane never counts.
    """
    result = _tmux(
        "list-panes", "-a", "-F",
        f"#{{session_name}}\t#{{pane_id}}\t#{{pane_pid}}\t#{{pane_dead}}\t#{{{STATE_OPTION}}}",
    )
    if result.returncode != 0:
        return []
    out = []
    for line in result.stdout.splitlines():
        name, pane, pid, dead, state = (line.split("\t") + [""] * 5)[:5]
        if not SESSION_RE.match(name) or dead == "1" or state not in STATES:
            continue
        if has_subagents(pane, now=now, root=root) or runs_shell(pid, proc):
            out.append(name)
    return sorted(set(out))


def effective_state(
    state: str, activity: float | None, *, now: float | None = None,
    stale_s: float = STALE_WORKING_S,
) -> str:
    """What the pane is really doing: the hooks' word, with `working` expiring.

    The hooks are edges — one write when a turn starts, one when it ends — so a
    missed end is believed forever. Output is the other half of the reading:
    a working agent redraws, a dead one does not.
    """
    if state not in STATES:
        return ""
    if state == "working" and activity is not None:
        if (time.time() if now is None else now) - activity > stale_s:
            return "done"
    return state


def _listed_sessions() -> list[tuple[str, str, float | None]]:
    """`(session name, hook state, last output)` for every session of ours.

    tmux's `session_activity` does not move with output — measured 2026-09-12,
    it tracks the session, not the pane — so this reads `window_activity`,
    which does. A session with no live window, or a server that was never
    started, is simply absent.
    """
    result = _tmux(
        "list-windows", "-a", "-F", f"#{{session_name}}\t#{{window_activity}}\t#{{{STATE_OPTION}}}"
    )
    if result.returncode != 0:
        return []
    out = []
    for line in result.stdout.splitlines():
        name, stamp, state = (line.split("\t", 2) + ["", ""])[:3]
        if not SESSION_RE.match(name):
            continue
        out.append((name, state, _stamp(stamp)))
    return out


def active_sessions(within_s: float = ACTIVE_WITHIN_S, *, now: float | None = None) -> list[str]:
    """The names of sessions that are running something right now.

    Output in the last `within_s` is the signal, minus what the pane says about
    itself: an agent that reported `done` or `waiting` is not working however
    much its screen moves (the owner scrolling it, a shell prompt redrawing),
    and this is what the orb's `working` is built on.
    """
    cutoff = (time.time() if now is None else now) - within_s
    return sorted(
        name
        for name, state, activity in _listed_sessions()
        if activity is not None and activity >= cutoff
        and state not in ("done", "waiting")
    )


#: Claude Code's dialog for a message a peer session sent it (2.1.283): its
#: title, and its two options in the order the dialog lists them, top first.
#: No hook can answer it — `PermissionRequest` never fires for it — so the
#: cockpit answers it the way the owner would, with keys into the pane.
HELD_TITLE = "Held message from another session"
HELD_OPTIONS = ("Deny — drop it", "Deliver this message to Claude")


def held_message_keys(screen: str, decision: str) -> list[str] | None:
    """The keys that pick `decision` on the held-message dialog in `screen`.

    None unless the dialog is on screen with its focus marker on one of its
    options: a key sent into a pane that has moved on would land in the
    owner's prompt instead.
    """
    if HELD_TITLE not in screen or decision not in ("approve", "deny"):
        return None
    focused = next(
        (i for line in screen.splitlines() if "❯" in line
         for i, option in enumerate(HELD_OPTIONS) if option in line),
        None,
    )
    if focused is None:
        return None
    wanted = 1 if decision == "approve" else 0
    move = {-1: ["Up"], 0: [], 1: ["Down"]}[wanted - focused]
    return [*move, "Enter"]


def answer_held_message(name: str, decision: str) -> bool:
    """Answer the held-message dialog in cockpit terminal `name`; False if it is not up."""
    if not SESSION_RE.match(name):
        return False
    # `=name:` is tmux's exact session match: bare `hai-claude-1` also finds `hai-claude-10`.
    shown = _tmux("capture-pane", "-p", "-t", f"={name}:")
    keys = held_message_keys(shown.stdout, decision) if shown.returncode == 0 else None
    if keys is None:
        return False
    return _tmux("send-keys", "-t", f"={name}:", *keys).returncode == 0


def _launchers_frame(table: dict[str, dict[str, Any]], default_path: Path) -> dict[str, Any]:
    """The `{"launchers": [...]}` frame, `custom` marking the ones the
    cockpit's own "×" is allowed to remove — everything else is
    `terminals.toml`, editable only by hand."""
    custom = set(_load_user_terms(_user_table_path(default_path)))
    return {"launchers": [
        {"key": k, "title": table[k]["title"], "custom": k in custom} for k in sorted(table)
    ]}


def _sessions_frame(table: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The `{"sessions": [...]}` frame, key and title looked up fresh from the
    table each time rather than cached at launch: a table entry can change or
    disappear between a session's launch and this call, and the fallback to
    the bare name is what the contract asks for when it has."""
    # One tmux call, since every open socket makes it once a second; the title
    # goes last because it is the one field a program chooses, tabs included.
    # The creation time leads so that sorting the lines lists sessions oldest
    # first, which is the tab row's order: a launch takes the lowest free
    # number, so by name a new tab could land between two older ones.
    listed = _tmux(
        "list-sessions", "-F",
        f"#{{session_created}}\t#{{session_name}}\t#{{session_path}}\t#{{{STATE_OPTION}}}"
        f"\t#{{{SESSION_ID_OPTION}}}\t#{{window_activity}}\t#{{pane_dead}}\t#{{pane_pid}}"
        f"\t#{{{STATE_AT_OPTION}}}\t{TITLE_FORMAT}",
    )
    sessions = []
    reported: dict[str, str] = {}
    for line in sorted(listed.stdout.splitlines()):
        _, name, cwd, state, session_id, stamp, dead, pid, since, task = (
            line.split("\t", 9) + [""] * 9)[:10]
        if not (match := SESSION_RE.match(name)):
            continue
        if session_id:
            reported[name] = session_id
        key = match.group("key")
        # remain-on-exit keeps a finished launcher's output on screen
        # (terminal.tmux.conf), so the pane outlives its program: the tab
        # row would read that stillness as an agent still working.
        state = "done" if dead == "1" else effective_state(state, _stamp(stamp))
        sessions.append({
            "name": name,
            "key": key,
            "title": table.get(key, {}).get("title", name),
            "task": task,
            "state": state,
            "shells": state == "done" and dead != "1" and runs_shell(pid),
            "since": since,
            "cwd": cwd,
            # The conversation the pane reports, so Past sessions can tell an open one.
            "session_id": session_id,
        })
    _record_reported_ids(reported)
    return {"sessions": sessions}


def _record_reported_ids(reported: dict[str, str]) -> None:
    """Write back the conversation id each pane says it is actually in.

    Called from the once-a-second list every open socket makes, and it writes
    only when a record disagrees with its pane — so the file is touched when an
    agent starts or resumes, not on every poll. A name with no record of its own
    is ignored: `stop` and a program that ended have already forgotten it, and
    this is not the place that decides a tab is worth bringing back.
    """
    records = _records()
    changed = False
    for name, session_id in reported.items():
        record = records.get(name)
        if record is None or record.get("session_id") == session_id:
            continue
        record["session_id"] = session_id
        changed = True
    if changed:
        _write_records(records)


def _next_name(key: str, live: dict[str, str]) -> str:
    """`hai-<key>-<n>`, `<n>` the smallest positive integer not already in use
    for this key, so a launcher's sessions stay numbered from 1 even after an
    older one in the middle of that run has been stopped."""
    used = {
        int(m.group("n"))
        for name in live
        if (m := SESSION_RE.match(name)) and m.group("key") == key
    }
    n = 1
    while n in used:
        n += 1
    return f"hai-{key}-{n}"


def _argv_for(
    key: str,
    spec: dict[str, Any],
    dream_toml: str | None,
    extra: list[str] | None = None,
) -> list[str]:
    """`spec["argv"]`, with the owner's current dial and any resume flags folded in.

    Read fresh at every spawn rather than once at `load_table` time: the whole
    point of a click-to-switch dial is that the next terminal an already-open
    page starts picks it up without a reconnect.
    """
    argv = [*spec["argv"], *(extra or [])]
    if key not in CLAUDE_KEYS or not dream_toml:
        return argv
    if read_dial(dream_toml) == "experimental":
        return [*argv, SKIP_PERMISSIONS_FLAG]
    return argv


def _host_records_file() -> Path:
    """This box's own record file. The folder is shared over Syncthing, so a
    file both boxes write is a race and a restore of the other box's live tabs;
    one file per hostname has exactly one writer."""
    host = re.sub(r"[^A-Za-z0-9._-]", "_", socket.gethostname()) or "host"
    return STATE_DIR / f"sessions-{host}.json"


class _Unreadable(dict):
    """Stands for a record file that is there but could not be read: empty to
    every reader, and `_write_records` refuses it, so no write replaces the
    file with what a failed read could not see."""


def _read_record_file(path: Path) -> dict[str, dict[str, Any]] | None:
    """The records in `path`, `None` when it does not exist. A file that cannot
    be read is logged loudly and, if it parsed wrong, set aside as `<name>.corrupt`
    for the owner: reading it as empty would let the next write replace it and
    drop every tab, and raising would stop the gateway's connect over a record."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.error("terminal: cannot read %s, not writing over it: %s", path, exc)
        return _Unreadable()
    try:
        loaded = json.loads(text)
        if not isinstance(loaded, dict):
            raise ValueError("not a JSON object")
    except ValueError as exc:
        aside = path.with_name(path.name + ".corrupt")
        logger.error("terminal: %s is corrupt (%s); kept as %s, starting empty", path, exc, aside)
        with contextlib.suppress(OSError):
            os.replace(path, aside)
        return {}
    return loaded


def _records() -> dict[str, dict[str, Any]]:
    """What was open last time the cockpit was up on *this* box.

    Before this box has a file of its own, the old shared `sessions.json` is read
    for the sessions live on this box's tmux server only, so the tabs open at the
    upgrade survive and the other box, rebooted onto an empty server, never
    restores them; it is never deleted.

    The migration is written as this box's file the moment it is read: the live
    filter only means something while the tabs are live, and waiting for the
    next tab change lost every tab to a reboot that came first.
    """
    found = _read_record_file(_host_records_file())
    if found is None:
        live = _list_sessions()
        found = {name: record
                 for name, record in (_read_record_file(STATE_DIR / SESSIONS_FILE) or {}).items()
                 if name in live}
        _write_records(found)
    return found


def _write_records(records: dict[str, dict[str, Any]]) -> None:
    if isinstance(records, _Unreadable):
        return
    path = _host_records_file()
    tmp = path.with_name(path.name + ".tmp")
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(records, indent=2, sort_keys=True))
        os.replace(tmp, path)
    except OSError as exc:
        logger.error("terminal: cannot write %s: %s", path, exc)


def _remember(name: str, record: dict[str, Any]) -> None:
    records = _records()
    records[name] = record
    _write_records(records)


def _forget(name: str) -> None:
    """Dropped the moment a session ends on purpose or on its own: what stays
    in the file is only what the owner would expect back. Its pastes go with
    it — a session that is gone can never be typed into again, so there is
    nothing left for those files' paths to reach."""
    records = _records()
    if records.pop(name, None) is not None:
        _write_records(records)
    with contextlib.suppress(OSError):
        shutil.rmtree(STATE_DIR / PASTE_DIR / name)


def _newest_session(directory: Path) -> Path | None:
    """omp names a session file `<ISO timestamp>_<id>.jsonl`, so the newest is
    the last by name — no stat call, and no tie for two written in one second."""
    with contextlib.suppress(OSError):
        if files := sorted(directory.rglob("*.jsonl")):
            return files[-1]
    return None


def _resume_args(key: str, name: str, record: dict[str, Any], *, resuming: bool) -> list[str]:
    """The flags that make this tab the same conversation it was before.

    Claude Code is given a session id we mint, so resuming it is that id again
    — and because `~/.claude/projects` is a Syncthing folder, the id resolves on
    the other box too. omp has no such flag, so each tab gets a session
    directory of its own under `STATE_DIR` and resumes the newest file in it;
    that directory syncs for the same reason.

    Mutates `record` for Claude Code: the minted id has to be written down, and
    this is the one place that knows it.
    """
    if key in CLAUDE_KEYS:
        record["session_id"] = record.get("session_id") or str(uuid.uuid4())
        return ["--resume" if resuming else "--session-id", record["session_id"]]
    if key in OMP_KEYS:
        directory = STATE_DIR / "omp" / name
        with contextlib.suppress(OSError):
            directory.mkdir(parents=True, exist_ok=True)
        args = ["--session-dir", str(directory)]
        if resuming and (previous := _newest_session(directory)):
            args += ["--resume", str(previous)]
        return args
    return []


def _launch_args(key: str, name: str, record: dict[str, Any], resume: Any) -> list[str]:
    """`_resume_args` for a fresh launch, or for a launch that reopens a past
    session. The id is validated and only ever becomes an argv element."""
    if resume is None:
        return _resume_args(key, name, record, resuming=False)
    if not isinstance(resume, str) or not transcripts.SAFE_ID.match(resume):
        raise TerminalError("not a session id")
    if key in CLAUDE_KEYS:
        # The restore path resumes record["session_id"], so the tab outlives a restart.
        record["session_id"] = resume
        return ["--resume", resume]
    if key in OMP_KEYS:
        path, _ = transcripts._find("oh-my-pi", resume)
        return [*_resume_args(key, name, record, resuming=False), "--resume", str(path)]
    raise TerminalError(f"{key!r} cannot resume a session")


def restore_sessions(
    table: dict[str, dict[str, Any]],
    token: str,
    *,
    dream_toml: str | None = None,
    cols: int = 80,
    rows: int = 24,
) -> list[str]:
    """Start again every remembered session tmux does not already have.

    Called on every connect rather than once at boot: the tmux server dies with
    a reboot or a logout, and the first page to open afterwards is exactly when
    the tabs should come back. The second socket of that page finds a server
    that is no longer empty and does nothing, so two connects cannot double a
    tab; tmux refusing a name it already has is the backstop.

    A launcher that has since left the table, or a name that is not ours, is
    forgotten. A session that simply fails to start (a cwd that exists only on
    the other box) is kept and tried again next time.

    Nothing is restored while the tmux server still holds a session: a
    remembered name missing from a *live* server is one whose program ended
    with nobody attached to notice, and bringing that back would be resurrecting
    a terminal the owner watched finish. A server with nothing in it is the only
    unambiguous "this box was restarted".
    """
    records = _records()
    live = _list_sessions()
    if live:
        return []
    restored: list[str] = []
    for name, record in sorted(records.items()):
        key = str(record.get("key", ""))
        if not SESSION_RE.match(name) or key not in table:
            _forget(name)
            continue
        cwd = str(record.get("cwd") or table[key]["cwd"])
        try:
            _create_session(
                name, table[key], token, cwd, cols, rows,
                key=key, dream_toml=dream_toml,
                extra=_resume_args(key, name, record, resuming=True),
            )
        except TerminalError as exc:
            logger.warning("terminal: could not restore %s: %s", name, exc)
            continue
        restored.append(name)
    return restored


def _create_session(
    name: str,
    spec: dict[str, Any],
    token: str,
    cwd: str,
    cols: int,
    rows: int,
    *,
    key: str = "",
    dream_toml: str | None = None,
    extra: list[str] | None = None,
) -> None:
    # The server forks from whichever client first needs one, and inherits that
    # client's cgroup for as long as it lives — so the scope goes on the first
    # `new-session` and never on a later one, which only talks to a server that
    # is already placed.
    # Everything this program's environment adds goes in as `-e`, never
    # through the client's environment: a server that is already running builds
    # a pane from its own global environment — the one the *first* session's
    # client had — and copies only `update-environment` names from any later
    # client. Measured 2026-09-21: a variable set for the second session never
    # reached it, and the first session's did reach every later one, so the
    # token a gated launcher is handed leaked into every pane after it. The
    # client itself runs with no token and no table environment at all.
    base = _child_env({"env": {}, "token_env": None}, "")
    full = _child_env(spec, token)
    own = {"PATH": full["PATH"], "TERM": TERM_NAME, **spec["env"], **_desktop_env()}
    if spec["token_env"]:
        # ponytail: the token rides the short-lived client's argv, which another
        # local user could read in /proc; a token file the launcher reads is the
        # upgrade if this box ever has a second user.
        own[spec["token_env"]] = token
    pane_env = [arg for k, v in own.items() for arg in ("-e", f"{k}={v}")]
    result = _tmux(
        "new-session", "-d", "-s", name, "-x", str(cols), "-y", str(rows), "-c", cwd,
        *pane_env,
        "--", *_argv_for(key, spec, dream_toml, extra),
        env=base,
        scope=not _list_sessions(),
    )
    if result.returncode != 0:
        raise TerminalError(result.stderr.strip() or "tmux refused the session")


class Attachment:
    """One socket's live view onto a tmux session: a PTY running `tmux attach`.

    Ending this detaches that one client; the session it was watching runs on
    exactly as before, because whether it lives is no longer this object's
    business — only `stop`, or the program inside it exiting, decides that.
    """

    def __init__(self, name: str, cols: int, rows: int) -> None:
        self.name = name
        self.master, slave = pty.openpty()
        try:
            _set_size(self.master, cols, rows)
            self.proc = subprocess.Popen(  # noqa: S603 - argv is fixed; name is validated before this runs
                ["tmux", "-L", TMUX_SOCKET, "-f", str(TMUX_CONF), "attach", "-t", f"={name}"],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                # The attach client needs no launcher environment — that is the
                # session's child's, set once at create time — but it does need
                # a TERM it can look up, which the gateway's own service has not
                # got.
                env={**os.environ, "TERM": TERM_NAME},
                # Its own session and controlling terminal: a SIGHUP meant to
                # detach this one client is never mistaken for one hanging up
                # the gateway process itself.
                start_new_session=True,
            )
        except BaseException:
            os.close(self.master)
            raise
        finally:
            os.close(slave)

    def write(self, text: str) -> None:
        os.write(self.master, text.encode())

    def resize(self, cols: int, rows: int) -> None:
        _set_size(self.master, cols, rows)
        # The kernel signals a size change only to a terminal's foreground
        # process group, and this client has none: its own session was started
        # without ever acquiring the pty as a controlling terminal. Unsignalled,
        # tmux never re-reads the size and keeps painting at the one it attached
        # with — the blank rows under a reopened cockpit terminal.
        with contextlib.suppress(ProcessLookupError):
            self.proc.send_signal(signal.SIGWINCH)

    def detach(self) -> None:
        """SIGHUP is what a tmux client reads as its terminal going away: it
        detaches and exits, and — unlike the old `Session.close` this
        replaces — never touches the session it was attached to."""
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(os.getpgid(self.proc.pid), signal.SIGHUP)
        try:
            self.proc.wait(timeout=KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(timeout=KILL_GRACE_S)
        with contextlib.suppress(OSError):
            os.close(self.master)


# Every open `/terminal` socket, so a `sessions` change can reach all of them
# and not only whichever one caused it. Membership tracks `serve()` calls
# one-to-one; a connection removes itself in that function's `finally`.
_CONNECTIONS: set[Any] = set()


async def _watch_sessions(connection, table: Callable[[], dict[str, dict[str, Any]]]) -> None:
    """Re-send this socket the `sessions` frame whenever it changes.

    The frame sent on connect is the baseline, so the first read only records
    it. `table` is read on every pass because an `add_custom` on this socket
    replaces the table this connection holds.
    """
    # ponytail: one poll per open socket, two tmux processes a second for a
    # cockpit with a tab open; one shared watcher if several pages stay open.
    last = None
    while True:
        frame = json.dumps(_sessions_frame(table()))
        if last is not None and frame != last:
            with contextlib.suppress(ConnectionClosed, OSError):
                await connection.send(frame)
        last = frame
        await asyncio.sleep(WATCH_S)


async def _broadcast_sessions(table: dict[str, dict[str, Any]]) -> None:
    frame = json.dumps(_sessions_frame(table))
    for conn in list(_CONNECTIONS):
        # One dead socket in the set must not stop the others from hearing
        # about a session that just appeared or disappeared.
        with contextlib.suppress(ConnectionClosed, OSError):
            await conn.send(frame)


async def _broadcast_launchers(table: dict[str, dict[str, Any]], default_path: Path) -> None:
    # ponytail: every other open tab's own `table` var stays the stale
    # in-memory dict it loaded at connect, so this only refreshes what each
    # tab's buttons show — launching a key added from elsewhere still needs
    # that tab to reconnect first. Fine for one owner, rarely two tabs open;
    # revisit if a second tab launching a same-second addition matters.
    frame = json.dumps(_launchers_frame(table, default_path))
    for conn in list(_CONNECTIONS):
        with contextlib.suppress(ConnectionClosed, OSError):
            await conn.send(frame)


async def serve(
    connection,
    token: str,
    table: dict[str, dict[str, Any]] | None = None,
    on_launch: Callable[[str], None] | None = None,
    dream_toml: str | None = None,
) -> None:
    """Run terminal control for the life of `connection`.

    A session this connection starts or attaches to outlives the connection
    itself, so almost nothing here is torn down in `finally` any more: only
    this one socket's own attachment detaches, never the tmux session behind
    it. `on_launch` is called with the key of every accepted `launch`, so the
    gateway can record it where the rest of the surface's activity is
    recorded. A refused key is logged here and never reaches that trail.
    """
    default_path = Path(os.environ.get("HAI_SURFACE_TERMINALS") or DEFAULT_TABLE)
    try:
        table = load_table(default_path) if table is None else table
    except TerminalError as exc:
        await connection.send(json.dumps({"error": str(exc)}))
        return

    _CONNECTIONS.add(connection)
    # The table announces itself, so the page's launcher buttons are built from
    # the allowlist rather than from a second list that can drift out of step.
    await connection.send(json.dumps(_launchers_frame(table, default_path)))
    cwd = _default_cwd(table)
    await connection.send(json.dumps(_listing(cwd)))
    # Before the first session list, so a page opening after a reboot is handed
    # its tabs already back rather than an empty row that fills in a beat later.
    restore_sessions(table, token, dream_toml=dream_toml)
    await connection.send(json.dumps(_sessions_frame(table)))
    watch = asyncio.create_task(_watch_sessions(connection, lambda: table))

    attached: str | None = None
    attachment: Attachment | None = None
    pump: asyncio.Task | None = None

    async def _detach() -> None:
        """Unwind this socket's own view, cancelling the pump first so it can
        never read the detach itself as the session having ended."""
        nonlocal attached, attachment, pump
        if pump:
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pump
        if attachment:
            attachment.detach()
        attached = attachment = pump = None

    try:
        async for raw in connection:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue

            if isinstance(msg.get("cd"), str):
                # Answered whether or not something is running: a directory
                # chosen now is where the next launcher starts.
                cwd = _resolve(msg["cd"])
                await connection.send(json.dumps(_listing(cwd)))
                continue

            if isinstance(msg.get("add_custom"), dict):
                spec_in = msg["add_custom"]
                key, command = spec_in.get("key"), spec_in.get("command")
                if not isinstance(key, str) or not isinstance(command, str):
                    err = {"error": "add_custom needs a key and a command"}
                    await connection.send(json.dumps(err))
                    continue
                try:
                    # shlex, not a raw split: the fixed command line is typed
                    # once and frozen, so it is parsed the way a shell would
                    # read it (quoting included), the same as any argv this
                    # table has ever held — never re-interpreted at launch.
                    argv = shlex.split(command)
                    table = add_custom_terminal(
                        key, spec_in.get("title") or key, argv, default_path=default_path
                    )
                except (TerminalError, ValueError) as exc:
                    await connection.send(json.dumps({"error": str(exc)}))
                    continue
                # This connection is already in _CONNECTIONS (added above), so
                # the broadcast is its own answer too — no separate direct reply.
                await _broadcast_launchers(table, default_path)
                continue

            if isinstance(msg.get("remove_custom"), str):
                try:
                    table = remove_custom_terminal(msg["remove_custom"], default_path=default_path)
                except TerminalError as exc:
                    await connection.send(json.dumps({"error": str(exc)}))
                    continue
                await _broadcast_launchers(table, default_path)
                continue

            if isinstance(msg.get("stop"), str):
                name = msg["stop"]
                if not SESSION_RE.match(name) or name not in _list_sessions():
                    await connection.send(json.dumps({"error": f"{name!r} is not a live session"}))
                    continue
                if attached == name:
                    await _detach()
                _tmux("kill-session", "-t", f"={name}")
                _forget(name)
                await connection.send(json.dumps({"stopped": name}))
                await _broadcast_sessions(table)
                continue

            if "launch" in msg:
                if attached is not None:
                    await connection.send(json.dumps({"error": "this socket is already attached"}))
                    continue
                key = msg["launch"]
                # A key that is not even a string is refused here rather than
                # skipped: every rejected launch has to leave the same visible
                # trail, or a probe learns which shapes fall through silently.
                spec = table.get(key) if isinstance(key, str) else None
                if spec is None:
                    # Named explicitly: the refusal is the security property, so
                    # it is visible in the log and on the page, not silent.
                    logger.warning("terminal: refused launcher %r", key)
                    await connection.send(json.dumps({
                        "error": f"{key!r} is not in terminals.toml",
                        "allowed": sorted(table),
                    }))
                    continue
                name = _next_name(key, _list_sessions())
                cols, rows = _dim(msg.get("cols"), 80), _dim(msg.get("rows"), 24)
                record: dict[str, Any] = {"key": key, "cwd": str(cwd)}
                try:
                    extra = _launch_args(key, name, record, msg.get("resume"))
                except (TerminalError, transcripts.TranscriptError) as exc:
                    await connection.send(json.dumps({"error": f"cannot resume: {exc}"}))
                    continue
                try:
                    _create_session(
                        name, spec, token, str(cwd), cols, rows,
                        key=key, dream_toml=dream_toml, extra=extra,
                    )
                except TerminalError as exc:
                    await connection.send(json.dumps({"error": f"could not start {key}: {exc}"}))
                    continue
                _remember(name, record)
                if on_launch:
                    on_launch(key)
                attachment = Attachment(name, cols, rows)
                attached = name
                await connection.send(json.dumps(
                    {"started": key, "session": name, "title": spec["title"]}
                ))
                pump = asyncio.create_task(_pump(connection, attachment, name, table))
                await _broadcast_sessions(table)
                continue

            if isinstance(msg.get("attach"), str):
                if attached is not None:
                    await connection.send(json.dumps({"error": "this socket is already attached"}))
                    continue
                name = msg["attach"]
                if not SESSION_RE.match(name) or name not in _list_sessions():
                    await connection.send(json.dumps({"error": f"{name!r} is not a live session"}))
                    continue
                key = SESSION_RE.match(name).group("key")
                cols, rows = _dim(msg.get("cols"), 80), _dim(msg.get("rows"), 24)
                attachment = Attachment(name, cols, rows)
                attached = name
                await connection.send(json.dumps({
                    "attached": name, "key": key, "title": table.get(key, {}).get("title", name),
                }))
                # Snapshotted before the live pump starts, so this is the pane
                # exactly as the last client left it and never a live frame
                # doubled into the history.
                history = _tmux("capture-pane", "-p", "-e", "-S", "-", "-t", f"={name}:")
                if history.returncode == 0 and history.stdout:
                    # capture-pane ends lines with a bare LF, which on the live
                    # stream means "down, same column"; the page no longer turns
                    # one into CR+LF (terminal.js), so the replay carries its own.
                    replay = history.stdout.replace("\n", "\r\n")
                    await connection.send(json.dumps({"output": replay}))
                pump = asyncio.create_task(_pump(connection, attachment, name, table))
                continue

            if isinstance(msg.get("paste_image"), dict):
                if attachment is None or attached is None:
                    # Nothing to type a path into: refuse rather than write a
                    # file for a paste no pane is there to receive.
                    await connection.send(json.dumps({"error": "no terminal attached for a paste"}))
                    continue
                paste = msg["paste_image"]
                ext = PASTE_MEDIA_TYPES.get(paste.get("type"))
                raw_b64 = paste.get("data")
                if ext is None or not isinstance(raw_b64, str):
                    await connection.send(json.dumps({"error": "unsupported image type"}))
                    continue
                try:
                    # `validate=True`: without it b64decode silently discards
                    # non-alphabet characters instead of refusing them.
                    data = base64.b64decode(raw_b64, validate=True)
                except binascii.Error:
                    await connection.send(json.dumps({"error": "malformed paste data"}))
                    continue
                if not data or len(data) > MAX_PASTE_BYTES:
                    await connection.send(json.dumps({"error": "paste too large"}))
                    continue
                # `attached` is a tmux session name this function itself
                # minted (`_next_name`) or already matched against SESSION_RE
                # and a live `tmux list-sessions` (the `attach` branch above)
                # — never a path the client names — so it is safe to use as a
                # directory component with no further check here.
                paste_dir = STATE_DIR / PASTE_DIR / attached
                try:
                    paste_dir.mkdir(parents=True, exist_ok=True)
                    dest = paste_dir / f"{uuid.uuid4().hex}.{ext}"
                    dest.write_bytes(data)
                except OSError as exc:
                    await connection.send(json.dumps({"error": f"could not save the image: {exc}"}))
                    continue
                # Fed the same way a keystroke is, so the pane sees an
                # ordinary typed path; the trailing space lets the owner keep
                # typing right after it without an extra press.
                attachment.write(f"{dest} ")
                continue

            if isinstance(msg.get("input"), str):
                if attachment:
                    attachment.write(msg["input"])
            elif isinstance(msg.get("resize"), list) and len(msg["resize"]) == 2:
                if attachment:
                    with contextlib.suppress(OSError, ValueError):
                        attachment.resize(*msg["resize"])
    except ConnectionClosed:
        pass
    finally:
        watch.cancel()
        await _detach()
        _CONNECTIONS.discard(connection)


async def _pump(
    connection, attachment: Attachment, name: str, table: dict[str, dict[str, Any]]
) -> None:
    """Attach PTY to socket, until this client's `tmux attach` ends.

    Cancellation (this socket detaching, by its own `stop` or by closing)
    unwinds through the `await`s below without ever reaching the `exit` send.
    Only the attach process ending on its own lands there — meaning tmux tore
    the session down while this client was still watching: the program inside
    it exited, or some other socket's `stop` reached it first.
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | None] = asyncio.Queue()
    # A read ends wherever the pty buffer did, often inside a multi-byte
    # character (Claude Code's ● and ⎿); decoding each read on its own turns
    # both halves into U+FFFD and shifts the rest of that row by a cell.
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def readable() -> None:
        try:
            data = os.read(attachment.master, READ_BYTES)
        except OSError:  # the attach client exited and the pty hung up
            data = b""
        queue.put_nowait(data or None)
        if not data:
            loop.remove_reader(attachment.master)

    loop.add_reader(attachment.master, readable)
    try:
        while (chunk := await queue.get()) is not None:
            if text := decoder.decode(chunk):
                await connection.send(json.dumps({"output": text}))
        # A server with nothing left is a poweroff or logout stopping the tmux
        # scope before this gateway: keep the record, so the tab comes back.
        # shortcut: a last session killed by hand outside the cockpit also comes back.
        if _list_sessions():
            _forget(name)
        # The real exit status lived inside tmux's pane and is gone with the
        # session; null is the honest answer, not a guess at a number.
        await connection.send(json.dumps({"exit": None, "session": name}))
        await _broadcast_sessions(table)
    except ConnectionClosed:
        pass
    finally:
        with contextlib.suppress(ValueError, OSError):
            loop.remove_reader(attachment.master)
