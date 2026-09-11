"""What the terminal must keep true: it starts a named launcher and nothing else.

The socket is reachable by anything holding the shared token, so the launcher
table is the whole boundary. These tests drive `terminal.serve` over a fake
connection — no port, no browser — and the one that matters is the refusal.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from hai_surface import terminal  # noqa: E402

TABLE = """
[terminals.echo]
title = "echo"
argv = ["/bin/sh", "-c", "printf hello-from-the-pty; exit 3"]
cwd = "/tmp"

[terminals.cat]
argv = ["/bin/cat"]
cwd = "/tmp"
env = { HAI_MARKER = "set-by-the-table" }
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

    async def wait_for(self, key: str, timeout: float = 5.0, nth: int = 1) -> dict:
        """The `nth` frame carrying `key`. A row that is answered twice needs the
        second one, and `hits[-1]` would hand back the first before it arrives."""
        async with asyncio.timeout(timeout):
            while True:
                if len(hits := self.of_type(key)) >= nth:
                    return hits[-1]
                await asyncio.sleep(0.02)


@pytest.fixture
def table(tmp_path):
    path = tmp_path / "terminals.toml"
    path.write_text(TABLE)
    return terminal.load_table(path)


async def test_a_launcher_that_is_not_in_the_table_never_runs(table):
    """The security property: a key, not a command line, and only a known key."""
    conn = FakeConnection(
        {"launch": "/bin/sh"},
        {"launch": "echo; rm -rf /"},
        {"launch": ["/bin/sh"]},
        {"launch": "bash"},
    )
    conn.hang_up()
    await terminal.serve(conn, "token", table)

    refusals = conn.of_type("error")
    assert len(refusals) == 4, conn.frames
    assert conn.of_type("started") == [], "a refused key started something"
    assert refusals[0]["allowed"] == ["cat", "echo"], "the refusal names what is allowed"


async def test_a_named_launcher_runs_and_its_output_comes_back(table):
    """Once a key is accepted it is a real PTY, and the child's exit is reported."""
    conn = FakeConnection({"launch": "echo", "cols": 100, "rows": 30})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    assert (await conn.wait_for("output"))["output"].startswith("hello-from-the-pty")
    assert (await conn.wait_for("exit"))["exit"] == 3
    assert conn.of_type("started")[0]["title"] == "echo"
    conn.hang_up()
    await served


async def test_typing_reaches_the_child_and_the_table_sets_its_environment(table):
    """`cat` echoes what is typed at it, so a round trip proves the pty both ways."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "the-shared-token", table))
    await conn.wait_for("started")
    conn.push({"input": "ping\n"})
    assert "ping" in (await conn.wait_for("output"))["output"]

    # The token reaches the child by name, from the table, never written in it.
    env = terminal._child_env(table["cat"], "the-shared-token")
    assert env["SECRET_FOR_THE_CHILD"] == "the-shared-token"
    assert env["HAI_MARKER"] == "set-by-the-table"
    assert "the-shared-token" not in TABLE

    # systemd hands the service a system-only PATH, and `~/.bun/bin/omp` is a
    # bun script: without its interpreter's directory it dies at the shebang.
    assert env["PATH"].split(os.pathsep)[:2] == [str(d) for d in terminal.USER_BIN]
    assert os.environ["PATH"].split(os.pathsep)[0] in env["PATH"].split(os.pathsep)

    conn.hang_up()
    await served


PWD_TABLE = """
[terminals.pwd]
argv = ["/bin/sh", "-c", "pwd; exit 0"]
cwd = "/tmp"
"""


@pytest.fixture
def browsable(tmp_path, monkeypatch):
    """A home of our own: three directories, one of them nested."""
    monkeypatch.setattr(terminal, "BROWSE_ROOT", tmp_path)
    for name in ("Documents/GitHub", "Music", ".hidden"):
        (tmp_path / name).mkdir(parents=True)
    path = tmp_path / "terminals.toml"
    path.write_text(PWD_TABLE)
    return terminal.load_table(path)


async def test_the_directory_row_announces_itself_and_walks_one_hop(browsable, tmp_path):
    """The row is the gateway's answer, not the page's guess: one hop at a time."""
    conn = FakeConnection()
    served = asyncio.ensure_future(terminal.serve(conn, "token", browsable))

    # `/tmp` from the table is outside the root, so the row opens at the root.
    first = await conn.wait_for("cwd")
    assert first["cwd"] == str(tmp_path)
    assert first["up"] is False, "there is no hop out of the root"
    assert first["dirs"] == ["Documents", "Music"], "a dot-directory is not a hop"

    conn.push({"cd": str(tmp_path / "Documents")})
    hop = await conn.wait_for("cwd", nth=2)
    assert hop["cwd"] == str(tmp_path / "Documents")
    assert hop["dirs"] == ["GitHub"]
    assert hop["up"] is True

    conn.hang_up()
    await served


@pytest.mark.parametrize("escape", ["/etc", "../..", "/", "~root", "Documents/nowhere"])
async def test_a_path_outside_the_root_lands_back_at_it(browsable, tmp_path, escape):
    """A path from the socket names a directory under $HOME or it names the root."""
    conn = FakeConnection({"cd": escape})
    served = asyncio.ensure_future(terminal.serve(conn, "token", browsable))
    assert (await conn.wait_for("cwd", nth=2))["cwd"] == str(tmp_path)
    conn.hang_up()
    await served


async def test_the_launcher_starts_in_the_directory_the_row_reached(browsable, tmp_path):
    """The point of the row: `pwd` in the child is where the page said to go."""
    conn = FakeConnection({"cd": str(tmp_path / "Documents" / "GitHub")})
    served = asyncio.ensure_future(terminal.serve(conn, "token", browsable))
    await conn.wait_for("cwd", nth=2)
    conn.push({"launch": "pwd", "cols": 80, "rows": 24})
    await conn.wait_for("started")
    await conn.wait_for("exit")
    printed = "".join(f["output"] for f in conn.of_type("output"))
    assert str(tmp_path / "Documents" / "GitHub") in printed, printed
    conn.hang_up()
    await served


async def test_the_child_dies_with_the_socket(table, monkeypatch):
    """Nothing outlives the page: closing the socket kills the process group."""
    started: list[terminal.Session] = []
    real = terminal.Session

    def record(*args, **kwargs):
        session = real(*args, **kwargs)
        started.append(session)
        return session

    monkeypatch.setattr(terminal, "Session", record)

    conn = FakeConnection({"launch": "cat"})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    await conn.wait_for("started")
    pid = started[0].proc.pid
    os.kill(pid, 0)  # alive, and blocked on its pty rather than exiting

    conn.hang_up()
    await served

    assert started[0].proc.returncode is not None, "the child was never reaped"
    with pytest.raises((ProcessLookupError, PermissionError)):
        os.killpg(os.getpgid(pid), 0)


def test_a_malformed_table_is_refused_whole(tmp_path):
    """Half a launcher table is a table nobody can predict by reading it."""
    bad = tmp_path / "terminals.toml"
    bad.write_text('[terminals.oops]\nargv = "not a list"\n')
    with pytest.raises(terminal.TerminalError, match="non-empty list"):
        terminal.load_table(bad)

    with pytest.raises(terminal.TerminalError, match="no launcher table"):
        terminal.load_table(tmp_path / "absent.toml")


def test_the_shipped_table_starts_nothing_that_takes_a_command():
    """The repo's own table, read as the gateway reads it."""
    table = terminal.load_table()
    assert set(table) == {"claude", "omp", "omp-hai", "doctor", "status", "smoke"}
    for key, spec in table.items():
        assert not spec["argv"][0].startswith("~"), f"{key} kept an unexpanded path"
        assert os.path.basename(spec["argv"][0]) not in {"sh", "bash", "zsh", "env"}, (
            f"{key} starts a shell, which makes the launcher table decorative"
        )
    # Only the launcher that routes through the composition is handed the token,
    # and it is handed a variable name — the table never holds a secret.
    assert [k for k, s in table.items() if s["token_env"]] == ["omp-hai"]
    assert table["omp-hai"]["token_env"] == "HAI_TOKEN"
    assert "--profile" in table["omp-hai"]["argv"], (
        "omp-hai must run in its own profile, or it uses the owner's own providers"
    )
    assert not table["omp"]["token_env"], "the plain omp launcher must not get the token"
    assert not table["claude"]["token_env"], (
        "Claude Code speaks the Anthropic API, not hai-context's /v1 — handing it "
        "the token would route nothing and leak it into a child's environment"
    )


async def test_the_gateway_routes_terminal_and_logs_the_launch(tmp_path, monkeypatch):
    """End to end over a real socket: one port, one token, the path decides."""
    from websockets.asyncio.client import connect

    from hai_surface.config import Config
    from hai_surface.gateway import Gateway
    from hai_surface.sessionlog import SessionLog

    path = tmp_path / "terminals.toml"
    path.write_text(TABLE)
    monkeypatch.setenv("HAI_SURFACE_TERMINALS", str(path))

    log = SessionLog(str(tmp_path / "sessions.db"))
    gateway = Gateway(
        Config(tokens={"gateway": "shared-local-token"}, host="127.0.0.1", port=0), log=log
    )
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        headers = {"x-hai-token": "shared-local-token"}
        async with connect(url + "/terminal", additional_headers=headers) as ws:
            assert [c["key"] for c in json.loads(await ws.recv())["launchers"]] == ["cat", "echo"]
            await ws.send(json.dumps({"launch": "echo", "cols": 80, "rows": 24}))
            seen = []
            async with asyncio.timeout(10):
                while not any("exit" in f for f in seen):
                    seen.append(json.loads(await ws.recv()))
        assert any(f.get("output", "").startswith("hello-from-the-pty") for f in seen), seen
        assert [f["exit"] for f in seen if "exit" in f] == [3]

        # The same port with no path is still the AG-UI stream it has always been.
        async with connect(url, additional_headers=headers) as ws:
            assert "type" in json.loads(await ws.recv()), "the default path stopped serving AG-UI"

    launched = [
        json.loads(row[0]) for row in log._conn.execute("SELECT payload FROM events").fetchall()
    ]
    assert [e["value"]["launcher"] for e in launched if e.get("name") == "terminal.launched"] == [
        "echo"
    ], "the launch never reached the accountability log"
