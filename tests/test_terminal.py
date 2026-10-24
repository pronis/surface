"""What the terminal must keep true: it starts a named launcher and nothing else.

The socket is reachable by anything holding the shared token, so the launcher
table is the whole boundary. These tests drive `terminal.serve` over a fake
connection — no port, no browser — and the one that matters is the refusal.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
import time
import types
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from hai_surface import terminal  # noqa: E402
from hai_surface.terminals import records as terminal_records  # noqa: E402
from hai_surface.terminals import serve as terminal_serve  # noqa: E402
from hai_surface.terminals import table as terminal_table  # noqa: E402
from hai_surface.terminals import tmux as terminal_tmux  # noqa: E402

TABLE = """
[terminals.echo]
title = "echo"
argv = ["/bin/sh", "-c", "printf hello-from-the-pty; sleep 0.3; exit 3"]
cwd = "/tmp"

[terminals.cat]
argv = ["/bin/cat"]
cwd = "/tmp"
env = { HAI_MARKER = "set-by-the-table" }
token_env = "SECRET_FOR_THE_CHILD"
"""


@pytest.fixture(autouse=True)
def _terminal_state(monkeypatch, tmp_path):
    """The record of what was open is a real file in the composition root; no
    test may write there, and each one starts with nothing remembered."""
    monkeypatch.setattr(terminal_records, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(socket, "gethostname", lambda: "box-a")


@pytest.fixture(autouse=True)
def _tmux_test_socket(monkeypatch):
    """Every test's tmux traffic goes to a socket of its own, never `-L hai`,
    so a bug here can never reach, or need to clean up, a real session. tmux
    keeps no state between sessions with different `-L` names, so a random
    one per test is also test isolation for free."""
    name = f"hai-test-{uuid.uuid4().hex[:10]}"
    monkeypatch.setattr(terminal_tmux, "TMUX_SOCKET", name)
    yield
    subprocess.run(["tmux", "-L", name, "kill-server"], capture_output=True, timeout=5)
    # tmux 3.4 leaves the socket file behind a killed server; one per test adds up.
    tmux_dir = Path(os.environ.get("TMUX_TMPDIR", "/tmp")) / f"tmux-{os.getuid()}"
    (tmux_dir / name).unlink(missing_ok=True)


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
    """Once a key is accepted it is a real tmux session, and its output streams
    back. The pane outlives the program (remain-on-exit, terminal.tmux.conf),
    so a one-shot launcher's last lines stay readable instead of the session
    dying under them — and the row reads that finished pane as `done`."""
    conn = FakeConnection({"launch": "echo", "cols": 100, "rows": 30})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    await conn.wait_for_text("hello-from-the-pty")
    started = conn.of_type("started")[0]
    name = started["session"]
    async with asyncio.timeout(5):
        while not [
            s for s in terminal._sessions_frame(table)["sessions"]
            if s["name"] == name and s["state"] == "done"
        ]:
            await asyncio.sleep(0.05)
    assert name in terminal_tmux._list_sessions(), "the session died with its program"
    assert "hello-from-the-pty" in terminal_tmux._tmux("capture-pane", "-p", "-t", name).stdout
    assert started["title"] == "echo"
    assert started["session"].startswith("hai-echo-")
    conn.hang_up()
    await served


async def test_a_launch_works_with_no_TERM_in_the_environment(table, monkeypatch):
    """The gateway runs as a systemd user service, which has no TERM at all,
    and `tmux attach` under one dies with "open terminal failed: terminal does
    not support clear" before argv is ever consulted — so every launcher in the
    table fails at once. It shipped that way on 2026-09-11 and no test caught
    it, because a suite run from a shell inherits a TERM that works.

    Deleting it here is the whole point: this is the one test whose environment
    must look like the service's and not like the developer's.
    """
    monkeypatch.delenv("TERM", raising=False)
    conn = FakeConnection({"launch": "echo", "cols": 100, "rows": 30})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    await conn.wait_for_text("hello-from-the-pty")
    assert conn.of_type("error") == []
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


def _png_b64(size: int = 32) -> str:
    """Bytes plus a claimed media type — the gateway never parses image
    content, only the encoding and the size, so a fixture this trivial
    exercises the same path a real screenshot paste would."""
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * size).decode()


def _paste_dir(name: str) -> Path:
    return terminal_records.STATE_DIR / terminal.PASTE_DIR / name


def _assert_nothing_written(name: str) -> None:
    d = _paste_dir(name)
    assert not d.exists() or not list(d.iterdir()), f"a refused paste wrote into {d}"


async def test_a_pasted_image_lands_on_disk_and_is_typed_as_a_path(table):
    """The happy path: bytes in, a file under STATE_DIR/pastes/<session>, its
    path typed into the pane the same way a keystroke is — `cat` echoes it."""
    payload = _png_b64()
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    started = await conn.wait_for("started")
    conn.push({"paste_image": {"type": "image/png", "data": payload}})
    await conn.wait_for_text(".png")

    files = list(_paste_dir(started["session"]).glob("*.png"))
    assert len(files) == 1, files
    assert files[0].read_bytes() == base64.b64decode(payload)
    # The pane, not the stream: a repaint under load sent the 120-character path
    # as a cursor jump plus its tail, so the stream never held it whole. -J
    # joins the lines the 80-column pane wrapped it over.
    pane = terminal_tmux._tmux("capture-pane", "-p", "-J", "-t", started["session"]).stdout
    assert str(files[0]) in pane, "the typed path must be the file just written"
    assert conn.of_type("error") == []

    conn.hang_up()
    await served


async def test_a_paste_with_no_terminal_attached_is_refused_and_writes_nothing(table):
    """"An unknown session": a socket that has never launched or attached has
    no pane to feed and no session name the gateway can vouch for — the same
    check `input` gets for free by only ever writing to `attachment`."""
    conn = FakeConnection({"paste_image": {"type": "image/png", "data": _png_b64()}})
    conn.hang_up()
    await terminal.serve(conn, "token", table)
    assert conn.of_type("error"), "an unattached paste must be refused, not silently dropped"
    assert not (terminal_records.STATE_DIR / terminal.PASTE_DIR).exists()


async def test_an_oversized_paste_is_refused_and_writes_nothing(table):
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    started = await conn.wait_for("started")
    too_big = base64.b64encode(b"x" * (terminal.MAX_PASTE_BYTES + 1)).decode()
    conn.push({"paste_image": {"type": "image/png", "data": too_big}})
    await conn.wait_for("error")
    _assert_nothing_written(started["session"])
    conn.hang_up()
    await served


async def test_a_paste_of_an_unsupported_media_type_is_refused(table):
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    started = await conn.wait_for("started")
    conn.push({"paste_image": {"type": "image/bmp", "data": _png_b64()}})
    await conn.wait_for("error")
    _assert_nothing_written(started["session"])
    conn.hang_up()
    await served


async def test_a_malformed_base64_paste_is_refused(table):
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    started = await conn.wait_for("started")
    # Not "not-base64-@@@@": `b64decode` without `validate=True` discards its
    # invalid characters rather than refusing them, and once "-@@@@" is gone
    # the rest decodes cleanly — so a mutant that drops `validate=True` would
    # pass on that string too. This one leaves 4 valid characters either way,
    # and only `validate=True` objects to the `?`s sitting among them.
    conn.push({"paste_image": {"type": "image/png", "data": "abcd????"}})
    await conn.wait_for("error")
    _assert_nothing_written(started["session"])
    conn.hang_up()
    await served


PWD_TABLE = """
[terminals.pwd]
# Prints and then blocks: a launcher that exits inside the few milliseconds
# `attach` takes to come up leaves nothing for tmux to redraw, and the pane is
# gone before the test could read it. Every real launcher here is long-lived.
argv = ["/bin/sh", "-c", "pwd; exec cat"]
cwd = "/tmp"
"""


@pytest.fixture
def browsable(tmp_path, monkeypatch):
    """A home of our own: three directories, one of them nested."""
    monkeypatch.setattr(terminal_serve, "BROWSE_ROOT", tmp_path)
    # The row's usage counts read agent logs: never the owner's real ones here.
    monkeypatch.setenv("HAI_CLAUDE_PROJECTS", str(tmp_path / ".claude-projects"))
    monkeypatch.setenv("HAI_OMP_SESSIONS", str(tmp_path / ".omp-sessions"))
    monkeypatch.setattr(terminal_serve, "_usage", (float("-inf"), []))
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


def test_the_directory_row_counts_recent_sessions_under_each_hop(browsable, tmp_path):
    """A hop is marked by the agent sessions that ran in it or anywhere below it."""
    logs = tmp_path / ".claude-projects" / "p"
    logs.mkdir(parents=True)
    ran = [tmp_path / "Documents/GitHub", tmp_path / "Documents", tmp_path / "Music",
           tmp_path / "Musicals", tmp_path]
    for n, cwd in enumerate(ran):
        (logs / f"s{n}.jsonl").write_text(
            '{"type":"file-history-snapshot"}\n' + json.dumps({"cwd": str(cwd)}) + "\n")
    (logs / "nocwd.jsonl").write_text('{"type":"summary"}\n')

    row = terminal._listing(tmp_path)
    assert row["dirs"] == ["Documents", "Music"]
    # `Musicals` shares a prefix with `Music` but is not under it; the root itself is no hop.
    assert row["used"] == {"Documents": 2, "Music": 1}
    assert terminal._listing(tmp_path / "Music")["used"] == {}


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
    await conn.wait_for_text(str(tmp_path / "Documents" / "GitHub"))
    conn.hang_up()
    await served


def test_the_id_the_pane_reports_replaces_the_one_in_the_record(table):
    """Claude Code owns its conversation id, so the record follows the pane.

    A resume of a session Claude still considers running comes back as a copy
    under a new id. Left alone the record keeps pointing at the id the tab was
    launched with, and the next restore resumes a conversation that no longer
    exists — which is how three tabs came back empty on 2026-09-17.
    """
    name = "hai-cat-1"
    terminal_tmux._create_session(name, table["cat"], "token", "/tmp", 80, 24, key="cat")
    terminal_records._remember(name, {"key": "cat", "cwd": "/tmp", "session_id": "launched-with"})
    terminal_tmux._tmux(
        "set-option", "-p", "-t", name, terminal.SESSION_ID_OPTION, "what-it-is-really-in",
    )

    [session] = terminal._sessions_frame(table)["sessions"]

    assert terminal._records()[name]["session_id"] == "what-it-is-really-in"
    assert session["session_id"] == "what-it-is-really-in"


def test_a_pane_that_reports_nothing_leaves_the_record_alone(table):
    """Only Claude Code's hook writes that option; a launcher without one — omp,
    a shell, a doctor run — must not have its record blanked by the poll."""
    name = "hai-cat-1"
    terminal_tmux._create_session(name, table["cat"], "token", "/tmp", 80, 24, key="cat")
    terminal_records._remember(name, {"key": "cat", "cwd": "/tmp", "session_id": "keep-me"})

    terminal._sessions_frame(table)

    assert terminal._records()[name]["session_id"] == "keep-me"


def test_the_tmux_server_runs_outside_this_process_cgroup(table):
    """The one thing that keeps a terminal alive across `systemctl restart`.

    A tmux server forked straight from the gateway sits in
    `hai-surface.service`'s cgroup, and systemd kills that whole cgroup when the
    unit stops — which is how a restart took six live sessions with it on
    2026-09-17. The first session therefore starts inside a systemd scope, and
    what this asserts is the consequence: the server is in a cgroup of its own,
    not in the one this process is in.
    """
    probe = subprocess.run(
        ["systemd-run", "--user", "--scope", "--quiet", "true"],
        capture_output=True, timeout=10,
    )
    if probe.returncode != 0:
        pytest.skip("no usable systemd user manager here")
    terminal_tmux._create_session("hai-cat-1", table["cat"], "token", "/tmp", 80, 24, key="cat")
    pid = terminal_tmux._tmux("display-message", "-p", "#{pid}").stdout.strip()
    server = open(f"/proc/{pid}/cgroup").read()
    assert ".scope" in server, f"the server is not in a scope of its own: {server}"
    assert server != open("/proc/self/cgroup").read(), "the server shares this cgroup"


async def test_a_session_survives_its_socket_closing(table):
    """The rule this whole change reverses: closing the socket used to SIGHUP
    then SIGKILL the child. Now it only detaches — the tmux session, and the
    program running in it, are untouched."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]

    pane_pid = terminal_tmux._tmux("list-panes", "-t", name, "-F", "#{pane_pid}").stdout.strip()
    assert pane_pid, "the session never started a pane"
    os.kill(int(pane_pid), 0)  # alive, blocked reading its pty

    conn.hang_up()
    await served

    assert name in terminal_tmux._list_sessions(), "the session was killed with the socket"
    os.kill(int(pane_pid), 0)  # still alive: only the one client detached


async def test_a_resize_after_attaching_reaches_the_tmux_window(table):
    """The page sends its real size once the socket is open, which is after the
    attach already fixed one. That later `resize` has to move the tmux window,
    or everything below the attach-time height stays unpainted."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]

    conn.push({"resize": [100, 40]})
    size = ""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        size = terminal_tmux._tmux("list-windows", "-t", name, "-F",
                              "#{window_width}x#{window_height}").stdout.strip()
        if size == "100x40":
            break
        await asyncio.sleep(0.05)
    assert size == "100x40", f"tmux stayed at {size} after a resize to 100x40"

    conn.hang_up()
    await served


async def test_a_session_carries_the_title_and_state_its_agent_set(table):
    """A tab is named by what the program inside says it is doing — Claude Code
    titles its pane with the task — and marked by what its hooks say it is
    doing. tmux's own default title is the host name, which names nothing, so
    until a program sets one there is no title at all."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]
    [session] = terminal._sessions_frame(table)["sessions"]
    assert (session["task"], session["state"]) == ("", "")

    # Both are written from inside the pane, never through this socket, and
    # the page still has to hear of them.
    terminal_tmux._tmux("select-pane", "-t", name, "-T", "✳ Fix the tab row")
    terminal_tmux._tmux("set-option", "-p", "-t", name, terminal.STATE_OPTION, "waiting")
    async with asyncio.timeout(5):
        while not any(s["state"] == "waiting"
                      for f in conn.of_type("sessions") for s in f["sessions"]):
            await asyncio.sleep(0.05)
    [session] = conn.of_type("sessions")[-1]["sessions"]
    assert session["task"] == "✳ Fix the tab row"

    # A value no hook writes is not a state the page is handed.
    terminal_tmux._tmux("set-option", "-p", "-t", name, terminal.STATE_OPTION, "<b>pwned</b>")
    [session] = terminal._sessions_frame(table)["sessions"]
    assert session["state"] == ""

    conn.hang_up()
    await served


def test_a_done_agent_with_a_command_still_running_is_flagged(tmp_path):
    """A finished agent that left a command in the background (a watch loop, a
    dev server) keeps its tab's unread green. The pane program here stands in
    for the agent: a shell child is such a command, a plain `sleep` child is
    the shape of an MCP server and must not count."""
    table_path = tmp_path / "terminals.toml"
    table_path.write_text(
        '[terminals.bg]\nargv = ["/bin/sh", "-c", '
        '"sh -c \'sleep 31.5; true\' & sleep 32.5 & exec sleep 60"]\ncwd = "/tmp"\n'
    )
    table = terminal.load_table(table_path)
    name = "hai-bg-1"
    terminal_tmux._create_session(name, table["bg"], "token", "/tmp", 80, 24, key="bg")

    def session():
        [s] = terminal._sessions_frame(table)["sessions"]
        return s

    pane = terminal_tmux._tmux("display-message", "-p", "-t", name, "#{pane_pid}").stdout.strip()
    deadline = time.time() + 5
    while not terminal.runs_shell(pane):
        assert time.time() < deadline, "the pane's shell child never appeared"
        time.sleep(0.05)
    # Only a done agent is flagged: a working one runs commands as its job.
    terminal_tmux._tmux("set-option", "-p", "-t", name, terminal.STATE_OPTION, "working")
    assert session()["shells"] is False
    terminal_tmux._tmux("set-option", "-p", "-t", name, terminal.STATE_OPTION, "done")
    assert session()["shells"] is True

    # By pid, never `pkill -f`: that pattern matches whatever shell ran pytest.
    [shell] = subprocess.run(["pgrep", "-P", pane, "-x", "sh"], capture_output=True,
                             text=True).stdout.split()
    subprocess.run(["pkill", "-P", shell])
    os.kill(int(shell), 15)
    deadline = time.time() + 5
    while session()["shells"]:
        assert time.time() < deadline, "a finished command still reads as running"
        time.sleep(0.05)
    subprocess.run(["pkill", "-P", pane])


def test_sessions_are_listed_oldest_first_not_by_name(table):
    """The tab row reads in this order. A launch takes the lowest free number,
    so a new terminal can be named into a gap between two older ones; listed
    by name it then appeared in the middle of the row instead of at its end."""
    terminal_tmux._create_session("hai-cat-2", table["cat"], "token", "/tmp", 80, 24, key="cat")
    time.sleep(1.1)  # session_created counts whole seconds
    terminal_tmux._create_session("hai-cat-1", table["cat"], "token", "/tmp", 80, 24, key="cat")
    names = [s["name"] for s in terminal._sessions_frame(table)["sessions"]]
    assert names == ["hai-cat-2", "hai-cat-1"]


async def test_attaching_to_a_live_session_replays_history_then_streams(table):
    """A second socket sees what happened before it connected, then keeps up
    with what happens after — the two `output` frames the contract promises."""
    first = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served_first = asyncio.ensure_future(terminal.serve(first, "token", table))
    name = (await first.wait_for("started"))["session"]
    first.push({"input": "before-the-attach\n"})
    await first.wait_for("output")  # round-tripped through the pane already
    first.hang_up()
    await served_first

    second = FakeConnection({"attach": name, "cols": 80, "rows": 24})
    served_second = asyncio.ensure_future(terminal.serve(second, "token", table))
    attached = await second.wait_for("attached")
    assert attached == {"attached": name, "key": "cat", "title": "cat"}
    await second.wait_for_text("before-the-attach")  # replayed, from before this socket existed
    # The replay is the first output frame, and the page writes it with
    # convertEol off: a bare LF there would stack every line in a staircase.
    replay = second.of_type("output")[0]["output"]
    assert "before-the-attach\r\n" in replay
    assert replay.count("\n") == replay.count("\r\n"), "a bare LF in the replay"

    second.push({"input": "after-the-attach\n"})
    await second.wait_for_text("after-the-attach")  # and the live stream after it

    second.hang_up()
    await served_second


async def test_stop_kills_only_the_named_session_and_broadcasts_to_everyone(table):
    """`stop` ends the session it names, whatever socket is attached to it,
    and the resulting `sessions` frame reaches every open socket — not only
    whichever one sent the `stop`."""
    a = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served_a = asyncio.ensure_future(terminal.serve(a, "token", table))
    name_a = (await a.wait_for("started"))["session"]
    a.hang_up()
    await served_a

    b = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served_b = asyncio.ensure_future(terminal.serve(b, "token", table))
    name_b = (await b.wait_for("started"))["session"]
    b.hang_up()
    await served_b

    bystander = FakeConnection()  # open, idle, attached to nothing
    served_bystander = asyncio.ensure_future(terminal.serve(bystander, "token", table))
    await bystander.wait_for("sessions")  # the one sent on connect

    stopper = FakeConnection({"stop": name_a})
    served_stopper = asyncio.ensure_future(terminal.serve(stopper, "token", table))
    assert (await stopper.wait_for("stopped"))["stopped"] == name_a
    stopper.hang_up()
    await served_stopper

    live = terminal_tmux._list_sessions()
    assert name_b in live, "the session that was not stopped disappeared too"
    assert name_a not in live, "the stop did not actually end the session"

    after = await bystander.wait_for("sessions", nth=2)
    names = {s["name"] for s in after["sessions"]}
    assert names, "the sessions frame came back with nothing to check"
    assert name_a not in names
    assert name_b in names

    bystander.hang_up()
    await served_bystander
    terminal_tmux._tmux("kill-session", "-t", name_b)


async def test_a_malformed_name_is_refused_before_reaching_tmux(table):
    """`stop` and `attach` both check the name against the pattern first — a
    value that never matches never reaches a tmux argument."""
    for msg in ({"attach": "not-hai-prefixed"}, {"stop": "hai-cat-x"}, {"attach": "hai-CAT-1"}):
        conn = FakeConnection(msg)
        conn.hang_up()
        await terminal.serve(conn, "token", table)
        assert conn.of_type("error"), f"{msg} was not refused"
        assert conn.of_type("attached") == []
        assert conn.of_type("stopped") == []


async def test_a_live_looking_name_tmux_does_not_list_is_refused(table):
    """The pattern alone is not enough: the name must also currently be a
    session tmux actually has, or it is refused just the same."""
    for msg in ({"attach": "hai-cat-999"}, {"stop": "hai-cat-999"}):
        conn = FakeConnection(msg)
        conn.hang_up()
        await terminal.serve(conn, "token", table)
        assert conn.of_type("error"), f"{msg} was not refused"


def test_the_shell_launcher_is_gated_on_the_environment_variable(tmp_path, monkeypatch):
    """`shell` runs with no allowlist inside it, so it exists in the table
    only for a run that has deliberately opted in with HAI_TERMINAL_SHELL=1."""
    path = tmp_path / "terminals.toml"
    path.write_text('[terminals.shell]\nargv = ["/usr/bin/zsh", "-l"]\ncwd = "~"\n')

    monkeypatch.delenv("HAI_TERMINAL_SHELL", raising=False)
    assert "shell" not in terminal.load_table(path)

    monkeypatch.setenv("HAI_TERMINAL_SHELL", "0")
    assert "shell" not in terminal.load_table(path), 'only "1" may opt in'

    monkeypatch.setenv("HAI_TERMINAL_SHELL", "1")
    assert "shell" in terminal.load_table(path)


def test_a_custom_shell_is_gated_like_the_shipped_one(tmp_path, monkeypatch):
    """`add_custom` is the cockpit's "+": typing `bash` there must not open the
    raw shell the shipped `shell` entry is gated for."""
    path = tmp_path / "terminals.toml"
    path.write_text('[terminals.omp]\nargv = ["omp"]\ncwd = "~"\n')
    monkeypatch.delenv("HAI_TERMINAL_SHELL", raising=False)

    for argv in (["bash"], ["/usr/bin/zsh", "-l"], ["sh", "-i"]):
        with pytest.raises(terminal.TerminalError, match="HAI_TERMINAL_SHELL"):
            terminal.add_custom_terminal("sh1", "sh1", argv, default_path=path)
    assert "sh1" not in terminal.load_table(path)
    # Any other program is the owner's own choice, and a shell handed a fixed
    # script runs only that script: both are what the help page documents.
    assert "lazygit" in terminal.add_custom_terminal("lazygit", "", ["lazygit"], default_path=path)
    table = terminal.add_custom_terminal("cat", "", ["sh", "-c", "cat ~/x"], default_path=path)
    assert "cat" in table
    pipe = ["bash", "-lc", "ls | head"]
    assert "pipe" in terminal.add_custom_terminal("pipe", "", pipe, default_path=path)

    monkeypatch.setenv("HAI_TERMINAL_SHELL", "1")
    assert "sh1" in terminal.add_custom_terminal("sh1", "sh1", ["bash"], default_path=path)


async def test_the_tmux_config_leaves_no_key_that_could_start_a_second_thing(table):
    """The allowlist is only worth what tmux's own keys leave of it: a bound
    prefix opens a new window running a shell, and nothing on the socket would
    ever see it. The shipped config is what closes that, so assert on a server
    started exactly the way `terminal.py` starts one."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]

    # The mouse is bound back gesture by gesture (terminal.tmux.conf). Each
    # binding may only scroll, select or forward: every verb that could start
    # a process — run-shell, a shell `if-shell` without -F, new-window,
    # split-window, respawn, a pipe out of copy mode, a prompt — is absent.
    bound = terminal_tmux._tmux("list-keys").stdout.splitlines()
    assert bound, "the mouse bindings did not load"
    allowed = {"bind-key", "-T", "root", "copy-mode", "if-shell", "-F",
               "send-keys", "-M", "-X", "-N", "3", "-e", "{", "}", "Up", "Down",
               "cancel", "scroll-up", "scroll-down-and-cancel", "begin-selection",
               "copy-selection-and-cancel", ";", "WheelUpPane", "WheelDownPane",
               "MouseDrag1Pane", "MouseDragEnd1Pane", "Any"}
    for line in bound:
        words = [w for w in line.replace(";", " ; ").split() if not w.startswith('"#{')]
        assert set(words) <= allowed, f"a binding can do more than scroll or select: {line}"
    for option in ("prefix", "prefix2"):
        value = terminal_tmux._tmux("show-options", "-g", option).stdout.strip()
        assert value.endswith("None"), f"{option} is set: {value!r}"

    # The session really is up, so the emptiness above is a live server's
    # answer and not a config that failed to load and took the keys with it.
    assert name in terminal_tmux._list_sessions()

    # A one-shot launcher (status, doctor, smoke) is only readable because the
    # pane outlives it: without remain-on-exit the session dies with the
    # program and the tab closes on the last line it printed.
    assert terminal_tmux._tmux(
        "show-options", "-wg", "remain-on-exit"
    ).stdout.strip() == "remain-on-exit on"

    conn.hang_up()
    await served


FIXTURE = Path(__file__).resolve().parent / "tui_fixture.py"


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
    return terminal.load_table(path)


async def _launched(table, key, token="the-shared-token"):
    conn = FakeConnection({"launch": key, "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, token, table))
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


async def test_every_pane_gets_its_own_environment_and_no_other_panes(tmp_path):
    """tmux builds a pane from the server's environment, which is whatever the
    first session's client had: a variable meant for a later session never
    reached it, and the first one's token reached every session after it. A
    server is started by one launcher here and a second is checked against it."""
    table = _fixture_table(tmp_path)
    table["plain"]["token_env"] = "LEAKED_TOKEN"
    first, first_served, _ = await _launched(table, "plain", token="first-secret")
    second, second_served, _ = await _launched(table, "classic")
    env = await _until(lambda: _env_file(tmp_path, "classic"))
    got = subprocess.run(["tmux", "-L", terminal_tmux.TMUX_SOCKET, "show-environment", "-g"],
                         capture_output=True, text=True).stdout
    assert "first-secret" not in got, "a launcher's token is in the server's environment"
    assert "TUI_LOG" not in got
    assert env, "the second session's table environment never reached its pane"
    for conn, served in ((first, first_served), (second, second_served)):
        conn.hang_up()
        await served


async def test_a_pane_gets_the_desktop_the_owner_is_on_now(tmp_path, monkeypatch):
    """Claude Code copies and reads pasted images through `xclip`, which needs
    the display. The gateway starts before the desktop exports it, so the pane
    must get what `_desktop_env` reads at spawn, not the gateway's own boot
    environment — asserted on a server that was started without it."""
    table = _fixture_table(tmp_path)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setattr(terminal_tmux, "_desktop_env", lambda: {})
    first, first_served, _ = await _launched(table, "plain")
    monkeypatch.setattr(terminal_tmux, "_desktop_env",
                        lambda: {"DISPLAY": ":77", "XAUTHORITY": "/tmp/xauth-test"})
    conn, served, _ = await _launched(table, "classic")
    env = await _until(lambda: _env_file(tmp_path, "classic"))
    assert env["DISPLAY"] == ":77" and env["XAUTHORITY"] == "/tmp/xauth-test", env
    for c, s in ((first, first_served), (conn, served)):
        c.hang_up()
        await s


def test_the_desktop_is_read_from_the_user_manager_over_the_boot_environment(
    tmp_path, monkeypatch
):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "systemctl"
    fake.write_text("#!/bin/sh\necho HOME=/x\necho DISPLAY=:9\necho XAUTHORITY=/tmp/a\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("DISPLAY", ":0-stale")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert terminal_tmux._desktop_env() == {"DISPLAY": ":9", "XAUTHORITY": "/tmp/a"}


async def test_the_wheel_reaches_a_program_that_asked_for_the_mouse(tmp_path):
    """Claude Code's fullscreen renderer scrolls its own conversation, so the
    wheel must arrive as the SGR report the page's xterm sends — and never as
    arrow keys, which Claude Code reads as prompt history."""
    table = _fixture_table(tmp_path)
    conn, served, name = await _launched(table, "fullscreen")
    await conn.wait_for_text("FULLSCREEN READY")
    conn.push({"input": "\x1b[<64;10;10M\x1b[<65;10;10M"})
    log = tmp_path / "fullscreen.log"
    got = await _until(lambda: b"\x1b[<65;" in log.read_bytes() and log.read_bytes())
    assert b"\x1b[<64;" in got and b"\x1b[A" not in got and b"\x1bOA" not in got, got
    assert _pane(name, "#{pane_in_mode}") == "0", "the wheel put a mouse program in copy mode"
    conn.hang_up()
    await served


async def test_a_drag_in_a_mouse_program_is_its_copy_and_reaches_the_page(tmp_path):
    """Claude Code copies its own selection on release and says so with an
    OSC 52; tmux must pass that up to the page, which is the clipboard."""
    table = _fixture_table(tmp_path)
    conn, served, name = await _launched(table, "fullscreen")
    await conn.wait_for_text("FULLSCREEN READY")
    conn.push({"input": "\x1b[<0;3;5M\x1b[<32;9;5M\x1b[<0;9;5m"})
    seen = await conn.wait_for_text("\x1b]52;")
    import base64 as b64
    payload = seen.split("\x1b]52;", 1)[1].split(";", 1)[1].split("\x07", 1)[0].split("\x1b", 1)[0]
    assert b64.b64decode(payload).decode() == "fixture-selection-text"
    conn.hang_up()
    await served


async def test_the_wheel_scrolls_history_on_the_normal_screen_and_typing_leaves_it(tmp_path):
    """A program on the normal screen has its scrollback in tmux: the first
    notch already scrolls, scrolling back down to the bottom leaves history,
    a key leaves it too — and the program never sees an arrow key."""
    table = _fixture_table(tmp_path)
    conn, served, name = await _launched(table, "classic")
    await conn.wait_for_text("CLASSIC READY")
    conn.push({"input": "\x1b[<64;10;10M"})
    assert await _until(lambda: _pane(name, "#{scroll_position}") not in ("", "0"))
    conn.push({"input": "\x1b[<65;10;10M" * 5})
    await _until(lambda: _pane(name, "#{pane_in_mode}") == "0")
    conn.push({"input": "\x1b[<64;10;10M"})
    await _until(lambda: _pane(name, "#{pane_in_mode}") == "1")
    conn.push({"input": "x"})
    await _until(lambda: _pane(name, "#{pane_in_mode}") == "0")
    conn.push({"input": "typed"})
    log = tmp_path / "classic.log"
    got = await _until(lambda: b"typed" in log.read_bytes() and log.read_bytes())
    assert b"\x1b[A" not in got and b"\x1b[<" not in got, got
    conn.hang_up()
    await served


async def test_a_drag_on_the_normal_screen_copies_to_the_page(tmp_path):
    """No program owns the mouse there, so tmux selects, and the release hands
    the text to the page as OSC 52 — the page's only way to the clipboard."""
    table = _fixture_table(tmp_path)
    conn, served, name = await _launched(table, "classic")
    await conn.wait_for_text("CLASSIC READY")
    # One event per write, the way the page's xterm sends a drag: tmux drops
    # the copy's OSC 52 for a client with a redraw still pending, so a whole
    # drag arriving in one read (no human does that) copies to tmux alone.
    for event in ("\x1b[<0;1;3M", "\x1b[<32;6;3M", "\x1b[<32;14;3M", "\x1b[<0;14;3m"):
        conn.push({"input": event})
        await asyncio.sleep(0.15)
    seen = await conn.wait_for_text("\x1b]52;")
    import base64 as b64
    payload = seen.split("\x1b]52;", 1)[1].split(";", 1)[1].split("\x07", 1)[0].split("\x1b", 1)[0]
    assert b64.b64decode(payload).decode().startswith("history line"), payload
    assert _pane(name, "#{pane_in_mode}") == "0", "the copy left the pane in copy mode"
    conn.hang_up()
    await served


def test_a_custom_terminal_is_frozen_once_and_never_edited(tmp_path):
    """The write-then-frozen contract: a second add of the same key is
    refused rather than replacing the command, and only removing it first
    opens the name back up."""
    path = tmp_path / "terminals.toml"
    path.write_text(TABLE)

    table = terminal.add_custom_terminal(
        "lazygit", "lazygit", ["/usr/bin/lazygit"], default_path=path
    )
    assert table["lazygit"]["argv"] == ["/usr/bin/lazygit"]
    assert table["lazygit"]["title"] == "lazygit"
    # The shipped entries are untouched by a custom one landing beside them.
    assert table["echo"]["argv"][0] == "/bin/sh"

    with pytest.raises(terminal.TerminalError, match="already a terminal"):
        terminal.add_custom_terminal("lazygit", "lazygit", ["/usr/bin/htop"], default_path=path)
    # The refused second write did not overwrite the file with the new argv.
    assert terminal.load_table(path)["lazygit"]["argv"] == ["/usr/bin/lazygit"]

    with pytest.raises(terminal.TerminalError, match="already a terminal"):
        terminal.add_custom_terminal("echo", "echo", ["/usr/bin/true"], default_path=path)

    table = terminal.remove_custom_terminal("lazygit", default_path=path)
    assert "lazygit" not in table

    with pytest.raises(terminal.TerminalError, match="not a custom terminal"):
        terminal.remove_custom_terminal("lazygit", default_path=path)
    with pytest.raises(terminal.TerminalError, match="not a custom terminal"):
        # A shipped entry is never removable through this path.
        terminal.remove_custom_terminal("echo", default_path=path)

    table = terminal.add_custom_terminal("lazygit", "lazygit", ["/usr/bin/htop"], default_path=path)
    assert table["lazygit"]["argv"] == ["/usr/bin/htop"], "the name is free again once removed"


def test_a_custom_terminal_key_is_checked_the_same_way_a_session_name_is(tmp_path):
    path = tmp_path / "terminals.toml"
    path.write_text(TABLE)
    for bad in ["Has-Caps", "-leading-dash", "has space", "semi;colon", ""]:
        with pytest.raises(terminal.TerminalError, match="not a valid terminal name"):
            terminal.add_custom_terminal(bad, bad, ["/usr/bin/true"], default_path=path)
    with pytest.raises(terminal.TerminalError, match="needs a command"):
        terminal.add_custom_terminal("empty", "empty", [], default_path=path)


async def test_add_custom_over_the_socket_runs_the_exact_command_frozen(
    table, tmp_path, monkeypatch
):
    """The one path the cockpit's "+" actually uses: a command line typed
    once, parsed the way a shell would, then launched by key — never by
    sending the command line itself at launch time."""
    path = tmp_path / "terminals.toml"
    monkeypatch.setenv("HAI_SURFACE_TERMINALS", str(path))

    conn = FakeConnection(
        {"add_custom": {
            "key": "greeter", "title": "greeter",
            # A sleep after, like the shipped "echo" launcher above: the pane
            # would otherwise exit and the session vanish before the attach
            # below has a chance to read it.
            "command": "/bin/sh -c 'echo hi there; sleep 0.3'",
        }},
    )
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    frame = await conn.wait_for("launchers", nth=2)
    assert {"key": "greeter", "title": "greeter", "custom": True} in frame["launchers"]

    conn.push({"launch": "greeter", "cols": 80, "rows": 24})
    await conn.wait_for_text("hi there")
    conn.hang_up()
    await served

    # Frozen on disk, so a fresh connection sees it too.
    assert "greeter" in terminal.load_table(path)

    second = FakeConnection({"add_custom": {"key": "greeter", "command": "echo again"}})
    served2 = asyncio.ensure_future(terminal.serve(second, "token", None))
    err = await second.wait_for("error")
    assert "already a terminal" in err["error"]
    second.hang_up()
    await served2


async def test_remove_custom_over_the_socket_drops_only_that_entry(table, tmp_path, monkeypatch):
    path = tmp_path / "terminals.toml"
    monkeypatch.setenv("HAI_SURFACE_TERMINALS", str(path))
    terminal.add_custom_terminal("scratch", "scratch", ["/bin/true"], default_path=path)

    conn = FakeConnection({"remove_custom": "scratch"})
    served = asyncio.ensure_future(terminal.serve(conn, "token", None))
    frame = await conn.wait_for("launchers", nth=2)
    assert "scratch" not in {launcher["key"] for launcher in frame["launchers"]}
    conn.hang_up()
    await served

    other = FakeConnection({"remove_custom": "echo"})
    served2 = asyncio.ensure_future(terminal.serve(other, "token", table))
    err = await other.wait_for("error")
    assert "not a custom terminal" in err["error"]
    other.hang_up()
    await served2


def test_a_malformed_table_is_refused_whole(tmp_path):
    """Half a launcher table is a table nobody can predict by reading it."""
    bad = tmp_path / "terminals.toml"
    bad.write_text('[terminals.oops]\nargv = "not a list"\n')
    with pytest.raises(terminal.TerminalError, match="non-empty list"):
        terminal.load_table(bad)

    with pytest.raises(terminal.TerminalError, match="no launcher table"):
        terminal.load_table(tmp_path / "absent.toml")


def test_the_shipped_table_starts_nothing_that_takes_a_command(monkeypatch):
    """The repo's own table, read as the gateway reads it — with `shell`
    itself dropped, since this run does not opt in to it."""
    monkeypatch.delenv("HAI_TERMINAL_SHELL", raising=False)
    table = terminal.load_table()
    assert set(table) == {
        "claude", "claude-hai", "omp", "omp-hai", "doctor", "status", "smoke", "install",
        "companions", "openjarvis",
    }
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
    # The metered path covers what the agent says to a model, not what it does
    # to the machine; the hook is the half that gates its tool calls, and it
    # fails closed, so losing it here would quietly widen this launcher.
    assert any(a.startswith("--hook=") for a in table["omp-hai"]["argv"]), (
        "omp-hai must carry the policy hook, or its tool calls are ungoverned"
    )
    # claude-hai is the owner's binary under this composition's configuration alone:
    # its own settings file, project setting sources only, and no MCP server but the
    # one this repo declares. Losing any of the three silently makes it a second copy
    # of `claude` running his setup, which is the entry it exists to be different from.
    hai_argv = table["claude-hai"]["argv"]
    assert "claude_hai_settings.json" in " ".join(hai_argv), (
        "claude-hai must carry its own settings file, or an edit there reaches the owner"
    )
    assert hai_argv[hai_argv.index("--setting-sources") + 1] == "project", (
        "claude-hai must load project settings only, or the owner's user settings load"
    )
    assert "--strict-mcp-config" in hai_argv and "--mcp-config" in hai_argv, (
        "claude-hai must name its MCP config, or the owner's user-scope servers load"
    )
    assert table["claude"]["argv"] != hai_argv, "the two Claude launchers start the same way"

    assert not table["omp"]["token_env"], "the plain omp launcher must not get the token"
    assert not table["claude"]["token_env"], (
        "Claude Code speaks the Anthropic API, not hai-context's /v1 — handing it "
        "the token would route nothing and leak it into a child's environment"
    )
    # The setup banner's button starts this one and no argument reaches it from
    # the page: `install.sh` re-run bare is idempotent, while its own `--trust`
    # would set the autonomy preset from a click.
    assert table["install"]["argv"] == [
        os.path.expanduser("~/Documents/GitHub/hai-os/machine/install/install.sh")
    ]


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
        Config(tokens={"cockpit": "shared-local-token"}, host="127.0.0.1", port=0), log=log
    )
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        headers = {"x-hai-token": "shared-local-token"}
        async with connect(url + "/terminal", additional_headers=headers) as ws:
            assert [c["key"] for c in json.loads(await ws.recv())["launchers"]] == ["cat", "echo"]
            await ws.send(json.dumps({"launch": "echo", "cols": 80, "rows": 24}))
            seen = []
            async with asyncio.timeout(10):
                while "hello-from-the-pty" not in "".join(
                    f.get("output", "") for f in seen
                ):
                    seen.append(json.loads(await ws.recv()))
        # Across the frames, not at the head of one: what arrives is tmux
        # repainting a screen, and the alt-screen setup comes before the child
        # has written anything at all.
        printed = "".join(f.get("output", "") for f in seen)
        assert "hello-from-the-pty" in printed, seen
        # The pane outlives the program now (remain-on-exit), so nothing
        # reports an exit over this socket: a finished launcher is a session
        # still listed, holding its output until the page closes the tab.
        assert [f for f in seen if "exit" in f] == []

        # The same port with no path is still the AG-UI stream it has always been.
        async with connect(url, additional_headers=headers) as ws:
            assert "type" in json.loads(await ws.recv()), "the default path stopped serving AG-UI"

    launched = [
        json.loads(row[0]) for row in log._conn.execute("SELECT payload FROM events").fetchall()
    ]
    assert [e["value"]["launcher"] for e in launched if e.get("name") == "terminal.launched"] == [
        "echo"
    ], "the launch never reached the accountability log"


def test_active_sessions_sees_output_and_not_a_session_sitting_quiet():
    """tmux's own `session_activity` does not move with output (measured
    2026-09-12) — `window_activity` does, and that difference is the whole
    reason the avatar can tell a coding turn from a prompt waiting for input.

    tmux reports that stamp in whole seconds, so up to a second of the window
    is lost to truncation alone: the window here is two seconds, which still
    leaves the quiet session (2.5s old) outside it. A one-second window failed
    whenever the read fell late in a second, and more often on a loaded box.
    """
    terminal_tmux._tmux(
        "new-session", "-d", "-s", "hai-omp-1",
        "sh", "-c", "while true; do echo tick; sleep 0.1; done",
    )
    terminal_tmux._tmux("new-session", "-d", "-s", "hai-omp-2", "sleep", "30")
    time.sleep(2.5)

    active = terminal.active_sessions(within_s=2.0)

    assert "hai-omp-1" in active, "a window writing output is the busy signal"
    assert "hai-omp-2" not in active, "a quiet session must not pin the orb to working"


def test_active_sessions_reads_the_stamp_and_ignores_what_is_not_ours(monkeypatch):
    """The parse, with no timing in it: only our own session names count, a
    stamp tmux could not print is skipped rather than raising, and the cutoff
    is exclusive of anything older than the window."""
    listing = "hai-omp-1\t1000\nhai-omp-2\t900\nsomeone-elses\t1000\nhai-omp-3\tnot-a-number\n"
    monkeypatch.setattr(terminal_tmux, "_tmux",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=listing, stderr=""),
    )
    assert terminal.active_sessions(within_s=50, now=1000.0) == ["hai-omp-1"]


def test_the_shipped_table_names_no_home_but_this_ones():
    """No launcher hands a child a path under somebody else's home — wherever in
    the argument it appears. Three were `--hook=<abs>`, one was `--settings
    <abs>`, and `omp-hai`'s `--model` carried one inside a routing name, which
    nothing expands at all. On any checkout but the authoring box that is a tab
    that opens and vanishes: `claude --settings <missing>` exits before tmux
    draws it."""
    table = terminal.load_table()
    assert table, "the shipped table parsed to nothing"
    home = str(Path.home()) + "/"
    for key, spec in table.items():
        for arg in spec["argv"]:
            at = arg.find("/home/")
            assert at == -1 or arg[at:].startswith(home), f"{key}: {arg}"


def test_a_flag_carrying_a_tilde_path_is_expanded_too():
    """`Path.expanduser` only looks at the front of a string, which is why the
    `--hook=` entries could not use `~` before."""
    home = str(Path.home())
    assert terminal._expand_home("~/x") == f"{home}/x"
    assert terminal._expand_home("--hook=~/x") == f"--hook={home}/x"
    # Not a path, and a `~` that is not the start of the value: left alone.
    assert terminal._expand_home("--model") == "--model"
    assert terminal._expand_home("hai/~/x") == "hai/~/x"


def test_active_sessions_is_empty_with_no_server_running():
    assert terminal.active_sessions() == []


def test_no_tmux_on_the_box_answers_instead_of_raising(monkeypatch):
    """A box with no tmux installed at all. `_tmux` promises its callers a
    `returncode` to read, so the missing binary is answered as 127 — a
    FileNotFoundError here escaped `poll_terminal_activity` into the pump
    `__main__.run` gathers and closed the gateway's own :18700 listener."""
    def no_tmux(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "tmux")

    # Undone inside the test: `subprocess` here is the same module object the
    # socket fixture's teardown calls, and it would inherit the patch.
    with monkeypatch.context() as patched:
        patched.setattr(subprocess, "run", no_tmux)
        assert terminal_tmux._tmux("list-windows").returncode == 127
        assert terminal.active_sessions() == []
        assert terminal_tmux._list_sessions() == {}


def test_argv_for_appends_the_flag_only_to_claude_at_experimental(tmp_path, monkeypatch):
    """Both Claude launchers follow the dial; every other launcher, and every
    other dial, gets its argv back unchanged."""
    dream_toml = tmp_path / "dream.toml"
    spec = {"argv": ["~/.local/bin/claude"]}

    dream_toml.write_text('dial = "experimental"\n')
    for key in sorted(terminal.CLAUDE_KEYS):
        assert terminal._argv_for(key, spec, str(dream_toml)) == [
            "~/.local/bin/claude", terminal.SKIP_PERMISSIONS_FLAG,
        ], f"{key} does not follow the dial"
    # A different launcher keeps its own gate even at Experimental.
    assert terminal._argv_for("omp-hai", spec, str(dream_toml)) == spec["argv"]

    dream_toml.write_text('dial = "partner"\n')
    assert terminal._argv_for("claude", spec, str(dream_toml)) == spec["argv"]

    # No dream_toml configured: never touch argv rather than guess.
    assert terminal._argv_for("claude", spec, None) == spec["argv"]


async def test_the_pump_keeps_a_character_split_across_two_reads_whole():
    """A pty read ends wherever its buffer did, often inside Claude Code's ●;
    each half decoded alone came out as U+FFFD and shifted the row a cell."""
    read_fd, write_fd = os.pipe()
    conn = FakeConnection()
    pump = asyncio.ensure_future(
        terminal._pump(conn, types.SimpleNamespace(master=read_fd), "hai-cat-1", {})
    )
    dot = "●".encode()
    os.write(write_fd, b"a" + dot[:2])
    await asyncio.sleep(0.1)  # read on its own, so the split is real
    os.write(write_fd, dot[2:] + b"b")
    os.close(write_fd)
    await pump
    os.close(read_fd)
    assert "".join(f["output"] for f in conn.of_type("output")) == "a●b"


async def test_the_terminals_that_were_open_come_back_after_a_restart(table):
    """What the owner asked for: the tmux server dies with a reboot, and the
    first page to open afterwards has its tabs back rather than an empty row."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]
    conn.hang_up()
    await served

    subprocess.run(["tmux", "-L", terminal_tmux.TMUX_SOCKET, "kill-server"], capture_output=True)
    assert terminal_tmux._list_sessions() == {}, "the reboot this stands in for did not happen"

    back = FakeConnection()
    back.hang_up()
    await terminal.serve(back, "token", table)

    listed = [s["name"] for s in back.of_type("sessions")[-1]["sessions"]]
    assert listed == [name], f"the tab did not come back: {listed}"


async def test_a_tab_still_attached_when_the_box_powers_off_comes_back(table):
    """A poweroff stops the tmux scope while the gateway, and the window's
    socket attached to the tab, are still up: the attach ending must not read
    as the owner closing the tab, or every open tab is forgotten on the way down."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]

    subprocess.run(["tmux", "-L", terminal_tmux.TMUX_SOCKET, "kill-server"], capture_output=True)
    await conn.wait_for("exit")
    conn.hang_up()
    await served

    back = FakeConnection()
    back.hang_up()
    await terminal.serve(back, "token", table)
    listed = [s["name"] for s in back.of_type("sessions")[-1]["sessions"]]
    assert listed == [name], f"the tab did not come back: {listed}"


async def test_a_session_the_owner_stopped_is_not_brought_back(table):
    """A stop is a decision, and the file is the record of what he would expect
    back — not of everything that ever ran."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]
    conn.push({"stop": name})
    await conn.wait_for("stopped")
    conn.hang_up()
    await served

    subprocess.run(["tmux", "-L", terminal_tmux.TMUX_SOCKET, "kill-server"], capture_output=True)
    back = FakeConnection()
    back.hang_up()
    await terminal.serve(back, "token", table)
    assert back.of_type("sessions")[-1]["sessions"] == [], "a stopped terminal came back"


async def test_nothing_is_restored_while_the_server_still_holds_a_session(table):
    """A remembered name missing from a live server is a program that ended with
    nobody attached; restoring it would resurrect a terminal he watched finish."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    await conn.wait_for("started")
    conn.hang_up()
    await served

    terminal_records._remember("hai-cat-7", {"key": "cat", "cwd": "/tmp"})
    assert terminal.restore_sessions(table, "token") == []
    assert "hai-cat-7" not in terminal_tmux._list_sessions()


def test_a_resumed_launcher_is_handed_the_conversation_it_had(tmp_path, monkeypatch):
    """Claude Code is given an id we mint, so resuming is that same id; omp has
    no such flag, so it gets a session directory of its own and resumes the
    newest file in it. Everything else in the table resumes with nothing."""
    monkeypatch.setattr(terminal_records, "STATE_DIR", tmp_path)
    record: dict = {}
    first = terminal._resume_args("claude", "hai-claude-1", record, resuming=False)
    assert first[0] == "--session-id" and first[1] == record["session_id"]
    again = terminal._resume_args("claude", "hai-claude-1", record, resuming=True)
    assert again == ["--resume", record["session_id"]], "resumed a different conversation"
    # The composition's own Claude launcher resumes the same way, or a tab restored
    # after a reboot comes back empty.
    other: dict = {}
    assert terminal._resume_args("claude-hai", "hai-claude-hai-1", other, resuming=False)[0] == (
        "--session-id"
    )

    session_dir = tmp_path / "omp" / "hai-omp-1"
    fresh = terminal._resume_args("omp", "hai-omp-1", {}, resuming=False)
    assert fresh == ["--session-dir", str(session_dir)]
    assert terminal._resume_args("omp", "hai-omp-1", {}, resuming=True) == fresh, (
        "resumed a session directory that has nothing in it"
    )
    (session_dir / "2026-09-01T00-00-00Z_old.jsonl").write_text("{}\n")
    (session_dir / "2026-09-02T00-00-00Z_new.jsonl").write_text("{}\n")
    assert terminal._resume_args("omp", "hai-omp-1", {}, resuming=True) == [
        *fresh, "--resume", str(session_dir / "2026-09-02T00-00-00Z_new.jsonl"),
    ]

    assert terminal._resume_args("cat", "hai-cat-1", {}, resuming=True) == []


def test_a_pane_left_working_by_a_hook_that_never_ran_stops_being_teal():
    """The hooks are edges: one write when a turn starts, one when it ends. An
    agent killed, or a Stop swallowed behind a background task, leaves the last
    edge unwritten and the tab teal for the rest of the day — so `working` is
    believed only while the pane is still drawing."""
    assert terminal.effective_state("working", 1000.0, now=1005.0) == "working"
    assert terminal.effective_state("working", 1000.0, now=1100.0) == "done"
    # The other two are the agent's own word about itself and expire with it:
    # a pane waiting on the owner is quiet by definition.
    assert terminal.effective_state("waiting", 1000.0, now=1100.0) == "waiting"
    assert terminal.effective_state("done", 1000.0, now=1100.0) == "done"
    # Unchanged: only what a hook writes is a state, and a pane with no stamp
    # is taken at its word rather than guessed about.
    assert terminal.effective_state("<b>pwned</b>", 1000.0, now=1000.0) == ""
    assert terminal.effective_state("working", None, now=1e9) == "working"


def test_a_session_that_reported_done_is_not_working_however_much_it_draws(monkeypatch):
    """What the orb is built on: output alone lit it, so the owner scrolling a
    finished agent's screen read as a coding session still going."""
    listing = (
        "hai-omp-1\t1000\tworking\n"
        "hai-omp-2\t1000\tdone\n"
        "hai-omp-3\t1000\twaiting\n"
        "hai-omp-4\t1000\t\n"
        "hai-omp-5\t900\tworking\n"
    )
    monkeypatch.setattr(terminal_tmux, "_tmux",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=listing, stderr=""),
    )
    # 4 has no hooks at all — output is all there is to go on, and it counts.
    assert terminal.active_sessions(within_s=50, now=1000.0) == ["hai-omp-1", "hai-omp-4"]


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


def test_held_message_keys_walk_the_focus_to_the_asked_option():
    assert terminal.held_message_keys(HELD_SCREEN, "approve") == ["Down", "Enter"]
    assert terminal.held_message_keys(HELD_SCREEN, "deny") == ["Enter"]
    moved = HELD_SCREEN.replace("  ❯ Deny", "    Deny").replace("    Deliver", "  ❯ Deliver")
    assert terminal.held_message_keys(moved, "approve") == ["Enter"]
    assert terminal.held_message_keys(moved, "deny") == ["Up", "Enter"]
    # Gone from the screen, or no focus to read: nothing is typed.
    assert terminal.held_message_keys("❯ some prompt", "approve") is None
    assert terminal.held_message_keys(HELD_SCREEN.replace("❯", " "), "approve") is None
    assert terminal.held_message_keys(HELD_SCREEN, "always") is None


def _held_pane(tmp_path, screen: str) -> tuple[str, Path]:
    """A real pane showing `screen`, whose keys land in the returned file."""
    name, typed, shown = "hai-claude-1", tmp_path / "typed", tmp_path / "screen"
    shown.write_text(screen)
    terminal_tmux._tmux("new-session", "-d", "-s", name, "-x", "120", "-y", "20",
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


def test_approving_a_held_message_types_down_then_enter_into_its_pane(tmp_path):
    name, typed = _held_pane(tmp_path, HELD_SCREEN)
    assert terminal.answer_held_message(name, "approve") is True
    assert _wait_for(typed) == "\x1b[B\n"


def test_no_key_reaches_a_pane_the_dialog_has_left(tmp_path):
    name, typed = _held_pane(tmp_path, "Deliver? no, just a prompt\n")
    assert terminal.answer_held_message(name, "approve") is False
    assert terminal.answer_held_message("not-a-cockpit-session", "approve") is False
    time.sleep(0.3)
    assert not typed.exists() or typed.read_text() == ""


# Resuming a past session: the id is the only thing the page supplies.

async def _resume(table, key, resume):
    conn = FakeConnection({"launch": key, "resume": resume, "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    await asyncio.wait_for(asyncio.sleep(0.5), 5)
    conn.hang_up()
    await served
    return conn


def _resume_table(tmp_path):
    return terminal.load_table(_write_table(tmp_path))


def _write_table(tmp_path):
    path = tmp_path / "resume.toml"
    path.write_text('[terminals.claude]\nargv = ["/bin/cat"]\ncwd = "/tmp"\n'
                    '[terminals.omp]\nargv = ["/bin/cat"]\ncwd = "/tmp"\n'
                    '[terminals.cat]\nargv = ["/bin/cat"]\ncwd = "/tmp"\n')
    return path


async def test_a_claude_resume_passes_the_id_and_records_it(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(terminal_tmux, "_create_session",
                        lambda *a, **kw: seen.update(extra=kw["extra"]))
    monkeypatch.setattr(terminal_records, "_remember", lambda name, record: seen.update(record=record))
    conn = await _resume(_resume_table(tmp_path), "claude", "f8503e97")
    assert seen["extra"] == ["--resume", "f8503e97"]
    assert seen["record"]["session_id"] == "f8503e97"
    assert conn.of_type("started")


async def test_an_omp_resume_passes_the_file_found_under_the_sessions_root(tmp_path, monkeypatch):
    root = tmp_path / "omp"
    (root / "proj").mkdir(parents=True)
    log = root / "proj" / "abc123.jsonl"
    log.write_text("{}\n")
    monkeypatch.setenv("HAI_OMP_SESSIONS", str(root))
    seen = {}
    monkeypatch.setattr(terminal_tmux, "_create_session",
                        lambda *a, **kw: seen.update(extra=kw["extra"]))
    await _resume(_resume_table(tmp_path), "omp", "abc123")
    assert seen["extra"][-2:] == ["--resume", str(log)]


@pytest.mark.parametrize("key,resume", [
    ("cat", "f8503e97"), ("claude", "../x"), ("claude", "-rf"), ("claude", 7),
    ("omp", "nosuchid"),
])
async def test_a_resume_that_cannot_be_honoured_is_refused_and_starts_nothing(
        tmp_path, monkeypatch, key, resume):
    monkeypatch.setenv("HAI_OMP_SESSIONS", str(tmp_path / "empty"))
    started = []
    monkeypatch.setattr(terminal_tmux, "_create_session", lambda *a, **kw: started.append(1))
    conn = await _resume(_resume_table(tmp_path), key, resume)
    assert conn.of_type("error") and not conn.of_type("started")
    assert not started


def test_records_are_one_file_per_host_written_whole(monkeypatch):
    terminal_records._remember("hai-cat-1", {"key": "cat", "cwd": "/tmp"})
    assert sorted(p.name for p in terminal_records.STATE_DIR.iterdir()) == ["sessions-box-a.json"]
    monkeypatch.setattr(socket, "gethostname", lambda: "box-b")
    assert terminal._records() == {}, "box B read box A's tabs"
    terminal_records._remember("hai-cat-2", {"key": "cat", "cwd": "/tmp"})
    assert sorted(p.name for p in terminal_records.STATE_DIR.iterdir()) == [
        "sessions-box-a.json", "sessions-box-b.json"]
    assert list(terminal._records()) == ["hai-cat-2"]


def test_a_corrupt_record_file_is_kept_and_logged_not_read_as_empty(caplog):
    terminal_records._remember("hai-cat-1", {"key": "cat", "cwd": "/tmp"})
    record = terminal_records.STATE_DIR / "sessions-box-a.json"
    record.write_text('{"hai-cat-1": {"key": "ca')
    with caplog.at_level("ERROR"):
        assert terminal._records() == {}
    assert "is corrupt" in caplog.text
    kept = terminal_records.STATE_DIR / "sessions-box-a.json.corrupt"
    assert kept.read_text() == '{"hai-cat-1": {"key": "ca'
    terminal_records._remember("hai-cat-2", {"key": "cat", "cwd": "/tmp"})
    assert kept.exists(), "the next write replaced the evidence"


def test_an_unreadable_record_file_is_never_written_over(caplog):
    terminal_records._remember("hai-cat-1", {"key": "cat", "cwd": "/tmp"})
    record = terminal_records.STATE_DIR / "sessions-box-a.json"
    before = record.read_text()
    record.chmod(0)
    try:
        if os.access(record, os.R_OK):
            pytest.skip("running as a user that reads anything")
        with caplog.at_level("ERROR"):
            assert terminal._records() == {}
            terminal_records._remember("hai-cat-2", {"key": "cat", "cwd": "/tmp"})
            terminal._forget("hai-cat-1")
        assert "cannot read" in caplog.text
    finally:
        record.chmod(0o600)
    assert record.read_text() == before, "a failed read let the next write erase the records"


def test_the_old_shared_record_is_read_once_and_never_deleted(monkeypatch):
    terminal_records.STATE_DIR.mkdir(parents=True)
    legacy = terminal_records.STATE_DIR / terminal.SESSIONS_FILE
    legacy.write_text(json.dumps({"hai-cat-1": {"key": "cat", "cwd": "/tmp"},
                                  "hai-cat-2": {"key": "cat", "cwd": "/tmp"}}))
    # This box, with one of them still live: only that one is migrated.
    monkeypatch.setattr(terminal_tmux, "_list_sessions", lambda: {"hai-cat-1": "/tmp"})
    assert list(terminal._records()) == ["hai-cat-1"]
    # Then a reboot before any tab opened or closed: the migrated tab is still there.
    monkeypatch.setattr(terminal_tmux, "_list_sessions", lambda: {})
    assert list(terminal._records()) == ["hai-cat-1"], "the reboot dropped the migrated tab"
    terminal._forget("hai-cat-1")
    assert terminal._records() == {}, "the migration came back after the host file existed"
    assert legacy.exists()


def test_the_other_box_never_migrates_a_tab_that_only_shares_a_name(monkeypatch):
    terminal_records.STATE_DIR.mkdir(parents=True)
    (terminal_records.STATE_DIR / terminal.SESSIONS_FILE).write_text(
        json.dumps({"hai-cat-1": {"key": "cat", "cwd": "/tmp"}}))
    # The other box, rebooted onto an empty server: none of these tabs are its own.
    monkeypatch.setattr(terminal_tmux, "_list_sessions", lambda: {})
    assert terminal._records() == {}
    # A fresh tab of its own later takes the same name; the old record stays out.
    monkeypatch.setattr(terminal_tmux, "_list_sessions", lambda: {"hai-cat-1": "/tmp"})
    assert terminal._records() == {}


def test_an_emoji_in_a_custom_terminal_title_still_loads(tmp_path):
    path = tmp_path / "terminals.toml"
    path.write_text(TABLE)
    table = terminal.add_custom_terminal("lazy", "git 🚀", ["/usr/bin/lazygit"], default_path=path)
    assert table["lazy"]["title"] == "git 🚀"
    assert terminal.load_table(path)["lazy"]["title"] == "git 🚀", "the next connect read it back"


def test_a_table_that_would_not_parse_is_refused_and_the_file_stays(tmp_path, monkeypatch):
    path = tmp_path / "terminals.toml"
    path.write_text(TABLE)
    terminal.add_custom_terminal("keep", "keep", ["/usr/bin/true"], default_path=path)
    user = terminal._user_table_path(path)
    before = user.read_text()
    monkeypatch.setattr(terminal_table, "_render_user_table", lambda terms: "[broken\n")
    with pytest.raises(terminal.TerminalError, match="refusing"):
        terminal.add_custom_terminal("more", "more", ["/usr/bin/true"], default_path=path)
    assert user.read_text() == before


@pytest.mark.parametrize("pattern", ["SESSION_RE", "CUSTOM_KEY_RE"])
def test_a_name_with_a_trailing_newline_is_not_a_name(pattern):
    good = {"SESSION_RE": "hai-cat-1", "CUSTOM_KEY_RE": "lazy"}[pattern]
    regex = getattr(terminal, pattern)
    assert regex.match(good) and regex.match(good + "\n") is None


def test_a_gone_session_never_answers_for_one_whose_name_it_prefixes(tmp_path):
    """tmux prefix-matches `-t hai-claude-1` onto the live `hai-claude-10`."""
    name, typed = _held_pane(tmp_path, HELD_SCREEN)
    live = "hai-claude-10"
    terminal_tmux._tmux("rename-session", "-t", name, live)
    assert terminal.answer_held_message("hai-claude-1", "approve") is False
    time.sleep(0.3)
    assert not typed.exists() or typed.read_text() == "", "the keys landed in the wrong pane"
    assert terminal.answer_held_message(live, "approve") is True
    assert _wait_for(typed) == "\x1b[B\n"


def test_a_tmux_that_hangs_answers_a_timeout_instead_of_raising(tmp_path, monkeypatch):
    """A raise here left `_sessions_frame` and ended `_watch_sessions` silently."""
    fake = tmp_path / "bin" / "tmux"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nexec sleep 5\n")
    fake.chmod(0o755)
    # Undone inside the test: the socket fixture's teardown calls the real tmux.
    with monkeypatch.context() as patched:
        patched.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
        started = time.monotonic()
        result = terminal_tmux._tmux("list-sessions", timeout=0.3)
    assert result.returncode == 124
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("bad", [[None, 1], [float("inf"), 1], ["x", "y"], [float("nan"), 3]])
async def test_a_malformed_resize_leaves_the_socket_serving(table, bad):
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    await conn.wait_for("started")
    conn.push({"resize": bad})
    conn.push({"input": "still-here\n"})
    await conn.wait_for_text("still-here")
    assert not served.done(), "serve died on the resize"
    conn.hang_up()
    await served


async def test_an_attach_with_a_null_size_still_attaches(table):
    conn = FakeConnection({"launch": "cat", "cols": None, "rows": float("inf")})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    await conn.wait_for("started")
    conn.push({"input": "sized\n"})
    await conn.wait_for_text("sized")
    conn.hang_up()
    await served


def test_a_failed_attach_closes_the_pty_it_opened(monkeypatch):
    before = len(os.listdir("/proc/self/fd"))
    with monkeypatch.context() as patched:
        patched.setenv("PATH", "/nonexistent")
        patched.setattr(subprocess, "Popen", lambda *a, **k: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            terminal.Attachment("hai-cat-1", 80, 24)
    assert len(os.listdir("/proc/self/fd")) == before


def test_a_subagent_file_removed_mid_scan_does_not_hide_the_others(tmp_path, monkeypatch):
    listing = Path.iterdir
    # Name order, so the vanished one is met first whatever the filesystem does.
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(sorted(listing(self))))
    pane = tmp_path / "%1"
    pane.mkdir()
    (pane / "a").symlink_to(pane / "missing")
    (pane / "b").write_text("")
    assert terminal.has_subagents("%1", now=time.time(), root=tmp_path) is True


def test_a_shell_is_gated_whatever_its_name_in_the_set():
    """`ksh` is a shell the gate names; `bwrap` is not one (the runs_shell set differs)."""
    assert terminal_table.reads_commands_interactively(["ksh"])
    assert not terminal_table.reads_commands_interactively(["bwrap", "--", "/bin/true"])
