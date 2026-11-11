"""The evening review's door into hai-os's proposals store: a subprocess, never an import.

`machine/proposals.py` keeps every change the machine made or proposes (D.83) and acts on it:
`list`, `approve`, `approve-share`, `keep`, `keep-applied`, `cancel`, `reject`, each printing one JSON object. This runs that command the
way `coding.py` runs the coder, so the gateway holds none of the store's rules. The id and the verb
come from the page, so both are checked before any process exists.

The `work-summary` job has the local model read each listed change once (`review`): a
sentence on what it does and whether it is worth keeping, and a junk mark. The verdicts
live in this surface's state, keyed by id and a hash of what was read, so a changed
proposal is read again; `listing` adds each still-current one to its card as `review`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path

from hai_surface import stages, statefile

#: Resolved against the composition root (the directory above `hai-surface/`);
#: `HAI_PROPOSALS_CLI` replaces the whole argv, which is how a test points this at a stand-in.
DEFAULT_PYTHON = "EvolveJarvis/.venv/bin/python"
DEFAULT_SCRIPT = "machine/proposals.py"
#: `proposals.py`'s own id shape: kind, UTC stamp, eight hex digits.
ID = re.compile(r"[a-z]+-\d{8}T\d{6}-[0-9a-f]{8}")
ACTIONS = ("approve", "approve-share", "keep", "cancel", "reject")
#: The one verb with no id: keep every change that is already live.
KEEP_APPLIED = "keep-applied"
#: Approving a branch runs git and a page write runs `hai-memory`; past this the card says so.
TIMEOUT_S = 60.0
#: Changes the local model reads per job run, and how much of a diff it is shown.
REVIEW_PER_RUN = 10
REVIEW_DIFF_CHARS = 3000
REVIEW_SYSTEM = (
    "You check one change an automatic assistant made or proposes on its owner's machine: a "
    "skill for coding agents, a page of shared notes, a code repository to remember, or a "
    "code branch. Junk is a change that is empty or a placeholder, repeats itself, has no "
    "clear use to the owner, or does not do what its reason says. Answer on one line: the "
    "word useful or the word junk, a colon, then one plain sentence of at most 30 words on "
    "what the change does and why it is or is not worth keeping. No markdown."
)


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


def reviews_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "hai" / "proposals-reviewed.json"


def _material(p: dict) -> str:
    return (f"Kind: {p.get('kind')}\nTitle: {p.get('title')}\nReason given: {p.get('why')}\n"
            f"State: {p.get('state')}\nDiff:\n{str(p.get('diff') or '')[:REVIEW_DIFF_CHARS]}")


def _of(p: dict) -> str:
    return hashlib.sha256(_material(p).encode("utf-8")).hexdigest()[:16]


def _verdict(answer: str) -> dict:
    """`junk: ...` or `useful: ...`; an answer in neither shape is kept whole and not junk."""
    head, sep, rest = answer.strip().partition(":")
    word = head.strip().strip("*'\" ").lower()
    text = rest if sep and word in ("junk", "useful") else answer
    return {"junk": word == "junk", "text": " ".join(text.split())[:300]}


def listing() -> dict:
    out = _run("list")
    reviews = statefile.read_json(reviews_path(), {}) if "error" not in out else {}
    for p in out.get("proposals") or []:
        r = reviews.get(p.get("id")) if isinstance(p, dict) else None
        if r and r.get("of") == _of(p):
            p["review"] = {"text": r["text"], "junk": r["junk"]}
    return out


def review(ask: Callable[[str, str], str], limit: int = REVIEW_PER_RUN) -> int:
    """Have the model read each listed change it has not read as it now stands; returns
    how many. `ask(system, user)` is one model call; each verdict is saved as it lands."""
    out = _run("list")
    if "error" in out:
        raise RuntimeError(out["error"])
    listed = [p for p in out.get("proposals") or [] if isinstance(p, dict) and p.get("id")]
    old = statefile.read_json(reviews_path(), {})
    # Only the changes still listed: a cancelled or rejected one's verdict goes with it.
    reviews = {p["id"]: old[p["id"]] for p in listed if p["id"] in old}
    todo = [p for p in listed if (reviews.get(p["id"]) or {}).get("of") != _of(p)][:limit]
    for p in todo:
        answer = ask(REVIEW_SYSTEM + stages.DATA_RULE, stages.data("change", _material(p)))
        reviews[p["id"]] = {"of": _of(p), **_verdict(answer)}
        statefile.write_json(reviews_path(), reviews)
    if not todo and reviews != old:
        statefile.write_json(reviews_path(), reviews)
    return len(todo)


def act(proposal_id: object, action: object) -> dict:
    """Do one verb on one proposal, or keep every applied one; the reply is the fresh list,
    or the command's error."""
    if action == KEEP_APPLIED and proposal_id is None:
        done = _run(KEEP_APPLIED)
        return done if "error" in done else listing()
    if not isinstance(proposal_id, str) or not ID.fullmatch(proposal_id) or action not in ACTIONS:
        raise ValueError("proposals.act needs a proposal id and approve, approve-share, keep, cancel or reject")
    done = _run(action, proposal_id)
    return done if "error" in done else listing()
