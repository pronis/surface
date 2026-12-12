"""The Morning drawer's Calendar tab: the next fortnight, whatever calendars this box keeps.

Core's own read. The accepted suggestions among the days come from whichever addon registered
into `suggestions.py`; with none, the tab shows the calendar alone.
"""

from __future__ import annotations

from datetime import date, timedelta

from . import agenda, calendars, morning, suggestions
from .prospects import _norm, clash_with

CALENDAR_DAYS = 14


def _link(url: object) -> str:
    return str(url) if str(url).startswith(("http://", "https://")) else ""


def read(today: date | None = None) -> dict:
    """The next `CALENDAR_DAYS` days for the Morning drawer: each day's events off every
    calendar Thunderbird keeps on disk and every one the composition keeps, the accepted suggestions among
    them (one the calendar already holds by title is not shown twice), a `clash` label on one
    overlapping an event, and the names of the calendars that have no copy on disk."""
    first = today or date.today()
    wanted = [first + timedelta(days=n) for n in range(CALENDAR_DAYS)]
    profile = morning.find_profile(morning.THUNDERBIRD.expanduser())
    on = agenda.days(profile, wanted)
    days = []
    for day in wanted:
        events = [{**e, "suggested": False} for e in on[day]]
        held = {_norm(e["title"]) for e in events}
        for e in suggestions.events_on(day):
            if _norm(e["title"]) not in held:
                events.append({**e, "url": _link(e.get("url")), "suggested": True,
                               "clash": clash_with(e, on[day])})
        events.sort(key=lambda e: (not e["all_day"], e["start"] or ""))
        days.append({"date": day.isoformat(), "events": events})
    # `profile` is "some calendar is read": the page says nothing is read when it is false.
    return {"days": days, "unreadable": agenda.unreadable(profile),
            "profile": bool(profile) or bool(calendars.listing())}
