"""Calendar reminders: a notice before each timed event, through do not disturb.

An event somewhere physical (`agenda.where` gives it a `place`) is announced
`HAI_REMIND_PLACE_MIN` minutes before it starts (default 60), time to leave; any
other timed event, online or saying nothing about where, `HAI_REMIND_ONLINE_MIN`
before (default 10). Both are read on every pass, so an edit takes effect within a
minute. All-day events get none.

shortcut: the lead for a place is fixed, not the travel time from where the owner
is; upgrade when the box knows its own location and a route time.

Which events were announced is kept in a state file per day, so a gateway restart
inside an event's window (git_sync restarts it on every commit) does not announce
it twice. The file also keeps each reminder's Activity key until its event ends:
then the reminder is marked seen, as a click on it would, since it has nothing
left to tell.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from . import agenda, morning, statefile
from .agui import EventType as AG
from .agui import event as agui_event

logger = logging.getLogger(__name__)

PLACE_ENV, ONLINE_ENV = "HAI_REMIND_PLACE_MIN", "HAI_REMIND_ONLINE_MIN"
PLACE_MIN, ONLINE_MIN = 60, 10
POLL_S = 60
MAP_SEARCH = "https://www.google.com/maps/search/?api=1&query="


def state_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "hai" / "calendar-reminders.json"


def _minutes(env: str, default: int) -> int:
    try:
        value = int(os.environ.get(env, "").strip() or default)
    except ValueError:
        logger.warning("reminders: %s is not a whole number of minutes; using %s", env, default)
        return default
    return max(value, 0)


def due(events: list[dict], day: date, now: datetime,
        done: set[str]) -> list[tuple[str, dict, int]]:
    """`(key, event, minutes to its start)` for each of `day`'s events whose reminder
    window holds `now` and whose key is not in `done`. The window runs from the lead
    to the start, so a box that wakes inside it still gets told."""
    place, online = _minutes(PLACE_ENV, PLACE_MIN), _minutes(ONLINE_ENV, ONLINE_MIN)
    found = []
    for event in events:
        if event.get("all_day") or not event.get("start"):
            continue
        start = datetime.combine(day, datetime.strptime(event["start"], "%H:%M").time())
        lead = place if event.get("place") else online
        key = f"{day.isoformat()} {event['start']} {event.get('title', '')}"
        if key not in done and start - timedelta(minutes=lead) <= now < start:
            found.append((key, event, round((start - now).total_seconds() / 60)))
    return found


def notice(event: dict, minutes: int) -> tuple[str, str]:
    """The summary and body for one reminder."""
    title = str(event.get("title") or "(no title)")
    when = f"in {minutes} min" if minutes else "now"
    if event.get("place"):
        return f"Leave for {title}", f"Starts {when}, at {event['start']} — {event['place']}"
    if event.get("online"):
        return f"{title} — online", f"Starts {when}, at {event['start']}"
    return title, f"Starts {when}, at {event['start']}"


def link(event: dict) -> str | None:
    """What a click on the reminder opens: the place on a map, or the meeting's link."""
    if event.get("place"):
        return MAP_SEARCH + quote(str(event["place"]))
    return event.get("link")


def ends(event: dict, day: date) -> datetime:
    """When the event is over: its end, the next day's when it runs past midnight,
    or its start when it has no end."""
    start = datetime.combine(day, datetime.strptime(event["start"], "%H:%M").time())
    if not event.get("end"):
        return start
    end = datetime.combine(day, datetime.strptime(event["end"], "%H:%M").time())
    return end if end >= start else end + timedelta(days=1)


async def once(gw, now: datetime | None = None) -> int:
    """One pass: announce what is due, and mark seen the reminders whose event is
    over. Returns how many it announced."""
    now = now or datetime.now()
    day = now.date()
    profile = morning.find_profile(morning.THUNDERBIRD.expanduser())
    events = (await asyncio.to_thread(agenda.days, profile, [day]))[day]
    path = state_path()
    kept = statefile.read_json(path, {})
    kept = kept if isinstance(kept, dict) else {}
    done = set(kept.get(day.isoformat(), []))
    # `[Activity key, end]` per reminder still open; kept across days for an event past midnight.
    pending = [(key, end) for key, end in kept.get("open", [])]
    over = [key for key, end in pending if datetime.fromisoformat(end) <= now]
    for key in over:
        await gw.emit([agui_event(AG.CUSTOM, gw.translator.session_id,
                                  name="notification.seen", value={"key": key})])
    pending = [(key, end) for key, end in pending if key not in over]
    found = due(events, day, now, done)
    for key, event, minutes in found:
        summary, body = notice(event, minutes)
        data = {"app_name": "Calendar", "summary": summary, "body": body, "urgency": 2}
        if url := link(event):
            data["url"] = url
        events_out = gw.translator.bus({"type": "notification", "data": data})
        for ev in events_out:
            ev["favorite"] = True  # popped by `Gateway.emit`: it lifts do not disturb
        await gw.emit(events_out)
        done.add(key)
        pending += [(ev["timestamp"], ends(event, day).isoformat())
                    for ev in events_out if ev.get("name") == "notification"]
    if found or over:
        statefile.write_json(path, {day.isoformat(): sorted(done), "open": pending})
    return len(found)


async def watch(gw) -> None:
    while True:
        try:
            await once(gw)
        except (OSError, ValueError) as exc:  # a calendar that cannot be read this minute
            logger.warning("reminders: pass failed: %s", exc)
        await asyncio.sleep(POLL_S)
