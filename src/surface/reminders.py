"""Calendar reminders: a notice before each timed event, through do not disturb.

An event somewhere physical (`agenda.where` gives it a `place`) is announced in time
to leave. With `PRONIS_TRAVEL=on` (off by default; `travel.py` says what leaves the box)
that is the trip time plus `PRONIS_REMIND_BUFFER_MIN` (default 20, a margin for a late
bus or a slow exit); the trip starts at the
previous in-person event of the day when it ends before this one starts, else at home.
Without a trip time it is `PRONIS_REMIND_PLACE_MIN` before (default 60). Any other timed
event, online or saying nothing about where, is announced `PRONIS_REMIND_ONLINE_MIN`
before (default 10). `PRONIS_REMIND=off` turns calendar reminders off. All come from
`surface.env`, which systemd loads when hai-surface starts, so an edit needs a restart.
All-day events get none.

Which events were announced is kept in a state file per day, so a gateway restart
inside an event's window (git_sync restarts it on every commit) does not announce
it twice. The file also keeps each reminder's Activity key until its event ends:
then the reminder is marked seen, as a click on it would, since it has nothing
left to tell.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import date, datetime, timedelta
from pathlib import Path

from surface.pronis_env import env as read_env

from . import agenda, morning, statefile, travel
from .agui import EventType as AG
from .agui import event as agui_event

logger = logging.getLogger(__name__)

ENV = "PRONIS_REMIND"
PLACE_ENV, ONLINE_ENV, BUFFER_ENV = "PRONIS_REMIND_PLACE_MIN", "PRONIS_REMIND_ONLINE_MIN", "PRONIS_REMIND_BUFFER_MIN"
PLACE_MIN, ONLINE_MIN, BUFFER_MIN = 60, 10, 20
POLL_S = 60
#: Trip times are asked only this far ahead: nearer events, fewer requests.
LOOKAHEAD = timedelta(hours=4)


def state_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "pronis" / "calendar-reminders.json"


def _minutes(env: str, default: int) -> int:
    try:
        value = int(read_env(env, "").strip() or default)
    except ValueError:
        logger.warning("reminders: %s is not a whole number of minutes; using %s", env, default)
        return default
    return max(value, 0)


def due(events: list[dict], day: date, now: datetime,
        done: set[str]) -> list[tuple[str, dict, int]]:
    """`(key, event, minutes to its start)` for each of `day`'s events whose reminder
    window holds `now` and whose key is not in `done`. The window runs from the lead
    to the start, so a box that wakes inside it still gets told."""
    if read_env(ENV, "").strip().lower() in ("off", "0", "false", "no"):
        return []
    place, online = _minutes(PLACE_ENV, PLACE_MIN), _minutes(ONLINE_ENV, ONLINE_MIN)
    buffer = _minutes(BUFFER_ENV, BUFFER_MIN)
    found = []
    for event in events:
        if event.get("all_day") or not event.get("start"):
            continue
        start = datetime.combine(day, datetime.strptime(event["start"], "%H:%M").time())
        if event.get("travel") is not None:
            lead = event["travel"] + buffer
        else:
            lead = place if event.get("place") else online
        key = f"{day.isoformat()} {event['start']} {event.get('title', '')}"
        if key not in done and start - timedelta(minutes=lead) <= now < start:
            found.append((key, event, round((start - now).total_seconds() / 60)))
    return found


def notice(event: dict, minutes: int) -> tuple[str, str]:
    """The summary and body for one reminder."""
    title = str(event.get("title") or "(no title)")
    when = f"in {minutes} min" if minutes else "now"
    if event.get("travel") is not None:
        return (f"Leave for {title}", f"{event['travel']} min by {event['mode']}; "
                f"starts {when}, at {event['start']} — {event['place']}")
    if event.get("place"):
        return f"Leave for {title}", f"Starts {when}, at {event['start']} — {event['place']}"
    if event.get("online"):
        return f"{title} — online", f"Starts {when}, at {event['start']}"
    return title, f"Starts {when}, at {event['start']}"


def link(event: dict) -> str | None:
    """What a click on the reminder opens: the trip, the place on a map, or the meeting's link."""
    if event.get("travel") is not None:
        return travel.directions(event["origin"], event["to"], event["mode"],
                                 str(event["place"]), event["arrive"])
    if event.get("place"):
        return travel.search(str(event["place"]))
    return event.get("link")


def trips(events: list[dict], day: date, now: datetime) -> list[dict]:
    """`events` with `travel` (minutes), `mode`, `origin`, `to` and `arrive` added to each
    in-person event starting within LOOKAHEAD whose trip time is known. Off, or with no
    home set, it returns `events` as they are and nothing leaves the box. Blocking: it
    asks the network."""
    home = travel.home() if travel.enabled() else None
    if home is None:
        return events
    cache, how, out = travel.load(), travel.mode(), []
    before = json.dumps(cache, sort_keys=True)
    last: tuple[tuple[float, float], datetime] | None = None  # previous place, its end
    for event in sorted(events, key=lambda e: e.get("start") or ""):
        event = dict(event)
        out.append(event)
        if event.get("all_day") or not event.get("start") or not event.get("place"):
            continue
        start = datetime.combine(day, datetime.strptime(event["start"], "%H:%M").time())
        if start > now + LOOKAHEAD:
            continue
        to = travel.find(str(event["place"]), home, cache)
        if to and now < start:
            origin = last[0] if last and last[1] <= start else home
            if (took := travel.minutes(origin, to, how, start, cache)) is not None:
                event.update(travel=took, mode=how, origin=origin, to=to, arrive=start)
        if to:
            last = (to, ends(event, day))
    if json.dumps(cache, sort_keys=True) != before:
        travel.save(cache, day.isoformat())
    return out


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
    events = await asyncio.to_thread(trips, events, day, now)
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
