"""The evening review's door into hai-os's proposals store: a subprocess, never an import.

`machine/proposals.py` keeps every change the machine made or proposes (D.83) and acts on it:
`list`, `approve`, `cancel`, `reject`, each printing one JSON object. This runs that command the
way `coding.py` runs the coder, so the gateway holds none of the store's rules. The id and the verb
come from the page, so both are checked before any process exists.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

#: Resolved against the composition root (the directory above `hai-surface/`);
#: `HAI_PROPOSALS_CLI` replaces the whole argv, which is how a test points this at a stand-in.
DEFAULT_PYTHON = "EvolveJarvis/.venv/bin/python"
DEFAULT_SCRIPT = "machine/proposals.py"
#: `proposals.py`'s own id shape: kind, UTC stamp, eight hex digits.
ID = re.compile(r"[a-z]+-\d{8}T\d{6}-[0-9a-f]{8}")
ACTIONS = ("approve", "cancel", "reject")
#: Approving a branch runs git and a page write runs `hai-memory`; past this the card says so.
TIMEOUT_S = 60.0


def command(root: Path | None = None) -> list[str]:
    override = os.environ.get("HAI_PROPOSALS_CLI")
    if override:
        return shlex.split(override)
    base = root or Path(__file__).resolve().parent.parent.parent.parent
    return [str(base / DEFAULT_PYTHON), str(base / DEFAULT_SCRIPT)]


def _run(*args: str) -> dict:
    try:
        proc = subprocess.run(
            [*command(), *args], capture_output=True, text=True, timeout=TIMEOUT_S,
            stdin=subprocess.DEVNULL,
        )
        out = json.loads(proc.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return {"error": f"proposals {args[0]} failed: {exc}"}
    return out if isinstance(out, dict) else {"error": "proposals answered unreadably"}


def listing() -> dict:
    return _run("list")


def act(proposal_id: object, action: object) -> dict:
    """Do one verb on one proposal; the reply is the fresh list, or the command's error."""
    if not isinstance(proposal_id, str) or not ID.fullmatch(proposal_id) or action not in ACTIONS:
        raise ValueError("proposals.act needs a proposal id and approve, cancel or reject")
    done = _run(action, proposal_id)
    return done if "error" in done else listing()
