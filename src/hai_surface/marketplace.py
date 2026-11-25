"""The marketplace's Addons tab: hai-os's `machine/addons/addons.py` behind the socket.

What an addon is, what enabling does and where the checkouts live is hai-os's
(`machine/addons/README.md`); this module is only the pipe, shaped like the companions'
(`setup.choose_companions`): the id comes off the socket, so it is matched here before it
reaches an argv, and nothing is ever run through a shell.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import os
import re
import tempfile
from pathlib import Path

from .setup import COMPANION_ID, COMPANIONS_COMMAND, SetupError, _json, command, kill_group

#: hai-os's addon CLI, beside this repo. `HAI_ADDONS_CLI` replaces it whole (a test's stand-in).
ADDONS_COMMAND = "../machine/addons/addons.py"
#: Same shape as an addon id in the manifest schema, bounded; one starting `-` would be read as a flag.
ADDON_ID = re.compile(r"[a-z][a-z-]{0,40}")
#: How many ids each action takes (fewest, most). A fixed table: the action comes off the socket too.
#: `dismiss` marks addons as looked at without changing what runs (the setup card's "Keep as is").
ACTIONS = {"enable": (1, 1), "disable": (1, 1), "switch": (2, 2), "dismiss": (1, 16)}
#: Enable may clone a repo over the network; the read is as quick as the setup check.
CHANGE_TIMEOUT_S = 120.0
#: A run (`_RUNS`): each step's bound, and how much of its log one answer carries.
RUN_TIMEOUT_S = 300.0
LOG_TAIL_BYTES = 8000
#: How often a run waiting on the companions lock tries it again.
LOCK_POLL_S = 1.0
#: companions.sh beside the CLI that stores the ticks; `HAI_SETUP_COMPANIONS_SCRIPT` replaces it (a test's stand-in).
COMPANIONS_SCRIPT = "../machine/install/companions.sh"
#: The background runs in this process, one per kind: `state` is idle, running, done or failed. A start
#: while one runs sets `again`, so the run that follows sees the newest choice. The companions run also
#: keeps `queue` of (id, update) entries (id None = the whole-run of every ticked app) and the `current` one.
_RUNS: dict[str, dict] = {k: {"state": "idle", "error": None, "again": False} for k in ("addons", "companions")}
_RUNS["companions"].update(queue=[], current=None, failed={}, waiting=False)
_tasks: set[asyncio.Task] = set()


def _base() -> list[str]:
    return command(env="HAI_ADDONS_CLI", default=ADDONS_COMMAND)


def lock_path() -> Path:
    """companions.sh's lock, the same file git_sync's heal and every hand-run script take
    (`HAI_COMPANIONS_LOCK`, else `companions.lock` under the state dir)."""
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return Path(os.environ.get("HAI_COMPANIONS_LOCK") or state / "hai/companions.lock")


async def _hold_lock():
    """The companions lock, held for the whole run so the box's own heal never starts inside it.

    Waits when the heal (or a hand-run script) holds it, with `waiting` set for the card; the wait is
    bounded by whatever holds it, never by RUN_TIMEOUT_S, which covers only a step."""
    path = lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a")
    run = _RUNS["companions"]
    try:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                run["waiting"] = True
                await asyncio.sleep(LOCK_POLL_S)
    except BaseException:
        handle.close()
        raise
    finally:
        run["waiting"] = False
    return handle


def log_path(kind: str = "addons") -> Path:
    """`HAI_MARKETPLACE_LOG_DIR`, else `~/.cache/hai`, then `marketplace-<kind>.log`: that run's last output."""
    return Path(os.environ.get("HAI_MARKETPLACE_LOG_DIR") or Path.home() / ".cache/hai") / f"marketplace-{kind}.log"


def run_state(kind: str, *, log: bool = False) -> dict:
    """One run as the page shows it; with `log`, the tail of its output too."""
    out = {"state": _RUNS[kind]["state"], "error": _RUNS[kind]["error"]}
    if kind == "companions":
        out.update(current=_current(), queue=[i for i, _ in _RUNS[kind].get("queue", []) if i],
                   failed=dict(_RUNS[kind]["failed"]), waiting=_RUNS[kind]["waiting"])
    if log:
        try:
            with log_path(kind).open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - LOG_TAIL_BYTES))
                out["log"] = handle.read().decode(errors="replace")
        except OSError:
            out["log"] = ""
    return out


def progress_path() -> Path:
    """Where companions.sh writes its phase (`HAI_COMPANIONS_PROGRESS`): beside the run's log."""
    return log_path("companions").with_suffix(".progress")


def _current() -> dict | None:
    """The queued install being run: its id, whether it updates, and the phase companions.sh last wrote.

    `bytes` is the size on disk of the download the progress file names, read now; `total` is the
    server's length or None. Before the script writes anything the app is still starting its download."""
    cur = _RUNS["companions"].get("current")
    if not cur:
        return None
    out = {**cur, "phase": "download", "bytes": 0, "total": None}
    try:
        row = progress_path().read_text(encoding="utf-8").rstrip("\n").split("\t")
    except OSError:
        return out
    if len(row) == 4 and row[0] == cur["id"]:
        out["phase"] = row[1]
        if row[1] == "download":
            with contextlib.suppress(OSError):
                out["bytes"] = os.stat(row[2]).st_size
            out["total"] = int(row[3]) if row[3].isdigit() else None
    return out


def run_states() -> dict:
    return {kind: run_state(kind) for kind in _RUNS}


def _steps(kind: str, item: tuple[str | None, bool] = (None, False)) -> list[tuple[str, list[str]]]:
    """The commands of a run: what `apply.sh` / `companions.sh` do, minus the questions a terminal would ask.
    A companions `item` with an id installs that app alone; its id was matched against the catalogue when queued."""
    if kind == "companions":
        script = command(env="HAI_SETUP_COMPANIONS_SCRIPT", default=COMPANIONS_SCRIPT)
        if item[0]:
            return [(f"companions.sh --only {item[0]}", [*script, "--only", item[0], *(["--update"] if item[1] else [])])]
        return [("companions.sh", script)]
    base = _base()
    return [("clone", [*base, "clone"]), ("apply", [*base, "apply"])]


async def _step(label: str, argv: list[str], log, env: dict | None = None) -> str | None:
    """One command into the log; an error sentence, or None when it succeeded."""
    log.write(f"$ {label}\n".encode())
    log.flush()
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.DEVNULL, stdout=log, stderr=asyncio.subprocess.STDOUT,
        start_new_session=True, env=env)
    try:
        code = await asyncio.wait_for(proc.wait(), RUN_TIMEOUT_S)
    except TimeoutError:
        kill_group(proc)
        await proc.wait()
        return f"{label} timed out after {RUN_TIMEOUT_S:.0f}s"
    return None if code == 0 else f"{label} exited {code}"


async def _run(kind: str) -> None:
    run = _RUNS[kind]
    try:
        await _drain(kind)
    except BaseException as exc:  # a bug or a cancel must never leave the card on "running" for good; re-raised
        error = f"the run stopped unexpectedly: {exc}"
        if kind == "companions":
            if app := (run["current"] or {}).get("id"):
                run["failed"][app] = error
            run["current"] = None
        run.update(state="failed", error=run["error"] or error)
        raise


async def _drain(kind: str) -> None:
    run = _RUNS[kind]
    # companions: every queued entry runs here, one at a time; one that fails does not stop the rest.
    queued = kind == "companions"
    env = ({**os.environ, "HAI_COMPANIONS_PROGRESS": str(progress_path()), "HAI_COMPANIONS_LOCK_HELD": "1"}
           if queued else None)
    first_error = None
    fresh = True
    lock = None
    try:
        if queued:
            lock = await _hold_lock()
    except OSError as exc:
        # no lock to take: the scripts still serialise on their own flock, so run on without ours
        first_error = f"could not take the companions lock: {exc}"
        env.pop("HAI_COMPANIONS_LOCK_HELD")
    try:
        await _run_loop(kind, run, queued, env, first_error, fresh)
    finally:
        if lock:
            lock.close()


async def _run_loop(kind: str, run: dict, queued: bool, env: dict | None, first_error: str | None, fresh: bool) -> None:
    while True:
        run.update(state="running", error=first_error)
        item = run["queue"].pop(0) if queued else (None, False)
        run["current"] = {"id": item[0], "update": item[1]} if queued and item[0] else None
        if queued and not item[0]:
            run["failed"].clear()  # a whole run installs every ticked app again, so older failures no longer hold
        error = None
        try:
            path = log_path(kind)
            path.parent.mkdir(parents=True, exist_ok=True)
            if queued:
                progress_path().unlink(missing_ok=True)
            with path.open("wb" if fresh else "ab") as log:
                for label, argv in _steps(kind, item):
                    if error := await _step(label, argv, log, env):
                        break
        except (OSError, SetupError) as exc:
            error = f"could not run: {exc}"
        fresh = False
        first_error = first_error or error
        if queued and item[0] and error:
            run["failed"][item[0]] = _reason(item[0]) or error
        if run["again"] and not error:
            run["again"] = False
            continue
        if queued and run["queue"]:
            continue
        run.update(state="failed" if first_error else "done", error=first_error)
        if queued:
            run["current"] = None
        return


def start_run(kind: str) -> None:
    """Run the apply (`addons`) or the companion install (`companions`) in the background, never in a
    terminal; a run already going is asked to go once more."""
    run = _RUNS[kind]
    if run["state"] == "running":
        if kind == "companions":  # a whole run waits its turn behind the queued installs, which are never reordered
            if (None, False) not in run["queue"]:
                run["queue"].append((None, False))
        else:
            run["again"] = True
        return
    if kind == "companions":
        run["queue"].append((None, False))
    run.update(state="running", error=None, again=False)
    _spawn(kind)


def _spawn(kind: str) -> None:
    task = asyncio.get_running_loop().create_task(_run(kind))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _reason(app: str) -> str | None:
    """companions.sh's own words for why `app` failed (its last `FAIL — <id>: ...` line in the log), or None."""
    prefix = f"hai-companions: FAIL — {app}: "
    try:
        lines = log_path("companions").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    return next((line[len(prefix):].strip() for line in reversed(lines) if line.startswith(prefix)), None)


def queue_install(app: str, update: bool) -> None:
    """Queue one companion install; the one running, or one already waiting, is not queued twice.
    Its failure from an earlier try is cleared, so its card shows the new attempt."""
    run = _RUNS["companions"]
    run["failed"].pop(app, None)
    if (run["current"] or {}).get("id") == app or any(i == app for i, _ in run["queue"]):
        return
    run["queue"].append((app, update))
    if run["state"] != "running":
        run.update(state="running", error=None, again=False)
        _spawn("companions")


async def run(kind: object = "addons", log: object = False) -> dict:
    """`{"run": {kind: state}}` for the page's poll; `log` adds the named run's output tail."""
    if kind not in _RUNS:
        raise SetupError(f"addons.run needs one of {', '.join(_RUNS)}")
    out = run_states()
    if log is True:
        out[kind] = run_state(kind, log=True)
    return {"run": out}


async def install_companion(app: object, update: object, argv: list[str] | None = None) -> dict:
    """Queue one companion app's install (or update) on the companions run, and answer like `run`.

    The id must be one `companions.py read` lists, matched by equality before it reaches an
    argv: the client names an app, never a path or a flag. Without `update` the app is ticked
    first (`companions.py add`), so the installer's plan includes it."""
    if not isinstance(app, str) or not COMPANION_ID.fullmatch(app) or not isinstance(update, bool):
        raise SetupError("companions.install needs an app id and update true or false")
    base = argv or command(env="HAI_SETUP_COMPANIONS_CLI", default=COMPANIONS_COMMAND)
    if app not in [r["id"] for r in (await _json([*base, "read"])).get("companions", [])]:
        raise SetupError(f"companions.install: no companion app {app!r}")
    if not update:
        await _json([*base, "add", app])
    queue_install(app, update)
    return await run("companions")


async def read(argv: list[str] | None = None) -> dict:
    """`{"addons": [rows], "run": ...}`: the CLI's rows and where the apply run stands."""
    return {**await _json(argv or _base(), what="addons check"), "run": run_states()}


async def change(action: object, ids: object, argv: list[str] | None = None) -> dict:
    """Enable, disable, switch or dismiss addons, and answer with the rows again.

    Enabling (or switching to) an addon queues the install of each app it requires that is not
    installed yet, named by the row's `missing_apps`.

    A refusal (an unknown id, a missing requirement, a failed clone) still answers with the
    rows, carrying `error`: the tab keeps showing every addon with the reason beside it. A
    success carries `changed` and starts the apply in the background (no terminal opens: the
    page shows the run's progress); a dismiss changes nothing that runs, so it carries
    `dismissed` instead and starts no run."""
    if action not in ACTIONS:
        raise SetupError(f"addons.change needs one of {', '.join(ACTIONS)}")
    low, high = ACTIONS[action]
    if (not isinstance(ids, list) or not low <= len(ids) <= high
            or not all(isinstance(i, str) and ADDON_ID.fullmatch(i) for i in ids)):
        raise SetupError(f"addons.change {action} needs {low if low == high else f'{low} to {high}'} addon id(s)")
    base = argv or _base()
    try:
        # Argv elements, never a shell: the ids were matched above.
        await _json([*base, action, *ids], timeout=CHANGE_TIMEOUT_S, what="addons")
    except SetupError as exc:
        state = await read(argv)
        state["error"] = str(exc)
        return state
    if action != "dismiss":
        start_run("addons")
    state = await read(argv)
    if action in ("enable", "switch"):
        # The addon's own apps come with it (the CLI ticked them): queue their install so the card shows the download.
        entered = ids[-1]
        for row in state["addons"]:
            if row["id"] == entered:
                for app in row.get("missing_apps") or []:
                    queue_install(app, False)
        state["run"] = run_states()
    state["dismissed" if action == "dismiss" else "changed"] = (
        list(ids) if action == "dismiss" else {"action": action, "ids": list(ids)})
    return state


#: A documentation page is a short Markdown file; more than this is not one.
DOC_MAX_BYTES = 256 * 1024


async def doc(addon: object, argv: list[str] | None = None) -> dict:
    """The addon's documentation page, shaped like a `library.file` answer so the reader opens it.

    The page is the file the addon's manifest declares (`docs`), found by exact lookup of the
    id in the CLI's own list: the client names an addon, never a path."""
    if not isinstance(addon, str) or not ADDON_ID.fullmatch(addon):
        raise SetupError("addons.doc needs an addon id")
    declared = await _json([*(argv or _base()), "docs"], what="addons")
    found = declared.get(addon)
    if not found:
        raise SetupError(f"{addon} has no documentation page")
    try:
        path = Path(found)
        if path.stat().st_size > DOC_MAX_BYTES:
            raise SetupError(f"{addon}'s documentation page is too large to show")
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise SetupError(f"can't read {addon}'s documentation page: {exc}") from exc
    heading = re.match(r"#\s+(.+)", text)
    return {"id": f"addon:{addon}", "title": heading.group(1).strip() if heading else addon,
            "path": f"{addon} documentation", "text": text, "kind": "markdown", "editable": False}


def intro_marker() -> Path:
    """`HAI_MARKETPLACE_INTRO_FILE`, else `~/.config/hai/marketplace-intro`: its existence means "shown"."""
    return Path(os.environ.get("HAI_MARKETPLACE_INTRO_FILE") or Path.home() / ".config/hai/marketplace-intro")


async def claim_intro(marker: Path | None = None) -> dict:
    """`{"open": True}` for the first caller on this box, `{"open": False}` for every later one.

    The Marketplace opens itself once, when the box is installed (a new install finishing, or an
    existing box after this shipped). The claim is a hard link to a finished temp file, so two
    cockpit tabs asking together cannot both win and a crash cannot leave a half-written marker."""
    marker = marker or intro_marker()
    marker.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=marker.parent, prefix=".marketplace-intro.")
    try:
        os.close(fd)
        os.link(tmp, marker)
    except FileExistsError:
        return {"open": False}
    finally:
        os.unlink(tmp)
    return {"open": True}
