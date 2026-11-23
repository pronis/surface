"""Whether this box is installed — asked of hai-os, never re-derived here.

The banner at the top of the cockpit says "your setup is incomplete" and offers
the button that re-runs the installer. What counts as complete belongs to the
installer, so this module owns none of it: it spawns
`machine/install/setup_state.py`, hai-os's own check, and relays the one JSON
object that script prints — the same door `research.py` opens onto
hai-research's CLI, and for the same reason (RULES.md keeps a lane's code out
of every other lane's imports).

The check reads files and starts nothing, so it answers in milliseconds with
the whole composition down, which is the box the banner exists for.

The one write is `apply`: the engine-config keys the owner ticked on the card,
added by hai-os's `machine/install/engine_config.py` — which owns the table,
the edit and the backup — and followed by a restart of `hai-gateway`, since the
engine reads its config once. The other is `choose_messages`, the *Messages*
answer stored by `machine/install/messages_choice.py`. Only the cockpit's socket
may ask for either.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
from pathlib import Path

from .coding import kill_group

#: hai-os's own check, beside the installer it grades. Overridden whole with
#: `HAI_SETUP_CLI` — which is also how a test points this at a stand-in.
DEFAULT_COMMAND = "../machine/install/setup_state.py"
#: hai-os's engine-config table, which adds a ticked key. `HAI_SETUP_APPLY_CLI`.
APPLY_COMMAND = "../machine/install/engine_config.py"
#: hai-os's store for the *Messages* answer (D.76). `HAI_SETUP_MESSAGES_CLI`.
MESSAGES_COMMAND = "../machine/install/messages_choice.py"
#: The answers that script takes; checked here too, since one comes off the socket.
MESSAGES = ("off", "own", "friend")
#: hai-os's store for the ticked companion apps. `HAI_SETUP_COMPANIONS_CLI`.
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


class SetupError(RuntimeError):
    """The check could not be run, or did not answer with something usable."""


def command(repo_root: Path | None = None, *, env: str = "HAI_SETUP_CLI",
            default: str = DEFAULT_COMMAND) -> list[str]:
    """The check's argv, resolved against this repo's own location."""
    argv = shlex.split(os.environ.get(env) or default)
    if not argv:
        raise SetupError(f"{env} is empty")
    root = repo_root or Path(__file__).resolve().parent.parent.parent
    first = Path(argv[0])
    if not first.is_absolute():
        argv[0] = (str(Path(os.path.normpath(root / first))) if os.sep in argv[0]
                   else (shutil.which(argv[0]) or argv[0]))
    return argv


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
    base = argv or command(env="HAI_SETUP_APPLY_CLI", default=APPLY_COMMAND)
    try:
        applied = await _json([*base, "apply", "--restart", "--", *ids])
    except SetupError as exc:
        state = await read(check)
        state["apply_error"] = str(exc)
        return state
    state = await read(check)
    state["applied"] = applied
    return state


async def choose_messages(value: object, argv: list[str] | None = None,
                          check: list[str] | None = None) -> dict:
    """Store the owner's *Messages* answer, and answer with the check re-run.

    Only the answer is stored here: *own* is installed by `install.sh`, which
    the card starts in a terminal tab once this reply carries `chosen`."""
    if value not in MESSAGES:
        raise SetupError(f"setup.messages needs one of {', '.join(MESSAGES)}")
    base = argv or command(env="HAI_SETUP_MESSAGES_CLI", default=MESSAGES_COMMAND)
    try:
        await _json([*base, "choose", str(value)])
    except SetupError as exc:
        state = await read(check)
        state["apply_error"] = str(exc)
        return state
    state = await read(check)
    state["chosen"] = value
    return state


async def choose_other(value: object, argv: list[str] | None = None,
                       check: list[str] | None = None) -> dict:
    """Store "Do you already have a Matrix account?" (B11), and answer with the check re-run.

    The card step carries it as `other`; yes shows the second account in Messages."""
    if value not in ("yes", "no"):
        raise SetupError("setup.other needs yes or no")
    base = argv or command(env="HAI_SETUP_MESSAGES_CLI", default=MESSAGES_COMMAND)
    try:
        await _json([*base, "choose-other", str(value)])
    except SetupError as exc:
        state = await read(check)
        state["apply_error"] = str(exc)
        return state
    return await read(check)


async def choose_companions(value: object, argv: list[str] | None = None,
                            answers: list[str] | None = None, *, add: bool = False) -> dict:
    """Store the companion apps the owner ticked, and answer with the check re-run.

    Only the ids are stored here: `companions.sh` installs them, which the card
    starts in a terminal tab once this reply carries `companions_chosen`. An
    empty list is a full answer (none). `add` keeps the apps already ticked: a
    terminal tab missing its program ticks that one app alone."""
    if (not isinstance(value, list) or len(value) > COMPANIONS_MAX
            or not all(isinstance(i, str) and COMPANION_ID.fullmatch(i) for i in value)):
        raise SetupError("setup.companions needs a short list of companion ids")
    base = argv or command(env="HAI_SETUP_COMPANIONS_CLI", default=COMPANIONS_COMMAND)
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


async def _json(argv: list[str], *, timeout: float = TIMEOUT_S, what: str = "setup check",
                array: bool = False) -> dict | list:
    """One subprocess, one JSON object (with `array`, one JSON array) on its stdout.
    `what` names the tool in the errors: clearance.py runs hai-os's model tools through this too."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except (FileNotFoundError, PermissionError) as exc:
        raise SetupError(f"no {what} at {argv[0]} — is hai-os beside this repo?") from exc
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
