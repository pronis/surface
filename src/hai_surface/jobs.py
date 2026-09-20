"""The background jobs, read for the cockpit and edited in place.

hai-os's `background/jobs.toml` is the runner's manifest and `dream.toml`'s
`[operator.gates]` holds the gates every job shares. Both are hand-authored and
mostly comments, so — like `dial.py` — a save rewrites only the key the owner
changed and leaves every other line on disk alone. `runner.py` reads both fresh
on every timer pass, so a save takes effect on the next pass with nothing to
restart.

What the page may change is a fixed list, validated here: whether a job is on,
which gates it waits for, its cadence floor, its priority, and the dream tick's
own numbers.
`repo` and `entrypoint` are deliberately not on it: whoever can set those
chooses what the scheduler executes. `cost_ceiling_usd` and `dial` belong to
the trust panel (`dial.py`), not to this one.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

#: Must match `background/runner.py`'s `check_job_gates` names. Restated rather
#: than imported, for the reason `dial.py` gives for its own copy.
GATES = ("afk", "change", "battery", "signed-in", "soft-budget")

#: `runner.parse_duration`'s shape: one integer, one unit.
_INTERVAL = re.compile(r"^[1-9]\d*[smhd]$")

#: How far a job's rank may be moved from the default 0. A rank is only ever
#: compared with another rank, so the range exists to keep a fat-fingered
#: number readable in the file, not to mean anything by itself.
PRIORITY_RANGE = (-99, 99)

#: `[operator.gates]` numbers the page may set, with the range that keeps a
#: typo from parking the loop: name -> (type, low, high).
DREAM_KNOBS: dict[str, tuple[type, float, float]] = {
    "afk_minutes": (float, 1, 1440),
    "spec_search_every_k": (int, 1, 1000),
    "wrap_timeout_s": (float, 1, 3600),
}

#: Written by `runner.py` beside the manifest on every pass.
STATUS_STORE = "jobs_status.json"


class JobsError(ValueError):
    """A change the manifest cannot take, or a file that cannot be edited."""


def read(jobs_toml: str, dream_toml: str) -> dict:
    """Every job in running order, its last pass, and the dream tick's numbers.

    Running order is `runner.load_jobs`'s: highest `priority` first, manifest
    order within a priority. The panel lists jobs in the order the runner
    offers them a turn, so the list itself is the ranking.
    """
    jobs_path = Path(jobs_toml).expanduser()
    manifest = tomllib.loads(_text(jobs_path)).get("jobs") or {}
    gates = _gates_table(tomllib.loads(_text(Path(dream_toml).expanduser())))
    try:
        status = json.loads(jobs_path.with_name(STATUS_STORE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {}
    if not isinstance(status, dict):
        status = {}
    rows = []
    for job_id, spec in manifest.items():
        seen = status.get(job_id) if isinstance(status.get(job_id), dict) else {}
        rows.append({
            "id": job_id,
            "trigger": spec.get("trigger"),
            "enabled": spec.get("enabled", True) is not False,
            "gates": [g for g in spec.get("gates") or [] if isinstance(g, str)],
            "min_interval": spec.get("min_interval") or "",
            "priority": _priority(spec.get("priority")),
            "status": seen.get("status"),
            "at": seen.get("at"),
            "ran_at": seen.get("ran_at"),
        })
    # Stable, matching runner.load_jobs: manifest order decides between equals.
    rows.sort(key=lambda row: -row["priority"])
    return {
        "gates": list(GATES),
        "jobs": rows,
        "dream": {"dial": gates.get("dial"), **{k: gates.get(k) for k in DREAM_KNOBS}},
    }


def save(jobs_toml: str, dream_toml: str, change: object) -> dict:
    """Apply one change from the page, then answer with `read()`'s view of disk.

    `change` is `{"job": id, "enabled"?, "gates"?, "min_interval"?,
    "priority"?}` or
    `{"dream": {knob: number}}`. Everything is validated before either file is
    touched, so a refused change writes nothing at all.
    """
    if not isinstance(change, dict):
        raise JobsError("a change is an object")
    jobs_path = Path(jobs_toml).expanduser()
    dream_path = Path(dream_toml).expanduser()
    edits: dict[Path, list[tuple[str, str, object]]] = {}

    job = change.get("job")
    if job is not None:
        manifest = tomllib.loads(_text(jobs_path)).get("jobs") or {}
        if not isinstance(job, str) or job not in manifest:
            raise JobsError(f"no job {job!r} in {jobs_path.name}")
        table = f"jobs.{job}"
        todo = edits.setdefault(jobs_path, [])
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
            elif isinstance(floor, str) and _INTERVAL.match(floor):
                todo.append((table, "min_interval", floor))
            else:
                raise JobsError("min_interval is one whole number and a unit: 30m, 12h, 7d")
        if "priority" in change:
            rank = change["priority"]
            low, high = PRIORITY_RANGE
            # bool is an int to Python; a checkbox value is never a rank.
            if isinstance(rank, bool) or not isinstance(rank, int) or not low <= rank <= high:
                raise JobsError(f"priority is a whole number from {low} to {high}")
            todo.append((table, "priority", rank))

    knobs = change.get("dream")
    if knobs is not None:
        if not isinstance(knobs, dict) or any(k not in DREAM_KNOBS for k in knobs):
            raise JobsError(f"dream settings are drawn from {tuple(DREAM_KNOBS)}")
        todo = edits.setdefault(dream_path, [])
        for key, raw in knobs.items():
            kind, low, high = DREAM_KNOBS[key]
            # bool is an int to Python; a checkbox value is never a number here.
            if isinstance(raw, bool) or not isinstance(raw, int | float) or not low <= raw <= high:
                raise JobsError(f"{key} is a number from {low:g} to {high:g}")
            if kind is int and raw != int(raw):
                raise JobsError(f"{key} is a whole number")
            todo.append(("operator.gates", key, kind(raw)))

    if not any(edits.values()):
        raise JobsError("nothing to change")
    for path, todo in edits.items():
        text = _text(path)
        for table, key, value in todo:
            text = set_key(text, table, key, value)
        _save(path, text)
    return read(jobs_toml, dream_toml)


def set_key(text: str, table: str, key: str, value: object) -> str:
    """Set (or with None, remove) one `key = value` line inside `[table]`.

    Only that line changes; a key the table lacks is written straight under
    its header. The result is parsed back and compared, so a file whose shape
    this cannot edit safely — a value spread over several lines — is refused
    rather than written half-changed.
    """
    header = re.search(rf"^\[{re.escape(table)}\][ \t]*$", text, re.MULTILINE)
    if header is None:
        raise JobsError(f"no [{table}] table to edit")
    start = header.end() + 1
    following = re.compile(r"^\[", re.MULTILINE).search(text, start)
    end = following.start() if following else len(text)
    body = text[start:end]
    line = re.compile(rf"^{re.escape(key)}[ \t]*=.*(?:\n|$)", re.MULTILINE)
    rendered = "" if value is None else f"{key} = {_toml(value)}\n"
    if line.search(body):
        body = line.sub(lambda _: rendered, body, count=1)
    elif value is not None:
        body = rendered + body
    edited = text[:start] + body + text[end:]

    try:
        node = tomllib.loads(edited)
        for part in table.split("."):
            node = node[part]
    except (tomllib.TOMLDecodeError, KeyError) as exc:
        raise JobsError(f"[{table}] {key} could not be edited in place: {exc}") from exc
    if node.get(key) != value:
        raise JobsError(f"[{table}] {key} could not be edited in place")
    return edited


def _toml(value: object) -> str:
    # Every value reaching here passed validation: a bool, a number, a string
    # matching _INTERVAL, or a list of GATES names. None of them need escaping,
    # and JSON's spelling of each is TOML's.
    return json.dumps(value)


def _gates_table(doc: dict) -> dict:
    gates = doc.get("operator", {}).get("gates", {})
    return gates if isinstance(gates, dict) else {}


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise JobsError(f"can't read {path}: {exc}") from exc


def _save(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _priority(raw: object) -> int:
    """A rank the manifest may have been hand-edited to anything: read the same
    way `runner.load_jobs` does, and anything else as the default 0 — the panel
    reports what the file says, it does not refuse to draw over a typo."""
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


__all__ = ["DREAM_KNOBS", "GATES", "PRIORITY_RANGE", "JobsError", "read", "save", "set_key"]
