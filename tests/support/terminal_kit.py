"""What the four terminal test files share: the launcher table, the fake socket, the
tmux and record isolation fixtures, and the helpers more than one file drives."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import time
from pathlib import Path

from surface.terminals import records as terminal_records
from surface.terminals import serve as terminal_serve
from surface.terminals import table as terminal_table
from surface.terminals import tmux as terminal_tmux

TABLE = """
[terminals.echo]
title = "echo"
argv = ["/bin/sh", "-c", "printf hello-from-the-pty; sleep 0.3; exit 3"]
cwd = "/tmp"

[terminals.cat]
argv = ["/bin/cat"]
cwd = "/tmp"
env = { PRONIS_MARKER = "set-by-the-table" }
token_env = "SECRET_FOR_THE_CHILD"
"""


class FakeConnection:
    """One socket: a queue of client messages in, a list of frames out."""

    def __init__(self, *sent: dict) -> None:
        self._inbox: asyncio.Queue = asyncio.Queue()
        for msg in sent:
            self._inbox.put_nowait(json.dumps(msg))
        self.frames: list[dict] = []
        self._closed = asyncio.Event()

    async def send(self, raw: str) -> None:
        self.frames.append(json.loads(raw))

    def push(self, msg: dict) -> None:
        self._inbox.put_nowait(json.dumps(msg))

    def hang_up(self) -> None:
        self._closed.set()

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        getter = asyncio.ensure_future(self._inbox.get())
        closed = asyncio.ensure_future(self._closed.wait())
        done, pending = await asyncio.wait(
            {getter, closed}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        if getter in done:
            return getter.result()
        raise StopAsyncIteration

    def of_type(self, key: str) -> list[dict]:
        return [f for f in self.frames if key in f]

    async def wait_for_text(self, needle: str, timeout: float = 5.0) -> str:
        """Wait for `needle` anywhere in the output so far, and return it all.

        What arrives on an attached socket is tmux redrawing a screen, not the
        child's bytes as it wrote them: the alt-screen setup comes first, and a
        line can be split across frames or repainted in a later one. Asserting
        on a single frame passes or fails on frame boundaries nothing controls.
        """
        async with asyncio.timeout(timeout):
            while True:
                seen = "".join(f["output"] for f in self.of_type("output"))
                if needle in seen:
                    return seen
                await asyncio.sleep(0.02)

    async def wait_for(self, key: str, timeout: float = 5.0, nth: int = 1) -> dict:
        """The `nth` frame carrying `key`. A row that is answered twice needs the
        second one, and `hits[-1]` would hand back the first before it arrives."""
        async with asyncio.timeout(timeout):
            while True:
                if len(hits := self.of_type(key)) >= nth:
                    return hits[-1]
                await asyncio.sleep(0.02)


def _png_b64(size: int = 32) -> str:
    """Bytes plus a claimed media type — the gateway never parses image
    content, only the encoding and the size, so a fixture this trivial
    exercises the same path a real screenshot paste would."""
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * size).decode()


def _paste_dir(name: str) -> Path:
    return terminal_records.state_dir() / terminal_records.PASTE_DIR / name


def _assert_nothing_written(name: str) -> None:
    d = _paste_dir(name)
    assert not d.exists() or not list(d.iterdir()), f"a refused paste wrote into {d}"


PWD_TABLE = """
[terminals.pwd]
# Prints and then blocks: a launcher that exits inside the few milliseconds
# `attach` takes to come up leaves nothing for tmux to redraw, and the pane is
# gone before the test could read it. Every real launcher here is long-lived.
argv = ["/bin/sh", "-c", "pwd; exec cat"]
cwd = "/tmp"
"""


FIXTURE = Path(__file__).resolve().parent.parent / "tui_fixture.py"


def _fixture_table(tmp_path, **extra) -> dict:
    """The two program shapes the cockpit hosts (tests/tui_fixture.py), each
    logging every byte it reads to a file of its own."""
    rows = []
    for mode in ("fullscreen", "classic"):
        log = tmp_path / f"{mode}.log"
        log.write_bytes(b"")
        rows.append(
            f'[terminals.{mode}]\nargv = ["{sys.executable}", "{FIXTURE}", "{mode}"]\n'
            f'cwd = "/tmp"\nenv = {{ TUI_LOG = "{log}" }}\n'
        )
    rows.append('[terminals.plain]\nargv = ["/bin/sh", "-c", "sleep 30"]\ncwd = "/tmp"\n')
    path = tmp_path / "terminals.toml"
    path.write_text("\n".join(rows) + "".join(extra.values()))
    return terminal_table.load_table(path)


async def _launched(table, key, token="the-shared-token"):
    conn = FakeConnection({"launch": key, "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, token, table))
    name = (await conn.wait_for("started"))["session"]
    return conn, served, name


def _pane(name, fmt):
    return terminal_tmux._tmux("display", "-p", "-t", name, fmt).stdout.strip()


async def _until(fn, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not (value := fn()):
            await asyncio.sleep(0.05)
        return value


def _env_file(tmp_path, mode) -> dict[str, str]:
    path = tmp_path / f"{mode}.log.env"
    return dict(line.split("=", 1) for line in path.read_text().splitlines()) \
        if path.exists() else {}


# The held-message dialog as Claude Code 2.1.283 drew it in a real pane
# (captured 2026-09-28), focus on its first option.
HELD_SCREEN = """\
 Held message from another session
  Another Claude session sent a message: from uds:/run/user/1000/cc-socks/1.sock
  Message body (this is what will be delivered):
  «Test message»
  ❯ Deny — drop it and tell the sender it was declined
    Deliver this message to Claude
"""

# The same dialog from Claude Code 2.1.346 (captured 2026-12-15 at 122 columns), under the
# line it prints above it. It clips each body line, and drops the body's heading in a narrow pane.
HELD_SCREEN_2 = """\
∷ Held peer message — from uds:/run/user/1000/cc-socks/1.sock [verified pid 1] (peer claims name:
  Image #1 message display); preview: «Probe: the config key moved, so reread engine.toml before your next edit of
  it.» …[6 lines, 362 chars total — expand to review before approving] — not delivered to Claude (1 held).

──────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────
 Held message from another session

 Another Claude session sent a message: from uds:/run/user/1000/cc-socks/1.sock [verified pid 1] (peer claims
 name: Image #1 message display)

 The sending session's permission mode class doesn't match this session's, so it wasn't delivered automatically.

 Message body (this is what will be delivered):
╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
 │ Probe: the config key moved, so reread engine.toml before your next edit
 │
 │ - Deny  drop it
 │ Last line.
 │ …[6 lines, 362 chars total — full body will be delivered on approve]
╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
 Deliver by default: /config → Messaging → Messages from your other sessions
 ❯ Deny — drop it and tell the sender it was declined
   Deliver this message to Claude

 ctrl+x a to always deliver › · esc to cancel
"""
HELD_BODY = """\
Probe: the config key moved, so reread engine.toml before your next edit

- Deny  drop it
Last line.
…[6 lines, 362 chars total — full body will be delivered on approve]"""


def _held_pane(tmp_path, screen: str) -> tuple[str, Path]:
    """A real pane showing `screen`, whose keys land in the returned file."""
    name, typed, shown = "hai-claude-1", tmp_path / "typed", tmp_path / "screen"
    shown.write_text(screen)
    terminal_tmux._tmux("new-session", "-d", "-s", name, "-x", "122", "-y", "32",
                   f"cat {shown}; cat > {typed}")
    until = time.monotonic() + 5
    while "Deliver" not in terminal_tmux._tmux("capture-pane", "-p", "-t", name).stdout:
        assert time.monotonic() < until, "the pane never drew the dialog"
        time.sleep(0.05)
    return name, typed


def _wait_for(path: Path) -> str:
    until = time.monotonic() + 5
    while not (path.exists() and path.read_text()):
        assert time.monotonic() < until, "nothing reached the pane"
        time.sleep(0.05)
    return path.read_text()


async def _resume(table, key, resume):
    conn = FakeConnection({"launch": key, "resume": resume, "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    await asyncio.wait_for(asyncio.sleep(0.5), 5)
    conn.hang_up()
    await served
    return conn


def _resume_table(tmp_path):
    return terminal_table.load_table(_write_table(tmp_path))


def _write_table(tmp_path):
    path = tmp_path / "resume.toml"
    path.write_text('[terminals.claude]\nargv = ["/bin/cat"]\ncwd = "/tmp"\n'
                    '[terminals.omp]\nargv = ["/bin/cat"]\ncwd = "/tmp"\n'
                    '[terminals.cat]\nargv = ["/bin/cat"]\ncwd = "/tmp"\n')
    return path
