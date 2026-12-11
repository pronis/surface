"""The Morning page's row of links under the clock, and the calendar the suggestions clash with.

The links are the owner's ways out of the page: the vault's `Prospects` view (the
clippings the prospecting addon writes), Instructions (the notes steering its jobs, which
open in the cockpit's library: `library.py`), Tasks (the note `PRONIS_TASKS_FILE` names) and any he
adds in `PRONIS_MORNING_LINKS` (`Label|url` pairs separated by `;`). Only `http`,
`https` and `obsidian` links pass: the variable is his, but a link the page draws
is one click from running whatever its scheme opens.

The suggestions themselves (the store, the answers, the panel) belong to the hai-prospects
addon, which registers into `suggestions.py`. What stays here is what core needs with the
addon off: the folder and WHY.md paths, the links row, the clash check against the calendar
and the drawer's Calendar tab (`calendar`).
"""

from __future__ import annotations

import contextlib
import re
from datetime import date
from pathlib import Path
from urllib.parse import quote

from surface.pronis_env import env as read_env

from . import agenda, notes, statefile

LINKS_ENV = "PRONIS_MORNING_LINKS"
#: The view of the clippings, written beside them on first read.
VIEW = "Prospects.base"
SAFE_LINK = re.compile(r"^(https?|obsidian)://", re.I)
BASE = """filters:
  and:
    - file.inFolder("{folder}")
    - file.hasTag("clippings")
formulas:
  kind: if(file.hasTag("prospect/find"), "find", "news")
properties:
  score:
    displayName: Score
  why:
    displayName: Why
views:
  - type: table
    name: Newest
    order:
      - file.name
      - score
      - formula.kind
      - why
      - created
    sort:
      - property: created
        direction: DESC
      - property: score
        direction: DESC
  - type: cards
    name: Best
    filters:
      and:
        - score >= 8
    sort:
      - property: score
        direction: DESC
"""


def _num(value: object, default: int | float = 0) -> int | float:
    """A number a model wrote: "8/10" reads as 8, "7.5" as 7.5, anything else as `default`."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    if isinstance(value, str):
        m = re.match(r"\s*-?\d+(?:\.\d+)?", value)
        if not m:
            return default
        value = float(m.group())
    if value != value or value in (float("inf"), float("-inf")):
        return default
    return int(value) if float(value).is_integer() else value


def _norm(title: object) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(title).lower()).strip()


def _minutes(clock: object) -> int | None:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(clock or ""))
    return int(m[1]) * 60 + int(m[2]) if m else None


def clash_with(e: dict, day: list[dict]) -> str:
    """The first event of `day` overlapping suggestion `e`, as "title start"; "" if none."""
    start = _minutes(e.get("start"))
    if start is None:
        return ""
    end = _minutes(e.get("end"))
    end = end if end is not None and end > start else start + 60
    for c in day:
        c_start, c_end = _minutes(c["start"]), _minutes(c["end"])
        if c_start is not None and c_end is not None and start < c_end and c_start < end:
            return f"{c['title']} {c['start']}"
    return ""


def apply_calendar(pending: list[dict], profile: Path | None) -> list[dict]:
    """Drop the suggestions the calendar already holds (same title, same day: the owner is
    going) and mark `clash` on those overlapping an event of their day. No calendar, no change.

    shortcut: a title must match whole (case and punctuation aside), and a suggestion with no
    end is taken to last an hour; loosen either when a real calendar shows a miss."""
    if not pending:
        return pending
    try:
        wanted = sorted({date.fromisoformat(str(e["date"])) for e in pending})
    except ValueError:
        return pending
    on = agenda.days(profile, wanted)
    out = []
    for e in pending:
        day = on.get(date.fromisoformat(str(e["date"])), [])
        if any(_norm(c["title"]) == _norm(e.get("title")) for c in day):
            continue
        if label := clash_with(e, day):
            e = {**e, "clash": label}
        out.append(e)
    return out


def folder() -> Path:
    """The vault folder the prospecting jobs write and are steered from."""
    return notes.root() / read_env("PRONIS_PROSPECTS_FOLDER", "Prospects")


def _uri(vault: Path, relative: str) -> str:
    return f"obsidian://open?vault={quote(vault.name)}&file={quote(relative)}"


#: The owner's statement of what the work is for and in what order (batman's `WHY.md`),
#: read by the morning direction and the week review, opened from the links row.
WHY_ENV = "PRONIS_BRIEF_WHY"
DEFAULT_WHY = "~/.claude/WHY.md"


def why_path() -> Path:
    return Path(read_env(WHY_ENV) or DEFAULT_WHY).expanduser()


def links() -> list[dict]:
    """The row under the clock: Instructions, WHY.md, Tasks, then the owner's own; the drawer's
    tabs have their own buttons beside the clock."""
    vault = notes.root()
    out = []
    where = folder()
    if where.is_dir():
        view = where / VIEW
        if not view.exists():
            # A view he edits in Obsidian is his from then on: written once, never again.
            # Whole or not at all (a half file would count as his edit), and a vault
            # that cannot be written costs the view, never the row.
            with contextlib.suppress(OSError):
                statefile.write_text(view, BASE.format(folder=where.name))
        # The notes steering the jobs open in the cockpit's library, where they save.
        if (where / "Profile").is_dir():
            out.append({"label": "Instructions", "library": "instructions"})
    if why_path().is_file():
        # Opens in the cockpit's library, where it saves (library.py `why`).
        out.append({"label": "WHY.md", "doc": "why", "title": (
            "What your work is for, in order. The morning direction and the week review rank "
            "by it, and each section of your task list is read beside it")})
    tasks = Path(read_env("PRONIS_TASKS_FILE", "")).expanduser()
    if (tasks.suffix == ".md" and tasks.is_file()
            and tasks.resolve().is_relative_to(vault.resolve())):
        rel = tasks.resolve().relative_to(vault.resolve()).as_posix()
        # Named for what it holds, whatever the note itself is called.
        out.append({"label": "Tasks", "href": _uri(vault, rel)})
    for pair in read_env(LINKS_ENV, "").split(";"):
        label, _, href = pair.partition("|")
        if label.strip() and SAFE_LINK.match(href.strip()):
            out.append({"label": label.strip()[:40], "href": href.strip()})
    return out
