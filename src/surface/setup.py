"""Whether this box is installed — asked of the composition, never re-derived here.

The banner at the top of the cockpit says "your setup is incomplete" and offers
the button that re-runs the installer. What counts as complete belongs to the
installer, so this module owns none of it: it spawns
`machine/install/setup_state.py`, the composition's own check, and relays the one JSON
object that script prints — the same door `research.py` opens onto
research's CLI, and for the same reason (RULES.md keeps a lane's code out
of every other lane's imports).

The check reads files and starts nothing, so it answers in milliseconds with
the whole composition down, which is the box the banner exists for.

The one write is `apply`: the engine-config keys the owner ticked on the card,
added by the composition's `machine/install/engine_config.py` — which owns the table,
the edit and the backup — and followed by a restart of `pronis-gateway`, since the
engine reads its config once. Only the cockpit's socket
may ask for it. (The *Messages* answer is the Messages addon's own step.)
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
from collections.abc import AsyncIterator
from pathlib import Path

from surface.pronis_env import env as read_env

from .coding import kill_group

#: The composition's own check, beside the installer it grades. Overridden whole with
#: `PRONIS_SETUP_CLI` — which is also how a test points this at a stand-in.
DEFAULT_COMMAND = "../machine/install/setup_state.py"
#: The composition's engine-config table, which adds a ticked key. `PRONIS_SETUP_APPLY_CLI`.
APPLY_COMMAND = "../machine/install/engine_config.py"
#: The composition's store for the ticked companion apps. `PRONIS_SETUP_COMPANIONS_CLI`.
COMPANIONS_COMMAND = "../machine/install/companions.py"
#: The shape of a companion id, and how many one answer may carry; checked here
#: too, since the list comes off the socket and an id beginning `-` is a flag.
COMPANION_ID = re.compile(r"[a-z][a-z-]{0,40}")
COMPANIONS_MAX = 16
#: The shape of a key id in that table. Checked here as well as there: an id
#: comes off the socket, and one that began with `-` would be read as a flag.
KEY_ID = re.compile(r"[a-z][a-z_]{0,40}")
#: Nothing here waits on the network or a model; a check that has not answered
#: in this long is a hung process, not a slow one.
TIMEOUT_S = 20.0
#: The root commit install.sh writes as its last step (the composition's git_sync.SETUP_HEAD): it moves when a run
#: finishes, whoever started it — a cockpit tab, a terminal, or the sync's own setup run.
SETUP_HEAD = Path("~/.local/state/pronis/setup-head")
#: A run takes minutes; the card learning of its end a few seconds late costs nothing.
STAMP_POLL_S = 5.0


class SetupError(RuntimeError):
    """The check could not be run, or did not answer with something usable."""


def command(repo_root: Path | None = None, *, env: str = "PRONIS_SETUP_CLI",
            default: str = DEFAULT_COMMAND) -> list[str]:
    """The check's argv, resolved against this repo's own location."""
    argv = shlex.split(read_env(env) or default)
    if not argv:
        raise SetupError(f"{env} is empty")
    root = repo_root or Path(__file__).resolve().parent.parent.parent
    first = Path(argv[0])
    if not first.is_absolute():
        argv[0] = (str(Path(os.path.normpath(root / first))) if os.sep in argv[0]
                   else (shutil.which(argv[0]) or argv[0]))
    return argv


async def finished_runs(path: Path = SETUP_HEAD, *, interval: float = STAMP_POLL_S) -> AsyncIterator[None]:
    """Yields once each time install.sh finishes on this box. The card heard only of runs in its own tabs,
    so a run from a terminal, or one whose tab was closed, left it stale (2026-12-08)."""
    def stamp() -> tuple[int, int] | None:
        try:
            st = path.expanduser().stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size
    seen = stamp()
    while True:
        await asyncio.sleep(interval)
        now = stamp()
        if now != seen:
            seen = now
            if now is not None:
                yield


async def read(argv: list[str] | None = None) -> dict:
    """Every installer step's verdict, or `{"error": ...}` shaped by the gateway."""
    return await _json(argv or command())


async def apply(ids: object, argv: list[str] | None = None,
                check: list[str] | None = None) -> dict:
    """Add the ticked keys, restart the engine, and answer with the check re-run.

    A refused apply still answers with the check, carrying `apply_error`: the
    card has to keep showing what is missing, with the reason beside it."""
    if not isinstance(ids, list) or not ids or not all(
            isinstance(i, str) and KEY_ID.fullmatch(i) for i in ids):
        raise SetupError("setup.apply needs a non-empty list of key ids")
    base = argv or command(env="PRONIS_SETUP_APPLY_CLI", default=APPLY_COMMAND)
    try:
        applied = await _json([*base, "apply", "--restart", "--", *ids])
    except SetupError as exc:
        state = await read(check)
        state["apply_error"] = str(exc)
        return state
    state = await read(check)
    state["applied"] = applied
    return state


async def choose_companions(value: object, argv: list[str] | None = None,
                            answers: list[str] | None = None, *, add: bool = False) -> dict:
    """Store the companion apps the owner ticked, and answer with the check re-run.

    Only the ids are stored here: `companions.sh` installs them, which the
    gateway starts in the background once this reply carries `companions_chosen`. An
    empty list is a full answer (none). `add` keeps the apps already ticked: a
    terminal tab missing its program ticks that one app alone."""
    if (not isinstance(value, list) or len(value) > COMPANIONS_MAX
            or not all(isinstance(i, str) and COMPANION_ID.fullmatch(i) for i in value)):
        raise SetupError("setup.companions needs a short list of companion ids")
    base = argv or command(env="PRONIS_SETUP_COMPANIONS_CLI", default=COMPANIONS_COMMAND)
    try:
        # One argv element, never a shell: the ids were matched above.
        await _json([*base, "add" if add else "choose", ",".join(value)])
    except SetupError as exc:
        state = await read(answers)
        state["apply_error"] = str(exc)
        return state
    state = await read(answers)
    state["companions_chosen"] = list(value)
    return state


async def auto_update(value: object, argv: list[str] | None = None) -> dict:
    """The card's "Update automatically" tick: the composition's check writes this box's sync setting
    (`setup_state.py auto-update on|off`, D.188) and answers with the check re-run."""
    if not isinstance(value, bool):
        raise SetupError("setup.auto_update needs true or false")
    return await _json([*(argv or command()), "auto-update", "on" if value else "off"])


async def web_setup(key: str, argv: list[str] | None = None) -> dict:
    """`setup_state.py web-setup KEY`: start install.sh for the browser site's saved settings, once per KEY.
    `setup` is `running`, `failed` (that run ended unapplied) or empty with a `note`; a composition from
    before the command prints the check instead, which has no `setup` and reads as not started."""
    return await _json([*(argv or command()), "web-setup", key])


async def _json(argv: list[str], *, timeout: float | None = None, what: str = "setup check",
                array: bool = False) -> dict | list:
    """One subprocess, one JSON object (with `array`, one JSON array) on its stdout.
    `what` names the tool in the errors: clearance.py runs the composition's model tools through this too."""
    timeout = TIMEOUT_S if timeout is None else timeout  # read now, so a test can shorten it
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except (FileNotFoundError, PermissionError) as exc:
        raise SetupError(f"no {what} at {argv[0]} — is the composition beside this repo?") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        kill_group(proc)
        with contextlib.suppress(ProcessLookupError):
            await proc.wait()
        raise SetupError(f"{what} timed out after {timeout:.0f}s") from None
    if proc.returncode != 0:
        detail = err.decode(errors="replace").strip().splitlines()
        if not detail:
            # addons.py refuses on stdout ({"error": ...}, exit 2) and leaves stderr empty.
            with contextlib.suppress(ValueError, TypeError, KeyError):
                detail = [str(json.loads(out.decode(errors="replace"))["error"])]
        raise SetupError(detail[-1] if detail else f"{what} exited {proc.returncode}")
    try:
        parsed = json.loads(out.decode(errors="replace"))
    except ValueError:
        raise SetupError(f"{what} printed something that was not JSON") from None
    if not isinstance(parsed, list if array else dict):
        raise SetupError(f"{what} printed something that was not one JSON "
                         f"{'array' if array else 'object'}")
    return parsed
