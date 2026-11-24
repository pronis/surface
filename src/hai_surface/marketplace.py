"""The marketplace's Addons tab: hai-os's `machine/addons/addons.py` behind the socket.

What an addon is, what enabling does and where the checkouts live is hai-os's
(`machine/addons/README.md`); this module is only the pipe, shaped like the companions'
(`setup.choose_companions`): the id comes off the socket, so it is matched here before it
reaches an argv, and nothing is ever run through a shell.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from .setup import SetupError, _json, command

#: hai-os's addon CLI, beside this repo. `HAI_ADDONS_CLI` replaces it whole (a test's stand-in).
ADDONS_COMMAND = "../machine/addons/addons.py"
#: Same shape as an addon id in the manifest schema, bounded; one starting `-` would be read as a flag.
ADDON_ID = re.compile(r"[a-z][a-z-]{0,40}")
#: How many ids each action takes (fewest, most). A fixed table: the action comes off the socket too.
#: `dismiss` marks addons as looked at without changing what runs (the setup card's "Keep as is").
ACTIONS = {"enable": (1, 1), "disable": (1, 1), "switch": (2, 2), "dismiss": (1, 16)}
#: Enable may clone a repo over the network; the read is as quick as the setup check.
CHANGE_TIMEOUT_S = 120.0


def _base() -> list[str]:
    return command(env="HAI_ADDONS_CLI", default=ADDONS_COMMAND)


async def read(argv: list[str] | None = None) -> dict:
    """`{"addons": [rows]}` as the CLI prints them."""
    return await _json(argv or _base(), what="addons check")


async def change(action: object, ids: object, argv: list[str] | None = None) -> dict:
    """Enable, disable, switch or dismiss addons, and answer with the rows again.

    A refusal (an unknown id, a missing requirement, a failed clone) still answers with the
    rows, carrying `error`: the tab keeps showing every addon with the reason beside it. A
    success carries `changed`, which tells the page to run the apply terminal; a dismiss changes
    nothing that runs, so it carries `dismissed` instead and starts no terminal."""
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
    state = await read(argv)
    state["dismissed" if action == "dismiss" else "changed"] = (
        list(ids) if action == "dismiss" else {"action": action, "ids": list(ids)})
    return state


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
