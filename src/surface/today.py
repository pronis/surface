"""A day's plan as plain text for the engine's `today` tool (the composition's `background/plugin.py`).

The engine runs on another venv and cannot import `agenda`, so its tool runs this module
(`scripts/today.py`) here and repeats what it prints. It says the same things as the
Morning page's Today panel: the calendar's events (Thunderbird's, the calendars the composition
keeps, accepted suggestions), the tasks dated today or earlier, the Priority sections of
the owner's planning files (`PRONIS_BRIEF_FILES`), and the morning's direction when the day's
brief is already cached (it never asks the model). The rest of those files stays out:
pasted whole they made a greeting re-read the entire task list on a box model.

A source that could not be read is named under "Not read", never left to look like an
empty day. Calendar text is strangers' text (invites): titles and places are cut to one
short line, and descriptions are never printed.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

from surface.pronis_env import env as read_env

from . import agenda, brief, calendars, morning, suggestions
from .name import NAME

MAX_DAYS = 7
#: One event's title or place: an invite can carry a paragraph there.
MAX_FIELD = 120
#: The planning files' Priority sections: a box model reads them on every greeting.
MAX_PRIORITIES = 1500


def _line(text: object) -> str:
    one = " ".join(str(text or "").split())
    return one if len(one) <= MAX_FIELD else one[: MAX_FIELD - 1] + "…"


def _event(e: dict) -> str:
    when = "all day" if e.get("all_day") else (
        f"{e['start']}-{e['end']}" if e.get("end") and e["end"] != e["start"] else str(e.get("start")))
    where = f" ({_line(e['place'])})" if e.get("place") else " (online)" if e.get("online") else ""
    return f"- {when} {_line(e.get('title'))}{where}"


def render(days: int = 1, today: date | None = None, profile: Path | None = ...) -> str:  # type: ignore[assignment]
    today = today or date.today()
    days = max(1, min(int(days), MAX_DAYS))
    wanted = [today + timedelta(n) for n in range(days)]
    if profile is ...:
        profile = morning.find_profile(morning.THUNDERBIRD.expanduser())
    out = [f"Today is {today:%A} {today.isoformat()}."]
    unread: list[str] = []

    try:
        by_day = agenda.days(profile, wanted)
        for day in wanted:
            by_day[day] = sorted([*by_day[day], *suggestions.events_on(day)],
                                 key=lambda e: (not e["all_day"], e["start"] or ""))
        unread += [f"calendar {_line(n)}: no offline copy in Thunderbird" for n in agenda.unreadable(profile)]
    except Exception as exc:  # noqa: BLE001 - any source may fail; say so, keep the rest
        by_day = {}
        unread.append(f"calendar: {exc.__class__.__name__}: {_line(exc)}")
    try:
        listed = calendars.listing()
        unread += [f"calendar {_line(c['name'])}: {_line(c['error'])}" for c in listed if c.get("error")]
    except calendars.CalendarError as exc:
        listed = []
        unread.append(f"calendars kept in {NAME}: {_line(exc)}")
    if not profile and not listed:
        unread.append(f"calendar: this box has no Thunderbird profile and no calendar added in {NAME}")
    for day in wanted if by_day else []:
        head = "Calendar today" if day == today else f"Calendar {day:%A} {day.isoformat()}"
        events = by_day[day]
        out += ["", f"{head}:", *(_event(e) for e in events)] if events else ["", f"{head}: no events."]

    try:
        tasks = agenda.tasks(wanted[-1])
        file = read_env(agenda.TASKS_ENV, "").strip()
        if not file or not Path(file).expanduser().is_file():
            unread.append("tasks: no task file on this box" if not file else "tasks: the task file is missing")
        out += ["", "Tasks due:",
                *(f"- {_line(t['text'])} (due {t['due']}{', overdue' if t['due'] < today.isoformat() else ''})"
                  for t in tasks)] if tasks else ["", "Tasks due: none."]
    except OSError as exc:
        unread.append(f"tasks: {exc.__class__.__name__}")

    priorities = brief._not_later(brief._priorities(today), today).strip()  # type: ignore[arg-type]
    if priorities:
        out += ["", "The owner's priorities:",
                priorities if len(priorities) <= MAX_PRIORITIES else priorities[: MAX_PRIORITIES - 1] + "…"]

    try:
        direction =((brief.cached(today.isoformat()).get("dawn") or {}).get("text") or "").strip()
    except (OSError, ValueError):
        direction = ""
        unread.append("the morning's direction: the brief cache could not be read")
    if direction:
        out += ["", "The morning's direction:", direction]
    if unread:
        out += ["", "Not read (do not say these are empty):", *(f"- {u}" for u in unread)]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        days = int(argv[0]) if argv else 1
    except ValueError:
        days = 1
    print(render(days))
    return 0
