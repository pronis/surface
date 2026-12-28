"""The coding agents' spend: pricing, dedupe, and what it refuses to guess."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import UTC, datetime, timedelta

import pytest

from surface import agent_spend


def test_module_self_check_passes():
    agent_spend.demo()


def _turn(model: str, when: datetime, request_id: str, usage: dict | None = None) -> str:
    return json.dumps(
        {
            "type": "assistant",
            "timestamp": when.isoformat(),
            "requestId": request_id,
            "message": {
                "id": f"msg_{request_id}",
                "model": model,
                "usage": usage or {"output_tokens": 1_000_000},
            },
        }
    )


def test_an_unknown_model_is_reported_rather_than_priced_at_zero(tmp_path):
    """A model with no price row must never be silently free.

    Silence here is the failure mode that matters: the day would read low, the
    panel would look healthy, and nothing would say a model had been missed.
    """
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "a.jsonl").write_text(
        _turn("some-model-shipped-yesterday", datetime.now().astimezone(), "req_1") + "\n"
    )
    totals = agent_spend.AgentSpend(tmp_path).totals()
    assert totals["spent_today_usd"] == 0.0
    assert totals["unpriced"] == ["some-model-shipped-yesterday"]


def test_a_synthetic_turn_is_not_reported_as_unpriced(tmp_path):
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "a.jsonl").write_text(
        _turn("<synthetic>", datetime.now().astimezone(), "req_1") + "\n"
    )
    assert agent_spend.AgentSpend(tmp_path).totals()["unpriced"] == []


def test_yesterday_counts_against_the_month_and_not_against_today(tmp_path):
    (tmp_path / "proj").mkdir()
    now = datetime.now().astimezone()
    yesterday = now - timedelta(days=1)
    (tmp_path / "proj" / "a.jsonl").write_text(
        _turn("claude-opus-5", now, "req_1")
        + "\n"
        + _turn("claude-opus-5", yesterday, "req_2")
        + "\n"
    )
    totals = agent_spend.AgentSpend(tmp_path).totals()
    assert totals["spent_today_usd"] == 25.0
    # Both turns count toward the month only when they share one: run this on
    # the 1st and yesterday belongs to the month before.
    expected_month = 50.0 if yesterday.month == now.month else 25.0
    assert totals["spent_this_month_usd"] == expected_month


def test_a_conflict_copy_is_never_opened(tmp_path):
    """The filter, not dedupe, is what must keep a Syncthing copy out.

    Dedupe hides the double count (a copy holds the same record ids), so the
    only way to see the filter work is that the file is never read at all.
    """
    (tmp_path / "proj").mkdir()
    now = datetime.now().astimezone()
    (tmp_path / "proj" / "a.jsonl").write_text(_turn("claude-opus-5", now, "req_1") + "\n")
    copy = tmp_path / "proj" / "a.sync-conflict-20260918-144029-DEVICE2.jsonl"
    copy.write_text(_turn("claude-opus-5", now, "req_1") + "\n")
    spend = agent_spend.AgentSpend(tmp_path)
    spend.totals()
    assert list(spend._offsets) == [str(tmp_path / "proj" / "a.jsonl")]


def test_a_utc_stamp_lands_on_the_local_day(tmp_path):
    """A turn in the local day's first hours is stamped with yesterday's UTC date."""
    now = datetime.now().astimezone()
    offset = now.utcoffset()
    if offset == timedelta(0):
        return  # nothing to convert on a box running UTC
    # An hour of the local day whose UTC date is a different one: the first
    # half-hour east of Greenwich, the last half-hour west of it.
    hour, minute = (0, 30) if offset > timedelta(0) else (23, 30)
    local = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    utc = local.astimezone(UTC)
    assert utc.date() != local.date(), "fixture must straddle the UTC boundary"

    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "a.jsonl").write_text(
        _turn("claude-opus-5", utc, "req_1").replace("+00:00", "Z") + "\n"
    )
    assert agent_spend.AgentSpend(tmp_path).totals()["spent_today_usd"] == 25.0


def test_a_half_written_record_is_read_on_the_next_pass(tmp_path):
    """The reader runs against files an agent is appending to right now."""
    (tmp_path / "proj").mkdir()
    session = tmp_path / "proj" / "a.jsonl"
    line = _turn("claude-opus-5", datetime.now().astimezone(), "req_1")
    session.write_text(line[:40])  # no trailing newline yet
    spend = agent_spend.AgentSpend(tmp_path)
    assert spend.totals()["spent_today_usd"] == 0.0
    session.write_text(line + "\n")
    assert spend.totals()["spent_today_usd"] == 25.0


def test_a_subagents_turns_are_counted(tmp_path):
    """A subagent writes its turns beside the session, never into it."""
    now = datetime.now().astimezone()
    (tmp_path / "proj" / "a" / "subagents").mkdir(parents=True)
    (tmp_path / "proj" / "a.jsonl").write_text(_turn("claude-opus-5", now, "req_1") + "\n")
    (tmp_path / "proj" / "a" / "subagents" / "agent-1.jsonl").write_text(
        _turn("claude-opus-5", now, "req_2") + "\n"
    )
    assert agent_spend.AgentSpend(tmp_path).totals()["spent_today_usd"] == 50.0


def test_an_undecodable_byte_does_not_shift_the_next_pass(tmp_path):
    """The offset counts file bytes: a bad byte read as U+FFFD is 3 bytes in text, 1 on disk."""
    (tmp_path / "proj").mkdir()
    session = tmp_path / "proj" / "a.jsonl"
    now = datetime.now().astimezone()
    first = _turn("claude-opus-5", now, "req_1").encode() + b"\n"
    bad = b'{"type": "user", "text": "\xff\xff\xff"}\n'
    session.write_bytes(bad + first)
    spend = agent_spend.AgentSpend(tmp_path)
    assert spend.totals()["spent_today_usd"] == 25.0
    with session.open("ab") as out:
        out.write(_turn("claude-opus-5", now, "req_2").encode() + b"\n")
    assert spend.totals()["spent_today_usd"] == 50.0


def test_one_vanished_file_does_not_stop_the_scan(tmp_path):
    (tmp_path / "proj").mkdir()
    dead = tmp_path / "proj" / "dead.jsonl"
    dead.symlink_to(tmp_path / "nowhere")
    good = tmp_path / "proj" / "good.jsonl"
    good.write_text(_turn("claude-opus-5", datetime.now().astimezone(), "req_1") + "\n")
    spend = agent_spend.AgentSpend(tmp_path)
    spend._files = lambda: [dead, good]
    assert spend.totals()["spent_today_usd"] == 25.0


def test_a_restart_resumes_from_the_saved_state(tmp_path, monkeypatch):
    """The shared instance saves its offsets and totals: a new process reads only
    what was appended since, never every transcript again."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "proj").mkdir()
    session = tmp_path / "proj" / "a.jsonl"
    now = datetime.now().astimezone()
    session.write_text(_turn("claude-opus-5", now, "req_1") + "\n")
    assert agent_spend.AgentSpend(tmp_path, keep=True).totals()["spent_today_usd"] == 25.0
    with session.open("a") as handle:
        handle.write(_turn("claude-opus-5", now, "req_2") + "\n")
    read = []
    monkeypatch.setattr(agent_spend.AgentSpend, "_count",
                        lambda self, line: read.append(line))
    # The restarted process counts the saved turn without reading it again.
    assert agent_spend.AgentSpend(tmp_path, keep=True).totals()["spent_today_usd"] == 25.0
    assert len(read) == 1 and "req_2" in read[0]


def _kept(tmp_path) -> list:
    return sorted((tmp_path / "cache" / "pronis").glob("agent-spend*.sqlite3"))


def test_saved_state_from_other_code_is_left_alone(tmp_path, monkeypatch):
    """A worktree's cockpit prices with its own code: it reads every transcript for itself,
    and the running one keeps every day it had counted, in this process and the next."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "proj").mkdir()
    session = tmp_path / "proj" / "a.jsonl"
    now = datetime.now().astimezone()
    session.write_text(_turn("claude-opus-5", now, "req_1") + "\n")
    running = agent_spend.AgentSpend(tmp_path, keep=True)
    assert running.totals()["spent_today_usd"] == 25.0
    [mine] = _kept(tmp_path)
    with monkeypatch.context() as other:
        other.setattr(agent_spend.AgentSpend, "_stamp", lambda self: "0" * 64)
        assert agent_spend.AgentSpend(tmp_path, keep=True).totals()["spent_today_usd"] == 25.0
    assert len(_kept(tmp_path)) == 2 and mine in _kept(tmp_path)
    session.unlink()  # only the kept state can answer now
    assert running.totals()["spent_today_usd"] == 25.0
    assert agent_spend.AgentSpend(tmp_path, keep=True).totals()["spent_today_usd"] == 25.0


def test_a_damaged_file_is_started_over(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "proj").mkdir()
    lines = [_turn("claude-opus-5", datetime.now().astimezone(), f"req_{n}") for n in range(400)]
    (tmp_path / "proj" / "a.jsonl").write_text("\n".join(lines) + "\n")
    first = agent_spend.AgentSpend(tmp_path, keep=True)
    assert first.totals()["spent_today_usd"] == 10_000.0
    first._db.close()  # folds the write-ahead log into the file
    [kept] = _kept(tmp_path)
    whole = kept.read_bytes()
    for damaged in (b"not a database", whole[:4096] + b"\xff" * (len(whole) - 4096)):
        kept.write_bytes(damaged)
        again = agent_spend.AgentSpend(tmp_path, keep=True)
        assert again.totals()["spent_today_usd"] == 10_000.0
        again._db.close()


def test_a_folder_that_cannot_be_written_still_counts(tmp_path, monkeypatch):
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "file"))
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "a.jsonl").write_text(
        _turn("claude-opus-5", datetime.now().astimezone(), "req_1") + "\n")
    assert agent_spend.AgentSpend(tmp_path, keep=True).totals()["spent_today_usd"] == 25.0


def test_files_of_other_code_go_once_nothing_has_used_them_for_a_week(tmp_path, monkeypatch):
    """The main file is written only now and then, its `-wal` at every turn: one fresh file
    of the set means a running cockpit still counts in it."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    folder = tmp_path / "cache" / "pronis"
    folder.mkdir(parents=True)
    old = datetime.now().timestamp() - 8 * 86400
    gone = ["agent-spend.marshal", "agent-spend-aa.sqlite3", "agent-spend-aa.sqlite3-wal"]
    for name in [*gone, "agent-spend-bb.sqlite3", "agent-spend-bb.sqlite3-wal", "other.sqlite3"]:
        (folder / name).write_text("")
        if name != "agent-spend-bb.sqlite3-wal":
            os.utime(folder / name, (old, old))
    (tmp_path / "proj").mkdir()
    agent_spend.AgentSpend(tmp_path, keep=True).totals()
    left = {p.name for p in folder.iterdir()}
    assert not left & set(gone)
    assert {"agent-spend-bb.sqlite3", "agent-spend-bb.sqlite3-wal", "other.sqlite3"} <= left
    assert all(p.stat().st_mode & 0o077 == 0 for p in _kept(tmp_path) if "-bb" not in p.name)


def test_two_processes_on_one_file_count_a_turn_once(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "proj").mkdir()
    session = tmp_path / "proj" / "a.jsonl"
    now = datetime.now().astimezone()
    session.write_text(_turn("claude-opus-5", now, "req_1") + "\n")
    one, two = (agent_spend.AgentSpend(tmp_path, keep=True) for _ in range(2))
    assert one.totals()["spent_today_usd"] == two.totals()["spent_today_usd"] == 25.0
    with session.open("a") as handle:
        handle.write(_turn("claude-opus-5", now, "req_2") + "\n")
    assert one.totals()["spent_today_usd"] == 50.0
    assert two.totals()["spent_today_usd"] == 50.0


def test_a_scan_cut_off_goes_on_from_the_last_whole_file(tmp_path, monkeypatch):
    """The first scan of a box's transcripts takes most of a minute; a restart in it
    keeps the files already read, and none is counted by halves."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "proj").mkdir()
    now = datetime.now().astimezone()
    a, b = tmp_path / "proj" / "a.jsonl", tmp_path / "proj" / "b.jsonl"
    a.write_text(_turn("claude-opus-5", now, "req_1") + "\n")
    b.write_text(_turn("claude-opus-5", now, "req_2") + "\n"
                 + _turn("claude-opus-5", now, "req_3") + "\n")
    count = agent_spend.AgentSpend._count

    def killed(self, line):
        if "req_3" in line:
            raise KeyboardInterrupt
        count(self, line)

    with monkeypatch.context() as cut:
        cut.setattr(agent_spend.AgentSpend, "_count", killed)
        spend = agent_spend.AgentSpend(tmp_path, keep=True)
        spend._files = lambda: [a, b]
        with pytest.raises(KeyboardInterrupt):
            spend.totals()
    read = []
    monkeypatch.setattr(agent_spend.AgentSpend, "_count",
                        lambda self, line: (read.append(line), count(self, line)))
    assert agent_spend.AgentSpend(tmp_path, keep=True).totals()["spent_today_usd"] == 75.0
    assert len(read) == 2, "the file read whole before the stop is not read again"


def test_old_turns_are_dropped_but_still_never_counted_twice(tmp_path, monkeypatch):
    """A turn older than two days keeps only its id, which still stops a copy of it."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "proj").mkdir()
    now = datetime.now().astimezone()
    old = _turn("claude-opus-5", now - timedelta(days=5), "req_old")
    (tmp_path / "proj" / "a.jsonl").write_text(old + "\n" + _turn("claude-opus-5", now, "req_new") + "\n")
    spend = agent_spend.AgentSpend(tmp_path, keep=True)
    month = spend.totals()["spent_this_month_usd"]
    assert spend._db.execute("SELECT count(*) FROM turns").fetchone() == (1,)
    assert spend._db.execute("SELECT count(*) FROM seen").fetchone() == (2,)
    # The old turn copied into another transcript (a resumed session) is not counted again,
    # in this process or in a restarted one.
    (tmp_path / "proj" / "b.jsonl").write_text(old + "\n")
    assert spend.totals()["spent_this_month_usd"] == month
    assert agent_spend.AgentSpend(tmp_path, keep=True).totals()["spent_this_month_usd"] == month


def test_a_first_scan_leaves_no_file_full_of_holes(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "proj").mkdir()
    old = datetime.now().astimezone() - timedelta(days=40)
    (tmp_path / "proj" / "a.jsonl").write_text(
        "".join(_turn("claude-opus-5", old, f"req_{n}") + "\n" for n in range(2000)))
    spend = agent_spend.AgentSpend(tmp_path, keep=True)
    spend.totals()
    pages, free = (spend._db.execute(f"PRAGMA {n}").fetchone()[0]
                   for n in ("page_count", "freelist_count"))
    assert free <= pages / 2 and pages < 30


def test_two_processes_reading_the_same_late_record_move_its_cost_once(tmp_path, monkeypatch):
    """The evening journal counts in the cockpit's file. Held in the exact window: the second
    has read the turn as it was, or waits, while the first has yet to commit."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "proj").mkdir()
    session = tmp_path / "proj" / "a.jsonl"
    now = datetime.now().astimezone()
    record = json.loads(_turn("claude-opus-5", now, "req_1")) | {"cwd": "/x"}
    session.write_text(json.dumps(record) + "\n")
    one, two = (agent_spend.AgentSpend(tmp_path, keep=True) for _ in range(2))
    day = now.date().isoformat()
    assert one.by_place(day) == two.by_place(day) == {("/x", ()): 25.0}
    record["message"]["content"] = [
        {"type": "tool_use", "name": "Read", "input": {"file_path": "/repo/f"}}]
    with session.open("a") as handle:
        handle.write(json.dumps(record) + "\n")

    second = threading.Thread(target=two.by_place, args=(day,))
    in_window = threading.Event()
    count, place = one._count, two._place
    monkeypatch.setattr(two, "_place", lambda *a: (in_window.set(), place(*a)))

    def first(line):
        count(line)
        second.start()
        in_window.wait(0.3)

    monkeypatch.setattr(one, "_count", first)
    one.by_place(day)
    second.join(10)
    assert one.by_place(day) == two.by_place(day) == {("/x", ("/repo/f",)): 25.0}


@pytest.mark.parametrize("broken", [
    {"message": {"id": "m", "model": "claude-opus-5", "usage": {"output_tokens": "x"}}},
    {"message": ["not", "an", "object"]},
    {"cwd": "\ud800"},
    {"cwd": {"not": "text"}},
    {"cwd": 2**70},
    {"message": {"id": "m", "model": "claude-opus-5", "usage": {"output_tokens": 10**400}}},
])
def test_a_record_of_another_shape_hides_none_after_it(tmp_path, broken):
    (tmp_path / "proj").mkdir()
    now = datetime.now().astimezone()
    bad = json.loads(_turn("claude-opus-5", now, "req_bad")) | broken
    (tmp_path / "proj" / "a.jsonl").write_text(
        json.dumps(bad) + "\n" + _turn("claude-haiku-4-5", now, "req_1") + "\n")
    spend = agent_spend.AgentSpend(tmp_path)
    assert spend.totals()["spent_today_usd"] == 5.0
    assert spend.totals()["spent_today_usd"] == 5.0


def test_a_file_damaged_while_open_is_read_again_at_the_next_look(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "a.jsonl").write_text(
        _turn("claude-opus-5", datetime.now().astimezone(), "req_1") + "\n")
    spend = agent_spend.AgentSpend(tmp_path, keep=True)
    spend.totals()
    with monkeypatch.context() as damaged:
        damaged.setattr(spend, "_refresh", lambda: (_ for _ in ()).throw(
            sqlite3.DatabaseError("database disk image is malformed")))
        with pytest.raises(sqlite3.DatabaseError):
            spend.totals()
    assert spend._db is None, "opened again, which checks it"
    assert spend.totals()["spent_today_usd"] == 25.0


def test_a_locked_first_open_or_an_odd_neighbour_still_keeps_the_figures(tmp_path, monkeypatch):
    """Two processes starting together: one is told the file is locked, and must not count in
    memory for the rest of its life."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    odd = tmp_path / "cache" / "pronis" / "agent-spend-folder"
    odd.mkdir(parents=True)
    old = datetime.now().timestamp() - 8 * 86400
    os.utime(odd, (old, old))
    opened = agent_spend._database
    answers = iter([sqlite3.OperationalError("database is locked")])

    def busy_once(path):
        for error in answers:
            raise error
        return opened(path)

    monkeypatch.setattr(agent_spend, "_database", busy_once)
    spend = agent_spend.AgentSpend(tmp_path, keep=True)
    spend.totals()
    assert spend._db.execute("PRAGMA database_list").fetchone()[2].endswith(".sqlite3")
