"""The marketplace's Addons tab: hai-os's `machine/addons/addons.py` behind the socket.

What an addon is, what enabling does and where the checkouts live is hai-os's
(`machine/addons/README.md`); this module is only the pipe, shaped like the companions'
(`setup.choose_companions`): the id comes off the socket, so it is matched here before it
reaches an argv, and nothing is ever run through a shell.
"""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
from pathlib import Path

from .setup import SetupError, _json, command, kill_group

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
#: companions.sh beside the CLI that stores the ticks; `HAI_SETUP_COMPANIONS_SCRIPT` replaces it (a test's stand-in).
COMPANIONS_SCRIPT = "../machine/install/companions.sh"
#: The background runs in this process, one per kind: `state` is idle, running, done or failed. A start
#: while one runs sets `again`, so the run that follows sees the newest choice.
_RUNS: dict[str, dict] = {k: {"state": "idle", "error": None, "again": False} for k in ("addons", "companions")}
_tasks: set[asyncio.Task] = set()


def _base() -> list[str]:
    return command(env="HAI_ADDONS_CLI", default=ADDONS_COMMAND)


def log_path(kind: str = "addons") -> Path:
    """`HAI_MARKETPLACE_LOG_DIR`, else `~/.cache/hai`, then `marketplace-<kind>.log`: that run's last output."""
    return Path(os.environ.get("HAI_MARKETPLACE_LOG_DIR") or Path.home() / ".cache/hai") / f"marketplace-{kind}.log"


def run_state(kind: str, *, log: bool = False) -> dict:
    """One run as the page shows it; with `log`, the tail of its output too."""
    out = {"state": _RUNS[kind]["state"], "error": _RUNS[kind]["error"]}
    if log:
        try:
            with log_path(kind).open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - LOG_TAIL_BYTES))
                out["log"] = handle.read().decode(errors="replace")
        except OSError:
            out["log"] = ""
    return out


def run_states() -> dict:
    return {kind: run_state(kind) for kind in _RUNS}


def _steps(kind: str) -> list[tuple[str, list[str]]]:
    """The commands of a run: what `apply.sh` / `companions.sh` do, minus the questions a terminal would ask."""
    if kind == "companions":
        return [("companions.sh", command(env="HAI_SETUP_COMPANIONS_SCRIPT", default=COMPANIONS_SCRIPT))]
    base = _base()
    return [("clone", [*base, "clone"]), ("apply", [*base, "apply"])]


async def _step(label: str, argv: list[str], log) -> str | None:
    """One command into the log; an error sentence, or None when it succeeded."""
    log.write(f"$ {label}\n".encode())
    log.flush()
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.DEVNULL, stdout=log, stderr=asyncio.subprocess.STDOUT,
        start_new_session=True)
    try:
        code = await asyncio.wait_for(proc.wait(), RUN_TIMEOUT_S)
    except TimeoutError:
        kill_group(proc)
        await proc.wait()
        return f"{label} timed out after {RUN_TIMEOUT_S:.0f}s"
    return None if code == 0 else f"{label} exited {code}"


async def _run(kind: str) -> None:
    run = _RUNS[kind]
    while True:
        run.update(state="running", error=None)
        error = None
        try:
            path = log_path(kind)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("wb") as log:
                for label, argv in _steps(kind):
                    if error := await _step(label, argv, log):
                        break
        except (OSError, SetupError) as exc:
            error = f"could not run: {exc}"
        if run["again"] and not error:
            run["again"] = False
            continue
        run.update(state="failed" if error else "done", error=error)
        return


def start_run(kind: str) -> None:
    """Run the apply (`addons`) or the companion install (`companions`) in the background, never in a
    terminal; a run already going is asked to go once more."""
    run = _RUNS[kind]
    if run["state"] == "running":
        run["again"] = True
        return
    run.update(state="running", error=None, again=False)
    task = asyncio.get_running_loop().create_task(_run(kind))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def run(kind: object = "addons", log: object = False) -> dict:
    """`{"run": {kind: state}}` for the page's poll; `log` adds the named run's output tail."""
    if kind not in _RUNS:
        raise SetupError(f"addons.run needs one of {', '.join(_RUNS)}")
    out = run_states()
    if log is True:
        out[kind] = run_state(kind, log=True)
    return {"run": out}


async def read(argv: list[str] | None = None) -> dict:
    """`{"addons": [rows], "run": ...}`: the CLI's rows and where the apply run stands."""
    return {**await _json(argv or _base(), what="addons check"), "run": run_states()}


async def change(action: object, ids: object, argv: list[str] | None = None) -> dict:
    """Enable, disable, switch or dismiss addons, and answer with the rows again.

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
