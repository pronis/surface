"""What the terminal socket must keep true: it starts a named launcher and
nothing else, pastes and browsing stay inside their roots.

The socket is reachable by anything holding the shared token, so the launcher
table is the whole boundary. These tests drive `terminal.serve` over a fake
connection, no port and no browser, and the one that matters is the refusal."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import signal
import subprocess
import time
import types

import pytest

from surface.terminals import records as terminal_records
from surface.terminals import serve as terminal_serve
from surface.terminals import table as terminal_table
from surface.terminals import tmux as terminal_tmux
from tests.support.terminal_kit import (
    PWD_TABLE,
    TABLE,
    FakeConnection,
    _assert_nothing_written,
    _paste_dir,
    _png_b64,
    _until,
)

pytestmark = pytest.mark.usefixtures("_terminal_state", "_tmux_test_socket")


@pytest.fixture
def browsable(tmp_path, monkeypatch):
    """A home of our own: three directories, one of them nested."""
    monkeypatch.setattr(terminal_serve, "BROWSE_ROOT", tmp_path)
    # The row's usage counts read agent logs: never the owner's real ones here.
    monkeypatch.setenv("PRONIS_CLAUDE_PROJECTS", str(tmp_path / ".claude-projects"))
    monkeypatch.setenv("PRONIS_OMP_SESSIONS", str(tmp_path / ".omp-sessions"))
    monkeypatch.setattr(terminal_serve, "_usage", (float("-inf"), []))
    for name in ("Documents/GitHub", "Music", ".hidden"):
        (tmp_path / name).mkdir(parents=True)
    path = tmp_path / "terminals.toml"
    path.write_text(PWD_TABLE)
    return terminal_table.load_table(path)


async def test_a_launcher_that_is_not_in_the_table_never_runs(table):
    """The security property: a key, not a command line, and only a known key."""
    conn = FakeConnection(
        {"launch": "/bin/sh"},
        {"launch": "echo; rm -rf /"},
        {"launch": ["/bin/sh"]},
        {"launch": "bash"},
    )
    conn.hang_up()
    await terminal_serve.serve(conn, "token", table)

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
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    await conn.wait_for_text("hello-from-the-pty")
    started = conn.of_type("started")[0]
    name = started["session"]
    async with asyncio.timeout(5):
        while not [
            s for s in terminal_serve._sessions_frame(table)["sessions"]
            if s["name"] == name and s["state"] == "done"
        ]:
            await asyncio.sleep(0.05)
    assert name in terminal_tmux._list_sessions(), "the session died with its program"
    assert "hello-from-the-pty" in terminal_tmux._tmux("capture-pane", "-p", "-t", name).stdout
    assert started["title"] == "echo"
    assert started["session"].startswith("echo-")
    conn.hang_up()
    await served


async def done_frame(table, *, failed: bool) -> dict:
    """The row's entry for the `echo` launcher once its program has ended with that mark.
    tmux marks the pane dead before it has the exit status, so the first "done" may not have it."""
    conn = FakeConnection({"launch": "echo", "cols": 100, "rows": 30})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    await conn.wait_for_text("hello-from-the-pty")
    name = conn.of_type("started")[0]["session"]
    async with asyncio.timeout(5):
        while not (done := [s for s in terminal_serve._sessions_frame(table)["sessions"]
                            if s["name"] == name and s["state"] == "done" and s["failed"] is failed]):
            await asyncio.sleep(0.05)
    conn.hang_up()
    await served
    return done[0]


async def test_a_launcher_that_exits_non_zero_is_done_and_failed(table):
    """A launcher that gave up (openjarvis-open's "engine did not answer", 2026-12-11)
    showed the same green dot as one that succeeded: the row read only that the pane
    was dead, never its exit status."""
    assert (await done_frame(table, failed=True))["failed"] is True


@pytest.mark.parametrize(("code", "failed"), [(0, False), (3, True)])
def test_a_setup_tab_goes_from_working_through_waiting_to_done(tmp_path, code, failed):
    """The setup tab had no dot at all, so a run in progress looked like one that had ended."""
    table = {"install": {"title": "install.sh", "argv": ["install.sh"]}}
    go = tmp_path / "go"

    def row() -> dict:
        return terminal_serve._sessions_frame(table)["sessions"][0]

    terminal_tmux._tmux("new-session", "-d", "-s", "install-1",
                        f"until [ -e {go} ]; do sleep 0.05; done; exit {code}")
    # The frame a launched tab runs under (terminal.tmux.conf), so it outlives its program.
    terminal_tmux._tmux("set-option", "-w", "-t", "install-1", "remain-on-exit", "on")
    assert row()["state"] == "working"
    terminal_tmux._tmux("set-option", "-p", "-t", "install-1", terminal_tmux.STATE_OPTION, "waiting")
    assert row()["state"] == "waiting"
    terminal_tmux._tmux("set-option", "-p", "-t", "install-1", terminal_tmux.STATE_OPTION, "working")
    assert row()["state"] == "working"
    go.touch()
    deadline = time.monotonic() + 5
    while (done := row())["state"] != "done" or done["failed"] is not failed:
        assert time.monotonic() < deadline, done
        time.sleep(0.05)
    assert [s for _, s, _ in terminal_tmux._listed_sessions()] == ["done"]


async def test_a_launcher_killed_by_a_signal_is_done_and_failed(tmp_path):
    """A crash or the out-of-memory killer leaves a signal and no exit status."""
    path = tmp_path / "terminals.toml"
    path.write_text(TABLE.replace("exit 3", "kill -9 $$"))
    assert (await done_frame(terminal_table.load_table(path), failed=True))["failed"] is True


@pytest.mark.parametrize(("dead", "status", "killed_by", "nudged"), [
    ("1", "", "", True), ("1", "0", "", False), ("1", "3", "", False), ("1", "", "9", False), ("", "", "", False),
])
def test_tmux_is_told_to_collect_a_dead_program_it_has_no_status_for(
        monkeypatch, table, dead, status, killed_by, nudged):
    """tmux before 3.6 can miss the signal that its program ended, and then never learns how."""
    line = "\t".join(["1", "echo-1", "/tmp", "", "", "", dead, status, killed_by, "4321", "", "987", "/dev/pts/9", "", "a title"])
    monkeypatch.setattr(terminal_tmux, "_tmux", lambda *a: subprocess.CompletedProcess(a, 0, line + "\n", ""))
    sent = []
    monkeypatch.setattr(terminal_serve.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    (session,) = terminal_serve._sessions_frame(table)["sessions"]
    assert session["task"] == "a title"
    assert sent == ([(987, signal.SIGCHLD)] if nudged else [])


async def test_a_launcher_that_exits_zero_is_done_and_not_failed(tmp_path):
    path = tmp_path / "terminals.toml"
    path.write_text(TABLE.replace("exit 3", "exit 0"))
    assert (await done_frame(terminal_table.load_table(path), failed=False))["failed"] is False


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
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    await conn.wait_for_text("hello-from-the-pty")
    assert conn.of_type("error") == []
    conn.hang_up()
    await served


async def test_typing_reaches_the_child_and_the_table_sets_its_environment(table):
    """`cat` echoes what is typed at it, so a round trip proves the pty both ways."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "the-shared-token", table))
    await conn.wait_for("started")
    conn.push({"input": "ping\n"})
    await conn.wait_for_text("ping")

    # The token reaches the child by name, from the table, never written in it.
    env = terminal_tmux._child_env(table["cat"], "the-shared-token")
    assert env["SECRET_FOR_THE_CHILD"] == "the-shared-token"
    assert env["PRONIS_MARKER"] == "set-by-the-table"
    assert "the-shared-token" not in TABLE

    # systemd hands the service a system-only PATH, and `~/.bun/bin/omp` is a
    # bun script: without its interpreter's directory it dies at the shebang.
    assert env["PATH"].split(os.pathsep)[:len(terminal_tmux.USER_BIN)] == [str(d) for d in terminal_tmux.USER_BIN]
    assert os.environ["PATH"].split(os.pathsep)[0] in env["PATH"].split(os.pathsep)

    conn.hang_up()
    await served


def test_a_gated_terminal_child_gets_the_token_under_the_name_its_launcher_asks_for():
    spec = {"env": {}, "token_env": "PRONIS_TOKEN", "argv": ["omp"]}
    env = terminal_tmux._child_env(spec, "tok")
    assert env["PRONIS_TOKEN"] == "tok" and "HAI_TOKEN" not in env
    shipped = terminal_table.load_table(terminal_table.DEFAULT_TABLE)
    gated = [s for s in shipped.values() if s["token_env"]]
    assert gated, "terminals.toml has no gated launcher"
    for s in gated:
        assert s["token_env"] == "PRONIS_TOKEN"


async def test_a_pasted_image_lands_on_disk_and_is_typed_as_a_path(table):
    """The happy path: bytes in, a file under STATE_DIR/pastes/<session>, its
    path typed into the pane the same way a keystroke is — `cat` echoes it."""
    payload = _png_b64()
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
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
    await terminal_serve.serve(conn, "token", table)
    assert conn.of_type("error"), "an unattached paste must be refused, not silently dropped"
    assert not (terminal_records.state_dir() / terminal_records.PASTE_DIR).exists()


async def test_an_oversized_paste_is_refused_and_writes_nothing(table):
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    started = await conn.wait_for("started")
    too_big = base64.b64encode(b"x" * (terminal_serve.MAX_PASTE_BYTES + 1)).decode()
    conn.push({"paste_image": {"type": "image/png", "data": too_big}})
    await conn.wait_for("error")
    _assert_nothing_written(started["session"])
    conn.hang_up()
    await served


async def test_a_paste_of_an_unsupported_media_type_is_refused(table):
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    started = await conn.wait_for("started")
    conn.push({"paste_image": {"type": "image/bmp", "data": _png_b64()}})
    await conn.wait_for("error")
    _assert_nothing_written(started["session"])
    conn.hang_up()
    await served


async def test_a_malformed_base64_paste_is_refused(table):
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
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


async def test_the_directory_row_announces_itself_and_walks_one_hop(browsable, tmp_path):
    """The row is the gateway's answer, not the page's guess: one hop at a time."""
    conn = FakeConnection()
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", browsable))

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

    row = terminal_serve._listing(tmp_path)
    assert row["dirs"] == ["Documents", "Music"]
    # `Musicals` shares a prefix with `Music` but is not under it; the root itself is no hop.
    assert row["used"] == {"Documents": 2, "Music": 1}
    assert terminal_serve._listing(tmp_path / "Music")["used"] == {}


def test_a_renamed_folder_is_one_hop_and_keeps_the_sessions_that_ran_under_its_old_name(browsable, tmp_path):
    """The folder rename (the composition's D.180) leaves each old name as a link beside its folder: the
    row shows the folder once, and the sessions logged at the old path count for it. A link
    to a folder elsewhere stays a hop of its own."""
    github = tmp_path / "Documents/GitHub"
    (github / "pronis/surface").mkdir(parents=True)
    (github / "pronis/hai-surface").symlink_to("surface")
    (github / "hai-os").symlink_to("pronis")
    (tmp_path / "Code").symlink_to(github / "pronis")
    logs = tmp_path / ".claude-projects" / "p"
    logs.mkdir(parents=True)
    for n, cwd in enumerate([github / "hai-os", github / "hai-os/hai-surface", github / "pronis"]):
        (logs / f"s{n}.jsonl").write_text(json.dumps({"cwd": str(cwd)}) + "\n")

    assert terminal_serve._listing(github) == {**terminal_serve._listing(github), "dirs": ["pronis"], "used": {"pronis": 3}}
    assert terminal_serve._listing(github / "pronis")["dirs"] == ["surface"]
    assert terminal_serve._listing(github / "pronis")["used"] == {"surface": 1}
    assert "Code" in terminal_serve._listing(tmp_path)["dirs"]


def test_the_composition_root_row_opens_with_favourite_places_then_the_most_used(
        browsable, tmp_path, monkeypatch):
    """Only the composition root pins folders from anywhere: the owner's places first,
    then where agents ran most, never a hop it already has, the root itself, a folder
    outside the home or one that is gone."""
    root = tmp_path / "Documents/GitHub/pronis"
    (root / "child").mkdir(parents=True)
    (tmp_path / "Documents/notes").mkdir()
    (tmp_path / ".local/state/pronis").mkdir(parents=True)
    monkeypatch.setattr(terminal_serve, "PRONIS_OS_ROOT", root)
    monkeypatch.setattr(terminal_serve, "PINNED_USED", 2)
    (tmp_path / "favorites.json").write_text(json.dumps(
        {"places": [str(tmp_path / "Documents/notes"), str(tmp_path / "gone"), "/etc"]}))
    logs = tmp_path / ".claude-projects" / "p"
    logs.mkdir(parents=True)
    # Background agents run most in a hidden state folder: never the owner's place to open.
    ran = [*[tmp_path / ".local/state/pronis"] * 4, root, root, root / "child", *[tmp_path / "Music"] * 3,
           tmp_path / "Documents/notes", tmp_path, tmp_path, tmp_path / "Documents"]
    for n, cwd in enumerate(ran):
        (logs / f"s{n}.jsonl").write_text(json.dumps({"cwd": str(cwd)}) + "\n")

    pins = terminal_serve._listing(root)["pins"]
    assert pins == [str(tmp_path / "Documents/notes"), str(tmp_path / "Music"), str(tmp_path)]
    # Anywhere else the row pins only the way back to the composition root, unless a hop has it.
    assert terminal_serve._listing(tmp_path)["pins"] == [str(root)]
    assert terminal_serve._listing(root / "child")["pins"] == [str(root)]
    assert terminal_serve._listing(tmp_path / "Documents/GitHub")["pins"] == []


@pytest.mark.parametrize("escape", ["/etc", "../..", "/", "~root", "Documents/nowhere"])
async def test_a_path_outside_the_root_lands_back_at_it(browsable, tmp_path, escape):
    """A path from the socket names a directory under $HOME or it names the root."""
    conn = FakeConnection({"cd": escape})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", browsable))
    assert (await conn.wait_for("cwd", nth=2))["cwd"] == str(tmp_path)
    conn.hang_up()
    await served


async def test_the_launcher_starts_in_the_directory_the_row_reached(browsable, tmp_path):
    """The point of the row: `pwd` in the child is where the page said to go."""
    conn = FakeConnection({"cd": str(tmp_path / "Documents" / "GitHub")})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", browsable))
    await conn.wait_for("cwd", nth=2)
    conn.push({"launch": "pwd", "cols": 80, "rows": 24})
    await conn.wait_for("started")
    await conn.wait_for_text(str(tmp_path / "Documents" / "GitHub"))
    conn.hang_up()
    await served


async def test_a_session_survives_its_socket_closing(table):
    """The rule this whole change reverses: closing the socket used to SIGHUP
    then SIGKILL the child. Now it only detaches — the tmux session, and the
    program running in it, are untouched."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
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
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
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


def test_sessions_are_listed_oldest_first_not_by_name(table):
    """The tab row reads in this order. A launch takes the lowest free number,
    so a new terminal can be named into a gap between two older ones; listed
    by name it then appeared in the middle of the row instead of at its end."""
    terminal_tmux._create_session("hai-cat-2", table["cat"], "token", "/tmp", 80, 24, key="cat")
    time.sleep(1.1)  # session_created counts whole seconds
    terminal_tmux._create_session("hai-cat-1", table["cat"], "token", "/tmp", 80, 24, key="cat")
    names = [s["name"] for s in terminal_serve._sessions_frame(table)["sessions"]]
    assert names == ["hai-cat-2", "hai-cat-1"]


async def test_attaching_to_a_live_session_replays_history_then_streams(table):
    """A second socket sees what happened before it connected, then keeps up
    with what happens after — the two `output` frames the contract promises."""
    first = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served_first = asyncio.ensure_future(terminal_serve.serve(first, "token", table))
    name = (await first.wait_for("started"))["session"]
    first.push({"input": "before-the-attach\n"})
    await first.wait_for_text("before-the-attach")
    first.hang_up()
    await served_first

    second = FakeConnection({"attach": name, "cols": 80, "rows": 24})
    served_second = asyncio.ensure_future(terminal_serve.serve(second, "token", table))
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
    served_a = asyncio.ensure_future(terminal_serve.serve(a, "token", table))
    name_a = (await a.wait_for("started"))["session"]
    a.hang_up()
    await served_a

    b = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served_b = asyncio.ensure_future(terminal_serve.serve(b, "token", table))
    name_b = (await b.wait_for("started"))["session"]
    b.hang_up()
    await served_b

    bystander = FakeConnection()  # open, idle, attached to nothing
    served_bystander = asyncio.ensure_future(terminal_serve.serve(bystander, "token", table))
    await bystander.wait_for("sessions")  # the one sent on connect

    stopper = FakeConnection({"stop": name_a})
    served_stopper = asyncio.ensure_future(terminal_serve.serve(stopper, "token", table))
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
        await terminal_serve.serve(conn, "token", table)
        assert conn.of_type("error"), f"{msg} was not refused"
        assert conn.of_type("attached") == []
        assert conn.of_type("stopped") == []


async def test_a_live_looking_name_tmux_does_not_list_is_refused(table):
    """The pattern alone is not enough: the name must also currently be a
    session tmux actually has, or it is refused just the same."""
    for msg in ({"attach": "hai-cat-999"}, {"stop": "hai-cat-999"}):
        conn = FakeConnection(msg)
        conn.hang_up()
        await terminal_serve.serve(conn, "token", table)
        assert conn.of_type("error"), f"{msg} was not refused"


async def test_add_custom_over_the_socket_runs_the_exact_command_frozen(
    table, tmp_path, monkeypatch
):
    """The one path the cockpit's "+" actually uses: a command line typed
    once, parsed the way a shell would, then launched by key — never by
    sending the command line itself at launch time."""
    path = tmp_path / "terminals.toml"
    monkeypatch.setenv("PRONIS_SURFACE_TERMINALS", str(path))

    conn = FakeConnection(
        {"add_custom": {
            "key": "greeter", "title": "greeter",
            # A sleep after, like the shipped "echo" launcher above: the pane
            # would otherwise exit and the session vanish before the attach
            # below has a chance to read it.
            "command": "/bin/sh -c 'echo hi there; sleep 0.3'",
        }},
    )
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    frame = await conn.wait_for("launchers", nth=2)
    assert {"key": "greeter", "title": "greeter", "custom": True, "prefill": False,
            "installed": True, "install": None} in frame["launchers"]

    conn.push({"launch": "greeter", "cols": 80, "rows": 24})
    await conn.wait_for_text("hi there")
    conn.hang_up()
    await served

    # Frozen on disk, so a fresh connection sees it too.
    assert "greeter" in terminal_table.load_table(path)

    second = FakeConnection({"add_custom": {"key": "greeter", "command": "echo again"}})
    served2 = asyncio.ensure_future(terminal_serve.serve(second, "token", None))
    err = await second.wait_for("error")
    assert "already a terminal" in err["error"]
    second.hang_up()
    await served2


async def test_remove_custom_over_the_socket_drops_only_that_entry(table, tmp_path, monkeypatch):
    path = tmp_path / "terminals.toml"
    monkeypatch.setenv("PRONIS_SURFACE_TERMINALS", str(path))
    terminal_table.add_custom_terminal("scratch", "scratch", ["/bin/true"], default_path=path)

    conn = FakeConnection({"remove_custom": "scratch"})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", None))
    frame = await conn.wait_for("launchers", nth=2)
    assert "scratch" not in {launcher["key"] for launcher in frame["launchers"]}
    conn.hang_up()
    await served

    other = FakeConnection({"remove_custom": "echo"})
    served2 = asyncio.ensure_future(terminal_serve.serve(other, "token", table))
    err = await other.wait_for("error")
    assert "not a custom terminal" in err["error"]
    other.hang_up()
    await served2


async def test_the_gateway_routes_terminal_and_logs_the_launch(tmp_path, monkeypatch):
    """End to end over a real socket: one port, one token, the path decides."""
    from websockets.asyncio.client import connect

    from surface.config import Config
    from surface.gateway import Gateway
    from surface.sessionlog import SessionLog

    path = tmp_path / "terminals.toml"
    path.write_text(TABLE)
    monkeypatch.setenv("PRONIS_SURFACE_TERMINALS", str(path))

    log = SessionLog(str(tmp_path / "sessions.db"))
    gateway = Gateway(
        Config(tokens={"cockpit": "shared-local-token"}, host="127.0.0.1", port=0), log=log
    )
    async with gateway.serve() as server:
        url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        headers = {"x-pronis-token": "shared-local-token"}
        async with connect(url + "/terminal", additional_headers=headers) as ws:
            # The table's own order, which is the order its buttons appear in.
            assert [c["key"] for c in json.loads(await ws.recv())["launchers"]] == ["echo", "cat"]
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


async def test_the_pump_keeps_a_character_split_across_two_reads_whole():
    """A pty read ends wherever its buffer did, often inside Claude Code's ●;
    each half decoded alone came out as U+FFFD and shifted the row a cell."""
    read_fd, write_fd = os.pipe()
    conn = FakeConnection()
    pump = asyncio.ensure_future(
        terminal_serve._pump(conn, types.SimpleNamespace(master=read_fd), "hai-cat-1", {})
    )
    dot = "●".encode()
    os.write(write_fd, b"a" + dot[:2])
    await asyncio.sleep(0.1)  # read on its own, so the split is real
    os.write(write_fd, dot[2:] + b"b")
    os.close(write_fd)
    await pump
    os.close(read_fd)
    assert "".join(f["output"] for f in conn.of_type("output")) == "a●b"


@pytest.mark.parametrize("bad", [[None, 1], [float("inf"), 1], ["x", "y"], [float("nan"), 3]])
async def test_a_malformed_resize_leaves_the_socket_serving(table, bad):
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    await conn.wait_for("started")
    conn.push({"resize": bad})
    conn.push({"input": "still-here\n"})
    await conn.wait_for_text("still-here")
    assert not served.done(), "serve died on the resize"
    conn.hang_up()
    await served


async def test_an_attach_with_a_null_size_still_attaches(table):
    conn = FakeConnection({"launch": "cat", "cols": None, "rows": float("inf")})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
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
            terminal_serve.Attachment("hai-cat-1", 80, 24)
    assert len(os.listdir("/proc/self/fd")) == before


async def _launch_with(tmp_path, key, **extra):
    """A `launch` of `key` carrying `extra`, against a table whose `claude` is a stand-in
    that shows its empty input box at once and echoes what is pasted."""
    from tests.test_terminal_tmux import _fake_claude

    table = _fake_claude(tmp_path)
    conn = FakeConnection({"launch": key, "cols": 80, "rows": 24, **extra})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    return conn, served


async def test_a_claude_launch_with_a_prefill_types_it_unsent(tmp_path):
    conn, served = await _launch_with(tmp_path, "claude", prefill="the notice\nits body")
    await conn.wait_for("started")
    screen = lambda: terminal_tmux._tmux("capture-pane", "-p", "-t", "=claude-1:").stdout  # noqa: E731
    await _until(lambda: "its body^[[201~" in screen())
    assert "^[[200~the notice its body^[[201~" in screen() and "^M" not in screen()
    conn.hang_up()
    await served


@pytest.mark.parametrize("prefill", [["a list"], 7, {"a": 1}])
async def test_a_prefill_that_is_not_a_string_types_nothing(tmp_path, prefill):
    conn, served = await _launch_with(tmp_path, "claude", prefill=prefill)
    await conn.wait_for("started")
    await asyncio.sleep(1.5)
    assert "200~" not in terminal_tmux._tmux("capture-pane", "-p", "-t", "=claude-1:").stdout
    conn.hang_up()
    await served


async def test_a_prefill_is_refused_for_a_launcher_that_is_not_claude(tmp_path, monkeypatch):
    sent = []

    async def spy(name, text, **_):
        sent.append(name)
        return True

    monkeypatch.setattr(terminal_tmux, "prefill_claude", spy)
    path = tmp_path / "t.toml"
    path.write_text('[terminals.cat]\nargv = ["/bin/cat"]\ncwd = "/tmp"\n')
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24, "prefill": "rm -rf ~"})
    served = asyncio.ensure_future(terminal_serve.serve(
        conn, "token", terminal_table.load_table(path)))
    await conn.wait_for("started")
    await asyncio.sleep(0.3)
    assert sent == []
    conn.hang_up()
    await served


def _omp_table(tmp_path, *, hook: bool):
    """`omp-cloud` and `omp` stand-ins that print the PRONIS_PREFILL their pane got; `hook`
    says whether the argv names the state hook, the only thing that reads it."""
    argv = '"/bin/sh", "-c", \'echo "ask=[$PRONIS_PREFILL]"; sleep 30\', "x"'
    if hook:
        argv += ', "--hook=/somewhere/omp_state_hook.js"'
    path = tmp_path / "omp.toml"
    path.write_text(f'[terminals.omp-cloud]\nargv = [{argv}]\ncwd = "/tmp"\n'
                    f'[terminals.omp]\nargv = [{argv}]\ncwd = "/tmp"\n')
    return terminal_table.load_table(path)


async def _omp_launch(tmp_path, key, *, hook=True, **extra):
    conn = FakeConnection({"launch": key, "cols": 120, "rows": 24, **extra})
    served = asyncio.ensure_future(terminal_serve.serve(
        conn, "token", _omp_table(tmp_path, hook=hook)))
    await conn.wait_for("started")
    name = conn.of_type("started")[0]["session"]
    await _until(lambda: "ask=[" in terminal_tmux._tmux("capture-pane", "-p", "-t", f"={name}:").stdout)
    shown = terminal_tmux._tmux("capture-pane", "-p", "-t", f"={name}:").stdout
    conn.hang_up()
    await served
    return shown


@pytest.mark.parametrize("key", ["omp-cloud", "omp"])
async def test_an_omp_launch_with_a_prefill_hands_the_cleaned_text_to_its_pane(tmp_path, key):
    shown = await _omp_launch(tmp_path, key, prefill="the notice\n\x1b[201~ its body  " + "x" * 900)
    want = terminal_tmux.clean_prefill("the notice\n\x1b[201~ its body  " + "x" * 900)
    assert want.startswith("the notice [201~ its body x") and len(want) == terminal_tmux.PREFILL_MAX
    assert f"ask=[{want}]" in "".join(shown.split("\n")), shown


async def test_an_omp_launch_without_a_usable_prefill_or_a_hook_gets_no_text(tmp_path):
    for hook, extra in [(True, {}), (False, {"prefill": "text"}), (True, {"prefill": ["a list"]})]:
        # none at all, a launcher whose argv has no state hook, and a non-string
        assert "ask=[]" in await _omp_launch(tmp_path, "omp-cloud", hook=hook, **extra), extra


async def test_the_launchers_frame_says_which_launchers_take_a_prefill(tmp_path):
    claude = _omp_table(tmp_path, hook=True)
    claude["claude"] = {**claude["omp"], "argv": ["/bin/cat"]}
    claude["cat"] = {**claude["omp"], "argv": ["/bin/cat"]}
    frame = terminal_serve._launchers_frame(claude, tmp_path / "t.toml")["launchers"]
    assert {f["key"]: f["prefill"] for f in frame} == {
        "omp-cloud": True, "omp": True, "claude": True, "cat": False}
    bare = terminal_serve._launchers_frame(_omp_table(tmp_path, hook=False), tmp_path / "t.toml")
    assert [f["prefill"] for f in bare["launchers"]] == [False, False], "an omp without the hook"


async def test_the_launchers_frame_greys_a_missing_program_and_names_its_companion(tmp_path):
    table = _omp_table(tmp_path, hook=True)
    table["claude"] = {**table["omp"], "argv": [str(tmp_path / "nowhere" / "claude")]}
    table["omp"] = {**table["omp"], "argv": ["no-such-program-anywhere"]}
    table["cat"] = {**table["omp"], "argv": ["/bin/cat"]}
    frame = terminal_serve._launchers_frame(table, tmp_path / "t.toml")["launchers"]
    assert {f["key"]: (f["installed"], f["install"]) for f in frame} == {
        "omp-cloud": (True, None), "omp": (False, None), "claude": (False, "claude"),
        "cat": (True, None)}


async def test_the_pronis_cd_names_the_composition_root_whatever_the_home(browsable, tmp_path,
                                                                           monkeypatch):
    root = tmp_path / "Documents" / "GitHub"
    monkeypatch.setattr(terminal_serve, "PRONIS_OS_ROOT", root)
    assert terminal_serve._resolve(terminal_serve.PRONIS_OS_CD) == root
    # a cockpit page loaded before the rename asks for it by its old token until it reloads
    assert terminal_serve._resolve("@hai-os") == root
    # a root outside the browse root still falls back to it, as any other path does
    monkeypatch.setattr(terminal_serve, "PRONIS_OS_ROOT", tmp_path.parent)
    assert terminal_serve._resolve(terminal_serve.PRONIS_OS_CD) == tmp_path


async def test_resume_idle_types_into_done_sessions_with_nothing_running(table, monkeypatch):
    """Done or never reported ("", grey) without `shells` is idle; working, waiting and a
    done agent still running a background command are never typed into."""
    sessions = [
        {"name": "hai-claude-1", "state": "done", "shells": False},
        {"name": "hai-claude-2", "state": "done", "shells": True},
        {"name": "hai-claude-3", "state": "working", "shells": False},
        {"name": "hai-claude-4", "state": "waiting", "shells": False},
        {"name": "hai-bash-1", "state": "", "shells": False},
        {"name": "hai-claude-5", "state": "done", "shells": False},
    ]
    monkeypatch.setattr(terminal_serve, "_sessions_frame", lambda _t: {"sessions": sessions})
    typed = []

    async def fake_submit(name, text):
        typed.append((name, text))
        return name != "hai-claude-5"  # its box holds a draft

    monkeypatch.setattr(terminal_serve.tmux, "submit_claude", fake_submit)
    conn = FakeConnection({"resume_idle": True})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    reply = await conn.wait_for("resumed")
    conn.hang_up()
    await served
    assert typed == [("hai-claude-1", "resume"), ("hai-bash-1", "resume"), ("hai-claude-5", "resume")]
    assert reply == {"resumed": ["hai-claude-1", "hai-bash-1"], "idle": 3}


async def test_many_open_tabs_share_one_read_of_the_session_list(table, monkeypatch):
    """Every tab holds its own socket, and each one's watcher asked tmux and /proc for the
    whole list once a second: ten open tabs kept a third of a core busy (2026-12-29)."""
    monkeypatch.setattr(terminal_serve, "WATCH_S", 0.2)
    state = {"reads": 0, "sessions": []}

    def read(_table):
        state["reads"] += 1
        return {"sessions": list(state["sessions"])}

    monkeypatch.setattr(terminal_serve, "_sessions_frame", read)
    conns = [FakeConnection() for _ in range(10)]
    served = [asyncio.ensure_future(terminal_serve.serve(c, "token", table)) for c in conns]
    for c in conns:
        await c.wait_for("sessions")
    state["reads"] = 0
    await asyncio.sleep(1.0)
    reads = state["reads"]
    # A change still reaches every one of them.
    state["sessions"] = [{"name": "cat-1", "state": "done"}]
    async with asyncio.timeout(5):
        while not all(c.of_type("sessions")[-1]["sessions"] == state["sessions"] for c in conns):
            await asyncio.sleep(0.02)
    for c in conns:
        c.hang_up()
    await asyncio.gather(*served)
    assert 1 <= reads <= 8, f"{reads} reads in 1 s for ten tabs, wanted about 5"
