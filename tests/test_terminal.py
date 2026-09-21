"""What the terminal must keep true: it starts a named launcher and nothing else.

The socket is reachable by anything holding the shared token, so the launcher
table is the whole boundary. These tests drive `terminal.serve` over a fake
connection — no port, no browser — and the one that matters is the refusal.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import types
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from hai_surface import terminal  # noqa: E402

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
    monkeypatch.setattr(terminal, "STATE_DIR", tmp_path / "state")


@pytest.fixture(autouse=True)
def _tmux_test_socket(monkeypatch):
    """Every test's tmux traffic goes to a socket of its own, never `-L hai`,
    so a bug here can never reach, or need to clean up, a real session. tmux
    keeps no state between sessions with different `-L` names, so a random
    one per test is also test isolation for free."""
    name = f"hai-test-{uuid.uuid4().hex[:10]}"
    monkeypatch.setattr(terminal, "TMUX_SOCKET", name)
    yield
    subprocess.run(["tmux", "-L", name, "kill-server"], capture_output=True, timeout=5)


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
    assert name in terminal._list_sessions(), "the session died with its program"
    assert "hello-from-the-pty" in terminal._tmux("capture-pane", "-p", "-t", name).stdout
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
    terminal._create_session(name, table["cat"], "token", "/tmp", 80, 24, key="cat")
    terminal._remember(name, {"key": "cat", "cwd": "/tmp", "session_id": "launched-with"})
    terminal._tmux(
        "set-option", "-p", "-t", name, terminal.SESSION_ID_OPTION, "what-it-is-really-in",
    )

    terminal._sessions_frame(table)

    assert terminal._records()[name]["session_id"] == "what-it-is-really-in"


def test_a_pane_that_reports_nothing_leaves_the_record_alone(table):
    """Only Claude Code's hook writes that option; a launcher without one — omp,
    a shell, a doctor run — must not have its record blanked by the poll."""
    name = "hai-cat-1"
    terminal._create_session(name, table["cat"], "token", "/tmp", 80, 24, key="cat")
    terminal._remember(name, {"key": "cat", "cwd": "/tmp", "session_id": "keep-me"})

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
    terminal._create_session("hai-cat-1", table["cat"], "token", "/tmp", 80, 24, key="cat")
    pid = terminal._tmux("display-message", "-p", "#{pid}").stdout.strip()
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

    pane_pid = terminal._tmux("list-panes", "-t", name, "-F", "#{pane_pid}").stdout.strip()
    assert pane_pid, "the session never started a pane"
    os.kill(int(pane_pid), 0)  # alive, blocked reading its pty

    conn.hang_up()
    await served

    assert name in terminal._list_sessions(), "the session was killed with the socket"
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
        size = terminal._tmux("list-windows", "-t", name, "-F", "#{window_width}x#{window_height}").stdout.strip()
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
    terminal._tmux("select-pane", "-t", name, "-T", "✳ Fix the tab row")
    terminal._tmux("set-option", "-p", "-t", name, terminal.STATE_OPTION, "waiting")
    async with asyncio.timeout(5):
        while not any(s["state"] == "waiting" for f in conn.of_type("sessions") for s in f["sessions"]):
            await asyncio.sleep(0.05)
    [session] = conn.of_type("sessions")[-1]["sessions"]
    assert session["task"] == "✳ Fix the tab row"

    # A value no hook writes is not a state the page is handed.
    terminal._tmux("set-option", "-p", "-t", name, terminal.STATE_OPTION, "<b>pwned</b>")
    [session] = terminal._sessions_frame(table)["sessions"]
    assert session["state"] == ""

    conn.hang_up()
    await served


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

    live = terminal._list_sessions()
    assert name_b in live, "the session that was not stopped disappeared too"
    assert name_a not in live, "the stop did not actually end the session"

    after = await bystander.wait_for("sessions", nth=2)
    names = {s["name"] for s in after["sessions"]}
    assert names, "the sessions frame came back with nothing to check"
    assert name_a not in names
    assert name_b in names

    bystander.hang_up()
    await served_bystander
    terminal._tmux("kill-session", "-t", name_b)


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


async def test_the_cap_refuses_a_ninth_live_session(table):
    """Eight sessions, detached but live, then a ninth launch is refused —
    the cap counts what tmux actually has, not what any one socket holds."""
    for _ in range(terminal.MAX_SESSIONS):
        conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
        served = asyncio.ensure_future(terminal.serve(conn, "token", table))
        await conn.wait_for("started")
        conn.hang_up()
        await served

    live = terminal._list_sessions()
    assert len(live) == terminal.MAX_SESSIONS, live

    ninth = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    ninth.hang_up()
    await terminal.serve(ninth, "token", table)
    assert ninth.of_type("started") == [], "a launch past the cap was not refused"
    refusal = ninth.of_type("error")
    assert refusal, "the ninth launch produced no error at all"
    assert "cap" in refusal[0]["error"]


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


async def test_the_tmux_config_leaves_no_key_that_could_start_a_second_thing(table):
    """The allowlist is only worth what tmux's own keys leave of it: a bound
    prefix opens a new window running a shell, and nothing on the socket would
    ever see it. The shipped config is what closes that, so assert on a server
    started exactly the way `terminal.py` starts one."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]

    assert terminal._tmux("list-keys").stdout.strip() == "", "a key is still bound"
    for option in ("prefix", "prefix2"):
        value = terminal._tmux("show-options", "-g", option).stdout.strip()
        assert value.endswith("None"), f"{option} is set: {value!r}"

    # The session really is up, so the emptiness above is a live server's
    # answer and not a config that failed to load and took the keys with it.
    assert name in terminal._list_sessions()

    # A one-shot launcher (status, doctor, smoke) is only readable because the
    # pane outlives it: without remain-on-exit the session dies with the
    # program and the tab closes on the last line it printed.
    assert terminal._tmux(
        "show-options", "-wg", "remain-on-exit"
    ).stdout.strip() == "remain-on-exit on"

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

    tmux reports that stamp in whole seconds, so the window here is a second
    wider than the wait: a tighter one fails on the truncation alone.
    """
    terminal._tmux(
        "new-session", "-d", "-s", "hai-omp-1",
        "sh", "-c", "while true; do echo tick; sleep 0.1; done",
    )
    terminal._tmux("new-session", "-d", "-s", "hai-omp-2", "sleep", "30")
    time.sleep(2.5)

    active = terminal.active_sessions(within_s=1.0)

    assert "hai-omp-1" in active, "a window writing output is the busy signal"
    assert "hai-omp-2" not in active, "a quiet session must not pin the orb to working"


def test_active_sessions_reads_the_stamp_and_ignores_what_is_not_ours(monkeypatch):
    """The parse, with no timing in it: only our own session names count, a
    stamp tmux could not print is skipped rather than raising, and the cutoff
    is exclusive of anything older than the window."""
    listing = "hai-omp-1\t1000\nhai-omp-2\t900\nsomeone-elses\t1000\nhai-omp-3\tnot-a-number\n"
    monkeypatch.setattr(
        terminal, "_tmux",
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
        patched.setattr(terminal.subprocess, "run", no_tmux)
        assert terminal._tmux("list-windows").returncode == 127
        assert terminal.active_sessions() == []
        assert terminal._list_sessions() == {}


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

    subprocess.run(["tmux", "-L", terminal.TMUX_SOCKET, "kill-server"], capture_output=True)
    assert terminal._list_sessions() == {}, "the reboot this stands in for did not happen"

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

    subprocess.run(["tmux", "-L", terminal.TMUX_SOCKET, "kill-server"], capture_output=True)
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

    terminal._remember("hai-cat-7", {"key": "cat", "cwd": "/tmp"})
    assert terminal.restore_sessions(table, "token") == []
    assert "hai-cat-7" not in terminal._list_sessions()


def test_a_resumed_launcher_is_handed_the_conversation_it_had(tmp_path, monkeypatch):
    """Claude Code is given an id we mint, so resuming is that same id; omp has
    no such flag, so it gets a session directory of its own and resumes the
    newest file in it. Everything else in the table resumes with nothing."""
    monkeypatch.setattr(terminal, "STATE_DIR", tmp_path)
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
    monkeypatch.setattr(
        terminal, "_tmux",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=listing, stderr=""),
    )
    # 4 has no hooks at all — output is all there is to go on, and it counts.
    assert terminal.active_sessions(within_s=50, now=1000.0) == ["hai-omp-1", "hai-omp-4"]
