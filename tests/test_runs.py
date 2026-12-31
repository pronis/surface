"""The run ledger's reader: every lane's own record, read into one kind of row."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from surface import runs
from surface.translate import Translator


def _write(path: Path, *rows: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def _sources(tmp_path: Path) -> dict[str, Path]:
    return {lane: tmp_path / lane / "runs.jsonl" for lane in ("coder", "job", "research")}


def test_every_lane_reads_into_one_row_shape_and_the_last_line_per_id_wins(tmp_path):
    src = _sources(tmp_path)
    _write(src["job"],
           {"id": "dream-tick-1", "job": "dream-tick", "at": "2026-09-28T10:00:00+00:00",
            "status": "running"},
           {"id": "dream-tick-1", "job": "dream-tick", "at": "2026-09-28T10:00:00+00:00",
            "status": "done", "seconds": 42.0})
    _write(src["coder"],
           {"id": "s1", "at": "2026-09-28T10:00:30+00:00", "status": "done", "tier": "sonnet",
            "cost_usd": 0.12, "seconds": 20.0, "parent": "dream-tick-1"},
           # A row written before the record had an id: its timestamp stands in.
           {"at": "2026-09-27T09:00:00+00:00", "tier": "haiku", "cost_usd": 0.01, "seconds": 3})
    _write(src["research"],
           {"id": "r1", "at": "2026-09-28T11:00:00+00:00", "status": "running",
            "question": "what is AG-UI"})

    rows = runs.read(src)

    assert rows, "the reader found no rows"
    assert [r["id"] for r in rows] == [
        "coder:2026-09-27T09:00:00+00:00", "job:dream-tick", "coder:s1", "research:r1",
    ]
    by_id = {r["id"]: r for r in rows}
    assert by_id["job:dream-tick"]["status"] == "done"
    assert by_id["job:dream-tick"]["seconds"] == 42.0
    coder = by_id["coder:s1"]
    assert coder["cost_usd"] == 0.12 and coder["label"] == "coder · sonnet (via dream-tick)"
    assert by_id["research:r1"]["label"] == "research · what is AG-UI"
    assert by_id["coder:2026-09-27T09:00:00+00:00"]["status"] == "done"


def test_a_missing_or_torn_record_costs_only_its_own_rows(tmp_path):
    src = _sources(tmp_path)
    src["job"].parent.mkdir(parents=True)
    src["job"].write_text('{"id": "a", "job": "x", "at": "2026-09-28T10:00:00+00:00", "sta')
    _write(src["research"], {"id": "r1", "at": "2026-09-28T11:00:00+00:00", "status": "done"})
    assert [r["id"] for r in runs.read(src)] == ["research:r1"]


def test_the_poll_yields_a_row_once_and_again_only_when_it_changes(tmp_path):
    src = _sources(tmp_path)
    _write(src["research"], {"id": "r1", "at": "2026-09-28T11:00:00+00:00", "status": "running"})

    async def take(gen, n):
        return [await anext(gen) for _ in range(n)]

    async def scenario():
        gen = runs.poll_runs(src, interval=0.01)
        first = await take(gen, 1)
        _write(src["research"],
               {"id": "r1", "at": "2026-09-28T11:00:00+00:00", "status": "done", "seconds": 9})
        second = await take(gen, 1)
        await gen.aclose()
        return first + second

    first, second = asyncio.run(scenario())
    assert first == {"type": "run_record", "data": {**first["data"], "status": "running"}}
    assert second["data"]["status"] == "done" and second["data"]["seconds"] == 9


def _dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def test_a_running_row_whose_process_is_gone_reads_as_lost(tmp_path):
    """A run killed by a signal (a surface restart's SIGTERM, a timeout's SIGKILL)
    never writes its closing line: on 2026-10-17 one read `running` for twelve days."""
    src = _sources(tmp_path)
    _write(src["research"],
           {"id": "gone", "at": "2026-09-28T11:00:00+00:00", "status": "running",
            "pid": _dead_pid()},
           {"id": "live", "at": "2026-09-28T11:01:00+00:00", "status": "running",
            "pid": os.getpid()},
           # Written before the lanes carried a pid: nothing to check, so trusted.
           {"id": "old", "at": "2026-09-28T11:02:00+00:00", "status": "running"},
           # A live pid running some other program is a recycled pid, not the run.
           {"id": "reused", "at": "2026-09-28T11:03:00+00:00", "status": "running",
            "pid": os.getpid(), "argv": ["research", "ask", "q"]},
           {"id": "same", "at": "2026-09-28T11:04:00+00:00", "status": "running",
            "pid": os.getpid(), "argv": list(sys.orig_argv)})

    by_id = {r["id"]: r["status"] for r in runs.read(src)}

    assert by_id == {"research:gone": "lost", "research:live": "running",
                     "research:old": "running", "research:reused": "lost",
                     "research:same": "running"}


def test_the_poll_notices_a_run_that_died_without_writing(tmp_path):
    """The record never changes when its writer is killed, so the poll must look
    again on its own while a row reads `running`."""
    src = _sources(tmp_path)
    proc = subprocess.Popen(["sleep", "30"])
    _write(src["research"], {"id": "r1", "at": "2026-09-28T11:00:00+00:00",
                             "status": "running", "pid": proc.pid})

    async def scenario():
        gen = runs.poll_runs(src, interval=0.01)
        first = await anext(gen)
        proc.kill()
        proc.wait()
        second = await asyncio.wait_for(anext(gen), 2)
        await gen.aclose()
        return first, second

    try:
        first, second = asyncio.run(scenario())
    finally:
        proc.kill()
        proc.wait()
    assert first["data"]["status"] == "running"
    assert second["data"]["status"] == "lost"


def test_a_run_record_becomes_the_activity_row_the_ledger_draws():
    row = {"id": "coder:s1", "lane": "coder", "label": "coder · sonnet", "status": "done",
           "at": "2026-09-28T10:00:30+00:00", "seconds": 20.0, "cost_usd": 0.12,
           "parent": None}
    events = Translator().bus({"type": "run_record", "data": row})
    assert [e["type"] for e in events] == ["ACTIVITY_SNAPSHOT"]
    (ev,) = events
    assert ev["messageId"] == "coder:s1" and ev["activityType"] == "run"
    assert ev["content"] == {"agent": "coder · sonnet", "status": "done", "duration": 20.0,
                             "cost": 0.12, "lane": "coder", "at": "2026-09-28T10:00:30+00:00"}


def test_a_recurring_job_is_one_row_its_latest_run_replaces(tmp_path):
    """`stores` runs on every idle pass; three hundred of its rows a day would push
    every coder and research run out of the ledger's window. One row per job, keyed
    by the job, so the live ledger updates it in place instead of growing."""
    src = _sources(tmp_path)
    _write(src["job"], *[
        {"id": f"stores-{i}", "job": "stores", "at": f"2026-09-28T10:0{i}:00+00:00",
         "status": "done", "seconds": 0.1}
        for i in range(5)
    ])
    _write(src["coder"], {"id": "s1", "at": "2026-09-28T10:01:30+00:00", "tier": "haiku",
                          "status": "done", "parent": "stores-1"})

    rows = runs.read(src)

    assert [r["id"] for r in rows] == ["coder:s1", "job:stores"]
    assert rows[1]["at"] == "2026-09-28T10:04:00+00:00"
    assert rows[0]["label"] == "coder · haiku (via stores)"


def test_a_no_save_research_run_with_its_question_masked_reads_as_running(tmp_path):
    """research records `<question>` in place of the question under `--no-save`, so
    the live argv never equalled the recorded one and the run read `lost`."""
    src = _sources(tmp_path)
    masked = list(sys.orig_argv[:-1]) + ["<question>"]
    _write(src["research"],
           {"id": "masked", "at": "2026-09-28T11:00:00+00:00", "status": "running",
            "pid": os.getpid(), "argv": masked},
           {"id": "short", "at": "2026-09-28T11:01:00+00:00", "status": "running",
            "pid": os.getpid(), "argv": masked + ["<question>"]})

    by_id = {r["id"]: r["status"] for r in runs.read(src)}

    assert by_id == {"research:masked": "running", "research:short": "lost"}


def test_the_goal_and_bridge_lanes_are_read_and_labelled(tmp_path):
    src = {lane: tmp_path / lane / "x.jsonl" for lane in ("goal", "bridge")}
    _write(src["goal"], {"id": "g", "at": "2026-09-28T11:00:00+00:00", "status": "done", "goal": "fix it"})
    _write(src["bridge"], {"id": "b", "at": "2026-09-28T11:01:00+00:00", "status": "done", "net": "whatsapp"})

    assert {r["id"]: r["label"] for r in runs.read(src)} == {
        "goal:g": "goal · fix it", "bridge:b": "bridge · whatsapp"}
    assert "goal" in runs.SOURCES and "bridge" not in runs.SOURCES  # the Messages addon adds its lane


def test_a_record_is_read_on_from_where_the_last_read_stopped(tmp_path, monkeypatch):
    """The jobs' record was 37 MB on 2026-12-31, and every panel answer parsed all of it."""
    src = _sources(tmp_path)
    _write(src["job"], *({"id": f"r{i}", "job": "stores", "at": f"2026-09-28T10:00:{i:02}+00:00", "status": "done"}
                         for i in range(50)))
    assert [r["at"] for r in runs.read(src)] == ["2026-09-28T10:00:49+00:00"]

    parsed = []
    monkeypatch.setattr(runs.json, "loads", lambda line, real=json.loads: parsed.append(line) or real(line))
    _write(src["job"], {"id": "r50", "job": "stores", "at": "2026-09-28T11:00:00+00:00", "status": "failed"})
    assert [r["status"] for r in runs.read(src)] == ["failed"]
    assert len(parsed) == 1


def test_a_line_caught_half_written_is_read_once_it_is_whole(tmp_path):
    src = _sources(tmp_path)
    _write(src["job"], {"id": "a", "job": "x", "at": "2026-09-28T10:00:00+00:00", "status": "running"})
    whole = json.dumps({"id": "a", "job": "x", "at": "2026-09-28T10:00:00+00:00", "status": "done"}) + "\n"
    with src["job"].open("a") as handle:
        handle.write(whole[:40])
    assert [r["status"] for r in runs.read(src)] == ["running"]
    with src["job"].open("a") as handle:
        handle.write(whole[40:])
    assert [r["status"] for r in runs.read(src)] == ["done"]
    assert runs.open_job_runs(src["job"]) == []


def test_a_record_cut_short_replaced_or_removed_starts_over(tmp_path):
    src = _sources(tmp_path)
    old = [{"id": f"r{i}", "job": f"j{i}", "at": f"2026-09-28T10:00:0{i}+00:00", "status": "running"} for i in range(3)]
    _write(src["job"], *old)
    assert len(runs.read(src)) == 3
    src["job"].write_text(json.dumps(old[2]) + "\n")  # shorter
    assert [r["id"] for r in runs.read(src)] == ["job:j2"]
    longer = tmp_path / "longer.jsonl"
    _write(longer, *({**old[0], "id": f"n{i}", "job": f"new{i}"} for i in range(5)))
    longer.replace(src["job"])
    assert {r["id"] for r in runs.read(src)} == {f"job:new{i}" for i in range(5)}
    src["job"].unlink()
    assert runs.read(src) == [] and runs.open_job_runs(src["job"]) == []


def test_a_run_opened_long_ago_is_still_open(tmp_path):
    path = tmp_path / "runs.jsonl"
    _write(path, {"id": "long", "job": "dream", "status": "running", "pid": 1},
           *(row for i in range(300) for row in ({"id": f"s{i}", "job": "stores", "status": "running", "pid": 1},
                                                 {"id": f"s{i}", "job": "stores", "status": "done"})))
    assert [r["id"] for r in runs.open_job_runs(path)] == ["long"]
