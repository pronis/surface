"""The background jobs, read for the cockpit and edited in place.

The composition's `background/jobs.toml` is the runner's manifest and `dream.toml`'s
`[operator.gates]` holds the gates every job shares. Neither tracked file is
written here: a job edit lands in `jobs.local.toml` (this machine's, D.95) and
a dream knob in `dream.local.toml` (`dreamfile.py`), each changing only the key
the owner touched. Every reader merges the overlay over the tracked file, and
`runner.py` reads them fresh on every timer pass, so a save takes effect on the
next pass with nothing to restart.

What the page may change is a fixed list, validated here: whether a job is on,
which gates it waits for, its cadence floor, its priority, the model tier its
model calls run on (a name out of `tiers.toml` beside the manifest, handed to
the job as `PRONIS_JOB_MODEL`), the folder a job that names one reads (`folder`
in the manifest names the `[jobs.<id>.env]` variable, set only to a directory
that exists), the count a job that names one reads (`count`, likewise, set only
to a whole number in `COUNT_RANGE`), and the dream tick's own numbers.
`repo`, `entrypoint` and the rest of `env` are deliberately not on `save`: whoever
can set those chooses what the scheduler executes. `cost_ceiling_usd` and `dial`
belong to the trust panel (`dial.py`), not to this one.

A job added on this box
(`add`: a shell command, a prompt for a model, or a systemd timer to show) is that
choice made on purpose, so `add` and `remove` are reached only through the
cockpit's own principal and this module's command line, never an agent's token.

Timer jobs (`timer = "<unit>.timer"`) are run by systemd, not the runner: `read`
asks systemd for their last and next fire and last result, `start` and `stop`
act on the service the timer drives, and `unlisted` names every timer installed
under `~/.config/systemd/user` that no job shows, so nothing runs unseen.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from surface.pronis_env import env as read_env

from . import dreamfile, library
from .dreamfile import set_key
from .name import NAME
from .runs import alive as run_alive

#: Must match `background/runner.py`'s `check_job_gates` names. Restated rather
#: than imported, for the reason `dial.py` gives for its own copy.
GATES = ("afk", "change", "battery", "signed-in", "soft-budget")

#: `runner.parse_duration`'s shape: one integer, one unit.
_INTERVAL = re.compile(r"^[1-9]\d*[smhd]$")
_START = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
#: A model on the owner's box as context names it (`box/<box>/<model>`): a job may run on one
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
    "min_free_gb": (float, 0.5, 1024),
    "max_load_per_core": (float, 0.05, 16),
    "busy_notice_days": (float, 0.5, 365),
}

#: Written by `runner.py` beside the manifest on every pass.
STATUS_STORE = "jobs_status.json"
#: `coder.py`'s tier catalogue, beside the manifest: the names a job's model may take.
TIERS_FILE = "tiers.toml"


#: A change the manifest cannot take, or a file that cannot be edited. One
#: class with `dreamfile`'s, because `set_key` raises it for both files.
JobsError = dreamfile.DreamFileError


#: What a job only this box's overlay names runs (`dreamfile.OWN_JOB_KEYS`).
OWN_JOB_KEYS = dreamfile.OWN_JOB_KEYS
#: A job name the panel or the command line may give a new job.
_JOB_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_TIMER = re.compile(r"[A-Za-z0-9@_.:\\-]{1,120}\.timer")
COMMAND_MAX, PROMPT_MAX, DESCRIPTION_MAX = 4000, 20000, 400
#: The scheduler's own timer: the panel's header line, never a row or "unlisted".
SCHEDULER_TIMER = "pronis-scheduler.timer"
#: Where a timer the owner or the composition installed lives; the distribution's own
#: (/usr/lib, /etc) are not this box's jobs.
USER_UNITS = Path.home() / ".config" / "systemd" / "user"
#: The drop-in a settable timer's panel settings are written to, in `<timer>.d/` under USER_UNITS.
PANEL_DROPIN = "50-hai-panel.conf"
#: A path that never exists: as a timer's condition, systemd skips every start of it, so
#: install.sh's and `pronis`'s `enable --now` leave a timer the owner switched off alone.
OFF_CONDITION = "/hai-panel-switched-this-timer-off"
#: The periods the panel offers a timer whose `every` the manifest names, as the
#: `OnCalendar=` each becomes; only ones that divide an hour or a day, so a period
#: lands on the same marks every day.
TIMER_EVERY = {"5m": "*:0/5", "10m": "*:0/10", "15m": "*:0/15", "30m": "*:0/30", "1h": "hourly",
               "2h": "0/2:00", "3h": "0/3:00", "6h": "0/6:00", "12h": "0/12:00", "1d": "daily"}


#: `runner.py`'s run record (`JOB_RUNS`): the `running` line carries the child's pid and argv.
JOB_RUNS = Path.home() / ".local" / "state" / "pronis" / "jobs" / "runs.jsonl"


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


def stop(job_id: object, runs: str | Path | None = None, jobs_toml: str | None = None) -> None:
    """End a job's running child, and its own children, with SIGTERM. The runner sees the exit
    and records the run as failed; its next pass offers the job again by its own
    gates and cadence floor, so a stop is not a disable. A timer job's service is stopped
    through systemd instead, which starts it again at the timer's next fire."""
    if jobs_toml is not None and isinstance(job_id, str):
        service = _timer_service(_manifest(Path(jobs_toml).expanduser()), job_id, start=False)
        if service:
            _systemctl("stop", "--no-block", service)
            return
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
    `PRONIS_RUNNER_CLI` replaces the whole argv (a test's stand-in), as `PRONIS_CODER_CLI` does."""
    manifest = Path(jobs_toml).expanduser()
    table = _manifest(manifest)
    if not isinstance(job_id, str) or job_id not in table:
        raise JobsError(f"no job {job_id!r} in {manifest.name}")
    service = _timer_service(table, job_id, start=True)
    if service:
        # systemd runs it as it does on the timer; --no-block, or a sync holds the socket's thread.
        _systemctl("start", "--no-block", service)
        return
    if job_id in running(runs):
        raise JobsError(f"{job_id} is already running")
    argv = shlex.split(read_env("PRONIS_RUNNER_CLI") or "")
    if not argv:
        base = dreamfile.composition_root(manifest)
        if base is None:
            raise JobsError("cannot run a job from an untrusted jobs manifest")
        argv = [str(base / "EvolveJarvis/.venv/bin/python"), str(base / "background/runner.py")]
    if read_env("PRONIS_RUNNER_CLI") is None and shutil.which("systemd-run"):
        # Its own unit, as pronis-scheduler's runs are: a child of this process would
        # die with pronis-surface.service's cgroup, which git_sync restarts on every commit.
        argv = ["systemd-run", "--user", "--collect", "--quiet", f"--unit=pronis-job-{job_id}", *argv]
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
        status = json.loads((dreamfile.state_of(jobs_path) / STATUS_STORE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {}
    if not isinstance(status, dict):
        status = {}
    rows, timers = [], []
    live = running(runs)
    tracked = _tracked(jobs_path)
    named = _named_timers(manifest, tracked)
    systemd = _systemd_timers([*named, SCHEDULER_TIMER])
    for job_id, spec in manifest.items():
        if isinstance(spec.get("timer"), str):
            if job_id != "observe" and _reserved(manifest, spec["timer"], systemd):
                continue
            timers.append(_timer_row(job_id, spec, systemd, own=job_id not in tracked))
            continue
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
            # What `change` waits for on a job with its own change check (runner `change_check`).
            "change_help": spec["change_help"] if isinstance(spec.get("change_help"), str) else "",
            "model": spec.get("model") if isinstance(spec.get("model"), str) else None,
            # Absent (None) for a job that reads no folder; "" for one not set on this box.
            "folder": _folder(spec),
            # The same for a job that reads a count (`count` in the manifest), as typed.
            "count": _env_setting(spec, "count"),
            # What the panel writes around that number; None leaves its words for messages read.
            "count_words": _count_words(spec),
            # What the job does that cannot be taken back, which a first press shows ("{count}" is
            # its number); a second press switches it on or runs it.
            "warns": spec["warns"] if isinstance(spec.get("warns"), str) else "",
            "status": seen.get("status"),
            "at": seen.get("at"),
            "ran_at": seen.get("ran_at"),
            # Set only while the job's child is alive: `{run, since, pid}`.
            "running": live.get(job_id),
            # The file this job is steered by, if the library carries one.
            "config": library.job_config(job_id),
            # Set for a job added on this box: what it runs, which the panel can edit or remove.
            "own": _own_view(spec) if job_id not in tracked else None,
        })
    # Stable, matching runner.load_jobs: manifest order decides between equals.
    rows.sort(key=lambda row: -row["priority"])
    return {
        "gates": list(GATES),
        "tiers": _tiers(jobs_path),
        "jobs": rows,
        # Run by systemd on their own timers, in manifest order: no rank, no gates.
        "timers": timers,
        # The periods a settable timer's picker offers, shortest first.
        "timer_every": list(TIMER_EVERY),
        # Installed timers no job names (None: systemd did not answer, so nothing is known).
        "unlisted": _unlisted(manifest, named, systemd),
        # This user's crontab lines, which no job can name: each runs outside the panel
        # ([] for no crontab, None when it could not be read).
        "cron": _cron(),
        "scheduler": (systemd or {}).get(SCHEDULER_TIMER),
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
    # Even a dream-only change returns the jobs panel. Check it before either write.
    manifest = _manifest(jobs_path)
    todo: list[tuple[str, str, object]] = []
    knob_edits: list[tuple[str, object]] = []

    job = change.get("job")
    if job is not None:
        if not isinstance(job, str) or job not in manifest:
            raise JobsError(f"no job {job!r} in {jobs_path.name}")
        if isinstance(manifest[job].get("timer"), str):
            return _save_timer(jobs_toml, dream_toml, job, change, runs)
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
            # says it reads PRONIS_JOB_MODEL, and a pick it ignores would be a lie.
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
        ranked = [j for j, spec in manifest.items() if not isinstance(spec.get("timer"), str)]
        order = change["order"]
        if (not isinstance(order, list) or sorted(order, key=str) != sorted(ranked)
                or len(ranked) > PRIORITY_RANGE[1]):
            raise JobsError("order lists every job the runner starts, once")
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


def _save_timer(jobs_toml: str, dream_toml: str, job: str, change: dict,
                runs: str | Path | None) -> dict:
    """On/off and the period of a timer job whose shipped entry names `every` (git sync).

    The setting lands in `jobs.local.toml` like any job's, and takes effect as a systemd
    drop-in beside the timer (`PANEL_DROPIN`): off is a condition that is never met, so
    an `enable --now` from install.sh or `pronis` starts nothing; a period other than the
    shipped one replaces the timer's `OnCalendar=`. Other timers are the owner's own
    units, switched with `systemctl --user`.
    """
    jobs_path = Path(jobs_toml).expanduser()
    # An addon may have replaced the shipped row with a settable timer. The
    # effective owner, not that override, decides whether the panel may edit it.
    manifest = _manifest(jobs_path)
    shipped = _tracked(jobs_path).get(job) or {}
    if manifest[job].get("observer_phase") or not isinstance(shipped.get("every"), str):
        raise JobsError(f"{job} runs on its own systemd timer: change it with systemctl --user")
    if manifest.get("observe", {}).get("observer_phase"):
        _other_service(manifest, manifest[job]["timer"])
    if set(change) - {"job", "enabled", "every"} or not set(change) - {"job"}:
        raise JobsError(f"{job} runs on its own timer: only on or off and how often are set here")
    todo: list[tuple[str, str, object]] = []
    if "enabled" in change:
        if not isinstance(change["enabled"], bool):
            raise JobsError("enabled is true or false")
        # On is the shipped state, so it clears the key rather than writing it.
        todo.append((f"jobs.{job}", "enabled", None if change["enabled"] else False))
    if "every" in change:
        if change["every"] not in TIMER_EVERY:
            raise JobsError(f"every is one of {', '.join(TIMER_EVERY)}")
        todo.append((f"jobs.{job}", "every", None if change["every"] == shipped["every"] else change["every"]))
    dreamfile.write_many(jobs_path, todo)
    spec = _manifest(jobs_path)[job]
    every = spec.get("every")
    _apply_timer(spec["timer"], spec.get("enabled", True) is not False,
                 every if every != shipped["every"] else None)
    return read(jobs_toml, dream_toml, runs)


def _apply_timer(timer: str, on: bool, every: str | None) -> None:
    """Write (or remove) the panel's drop-in for `timer`, then have systemd act on it."""
    folder = USER_UNITS / f"{timer}.d"
    path = folder / PANEL_DROPIN
    lines = []
    if not on:
        lines += ["[Unit]", f"ConditionPathExists={OFF_CONDITION}"]
    if every in TIMER_EVERY:
        # The shipped timer's jitter (30 min) longer than the period would push each run past the
        # next mark and skip it; half the period still spreads boxes apart.
        jitter = min(int(every[:-1]) * {"m": 60, "h": 3600, "d": 86400}[every[-1]] // 2, 1800)
        lines += ["[Timer]", "OnCalendar=", f"OnCalendar={TIMER_EVERY[every]}", f"RandomizedDelaySec={jitter}s"]
    if lines:
        folder.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text("# Written by the cockpit's Background panel from jobs.local.toml; set it there.\n"
                       + "\n".join(lines) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    else:
        path.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            folder.rmdir()  # only when empty: another drop-in there is not the panel's
    _systemctl("daemon-reload")
    if on:
        _systemctl("enable", timer)
        _systemctl("restart", timer)  # recomputes the next fire from the new period
    else:
        _systemctl("stop", timer)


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


def needing(jobs_toml: str, model: str) -> list[str]:
    """What would break without the box model `model` (`box/<name>/<id>`): each tier of
    `tiers.toml` that names it, and each enabled job that runs on it, by its `model` (the
    model itself, or one of those tiers) or by a variable set to it (`LLM_MODEL`)."""
    jobs_path = Path(jobs_toml).expanduser()
    try:
        raw = tomllib.loads(jobs_path.with_name(TIERS_FILE).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise JobsError(f"can't read {TIERS_FILE}: {exc}") from exc
    tiers = [name for name, spec in (raw.get("tiers") or {}).items()
             if isinstance(spec, dict) and spec.get("model") == f"hai/{model}"]
    names = {model, f"hai/{model}", *tiers}
    try:
        manifest = _manifest(jobs_path)
    except (dreamfile.DreamFileError, tomllib.TOMLDecodeError) as exc:
        raise JobsError(f"can't read the jobs: {exc}") from exc
    jobs = []
    for job_id, spec in manifest.items():
        env = spec.get("env") if isinstance(spec.get("env"), dict) else {}
        if spec.get("enabled", True) is not False and (
                spec.get("model") in names or any(v in names for v in env.values())):
            jobs.append(job_id)
    return [*(f"tier {t}" for t in tiers), *(f"job {j}" for j in jobs)]


def _gates_table(doc: dict) -> dict:
    gates = doc.get("operator", {}).get("gates", {})
    return gates if isinstance(gates, dict) else {}


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise JobsError(f"can't read {path}: {exc}") from exc


def _manifest(path: Path) -> dict:
    """`[jobs]` as `runner.load_jobs` reads it: the tracked file, the enabled addons'
    jobs files, then this machine's overlay. An overlay entry for a job none of them
    has is dropped (it would be a job with no repo or entrypoint), unless it is a job
    added on this box, which carries what it runs."""
    _text(path)  # unreadable: JobsError
    return dreamfile.load_jobs_table(path)


def enabled(jobs_toml: str, job_id: str) -> bool:
    """False only when this box switched the job off; a job no file lists (its addon off)
    or a file that cannot be read says on, as before the check. A broken observer
    policy must never read as permission to run observe."""
    try:
        spec = dreamfile.load_jobs_table(jobs_toml, project_observer=job_id == "observe").get(job_id)
    except dreamfile.ObserverPolicyError:
        return False
    except (JobsError, OSError, ValueError):
        return True
    return not isinstance(spec, dict) or spec.get("enabled", True) is not False


def _tracked(path: Path) -> dict:
    """The jobs that ship: the tracked file's and the enabled addons'."""
    _text(path)  # unreadable: JobsError
    return dreamfile.tracked_jobs(path)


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


def _count_words(spec: dict) -> dict[str, str] | None:
    """The manifest's `count_words`, its text values only."""
    words = spec.get("count_words")
    if not isinstance(words, dict):
        return None
    return {k: words[k] for k in ("before", "after", "default", "help") if isinstance(words.get(k), str)}


def _priority(raw: object) -> int:
    """A rank the manifest may have been hand-edited to anything: read the same
    way `runner.load_jobs` does, and anything else as the default 0 — the panel
    reports what the file says, it does not refuse to draw over a typo."""
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def add(jobs_toml: str, job: object, replace: bool = False) -> None:
    """Add a job to this box's overlay, or with `replace` rewrite one added here before.

    `job` is `{"id", "description"?, and one of "command" | "prompt" (+ "model",
    "edits"?) | "timer", then "workdir"?, "min_interval"?, "start"?, "gates"?,
    "enabled"?}`. Everything is checked before the file is touched; a job the
    tracked manifest ships can be switched and tuned with `save` but never
    replaced or removed. A timer must be one `unlisted` names right now.
    """
    if not isinstance(job, dict):
        raise JobsError("a job is an object")
    jobs_path = Path(jobs_toml).expanduser()
    job_id = job.get("id")
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        raise JobsError("a job's name is lowercase letters, digits and dashes, up to 40, such as deploy-site")
    manifest, tracked = _manifest(jobs_path), _tracked(jobs_path)
    if job_id in tracked:
        raise JobsError(f"{job_id} ships with {NAME}: pick another name")
    if job_id in manifest and not replace:
        raise JobsError(f"there is already a job named {job_id}")
    if replace and job_id not in manifest:
        raise JobsError(f"no job {job_id} added on this machine to change")
    kinds = [k for k in ("command", "prompt", "timer") if job.get(k) not in (None, "")]
    if len(kinds) != 1:
        raise JobsError("a job runs exactly one of: a command, a prompt, a timer")
    kind = kinds[0]
    spec: dict[str, object] = {}
    description = job.get("description") or ""
    if not isinstance(description, str) or len(description) > DESCRIPTION_MAX or not _plain(description):
        raise JobsError(f"the description is plain text up to {DESCRIPTION_MAX} characters")
    if description:
        spec["description"] = description
    if kind == "timer":
        timer = job["timer"]
        if not isinstance(timer, str) or not _TIMER.fullmatch(timer):
            raise JobsError("a timer is a systemd unit name ending in .timer")
        named = _named_timers(manifest, tracked)
        unlisted = _unlisted(manifest, named, _systemd_timers([timer]))
        if unlisted is None:
            raise JobsError("systemd did not answer: cannot check the timer")
        found = next((u for u in unlisted if u["timer"] == timer), None)
        if found is None:
            raise JobsError(f"{timer} is not an installed timer missing from this list")
        spec.update(timer=timer, trigger="timer")
        if not description and found["description"]:
            spec["description"] = found["description"]
    else:
        text = job[kind]
        limit = COMMAND_MAX if kind == "command" else PROMPT_MAX
        if not isinstance(text, str) or not text.strip() or len(text) > limit or not _plain(text):
            raise JobsError(f"the {kind} is plain text up to {limit} characters")
        spec[kind] = text.strip()
        spec["trigger"] = "idle"
        if kind == "prompt":
            tier = job.get("model")
            if not isinstance(tier, str) or not (tier in _tiers(jobs_path) or _BOX_MODEL.fullmatch(tier)):
                raise JobsError(f"a prompt job runs on a model: a tier out of {TIERS_FILE} or one on your box")
            spec["model"] = tier
            if job.get("edits") is True:
                spec["edits"] = True
        workdir = job.get("workdir") or ""
        if workdir:
            if not isinstance(workdir, str) or not workdir.isprintable() or not Path(workdir).expanduser().is_absolute():
                raise JobsError("the folder is a full path, such as ~/Documents/GitHub/site")
            if not Path(workdir).expanduser().is_dir():
                raise JobsError(f"no folder at {workdir} on this machine")
            spec["workdir"] = workdir
        floor = job.get("min_interval") or ""
        if floor:
            if not isinstance(floor, str) or not _INTERVAL.fullmatch(floor):
                raise JobsError("every is one whole number and a unit: 30m, 12h, 1d")
            spec["min_interval"] = floor
        at = job.get("start") or ""
        if at:
            if not isinstance(at, str) or not _START.fullmatch(at):
                raise JobsError("from is a local time of day as HH:MM, e.g. 13:00")
            spec["start"] = at
        gates = job.get("gates") or []
        if not isinstance(gates, list) or any(g not in GATES for g in gates):
            raise JobsError(f"gates are a list drawn from {GATES}")
        spec["gates"] = [g for g in GATES if g in gates]
        if "enabled" in job:
            if not isinstance(job["enabled"], bool):
                raise JobsError("enabled is true or false")
            spec["enabled"] = job["enabled"]
    if replace:
        # A rank set in the panel survives an edit; everything else is the form's.
        kept = manifest[job_id].get("priority")
        if isinstance(kept, int) and not isinstance(kept, bool):
            spec["priority"] = kept
        dreamfile.drop_table(jobs_path, f"jobs.{job_id}")
    dreamfile.write_many(jobs_path, [(f"jobs.{job_id}", key, value) for key, value in spec.items()])


def remove(jobs_toml: str, job_id: object) -> None:
    """Delete a job added on this box, whole. A shipped job is switched off instead."""
    jobs_path = Path(jobs_toml).expanduser()
    if not isinstance(job_id, str) or job_id not in _manifest(jobs_path):
        raise JobsError(f"no job {job_id!r}")
    if job_id in _tracked(jobs_path):
        raise JobsError(f"{job_id} ships with {NAME}: switch it off instead")
    dreamfile.drop_table(jobs_path, f"jobs.{job_id}")


def _plain(text: str) -> bool:
    """Printable text with line breaks and tabs: no other control character, which a
    TOML string, a notice or a terminal would each read differently."""
    return all(ch in "\n\t" or ch.isprintable() for ch in text)


def _own_view(spec: dict) -> dict:
    """What the panel's form needs to edit a job added on this box."""
    return {
        "kind": "command" if isinstance(spec.get("command"), str) else "prompt",
        "command": spec.get("command") if isinstance(spec.get("command"), str) else "",
        "prompt": spec.get("prompt") if isinstance(spec.get("prompt"), str) else "",
        "workdir": spec.get("workdir") if isinstance(spec.get("workdir"), str) else "",
        "edits": spec.get("edits") is True,
    }


def _observer_unit(name: str, props: dict) -> bool:
    # A local job may name the timer directly, use a systemd alias or point
    # another timer at the very same service.
    return (dreamfile.OBSERVER_TIMER in (name, props.get("Id"))
            or props.get("Unit") == "pronis-observe.service")


def _other_service(manifest: dict, timer: str) -> str:
    """Resolve once at click time; only observe can control the adopted service."""
    props = _show([timer], ("Unit",)).get(timer, {}) if _TIMER.fullmatch(timer) else {}
    if manifest.get("observe", {}).get("observer_phase") and _observer_unit(timer, props):
        raise JobsError("use the observe job for this timer")
    if not props.get("Unit"):
        raise JobsError(f"systemd does not know {timer}")
    return props["Unit"]


def _observer_error(timer: dict, service: dict) -> str:
    if timer.get("LoadState") != "loaded":
        return f"off: timer {timer.get('LoadState') or 'unavailable'}"
    if timer.get("Unit") != "pronis-observe.service":
        return "off: unexpected service"
    if service.get("LoadState") != "loaded":
        return f"off: service {service.get('LoadState') or 'unavailable'}"
    return ""


def _timer_service(manifest: dict, job_id: str, *, start: bool) -> str | None:
    spec = manifest.get(job_id, {})
    timer = spec.get("timer")
    if not isinstance(timer, str):
        return None
    if job_id == "observe" and spec.get("observer_phase"):
        if start and spec.get("off"):
            raise JobsError(spec["off"])
        # Recheck at click time. A local Unit= edit must not redirect either action.
        units = _show([timer, "pronis-observe.service"])
        problem = _observer_error(units.get(timer, {}), units.get("pronis-observe.service", {}))
        if problem:
            raise JobsError(problem)
        return "pronis-observe.service"
    return _other_service(manifest, timer)


def _systemctl(*args: str) -> str:
    """`systemctl --user`, the one seam the suite replaces. A failure is a JobsError."""
    try:
        done = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True,  # noqa: S603, S607
                              timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise JobsError(f"systemctl did not answer: {exc}") from exc
    if done.returncode:
        raise JobsError(f"systemctl {args[0]} failed: {done.stderr.strip() or done.returncode}")
    return done.stdout


_SHOW = ("Id", "LoadState", "Description", "FragmentPath", "UnitFileState", "ActiveState", "Unit",
         "Result", "ExecMainStartTimestamp", "ExecMainExitTimestamp", "ExecMainStatus")


def _show(units: list[str], props: tuple[str, ...] = _SHOW) -> dict[str, dict[str, str]]:
    """`systemctl show` of several units at once, as {unit: {property: value}}; times as `@<unix>`."""
    if not units:
        return {}
    out: dict[str, dict[str, str]] = {}
    text = _systemctl("show", "--timestamp=unix", "-p", ",".join(("Id", *props)), "--", *units)
    for block, unit in zip(text.split("\n\n"), units, strict=False):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        out[unit] = fields
    return out


def _systemd_timers(also: list[str]) -> dict[str, dict] | None:
    """Every user timer systemd lists plus `also`, each with its fire times, where its
    unit file lives and how its service last ended. None when systemd cannot be asked
    (a box without it, the sandbox): the panel then says so rather than guessing."""
    try:
        listed = json.loads(_systemctl("list-timers", "--all", "--output=json") or "[]")
        names = sorted({row["unit"] for row in listed if isinstance(row, dict) and "unit" in row} | set(also))
        timers = _show(names)
        services = _show(sorted({t.get("Unit") for t in timers.values() if t.get("Unit")}))
    except (JobsError, ValueError, TypeError):
        return None
    times = {row.get("unit"): row for row in listed if isinstance(row, dict)}
    # A name in `also` that is an alias (a root timer's old name, once setup has run) is listed by
    # systemd under its unit's own name: its times are read there, and that name is not a second timer.
    aliased = {unit.get("Id") for name, unit in timers.items() if name in also and unit.get("Id") != name}
    out = {}
    for name, unit in timers.items():
        if unit.get("LoadState") == "not-found" or not unit.get("Id") or (name in aliased and name not in also):
            continue
        service = services.get(unit.get("Unit") or "", {})
        row = times.get(name) or times.get(unit.get("Id"), {})
        out[name] = {
            "timer": name,
            "service": unit.get("Unit") or "",
            "description": unit.get("Description") or "",
            "path": unit.get("FragmentPath") or "",
            # "active" while the timer is armed; "inactive" when stopped or never enabled.
            "armed": unit.get("ActiveState") == "active",
            "file_state": unit.get("UnitFileState") or "unknown",
            "observer_unit": _observer_unit(name, unit),
            "unit_error": _observer_error(unit, service) if name == dreamfile.OBSERVER_TIMER else "",
            "last": _usec(row.get("last")),
            "next": _usec(row.get("next")),
            # How the service's last run ended: "success", "exit-code", "timeout", ...
            "result": service.get("Result") or "",
            "running": service.get("ActiveState") in ("active", "activating", "reloading"),
            "since": _unix(service.get("ExecMainStartTimestamp")),
            "ended": _unix(service.get("ExecMainExitTimestamp")),
        }
    return out


def _usec(raw: object) -> str | None:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return _iso(raw / 1e6)
    return None


def _unix(raw: str | None) -> str | None:
    if raw and raw.startswith("@") and raw[1:].isdigit() and int(raw[1:]):
        return _iso(int(raw[1:]))
    return None


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def _timer_row(job_id: str, spec: dict, systemd: dict | None, *, own: bool) -> dict:
    found = (systemd or {}).get(spec["timer"])
    problem = (found or {}).get("unit_error") if spec.get("observer_phase") else None
    if problem and found:
        found = {**found, "running": False}  # no Stop for another service
    return {
        "id": job_id,
        "timer": spec["timer"],
        "description": spec["description"] if isinstance(spec.get("description"), str) else "",
        # None: systemd was not asked or does not know the timer on this box.
        "systemd": found,
        "off": (spec.get("off") or problem) if spec.get("observer_phase") else None,
        "observer_phase": spec.get("observer_phase"),
        "known": systemd is not None,
        "own": own,
        # Set only for a timer the panel may switch and re-time (`every` in the shipped
        # entry, git sync): its on/off and period as this box's overlay has them.
        "enabled": spec.get("enabled", True) is not False if isinstance(spec.get("every"), str) else None,
        "every": spec["every"] if isinstance(spec.get("every"), str) else None,
    }


def _named_timers(manifest: dict, tracked: dict) -> list[str]:
    named = [s["timer"] for s in manifest.values() if isinstance(s.get("timer"), str)]
    # The installer links the observer timer before the owner opts in. Do not
    # offer it as an unrelated job with a second set of controls.
    if tracked.get("observe", {}).get("independent_timer") == dreamfile.OBSERVER_TIMER:
        named.append(dreamfile.OBSERVER_TIMER)
    return named


def _reserved(manifest: dict, timer: str, systemd: dict | None) -> bool:
    """Leave pre-existing aliases on disk, but offer just one row after adoption."""
    info = (systemd or {}).get(timer, {})
    return bool(manifest.get("observe", {}).get("observer_phase")
                and (timer == dreamfile.OBSERVER_TIMER or info.get("observer_unit")))


def _unlisted(manifest: dict, named: list[str], systemd: dict | None) -> list[dict] | None:
    """Timers installed for this user (unit file under `~/.config/systemd/user`, a link
    into a checkout included) that no job shows, the scheduler's own excepted."""
    if systemd is None:
        return None
    home = str(USER_UNITS) + "/"
    return [{"timer": name, "description": info["description"], "next": info["next"]}
            for name, info in sorted(systemd.items())
            if name not in named and name != SCHEDULER_TIMER and info["path"].startswith(home)
            and not _reserved(manifest, name, systemd)]


def _crontab() -> str | None:
    """`crontab -l`, the seam the suite replaces: its text, "" for a user with no crontab
    or a box without cron, None when it did not answer."""
    if not shutil.which("crontab"):
        return ""
    try:
        done = subprocess.run(["crontab", "-l"], capture_output=True, text=True,  # noqa: S603, S607
                              timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode == 0:
        return done.stdout
    # cronie and Debian's cron both say "no crontab for <user>" and exit 1.
    return "" if "no crontab" in done.stderr else None


def _cron() -> list[dict] | None:
    """Each scheduled line of this user's crontab as `{schedule, command}`; comments,
    blank lines and variable settings (`MAILTO=...`) are not jobs."""
    text = _crontab()
    if text is None:
        return None
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("@"):
            parts = line.split(None, 1)
            fields = 1
        else:
            parts = line.split(None, 5)
            fields = 5
            if re.match(r"[A-Za-z_][A-Za-z0-9_]*\s*=", line):
                continue
        if len(parts) == fields + 1:
            out.append({"schedule": " ".join(parts[:fields]), "command": parts[fields]})
    return out


def main(argv: list[str] | None = None) -> int:
    """The command line: the panel's Add, for a terminal or an agent working for the owner."""
    import argparse

    from .config import DEFAULT_JOBS_TOML

    parser = argparse.ArgumentParser(prog="python -m surface.jobs",
                                     description="Add, remove or list this machine's background jobs.")
    parser.add_argument("--jobs-toml", default=read_env("PRONIS_SURFACE_JOBS_TOML", DEFAULT_JOBS_TOML),
                        help="standalone TOML is data only; addons and observer policy require the installed, enclosing or PRONIS_OS_ROOT composition")
    verbs = parser.add_subparsers(dest="verb", required=True)
    for verb in ("add", "edit"):
        one = verbs.add_parser(verb, help=f"{verb} a job that runs on this machine only")
        one.add_argument("id", help="the job's name: lowercase letters, digits, dashes")
        what = one.add_mutually_exclusive_group(required=True)
        what.add_argument("--command", help="a shell command (run by /bin/sh -c)")
        what.add_argument("--prompt", help="a prompt for a model; needs --model")
        what.add_argument("--timer", help="an installed systemd timer to show (see `unlisted`)")
        one.add_argument("--model", help="the tier a prompt runs on (background/tiers.toml)")
        one.add_argument("--edits", action="store_true", help="a prompt job may change files in its folder")
        one.add_argument("--folder", dest="workdir", help="where it runs; the home folder when left out")
        one.add_argument("--every", dest="min_interval", help="at most once per: 30m, 12h, 1d")
        one.add_argument("--from", dest="start", help="not before this local time: 13:00")
        one.add_argument("--gate", dest="gates", action="append", choices=GATES, default=[],
                         help="wait for this gate (repeatable)")
        one.add_argument("--description", help="what it does, shown on the panel")
        one.add_argument("--off", action="store_true", help="add it switched off")
    rm = verbs.add_parser("remove", help="remove a job added on this machine")
    rm.add_argument("id")
    verbs.add_parser("list", help="every job, as the panel reads it")
    verbs.add_parser("unlisted", help="installed timers no job shows, and crontab lines")
    args = parser.parse_args(argv)
    try:
        if args.verb in ("add", "edit"):
            job = {k: v for k, v in vars(args).items()
                   if k in ("id", "command", "prompt", "timer", "model", "workdir", "min_interval",
                            "start", "gates", "description") and v not in (None, "")}
            if args.edits:
                job["edits"] = True
            if args.off:
                job["enabled"] = False
            add(args.jobs_toml, job, replace=args.verb == "edit")
            print(f"{args.id}: saved to {dreamfile.local_of(args.jobs_toml)}")
        elif args.verb == "remove":
            remove(args.jobs_toml, args.id)
            print(f"{args.id}: removed")
        else:
            dream = str(Path(args.jobs_toml).expanduser().with_name("dream.toml"))
            view = read(args.jobs_toml, dream)
            if args.verb == "unlisted":
                if view["unlisted"] is None:
                    print("systemd did not answer", file=sys.stderr)
                    return 1
                for row in view["unlisted"]:
                    print(f"{row['timer']}\t{row['description']}")
                if view["cron"] is None:
                    print("crontab -l did not answer", file=sys.stderr)
                    return 1
                for row in view["cron"]:
                    print(f"cron {row['schedule']}\t{row['command']}")
            else:
                for row in view["jobs"]:
                    print(f"{row['id']}\t{'on' if row['enabled'] else 'off'}\t{row['status'] or '-'}")
                for row in view["timers"]:
                    info = row["systemd"] or {}
                    print(f"{row['id']}\ttimer {row['timer']}\t{info.get('result') or '-'}")
    except JobsError as err:
        print(err, file=sys.stderr)
        return 1
    return 0


__all__ = ["COUNT_RANGE", "DREAM_KNOBS", "GATES", "PRIORITY_RANGE", "JobsError", "add", "read", "remove",
           "running", "save", "set_key", "start", "stop"]


if __name__ == "__main__":
    raise SystemExit(main())
