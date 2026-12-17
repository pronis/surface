"""The Morning page's "Today" panel: the calendar's events for today, and the
owner's task lines whose date has come.

Events are read off Thunderbird's own calendar files (`calendar-data/
cache.sqlite`, the offline copy of the network calendars, and `local.sqlite`,
the local "Home" calendar, in the profile morning.py finds), for the reason mail
is: they are already on disk and cost no credential. A calendar `prefs.js` marks
disabled is skipped; a network calendar with no offline copy is not on disk at
all, and `unreadable()` names it so the page can say how to turn the
copy on. A database is copied with its
write-ahead log into a temporary directory and opened there, because
Thunderbird holds it open and its newest rows live in the `-wal` until a
checkpoint; opening the original read-only would miss them, and opening it
writable could disturb Thunderbird.

Thunderbird stores a recurring series once, with its rule in
`cal_recurrence`, and an edited occurrence as its own row carrying
`recurrence_id`. `_occurs()` expands the plain rules a personal calendar uses
(DAILY, WEEKLY with BYDAY, MONTHLY, YEARLY, INTERVAL, UNTIL, COUNT, EXDATE).

The calendars the composition keeps itself (`calendars.py`, added from the Agenda panel) are merged
into `days()`, so a box with no Thunderbird profile still has a calendar.

Tasks are the open `- [ ]` lines of `PRONIS_TASKS_FILE` (the owner's Focus point
note) dated `@YYYY-MM-DD` today or earlier: the list is a backlog, and only
the lines whose day has come belong on a day's page.
"""

from __future__ import annotations

import calendar
import html
import json
import logging
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from surface.pronis_env import env as read_env

from . import calendars as kept  # `calendars()` below is Thunderbird's registry

log = logging.getLogger(__name__)

TASKS_ENV = "PRONIS_TASKS_FILE"
TASK = re.compile(r"^\s*- \[ \] (.*?@(\d{4}-\d{2}-\d{2}).*)$", re.M)
REGISTRY = re.compile(r'^user_pref\("calendar\.registry\.([^."]+)\.([^"]+)",\s*(.*?)\);\s*$', re.M)
DATABASES = ("cache.sqlite", "local.sqlite")
NETWORK = ("caldav", "ics")
WEEKDAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
MAX_TASKS = 8
MAX_COUNT_DAYS = 3660  # a COUNT series is counted out over at most ten years
MAX_DESCRIPTION = 5000
# What says where an event happens. A conference property is a video link the
# calendar attached (Google Meet, Teams, Proton); a LOCATION may be either.
WHERE_KEYS = ("LOCATION", "DESCRIPTION", "URL", "X-GOOGLE-CONFERENCE",
              "X-MICROSOFT-SKYPETEAMSMEETINGURL", "X-PM-CONFERENCE-URL")
CONFERENCE = WHERE_KEYS[3:]
MEETING_LINK = re.compile(r"https?://[^\s\"'<>]*(meet\.google\.com|zoom\.us|teams\.microsoft\.com|"
                          r"teams\.live\.com|whereby\.com|meet\.jit\.si|webex\.com)"
                          r"[^\s\"'<>]*", re.I)
ANY_LINK = re.compile(r"https?://[^\s\"'<>]+", re.I)
HTML_TAG = re.compile(r"(?i)</?(a|b|br|div|em|h\d|i|li|ol|p|span|strong|table|td|tr|u|ul)\b[^>]*>")
VIRTUAL_PLACE = re.compile(r"^\s*https?://|\b(microsoft teams|teams meeting|zoom|google meet|"
                           r"online|webex|whereby|jitsi|discord|skype)\b", re.I)


def read(profile: Path | None, today: date | None = None) -> dict:
    today = today or date.today()
    try:
        listed = {"calendars": kept.listing()}
    except kept.CalendarError as exc:
        listed = {"calendars": [], "calendars_error": str(exc)}
    return {"events": events(profile, today), "tasks": tasks(today), **listed}


def tasks(today: date) -> list[dict]:
    env = read_env(TASKS_ENV, "").strip()
    path = Path(env).expanduser() if env else None
    if not path or not path.is_file():
        return []
    found = []
    for m in TASK.finditer(path.read_text(encoding="utf-8", errors="replace")):
        try:
            due = date.fromisoformat(m.group(2))
        except ValueError:  # @2026-02-30 passes the pattern
            continue
        if due <= today:
            text = re.sub(r"\s*\(?@\d{4}-\d{2}-\d{2}\)?", "", m.group(1)).strip()
            found.append({"text": text, "due": due.isoformat(), "overdue": due < today})
    return sorted(found, key=lambda t: t["due"])[:MAX_TASKS]


def _copy(source: Path, into: Path) -> Path:
    for suffix in ("", "-wal"):
        if (f := source.with_name(source.name + suffix)).is_file():
            shutil.copy2(f, into / f.name)
    return into / source.name


def calendars(profile: Path) -> dict[str, dict]:
    """Each calendar `prefs.js` registers, by id, with its pref keys (name, type, disabled,
    cache.enabled). Its address is never read: it can carry a secret token."""
    try:
        text = (profile / "prefs.js").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    found: dict[str, dict] = {}
    for cal, key, raw in REGISTRY.findall(text):
        if key not in ("name", "type", "disabled", "cache.enabled"):
            continue
        try:
            found.setdefault(cal, {})[key] = json.loads(raw)
        except ValueError:
            continue
    return found


def unreadable(profile: Path | None) -> list[str]:
    """Names of the enabled network calendars with no offline copy on disk."""
    if not profile:
        return []
    return sorted(str(c.get("name") or "(unnamed)") for c in calendars(profile).values()
                  if c.get("type") in NETWORK and not c.get("disabled")
                  and not c.get("cache.enabled"))


def events(profile: Path | None, today: date) -> list[dict]:
    return days(profile, [today])[today]


def days(profile: Path | None, wanted: Iterable[date]) -> dict[date, list[dict]]:
    """The events of each day in `wanted`: Thunderbird's (when there is a profile) and the
    calendars the composition keeps."""
    wanted = list(wanted)
    out = _thunderbird(profile, wanted) if profile else {day: [] for day in wanted}
    for day, more in kept.events_on(wanted).items():
        out[day] = _once([*out[day], *more])
    return out


def _once(events: list[dict]) -> list[dict]:
    """Sorted, with an event two sources both carry shown once: same title (case, spacing
    and the mirror's leading "(?) " aside), all-day flag and start. The one with more
    detail stays, the first when equal."""
    best: dict[tuple, dict] = {}
    for e in events:
        title = re.sub(r"^\(\?\)\s*", "", " ".join(str(e["title"]).split())).casefold()
        key = (title, e["all_day"], e["start"])
        have = best.get(key)
        if have is None or _detail(e) > _detail(have):
            best[key] = e
    return sorted(best.values(), key=lambda e: (not e["all_day"], e["start"] or ""))


def _detail(event: dict) -> int:
    return len(event.get("details", {})) + ("place" in event) + ("online" in event)


def _thunderbird(profile: Path, wanted: list[date]) -> dict[date, list[dict]]:
    """The events of each day in `wanted`, off one copy of the cache database."""
    out: dict[date, list[dict]] = {day: [] for day in wanted}
    if not wanted:
        return out
    off = {cal for cal, c in calendars(profile).items() if c.get("disabled")}
    rows, props = [], {}
    with tempfile.TemporaryDirectory() as tmp:
        for name in DATABASES:
            db = profile / "calendar-data" / name
            if not db.is_file():
                continue
            con = sqlite3.connect(_copy(db, Path(tmp)))
            try:
                rows += con.execute(
                    "SELECT e.id, e.title, e.event_start, e.event_end, e.event_start_tz,"
                    " e.recurrence_id,"
                    " (SELECT group_concat(icalString, char(10)) FROM cal_recurrence r"
                    "  WHERE r.item_id = e.id AND r.cal_id = e.cal_id), e.cal_id"
                    " FROM cal_events e WHERE coalesce(e.ical_status, '') != 'CANCELLED'"
                ).fetchall()
            except sqlite3.DatabaseError:
                con.close()
                continue
            try:
                for cal, item, rec, key, value in con.execute(
                        "SELECT cal_id, item_id, recurrence_id, key, value FROM cal_properties"
                        f" WHERE key IN ({','.join('?' * len(WHERE_KEYS))})", WHERE_KEYS):
                    text = (value.decode("utf-8", "replace") if isinstance(value, bytes)
                            else str(value or ""))
                    props.setdefault((cal, item, rec), {})[key] = text
            except sqlite3.DatabaseError:
                pass  # no properties table: the events stand, with no place
            finally:
                con.close()
    names = {cal: str(c.get("name") or "") for cal, c in calendars(profile).items()}
    addresses, uids = kept.current()
    rows = [r for r in rows if r[7] not in off and r[0] not in uids
            and names.get(r[7], "").lower() not in addresses]
    # An edited occurrence replaces the series' own on that day.
    moved = {(r[7], r[0], _day(r[5], r[4])) for r in rows if r[5] is not None}
    for today in wanted:
        for item, title, start, end, tz, rec_id, rules, cal in rows:
            if start is None:
                continue
            first = _when(start, tz)
            length = _when(end, tz) - first if end else timedelta(0)
            if rec_id is not None or not rules or "RRULE" not in rules:
                if first.date() != today:
                    continue
            elif (cal, item, today) in moved or not _occurs(rules, first, today):
                continue
            at = datetime.combine(today, first.time())
            all_day = tz == "floating"
            out[today].append({"title": title or "(no title)", "all_day": all_day,
                               "start": None if all_day else at.strftime("%H:%M"),
                               "end": None if all_day else (at + length).strftime("%H:%M"),
                               **(placed := where(got := props.get((cal, item, rec_id), {}))),
                               **details(got, placed, calendar=names.get(cal, ""))})
        out[today].sort(key=lambda e: (not e["all_day"], e["start"] or ""))
    return out


def where(props: dict[str, str]) -> dict:
    """`{"place": <location>}` for an event somewhere physical, `{"online": True}` for one
    with only a meeting link (plus `"link"`, the link itself, when one is written out),
    `{}` when the calendar says neither.

    A physical location wins over a link: Google adds a Meet link to most invites,
    including ones held in a room, and arriving late in person costs more.
    """
    location = (props.get("LOCATION") or "").strip()
    if location and not VIRTUAL_PLACE.search(location):
        return {"place": location}
    # A conference property or the location is a link itself; a description or URL
    # may hold any link, so only a meeting service's counts there.
    found = [(MEETING_LINK if k in ("DESCRIPTION", "URL") else ANY_LINK).search(props.get(k) or "")
             for k in (*CONFERENCE, "LOCATION", "DESCRIPTION", "URL")]
    if location or any(props.get(k) for k in CONFERENCE) or any(found):
        link = next((m.group(0).rstrip(".,;)") for m in found if m), None)
        return {"online": True, "link": link} if link else {"online": True}
    return {}


def _plain(html_text: str, limit: int | None = MAX_DESCRIPTION) -> str:
    """A description as plain text: tags dropped (block ends become newlines), entities decoded.
    Text with no HTML tag is left as it is: Outlook writes links as `<https://...>`."""
    text = html_text or ""
    if HTML_TAG.search(text):
        text = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h\d)>", "\n", text)
        text = html.unescape(re.sub(r"<[^>]*>", "", text))
    return re.sub(r"\n\s*\n(\s*\n)+", "\n\n", text).strip()[:limit]


def details(props: dict[str, str], placed: dict, **known: str) -> dict:
    """`{"details": {...}}` for what the reader shows of an event, `{}` when there is none.
    `props` are the WHERE_KEYS values, `placed` is `where(props)`; `known` carries what only
    the source knows (organizer, response, calendar). Empty keys are left out, and the
    description is untrusted text: the page puts it in with textContent."""
    # `where` drops the link of an event held in a room; the reader still wants it.
    hits = [placed.get("link"), *(props.get(k) for k in CONFERENCE)]
    hits += [m.group(0).rstrip(".,;)") for k in ("DESCRIPTION", "URL")
             if (m := MEETING_LINK.search(props.get(k) or ""))] + [props.get("URL")]
    url = next((v.strip() for v in hits if v and ANY_LINK.match(v.strip())), "")
    found = {"description": _plain(props.get("DESCRIPTION", "")),
             "location": (props.get("LOCATION") or "").strip(),
             "link": url, **known}
    found = {k: v for k, v in found.items() if v}
    return {"details": found} if found else {}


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

    A rule this cannot read or does not support skips its event (logged), never the
    calendar: a wrong date on the page is worse than a missing one.

    ponytail: covers FREQ/INTERVAL/BYDAY/BYMONTH/BYMONTHDAY (lists, negatives)/UNTIL/
    COUNT/EXDATE, and an ordinal BYDAY ("2TU") on a MONTHLY or YEARLY rule; BYSETPOS is
    ignored; swap in dateutil.rrule if a calendar ever needs it.
    """
    try:
        return _expands(rules, first, day) and _within_count(rules, first, day)
    except ValueError as exc:
        log.warning("skipped RRULE (%s): %s", exc, rules.replace("\n", " ")[:200])
        return False


def _within_count(rules: str, first: datetime, day: date) -> bool:
    """Whether `day` is no later than a COUNT series' last occurrence. An EXDATE'd
    occurrence still uses up a place, so the count runs on the rule alone."""
    rule = next((line for line in rules.splitlines() if line.startswith("RRULE:")), "")
    count = re.search(r"COUNT=(\d+)", rule)
    if not count:
        return True
    span = min((day - first.date()).days, MAX_COUNT_DAYS)
    seen = sum(_expands(rule, first, first.date() + timedelta(days=n)) for n in range(span + 1))
    return seen <= int(count.group(1))


def _expands(rules: str, first: datetime, day: date) -> bool:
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
    last = calendar.monthrange(day.year, day.month)[1]
    if "BYDAY" in parts:  # "FR" every Friday of the month, "1FR" the first, "-1FR" the last
        nth = ((day.day - 1) // 7 + 1, -((last - day.day) // 7 + 1))
        codes = [(int(code[:-2] or 0), code[-2:]) for code in parts["BYDAY"].split(",")]
        if freq == "YEARLY" and "BYMONTH" not in parts and any(n for n, _ in codes):
            raise ValueError("an nth weekday of the year is unsupported")
        if any(weekday not in WEEKDAYS for _, weekday in codes):
            raise ValueError("unknown BYDAY weekday")
        on_day = any(weekday == WEEKDAYS[day.weekday()] and n in (0, *nth) for n, weekday in codes)
    else:
        monthdays = [int(n) for n in str(parts.get("BYMONTHDAY", start.day)).split(",")]
        on_day = day.day in monthdays or day.day - last - 1 in monthdays
    if freq == "MONTHLY":
        months = (day.year - start.year) * 12 + day.month - start.month
        return on_day and months % every == 0
    if freq == "YEARLY":
        return (day.month == int(parts.get("BYMONTH", start.month)) and on_day
                and (day.year - start.year) % every == 0)
    return False
