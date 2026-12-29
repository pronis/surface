"""The composition's `dream.toml` and `jobs.toml`, read with the local overlay on top.

`dream.toml` is tracked: its gates, schedule and agent prompt ship with the
code, and its `dial` is the default a fresh box starts on. What the owner sets
from the cockpit (the dial, a level's caps, the dream knobs) is his, so it is
written to `dream.local.toml` beside it: gitignored, carried between his boxes
by Syncthing. Every reader merges the two, the local file winning key by key;
every cockpit write goes to the local file only (D.59).

`jobs.toml` takes the same shape (D.95), with one difference: its overlay,
`jobs.local.toml`, is per machine and Syncthing does not carry it. Where that
file and the runner's state are is the composition's `background/job_files.py`
to say (D.218): it is run from source here, so the two never disagree.

`background/trust.py`'s `load_dream` is the same merge for the composition's own
readers, restated rather than imported for the reason `dial.py` gives. So is
`load_jobs_table`, which also puts the enabled addons' jobs files between the
two (`addon_seam.py` reads them through the composition's `addons.py`).
"""

from __future__ import annotations

import json
import os
import re
import stat
import tomllib
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import ModuleType

from surface import addon_seam, statefile
from surface.pronis_env import env as read_env

#: What a job only this box's overlay names runs; `background/trust.py`'s `OWN_JOB_KEYS`.
OWN_JOB_KEYS = frozenset({"command", "prompt", "timer"})


class DreamFileError(ValueError):
    """A key the local file could not take in place."""


class ObserverPolicyError(DreamFileError):
    """A present observer policy failed: neither runner nor timer actions are safe."""


def local_of(dream_toml: str | Path) -> Path:
    path = Path(dream_toml).expanduser()
    places = _job_files(path)
    return places.settings(path) if places else path.with_name(path.stem + ".local.toml")


def state_of(jobs_toml: str | Path) -> Path:
    """The folder holding the runner's `jobs_*.json`."""
    path = Path(jobs_toml).expanduser()
    places = _job_files(path)
    return places.state(path) if places else path.parent


@contextmanager
def _editing(dream_toml: str | Path) -> Generator[Path]:
    """The overlay to read, change and write back, locked, and not moved elsewhere meanwhile."""
    path = Path(dream_toml).expanduser()
    places = _job_files(path)
    with ExitStack() as held:
        if places:
            try:
                held.enter_context(places.in_use(path))
            except OSError as exc:
                raise DreamFileError(f"nothing was saved, the job files cannot be locked: {exc}") from exc
        target = local_of(path)
        with statefile.locked(target):
            yield target


def merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def load(dream_toml: str | Path, base: dict | None = None) -> dict:
    """The tracked file (or `base`, already read) with the local one merged over it.

    The tracked file's OSError / TOMLDecodeError propagate: each caller already
    decides what an unreadable `dream.toml` means. An absent local file is the
    normal state of a box nobody has turned a knob on.
    """
    path = Path(dream_toml).expanduser()
    if base is None:
        base = tomllib.loads(path.read_text(encoding="utf-8"))
    try:
        local = tomllib.loads(local_of(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return base
    return merge(base, local)


def composition_root(jobs_toml: str | Path) -> Path | None:
    """A manifest chooses data, not code. Trust the installed, configured or enclosing composition."""
    path = Path(jobs_toml).expanduser().absolute()
    root = addon_seam.root_of(path)
    if path.parents[1].resolve() != root or path.resolve() != root / "background/jobs.toml":
        return None
    installed = Path.home() / ".local/share/pronis/root"
    configured = read_env("PRONIS_OS_ROOT")  # explicit composition override, as in library.root()
    if (root == installed.resolve() or (configured and root == Path(configured).resolve())
            or Path(__file__).resolve() == root / "surface/src/surface/dreamfile.py"):
        return root
    return None


def with_addon_jobs(jobs: dict, jobs_toml: str | Path) -> dict:
    """`jobs` plus each enabled addon's jobs file, as `trust._with_addon_jobs` merges them.

    An addon job whose id is taken is a `DreamFileError` unless that addon declares
    a `job` override for it. A seam that fails is an error too: dropping the addon
    jobs quietly would show a Background panel that is missing work.
    """
    root = composition_root(jobs_toml)
    if root is None:
        return dict(jobs)  # standalone TOML has no trusted addon seam
    try:
        found = addon_seam.contributions(root)
    except addon_seam.AddonSeamError as exc:
        raise DreamFileError(str(exc)) from exc
    out = dict(jobs)
    for file in found.get("jobs_files", []):
        owner = found["jobs_owner"][file]
        try:
            table = tomllib.loads(Path(file).read_text(encoding="utf-8")).get("jobs") or {}
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise DreamFileError(f"can't read {file}: {exc}") from exc
        for job_id, entry in table.items():
            if job_id in out and {"kind": "job", "id": job_id, "addon": owner} not in found["overrides"]:
                raise DreamFileError(f"{file}: job '{job_id}' is already defined; addon '{owner}' "
                                     f"must declare an override to replace it")
            out[job_id] = entry
    return out


def tracked_jobs(jobs_toml: str | Path) -> dict:
    """`[jobs]` of the tracked file and the addons' jobs files: every job that ships, none of this box's own."""
    path = Path(jobs_toml).expanduser()
    return with_addon_jobs(tomllib.loads(path.read_text(encoding="utf-8")).get("jobs") or {}, path)


OBSERVER_TIMER = "pronis-observe.timer"


def _observer_policy(path: Path) -> ModuleType | None:
    root = composition_root(path)
    if root is None:
        raise ValueError("untrusted jobs manifest")
    return _composition_module(root, "observe_timer")


def _job_files(path: Path) -> ModuleType | None:
    """The composition's `job_files.py`; None for another file, a standalone manifest or an older
    composition, whose files are beside the manifest."""
    if path.name != "jobs.toml" or (root := composition_root(path)) is None:
        return None
    try:
        return _composition_module(root, "job_files")
    except (Exception, SystemExit) as exc:
        raise DreamFileError(f"cannot run background/job_files.py: {exc}") from exc


def _composition_module(root: Path, name: str) -> ModuleType | None:
    """Load only the composition's source, never a job's repo, entrypoint or cached bytecode."""
    source = root / f"background/{name}.py"
    directory = os.open(source.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(source.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None  # older composition; import errors below are not absence
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a regular file")
        code = f.read()
    module = ModuleType(name)
    module.__file__ = str(source)
    exec(compile(code, source, "exec", dont_inherit=True), vars(module))
    return module


def _observer(path: Path, spec: dict) -> dict:
    """Check the merged job against the composition’s policy on every panel read and control action."""
    try:
        policy = _observer_policy(path)
        if policy is None:
            return spec
        phase = policy.phase()
        reason = policy.off_reason(spec)
        if phase not in ("legacy", "waiting", "trial", "verified", "blocked") or not isinstance(reason, str):
            raise ValueError("unexpected phase or off reason")
    except (Exception, SystemExit) as exc:
        raise ObserverPolicyError(f"cannot check background/observe_timer.py: {exc}") from exc
    if phase in ("legacy", "waiting"):
        return spec
    if phase == "blocked":
        reason = "off: cannot determine schedule"
    # Never turn an incompatible overlay's `every` into permission to re-time the unit.
    return {"description": spec.get("description"), "trigger": "timer", "timer": OBSERVER_TIMER,
            "observer_phase": phase, "off": reason, "enabled": not reason}


def load_jobs_table(jobs_toml: str | Path, *, project_observer: bool = True) -> dict:
    """`[jobs]` as `trust.load_jobs_table` reads it: jobs.toml, the addons' files, then jobs.local.toml.

    A job only the overlay names is kept when it carries what it runs; one the
    tracked files dropped is ignored.
    """
    path = Path(jobs_toml).expanduser()
    tracked = tomllib.loads(path.read_text(encoding="utf-8"))
    # The tracked declaration, not a local override or a leftover marker on an
    # older checkout, tells us the runner knows about the handoff.
    observer = tracked.get("jobs", {}).get("observe", {})
    tracked["jobs"] = known = with_addon_jobs(tracked.get("jobs") or {}, path)
    merged = load(path, tracked).get("jobs") or {}
    if project_observer and isinstance(observer, dict) and observer.get("independent_timer") == OBSERVER_TIMER:
        merged["observe"] = _observer(path, merged["observe"])
    return {job_id: spec for job_id, spec in merged.items()
            if job_id in known or (isinstance(spec, dict) and set(spec) & OWN_JOB_KEYS)}


def write(dream_toml: str | Path, table: str, key: str, value: object) -> None:
    """Set (or with None, remove) one key of the local overlay."""
    write_many(dream_toml, [(table, key, value)])


def write_many(dream_toml: str | Path, edits: list[tuple[str, str, object]]) -> None:
    """Apply `(table, key, value)` edits to the local overlay in one atomic write.

    Removing a key the overlay lacks changes nothing, and a missing `[table]`
    header is appended. Every edit lands or none does: a reader never sees half
    of a reordering.
    """
    # The lock spans the read: two writers each reading the old text would
    # otherwise each write back only their own edit.
    with _editing(dream_toml) as target:
        try:
            before = target.read_text(encoding="utf-8")
        except FileNotFoundError:
            before = ""
        text = before
        for table, key, value in edits:
            if not re.search(rf"^\[{re.escape(table)}\][ \t]*$", text, re.MULTILINE):
                if value is None:
                    continue
                text = (text.rstrip("\n") + "\n\n" if text.strip() else "") + f"[{table}]\n"
            text = set_key(text, table, key, value)
        if text != before:
            statefile.write_text(target, text)


def drop_table(dream_toml: str | Path, table: str) -> None:
    """Remove `[table]` and every `[table.<sub>]` from the local overlay, in one
    atomic write: a job added on this box is gone whole, its `env` with it."""
    with _editing(dream_toml) as target:
        try:
            before = target.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        own = re.compile(rf"^\[{re.escape(table)}(?:\.[^\]]+)?\][ \t]*$")
        kept, dropping = [], False
        for line in before.splitlines(keepends=True):
            if line.startswith("["):
                dropping = bool(own.match(line.rstrip("\n")))
            if not dropping:
                kept.append(line)
        text = re.sub(r"\n{3,}", "\n\n", "".join(kept))
        node = tomllib.loads(text)
        for part in table.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if node is not None:
            raise DreamFileError(f"[{table}] could not be removed in place")
        if text != before:
            statefile.write_text(target, text)


def set_key(text: str, table: str, key: str, value: object) -> str:
    """Set (or with None, remove) one `key = value` line inside `[table]`.

    Only that line changes; a key the table lacks is written straight under
    its header. The result is parsed back and compared, so a file whose shape
    this cannot edit safely — a value spread over several lines — is refused
    rather than written half-changed.
    """
    header = re.search(rf"^\[{re.escape(table)}\][ \t]*$", text, re.MULTILINE)
    if header is None:
        raise DreamFileError(f"no [{table}] table to edit")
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
        raise DreamFileError(f"[{table}] {key} could not be edited in place: {exc}") from exc
    if node.get(key) != value:
        raise DreamFileError(f"[{table}] {key} could not be edited in place")
    return edited


def _toml(value: object) -> str:
    # Every value reaching here passed its caller's validation: a bool, a
    # number, a dial name, an interval string, a list of gate names or a
    # printable folder path. JSON's spelling of each is TOML's, its escapes too,
    # except an escaped surrogate pair, which TOML refuses: non-ASCII stays as it is.
    return json.dumps(value, ensure_ascii=False)
