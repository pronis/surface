"""Calendars the composition keeps itself, beside Thunderbird's: an iCal address, or a CalDAV account.

`agenda.days` merges their events with the ones read off Thunderbird's cache, so a
box with no Thunderbird still has a calendar. The list is
`$XDG_STATE_HOME/pronis/calendars.json` (mode 0600, written atomically under a flock);
each fetch keeps the raw body as `calendars/<id>.ics` beside it. An entry is one of two
kinds: `url` (an iCal address), or `caldav` (`{server, account}`, no password stored: the
login is the engine's IMAP one, read at fetch time by `calendar_mirror.imap_login`). A CalDAV
fetch joins every calendar collection of the account into that one `.ics`, leaving out the
`hai-mirror-` resources the calendar-mirror job wrote (Home shows their source itself), and
records the collections' names (`collections`), the targets an iCal calendar can be copied into.
An iCal entry may carry `copy_into` (`{account, server, calendar}`, set by `copy`): the
calendar-mirror job copies it into that calendar of a CalDAV account added here.

An address can carry a secret token (Google's "secret address in iCal format"), so it
never leaves this module: not to the page (`listing()` has the host only), not into a
log, and not into a stored or raised error, which names a status code or an exception
class and nothing the library put in its message.

An address must be a public internet host (`require_public`): one that is or
resolves to loopback, a private range or the metadata address is refused on add and
on every fetch.

A page read never waits on the network. It parses the last file, and a calendar whose
last attempt is older than `PRONIS_CALENDAR_REFRESH_MINUTES` (30) is fetched again on a
background thread, one at a time per calendar. An add is the one fetch the caller
waits for, so the list it gets back already says whether the address answered.

The parser reads the VEVENTs of the files calendar services serve: DTSTART/DTEND
(date, date-time, `Z`, TZID), SUMMARY, STATUS:CANCELLED (dropped), RECURRENCE-ID (an
edited occurrence replaces the series' own) and RRULE/EXDATE, which `agenda._occurs`
expands. LOCATION and the conference properties go to `agenda.where`,
which tells a reminder whether the event is somewhere to travel to (`reminders.py`).
"""

from __future__ import annotations

import contextlib
import fcntl
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import threading
import time
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from surface.pronis_env import env as read_env

REFRESH_ENV = "PRONIS_CALENDAR_REFRESH_MINUTES"
DEFAULT_REFRESH_MINUTES = 30
# How old a fetched copy may be and still overrule Thunderbird's: a few missed refreshes.
CURRENT = timedelta(hours=2)
MAX_BYTES = 5_000_000
FETCH_TIMEOUT_S = 10.0
MAX_URL = 2000
MAX_NAME = 60
MAX_CALENDARS = 20
CALDAV_PAST_DAYS = 30
CALDAV_AHEAD_DAYS = 400
ID = re.compile(r"^[0-9a-f]{8}$")
#: Mail domain -> CalDAV server, for providers whose CalDAV takes the IMAP password.
#: shortcut: only GMX was checked live (caldav.gmx.net answered 401); the others are the
#: providers' documented hosts, so a wrong one shows as the stored fetch error.
DOMAINS = {
    **dict.fromkeys(("gmx.com", "gmx.net", "gmx.de", "gmx.at", "gmx.ch"), "https://caldav.gmx.com"),
    "web.de": "https://caldav.web.de",
    **dict.fromkeys(("icloud.com", "me.com", "mac.com"), "https://caldav.icloud.com"),
    **dict.fromkeys(("fastmail.com", "fastmail.fm"), "https://caldav.fastmail.com"),
}

_running: set[str] = set()
_guard = threading.Lock()
#: Set on the thread while it fetches: httpx logs each request's full URL at INFO.
_fetching = threading.local()


class _NoAddress(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not getattr(_fetching, "on", False)


logging.getLogger("httpx").addFilter(_NoAddress())


class CalendarError(Exception):
    """A refusal whose text is safe to show: it never carries an address."""


def state() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "pronis"


def _file() -> Path:
    return state() / "calendars.json"


def _body(cal_id: str) -> Path:
    return state() / "calendars" / f"{cal_id}.ics"


def _load() -> list[dict]:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except ValueError as exc:
        raise CalendarError(f"{_file().name} does not parse: {exc.__class__.__name__}") from exc
    if not isinstance(data, list):
        raise CalendarError(f"{_file().name} is not a list")
    return [c for c in data if isinstance(c, dict)]


def _edit(change) -> list[dict]:
    """Read, change and rewrite the list under one lock; `change` edits it in place."""
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        found = _load()
        change(found)
        tmp = path.with_name(f".{path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(found, out, indent=1, ensure_ascii=False)
        tmp.replace(path)
    return found


def _host(url: str) -> str:
    return urlsplit(url).hostname or ""


def listing() -> list[dict]:
    """What the page sees of each calendar: never an iCal address or a password. A CalDAV
    entry also names its account, the owner's own address on his own cockpit."""
    out = []
    for c in _load():
        dav = c.get("caldav") if isinstance(c.get("caldav"), dict) else None
        row = {"id": c.get("id"), "name": c.get("name", ""),
               "host": _host(str(dav.get("server", "")) if dav else str(c.get("url", ""))),
               "kind": "caldav" if dav else "ical",
               "fetched": c.get("fetched"), "error": c.get("error")}
        if dav:
            row["account"] = str(dav.get("account", ""))
            row["collections"] = [str(n) for n in c.get("collections") or [] if isinstance(n, str)]
        else:
            into = c.get("copy_into") if isinstance(c.get("copy_into"), dict) else None
            row["copy_into"] = ({"account": str(into.get("account", "")),
                                 "calendar": str(into.get("calendar", ""))} if into else None)
        out.append(row)
    return out


def caldav_server(account: object) -> str | None:
    """The CalDAV server for a mail address whose domain is in `DOMAINS`, else None."""
    who = account.strip().lower() if isinstance(account, str) else ""
    return DOMAINS.get(who.rpartition("@")[2]) if "@" in who else None


def check_url(url: object) -> str:
    """The address as https/http; `webcal://` is https. Raises with no address in the text."""
    text = url.strip() if isinstance(url, str) else ""
    if text.lower().startswith("webcal://"):
        text = "https://" + text[len("webcal://"):]
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.netloc or len(text) > MAX_URL:
        raise CalendarError("a calendar is an http(s) or webcal address")
    return text


def _addresses(host: str) -> list[str]:
    try:
        return sorted({str(i[4][0]) for i in socket.getaddrinfo(host, None)})
    except (OSError, UnicodeError):
        return []


def require_public(url: str) -> None:
    """Refuse an address that is, or resolves to, anything but a public internet host:
    an add would otherwise make this box fetch its own services or the cloud metadata
    address, and the stored error says what answered.
    shortcut: resolved here, again by httpx at connect, so DNS rebinding in between
    still gets through; upgrade by pinning the connection to the checked address."""
    host = _host(url)
    found = _addresses(host) if host else []
    # A scoped IPv6 literal (fe80::1%eth0) is link-local; ip_address rejects the scope.
    if not found:
        # A box just booted or offline resolves nothing; that is not a refusal.
        raise CalendarError("the calendar's host did not resolve: is this box online?")
    if not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in found):
        raise CalendarError("a calendar must be a public internet address")


# -- writes ------------------------------------------------------------------------


def add(principal: str, name: object, address: object) -> list[dict]:
    """Cockpit only (`_label`)."""
    label = _label(principal, name)
    url = check_url(address)
    require_public(url)
    return _append({"name": label, "url": url})


def add_caldav(principal: str, name: object, server: object, account: object, *,
               transport=None) -> list[dict]:
    """Cockpit only, like `add`. No password is taken here: the login is the engine's."""
    label = _label(principal, name)
    # An account alone is enough for a provider in `DOMAINS`.
    host = (server.strip() if isinstance(server, str) else "") or caldav_server(account) or ""
    if not host:
        raise CalendarError("no CalDAV server is known for this account's provider")
    if not host.lower().startswith("https://") or not _host(host) or len(host) > MAX_URL:
        raise CalendarError("a CalDAV server is an https address")
    require_public(host)
    who = account.strip() if isinstance(account, str) else ""
    if not who or len(who) > MAX_URL:
        raise CalendarError("a CalDAV calendar names the account to log in with")
    return _append({"name": label, "caldav": {"server": host, "account": who}}, transport)


def _label(principal: str, name: object) -> str:
    # An add makes this box fetch an address, and every coding agent's child holds the surface token.
    if principal != "cockpit":
        raise PermissionError(f"principal {principal!r} may not change the calendars")
    label = name.strip() if isinstance(name, str) else ""
    if not label or len(label) > MAX_NAME:
        raise CalendarError(f"a calendar has a name of up to {MAX_NAME} characters")
    return label


def _append(fields: dict, transport=None) -> list[dict]:
    entry = {"id": secrets.token_hex(4), **fields, "fetched": None, "attempted": 0, "error": None}

    def append(found: list[dict]) -> None:
        if len(found) >= MAX_CALENDARS:
            raise CalendarError(f"at most {MAX_CALENDARS} calendars")
        who = str((fields.get("caldav") or {}).get("account", "")).lower()
        if who and any(str((c.get("caldav") or {}).get("account", "")).lower() == who
                       for c in found):
            raise CalendarError("this account's calendar is already added")
        found.append(entry)

    _edit(append)
    fetch(entry["id"], transport)
    return listing()


def copy(principal: str, cal_id: object, account: object, calendar: object) -> list[dict]:
    """Cockpit only: copy an iCal calendar into a calendar of a CalDAV account added here, or
    stop copying it (no account). The calendar-mirror job does the copy, and on its next run
    deletes the copies a stopped or changed pairing left behind."""
    if principal != "cockpit":
        raise PermissionError(f"principal {principal!r} may not change the calendars")
    if not isinstance(cal_id, str) or not ID.match(cal_id):
        raise CalendarError("a calendar is named by its id")
    who = account.strip().lower() if isinstance(account, str) else ""
    name = calendar.strip().lower() if isinstance(calendar, str) else ""

    def pair(found: list[dict]) -> None:
        source = next((c for c in found if c.get("id") == cal_id), None)
        if source is None:
            raise CalendarError("no such calendar")
        if not source.get("url"):
            # Its events already sit in that account; a copy would show twice.
            raise CalendarError("only an iCal calendar can be copied")
        if not who:
            source.pop("copy_into", None)
            return
        dav = next((c["caldav"] for c in found if isinstance(c.get("caldav"), dict)
                    and str(c["caldav"].get("account", "")).lower() == who), None)
        if dav is None:
            raise CalendarError("that account's calendar is not added here")
        owner = next((c for c in found if c.get("caldav") is dav), {})
        listed = [n for n in owner.get("collections") or [] if isinstance(n, str)]
        target = next((n for n in listed if n.lower() == name), None)
        if target is None:
            raise CalendarError("that account has no calendar of this name")
        source["copy_into"] = {"account": str(dav.get("account")), "server": str(dav.get("server")),
                               "calendar": target}

    _edit(pair)
    return listing()


def remove(principal: str, cal_id: object) -> list[dict]:
    if principal != "cockpit":
        raise PermissionError(f"principal {principal!r} may not change the calendars")
    if not isinstance(cal_id, str) or not ID.match(cal_id):
        raise CalendarError("a calendar is named by its id")
    _edit(lambda found: found.__setitem__(slice(None), [c for c in found if c.get("id") != cal_id]))
    with contextlib.suppress(FileNotFoundError):
        _body(cal_id).unlink()
    return listing()


# -- fetching ----------------------------------------------------------------------


def _download(url: str) -> bytes:
    """The body, at most `MAX_BYTES`; anything else raises `CalendarError` with a safe text."""
    require_public(url)
    _fetching.on = True
    try:
        # Luma answers 403 to urllib's default User-Agent and 200 to httpx's (2026-11-17).
        with httpx.stream("GET", url, timeout=FETCH_TIMEOUT_S, follow_redirects=False) as r:
            if r.status_code != 200:
                raise CalendarError(f"the server answered {r.status_code}")
            body = b""
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise CalendarError("the file is over 5 MB")
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        # Not str(exc): httpx puts the request's address in its messages.
        raise CalendarError(f"the fetch failed ({exc.__class__.__name__})") from None
    finally:
        _fetching.on = False
    if b"BEGIN:VCALENDAR" not in body[:4096]:
        raise CalendarError("the address did not return an iCal file")
    return body


def _download_caldav(server: str, account: str, transport=None) -> tuple[bytes, list[str]]:
    """Every calendar collection of the account as one body of joined VCALENDARs, minus the
    calendar-mirror job's copies, and the collections' names. A `CalDAVError` text is
    method + status, safe to store."""
    from . import caldav, calendar_mirror  # lazily: calendar_mirror imports this module

    require_public(server)
    try:
        user, password = calendar_mirror.imap_login(account)
    except calendar_mirror.MirrorError as exc:
        raise CalendarError(str(exc)) from None
    now = datetime.now(UTC)
    client = caldav.Client(user, password, transport)
    parts: list[str] = []
    names: list[str] = []
    _fetching.on = True
    try:
        home = client.discover(server)
        for cal in client.list_calendars(home):
            if not cal["is_calendar"]:
                continue
            names.append(cal["name"])
            for href, _, ics in client.report(urljoin(home, cal["href"]),
                                              now - timedelta(days=CALDAV_PAST_DAYS),
                                              now + timedelta(days=CALDAV_AHEAD_DAYS)):
                if not href.rstrip("/").rsplit("/", 1)[-1].startswith(calendar_mirror.PREFIX):
                    parts.append(ics.strip())
    except caldav.CalDAVError as exc:
        raise CalendarError(str(exc)) from None
    finally:
        _fetching.on = False
        client.close()
    body = "\r\n".join(parts).encode("utf-8")
    if len(body) > MAX_BYTES:
        raise CalendarError("the calendars are over 5 MB")
    return body, names


def fetch(cal_id: str, transport=None) -> None:
    """Fetch one calendar now and record the outcome; a failure keeps the last file."""
    entry = next((c for c in _load() if c.get("id") == cal_id), {})
    dav = entry.get("caldav") if isinstance(entry.get("caldav"), dict) else None
    url = str(entry.get("url", ""))
    if not url and not dav:
        return
    error, body, names = None, b"", None
    try:
        if dav:
            body, names = _download_caldav(str(dav.get("server", "")), str(dav.get("account", "")),
                                           transport)
        else:
            body = _download(url)
    except CalendarError as exc:
        error = str(exc)
    now = time.time()
    if body:
        target = _body(cal_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp")
        tmp.write_bytes(body)
        tmp.replace(target)

    listed = []

    def record(found: list[dict]) -> None:
        for c in found:
            if c.get("id") == cal_id:
                listed.append(c)
                c["attempted"], c["error"] = now, error
                if names is not None:
                    c["collections"] = names
                if body:
                    c["fetched"] = datetime.fromtimestamp(now, UTC).isoformat(timespec="seconds")

    _edit(record)
    if not listed:  # removed while the fetch ran: keep no copy of it
        with contextlib.suppress(FileNotFoundError):
            _body(cal_id).unlink()


def _refresh(cal_id: str) -> None:
    try:
        fetch(cal_id)
    except (OSError, CalendarError):
        pass  # the next read tries again; nothing here may reach a log with an address
    finally:
        with _guard:
            _running.discard(cal_id)


def _kick_stale(found: list[dict]) -> None:
    """Start a background fetch for each calendar not tried within the refresh interval."""
    try:
        every = float(read_env(REFRESH_ENV) or DEFAULT_REFRESH_MINUTES) * 60
    except ValueError:
        every = DEFAULT_REFRESH_MINUTES * 60
    for c in found:
        cal_id = str(c.get("id"))
        if time.time() - float(c.get("attempted") or 0) < every:
            continue
        with _guard:
            if cal_id in _running:
                continue
            _running.add(cal_id)
        threading.Thread(target=_refresh, args=(cal_id,), daemon=True).start()


# -- reading -----------------------------------------------------------------------


def events_on(wanted: Iterable[date]) -> dict[date, list[dict]]:
    """Each wanted day's events across every calendar kept here, off the last file fetched."""
    wanted = list(wanted)
    out: dict[date, list[dict]] = {day: [] for day in wanted}
    try:
        found = _load()
    except CalendarError:
        return out  # the list's own error shows in the Agenda panel's reads, not in the day
    _kick_stale(found)
    for c in found:
        try:
            text = _body(str(c.get("id"))).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for day, events in parse(text, wanted).items():
            out[day] += events
    return out


def current() -> tuple[set[str], set[str]]:
    """What the copies kept here know better than Thunderbird's, which stops when it is closed:
    the addresses of the calendars (a Google one is named by its address) and the ids of the
    events. Only a copy fetched without error within CURRENT counts. An id seen as a single
    occurrence only is left out: it says nothing about the rest of its series."""
    addresses: set[str] = set()
    uids: set[str] = set()
    try:
        found = _load()
    except CalendarError:
        return addresses, uids
    for c in found:
        try:
            age = datetime.now(UTC) - datetime.fromisoformat(str(c.get("fetched")))
            if c.get("error") or age > CURRENT:
                continue
            text = _body(str(c.get("id"))).read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError, TypeError):
            continue
        calname = re.search(r"(?m)^X-WR-CALNAME:(.*@.*?)\s*$", text)
        if calname:
            addresses.add(calname.group(1).strip().lower())
        for props in _vevents(text):
            by = {name: value for name, _, value, _ in props}
            if by.get("UID") and "RECURRENCE-ID" not in by:
                uids.add(by["UID"])
    return addresses, uids


def _unfold(text: str) -> list[str]:
    return re.sub(r"\r?\n[ \t]", "", text).splitlines()


def _prop(line: str) -> tuple[str, dict[str, str], str]:
    # A quoted parameter value (TZID="(UTC+01:00) Brussels") may hold ':' and ';'.
    cuts, quoted = [], False
    for i, ch in enumerate(line):
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch in ";:":
            cuts.append(i)
            if ch == ":":
                break
    if not cuts or line[cuts[-1]] != ":":
        return "", {}, ""
    parts, start = [], 0
    for i in cuts:
        parts.append(line[start:i])
        start = i + 1
    name, *params = parts
    return (name.upper(),
            dict((k, v.strip('"')) for k, v in (p.split("=", 1) for p in params if "=" in p)),
            line[start:])


def _stamp(value: str, params: dict[str, str]) -> tuple[datetime, bool]:
    """A DTSTART-like value as local wall time, and whether it is a whole day."""
    if params.get("VALUE") == "DATE" or len(value) == 8:
        return datetime.strptime(value[:8], "%Y%m%d"), True
    moment = datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
    if value.endswith("Z"):
        return moment.replace(tzinfo=UTC).astimezone().replace(tzinfo=None), False
    if tz := params.get("TZID"):
        with contextlib.suppress(ZoneInfoNotFoundError, ValueError):
            return moment.replace(tzinfo=ZoneInfo(tz)).astimezone().replace(tzinfo=None), False
    # shortcut: a floating time, or a TZID this box does not know, is read as local wall time.
    return moment, False


def _vevents(text: str) -> list[list[tuple[str, dict[str, str], str, str]]]:
    events, current = [], None
    for line in _unfold(text):
        if line.upper() == "BEGIN:VEVENT":
            current = []
        elif line.upper() == "END:VEVENT":
            if current is not None:
                events.append(current)
            current = None
        elif current is not None and ":" in line:
            current.append((*_prop(line), line))
    return events


def parse(text: str, wanted: Iterable[date]) -> dict[date, list[dict]]:
    """The events of an iCal file on each wanted day, in the shape `agenda.days` returns."""
    from . import agenda  # lazily: agenda imports this module for the merge

    wanted = list(wanted)
    out: dict[date, list[dict]] = {day: [] for day in wanted}
    items = []
    calname = next((v.strip() for n, _, v, _ in
                    ((*_prop(line), line) for line in _unfold(text)) if n == "X-WR-CALNAME"), "")
    owner = calname.lower() if "@" in calname else ""
    for props in _vevents(text):
        by = {}
        for name, params, value, line in props:
            by.setdefault(name, (params, value, line))
        if by.get("STATUS", ({}, "", ""))[1].upper() == "CANCELLED" or "DTSTART" not in by:
            continue
        try:
            first, all_day = _stamp(by["DTSTART"][1], by["DTSTART"][0])
            end = _stamp(by["DTEND"][1], by["DTEND"][0])[0] if "DTEND" in by else first
            moved = _stamp(by["RECURRENCE-ID"][1], by["RECURRENCE-ID"][0])[0].date() \
                if "RECURRENCE-ID" in by else None
        except ValueError:
            continue
        rules = "\n".join(line for name, _, _, line in props if name in ("RRULE", "EXDATE"))
        got = {k: _text(by[k][1]) for k in agenda.WHERE_KEYS if k in by}
        place = agenda.where(got)
        place |= agenda.details(got, place, **_people(props, owner, calname))
        items.append((by.get("UID", ({}, "", ""))[1], str(by.get("SUMMARY", ({}, "", ""))[1]),
                      first, end, all_day, moved, rules, place))
    replaced = {(uid, moved) for uid, _, _, _, _, moved, _, _ in items if moved}
    for day in wanted:
        for uid, title, first, end, all_day, moved, rules, place in items:
            if moved or "RRULE:" not in rules:
                # An all-day event spans [start, end): DTEND is the day after the last.
                last = first.date()
                if all_day:
                    last = max(end.date() - timedelta(days=1), last)
                if not first.date() <= day <= last:
                    continue
            elif (uid, day) in replaced or not agenda._occurs(rules, first, day):
                continue
            at = datetime.combine(day, first.time())
            out[day].append({"title": _text(title) or "(no title)", "all_day": all_day,
                             "start": None if all_day else at.strftime("%H:%M"),
                             "end": None if all_day else (at + (end - first)).strftime("%H:%M"),
                             **place})
        out[day].sort(key=lambda e: (not e["all_day"], e["start"] or ""))
    return out


def _people(props: list, owner: str, calendar: str) -> dict[str, str]:
    """Who organizes the event and what the owner (the calendar named by an address) answered."""
    out = {"calendar": calendar}
    for name, params, value, _ in props:
        who = value.lower().removeprefix("mailto:")
        if name == "ORGANIZER" and "organizer" not in out:
            out["organizer"] = params.get("CN") or who
        elif name == "ATTENDEE" and owner and who == owner and params.get("PARTSTAT"):
            out["response"] = params["PARTSTAT"].lower()
    return out


def _text(value: str) -> str:
    return re.sub(r"\\([,;nN\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1),
                  value).strip()
