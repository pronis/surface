"""The run ledger's other half: runs the engine never hears about.

The ledger's own rows come off the AG-UI stream, which only knows the engine's
turns and ticks. The coding lane, the research lane and the background jobs run
beside the engine, and each already writes down its own runs, one JSON line per
run (or a `running` line, then a finished one under the same id):

* coder — `background/coder.py`'s `record_run`, one line per agent run;
* job — `background/runner.py`'s `run_job`, one pair per job run, shown as one
  row per job that its latest run replaces;
* research — research's `cli.cmd_ask`, one pair per question;
* goal — `background/coder.py`'s `run_goal`, one pair per goal run (`goals.jsonl`, not
  the coder lane's spend record), alive for the minutes between agent steps;

The Messages addon adds a lane of its own (`bridge`, one pair per messaging-bridge install) by
putting a line in `SOURCES` when surface loads it.

This module is the one place that knows where those records live and turns each
into the same row. The shape is restated in every writer rather than imported
(RULES.md keeps a lane out of another lane's imports): `id`, `at`, `status`,
`seconds`, optional `cost_usd` and `parent`, where `parent` is the job run that
launched it (`PRONIS_RUN_PARENT`), so a coder run a dream tick started says so.
A `running` line also carries `pid` and `argv`, the process doing the work, so
a run killed before it wrote its closing line reads as `lost` (`alive`).

A new lane joins by writing that shape and getting a line in `SOURCES`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
import uuid
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from pathlib import Path

from surface.pronis_env import env as read_env

log = logging.getLogger("surface.runs")

STATE = Path.home() / ".local" / "state" / "pronis"


def report(line: str) -> None:
    """One line for the composition's runner to announce as a quiet Activity row when the job
    exits cleanly (`PRONIS_JOB_REPORT`, restated from `background/runner.py`); nothing
    when the script runs by hand."""
    path = read_env("PRONIS_JOB_REPORT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

SOURCES: dict[str, Path] = {
    "coder": STATE / "coder" / "runs.jsonl",
    "job": STATE / "jobs" / "runs.jsonl",
    "research": STATE / "research" / "runs.jsonl",
    "goal": STATE / "coder" / "goals.jsonl",
}
#: The cockpit's Talk turns, written by `gateway._chat_turn` for the sync job alone: the ledger
#: already shows each turn off the engine's stream, so this record is not one of `SOURCES`.
TALK_TURNS = STATE / "talk" / "turns.jsonl"
#: What a fresh surface hands the ledger: the newest runs, not the whole history.
LIMIT = 50
POLL_INTERVAL = 5.0


class _Record:
    """What one record says so far. The jobs' is never cut (37 MB and half a second to parse on one
    box), and the ledger's poll and the Jobs panel both keep asking: each read goes on from where
    the last one stopped. A missing file is no runs, a torn line is skipped, and a last line
    still being written waits for the next read."""

    def __init__(self, lane: str) -> None:
        self.lane = lane
        self.lock = threading.Lock()
        self._forget()

    def _forget(self) -> None:
        self.offset, self.tail = 0, b""
        #: The newest line of each ledger row, of each run still open, and each job run's job.
        self.latest: dict[str, dict] = {}
        self.open: dict[str, dict] = {}
        self.job_of: dict[str, str] = {}

    def catch_up(self, path: Path) -> None:
        try:
            with path.open("rb") as handle:
                handle.seek(self.offset - len(self.tail))
                if handle.read(len(self.tail)) != self.tail:  # cut short or replaced: not the file it was
                    self._forget()
                    handle.seek(0)
                for line in handle:
                    if not line.endswith(b"\n"):
                        break
                    self.offset, self.tail = self.offset + len(line), line
                    self._take(line)
        except OSError:
            self._forget()

    def _take(self, line: bytes) -> None:
        try:
            raw = json.loads(line)
        except ValueError:
            return
        run_id = str(raw.get("id") or raw.get("at") or "") if isinstance(raw, dict) else ""
        if not run_id:
            return
        if raw.get("status") == "running":
            self.open[run_id] = raw
        else:
            self.open.pop(run_id, None)
        if self.lane == "job":
            # A job recurs (`stores` on every idle pass): one row per job, which
            # its latest run replaces, rather than hundreds a day.
            self.job_of[run_id] = sys.intern(str(raw.get("job") or run_id))
            run_id = self.job_of[run_id]
        self.latest[run_id] = raw


_records: dict[tuple[str, Path], _Record] = {}


def _record(lane: str, path: Path) -> tuple[dict[str, dict], list[dict], dict[str, str]]:
    """One record read up to now: the newest line per ledger row, the runs with no closing
    line, and the job each job run belongs to."""
    record = _records.setdefault((lane, path), _Record(lane))
    with record.lock:  # the poll and a panel's request read on different threads
        record.catch_up(path)
        return dict(record.latest), list(record.open.values()), record.job_of


def open_job_runs(path: Path) -> list[dict]:
    """The `running` line of every job run that has no closing line, alive or not."""
    return _record("job", path)[1]


def _append(path: Path, row: dict) -> None:
    """Best effort: a state directory that cannot be written never breaks the work it records."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
    except OSError:
        log.warning("could not record a run in %s", path, exc_info=True)


def start(path: Path, **fields: object) -> dict:
    """Write a run's `running` line, done in this process (its pid and argv), and return it
    for `finish`."""
    row = {"id": uuid.uuid4().hex[:12], "at": datetime.now(UTC).isoformat(), "status": "running",
           **fields, "pid": os.getpid(), "argv": sys.orig_argv}
    _append(path, row)
    return row


def finish(path: Path, row: dict, status: str) -> None:
    """Close the run `start` opened, with how it ended and how long it took."""
    seconds = (datetime.now(UTC) - datetime.fromisoformat(row["at"])).total_seconds()
    _append(path, {**row, "status": status, "seconds": round(seconds, 1)})


def alive(pid: int, argv: object = None) -> bool:
    """Whether the run's process is still there: the pid is live and, when the
    line recorded one, its `/proc` argv is the recorded argv (a recorded
    `<question>` matches any word), since a pid alone
    could have been reused by something else."""
    try:
        live = Path(f"/proc/{pid}/cmdline").read_bytes().decode().rstrip("\0").split("\0")
    except OSError:
        return False
    if argv is None:
        return True
    # `--no-save` research records "<question>" for the question it will not keep.
    return isinstance(argv, list) and len(live) == len(argv) and all(
        a == "<question>" or a == b for a, b in zip(argv, live, strict=True))


def _status(raw: dict) -> str:
    """A `running` line whose process is gone is a run killed before it could
    close (a restart's SIGTERM, a timeout's SIGKILL): `lost`, not running forever.
    A line with no pid predates the field and is taken at its word."""
    status = raw.get("status") or "done"
    pid = raw.get("pid")
    if status != "running" or isinstance(pid, bool) or not isinstance(pid, int):
        return status
    return status if alive(pid, raw.get("argv")) else "lost"


def _label(lane: str, raw: dict) -> str:
    what = {"coder": raw.get("tier"), "job": raw.get("job"),
            "research": raw.get("question"), "goal": raw.get("goal"), "bridge": raw.get("net")}.get(lane)
    return f"{lane} · {what}" if what else lane


def read(sources: Mapping[str, Path] | None = None, limit: int = LIMIT) -> list[dict]:
    """Every lane's runs as ledger rows, oldest first, the newest `limit` of them.

    A run's id is prefixed with its lane so two lanes can never collide, and the
    last line written for an id is the run's current state. A coder row written
    before the record carried an id or a status has finished (the record is only
    written after a run) and is keyed by its timestamp.
    """
    rows: dict[str, dict] = {}
    job_of: dict[str, str] = {}
    for lane, path in (SOURCES if sources is None else sources).items():
        latest, _, jobs = _record(lane, path)
        job_of.update(jobs)
        for run_id, raw in latest.items():
            rows[f"{lane}:{run_id}"] = {
                "id": f"{lane}:{run_id}",
                "lane": lane,
                "label": _label(lane, raw),
                "status": _status(raw),
                "at": str(raw.get("at") or ""),
                "seconds": raw.get("seconds"),
                "cost_usd": raw.get("cost_usd"),
                "parent": raw.get("parent"),
            }
    for row in rows.values():
        # Parents are job runs (`PRONIS_RUN_PARENT` is set by the runner alone), named
        # by the job so the ledger reads "(via dream-tick)", not a timestamped id.
        job = job_of.get(row["parent"] or "")
        if job:
            row["label"] += f" (via {job})"
    return sorted(rows.values(), key=lambda r: r["at"])[-limit:]


async def poll_runs(
    sources: Mapping[str, Path] | None = None, *, interval: float = POLL_INTERVAL
) -> AsyncIterator[dict]:
    """`run_record` frames: every row once, then again only when it changes.

    Re-reads only when a record's size or mtime moved, so an idle box costs a
    few `stat` calls per pass, not a parse of every record — and on every pass
    while a row reads `running`, since a killed run's record never moves.
    """
    seen: dict[str, dict] = {}
    stamps: dict[Path, tuple[int, int] | None] = {}
    while True:
        paths = list((SOURCES if sources is None else sources).values())
        current = {}
        for path in paths:
            try:
                stat = path.stat()
                current[path] = (stat.st_size, stat.st_mtime_ns)
            except OSError:
                current[path] = None
        if current != stamps or any(r["status"] == "running" for r in seen.values()):
            stamps = current
            for row in await asyncio.to_thread(read, sources):
                if seen.get(row["id"]) != row:
                    seen[row["id"]] = row
                    yield {"type": "run_record", "data": row}
        await asyncio.sleep(interval)
