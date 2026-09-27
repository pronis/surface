"""The Skills tab behind the face: the coding lane's skills and their track record,
and the one write the owner makes on them, Approve (hai-os `docs/coding-lane.md`).

The record is the coding lane's own fold (`background/track_record.py`), read
from the summary it leaves on this box; nothing here recounts it. Approve moves
a drafted skill out of `staged/` into the owner's library, which is all
approving is: the lane reads a skill outside `staged/` as the owner's, and its
next fold calls it trusted rather than ready. Only a skill the record calls
*ready* moves, and never over one already there.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from hai_surface import library

SUMMARY = Path.home() / ".local" / "state" / "hai" / "coder" / "skills.json"
AGENT_SKILLS = Path.home() / ".agents" / "skills"
#: Every root the lane reads a skill from besides `staged/`: a name any of them
#: already carries would shadow, or be shadowed by, the approved one.
ACTIVE_ROOTS = (Path.home() / ".claude" / "skills", AGENT_SKILLS)
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


class SkillError(ValueError):
    """An Approve that must not happen, with the reason to show the owner."""


def index() -> dict:
    """The fold's summary as the tab shows it; an empty list before the lane ever ran."""
    try:
        skills = json.loads(SUMMARY.read_text(encoding="utf-8"))
    except FileNotFoundError:
        skills = []
    except ValueError:
        return {"error": f"{SUMMARY} is not the lane's summary; the next coding run rewrites it"}
    return {"skills": [s for s in skills if isinstance(s, dict)] if isinstance(skills, list) else []}


def approve(name: object) -> dict:
    """Move a ready skill out of `staged/`, refold, and answer with the new index."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise SkillError("not a skill name")
    entry = next((s for s in index().get("skills", []) if s.get("skill") == name), None)
    if entry is None or entry.get("state") != "ready" or not entry.get("staged"):
        raise SkillError(f"{name} is not ready: a drafted skill needs its passes, and its last run kept")
    staged = AGENT_SKILLS / "staged" / name
    if not (staged / "SKILL.md").is_file():
        raise SkillError(f"{staged} holds no SKILL.md")
    for root in ACTIVE_ROOTS:
        if (root / name).exists():
            raise SkillError(f"{root / name} already exists; approving would shadow one of the two")
    staged.rename(AGENT_SKILLS / name)
    refold()
    return index()


def refold() -> None:
    """Rerun the lane's fold, so the tab shows the skill as trusted without waiting
    for the next coding run. The fold is stdlib only, so this interpreter runs it."""
    script = library.root() / "background" / "track_record.py"
    proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60, check=False)
    if proc.returncode:
        raise SkillError(f"approved, but the record was not refolded: {proc.stderr.strip()[-300:]}")
