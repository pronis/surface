"""The Morning page's "Today" panel: the calendar's events for today, and the
owner's task lines whose date has come.

Events are read off Thunderbird's own calendar cache (`calendar-data/
cache.sqlite` in the profile morning.py finds), for the reason mail is: it is
already on disk and costs no credential. The database is copied with its
write-ahead log into a temporary directory and opened there, because
Thunderbird holds it open and its newest rows live in the `-wal` until a
checkpoint; opening the original read-only would miss them, and opening it
writable could disturb Thunderbird.

Thunderbird stores a recurring series once, with its rule in
`cal_recurrence`, and an edited occurrence as its own row carrying
`recurrence_id`. `_occurs()` expands the plain rules a personal calendar uses
(DAILY, WEEKLY with BYDAY, MONTHLY, YEARLY, INTERVAL, UNTIL, EXDATE).

Tasks are the open `- [ ]` lines of `HAI_TASKS_FILE` (the owner's Focus point
note) dated `@YYYY-MM-DD` today or earlier: the list is a backlog, and only
the lines whose day has come belong on a day's page.
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

TASKS_ENV = "HAI_TASKS_FILE"
TASK = re.compile(r"^\s*- \[ \] (.*?@(\d{4}-\d{2}-\d{2}).*)$", re.M)
WEEKDAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
MAX_TASKS = 8


def read(profile: Path | None, today: date | None = None) -> dict:
    today = today or date.today()
    return {"events": events(profile, today) if profile else [], "tasks": tasks(today)}


def tasks(today: date) -> list[dict]:
    env = os.environ.get(TASKS_ENV, "").strip()
    path = Path(env).expanduser() if env else None
    if not path or not path.is_file():
        return []
    found = []
    for m in TASK.finditer(path.read_text(encoding="utf-8", errors="replace")):
        due = date.fromisoformat(m.group(2))
        if due <= today:
            text = re.sub(r"\s*\(?@\d{4}-\d{2}-\d{2}\)?", "", m.group(1)).strip()
            found.append({"text": text, "due": due.isoformat(), "overdue": due < today})
    return sorted(found, key=lambda t: t["due"])[:MAX_TASKS]


def _copy(source: Path, into: Path) -> Path:
    for suffix in ("", "-wal"):
        if (f := source.with_name(source.name + suffix)).is_file():
            shutil.copy2(f, into / f.name)
    return into / source.name


def events(profile: Path, today: date) -> list[dict]:
    return days(profile, [today])[today]


def days(profile: Path, wanted: Iterable[date]) -> dict[date, list[dict]]:
    """The events of each day in `wanted`, off one copy of the cache database."""
    wanted = list(wanted)
    out: dict[date, list[dict]] = {day: [] for day in wanted}
    db = profile / "calendar-data" / "cache.sqlite"
    if not db.is_file() or not wanted:
        return out
    with tempfile.TemporaryDirectory() as tmp:
        con = sqlite3.connect(_copy(db, Path(tmp)))
        try:
            rows = con.execute(
                "SELECT e.id, e.title, e.event_start, e.event_end, e.event_start_tz,"
                " e.recurrence_id,"
                " (SELECT group_concat(icalString, char(10)) FROM cal_recurrence r"
                "  WHERE r.item_id = e.id AND r.cal_id = e.cal_id)"
                " FROM cal_events e WHERE coalesce(e.ical_status, '') != 'CANCELLED'").fetchall()
        except sqlite3.DatabaseError:
            return out
        finally:
            con.close()
    # An edited occurrence replaces the series' own on that day.
    moved = {(r[0], _day(r[5], r[4])) for r in rows if r[5] is not None}
    for today in wanted:
        for item, title, start, end, tz, rec_id, rules in rows:
            if start is None:
                continue
            first = _when(start, tz)
            length = _when(end, tz) - first if end else timedelta(0)
            if rec_id is not None or not rules or "RRULE" not in rules:
                if first.date() != today:
                    continue
            elif (item, today) in moved or not _occurs(rules, first, today):
                continue
            at = datetime.combine(today, first.time())
            all_day = tz == "floating"
            out[today].append({"title": title or "(no title)", "all_day": all_day,
                               "start": None if all_day else at.strftime("%H:%M"),
                               "end": None if all_day else (at + length).strftime("%H:%M")})
        out[today].sort(key=lambda e: (not e["all_day"], e["start"] or ""))
    return out


def _when(us: int, tz: str | None) -> datetime:
    """A stored time (microseconds since the epoch) as local wall time; an
    all-day ("floating") time is a wall time already."""
    moment = datetime.fromtimestamp(us / 1_000_000, UTC)
    local = moment if tz == "floating" else moment.astimezone()
    return local.replace(tzinfo=None)


def _day(us: int | None, tz: str | None) -> date | None:
    return _when(us, tz).date() if us is not None else None


def _occurs(rules: str, first: datetime, day: date) -> bool:
    """Whether a series starting at `first` has an occurrence on `day`.

    ponytail: covers FREQ/INTERVAL/BYDAY/BYMONTH/BYMONTHDAY/UNTIL/EXDATE; COUNT
    and BYSETPOS are ignored (a COUNT series shows past its end), swap in
    dateutil.rrule if a calendar ever needs them.
    """
    start = first.date()
    if day < start:
        return False
    stamp = day.strftime("%Y%m%d")
    if any(stamp in line for line in rules.splitlines() if line.startswith("EXDATE")):
        return False
    rule = next((line[6:] for line in rules.splitlines() if line.startswith("RRULE:")), "")
    parts = dict(p.split("=", 1) for p in rule.split(";") if "=" in p)
    if (until := parts.get("UNTIL")) and stamp > until[:8]:
        return False
    every = int(parts.get("INTERVAL", "1"))
    freq = parts.get("FREQ")
    if freq == "DAILY":
        return (day - start).days % every == 0
    if freq == "WEEKLY":
        days = parts.get("BYDAY", WEEKDAYS[start.weekday()]).split(",")
        weeks = ((day - timedelta(day.weekday())) - (start - timedelta(start.weekday()))).days // 7
        return WEEKDAYS[day.weekday()] in days and weeks % every == 0
    if freq == "MONTHLY":
        months = (day.year - start.year) * 12 + day.month - start.month
        return day.day == int(parts.get("BYMONTHDAY", start.day)) and months % every == 0
    if freq == "YEARLY":
        return (day.month == int(parts.get("BYMONTH", start.month))
                and day.day == int(parts.get("BYMONTHDAY", start.day))
                and (day.year - start.year) % every == 0)
    return False
