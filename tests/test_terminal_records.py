"""What the session records must keep true: one file per host, written whole,
never read as empty; resume hands back the conversation."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess

import pytest

from surface.terminals import records as terminal_records
from surface.terminals import serve as terminal_serve
from surface.terminals import table as terminal_table
from surface.terminals import tmux as terminal_tmux
from tests.support.terminal_kit import FakeConnection, _resume, _resume_table

pytestmark = pytest.mark.usefixtures("_terminal_state", "_tmux_test_socket")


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
        "set-option", "-p", "-t", name, terminal_tmux.SESSION_ID_OPTION, "what-it-is-really-in",
    )

    [session] = terminal_serve._sessions_frame(table)["sessions"]

    assert terminal_records._records()[name]["session_id"] == "what-it-is-really-in"
    assert session["session_id"] == "what-it-is-really-in"


def test_a_pane_that_reports_nothing_leaves_the_record_alone(table):
    """Only an agent's hook writes that option; a launcher without one —
    a shell, a doctor run — must not have its record blanked by the poll."""
    name = "hai-cat-1"
    terminal_tmux._create_session(name, table["cat"], "token", "/tmp", 80, 24, key="cat")
    terminal_records._remember(name, {"key": "cat", "cwd": "/tmp", "session_id": "keep-me"})

    terminal_serve._sessions_frame(table)

    assert terminal_records._records()[name]["session_id"] == "keep-me"


async def test_the_terminals_that_were_open_come_back_after_a_restart(table):
    """What the owner asked for: the tmux server dies with a reboot, and the
    first page to open afterwards has its tabs back rather than an empty row."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]
    conn.hang_up()
    await served

    subprocess.run(["tmux", "-L", terminal_tmux.TMUX_SOCKET, "kill-server"], capture_output=True)
    assert terminal_tmux._list_sessions() == {}, "the reboot this stands in for did not happen"

    back = FakeConnection()
    back.hang_up()
    await terminal_serve.serve(back, "token", table)

    listed = [s["name"] for s in back.of_type("sessions")[-1]["sessions"]]
    assert listed == [name], f"the tab did not come back: {listed}"


async def test_a_tab_still_attached_when_the_box_powers_off_comes_back(table):
    """A poweroff stops the tmux scope while the gateway, and the window's
    socket attached to the tab, are still up: the attach ending must not read
    as the owner closing the tab, or every open tab is forgotten on the way down."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]

    subprocess.run(["tmux", "-L", terminal_tmux.TMUX_SOCKET, "kill-server"], capture_output=True)
    await conn.wait_for("exit")
    conn.hang_up()
    await served

    back = FakeConnection()
    back.hang_up()
    await terminal_serve.serve(back, "token", table)
    listed = [s["name"] for s in back.of_type("sessions")[-1]["sessions"]]
    assert listed == [name], f"the tab did not come back: {listed}"


def _two_tabs(table):
    for name in ("cat-1", "cat-2"):
        terminal_tmux._create_session(name, table["cat"], "token", "/tmp", 80, 24, key="cat")
        terminal_records._remember(name, {"key": "cat", "cwd": "/tmp"})


@pytest.mark.parametrize(("ending", "kept"), [(True, True), (False, False)])
async def test_a_tab_that_ends_while_others_run_is_kept_only_at_poweroff(
    table, monkeypatch, ending, kept
):
    """systemd stops each pane's scope on its own, so a tab can end while the server
    still holds the others; only outside a shutdown does that mean it was closed."""
    monkeypatch.setattr(terminal_records, "session_ending", lambda: ending)
    _two_tabs(table)
    conn = FakeConnection({"attach": "cat-1", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    await conn.wait_for("attached")
    terminal_tmux._tmux("kill-session", "-t", "=cat-1")
    await conn.wait_for("exit")
    conn.hang_up()
    await served
    assert ("cat-1" in terminal_records._records()) is kept
    assert "cat-2" in terminal_records._records()


async def test_a_view_that_dies_with_its_session_live_forgets_nothing(table, monkeypatch):
    monkeypatch.setattr(terminal_records, "session_ending", lambda: False)
    forgotten = []
    monkeypatch.setattr(terminal_records, "_forget", forgotten.append)
    _two_tabs(table)
    conn = FakeConnection({"attach": "cat-1", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    await conn.wait_for("attached")
    for _ in range(50):  # the client registers with the server a moment after the attach
        if terminal_tmux._tmux("list-clients", "-t", "=cat-1").stdout:
            break
        await asyncio.sleep(0.05)
    terminal_tmux._tmux("detach-client", "-s", "=cat-1")
    await conn.wait_for("exit")
    conn.hang_up()
    await served
    assert forgotten == []


def test_an_open_tab_whose_record_was_lost_gets_it_back(table):
    _two_tabs(table)
    terminal_tmux._tmux("set-option", "-p", "-t", "cat-1", terminal_tmux.SESSION_ID_OPTION, "its-talk")
    terminal_records._write_records({})
    terminal_serve._sessions_frame(table)
    assert terminal_records._records() == {
        "cat-1": {"key": "cat", "cwd": "/tmp", "session_id": "its-talk"},
        "cat-2": {"key": "cat", "cwd": "/tmp"},
    }


@pytest.mark.parametrize(("says", "ending"), [("stopping", True), ("running", False), ("degraded", False)])
def test_systemd_says_whether_the_login_is_ending(monkeypatch, says, ending):
    monkeypatch.setattr(terminal_records.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, says + "\n", ""))
    assert terminal_records.session_ending() is ending


async def test_a_session_the_owner_stopped_is_not_brought_back(table):
    """A stop is a decision, and the file is the record of what he would expect
    back — not of everything that ever ran."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    name = (await conn.wait_for("started"))["session"]
    conn.push({"stop": name})
    await conn.wait_for("stopped")
    conn.hang_up()
    await served

    subprocess.run(["tmux", "-L", terminal_tmux.TMUX_SOCKET, "kill-server"], capture_output=True)
    back = FakeConnection()
    back.hang_up()
    await terminal_serve.serve(back, "token", table)
    assert back.of_type("sessions")[-1]["sessions"] == [], "a stopped terminal came back"


async def test_nothing_is_restored_while_the_server_still_holds_a_session(table):
    """A remembered name missing from a live server is a program that ended with
    nobody attached; restoring it would resurrect a terminal he watched finish."""
    conn = FakeConnection({"launch": "cat", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    await conn.wait_for("started")
    conn.hang_up()
    await served

    terminal_records._remember("hai-cat-7", {"key": "cat", "cwd": "/tmp"})
    assert terminal_records.restore_sessions(table, "token") == []
    assert "hai-cat-7" not in terminal_tmux._list_sessions()


def test_a_resumed_launcher_is_handed_the_conversation_it_had(tmp_path, monkeypatch):
    """Claude Code is given an id we mint, so resuming is that same id; omp has
    no such flag, so it gets a session directory of its own and resumes the
    newest file in it. Everything else in the table resumes with nothing."""
    monkeypatch.setattr(terminal_records, "STATE_DIR", tmp_path)
    record: dict = {}
    first = terminal_records._resume_args("claude", "hai-claude-1", record, resuming=False)
    assert first[0] == "--session-id" and first[1] == record["session_id"]
    again = terminal_records._resume_args("claude", "hai-claude-1", record, resuming=True)
    assert again == ["--resume", record["session_id"]], "resumed a different conversation"
    # The composition's own Claude launcher resumes the same way, or a tab restored
    # after a reboot comes back empty.
    other: dict = {}
    resumed = terminal_records._resume_args(
        "claude-shared", "hai-claude-shared-1", other, resuming=False
    )
    assert resumed[0] == "--session-id"

    session_dir = tmp_path / "omp" / "hai-omp-1"
    fresh = terminal_records._resume_args("omp", "hai-omp-1", {}, resuming=False)
    assert fresh == ["--session-dir", str(session_dir)]
    assert terminal_records._resume_args("omp", "hai-omp-1", {}, resuming=True) == fresh, (
        "resumed a session directory that has nothing in it"
    )
    (session_dir / "2026-09-01T00-00-00Z_old.jsonl").write_text("{}\n")
    (session_dir / "2026-09-02T00-00-00Z_new.jsonl").write_text("{}\n")
    assert terminal_records._resume_args("omp", "hai-omp-1", {}, resuming=True) == [
        *fresh, "--resume", str(session_dir / "2026-09-02T00-00-00Z_new.jsonl"),
    ]

    assert terminal_records._resume_args("cat", "hai-cat-1", {}, resuming=True) == []


def test_an_omp_tab_resumes_the_file_its_pane_reported_not_the_newest_in_its_dir(
        tmp_path, monkeypatch):
    """A tab that /resume'd a session from another profile reported that file's stem;
    the newest file in its own directory is an older conversation."""
    monkeypatch.setattr(terminal_records, "STATE_DIR", tmp_path / "state")
    profiles = tmp_path / "profiles"
    monkeypatch.setenv("PRONIS_OMP_PROFILES", str(profiles))
    monkeypatch.setenv("PRONIS_OMP_SESSIONS", str(tmp_path / "default"))
    session_dir = tmp_path / "state" / "omp" / "hai-omp-door-1"
    session_dir.mkdir(parents=True)
    newest = session_dir / "2026-09-02T00-00-00-000Z_newest00.jsonl"
    newest.write_text("{}\n")
    reported = profiles / "door" / "agent" / "sessions" / "-proj" / "2026-09-01T00-00-00-000Z_reported1.jsonl"
    reported.parent.mkdir(parents=True)
    reported.write_text("{}\n")
    fresh = ["--session-dir", str(session_dir)]

    def resume(record):
        return terminal_records._resume_args("omp-door", "hai-omp-door-1", record, resuming=True)

    assert resume({"session_id": reported.stem}) == [*fresh, "--resume", str(reported)]
    # No id, or an id that names nothing here: the newest file in the tab's directory.
    assert resume({}) == [*fresh, "--resume", str(newest)]
    assert resume({"session_id": "2026-09-03T00-00-00-000Z_gone0000"}) == [
        *fresh, "--resume", str(newest)]


async def test_a_claude_resume_passes_the_id_and_records_it(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(terminal_tmux, "_create_session",
                        lambda *a, **kw: seen.update(extra=kw["extra"]))
    monkeypatch.setattr(
        terminal_records, "_remember", lambda name, record: seen.update(record=record)
    )
    conn = await _resume(_resume_table(tmp_path), "claude", "f8503e97")
    assert seen["extra"] == ["--resume", "f8503e97"]
    assert seen["record"]["session_id"] == "f8503e97"
    assert conn.of_type("started")


async def test_an_omp_resume_passes_the_file_found_under_the_sessions_root(tmp_path, monkeypatch):
    root = tmp_path / "omp"
    (root / "proj").mkdir(parents=True)
    log = root / "proj" / "abc123.jsonl"
    log.write_text("{}\n")
    monkeypatch.setenv("PRONIS_OMP_SESSIONS", str(root))
    seen = {}
    monkeypatch.setattr(terminal_tmux, "_create_session",
                        lambda *a, **kw: seen.update(extra=kw["extra"]))
    await _resume(_resume_table(tmp_path), "omp", "abc123")
    assert seen["extra"][-2:] == ["--resume", str(log)]


async def test_a_resumed_or_restored_omp_tab_is_never_handed_an_ask(tmp_path, monkeypatch):
    """`PRONIS_PREFILL` is for a fresh tab: a launch that resumes carries none even when the
    page sent one, and a restore after a reboot never builds one."""
    root = tmp_path / "omp"
    (root / "proj").mkdir(parents=True)
    (root / "proj" / "abc123.jsonl").write_text("{}\n")
    monkeypatch.setenv("PRONIS_OMP_SESSIONS", str(root))
    spawned = []
    monkeypatch.setattr(terminal_tmux, "_create_session", lambda *a, **kw: spawned.append(kw))
    path = tmp_path / "omp.toml"
    path.write_text('[terminals.omp]\nargv = ["/bin/cat", "--hook=/x/omp_state_hook.js"]\n'
                    'cwd = "/tmp"\n')
    table = terminal_table.load_table(path)
    conn = FakeConnection({"launch": "omp", "resume": "abc123", "prefill": "text",
                           "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(conn, "token", table))
    await conn.wait_for("started")
    conn.hang_up()
    await served
    fresh = FakeConnection({"launch": "omp", "prefill": "text", "cols": 80, "rows": 24})
    served = asyncio.ensure_future(terminal_serve.serve(fresh, "token", table))
    await fresh.wait_for("started")
    fresh.hang_up()
    await served
    # The second connect also restores the first launch's tab, which is not a fresh one.
    assert len(spawned) == 3 and spawned[-1]["prefill"] == "text"
    assert not any(kw.get("prefill") for kw in spawned[:-1]), "only the fresh launch carries it"
    terminal_records._remember("hai-omp-9", {"key": "omp", "cwd": "/tmp", "prefill": "text"})
    del spawned[:]
    assert "omp-9" in terminal_records.restore_sessions(table, "token")
    assert spawned and all(not kw.get("prefill") for kw in spawned)


@pytest.mark.parametrize("key,resume", [
    ("cat", "f8503e97"), ("claude", "../x"), ("claude", "-rf"), ("claude", 7),
    ("omp", "nosuchid"),
])
async def test_a_resume_that_cannot_be_honoured_is_refused_and_starts_nothing(
        tmp_path, monkeypatch, key, resume):
    monkeypatch.setenv("PRONIS_OMP_SESSIONS", str(tmp_path / "empty"))
    started = []
    monkeypatch.setattr(terminal_tmux, "_create_session", lambda *a, **kw: started.append(1))
    conn = await _resume(_resume_table(tmp_path), key, resume)
    assert conn.of_type("error") and not conn.of_type("started")
    assert not started


def test_records_are_one_file_per_host_written_whole(monkeypatch):
    terminal_records._remember("hai-cat-1", {"key": "cat", "cwd": "/tmp"})
    assert sorted(p.name for p in terminal_records.state_dir().iterdir()) == ["sessions-box-a.json"]
    monkeypatch.setattr(socket, "gethostname", lambda: "box-b")
    assert terminal_records._records() == {}, "box B read box A's tabs"
    terminal_records._remember("hai-cat-2", {"key": "cat", "cwd": "/tmp"})
    assert sorted(p.name for p in terminal_records.state_dir().iterdir()) == [
        "sessions-box-a.json", "sessions-box-b.json"]
    assert list(terminal_records._records()) == ["hai-cat-2"]


def test_a_corrupt_record_file_is_kept_and_logged_not_read_as_empty(caplog):
    terminal_records._remember("hai-cat-1", {"key": "cat", "cwd": "/tmp"})
    record = terminal_records.state_dir() / "sessions-box-a.json"
    record.write_text('{"hai-cat-1": {"key": "ca')
    with caplog.at_level("ERROR"):
        assert terminal_records._records() == {}
    assert "is corrupt" in caplog.text
    kept = terminal_records.state_dir() / "sessions-box-a.json.corrupt"
    assert kept.read_text() == '{"hai-cat-1": {"key": "ca'
    terminal_records._remember("hai-cat-2", {"key": "cat", "cwd": "/tmp"})
    assert kept.exists(), "the next write replaced the evidence"


def test_an_unreadable_record_file_is_never_written_over(caplog):
    terminal_records._remember("hai-cat-1", {"key": "cat", "cwd": "/tmp"})
    record = terminal_records.state_dir() / "sessions-box-a.json"
    before = record.read_text()
    record.chmod(0)
    try:
        if os.access(record, os.R_OK):
            pytest.skip("running as a user that reads anything")
        with caplog.at_level("ERROR"):
            assert terminal_records._records() == {}
            terminal_records._remember("hai-cat-2", {"key": "cat", "cwd": "/tmp"})
            terminal_records._forget("hai-cat-1")
        assert "cannot read" in caplog.text
    finally:
        record.chmod(0o600)
    assert record.read_text() == before, "a failed read let the next write erase the records"


def test_the_old_shared_record_is_read_once_and_never_deleted(monkeypatch):
    terminal_records.state_dir().mkdir(parents=True)
    legacy = terminal_records.state_dir() / terminal_records.SESSIONS_FILE
    legacy.write_text(json.dumps({"hai-cat-1": {"key": "cat", "cwd": "/tmp"},
                                  "hai-cat-2": {"key": "cat", "cwd": "/tmp"}}))
    # This box, with one of them still live: only that one is migrated.
    monkeypatch.setattr(terminal_tmux, "_list_sessions", lambda: {"hai-cat-1": "/tmp"})
    assert list(terminal_records._records()) == ["hai-cat-1"]
    # Then a reboot before any tab opened or closed: the migrated tab is still there.
    monkeypatch.setattr(terminal_tmux, "_list_sessions", lambda: {})
    assert list(terminal_records._records()) == ["hai-cat-1"], "the reboot dropped the migrated tab"
    terminal_records._forget("hai-cat-1")
    assert terminal_records._records() == {}, "the migration came back after the host file existed"
    assert legacy.exists()


def test_the_other_box_never_migrates_a_tab_that_only_shares_a_name(monkeypatch):
    terminal_records.state_dir().mkdir(parents=True)
    (terminal_records.state_dir() / terminal_records.SESSIONS_FILE).write_text(
        json.dumps({"hai-cat-1": {"key": "cat", "cwd": "/tmp"}}))
    # The other box, rebooted onto an empty server: none of these tabs are its own.
    monkeypatch.setattr(terminal_tmux, "_list_sessions", lambda: {})
    assert terminal_records._records() == {}
    # A fresh tab of its own later takes the same name; the old record stays out.
    monkeypatch.setattr(terminal_tmux, "_list_sessions", lambda: {"hai-cat-1": "/tmp"})
    assert terminal_records._records() == {}


def test_tab_replies_gives_each_tab_its_newest_reply_or_only_the_named_one(monkeypatch):
    said = {"s1": {"agent": "claude-code", "text": "done: 3 TODOs", "at": "t"}}
    monkeypatch.setattr(terminal_records.transcripts, "last_reply", lambda sid: said.get(sid))
    tabs = [{"name": "hai-claude-1", "key": "claude", "title": "Claude Code", "task": "✳ TODOs",
             "state": "done", "cwd": "/x", "session_id": "s1", "since": "1", "shells": False},
            {"name": "hai-omp-2", "key": "omp", "title": "omp", "task": "", "state": "working",
             "cwd": "/y", "session_id": "", "since": "", "shells": False}]
    got = terminal_records.tab_replies(tabs)
    assert got == [
        {"name": "hai-claude-1", "title": "Claude Code", "task": "✳ TODOs", "state": "done",
         "cwd": "/x", "reply": said["s1"]},
        {"name": "hai-omp-2", "title": "omp", "task": "", "state": "working", "cwd": "/y",
         "reply": None}]
    assert terminal_records.tab_replies(tabs, "hai-omp-2") == got[1:]
    assert terminal_records.tab_replies(tabs, "hai-claude-9") == []
