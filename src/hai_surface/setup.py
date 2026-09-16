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
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shlex
import shutil
from pathlib import Path

#: hai-os's own check, beside the installer it grades. Overridden whole with
#: `HAI_SETUP_CLI` — which is also how a test points this at a stand-in.
DEFAULT_COMMAND = "../machine/install/setup_state.py"
#: Nothing here waits on the network or a model; a check that has not answered
#: in this long is a hung process, not a slow one.
TIMEOUT_S = 20.0


class SetupError(RuntimeError):
    """The check could not be run, or did not answer with something usable."""


def command(repo_root: Path | None = None) -> list[str]:
    """The check's argv, resolved against this repo's own location."""
    argv = shlex.split(os.environ.get("HAI_SETUP_CLI") or DEFAULT_COMMAND)
    if not argv:
        raise SetupError("HAI_SETUP_CLI is empty")
    root = repo_root or Path(__file__).resolve().parent.parent.parent
    first = Path(argv[0])
    if not first.is_absolute():
        argv[0] = (str(Path(os.path.normpath(root / first))) if os.sep in argv[0]
                   else (shutil.which(argv[0]) or argv[0]))
    return argv


async def read(argv: list[str] | None = None) -> dict:
    """Every installer step's verdict, or `{"error": ...}` shaped by the gateway."""
    argv = argv or command()
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
    except (FileNotFoundError, PermissionError) as exc:
        raise SetupError(f"no setup check at {argv[0]} — is hai-os beside this repo?") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), TIMEOUT_S)
    except TimeoutError:
        proc.kill()
        with contextlib.suppress(ProcessLookupError):
            await proc.wait()
        raise SetupError(f"setup check timed out after {TIMEOUT_S:.0f}s") from None
    if proc.returncode != 0:
        detail = err.decode(errors="replace").strip().splitlines()
        raise SetupError(detail[-1] if detail else f"setup check exited {proc.returncode}")
    try:
        parsed = json.loads(out.decode(errors="replace"))
    except ValueError:
        raise SetupError("setup check printed something that was not JSON") from None
    if not isinstance(parsed, dict):
        raise SetupError("setup check printed something that was not one JSON object")
    return parsed
