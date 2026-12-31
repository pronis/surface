"""The control socket: an attachment per client, the frames pushed to every open page."""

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
import shlex
import signal
import struct
import subprocess
import termios
import time
import uuid
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from websockets.exceptions import ConnectionClosed

from surface import desktop, favorites, transcripts
from surface.pronis_env import env as read_env
from surface.terminals import clipboard, records, tmux
from surface.terminals.table import (
    DEFAULT_TABLE,
    TerminalError,
    _load_user_terms,
    _user_table_path,
    add_custom_terminal,
    load_table,
    reads_commands_interactively,
    remove_custom_terminal,
)

logger = logging.getLogger(__name__)


# One read is one frame to the browser; xterm.js is happy with far more than
# this, and a smaller buffer only means more frames for the same bytes.
READ_BYTES = 65536

# A child that ignores SIGHUP still dies: the socket closing is the owner
# leaving, and nothing may outlive that.
KILL_GRACE_S = 2.0

# The directory tree the page may walk. Everything a coding agent is started on
# lives under it, and a path the socket sends is pinned inside it.
BROWSE_ROOT = Path.home()

# One row of buttons, not a file manager: past this many the list is cut.
BROWSE_LIMIT = 60

# How long the row's "used lately" counts are reused: each refresh opens the
# heads of the newest agent logs, and a row is redrawn on every hop.
USAGE_TTL_S = 300.0

# How many of the folders agents ran in most the composition root's row pins,
# after the owner's own places.
PINNED_USED = 6


_usage: tuple[float, list[str]] = (float("-inf"), [])


#: How often an open socket re-reads the session list. Titles and states are
#: written from inside the panes, never through a socket, so nothing else here
#: would notice them change.
WATCH_S = 1.0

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


#: The `cd` that means "the composition root" (the parent of this checkout), so
#: the page asks for it without knowing where the home is.
PRONIS_OS_CD = "@composition"
#: The same token as a cockpit page loaded before the rename sends it, until it reloads.
OLD_OS_CD = "@hai-os"
PRONIS_OS_ROOT = Path(__file__).resolve().parents[4]

#: Prefill typing in flight; the loop keeps only weak references to tasks.
_PREFILLS: set[asyncio.Task] = set()


def _resolve(path: str) -> Path:
    """A directory the socket asked for, pinned under `BROWSE_ROOT`.

    Anything outside it, or not a directory, silently becomes the root: the page
    offers buttons built from what this returns, so there is nothing to report.
    """
    return _inside(PRONIS_OS_ROOT if path in (PRONIS_OS_CD, OLD_OS_CD) else Path(path).expanduser()) or BROWSE_ROOT


def _inside(here: Path) -> Path | None:
    """`here` resolved, if it is a directory under `BROWSE_ROOT`."""
    with contextlib.suppress(OSError):
        here = here.resolve()
        if (here == BROWSE_ROOT or BROWSE_ROOT in here.parents) and here.is_dir():
            return here
    return None


#: A line number past this is a misread, not a place in a file.
MAX_OPEN_LINE = 10_000_000


def _open_on_desktop(msg: dict[str, Any]) -> dict[str, Any]:
    """`open_dir` in the file manager, or `open_file` in the editor at `line`.

    The page sends a path read off its own row or a tab's output, so it is held
    to the browse root like a `cd`: an absolute directory or file under the home,
    after symlinks. The answer is `{opened}` or `{error}`, for the page's status.
    """
    folder = msg.get("open_dir")
    raw = folder if isinstance(folder, str) else msg["open_file"]
    path: Path | None = None
    with contextlib.suppress(OSError, RuntimeError):  # RuntimeError: `~nobody`
        path = Path(raw).expanduser()
        # Absolute first: `resolve` of a relative path would anchor it at the gateway's cwd.
        path = path.resolve() if path.is_absolute() else None
    if path is None or not (path == BROWSE_ROOT or BROWSE_ROOT in path.parents):
        return {"error": f"{raw} is not under the home directory"}
    if isinstance(folder, str):
        if not path.is_dir():
            return {"error": f"{raw} is not a directory"}
        argv = ["xdg-open", str(path)]
    else:
        if not path.is_file():
            return {"error": f"{raw} is not a file"}
        line = msg.get("line")
        ok = isinstance(line, int) and not isinstance(line, bool) and 0 < line <= MAX_OPEN_LINE
        argv = desktop.editor_argv(path, line if ok else None)
    try:
        desktop.launch(argv)
    except RuntimeError as exc:
        return {"error": str(exc)}
    return {"opened": str(path)}


def _recent_cwds() -> list[str]:
    global _usage
    at, cwds = _usage
    if time.monotonic() - at > USAGE_TTL_S:
        # Resolved, so a session logged under a folder's old name (a link since the rename) counts for the folder.
        _usage = (time.monotonic(), cwds := [str(Path(c).resolve()) for c in transcripts.recent_cwds()])
    return cwds


def _listing(here: Path) -> dict[str, Any]:
    """Where we are and the one hop from it, for the page's directory row.

    `used` counts, per hop, the newest agent sessions that ran in it or under it,
    so the page can pick out the directories the owner actually works in.
    """
    try:
        # A link to a folder beside it is that folder's old name (the folder rename), not a second hop.
        names = sorted(p.name for p in here.iterdir() if p.is_dir() and p.name[0] != "."
                       and not (p.is_symlink() and p.resolve().parent == here.resolve()))
    except OSError:
        names = []
    names = names[:BROWSE_LIMIT]
    used: Counter[str] = Counter()
    for cwd in _recent_cwds():
        rest = cwd.removeprefix(f"{here}/")
        if rest != cwd and (name := rest.split("/", 1)[0]) in names:
            used[name] += 1
    return {"cwd": str(here), "up": here != BROWSE_ROOT, "dirs": names, "used": dict(used),
            "pins": _pins(here)}


def _pins(here: Path) -> list[str]:
    """What the composition root's row opens with, wherever each one is: the owner's
    places (`favorites.places`), then the folders agents ran in most. Elsewhere only the
    composition root itself, one click from anywhere (owner, 2026-12-09, reversing 12-08:
    the pin read as confusing while the root was a folder under ~/.local, not GitHub/pronis).

    A folder already one hop away, outside `BROWSE_ROOT` or gone is left out, and so is a
    used one inside a hidden folder.
    """
    if here != PRONIS_OS_ROOT:
        return [] if PRONIS_OS_ROOT.parent == here or _inside(PRONIS_OS_ROOT) is None else [str(PRONIS_OS_ROOT)]
    pins: list[str] = []
    used = 0
    for place, mine in [*((p, True) for p in favorites.places()),
                        *((c, False) for c, _ in Counter(_recent_cwds()).most_common())]:
        if not mine and used == PINNED_USED:
            break
        found = _inside(Path(place).expanduser())
        if found is None or found in (here, *(Path(p) for p in pins)) or found.parent == here:
            continue
        # Background agents run in hidden state folders (~/.local/state/pronis): not a place the owner works.
        if not mine and any(part[0] == "." for part in found.relative_to(BROWSE_ROOT).parts):
            continue
        pins.append(str(found))
        used += not mine
    return pins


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


def _launchers_frame(table: dict[str, dict[str, Any]], default_path: Path) -> dict[str, Any]:
    """The `{"launchers": [...]}` frame, `custom` marking the ones the
    cockpit's own "×" is allowed to remove — everything else is
    `terminals.toml`, editable only by hand. In the table's order, which is
    the order of the buttons: the shipped entries as written, then the custom
    ones (`load_table`). `prefill` is whether a launch of it may carry an ask's
    text, which is what the cockpit's default-agent menu offers. `installed` greys a
    button whose program this box lacks, and `install` names the companion app that
    brings it, which the cockpit offers on its click."""
    custom = set(_load_user_terms(_user_table_path(default_path)))
    return {"launchers": [
        {"key": k, "title": table[k]["title"], "custom": k in custom,
         "prefill": records.takes_prefill(k, table[k]),
         "installed": tmux.installed(table[k]), "install": tmux.companion(table[k])} for k in table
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
    listed = tmux._tmux(
        "list-sessions", "-F",
        f"#{{session_created}}\t#{{session_name}}\t#{{session_path}}\t#{{{tmux.STATE_OPTION}}}"
        f"\t#{{{tmux.SESSION_ID_OPTION}}}\t#{{window_activity}}\t#{{pane_dead}}\t#{{pane_dead_status}}\t#{{pane_dead_signal}}\t#{{pane_pid}}"
        f"\t#{{{tmux.STATE_AT_OPTION}}}\t#{{pid}}\t#{{pane_tty}}\t#{{{tmux.SHELL_STATE_OPTION}}}\t{tmux.TITLE_FORMAT}",
    )
    sessions = []
    open_tabs: dict[str, dict[str, str]] = {}
    for line in sorted(listed.stdout.splitlines()):
        _, name, cwd, state, session_id, stamp, dead, status, killed_by, pid, since, server, tty, kept, task = (
            line.split("\t", 14) + [""] * 14)[:15]
        if not (match := tmux.SESSION_RE.match(name)):
            continue
        key = tmux.canonical_key(match.group("key"))
        if key in table and dead != "1":
            open_tabs[name] = {"key": key, "cwd": cwd, "session_id": session_id}
        if dead == "1" and not status and not killed_by and server.isdigit():
            # tmux before 3.6 can lose the signal that its program ended (tmux/tmux#4559) and would
            # never learn how; sent again, the next read has it. One that was only early does no harm.
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(server), signal.SIGCHLD)
        # remain-on-exit keeps a finished launcher's output on screen
        # (terminal.tmux.conf), so the pane outlives its program: the tab
        # row would read that stillness as an agent still working.
        state = "done" if dead == "1" else tmux.effective_state(state, tmux._stamp(stamp), name=name)
        plain = False
        shells = state == "done" and dead != "1" and tmux.runs_shell(pid)
        if dead != "1" and key in table and reads_commands_interactively(table[key]["argv"]):
            # An agent typed into the shell speaks for itself, but only while it runs: its last
            # word stays on the pane after it, older than whatever command came next.
            began = tmux.command_began(pid)
            if not (state and began and since.isdigit() and int(since) > began):
                state, since, shells = tmux.shell_tab(name, pid, tty, kept, tmux._stamp(stamp))
                plain = True
        sessions.append({
            "name": name,
            "key": key,
            "title": table.get(key, {}).get("title", name),
            "task": task,
            "state": state,
            "shells": shells,
            # The state is a shell's own (`tmux.shell_tab`), which holds no shutdown by itself.
            "plain": plain,
            # A launcher that exited non-zero, or was killed (a signal and no status), is
            # done too, but must not read as a success.
            "failed": dead == "1" and (status not in ("", "0") or killed_by != ""),
            "since": since,
            "cwd": cwd,
            # The conversation the pane reports, so Past sessions can tell an open one.
            "session_id": session_id,
        })
    records._record_open_tabs(open_tabs)
    return {"sessions": sessions}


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
                [
                    "tmux", "-L", tmux.socket_name(), "-f", str(tmux.TMUX_CONF),
                    "attach", "-t", f"={name}",
                ],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                # The attach client needs no launcher environment — that is the
                # session's child's, set once at create time — but it does need
                # a TERM it can look up, which the gateway's own service has not
                # got.
                env={**os.environ, "TERM": tmux.TERM_NAME},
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


#: The last read of the session list: when, for which launcher table, and its frame.
_last_read: tuple[float, dict[str, dict[str, Any]] | None, str] = (float("-inf"), None, "")


def _read_sessions(table: dict[str, dict[str, Any]], max_age: float = 0.0) -> str:
    """The `sessions` frame as sent, read again only once the last read is `max_age` old.

    A read costs about 35 ms (tmux, and /proc for every finished agent) and each tab holds
    a socket of its own, so the watchers share one: ten tabs reading for themselves
    kept a third of a core busy (2026-12-29).
    """
    global _last_read
    at, known, frame = _last_read
    if time.monotonic() - at >= max_age or known != table:
        now = time.monotonic()
        frame = json.dumps(_sessions_frame(table))
        _last_read = (now, table, frame)
    return frame


async def _watch_sessions(connection, table: Callable[[], dict[str, dict[str, Any]]], last: str) -> None:
    """Re-send this socket the `sessions` frame whenever it changes.

    `last` is the frame sent on connect. `table` is read on every pass because an
    `add_custom` on this socket replaces the table this connection holds.
    """
    while True:
        await asyncio.sleep(WATCH_S)
        frame = _read_sessions(table(), WATCH_S)
        if frame != last:
            with contextlib.suppress(ConnectionClosed, OSError):
                await connection.send(frame)
        last = frame


async def _broadcast_sessions(table: dict[str, dict[str, Any]]) -> None:
    frame = _read_sessions(table)
    for conn in list(_CONNECTIONS):
        # One dead socket in the set must not stop the others from hearing
        # about a session that just appeared or disappeared.
        with contextlib.suppress(ConnectionClosed, OSError):
            await conn.send(frame)


_NOTICES: set[asyncio.Task] = set()


def clipboard_refused(text: str) -> None:
    """A pane's clipboard call was refused: every open page gets the quiet line."""
    frame = json.dumps({"clipboard_refused": text})

    async def tell() -> None:
        for conn in list(_CONNECTIONS):
            with contextlib.suppress(ConnectionClosed, OSError):
                await conn.send(frame)

    task = asyncio.get_running_loop().create_task(tell())
    _NOTICES.add(task)
    task.add_done_callback(_NOTICES.discard)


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
    default_path = Path(read_env("PRONIS_SURFACE_TERMINALS") or DEFAULT_TABLE)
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
    records.restore_sessions(table, token, dream_toml=dream_toml)
    first = _read_sessions(table)
    await connection.send(first)
    watch = asyncio.create_task(_watch_sessions(connection, lambda: table, first))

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

            if isinstance(msg.get("focus"), bool):
                # The page's own word on its window, repeated while true (`clipboard.FOCUS_TTL_S`).
                clipboard.report(connection, msg["focus"])
                continue

            if isinstance(msg.get("refused"), str):
                logger.warning("clipboard: the page refused %s, its window is not in focus", msg["refused"][:40])
                continue

            if isinstance(msg.get("copy"), str):
                # The owner's own copy, which the page may not write itself (terminal.js, `copyText`).
                data = base64.b64encode(msg["copy"].encode(errors="replace")).decode()
                done = await asyncio.to_thread(clipboard.run, {"op": "write", "data": data})
                if "error" in done:
                    logger.warning("clipboard: a copy from the page failed: %s", done["error"])
                    await connection.send(json.dumps({"error": f"the copy did not reach the clipboard: {done['error']}"}))
                continue

            if isinstance(msg.get("cd"), str):
                # Answered whether or not something is running: a directory
                # chosen now is where the next launcher starts.
                cwd = _resolve(msg["cd"])
                await connection.send(json.dumps(_listing(cwd)))
                continue

            if isinstance(msg.get("open_dir"), str) or isinstance(msg.get("open_file"), str):
                answer = await asyncio.to_thread(_open_on_desktop, msg)
                # Logged either way: the page's chip is the only other trace of a click.
                logger.info("terminal: open %s -> %s", msg.get("open_dir") or msg.get("open_file"), answer)
                await connection.send(json.dumps(answer))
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
                try:
                    listed = tmux._list_sessions()
                except TerminalError as exc:
                    await connection.send(json.dumps({"error": str(exc)}))
                    continue
                if not tmux.SESSION_RE.match(name) or name not in listed:
                    await connection.send(json.dumps({"error": f"{name!r} is not a live session"}))
                    continue
                if attached == name:
                    await _detach()
                tmux._tmux("kill-session", "-t", f"={name}")
                records._forget(name)
                await connection.send(json.dumps({"stopped": name}))
                await _broadcast_sessions(table)
                continue

            if msg.get("resume_idle") is True:
                # Done (green) or never reported (grey, as after a restore), with no
                # command of its own running: the tab row's reading, taken now. A plain
                # shell is grey too, and submit_claude skips it: it has no Claude box.
                idle = [s["name"] for s in _sessions_frame(table)["sessions"]
                        if s["state"] in ("done", "") and not s["shells"]]
                sent = [name for name in idle if await tmux.submit_claude(name, "resume")]
                await connection.send(json.dumps({"resumed": sent, "idle": len(idle)}))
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
                cols, rows = _dim(msg.get("cols"), 80), _dim(msg.get("rows"), 24)
                prefill = msg.get("prefill")
                accepted = isinstance(prefill, str) and records.takes_prefill(key, spec)
                try:
                    name = records.launch_session(
                        key, spec, token, str(cwd), cols, rows,
                        dream_toml=dream_toml, resume=msg.get("resume"), on_launch=on_launch,
                        prefill=prefill if accepted and key in records.OMP_KEYS and not msg.get("resume") else None,
                    )
                except TerminalError as exc:
                    frame = {"error": str(exc)}
                    if exc.install:
                        frame["install"] = exc.install
                    await connection.send(json.dumps(frame))
                    continue
                attachment = Attachment(name, cols, rows)
                attached = name
                await connection.send(json.dumps(
                    {"started": key, "session": name, "title": spec["title"]}
                ))
                if prefill is not None:
                    if accepted and key in tmux.CLAUDE_KEYS:
                        task = asyncio.create_task(tmux.prefill_claude(name, prefill))
                        _PREFILLS.add(task)
                        task.add_done_callback(_PREFILLS.discard)
                    elif not accepted:
                        logger.warning("terminal: prefill refused for %r", key)
                pump = asyncio.create_task(_pump(connection, attachment, name, table))
                await _broadcast_sessions(table)
                continue

            if isinstance(msg.get("attach"), str):
                if attached is not None:
                    await connection.send(json.dumps({"error": "this socket is already attached"}))
                    continue
                name = msg["attach"]
                try:
                    listed = tmux._list_sessions()
                except TerminalError as exc:
                    await connection.send(json.dumps({"error": str(exc)}))
                    continue
                if not tmux.SESSION_RE.match(name) or name not in listed:
                    await connection.send(json.dumps({"error": f"{name!r} is not a live session"}))
                    continue
                key = tmux.canonical_key(tmux.SESSION_RE.match(name).group("key"))
                cols, rows = _dim(msg.get("cols"), 80), _dim(msg.get("rows"), 24)
                attachment = Attachment(name, cols, rows)
                attached = name
                await connection.send(json.dumps({
                    "attached": name, "key": key, "title": table.get(key, {}).get("title", name),
                }))
                # Snapshotted before the live pump starts, so this is the pane
                # exactly as the last client left it and never a live frame
                # doubled into the history.
                history = tmux._tmux("capture-pane", "-p", "-e", "-S", "-", "-t", f"={name}:")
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
                paste_dir = records.state_dir() / records.PASTE_DIR / attached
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
        clipboard.drop(connection)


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
        # The panes can also stop one by one, the server still holding the others, so
        # systemd is asked too; and a view that ended (its client killed) with the
        # session still live is no closed tab. An unreachable tmux says nothing: keep it.
        with contextlib.suppress(TerminalError):
            live = tmux._list_sessions()
            if live and name not in live and not records.session_ending():
                records._forget(name)
        # The real exit status lived inside tmux's pane and is gone with the
        # session; null is the honest answer, not a guess at a number.
        await connection.send(json.dumps({"exit": None, "session": name}))
        await _broadcast_sessions(table)
    except ConnectionClosed:
        pass
    finally:
        with contextlib.suppress(ValueError, OSError):
            loop.remove_reader(attachment.master)
