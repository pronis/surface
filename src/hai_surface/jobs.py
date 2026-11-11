"""The background jobs, read for the cockpit and edited in place.

hai-os's `background/jobs.toml` is the runner's manifest and `dream.toml`'s
`[operator.gates]` holds the gates every job shares. Neither tracked file is
written here: a job edit lands in `jobs.local.toml` (this machine's, D.95) and
a dream knob in `dream.local.toml` (`dreamfile.py`), each changing only the key
the owner touched. Every reader merges the overlay over the tracked file, and
`runner.py` reads them fresh on every timer pass, so a save takes effect on the
next pass with nothing to restart.

What the page may change is a fixed list, validated here: whether a job is on,
which gates it waits for, its cadence floor, its priority, the model tier its
model calls run on (a name out of `tiers.toml` beside the manifest, handed to
the job as `HAI_JOB_MODEL`), the folder a job that names one reads (`folder`
in the manifest names the `[jobs.<id>.env]` variable, set only to a directory
that exists), the count a job that names one reads (`count`, likewise, set only
to a whole number in `COUNT_RANGE`), and the dream tick's own numbers.
`repo`, `entrypoint` and the rest of `env` are deliberately not on it: whoever
can set those chooses what the scheduler executes. `cost_ceiling_usd` and `dial` belong to
the trust panel (`dial.py`), not to this one.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import tomllib
from pathlib import Path

from . import dreamfile, library
from .dreamfile import set_key
from .runs import alive as run_alive

#: Must match `background/runner.py`'s `check_job_gates` names. Restated rather
#: than imported, for the reason `dial.py` gives for its own copy.
GATES = ("afk", "change", "battery", "signed-in", "soft-budget")

#: `runner.parse_duration`'s shape: one integer, one unit.
_INTERVAL = re.compile(r"^[1-9]\d*[smhd]$")
_START = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
#: A model on the owner's box as hai-context names it (`box/<box>/<model>`): a job may run on one
#: as one completion. Whether the box lists it is the gateway's check (library.on_jobs_save).
_BOX_MODEL = re.compile(r"box/[A-Za-z0-9_-]+/(?!.*\.\.)[\w.-]+(?:/[\w.-]+)*", re.ASCII)

#: How far a job's rank may be moved from the default 0. A rank is only ever
#: compared with another rank, so the range exists to keep a fat-fingered
#: number readable in the file, not to mean anything by itself.
PRIORITY_RANGE = (-99, 99)
#: A job's `count` setting: one-off deep runs are what it is for, so it reaches well past a day's mail.
COUNT_RANGE = (1, 2000)

#: `[operator.gates]` numbers the page may set, with the range that keeps a
#: typo from parking the loop: name -> (type, low, high).
DREAM_KNOBS: dict[str, tuple[type, float, float]] = {
    "afk_minutes": (float, 1, 1440),
    "spec_search_every_k": (int, 1, 1000),
    "wrap_timeout_s": (float, 1, 3600),
    "max_coding_sessions": (int, 1, 99),
}

#: Written by `runner.py` beside the manifest on every pass.
STATUS_STORE = "jobs_status.json"
#: `coder.py`'s tier catalogue, beside the manifest: the names a job's model may take.
TIERS_FILE = "tiers.toml"


#: A change the manifest cannot take, or a file that cannot be edited. One
#: class with `dreamfile`'s, because `set_key` raises it for both files.
JobsError = dreamfile.DreamFileError


#: `runner.py`'s run record (`JOB_RUNS`): the `running` line carries the child's pid and argv.
JOB_RUNS = Path.home() / ".local" / "state" / "hai" / "jobs" / "runs.jsonl"


def running(runs: str | Path | None = None) -> dict[str, dict]:
    """Job id -> `{run, since, pid}` for every job whose child is alive right now.

    A run's last line wins, as in `runs.py`. A `running` line whose process is
    gone (the runner was killed, the box rebooted) is not running: the pid must
    be live and its `/proc` argv must be the one the runner recorded, since a
    pid alone could have been reused by something else.
    """
    last: dict[str, dict] = {}
    try:
        text = Path(runs or JOB_RUNS).read_text(encoding="utf-8")
    except OSError:
        return {}
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            last[row["id"]] = row
    alive: dict[str, dict] = {}
    for row in last.values():
        pid, argv = row.get("pid"), row.get("argv")
        if row.get("status") != "running" or isinstance(pid, bool) or not isinstance(pid, int):
            continue
        if argv is not None and run_alive(pid, argv) and isinstance(row.get("job"), str):
            alive[row["job"]] = {"run": row["id"], "since": row.get("at"), "pid": pid}
    return alive


def stop(job_id: object, runs: str | Path | None = None) -> None:
    """End a job's running child, and its own children, with SIGTERM. The runner sees the exit
    and records the run as failed; its next pass offers the job again by its own
    gates and cadence floor, so a stop is not a disable."""
    now = running(runs).get(job_id) if isinstance(job_id, str) else None
    if now is None:
        raise JobsError(f"{job_id} is not running")
    pid = now["pid"]
    try:
        # The runner starts each job as a session leader, so its group is the job
        # and its children; a child that is not a leader shares someone else's
        # group, which a group signal would also reach.
        if os.getpgid(pid) == pid:
            os.killpg(pid, signal.SIGTERM)
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError as exc:
        raise JobsError(f"could not stop {job_id}: {exc}") from exc


def start(job_id: object, jobs_toml: str, runs: str | Path | None = None) -> None:
    """Run one job now: `runner.py --run <job>` beside the manifest, which skips the
    gates and the cadence floor and records the run like a scheduled one. Refused
    while the job's child is alive, so a double click never starts two.
    `HAI_RUNNER_CLI` replaces the whole argv (a test's stand-in), as `HAI_CODER_CLI` does."""
    manifest = Path(jobs_toml).expanduser()
    if not isinstance(job_id, str) or job_id not in _manifest(manifest):
        raise JobsError(f"no job {job_id!r} in {manifest.name}")
    if job_id in running(runs):
        raise JobsError(f"{job_id} is already running")
    base = manifest.parent.parent
    argv = shlex.split(os.environ.get("HAI_RUNNER_CLI", "")) or [
        str(base / "EvolveJarvis" / ".venv" / "bin" / "python"), str(manifest.parent / "runner.py")]
    if "HAI_RUNNER_CLI" not in os.environ and shutil.which("systemd-run"):
        # Its own unit, as hai-scheduler's runs are: a child of this process would
        # die with hai-surface.service's cgroup, which git_sync restarts on every commit.
        argv = ["systemd-run", "--user", "--collect", "--quiet", f"--unit=hai-job-{job_id}", *argv]
    try:
        child = subprocess.Popen(  # noqa: S603
            [*argv, "--manifest", str(manifest), "--run", job_id],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
    except OSError as exc:
        raise JobsError(f"could not start {job_id}: {exc}") from exc
    # Reaped here, or the finished runner stays a zombie of the gateway.
    threading.Thread(target=child.wait, daemon=True).start()


def read(jobs_toml: str, dream_toml: str, runs: str | Path | None = None) -> dict:
    """Every job in running order, its last pass, and the dream tick's numbers.

    Running order is `runner.load_jobs`'s: highest `priority` first, manifest
    order within a priority. The panel lists jobs in the order the runner
    offers them a turn, so the list itself is the ranking.
    """
    jobs_path = Path(jobs_toml).expanduser()
    manifest = _manifest(jobs_path)
    try:
        gates = _gates_table(dreamfile.load(dream_toml))
    except OSError as exc:
        raise JobsError(f"can't read {dream_toml}: {exc}") from exc
    try:
        status = json.loads(jobs_path.with_name(STATUS_STORE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {}
    if not isinstance(status, dict):
        status = {}
    rows = []
    live = running(runs)
    for job_id, spec in manifest.items():
        seen = status.get(job_id) if isinstance(status.get(job_id), dict) else {}
        rows.append({
            "id": job_id,
            "trigger": spec.get("trigger"),
            "enabled": spec.get("enabled", True) is not False,
            "gates": [g for g in spec.get("gates") or [] if isinstance(g, str)],
            "min_interval": spec.get("min_interval") or "",
            "start": spec.get("start") or "",
            "priority": _priority(spec.get("priority")),
            # Absent for a job that calls no model; the panel offers no picker then.
            "description": spec["description"] if isinstance(spec.get("description"), str) else "",
            "model": spec.get("model") if isinstance(spec.get("model"), str) else None,
            # Absent (None) for a job that reads no folder; "" for one not set on this box.
            "folder": _folder(spec),
            # The same for a job that reads a count (`count` in the manifest), as typed.
            "count": _env_setting(spec, "count"),
            "status": seen.get("status"),
            "at": seen.get("at"),
            "ran_at": seen.get("ran_at"),
            # Set only while the job's child is alive: `{run, since, pid}`.
            "running": live.get(job_id),
            # The file this job is steered by, if the library carries one.
            "config": library.job_config(job_id),
        })
    # Stable, matching runner.load_jobs: manifest order decides between equals.
    rows.sort(key=lambda row: -row["priority"])
    return {
        "gates": list(GATES),
        "tiers": _tiers(jobs_path),
        "jobs": rows,
        "dream": {"dial": gates.get("dial"), **{k: gates.get(k) for k in DREAM_KNOBS}},
    }


def save(jobs_toml: str, dream_toml: str, change: object, runs: str | Path | None = None) -> dict:
    """Apply one change from the page, then answer with `read()`'s view of disk.

    `change` is `{"job": id, "enabled"?, "gates"?, "min_interval"?, "start"?,
    "priority"?, "model"?, "folder"?, "count"?}`, `{"order": [every job id, first runs first]}` or
    `{"dream": {knob: number}}`. Everything is validated before either file is
    touched, so a refused change writes nothing at all.
    """
    if not isinstance(change, dict):
        raise JobsError("a change is an object")
    jobs_path = Path(jobs_toml).expanduser()
    todo: list[tuple[str, str, object]] = []
    knob_edits: list[tuple[str, object]] = []

    job = change.get("job")
    if job is not None:
        manifest = _manifest(jobs_path)
        if not isinstance(job, str) or job not in manifest:
            raise JobsError(f"no job {job!r} in {jobs_path.name}")
        table = f"jobs.{job}"
        if "enabled" in change:
            if not isinstance(change["enabled"], bool):
                raise JobsError("enabled is true or false")
            todo.append((table, "enabled", change["enabled"]))
        if "gates" in change:
            wanted = change["gates"]
            if not isinstance(wanted, list) or any(g not in GATES for g in wanted):
                raise JobsError(f"gates are a list drawn from {GATES}")
            todo.append((table, "gates", [g for g in GATES if g in wanted]))
        if "min_interval" in change:
            floor = change["min_interval"]
            if floor == "" or floor is None:
                todo.append((table, "min_interval", None))
            elif isinstance(floor, str) and _INTERVAL.fullmatch(floor):
                todo.append((table, "min_interval", floor))
            else:
                raise JobsError("min_interval is one whole number and a unit: 30m, 12h, 7d")
        if "start" in change:
            at = change["start"]
            if at == "" or at is None:
                todo.append((table, "start", None))
            elif isinstance(at, str) and _START.fullmatch(at):
                todo.append((table, "start", at))
            else:
                raise JobsError("start is a local time of day as HH:MM, e.g. 17:00")
        if "priority" in change:
            rank = change["priority"]
            low, high = PRIORITY_RANGE
            # bool is an int to Python; a checkbox value is never a rank.
            if isinstance(rank, bool) or not isinstance(rank, int) or not low <= rank <= high:
                raise JobsError(f"priority is a whole number from {low} to {high}")
            todo.append((table, "priority", rank))
        if "model" in change:
            tier = change["model"]
            # Only a job that already names a model gets one: the key is how a job
            # says it reads HAI_JOB_MODEL, and a pick it ignores would be a lie.
            if not isinstance(manifest[job].get("model"), str):
                raise JobsError(f"{job} calls no model it lets you pick")
            if not isinstance(tier, str) or not (
                    tier in _tiers(jobs_path) or _BOX_MODEL.fullmatch(tier)):
                raise JobsError(f"model is a tier out of {TIERS_FILE} or a model on your box")
            todo.append((table, "model", tier))
        if "folder" in change:
            name, path = manifest[job].get("folder"), change["folder"]
            if not isinstance(name, str):
                raise JobsError(f"{job} reads no folder")
            if path == "" or path is None:
                todo.append((f"{table}.env", name, None))
            elif (not isinstance(path, str) or not path.isprintable()
                  or not Path(path).expanduser().is_absolute()):
                raise JobsError("folder is a full path, such as ~/Documents/meetings")
            elif not Path(path).expanduser().is_dir():
                raise JobsError(f"no folder at {path} on this machine")
            else:
                todo.append((f"{table}.env", name, path))
        if "count" in change:
            name, count = manifest[job].get("count"), change["count"]
            if not isinstance(name, str):
                raise JobsError(f"{job} reads no count")
            if count == "" or count is None:
                todo.append((f"{table}.env", name, None))
            elif (isinstance(count, bool) or not isinstance(count, int)
                  or not COUNT_RANGE[0] <= count <= COUNT_RANGE[1]):
                raise JobsError(f"the count is a whole number from {COUNT_RANGE[0]} to {COUNT_RANGE[1]}")
            else:
                todo.append((f"{table}.env", name, str(count)))

    if "order" in change:
        # The panel's list is the ranking and the numbers behind it stay hidden:
        # the whole order lands in one write, so a reader never sees half of it.
        manifest = _manifest(jobs_path)
        order = change["order"]
        if (not isinstance(order, list) or sorted(order, key=str) != sorted(manifest)
                or len(manifest) > PRIORITY_RANGE[1]):
            raise JobsError("order lists every job in the manifest once")
        top = len(order)
        todo.extend((f"jobs.{job}", "priority", top - i) for i, job in enumerate(order))

    knobs = change.get("dream")
    if knobs is not None:
        if not isinstance(knobs, dict) or any(k not in DREAM_KNOBS for k in knobs):
            raise JobsError(f"dream settings are drawn from {tuple(DREAM_KNOBS)}")
        for key, raw in knobs.items():
            kind, low, high = DREAM_KNOBS[key]
            # bool is an int to Python; a checkbox value is never a number here.
            if isinstance(raw, bool) or not isinstance(raw, int | float) or not low <= raw <= high:
                raise JobsError(f"{key} is a number from {low:g} to {high:g}")
            if kind is int and raw != int(raw):
                raise JobsError(f"{key} is a whole number")
            knob_edits.append((key, kind(raw)))

    if not todo and not knob_edits:
        raise JobsError("nothing to change")
    # Clearing a floor or a start removes the overlay's key, so the tracked
    # manifest's own value, if it has one, shows again.
    dreamfile.write_many(jobs_path, todo)
    for key, value in knob_edits:
        dreamfile.write(dream_toml, "operator.gates", key, value)
    return read(jobs_toml, dream_toml, runs)


def _tiers(jobs_path: Path) -> list[str]:
    """The tier names a job may run on, in the catalogue's own order; none when the
    catalogue is missing or unreadable, which leaves every pick refused."""
    try:
        raw = tomllib.loads((jobs_path.with_name(TIERS_FILE)).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return []
    tiers = raw.get("tiers") or {}
    return [name for name, spec in tiers.items()
            if isinstance(spec, dict) and not spec.get("blocked")]


def _gates_table(doc: dict) -> dict:
    gates = doc.get("operator", {}).get("gates", {})
    return gates if isinstance(gates, dict) else {}


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise JobsError(f"can't read {path}: {exc}") from exc


def _manifest(path: Path) -> dict:
    """`[jobs]` with this machine's overlay merged over it, as `runner.load_jobs`
    reads it. An overlay entry for a job the tracked file no longer has is
    dropped: it would be a job with no repo or entrypoint."""
    tracked = tomllib.loads(_text(path)).get("jobs") or {}  # unreadable: JobsError
    merged = dreamfile.load(path).get("jobs") or {}
    return {job_id: spec for job_id, spec in merged.items() if job_id in tracked}


def _folder(spec: dict) -> str | None:
    """The path set for the job's `folder` variable on this machine, as typed."""
    return _env_setting(spec, "folder")


def _env_setting(spec: dict, setting: str) -> str | None:
    """The value this machine sets for the variable the job's `setting` key names: None for
    a job without that key, "" for one not set here."""
    name = spec.get(setting)
    if not isinstance(name, str):
        return None
    env = spec.get("env") if isinstance(spec.get("env"), dict) else {}
    return env.get(name) if isinstance(env.get(name), str) else ""


def _priority(raw: object) -> int:
    """A rank the manifest may have been hand-edited to anything: read the same
    way `runner.load_jobs` does, and anything else as the default 0 — the panel
    reports what the file says, it does not refuse to draw over a typo."""
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


__all__ = ["COUNT_RANGE", "DREAM_KNOBS", "GATES", "PRIORITY_RANGE", "JobsError", "read", "running", "save",
           "set_key", "start", "stop"]
