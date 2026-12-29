"""The Morning page's week review: the last finished work week, read from its journal notes.

Each workday's note (every ISO weekday not in `PRONIS_WEEKEND_DAYS`) is read whole, minus its
front matter: what the owner wrote, the morning direction, the day's facts and the evening
reflection. One short model call per day boils a note down, then one call writes the week
(`stages.Pipeline`), on the model the Morning picker names, through `brief.chat`, like the
dawn text that already reads the same notes. The owner's `WHY.md` is passed as written, so
the week is measured against what the work is for. The week is told as its threads, never as
a walk through the days: an answer naming two weekdays or more is asked for once more.

The week is the current one on a weekend day and the one before on a workday, so it is
always a week that is over. Its text is kept in the brief cache under
`week-<its Monday>`, so the `week-review` job writes it once and the page only reads it;
a failure is returned, never kept. It is also written into the journal folder as the week's
own note, `YYYY-Www.md` beside the day notes, so the week can be read in Obsidian: a kept
week whose note is missing gets one, a note already there is the owner's and is left, and
only the ↻ button (`force`) writes it again.
"""

from __future__ import annotations

import re
import threading
from datetime import date, datetime, timedelta

from surface import brief, day, prospects, stages

#: A long day's note is cut here: five of them still fit a small model's context once boiled down.
MAX_NOTE_CHARS = 12000

DAY_SYSTEM = (
    "From one day of the owner's journal, say in 2 to 4 short sentences what the day held: "
    "what the owner worked on, what moved, and how the owner said the "
    "day felt, in the owner's own words where the note has them. Use only the note."
)
WEEK_SYSTEM = (
    "You write the owner a look back at the work week from the notes given, one per day, "
    "and the owner's WHY when given: what the work is for and in what order. "
    "5 to 8 short sentences addressed to 'you', each on its own line. Read the week as one "
    "span, never day by day: no sentence is about a single day, and no weekday or date is "
    "named. Group what the notes share into the week's few threads: what the week was "
    "about and what moved across it, then one pattern across the days (energy, focus, where "
    "the time went), read with the WHY when it is given: what the work is for, never a score "
    "the week failed. A number is a total for the "
    "week or left out, never one day's figure. End with at most one thing the next week "
    "could hold, offered as 'you could', never an order: no 'should', 'must' or 'begin by'. "
    "Each sentence starts with a capital letter and ends with a full stop. Use only the "
    "notes, praise nothing by default, and never invent what the notes do not hold. "
    "No lists, no markdown. " + brief.RECORD_LIMITS
)
#: Said again when the first answer still walked through the days.
RECAP_RETRY = (" Your last answer walked through the week day by day. Write it again as "
               "the week's threads, naming no weekday.")
#: Naming this many weekdays is a day-by-day recap, not a look at the week.
RECAP_DAYS = 2
WEEK_HEADING = "## The week #llmwritten"
_WEEKDAY = re.compile(r"\b(?:" + "|".join(brief.DAYS) + r")s?\b")

_lock = threading.Lock()


def monday(now: datetime, seen: date | None = None) -> date:
    """The Monday of the last work week that is over, or of the week holding `seen` (a past
    day on the page) once that week is over too."""
    start = now.date() - timedelta(days=now.weekday())
    last = start if now.isoweekday() in brief.weekend_days() else start - timedelta(days=7)
    return last if seen is None else min(seen - timedelta(days=seen.weekday()), last)


def workdays(start: date) -> list[date]:
    off = brief.weekend_days()
    return [d for d in (start + timedelta(days=i) for i in range(7)) if d.isoweekday() not in off]


def _label(d: date) -> str:
    return f"{brief.DAYS[d.weekday()]} {d.day} {brief.MONTHS[d.month - 1]}"


def notes(start: date) -> dict[str, str]:
    """{day label: the note's text} for each workday that has a note."""
    folder = day.journal_dir()
    found = {}
    for d in workdays(start):
        path = folder / f"{d:%Y-%m-%d}.md" if folder else None
        try:
            text = path.read_text(encoding="utf-8") if path and path.is_file() else ""
        except OSError:
            text = ""
        # Through split, so a section two boxes' syncs left twice is read once.
        _, owner, sections, stamps = day.split(text)
        # The model's own Morning and Reflection read back as the owner's plans: its
        # suggestions came back as "stalled threads" (2026-12-19). Facts and the owner's text stay.
        sections = {h: s for h, s in sections.items() if "#llmwritten" not in h}
        text = day.compose("", owner, sections, stamps).strip() if owner or any(
            sections.values()) else ""
        if text:
            found[_label(d)] = text[:MAX_NOTE_CHARS]
    return found


def _note(start: date, text: str, force: bool) -> str | None:
    """The week's note in the journal folder; its name, or None when it was not written.
    A vault that cannot be written leaves the page's text standing."""
    folder = day.journal_dir()
    if folder is None:
        return None
    note = folder / f"{start:%G-W%V}.md"
    if note.is_file() and not force:
        return note.name
    days = workdays(start)
    end = days[-1] if days else start
    span = (f"{start.day} to {end.day} {brief.MONTHS[end.month - 1]} {end.year}"
            if start.month == end.month else
            f"{start.day} {brief.MONTHS[start.month - 1]} to {end.day} {brief.MONTHS[end.month - 1]} {end.year}")
    links = "".join(f"- [[{d:%Y-%m-%d}]]\n" for d in days if (folder / f"{d:%Y-%m-%d}.md").is_file())
    try:
        day._write_atomic(note, f"---\ndescription: Week review for {span}.\n"
                                f'categories: ["[[{folder.name}]]"]\n---\n\n'
                                f"{WEEK_HEADING}\n\n{text}\n\n## Days\n\n{links}")
    except OSError as exc:
        brief.logger.warning("the week note was not written: %s", exc)
        return None
    return note.name


def _from_note(start: date) -> str | None:
    """The week as its journal note holds it, written on either box or edited in Obsidian."""
    folder = day.journal_dir()
    note = folder / f"{start:%G-W%V}.md" if folder else None
    try:
        if note is None or not note.is_file():
            return None
        return day.split(note.read_text(encoding="utf-8"))[2].get(WEEK_HEADING) or None
    except OSError as exc:
        brief.logger.warning("the week note was not read: %s", exc)
        return None


_SECTION = re.compile(r"^" + re.escape(WEEK_HEADING) + r"[^\n]*\n.*?(?=^## |\Z)", re.M | re.S)


def _set_note(start: date, text: str) -> str | None:
    """`text` as the week note's section, every other line of the note left as it is; the
    note is written when there is none. None when the journal is off or cannot be written."""
    folder = day.journal_dir()
    if folder is None:
        return None
    note = folder / f"{start:%G-W%V}.md"
    try:
        if not note.is_file():
            return _note(start, text, force=True)
        body = note.read_text(encoding="utf-8")
        section = f"{WEEK_HEADING}\n\n{text}\n\n"
        body = (_SECTION.sub(lambda _: section, body, count=1) if _SECTION.search(body)
                else f"{body.rstrip()}\n\n{section.rstrip()}\n")
        day._write_atomic(note, body)
    except OSError as exc:
        brief.logger.warning("the week note was not written: %s", exc)
        return None
    return note.name


def edit(text: str, now: datetime | None = None, seen: date | None = None) -> dict:
    """The owner's own words as the week's text: kept in the cache and written into the
    week's note, in place of the model's. The week is the one `read` shows for `seen`."""
    text = brief.checked_edit(text)
    start = monday((now or datetime.now()).astimezone(), seen)
    with _lock:
        brief._store(f"week-{start:%Y-%m-%d}", "week", text)
        written = _set_note(start, text)
    return {"part": "week", "date": f"{start:%Y-%m-%d}", "text": text, "cached": True,
            **({"note": written} if written else {})}


def _why() -> str:
    try:
        return prospects.why_path().read_text(encoding="utf-8", errors="replace")[:MAX_NOTE_CHARS]
    except OSError:
        return ""


def is_recap(text: str) -> bool:
    return len(set(_WEEKDAY.findall(text))) >= RECAP_DAYS


def read(token: str, force: bool = False, now: datetime | None = None,
         seen: date | None = None, job_off: bool = False) -> dict:
    """{part: "week", date: its Monday, text, cached} or {..., error}; `missing` names the
    workdays without a note. `job_off`: the week-review job is off on this box, so with
    nothing kept or in the note only a press (`force`) writes it: {..., off: <job>}."""
    now = (now or datetime.now()).astimezone()
    start = monday(now, seen)
    key = f"week-{start:%Y-%m-%d}"
    out: dict = {"part": "week", "date": f"{start:%Y-%m-%d}"}
    with _lock:
        hit = None if force else (brief.cached(key).get("week") or {}).get("text")
        if hit:
            written = _note(start, hit, force=False)
            return {**out, "text": hit, "cached": True} | ({"note": written} if written else {})
        # The cache is this box's alone; the note syncs, so the other box's week is kept.
        hit = None if force else _from_note(start)
        if hit:
            brief._store(key, "week", hit)
            return {**out, "text": hit, "cached": True, "note": f"{start:%G-W%V}.md"}
        if job_off and not force:
            return {**out, "off": brief.WRITTEN_BY["week"]}
        days = notes(start)
        out["missing"] = [_label(d) for d in workdays(start) if _label(d) not in days]
        if not days:
            return {**out, "error": "no journal note was found for that week"}
        before = brief.cached(key).get("week.stages") or {}
        kept = {name: dict(note) for name, note in before.items()}
        final = WEEK_SYSTEM + (f" No note was written on {', '.join(out['missing'])}."
                               if out["missing"] else "")
        stage = stages.Stage("day", lambda _: days, DAY_SYSTEM, label="day")
        # Short and the owner's own ranking: passed as written, like the morning's.
        why = stages.Stage("why", lambda _: _why())

        def ask(system: str, user: str) -> str:
            return brief.chat(token, system, user)

        try:
            text, kept = stages.run(stages.Pipeline(final=final, stages=(why, stage)), now, ask, kept)
            if is_recap(text):
                # The day notes are kept, so only the final call runs again.
                text, kept = stages.run(stages.Pipeline(final=final + RECAP_RETRY,
                                                        stages=(why, stage)), now, ask, kept)
            text = brief.SENTENCE_END.sub("\n", brief._clean(text, "\n"))
        except Exception as exc:  # noqa: BLE001 - one plain line for the page, never the prompt
            return {**out, "error": f"the model did not answer ({type(exc).__name__})"}
        finally:
            if kept != before:
                brief._put(key, "week.stages", kept)
        if not text:
            return {**out, "error": "the model returned no text"}
        brief._store(key, "week", text)
        written = _note(start, text, force=force)
    return {**out, "text": text, "cached": False} | ({"note": written} if written else {})
