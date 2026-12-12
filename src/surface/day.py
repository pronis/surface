"""The evening half of the Morning page: what the day held, and the journal.

`read()` gathers the day from what the box already records: commits made
today in every repository under the code root, the time ActivityWatch saw the
owner at the desk and the applications it went to, and the coding and research
runs the agents made, and what the owner browsed in Brave: the tabs by time
(ActivityWatch's window title is the active tab's) and the sites by visits
(Brave's History database, copied first because Brave keeps it locked). Each
source that is missing (no ActivityWatch, no git, no Brave) is left out rather
than failing the page.

`save()` writes the owner's journal entry into `PRONIS_JOURNAL_DIR` (one
`YYYY-MM-DD.md` per day, the vault's "Daily Journal" folder on the owner's
box). The owner's `## Objective`, written in the morning (`save_objective`),
opens the note, the owner's `## Journal` follows it, and then the machine's
sections: the morning's direction (`set_morning`, which starts the note before any
save), then, from the first save, the day's summary and the local model's
reflection. A later save replaces only the owner's part, so the page's box
stays an editor of it; a save whose `base` no longer matches that part (it
was edited in Obsidian since) is answered with it instead of written. Every
write puts the note back in that order, so a note from before it, with the
journal last, is read the same and rewritten journal first. Each heading
carries the time its section was last written (`## The day · 17:02`), taken
when its text changes; a journal typed in Obsidian gets the time the note last
changed, when that was on the note's own day.
Unset, the journal is off and the page says so.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from surface import agent_spend, runs
from surface.pronis_env import env as read_env

MAX_ENTRY = 20_000
AW_URL = "http://127.0.0.1:5600/api/0"
AGENT_LANES = ("coder", "research")
#: Brave's History database; `PRONIS_BRAVE_HISTORY` points elsewhere (another profile).
BRAVE_HISTORY = "~/.config/BraveSoftware/Brave-Browser/Default/History"
INTERNAL = ("chrome:", "brave:", "about:", "file:", "chrome-extension:", "devtools:", "data:")
MAX_SITES, MAX_TITLES, MAX_TABS = 8, 15, 12
#: Chrome stores time as microseconds since 1601-01-01 UTC.
CHROME_EPOCH_S = 11_644_473_600
#: Where the owner's part of a journal note starts.
JOURNAL = "## Journal"
#: The owner's aim for the day, typed in the morning: the note's first section.
OBJECTIVE = "## Objective"
REFLECTION = "## Reflection #llmwritten"
MORNING = "## Morning #llmwritten"
THE_DAY = "## The day"
#: The machine's sections, in the order they follow the journal.
MACHINE = (MORNING, THE_DAY, REFLECTION)
FRONT_MATTER = re.compile(r"\A---\n.*?\n---\n", re.S)
#: The time a heading carries: when its section was last written, with the date
#: when that was after the note's own day (`## The day · 17:02`, `· 17 Oct 08:05`).
STAMP = re.compile(r" · ((?:\d{1,2} \S+ )?\d{1,2}:\d{2})$")


def code_root() -> Path:
    """`PRONIS_CODE_ROOT`, else the directory the composition is checked out in."""
    env = read_env("PRONIS_CODE_ROOT")
    return Path(env).expanduser() if env else Path(__file__).resolve().parents[4]


def journal_dir() -> Path | None:
    env = read_env("PRONIS_JOURNAL_DIR")
    return Path(env).expanduser() if env else None


def midnight(now: datetime | None = None) -> datetime:
    now = (now or datetime.now()).astimezone()
    # From the date, so the offset is the one in force at midnight: replace() would
    # keep now's, an hour off on the day the clocks change.
    return datetime.combine(now.date(), time.min).astimezone()


def parse_date(value: object, today: date | None = None) -> date | None:
    """A socket message's `date` as a day, never trusted: None when absent, an
    error unless it is a real YYYY-MM-DD no later than today. Today is returned
    as None, so it takes the live path."""
    if value is None:
        return None
    today = today or date.today()
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("date must be YYYY-MM-DD")
    try:
        found = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{value} is not a day") from None
    if found > today:
        raise ValueError(f"{value} is in the future")
    return None if found == today else found


def noon(found: date) -> datetime:
    """A moment inside `found`, local time: what the readers that take a `now` are given."""
    return datetime.combine(found, datetime.min.time()).replace(hour=12).astimezone()


def read(now: datetime | None = None) -> dict:
    start = midnight(now)
    # A past day is cut at its own midnight; today runs to now.
    end = midnight(start + timedelta(hours=36)) if start < midnight() else None
    return {
        "date": f"{start:%Y-%m-%d}",
        "commits": priced(commits(code_root(), start, end), code_root(), f"{start:%Y-%m-%d}"),
        "activity": activity(start, end),
        "runs": agent_runs(start, end),
        "browsing": browsing(start, end),
        "journal": journal(now),
    }


def journal(now: datetime | None = None) -> dict:
    """The owner's journal as the day's note holds it: what the page's box
    reads again whenever the Morning page comes on screen, without the rest of
    the day (pricing the agents' turns alone takes seconds)."""
    folder = journal_dir()
    note = folder / f"{midnight(now):%Y-%m-%d}.md" if folder else None
    written = bool(note and note.is_file())
    return {"on": folder is not None, "written": written,
            "text": _load(note)[1] if written else ""}


def journal_text(note: str) -> str:
    """The owner's part of a journal note: everything that is not front matter
    or a machine section, typed under `## Journal` or straight into the note."""
    return split(note)[1]


def split(note: str) -> tuple[str, str, dict[str, str], dict[str, str]]:
    """A note as (front matter, the owner's text, {machine heading: its text},
    {heading: the time it carries}).

    A machine section is one of ours or any heading tagged `#llmwritten`, and runs
    to the next `## ` heading of any kind; whatever else the note holds is the
    owner's, so nothing typed in Obsidian is lost when the note is written back.
    Headings are keyed without their time, which `compose` puts back."""
    front = m.group(0) if (m := FRONT_MATTER.match(note)) else ""
    owner: list[str] = []
    sections: dict[str, list[str]] = {}
    stamps: dict[str, str] = {}
    into = owner
    for line in note[len(front):].splitlines():
        heading, at = _unstamp(line.rstrip())
        # The vault tags a machine-written part `#llmwritten`, ours or pasted in by hand.
        if (heading in MACHINE or heading == OBJECTIVE
                or (heading.startswith("## ") and "#llmwritten" in heading)):
            # Obsidian Sync merges two boxes' writes of one note into both copies of a
            # section (2026-12-10): the newer stays, the other is dropped.
            if heading in sections and _stamp_key(at) < _stamp_key(stamps.get(heading)):
                into = []
                continue
            into = sections[heading] = []
        elif heading == JOURNAL or line.startswith("## "):
            if into is not owner and owner and owner[-1].strip():
                owner.append("")  # owner text from apart in the note stays a paragraph apart
            into = owner
            if heading != JOURNAL:
                owner.append(line)
                continue
        else:
            into.append(line)
            continue
        if at:
            stamps[heading] = at
    return (front, "\n".join(owner).strip(),
            {h: _one_copy(h, "\n".join(lines).strip()) for h, lines in sections.items()}, stamps)


def _one_copy(heading: str, text: str) -> str:
    """Our own section as one box wrote it. Both boxes writing it before Obsidian Sync
    carried either leaves both bodies under the one heading, two blank lines apart,
    which no writer of ours puts inside a section (2026-12-11); the first is kept.
    A section the owner tagged himself is his text and stays whole."""
    return text.split("\n\n\n", 1)[0].rstrip() if heading in MACHINE else text


def _stamp_key(at: str | None) -> tuple:
    """A heading's time in order: none, then the note's own day, then a later day."""
    if not at:
        return (0,)
    if " " not in at:
        return (1, at.zfill(5))
    d, month, hm = at.split()
    # shortcut: a 31 Dec note rewritten on 1 Jan sorts the January copy first; the
    # note's own date would settle it if two boxes ever collide across New Year.
    try:
        return (2, datetime.strptime(month, "%b").month, int(d), hm.zfill(5))
    except ValueError:
        return (2, 0, int(d), hm.zfill(5))


def _unstamp(line: str) -> tuple[str, str | None]:
    if line.startswith("## ") and (m := STAMP.search(line)):
        return line[:m.start()], m.group(1)
    return line, None


def compose(front: str, owner: str, sections: dict[str, str],
            stamps: dict[str, str] | None = None) -> str:
    """The note in its order: front matter, the owner's objective, the owner's
    journal, then the machine's sections, ours in their order and then any other
    tagged one as it came, each heading with the time its section was written. The
    journal heading is written even while it is empty, so the morning's note already
    has the place to write in."""
    stamps = stamps or {}

    def head(h: str) -> str:
        return f"{h} · {stamps[h]}" if stamps.get(h) else h

    aim = f"{head(OBJECTIVE)}\n\n{sections[OBJECTIVE]}\n\n" if sections.get(OBJECTIVE) else ""
    text = f"{front}\n{aim}{head(JOURNAL)}\n" if front else f"{aim}{head(JOURNAL)}\n"
    text += f"\n{owner}\n" if owner else ""
    order = ([h for h in MACHINE if h in sections]
             + [h for h in sections if h not in MACHINE and h != OBJECTIVE])
    return text + "".join(f"\n{head(h)}\n\n{sections[h]}\n" for h in order if sections[h])


def stamp(written: datetime, note_day: date) -> str:
    """A heading's time: the hour, and the date too when written after the note's day."""
    return f"{written:%H:%M}" if written.date() == note_day else f"{written:%-d %b %H:%M}"


def _written() -> datetime:
    return datetime.now().astimezone()


def _restamp(stamps: dict[str, str], before: dict[str, str], after: dict[str, str],
             note_day: date) -> dict[str, str]:
    # Only a section whose text changed is written now: a rewrite that leaves it
    # as it was keeps the time it was first written.
    at = stamp(_written(), note_day)
    return stamps | {h: at for h, t in after.items() if t and t != before.get(h)}


def repositories(root: Path) -> list[Path]:
    """Every git checkout one or two levels under `root` (the composition keeps its
    sidecars inside itself), once each: a rename keeps the old name as a link, so a
    checkout reached through one is listed by its real path."""
    found: dict[Path, Path] = {}
    for level in (root.glob("*/.git"), root.glob("*/*/.git")):
        for g in level:
            real = g.parent.resolve()
            if g.parent == root / real.relative_to(root.resolve()) or real not in found:
                found[real] = g.parent
    return sorted(found.values())


_SHORTSTAT = re.compile(
    r"(\d+) files? changed(?:, (\d+) insertions?\(\+\))?(?:, (\d+) deletions?\(-\))?")


def commits(root: Path, since: datetime, until: datetime | None = None) -> list[dict]:
    """Commits since `since` (and before `until`, for a past day) per repository,
    newest first, by whoever this checkout commits as. Each repository carries its
    `subjects`, the first line of each commit's `notes` (body, "" when none) and
    the `changed` totals {files, added, removed}. Repositories with none are left out.
    `PRONIS_GIT_AUTHORS` (comma-separated emails) replaces that checkout's own email
    when the owner commits under more than one, as from each of two boxes."""
    repos = repositories(root)
    authors = [a.strip() for a in read_env("PRONIS_GIT_AUTHORS", "").split(",") if a.strip()]
    with ThreadPoolExecutor(max_workers=8) as pool:
        found = list(pool.map(lambda repo: _repo_commits(root, repo, since, until, authors), repos))
    out = [r for r in found if r]
    return sorted(out, key=lambda r: -len(r["subjects"]))


def _repo_commits(root: Path, repo: Path, since: datetime, until: datetime | None,
                  authors: list[str] | None = None) -> dict | None:
    try:
        me = authors or [subprocess.run(["git", "-C", str(repo), "config", "user.email"],
                                        capture_output=True, text=True, timeout=5).stdout.strip()]
        if not any(me):
            return None  # no identity: an empty --author would take everyone's commits as ours
        # --branches --remotes, not --all: --all walks the stash, whose
        # "index on main" commits are not work anyone did.
        log = subprocess.run(
            ["git", "-C", str(repo), "log", "--branches", "--remotes", "--no-merges",
             f"--since={since.isoformat()}", "--shortstat", "--format=%x1e%s%x1f%b%x1f",
             *([f"--until={until.isoformat()}"] if until else []),
             # Several --author match any of them; --fixed-strings keeps an email's
             # `.` and `+` literal.
             "--fixed-strings", *(f"--author={a}" for a in me if a)],
            capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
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
    if not subjects:
        return None
    return {"repo": repo.relative_to(root).as_posix(), "subjects": subjects,
            "notes": notes, "changed": changed}


def priced(rows: list[dict], root: Path, day: str,
           claude: dict[tuple[str, tuple[str, ...]], float] | None = None,
           omp: dict[str, dict] | None = None) -> list[dict]:
    """Each repository's agent cost that day as `cost`, by where each turn worked
    (the deepest repository holding it, so a sidecar is not the composition): a Claude Code
    turn goes to the repositories its tool calls worked in (`agent_spend._places`),
    split evenly, and to its cwd when none is a repository; an omp turn to its cwd.
    `subscription_usd` is Claude Code at API list price, which the flat plan never
    bills; `paid_usd` is money an omp session spent; `local_tokens` what it ran on
    the local model. A source that saw nothing is left out, and so is `cost`."""
    claude = agent_spend.SHARED.by_place(day) if claude is None else claude
    omp = agent_spend.omp_by_cwd(day) if omp is None else omp
    by_name = {r["repo"]: r for r in rows}
    # Every repository, not only the day's: a sidecar with no commit must not
    # hand its cost to the composition around it.
    homes = sorted((p.as_posix() for p in repositories(root)), key=len, reverse=True)

    def home(path: str) -> str | None:
        path = os.path.realpath(path)  # a turn that ran under a renamed folder's old name
        return next((h for h in homes if path == h or path.startswith(h + "/")), None)

    def owner(cwd: str) -> dict | None:
        found = home(cwd)
        return by_name.get(Path(found).relative_to(root).as_posix()) if found else None

    totals: dict[str, dict] = {}
    for (cwd, places), usd in claude.items():
        # A scratch file or /tmp is no repository's work: only repositories count.
        worked = {h for p in places if (h := home(p))} or {home(cwd)} - {None}
        for h in worked:
            if (r := owner(h)) is not None:
                cost = totals.setdefault(r["repo"], {})
                cost["subscription_usd"] = cost.get("subscription_usd", 0.0) + usd / len(worked)
    for cwd, seen in omp.items():
        if (r := owner(cwd)) is not None:
            cost = totals.setdefault(r["repo"], {})
            for key, value in seen.items():
                cost[key] = cost.get(key, 0) + value
    for r in rows:
        cost = {k: round(v, 2) if k.endswith("_usd") else v
                for k, v in totals.get(r["repo"], {}).items() if v}
        if cost:
            r["cost"] = cost
    return rows


def browsing(start: datetime, end: datetime | None = None) -> dict | None:
    """What the owner browsed: `tabs`, the active tab titles with seconds from
    ActivityWatch's window bucket (like `activity`, not cut by afk time), and
    from Brave's History the `sites` by visits and the `titles` visited, which
    stand in for `tabs` when ActivityWatch is down. None when neither exists."""
    web = _history(start, end) or {"visits": 0, "sites": [], "titles": []}
    web["tabs"] = _tabs(start, end)
    return web if web["tabs"] or web["sites"] else None


def _tabs(start: datetime, end: datetime | None = None) -> list[list]:
    try:
        windows = _events("currentwindow", start, end)
    except (OSError, ValueError):
        return []
    seconds = Counter()
    for e in windows:
        data = e.get("data", {})
        if "brave" in (data.get("app") or "").lower():
            title = (data.get("title") or "").removesuffix(" - Brave").strip()
            if title:
                seconds[title[:100]] += e["duration"]
    return [[t, round(s)] for t, s in seconds.most_common(MAX_TABS) if s >= 1]


def _history(start: datetime, end: datetime | None = None) -> dict | None:
    """Brave's History since `start`. Brave holds the file locked, so a copy
    (with its -wal) is read and dropped. None when there is no such file."""
    source = Path(read_env("PRONIS_BRAVE_HISTORY") or BRAVE_HISTORY).expanduser()
    if not source.is_file():
        return None
    since = int((start.timestamp() + CHROME_EPOCH_S) * 1_000_000)
    until = int((end.timestamp() + CHROME_EPOCH_S) * 1_000_000) if end else 2**62
    try:
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "History"
            for suffix in ("", "-wal"):
                if (src := source.with_name(source.name + suffix)).is_file():
                    shutil.copy(src, copy.with_name(copy.name + suffix))
            db = sqlite3.connect(f"file:{copy}?mode=ro", uri=True)
            try:
                rows = db.execute(
                    "SELECT u.url, u.title FROM visits v JOIN urls u ON u.id = v.url "
                    "WHERE v.visit_time >= ? AND v.visit_time < ? ORDER BY v.visit_time DESC",
                    (since, until)).fetchall()
            finally:
                db.close()
    except (OSError, sqlite3.Error):
        return None
    sites, titles = Counter(), {}
    for url, title in rows:
        if url.startswith(INTERNAL):
            continue
        sites[urlsplit(url).hostname or url] += 1
        if (title := (title or "").strip()):
            titles.setdefault(title[:100], None)
    return {"visits": sum(sites.values()), "sites": sites.most_common(MAX_SITES),
            "titles": list(titles)[:MAX_TITLES]}


def _get(path: str):
    with urllib.request.urlopen(f"{AW_URL}/{path}".replace("+", "%2B"), timeout=5) as response:
        return json.load(response)


def _events(kind: str, start: datetime, end: datetime | None = None) -> list[dict]:
    """Every event of ActivityWatch bucket type `kind`: this box's bucket and each
    one aw-sync imported from another box (D.93), so the day spans both."""
    span = f"start={start.isoformat()}" + (f"&end={end.isoformat()}" if end else "")
    # `_host` is the bucket's own hostname field: an imported bucket's suffix is unreliable (D.93).
    return [{**e, "_host": (info or {}).get("hostname") or bucket}
            for bucket, info in _get("buckets/").items() if (info or {}).get("type") == kind
            for e in _get(f"buckets/{bucket}/events?{span}&limit=-1")]


# What is on screen when no app is: time "in" these is the desk itself, never work.
DESKTOP_APPS = frozenset({"plasmashell", "org.omarchy.screensaver"})


def _span(e: dict) -> tuple[float, float]:
    at = datetime.fromisoformat(e["timestamp"]).timestamp()
    return at, at + e["duration"]


def _merged(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _overlap(span: tuple[float, float], spans: list[tuple[float, float]]) -> float:
    a, b = span
    return sum(max(0.0, min(b, y) - max(a, x)) for x, y in spans if x < b and y > a)


def activity(start: datetime, end: datetime | None = None) -> dict | None:
    """Seconds at the desk (ActivityWatch's not-afk time, one minute counted once
    however many boxes saw it) and the applications with the most focused time while
    the owner was there, across every box. None when ActivityWatch is not running."""
    try:
        afk = _events("afkstatus", start, end)
        windows = _events("currentwindow", start, end)
    except (OSError, ValueError):
        return None
    # Each box's present time, merged; a minute both boxes saw the owner counts once.
    present: dict[str, list[tuple[float, float]]] = {}
    for e in afk:
        if e.get("data", {}).get("status") == "not-afk":
            present.setdefault(e["_host"], []).append(_span(e))
    present = {host: _merged(spans) for host, spans in present.items()}
    active = sum(b - a for a, b in _merged([s for spans in present.values() for s in spans]))
    # A window counts only while its own box saw the owner: the composition left in front all
    # night, or the bare desktop, is not where the day went.
    apps = Counter()
    # What the window said, for the evening reflection: where the time went inside
    # a browser or a terminal. Private text; it stays on this box with the local model.
    titles = Counter()
    for e in windows:
        data = e.get("data", {})
        app = data.get("app") or "?"
        if app in DESKTOP_APPS:
            continue
        seen = _overlap(_span(e), present.get(e["_host"], []))
        if not seen:
            continue
        apps[app] += seen
        if data.get("title"):
            titles[f"{app}: {data['title'][:80]}"] += seen
    return {"active_s": round(active), "apps": [[a, round(s)] for a, s in apps.most_common(5)],
            "titles": [[t, round(s)] for t, s in titles.most_common(8) if s >= 60]}


def agent_runs(start: datetime, end: datetime | None = None) -> dict:
    # A lane may write a naive time; it is the box's local time.
    today = [r for r in runs.read() if r["lane"] in AGENT_LANES and r.get("at")
             and start <= (at := datetime.fromisoformat(r["at"]).astimezone())
             and (end is None or at < end)]
    return {"count": len(today), "cost_usd": round(sum(r.get("cost_usd") or 0 for r in today), 2)}


def _hours(seconds: int) -> str:
    h, m = divmod(round(seconds / 60), 60)
    return f"{h} h {m:02d}" if h else f"{m} min"


def summary(day: dict, work: dict | None = None) -> str:
    """The day as Markdown bullets, for the head of the journal note. `work` is
    `brief.work`'s summaries: a repository that has one is told by it, not by
    its commit subjects."""
    resumes = (work or {}).get("repos") or {}
    lines = []
    if day["activity"]:
        apps = ", ".join(a for a, _ in day["activity"]["apps"][:3])
        lines.append(f"- {_hours(day['activity']['active_s'])} at the desk, mostly in {apps}.")
    total = sum(len(r["subjects"]) for r in day["commits"])
    if total:
        lines.append(f"- {total} commits in {len(day['commits'])} repositories"
                     + (f": {work['overall']}" if (work or {}).get("overall") else ":"))
        for r in day["commits"]:
            if resumes.get(r["repo"]):
                lines.append(f"  - {r['repo']} ({len(r['subjects'])}): {resumes[r['repo']]}")
                continue
            lines.append(f"  - {r['repo']}: " + "; ".join(r["subjects"][:5])
                         + (f" (+{len(r['subjects']) - 5} more)" if len(r["subjects"]) > 5 else ""))
    web = day.get("browsing")
    if web and web["tabs"]:
        lines.append("- Longest in Brave: " + "; ".join(t for t, _ in web["tabs"][:3]) + ".")
    elif web and web["sites"]:
        lines.append("- Browsed " + ", ".join(f"{d} ({n})" for d, n in web["sites"][:5]) + ".")
    if day["runs"]["count"]:
        lines.append(f"- {day['runs']['count']} agent runs (coding and research), "
                     f"${day['runs']['cost_usd']:.2f}.")
    return "\n".join(lines) or "- Nothing recorded."


def save(text: str, base: str = "", now: datetime | None = None,
         reflection: str | None = None, work: dict | None = None) -> dict:
    """Write `text` as the day's `## Journal` section. `base` is the section as
    the page last read it; a note whose section differs is left alone and its
    section returned as `conflict`, so the page can show it and ask again."""
    text, now, note = _entry(text, now)
    if note.is_file():
        front, owner, sections, stamps = _load(note)
        if owner != (base or "").strip():
            return {"note": note.name, "conflict": owner}
        new = {} if THE_DAY in sections else _machine(now, reflection, work)
        # A note the morning started: the day's facts join it now.
        stamps = _restamp(stamps, {JOURNAL: owner, **sections}, {JOURNAL: text, **new},
                          now.date())
        _write_atomic(note, compose(front, text, sections | new, stamps))
        _load(note)  # records the saved text as this box's to keep
        return {"note": note.name, "created": False}
    machine = _machine(now, reflection, work)
    # Exclusive create: two saves racing can never both write a fresh note.
    with note.open("x", encoding="utf-8") as f:
        f.write(compose(_front(now, note.parent), text, machine,
                        _restamp({}, {}, {JOURNAL: text, **machine}, now.date())))
    _load(note)
    return {"note": note.name, "created": True}


def save_objective(text: str, base: str = "", now: datetime | None = None) -> dict:
    """Write `text` as the day's `## Objective`, the note's first section, with the
    same `base` check as `save`. The rest of the note is left as it is."""
    text, now, note = _entry(text, now)
    new = {OBJECTIVE: text}
    if note.is_file():
        front, owner, sections, stamps = _load(note)
        if sections.get(OBJECTIVE, "") != (base or "").strip():
            return {"note": note.name, "conflict": sections.get(OBJECTIVE, "")}
        _write_atomic(note, compose(front, owner, sections | new,
                                    _restamp(stamps, sections, new, now.date())))
        _load(note)  # records the saved text as this box's to keep
        return {"note": note.name, "created": False}
    with note.open("x", encoding="utf-8") as f:
        f.write(compose(_front(now, note.parent), "", new, _restamp({}, {}, new, now.date())))
    _load(note)
    return {"note": note.name, "created": True}


def objective(now: datetime | None = None) -> dict:
    """The day's objective as the note holds it, for the morning's box."""
    folder = journal_dir()
    note = folder / f"{midnight(now):%Y-%m-%d}.md" if folder else None
    text = _load(note)[2].get(OBJECTIVE, "") if note and note.is_file() else ""
    return {"on": folder is not None, "text": text}


def _entry(text: str, now: datetime | None) -> tuple[str, datetime, Path]:
    # What every save from the page checks first; the day's note may not exist yet.
    folder = journal_dir()
    if folder is None:
        raise ValueError("no journal folder: set PRONIS_JOURNAL_DIR in ~/.config/pronis/surface.env")
    text = (text or "").strip()
    if not text:
        raise ValueError("the entry is empty")
    if len(text) > MAX_ENTRY:
        raise ValueError(f"the entry is over {MAX_ENTRY} characters")
    now = (now or datetime.now()).astimezone()
    folder.mkdir(parents=True, exist_ok=True)
    return text, now, folder / f"{now:%Y-%m-%d}.md"


def _machine(now: datetime, reflection: str | None, work: dict | None) -> dict[str, str]:
    # The reflection is the local model's: its own section, tagged as the
    # vault tags a machine-written part.
    return {THE_DAY: summary(read(now), work), **({REFLECTION: reflection} if reflection else {})}


def _write_atomic(note: Path, text: str) -> None:
    # Temp file then rename: Obsidian or Syncthing never reads a half-written note.
    # One temp file per thread: the page's reads can heal the same note at once.
    tmp = note.with_name(f".{note.name}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(note)


def _load(note: Path) -> tuple[str, str, dict[str, str], dict[str, str]]:
    """The note split, with the owner's objective and journal put back where a
    sync emptied them, and the note rewritten when one was.

    Every box running the surface writes the day's note into its copy of the
    vault, and Obsidian Sync can carry one box's copy over another's whole: a box
    that started the note afresh dropped the objective typed on the other at 10:16
    (2026-11-16). So each box keeps, outside the vault, the last non-empty text it
    has seen of both sections, with their times; a section that comes back empty
    gets it again. A different non-empty text is an edit made elsewhere: it wins
    and becomes what is kept."""
    front, owner, sections, stamps = split(note.read_text(encoding="utf-8"))
    kept_file = _kept_file(note)
    try:
        kept = json.loads(kept_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        kept = {}
    seen = {OBJECTIVE: [sections.get(OBJECTIVE, ""), stamps.get(OBJECTIVE)],
            JOURNAL: [owner, stamps.get(JOURNAL)]}
    # shortcut: a section emptied on purpose in Obsidian comes back too (the page
    # refuses an empty save); a tombstone is the upgrade if that ever bites.
    lost = [h for h, (text, _) in seen.items() if not text and kept.get(h, ["", None])[0]]
    for heading in lost:
        text, at = seen[heading] = kept[heading]
        if heading == OBJECTIVE:
            sections = {OBJECTIVE: text, **sections}
        else:
            owner = text
        if at:
            stamps = stamps | {heading: at}
    now_kept = {h: v for h, v in seen.items() if v[0]}
    if now_kept != kept:
        kept_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = kept_file.with_name(f".{kept_file.name}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(now_kept, ensure_ascii=False), encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(kept_file)
    if lost:
        _write_atomic(note, compose(front, owner, sections, stamps))
    return front, owner, sections, stamps


def _kept_file(note: Path) -> Path:
    # This box's own state, never the vault, which is what the sync overwrites.
    base = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser()
    return base / "pronis" / "journal" / f"{note.stem}.json"


def _front(now: datetime, folder: Path) -> str:
    return (f"---\ndescription: Journal for {now:%A %-d %B %Y}.\n"
            f'categories: ["[[{folder.name}]]"]\n---\n')


def set_reflection(text: str, now: datetime | None = None) -> str | None:
    """Put `text` in the day's note as its reflection section, when the note
    exists; the first journal save writes it otherwise. The owner's
    journal and the day's facts are left as they are. Returns the note's
    name, or None when there is no note (or no journal folder) yet."""
    return _set_section({REFLECTION: text.strip()}, now)


def set_morning(text: str, now: datetime | None = None) -> str | None:
    """Put the morning's direction in the day's note, the first of the machine's
    sections; the note is started when the morning comes before any journal
    save. Returns the note's name, or None when the journal is off."""
    return _set_section({MORNING: text.strip()}, now, start=True)


def set_evening(reflection: str | None, now: datetime | None = None,
                work: dict | None = None) -> str | None:
    """The day's facts, and the evening's reflection when there is one, into the
    day's note, started when there is none: a journal typed only in Obsidian gets
    them too, without a save from the page. The facts are read afresh each time;
    a reflection already in the note stays when none is given. Returns the note's
    name, or None when the journal is off."""
    now = (now or datetime.now()).astimezone()
    sections = {THE_DAY: summary(read(now), work)}
    return _set_section(sections | ({REFLECTION: reflection.strip()} if reflection else {}),
                        now, start=True)


def _set_section(new: dict[str, str], now: datetime | None, start: bool = False) -> str | None:
    folder = journal_dir()
    now = (now or datetime.now()).astimezone()
    note = folder / f"{now:%Y-%m-%d}.md" if folder else None
    if note is None:
        return None
    if not note.is_file():
        if not start:
            return None
        folder.mkdir(parents=True, exist_ok=True)
        try:
            with note.open("x", encoding="utf-8") as f:
                f.write(compose(_front(now, folder), "", new, _restamp({}, {}, new, now.date())))
            _load(note)
            return note.name
        except FileExistsError:  # a journal save won the race: add to its note
            pass
    front, owner, sections, stamps = _load(note)
    stamps = _restamp(stamps, sections, new, now.date())
    typed = datetime.fromtimestamp(note.stat().st_mtime).astimezone()
    if owner and JOURNAL not in stamps and typed.date() == now.date():
        # Typed in Obsidian: every machine write stamps a journal it finds, so the
        # note's last change before this one was the owner's. A change on a later
        # day could be anyone's (a sync, a backfill) and is left without a time.
        stamps[JOURNAL] = stamp(typed, now.date())
    _write_atomic(note, compose(front, owner, sections | new, stamps))
    return note.name
