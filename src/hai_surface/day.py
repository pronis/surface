"""The evening half of the Morning page: what the day held, and the journal.

`read()` gathers the day from what the box already records: commits made
today in every repository under the code root, the time ActivityWatch saw the
owner at the desk and the applications it went to, and the coding and research
runs the agents made. Each source that is missing (no ActivityWatch, no git)
is left out rather than failing the page.

`save()` writes the owner's journal entry into `HAI_JOURNAL_DIR` (one
`YYYY-MM-DD.md` per day, the vault's "Daily Journal" folder on the owner's
box). The first save of a day writes the note with the day's summary above
the entry; a later save appends the new text under its own time heading, so
nothing written earlier is ever replaced. Unset, the journal is off and the
page says so.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

from hai_surface import runs

MAX_ENTRY = 20_000
AW_URL = "http://127.0.0.1:5600/api/0"
AGENT_LANES = ("coder", "research")


def code_root() -> Path:
    """`HAI_CODE_ROOT`, else the directory hai-os is checked out in."""
    env = os.environ.get("HAI_CODE_ROOT")
    return Path(env).expanduser() if env else Path(__file__).resolve().parents[4]


def journal_dir() -> Path | None:
    env = os.environ.get("HAI_JOURNAL_DIR")
    return Path(env).expanduser() if env else None


def midnight(now: datetime | None = None) -> datetime:
    now = (now or datetime.now()).astimezone()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def read(now: datetime | None = None) -> dict:
    start = midnight(now)
    folder = journal_dir()
    note = folder / f"{start:%Y-%m-%d}.md" if folder else None
    return {
        "commits": commits(code_root(), start),
        "activity": activity(start),
        "runs": agent_runs(start),
        "journal": {"on": folder is not None, "written": bool(note and note.is_file())},
    }


def repositories(root: Path) -> list[Path]:
    """Every git checkout one or two levels under `root` (hai-os keeps its
    sidecars inside itself)."""
    found = []
    for level in (root.glob("*/.git"), root.glob("*/*/.git")):
        found += [g.parent for g in level]
    return sorted(set(found))


_SHORTSTAT = re.compile(
    r"(\d+) files? changed(?:, (\d+) insertions?\(\+\))?(?:, (\d+) deletions?\(-\))?")


def commits(root: Path, since: datetime, until: datetime | None = None) -> list[dict]:
    """Commits since `since` (and before `until`, for a past day) per repository,
    newest first, by whoever this checkout commits as. Each repository carries its
    `subjects`, the first line of each commit's `notes` (body, "" when none) and
    the `changed` totals {files, added, removed}. Repositories with none are left out."""
    out = []
    for repo in repositories(root):
        try:
            me = subprocess.run(["git", "-C", str(repo), "config", "user.email"],
                                capture_output=True, text=True, timeout=5).stdout.strip()
            # --branches --remotes, not --all: --all walks the stash, whose
            # "index on main" commits are not work anyone did.
            log = subprocess.run(
                ["git", "-C", str(repo), "log", "--branches", "--remotes", "--no-merges",
                 f"--since={since.isoformat()}", "--shortstat", "--format=%x1e%s%x1f%b%x1f",
                 *([f"--until={until.isoformat()}"] if until else []),
                 *([f"--author={me}"] if me else [])],
                capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            continue
        subjects, notes, changed = [], [], {"files": 0, "added": 0, "removed": 0}
        for chunk in log.stdout.split("\x1e")[1:]:
            subject, body, stat = (chunk.split("\x1f") + ["", ""])[:3]
            if not subject.strip():
                continue
            subjects.append(subject.strip())
            notes.append(next((ln.strip() for ln in body.splitlines() if ln.strip()), ""))
            if m := _SHORTSTAT.search(stat):
                changed["files"] += int(m[1])
                changed["added"] += int(m[2] or 0)
                changed["removed"] += int(m[3] or 0)
        if subjects:
            out.append({"repo": repo.relative_to(root).as_posix(), "subjects": subjects,
                        "notes": notes, "changed": changed})
    return sorted(out, key=lambda r: -len(r["subjects"]))


def _events(bucket: str, start: datetime, end: datetime | None = None) -> list[dict]:
    span = f"start={start.isoformat()}" + (f"&end={end.isoformat()}" if end else "")
    url = f"{AW_URL}/buckets/{bucket}/events?{span}&limit=-1"
    with urllib.request.urlopen(url.replace("+", "%2B"), timeout=5) as response:
        return json.load(response)


def activity(start: datetime, end: datetime | None = None) -> dict | None:
    """Seconds at the desk (ActivityWatch's not-afk time) and the applications
    with the most focused time. None when ActivityWatch is not running."""
    host = socket.gethostname()
    try:
        afk = _events(f"aw-watcher-afk_{host}", start, end)
        windows = _events(f"aw-watcher-window_{host}", start, end)
    except (OSError, ValueError):
        return None
    active = sum(e["duration"] for e in afk if e.get("data", {}).get("status") == "not-afk")
    # ponytail: focused time includes minutes away from a window left in front,
    # intersect with the afk bucket if the split ever needs to be exact.
    apps = Counter()
    for e in windows:
        apps[e.get("data", {}).get("app") or "?"] += e["duration"]
    # What the window said, for the evening reflection: where the time went inside
    # a browser or a terminal. Private text; it stays on this box with the local model.
    titles = Counter()
    for e in windows:
        data = e.get("data", {})
        if data.get("title"):
            titles[f"{data.get('app') or '?'}: {data['title'][:80]}"] += e["duration"]
    return {"active_s": round(active), "apps": [[a, round(s)] for a, s in apps.most_common(5)],
            "titles": [[t, round(s)] for t, s in titles.most_common(8) if s >= 60]}


def agent_runs(start: datetime) -> dict:
    # A lane may write a naive time; it is the box's local time.
    today = [r for r in runs.read() if r["lane"] in AGENT_LANES and r.get("at")
             and datetime.fromisoformat(r["at"]).astimezone() >= start]
    return {"count": len(today), "cost_usd": round(sum(r.get("cost_usd") or 0 for r in today), 2)}


def _hours(seconds: int) -> str:
    h, m = divmod(round(seconds / 60), 60)
    return f"{h} h {m:02d}" if h else f"{m} min"


def summary(day: dict) -> str:
    """The day as Markdown bullets, for the head of the journal note."""
    lines = []
    if day["activity"]:
        apps = ", ".join(a for a, _ in day["activity"]["apps"][:3])
        lines.append(f"- {_hours(day['activity']['active_s'])} at the desk, mostly in {apps}.")
    total = sum(len(r["subjects"]) for r in day["commits"])
    if total:
        lines.append(f"- {total} commits in {len(day['commits'])} repositories:")
        for r in day["commits"]:
            lines.append(f"  - {r['repo']}: " + "; ".join(r["subjects"][:5])
                         + (f" (+{len(r['subjects']) - 5} more)" if len(r["subjects"]) > 5 else ""))
    if day["runs"]["count"]:
        lines.append(f"- {day['runs']['count']} agent runs (coding and research), "
                     f"${day['runs']['cost_usd']:.2f}.")
    return "\n".join(lines) or "- Nothing recorded."


def save(text: str, now: datetime | None = None, reflection: str | None = None) -> dict:
    folder = journal_dir()
    if folder is None:
        raise ValueError("no journal folder: set HAI_JOURNAL_DIR in ~/.config/hai/surface.env")
    text = (text or "").strip()
    if not text:
        raise ValueError("the entry is empty")
    if len(text) > MAX_ENTRY:
        raise ValueError(f"the entry is over {MAX_ENTRY} characters")
    now = (now or datetime.now()).astimezone()
    folder.mkdir(parents=True, exist_ok=True)
    note = folder / f"{now:%Y-%m-%d}.md"
    if note.is_file():
        with note.open("a", encoding="utf-8") as f:
            f.write(f"\n### {now:%H:%M}\n\n{text}\n")
        return {"note": note.name, "appended": True}
    # The reflection is the local model's: its own section, tagged as the
    # vault tags a machine-written part, between the day's facts and the owner's words.
    machine = f"## Reflection #llmwritten\n\n{reflection}\n\n" if reflection else ""
    body = (f"---\ndescription: Journal for {now:%A %-d %B %Y}.\n"
            f'categories: ["[[{folder.name}]]"]\n---\n\n'
            f"## The day\n\n{summary(read(now))}\n\n{machine}"
            f"## Journal\n\n### {now:%H:%M}\n\n{text}\n")
    # Exclusive create: two saves racing can never both write a fresh note.
    with note.open("x", encoding="utf-8") as f:
        f.write(body)
    return {"note": note.name, "appended": False}

