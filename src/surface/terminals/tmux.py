"""Our own tmux server: sessions, their states, held messages and the spawn of a pane."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import termios
import threading
import time
from pathlib import Path
from typing import Any

from surface.pronis_env import env as read_env
from surface.sources import read_dial
from surface.terminals import claude_profile, clipboard
from surface.terminals.table import TerminalError

logger = logging.getLogger(__name__)

# Where the owner's own tools live, prepended to the child's PATH.
# omp alone has been installed by bun, a mise shim and npm on different boxes.
USER_BIN = (
    Path.home() / ".bun" / "bin",
    Path.home() / ".local" / "bin",
    Path.home() / ".local" / "share" / "mise" / "shims",
    Path.home() / ".npm-global" / "bin",
)

#: Launcher programs a composition companion app (machine/install/companions.py) installs,
#: by the companion id that installs them; a tab missing one offers the install.
COMPANION_PROGRAMS = {"omp", "claude"}

# Our own tmux server, never the owner's interactive one: every session this
# module creates lives behind this socket name, under this config, so a
# `kill-server` in a test's teardown can never reach a real session. Tests
# monkeypatch TMUX_SOCKET; nothing here needs its own copy of the config.
TMUX_SOCKET = "cockpit"
#: The socket an older surface started its server on (plan F5, D.196): while that
#: server is up and ours is not, every call goes to it, so a box that took this
#: code before its setup run keeps its open tabs. Setup ends it; read until R7.
#: Keyed by TMUX_SOCKET, so a test that renames the socket never reaches an old one.
OLD_SOCKETS = {"cockpit": "hai"}
TMUX_CONF = Path(__file__).resolve().parent.parent.parent.parent / "terminal.tmux.conf"

# `<key>` is whatever terminals.toml allows, which may itself contain hyphens
# (`omp-door`); the trailing `-<n>` is what a launch or attach is checked
# against, so the group is greedy and lets the final `-\d+` claim the digits.
# A name an older surface minted carries a `hai-` prefix (`hai-claude-1`); both
# spellings are ours until R7 (plan F5), and `plain_name` drops it.
SESSION_RE = re.compile(r"^(?:hai-)?(?P<key>[a-z0-9_-]+)-(?P<n>\d+)\Z")

#: Launcher ids renamed in plan F9 (old -> new). A tab, a record or an omp session folder
#: made under an old id keeps its name until it is restored; every reader of a key reads
#: it through `canonical_key`, so the old tab opens under the new launcher. Read until R7.
OLD_KEYS = {"omp-hai": "omp-door", "claude-hai": "claude-shared"}


def canonical_key(key: str) -> str:
    """`key` as terminals.toml names it today: `omp-door` is `omp-door`."""
    return OLD_KEYS.get(key, key)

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
#: values the page is handed from it. The composition's `machine/policy/pane_state.sh` is
#: the writer; anything else a program in the pane puts there reads as none.
STATE_OPTION = "@hai_state"

#: When `STATE_OPTION` last changed value (same writer), handed to the page as
#: `since`: a finished tab's "seen" is keyed to it, so it survives a reload and
#: resets on the next finish (`cockpit/terminal.js` paint).
STATE_AT_OPTION = "@hai_state_at"
STATES = frozenset({"working", "waiting", "done"})

#: What a shell tab last did (working, waiting, quiet, done) and since when: no hook speaks
#: for a shell, so `shell_tab` reads the kernel and keeps the edge here, on the
#: pane, where it outlives the gateway and ends with the shell.
SHELL_STATE_OPTION = "@shell_state"

#: The Claude Code launchers: `[terminals.claude]`, the owner's own as he runs it
#: everywhere else, and `[terminals.claude-shared]`, the same binary with this
#: composition's configuration and none of his. Both mint and resume a session id
#: and both follow the dial — the difference between them is which settings,
#: setting sources and MCP servers load, which argv already carries.
CLAUDE_KEYS = frozenset({"claude", "claude-shared"})

#: Launchers that are a script running to its end, with no hook to say so: the
#: live program is the state, so a tab of one reads working until it exits.
SCRIPT_KEYS = frozenset({"install"})

#: What Experimental buys that no other dial position does (`trust.py`'s
#: `skip_local_permissions`) — dropped into this launcher's argv, never into
#: `omp`/`omp-door`'s, which keep their own gate (`--hook`) regardless of dial.
#: It offers bypass mode (Shift+Tab reaches it) without starting in it: the tab
#: opens in the mode its settings give (`claude`: the person's own `defaultMode`;
#: `claude-shared`: the shared settings, which name none), so the dial alone never
#: puts a tab in bypass (owner, 2026-12-23).
SKIP_PERMISSIONS_FLAG = "--allow-dangerously-skip-permissions"

#: The variables that reach the owner's desktop. A pane gets none of them: its `xclip`,
#: `xsel`, `wl-copy` and `wl-paste` are shims asking the gateway, which holds the display
#: and answers only while the cockpit window has the focus (`terminals/clipboard.py`). The
#: gateway reads them fresh at every use, because the user manager starts it before the
#: desktop session has exported them — a value taken from this process's own environment
#: is the one it booted with, which is none, and a pane started from it said "copied to
#: tmux buffer" for every copy on 2026-09-21. `PRONIS_TAB_DISPLAY=1` on
#: `pronis-surface.service` gives a box's panes the display again (GUI programs started
#: from a tab), and with it the real clipboard tools, unguarded.
#: How long the user manager may take to list its environment.
DESKTOP_ENV_TIMEOUT_S = 3.0
DESKTOP_VARS = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY")


def _desktop_env() -> dict[str, str]:
    """The desktop's display variables as the user manager holds them now,
    over whatever this process started with."""
    found = {k: os.environ[k] for k in DESKTOP_VARS if os.environ.get(k)}
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        listed = subprocess.run(
            ["systemctl", "--user", "show-environment"],
            capture_output=True, text=True, timeout=DESKTOP_ENV_TIMEOUT_S, check=False,
        ).stdout
        for line in listed.splitlines():
            name, _, value = line.partition("=")
            if name in DESKTOP_VARS and value:
                found[name] = value
    return found


def _panes_see_display() -> bool:
    return read_env("PRONIS_TAB_DISPLAY") == "1"


def _pane_desktop() -> dict[str, str]:
    """What a new pane's environment gets of the desktop: the clipboard shim's way in and
    its directory first on PATH (`own`'s PATH is put behind it by the caller), and the
    display only where the box opted in."""
    if _panes_see_display():
        return _desktop_env()
    # Claude Code runs no opener for a clicked link when it sees neither a display nor `BROWSER`;
    # `xdg-open` here is the one beside the clipboard shims, which asks the desktop session.
    return {"PRONIS_CLIPBOARD_SOCKET": str(clipboard.socket_path()), "BROWSER": "xdg-open"}


def _child_env(spec: dict[str, Any], token: str) -> dict[str, str]:
    env = {**os.environ, **spec["env"], "TERM": TERM_NAME}
    # systemd's user manager hands a service a PATH of system directories only,
    # and the launchers here are tools installed under the owner's home: `omp`
    # is a bun script whose `#!/usr/bin/env bun` fails outright without them.
    path = [str(d) for d in USER_BIN] + (env.get("PATH") or os.defpath).split(os.pathsep)
    env["PATH"] = os.pathsep.join(dict.fromkeys(p for p in path if p))
    if spec["token_env"]:
        env.update({spec["token_env"]: token})
    return env


def _carry_old_names() -> None:
    """A server started before the rename holds the gateway's settings as `HAI_X` in
    its global environment, which every pane is built from and nothing reads any
    more: each gets its `PRONIS_X` name there too, unless that name is already set.
    shortcut: needed only until no cockpit server older than the rename runs (the
    box's next reboot); delete it with the old names' last reader."""
    shown = _tmux("show-environment", "-g")
    if shown.returncode != 0:
        return
    held = dict(line.split("=", 1) for line in shown.stdout.splitlines() if "=" in line)
    for old, value in held.items():
        new = "PRONIS_" + old.removeprefix("HAI_")
        if old.startswith("HAI_") and new not in held:
            _tmux("set-environment", "-g", new, value)


def installed(spec: dict[str, Any]) -> bool:
    """Whether the launcher's program is on the PATH its tab gets."""
    return shutil.which(spec["argv"][0], path=_child_env(spec, "")["PATH"]) is not None


def companion(spec: dict[str, Any]) -> str | None:
    """The companion id that installs the launcher's program, if one does."""
    name = Path(spec["argv"][0]).name
    return name if name in COMPANION_PROGRAMS else None


#: How the first session is started, and the reason terminals survive a restart
#: of this gateway. A tmux server forked from here lands in
#: `pronis-surface.service`'s cgroup, and systemd's default `KillMode=control-group`
#: kills that whole cgroup on stop — so `systemctl restart pronis-surface` took six
#: live agent sessions with it on 2026-09-17. Starting the server inside a
#: transient scope of its own puts it outside this unit: the scope is the
#: server's own cgroup, systemd collects it when the server exits, and restarting,
#: reloading or crashing this gateway no longer reaches a single terminal.
SCOPE_RUN = (
    "systemd-run", "--user", "--scope", "--quiet", "--collect",
    "--description=Terminal tmux server",
)


def _tmux(
    *args: str,
    env: dict[str, str] | None = None,
    timeout: float = 5.0,
    scope: bool = False,
    stdin: str | None = None,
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
    argv = ["tmux", "-L", socket_name(), "-f", str(TMUX_CONF), *args]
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
            input=stdin,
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


class TmuxUnreachable(TerminalError):
    """tmux could not be asked: a timeout or an error that is not "no server".
    A server may well be alive behind it, so nobody may start another."""


#: tmux's ways of saying nothing listens on the socket path: the file is there
#: with no server behind it, the file is gone, or the server was going down as
#: we connected (a `kill-server` just before reads that way).
_NO_SERVER = re.compile(
    r"no server running on|server exited unexpectedly|error connecting to .*\((No such file or directory|Connection refused)\)"
)


def _no_server(result: subprocess.CompletedProcess[str]) -> bool:
    # 127 is `_tmux`'s answer for a box with no tmux binary: nothing to be live.
    return result.returncode == 127 or bool(_NO_SERVER.search(result.stderr))


def _socket_dir() -> Path:
    return Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.getuid()}"


def _answers(path: Path) -> bool:
    """Whether a server listens at `path`: a connect, never the file, which tmux leaves behind when it exits."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(1.0)
        try:
            probe.connect(str(path))
        except OSError:
            return False
    return True


def _listeners(path: Path) -> set[str]:
    """The inodes listening on `path`, found even after its file was removed or replaced."""
    # Num RefCount Protocol Flags Type St Inode Path; flags 00010000 is a listener.
    rows = (line.split(None, 7) for line in Path("/proc/net/unix").read_text().splitlines()[1:])
    return {r[6] for r in rows if len(r) == 8 and r[3] == "00010000" and r[7] == str(path)}


def socket_name() -> str:
    """The socket every call goes to: `TMUX_SOCKET`, or the old one while a server
    an older surface started still listens there (its file present or orphaned) and
    none listens on ours. Asked at every call, never cached: setup's switch ends
    the old server under a running gateway."""
    old, folder = OLD_SOCKETS.get(TMUX_SOCKET), _socket_dir()
    if not old or _answers(folder / TMUX_SOCKET):
        return TMUX_SOCKET
    with contextlib.suppress(OSError):
        if _answers(folder / old) or _listeners(folder / old):
            return old
    return TMUX_SOCKET


def plain_name(name: str) -> str:
    """A session name without the `hai-` an older surface gave it, under today's launcher id:
    `hai-claude-1` is `claude-1`, `claude-shared-4` is `claude-shared-4`."""
    m = SESSION_RE.match(name)
    return f"{canonical_key(m['key'])}-{m['n']}" if m else name


def _socket_path() -> Path:
    return _socket_dir() / socket_name()


def _revive_orphan() -> bool:
    """Make a server whose socket file was removed or replaced reachable again.

    The server keeps listening on the unlinked inode, its agents running, while
    the path points at nothing; a fresh `new-session` would start a second
    server beside it (2026-11-24, four duplicate agents). tmux's own remedy, from
    its manual: SIGUSR1 makes the server recreate the socket. The server is found
    by inode, never by command line: `/proc/net/unix` names the listeners on our
    path, `/proc/<pid>/fd` the process holding one.
    """
    path = _socket_path()
    try:
        inodes = _listeners(path)
        if not inodes:
            return False
        uid = os.getuid()
        for proc in Path("/proc").glob("[0-9]*"):
            try:
                if proc.stat().st_uid != uid:
                    continue
                held = {os.readlink(fd) for fd in (proc / "fd").iterdir()}
            except OSError:
                continue
            if any(f"socket:[{inode}]" in held for inode in inodes):
                os.kill(int(proc.name), signal.SIGUSR1)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if path.exists():
                        return True
                    time.sleep(0.05)
                return False
    except OSError:
        logger.warning("terminal: could not look for an orphaned tmux server", exc_info=True)
    return False


def _list_sessions() -> dict[str, str]:
    """Session name to its cwd, straight from tmux — the one source of truth
    for what is live, so nothing here can drift from it the way a cached
    registry would the moment a session ends outside our own code path.

    `{}` means no server is running. A failure that proves nothing about the
    server (a timeout under memory pressure) raises `TmuxUnreachable`: read as
    an empty server it made `restore_sessions` start every tab again beside
    the live ones.
    """
    args = ("list-sessions", "-F", "#{session_name}\t#{session_path}")
    result = _tmux(*args)
    if result.returncode != 0 and _no_server(result) and _revive_orphan():
        result = _tmux(*args)
    if result.returncode != 0:
        if _no_server(result):
            return {}
        raise TmuxUnreachable(f"tmux did not answer: {result.stderr.strip() or result.returncode}")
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
SHELL_PROGRAMS = frozenset({"sh", "bash", "zsh", "dash", "fish", "bwrap"})


#: CPU ticks a command must spend between two readings to count as working: at
#: 100 Hz and `shutdown.POLL_S` of 5 s, about 1% of a core. A server waiting for
#: a request, or a loop sleeping on a condition, stays under it.
CPU_MIN_TICKS = 5


def _children(pid: str, proc: Path) -> list[str]:
    try:
        return " ".join(f.read_text() for f in (proc / pid / "task").glob("*/children")).split()
    except OSError:
        return []


def _stat(pid: str, proc: Path) -> tuple[str, list[str]] | None:
    """`(comm, the fields after it)`, the first of those being the state."""
    try:
        # The kernel cuts a name at 15 bytes, which can be the middle of a letter.
        comm, _, rest = (proc / pid / "stat").read_text(errors="replace").partition("(")[2].rpartition(")")
    except OSError:
        return None
    return comm, rest.split()


def _commands(pid: str, proc: Path) -> list[str]:
    """The live shells directly under the pane's program `pid`."""
    out = []
    for child in _children(pid, proc):
        stat = _stat(child, proc)
        # A zombie has ended and only waits to be reaped.
        if stat and stat[0] in SHELL_PROGRAMS and stat[1][:1] != ["Z"]:
            out.append(child)
    return out


def runs_shell(pid: str, proc: Path = Path("/proc")) -> bool:
    """Whether the pane's program `pid` has a command running under it.

    Only a direct child counts, and only while the agent is done: then it is a
    command left in the background (a watch loop, a dev server), and the tab
    keeps its unread green until it ends (`cockpit/terminal.js` paint).
    """
    return bool(_commands(pid, proc))


def command_ticks(pid: str, proc: Path = Path("/proc")) -> int | None:
    """CPU ticks spent so far by the commands under `pid` and everything under
    them, reaped children included; None with no command running."""
    todo = _commands(pid, proc)
    if not todo:
        return None
    total = 0
    while todo:
        child = todo.pop()
        stat = _stat(child, proc)
        if stat:
            with contextlib.suppress(ValueError, IndexError):
                # After `)`: state is 0, utime stime cutime cstime are 11 to 14.
                total += sum(int(n) for n in stat[1][11:15])
        todo.extend(_children(child, proc))
    return total


#: How old a child of a shell at its prompt must be to count as a job left running:
#: a zsh prompt that reads git in the background starts one after every command, for
#: well under a second (seen with oh-my-zsh, 2026-12-31).
JOB_MIN_S = 2.0


def _age_s(stat: list[str]) -> float:
    # After `)`, starttime is 19, in ticks since boot, sleep included.
    return time.clock_gettime(time.CLOCK_BOOTTIME) - int(stat[19]) / os.sysconf("SC_CLK_TCK")


def _asks(pid: str, proc: Path) -> bool:
    """Whether `pid` sits in a blocking read of its terminal.

    `wait_woken` is where the kernel parks a terminal read, and a network read
    too: a program holding a socket is not believed."""
    try:
        if (proc / pid / "wchan").read_text() != "wait_woken":
            return False
        return not any(os.readlink(fd).startswith("socket:") for fd in (proc / pid / "fd").iterdir())
    except OSError:
        return False


def _tty_flags(tty: str) -> int | None:
    """The terminal's local modes (termios' lflag); None when it is gone."""
    try:
        fd = os.open(tty, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        return termios.tcgetattr(fd)[3]
    except termios.error:
        return None
    finally:
        os.close(fd)


def _in_front(pid: str, foreground: str, proc: Path) -> list[tuple[str, list[str]]]:
    """`(pid, stat fields)` of every process under the shell `pid` in the group `foreground`."""
    out, todo = [], _children(pid, proc)
    while todo:
        child = todo.pop()
        stat = _stat(child, proc)
        if stat and stat[1][2] == foreground:
            out.append((child, stat[1]))
        todo.extend(_children(child, proc))
    return out


def shell_state(pid: str, tty: str, *, drawing: bool, proc: Path = Path("/proc")) -> tuple[str, bool]:
    """`(state, jobs)` of the interactive shell `pid`, from the kernel alone.

    `state` is "prompt", "working", "waiting" (its command wants a line or a
    password) or "" (a full-screen program sitting quiet: an editor, a pager, an
    ssh session; whether it waits or works cannot be told from outside). `jobs`
    is whether a job left in the background is running.

    shortcut: a shell started inside the shell reads as the command it is, and
    what the shell does itself (`read`, `x=$(...)`, a loop of its own commands)
    as the prompt; shell hooks would tell, at the price of writing into the
    owner's shell configuration.
    """
    stat = _stat(pid, proc)
    if not stat:
        return "", False
    # After `)`: state, ppid, pgrp, session, tty_nr, tpgid.
    pgrp, tty_nr, foreground = stat[1][2], stat[1][4], stat[1][5]
    if foreground == pgrp:
        kids = [s[1] for c in _children(pid, proc) if (s := _stat(c, proc))]
        # Job control gives every job a process group of its own.
        return "prompt", any(k[2] != pgrp and k[4] == tty_nr and k[0] not in "ZTt"
                             and _age_s(k) >= JOB_MIN_S for k in kids)
    flags = _tty_flags(tty)
    if flags is None:
        return "", False
    if not flags & termios.ICANON:
        return ("working" if drawing else ""), False
    if not flags & termios.ECHO:
        return "waiting", False  # a password prompt: `sudo` runs as root and shows nothing else
    asks = any(_asks(child, proc) for child, _ in _in_front(pid, foreground, proc))
    return ("waiting" if asks else "working"), False


def command_began(pid: str, proc: Path = Path("/proc")) -> int | None:
    """When the command in front of the shell `pid` started, in nanoseconds like
    `STATE_AT_OPTION`; None at the prompt. The oldest process still there dates it: a
    pipe's first program, which names the group, often ends before the rest."""
    stat = _stat(pid, proc)
    if not stat or stat[1][5] == stat[1][2]:
        return None
    ages = [_age_s(fields) for _, fields in _in_front(pid, stat[1][5], proc)]
    return time.time_ns() - int(max(ages) * 1e9) if ages else None


def shell_tab(name: str, pid: str, tty: str, kept: str, activity: float | None) -> tuple[str, str, bool]:
    """`(state, since, jobs)` for the tab row, `kept` being its `SHELL_STATE_OPTION`.

    A shell nothing was run in has no state, like an agent nobody has prompted;
    one whose command ended is done, stamped once so the page can tell a finish
    it has shown from a new one.
    """
    drawing = activity is not None and time.time() - activity <= ACTIVE_WITHIN_S
    state, jobs = shell_state(pid, tty, drawing=drawing)
    was, _, since = kept.partition(" ")
    prompt = state == "prompt"
    now = (state or "quiet") if not prompt else "done" if was else ""
    if now != was:
        since = str(time.time_ns())
        _tmux("set-option", "-p", "-t", f"={name}:", SHELL_STATE_OPTION, f"{now} {since}")
    if prompt:
        state = "done" if now or jobs else ""
    return state, since, jobs


#: Where `machine/policy/pane_state.sh` records a pane's running subagents, one
#: file per agent, and how long such a file is believed. A subagent that died
#: without its stop hook (the agent killed, the hook swallowed) stops counting
#: after this; nothing else would ever remove its file.
SUBAGENT_DIR = Path.home() / ".local" / "state" / "pronis" / "subagents"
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
    *, now: float, seen: dict[str, int], proc: Path = Path("/proc"), root: Path | None = None
) -> list[str]:
    """Sessions whose agent has work running after its turn ended.

    An agent that has said anything (`@hai_state` set) and is still alive, with
    a subagent between its start and stop hooks, or a command under it (a
    background Bash) that spent `CPU_MIN_TICKS` since the last reading. `seen`
    holds that reading, pane to ticks, and is rewritten here; a command with no
    reading yet counts. A dead pane never counts.
    """
    result = _tmux(
        "list-panes", "-a", "-F",
        f"#{{session_name}}\t#{{pane_id}}\t#{{pane_pid}}\t#{{pane_dead}}\t#{{{STATE_OPTION}}}",
    )
    if result.returncode != 0:
        return []
    out, reading = [], {}
    for line in result.stdout.splitlines():
        name, pane, pid, dead, state = (line.split("\t") + [""] * 5)[:5]
        if not SESSION_RE.match(name) or dead == "1" or state not in STATES:
            continue
        ticks = command_ticks(pid, proc)
        working = ticks is not None and (pane not in seen or ticks - seen[pane] >= CPU_MIN_TICKS)
        if ticks is not None:
            reading[pane] = ticks
        if working or has_subagents(pane, now=now, root=root):
            out.append(name)
    seen.clear()
    seen.update(reading)
    return sorted(set(out))


def effective_state(
    state: str, activity: float | None, *, now: float | None = None,
    stale_s: float = STALE_WORKING_S, name: str = "",
) -> str:
    """What the pane is really doing: the hooks' word, with `working` expiring.

    The hooks are edges — one write when a turn starts, one when it ends — so a
    missed end is believed forever. Output is the other half of the reading:
    a working agent redraws, a dead one does not.

    A live `SCRIPT_KEYS` session (`name`) is working however quiet it is (a
    download prints nothing for minutes), unless it says it waits for an answer.
    """
    match = SESSION_RE.match(name)
    if match and canonical_key(match.group("key")) in SCRIPT_KEYS and state not in ("waiting", "done"):
        return "working"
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
    started, is simply absent; a tmux that did not answer raises
    `TmuxUnreachable`, since "no terminals" would let the idle shutdown power
    off under working agents.
    """
    # A hooked agent reports its session id at start but no state until its
    # first prompt: read as `idle`, or the owner typing into a fresh tab lit
    # the orb as working. A program that ended is done, whatever it last said.
    state = f"#{{?pane_dead,done,#{{?{STATE_OPTION},#{{{STATE_OPTION}}},#{{?@hai_session,idle,}}}}}}"
    result = _tmux(
        "list-windows", "-a", "-F", f"#{{session_name}}\t#{{window_activity}}\t{state}"
    )
    if result.returncode != 0:
        if _no_server(result):
            return []
        raise TmuxUnreachable(f"tmux did not answer: {result.stderr.strip() or result.returncode}")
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
        and state not in ("done", "waiting", "idle")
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


def held_message(screen: str) -> dict | None:
    """Who sent the message the dialog in `screen` holds, and its text as drawn there.

    The name is the one the sender claims. Claude Code (2.1.346) clips each line of the
    text and ends a clipped one with its own count of lines and characters. None when no
    dialog laid out this way is on screen.
    """
    _, found, dialog = screen.rpartition(HELD_TITLE)
    parts = re.split(r"^ *╌{10,} *$", dialog, flags=re.MULTILINE)
    if not found or len(parts) < 3:
        return None
    head = " ".join(parts[0].split())
    sender = re.search(r"\(peer claims name: (.+?)\)(?: |$)", head) or re.search(r": from (\S+)", head)
    rows = [line.strip() for line in parts[1].splitlines()]
    body = "\n".join(row[1:].strip() for row in rows if row.startswith("│")).strip()
    return {"from": sender[1] if sender else "", "body": body} if body else None


def _pane_screen(name: str) -> str:
    """What cockpit terminal `name` shows now; empty when there is no such terminal."""
    if not SESSION_RE.match(name):
        return ""
    # `=name:` is tmux's exact session match: bare `claude-1` also finds `claude-10`.
    shown = _tmux("capture-pane", "-p", "-t", f"={name}:")
    return shown.stdout if shown.returncode == 0 else ""


def read_held_message(name: str) -> dict:
    """Whether cockpit terminal `name` has a held-message dialog up, and its message.

    Claude Code drops a message nobody answers (after 5 minutes, unless set otherwise), so
    a dialog seen once is not one still open. `message` is None when the dialog is up but
    unreadable: drawn another way, or behind the transcript view (ctrl+o), whose last line
    says a dialog is waiting.
    """
    screen = _pane_screen(name)
    asking = held_message_keys(screen, "deny") is not None
    last = screen.strip().rpartition("\n")[2].strip()
    return {"open": asking or last.startswith("dialog waiting"),
            "message": held_message(screen) if asking else None}


def answer_held_message(name: str, decision: str, shown: dict | None = None) -> bool:
    """Answer the held-message dialog in cockpit terminal `name`; False if it is not up.

    `shown` is the message the owner read when answering: a dialog that has moved on to
    another message is left alone.
    """
    screen = _pane_screen(name)
    keys = held_message_keys(screen, decision)
    if keys is None or (shown and held_message(screen) != shown):
        return False
    return _tmux("send-keys", "-t", f"={name}:", *keys).returncode == 0


#: Claude Code's folder-trust dialog (2.1.311): its two options, top first. Trust in the
#: home folder is kept for one session only, so every tab started there shows it again.
TRUST_OPTIONS = ("No, exit", "Yes, I trust this folder")


def accept_home_trust(name: str, cwd: str, *, timeout: float = 60.0, poll: float = 0.5) -> bool:
    """Pick "Yes" on the trust dialog of tab `name` if it opened in the home folder.

    The owner chose that folder for the tab; any other folder keeps the dialog, whose
    answer Claude Code persists. Polls until the dialog shows with its focus on an
    option, Claude's input box comes up, or `timeout` passes; True once keys were sent.
    """
    if not SESSION_RE.match(name) or Path(cwd).resolve() != Path.home().resolve():
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        shown = _tmux("capture-pane", "-p", "-t", f"={name}:")
        if shown.returncode != 0:
            return False
        focused = next(
            (i for line in shown.stdout.splitlines() if "❯" in line
             for i, option in enumerate(TRUST_OPTIONS) if option in line),
            None,
        )
        if focused is not None:
            keys = [*(["Down"] if focused == 0 else []), "Enter"]
            return _tmux("send-keys", "-t", f"={name}:", *keys).returncode == 0
        if _input_ready(name):
            return False
        time.sleep(poll)
    return False


#: What a launch may type into a fresh Claude Code's input box, in characters. Claude
#: Code 2.1 folds a paste of five lines or more, or past 700-900 characters at any width,
#: into "[Pasted text #1]", which the owner cannot read before sending (measured
#: 2026-10-30): one line, under this.
PREFILL_MAX = 700

#: Claude's input box as `capture-pane` shows it: the marker alone or followed by its
#: no-break space, where an empty box shows a dimmed hint (`❯ Try "..."`) that a paste
#: replaces. It counts only between two rules (`_input_ready`), so a dialog's `❯ 1. Yes`
#: is never typed into.
_INPUT_READY = re.compile("^❯(\u00a0.*)?$")
_RULE = "─"
_PASTES = itertools.count()


def clean_prefill(text: str, cap: int = PREFILL_MAX) -> str:
    """`text` as one capped line: control characters dropped (an ESC could end the
    bracketed paste early and run the rest as keys), every run of whitespace a space.
    `cap` is the prefill's own unless the caller has a reason for a longer one."""
    kept = "".join(c if c.isprintable() else " " for c in text)
    return " ".join(kept.split())[:cap]


def _input_ready(name: str) -> bool:
    shown = _tmux("capture-pane", "-p", "-t", f"={name}:")
    if shown.returncode != 0:
        return False
    lines = [line.rstrip(" \t") for line in shown.stdout.splitlines()]
    return any(
        _INPUT_READY.match(line)
        and lines[i - 1].startswith(_RULE) and lines[i + 1].startswith(_RULE)
        for i, line in enumerate(lines[1:-1], start=1)
    )


async def prefill_claude(name: str, text: str, timeout: float = 60.0, poll: float = 0.5) -> bool:
    """Type `text` into Claude's input box in session `name`, without submitting.

    Waits (off the socket loop) until the empty box is up, then pastes the text as
    one line (`clean_prefill`) with bracketed paste, so no character of it is read
    as a key. It goes through a tmux buffer on stdin, never a command line. False,
    and the session left untouched, if the box never came up.
    """
    if not SESSION_RE.match(name):
        return False
    deadline = time.monotonic() + timeout
    while not await asyncio.to_thread(_input_ready, name):
        if time.monotonic() >= deadline:
            logger.warning("terminal: %s never showed Claude's input box; nothing typed", name)
            return False
        await asyncio.sleep(poll)
    buf = f"hai-prefill-{os.getpid()}-{next(_PASTES)}"
    loaded = await asyncio.to_thread(
        _tmux, "load-buffer", "-b", buf, "-", stdin=clean_prefill(text)
    )
    if loaded.returncode != 0:
        return False
    # -d drops the buffer after the paste; -p wraps it in bracketed-paste markers.
    pasted = await asyncio.to_thread(
        _tmux, "paste-buffer", "-p", "-d", "-b", buf, "-t", f"={name}:"
    )
    return pasted.returncode == 0


_SGR = re.compile(r"\x1b\[[0-9;]*m")


def _box_empty(name: str) -> bool:
    """Claude's input box holds nothing the owner typed. Read with colours, because the
    prompt suggestion Claude writes into an empty box after a turn is dim (`ESC[2m`) and
    reads exactly like typed text in a plain capture."""
    shown = _tmux("capture-pane", "-p", "-e", "-t", f"={name}:")
    if shown.returncode != 0:
        return False
    lines = shown.stdout.splitlines()
    plain = [_SGR.sub("", line).rstrip(" \t") for line in lines]
    for i in range(1, len(plain) - 1):
        if (_INPUT_READY.match(plain[i]) and plain[i - 1].startswith(_RULE)
                and plain[i + 1].startswith(_RULE)):
            typed = lines[i].split("❯", 1)[1].split("\x1b[2m", 1)[0]
            return not _SGR.sub("", typed).strip(" \t ")
    return False


async def type_claude(name: str, text: str) -> bool:
    """Type `text` into Claude's input box in session `name` and leave it unsent, only if the
    box is up and empty right now; a dialog or half-typed text leaves the session alone."""
    return (SESSION_RE.match(name) is not None and await asyncio.to_thread(_box_empty, name)
            and await prefill_claude(name, text, timeout=0))


async def submit_claude(name: str, text: str) -> bool:
    """`type_claude`, then Enter."""
    if not await type_claude(name, text):
        return False
    # Enter in the same breath as the paste can land before Claude has taken the paste in.
    await asyncio.sleep(0.3)
    sent = await asyncio.to_thread(_tmux, "send-keys", "-t", f"={name}:", "Enter")
    return sent.returncode == 0


def _next_name(key: str, live: dict[str, str]) -> str:
    """`<key>-<n>`, `<n>` the smallest positive integer not already in use
    for this key under either spelling, so a launcher's sessions stay numbered
    from 1 even after an older one in the middle of that run has been stopped,
    and a restored `hai-<key>-<n>` always finds its plain name free."""
    used = {
        int(m.group("n"))
        for name in live
        if (m := SESSION_RE.match(name)) and canonical_key(m.group("key")) == key
    }
    n = 1
    while n in used:
        n += 1
    return f"{key}-{n}"


#: omp profiles renamed by a box's setup run: the plain name, then the folder an older run made.
RENAMED_PROFILES = {"door": "hai"}


def _profile_on_disk(argv: list[str]) -> list[str]:
    """`argv` with a renamed omp profile put back to its old name while only that folder exists, so a box
    that took the new code before its setup run moved the folder starts the profile it holds; omp would
    otherwise make an empty one under the new name. Read until R7, when the old names go."""
    profiles = Path(read_env("PRONIS_OMP_PROFILES") or Path.home() / ".omp/profiles")
    out = []
    for arg in argv:
        flag, eq, value = arg.rpartition("=") if arg.startswith("--profile=") else ("", "", arg)
        old = RENAMED_PROFILES.get(value)
        if old and (out[-1:] == ["--profile"] or eq) and not (profiles / value).exists() \
                and (profiles / old).is_dir():
            arg = f"{flag}{eq}{old}"
        out.append(arg)
    return out


def _argv_for(
    key: str,
    spec: dict[str, Any],
    dream_toml: str | None,
    extra: list[str] | None = None,
    task: str | None = None,
) -> list[str]:
    """`spec["argv"]`, with the owner's current dial and any resume flags folded in,
    and `task` (a spawn's first message) as the last element: both agents read a
    trailing positional as the message they start on.

    Read fresh at every spawn rather than once at `load_table` time: the whole
    point of a click-to-switch dial is that the next terminal an already-open
    page starts picks it up without a reconnect.
    """
    argv = _profile_on_disk([*spec["argv"], *(extra or [])])
    if spec.get("claude_profile"):
        try:
            argv = claude_profile.apply(argv, spec["claude_profile"])
        except (OSError, ValueError) as exc:
            raise TerminalError(f"the shared Claude Code setup could not be loaded: {exc}") from exc
    if key in CLAUDE_KEYS and dream_toml and read_dial(dream_toml) == "experimental":
        argv.append(SKIP_PERMISSIONS_FLAG)
    argv = [*argv, task] if task else argv
    # A pane's environment is the launcher's, never the cockpit's, so the per-box off
    # switch is read here: `PRONIS_TAB_SANDBOX=0` on pronis-surface.service.
    if not spec.get("sandbox") or read_env("PRONIS_TAB_SANDBOX") == "0":
        return argv
    return ["python3", spec["sandbox"], "--", *argv]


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
    prefill: str | None = None,
    task: str | None = None,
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
    if not _panes_see_display():
        # The server (and `update-environment`) must not hand a pane what `own` leaves out.
        base = {k: v for k, v in base.items() if k not in DESKTOP_VARS}
    full = _child_env(spec, token)
    shim = [] if _panes_see_display() else [str(clipboard.SHIM_DIR)]
    # A pane's PATH is the client's (tmux ignores `-e PATH`), so the shim goes on both.
    base["PATH"] = os.pathsep.join([*shim, base["PATH"]])
    own = {"PATH": os.pathsep.join([*shim, full["PATH"]]), "TERM": TERM_NAME, **spec["env"], **_pane_desktop()}
    if spec["token_env"]:
        # ponytail: the token rides the short-lived client's argv, which another
        # local user could read in /proc; a token file the launcher reads is the
        # upgrade if this box ever has a second user.
        own.update({spec["token_env"]: token})
    if prefill:
        # An omp tab's ask: read once by its state hook at a fresh session's start.
        # Only a launch passes it, never a restore, whose tab is a resumed one.
        own["PRONIS_PREFILL"] = clean_prefill(prefill)
    # tmux exec's a multi-word argv itself and keeps the dead pane blank
    # (remain-on-exit-format ""), so a program missing on this box opened as an
    # empty window with no message (omp-door on a second box, 2026-11-11).
    program = spec["argv"][0]
    if shutil.which(program, path=own["PATH"]) is None:
        raise TerminalError(
            f"{program} is not installed on this computer (searched {own['PATH']})",
            install=companion(spec),
        )
    pane_env = [arg for k, v in own.items() for arg in ("-e", f"{k}={v}")]
    first = not _list_sessions()
    if not first:
        _carry_old_names()
        if not _panes_see_display():
            for var in DESKTOP_VARS:  # a server older than the guard holds them globally
                gone = _tmux("set-environment", "-g", "-r", var)
                if gone.returncode != 0:
                    logger.warning("tmux: could not drop %s from the server's environment: %s", var, gone.stderr.strip())
    result = _tmux(
        "new-session", "-d", "-s", name, "-x", str(cols), "-y", str(rows), "-c", cwd,
        *pane_env,
        "--", *_argv_for(key, spec, dream_toml, extra, task),
        env=base,
        scope=first,
    )
    if result.returncode != 0:
        raise TerminalError(result.stderr.strip() or "tmux refused the session")
    if Path(program).name == "claude":
        threading.Thread(target=accept_home_trust, args=(name, cwd), daemon=True).start()
