"""A real terminal on the gateway's socket, restricted to a named launcher table.

The cockpit's coding mode showed what a coding agent had done and gave no way to
run one. A terminal closes that, and the whole question is what it is allowed to
start.

A shell would be the obvious answer and is the wrong one: the page is reachable
by anything holding the shared token, and a socket that runs an arbitrary
command string turns that one secret into arbitrary code execution on the
owner's account. So the client sends a **key**, never a command line, and the
key must name an entry in `terminals.toml` — a file in this repo, changed by
editing it, not by anything the socket can say. Once a launcher starts it is a
full interactive PTY, because a coding agent that cannot be typed at is not a
coding agent; the boundary is *which program starts*, not what it may then do.

Two omp entries, because the choice is real and the owner should see it: `omp`
runs the agent as he already has it configured, and `omp-hai` runs it through an
isolated profile whose only provider is hai-context, so the turn is metered,
redacted and logged like every other model call. This sidecar's own token
(principal `surface`) is handed to that child's environment under the name
its profile expects; it is never written to a file or put on a command line.

Note that `OPENAI_BASE_URL` alone does not do this. Measured 2026-09-08: omp
reads that variable when it lists models and then resolves the model it actually
calls through its own catalogue, so an entry in the profile's `models.yml` is
what routes a turn — the environment variable only steers `/v1/models`.

Wire protocol, one live terminal per connection:

    up    {"launch": "<key>", "cols": n, "rows": n}   first message, once
          {"input": "<text>"}   {"resize": [cols, rows]}   {"cd": "<path>"}
    down  {"launchers": [{"key", "title"}, ...]}   on connect, from the table
          {"cwd": "<abs>", "up": bool, "dirs": [...]}   on connect and per cd
          {"started": "<key>", "title": "..."}   {"output": "<text>"}
          {"error": "..."}   {"exit": <code>}

Where a launcher starts is the one thing the socket does choose. A directory is
not a command, so this does not widen what may run; it is still confined to the
owner's home, because a path from the page has no business naming `/etc`.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import logging
import os
import pty
import signal
import struct
import subprocess
import termios
import tomllib
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from websockets.exceptions import ConnectionClosed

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


class TerminalError(RuntimeError):
    """The launcher table cannot be used as given."""


def load_table(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """The allowlist, parsed and checked.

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

    table: dict[str, dict[str, Any]] = {}
    for key, spec in (raw.get("terminals") or {}).items():
        argv = spec.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise TerminalError(f"terminals.{key}.argv must be a non-empty list of strings")
        table[key] = {
            # `~` expanded here rather than written out, so the table stays the
            # same file on both of the owner's machines.
            "argv": [str(Path(a).expanduser()) if a.startswith("~") else a for a in argv],
            "cwd": str(Path(spec.get("cwd", "~")).expanduser()),
            "env": {str(k): str(v) for k, v in (spec.get("env") or {}).items()},
            "title": spec.get("title") or key,
            # Named rather than pasted, so the table never holds the secret and
            # a reader of this file can see exactly which launchers get it.
            "token_env": spec.get("token_env"),
        }
    return table


def _child_env(spec: dict[str, Any], token: str) -> dict[str, str]:
    env = {**os.environ, **spec["env"], "TERM": "xterm-256color"}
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


def _listing(here: Path) -> dict[str, Any]:
    """Where we are and the one hop from it, for the page's directory row."""
    try:
        names = sorted(p.name for p in here.iterdir() if p.is_dir() and p.name[0] != ".")
    except OSError:
        names = []
    return {"cwd": str(here), "up": here != BROWSE_ROOT, "dirs": names[:BROWSE_LIMIT]}


def _default_cwd(table: dict[str, dict[str, Any]]) -> Path:
    """Where the row starts: the directory most of the table already names."""
    counts = Counter(spec["cwd"] for spec in table.values())
    return _resolve(counts.most_common(1)[0][0]) if counts else BROWSE_ROOT


def _set_size(fd: int, cols: int, rows: int) -> None:
    cols = max(2, min(int(cols), 1000))
    rows = max(2, min(int(rows), 1000))
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


class Session:
    """One launcher, running on its own PTY, tied to the life of one socket."""

    def __init__(self, spec: dict[str, Any], token: str, cols: int, rows: int) -> None:
        self.spec = spec
        self.master, slave = pty.openpty()
        _set_size(self.master, cols, rows)
        try:
            self.proc = subprocess.Popen(  # noqa: S603 - argv comes from the table, never the socket
                spec["argv"],
                cwd=spec["cwd"],
                env=_child_env(spec, token),
                stdin=slave,
                stdout=slave,
                stderr=slave,
                # Its own session and controlling terminal: a signal meant for
                # the child never reaches the gateway, and killing the group
                # takes whatever the launcher spawned with it.
                start_new_session=True,
            )
        finally:
            os.close(slave)

    def write(self, text: str) -> None:
        os.write(self.master, text.encode())

    def resize(self, cols: int, rows: int) -> None:
        _set_size(self.master, cols, rows)

    def close(self) -> int | None:
        """Kill the process group, then the fd. Returns the exit status."""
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
        return self.proc.returncode


async def serve(
    connection,
    token: str,
    table: dict[str, dict[str, Any]] | None = None,
    on_launch: Callable[[str], None] | None = None,
) -> None:
    """Run one terminal for the life of `connection`.

    `on_launch` is called with the key of every accepted launcher, so the
    gateway can record it where the rest of the surface's activity is recorded.
    A refused key is logged here and never reaches that trail as a launch.
    """
    try:
        table = load_table() if table is None else table
    except TerminalError as exc:
        await connection.send(json.dumps({"error": str(exc)}))
        return

    # The table announces itself, so the page's launcher buttons are built from
    # the allowlist rather than from a second list that can drift out of step.
    await connection.send(json.dumps({
        "launchers": [{"key": k, "title": table[k]["title"]} for k in sorted(table)]
    }))
    cwd = _default_cwd(table)
    await connection.send(json.dumps(_listing(cwd)))

    session: Session | None = None
    pump: asyncio.Task | None = None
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

            if session is None:
                key = msg.get("launch")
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
                try:
                    session = Session(
                        {**spec, "cwd": str(cwd)}, token, msg.get("cols", 80), msg.get("rows", 24)
                    )
                except OSError as exc:
                    await connection.send(json.dumps({"error": f"could not start {key}: {exc}"}))
                    continue
                if on_launch:
                    on_launch(key)
                await connection.send(json.dumps({"started": key, "title": spec["title"]}))
                pump = asyncio.create_task(_pump(connection, session))
                continue

            if isinstance(msg.get("input"), str):
                session.write(msg["input"])
            elif isinstance(msg.get("resize"), list) and len(msg["resize"]) == 2:
                with contextlib.suppress(OSError, ValueError):
                    session.resize(*msg["resize"])
    except ConnectionClosed:
        pass
    finally:
        if pump:
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pump
        if session:
            session.close()


async def _pump(connection, session: Session) -> None:
    """PTY to socket, until the child closes it."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    def readable() -> None:
        try:
            data = os.read(session.master, READ_BYTES)
        except OSError:  # the child exited and the pty hung up
            data = b""
        queue.put_nowait(data or None)
        if not data:
            loop.remove_reader(session.master)

    loop.add_reader(session.master, readable)
    try:
        while (chunk := await queue.get()) is not None:
            await connection.send(json.dumps({"output": chunk.decode(errors="replace")}))
        session.proc.wait()
        await connection.send(json.dumps({"exit": session.proc.returncode}))
    except ConnectionClosed:
        pass
    finally:
        with contextlib.suppress(ValueError, OSError):
            loop.remove_reader(session.master)
