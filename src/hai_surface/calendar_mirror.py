"""Copy an iCal calendar HAI OS already fetches into a CalDAV calendar, as a background job.

Why: GMX refused Google's secret iCal address as a subscription, and a subscription could
not mark the invitations the owner has not answered anyway. The source is fetched by
`calendars.fetch` (one fetcher, one place the address lives); the target is written over
CalDAV with the login of an engine IMAP account (one password for mail and calendar).

The pairing is `$XDG_STATE_HOME/hai/calendar-mirror.json`:
`{"source": <calendars.json id>, "account": <imap email>, "target": <calendar URL>}`, plus an
optional `"owner"` (the address the invitations are sent to, when the feed's `X-WR-CALNAME`
is not an email). No file means nothing is paired and the job does nothing.

The copy carries time, title, place, description, recurrence and conference link and no
`ORGANIZER` or `ATTENDEE`: a CalDAV server doing RFC 6638 scheduling (GMX has an Outbox) may
email an invitation to every attendee of an event it receives, which would put mail from the
owner's personal address into Ingram's clients' inboxes. An unanswered invitation is marked
`(?) ` with `STATUS:TENTATIVE`; a declined or cancelled one is left out.

The job writes and deletes only `hai-mirror-<sha1(uid)>.ics` resources its state file lists
(`calendar-mirror-state.json`), so the owner's own events are never touched.
shortcut: declined/cancelled is decided from a series' master, an override declined alone
still shows; upgrade when an owner declines single occurrences.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from . import caldav, calendars

PREFIX = "hai-mirror-"
PAST_ENV = "HAI_CALENDAR_MIRROR_PAST_DAYS"
DEFAULT_PAST_DAYS = 7
_STRIP = ("ORGANIZER", "ATTENDEE")
_STRIP_PREFIX = ("X-GOOGLE-", "X-MS-")


class MirrorError(Exception):
    """A refusal whose text is safe to log: it never carries an address or a password."""


def pairing_file() -> Path:
    return calendars.state() / "calendar-mirror.json"


def state_file() -> Path:
    return calendars.state() / "calendar-mirror-state.json"


def openjarvis_home() -> Path:
    return Path(os.environ.get("OPENJARVIS_HOME") or Path.home() / ".openjarvis")


def _read_json(path: Path, what: str):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (ValueError, OSError) as exc:
        raise MirrorError(f"{what} does not read ({exc.__class__.__name__})") from None


def load_pairing() -> dict | None:
    data = _read_json(pairing_file(), pairing_file().name)
    if data is None:
        return None
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) and data[k]
                                             for k in ("source", "account", "target")):
        raise MirrorError(f"{pairing_file().name} needs source, account and target")
    if not calendars.ID.match(data["source"]):
        raise MirrorError("the pairing's source is not a calendar id")
    return data


def imap_login(account: str) -> tuple[str, str]:
    """The engine's stored login for `account`: read by key in-process, never printed."""
    data = _read_json(openjarvis_home() / "connectors" / "imap.json", "imap.json")
    if not isinstance(data, dict):
        raise MirrorError("the engine has no imap login")
    others = data.get("others") or []
    for acc in [data, *(others.values() if isinstance(others, dict) else others)]:
        if isinstance(acc, dict) and str(acc.get("email", "")).lower() == account.lower() \
                and acc.get("password"):
            return str(acc["email"]), str(acc["password"])
    raise MirrorError("the engine has no imap login for the paired account")


# -- iCal --------------------------------------------------------------------------------


def fold(line: str) -> str:
    """RFC 5545 folding at 75 octets, never inside a UTF-8 character."""
    parts, cur, size, room = [], [], 0, 75
    for ch in line:
        n = len(ch.encode("utf-8"))
        if size + n > room:
            parts.append("".join(cur))
            cur, size, room = [], 0, 74
        cur.append(ch)
        size += n
    parts.append("".join(cur))
    return "\r\n ".join(parts)


def _props(lines: list[str]):
    """(name, params, value, line) of the lines outside any nested component (a VALARM)."""
    depth = 0
    for line in lines:
        name, params, value = calendars._prop(line)
        if name == "BEGIN":
            depth += 1
        elif name == "END":
            depth -= 1
        elif depth == 0 and name:
            yield name, params, value, line


def split(text: str) -> tuple[str, list[list[str]], dict[str, list[str]]]:
    """(calendar name, VEVENT line lists, {TZID: VTIMEZONE inner lines}) of an iCal body."""
    name, events, zones = "", [], {}
    cur: list[str] | None = None
    kind, depth = "", 0
    for line in calendars._unfold(text):
        key, _, value = calendars._prop(line)
        if cur is None:
            if key == "BEGIN" and value.upper() in ("VEVENT", "VTIMEZONE"):
                cur, kind, depth = [], value.upper(), 0
            elif key == "X-WR-CALNAME":
                name = value
            continue
        if key == "BEGIN":
            depth += 1
        elif key == "END":
            if depth == 0:
                if kind == "VEVENT":
                    events.append(cur)
                elif tz := next((v for n, _, v, _ in _props(cur) if n == "TZID"), ""):
                    zones[tz] = cur
                cur = None
                continue
            depth -= 1
        cur.append(line)
    return name, events, zones


def _first(ev: list[str], key: str) -> tuple[dict[str, str], str] | None:
    return next(((p, v) for n, p, v, _ in _props(ev) if n == key), None)


def _partstat(ev: list[str], owner: str) -> str:
    for n, params, value, _ in _props(ev):
        if n == "ATTENDEE" and value.lower() == f"mailto:{owner.lower()}":
            return params.get("PARTSTAT", "").upper()
    return ""


def _end(ev: list[str]) -> datetime | None:
    got = _first(ev, "DTEND") or _first(ev, "DTSTART")
    try:
        return calendars._stamp(got[1], got[0])[0] if got else None
    except ValueError:
        return None


def _clean(ev: list[str], mark: bool) -> list[str]:
    """The event without scheduling properties, marked tentative when `mark`."""
    out, depth, summary = [], 0, False
    for line in ev:
        name, _, _ = calendars._prop(line)
        if name in _STRIP or name.startswith(_STRIP_PREFIX):
            continue
        if name == "BEGIN":
            depth += 1
        elif name == "END":
            depth -= 1
        elif depth == 0 and mark and name == "STATUS":
            continue
        elif depth == 0 and mark and name == "SUMMARY":
            line, summary = re.sub(r"^([^:]*(?:\"[^\"]*\"[^:]*)*:)", r"\1(?) ", line, count=1), True
        out.append(line)
    if mark:
        out += ["STATUS:TENTATIVE"] + ([] if summary else ["SUMMARY:(?) "])
    return ["BEGIN:VEVENT", *out, "END:VEVENT"]


def build(text: str, owner: str, now: datetime, past_days: int) -> tuple[dict[str, str], dict]:
    """({resource name: ics text}, counts) for every UID of `text` worth copying."""
    cal_name, events, zones = split(text)
    owner = cal_name if "@" in cal_name else owner
    if not events:
        raise MirrorError("the source holds no events")
    groups: dict[str, list[list[str]]] = {}
    for ev in events:
        uid = (_first(ev, "UID") or ({}, ""))[1]
        if uid:
            groups.setdefault(uid, []).append(ev)
    # Google lists a series' overrides in a new order on each fetch: without a fixed order
    # every run would see a changed body and PUT the series again.
    for group in groups.values():
        group.sort(key=lambda e: (_first(e, "RECURRENCE-ID") or ({}, ""))[1])
    horizon = now - timedelta(days=past_days)
    out: dict[str, str] = {}
    counts = {"declined": 0, "pending": 0}
    for uid, group in groups.items():
        if any(_first(ev, "X-HAI-BUSY") for ev in group):
            continue
        master = next((e for e in group if not _first(e, "RECURRENCE-ID")), group[0])
        status = (_first(master, "STATUS") or ({}, ""))[1].upper()
        if _partstat(master, owner) == "DECLINED" or status == "CANCELLED":
            counts["declined"] += 1
            continue
        ends = [e for e in map(_end, group) if e]
        if not any(_first(e, "RRULE") for e in group) and ends and max(ends) < horizon:
            continue
        marks = [_partstat(e, owner) == "NEEDS-ACTION" for e in group]
        counts["pending"] += any(marks)
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//HAI OS//calendar-mirror//EN",
                 "CALSCALE:GREGORIAN"]
        tzids = sorted({p["TZID"] for e in group for _, p, _, _ in _props(e) if p.get("TZID")})
        for tz in tzids:
            if tz in zones:
                lines += ["BEGIN:VTIMEZONE", *zones[tz], "END:VTIMEZONE"]
        for e, mark in zip(group, marks, strict=True):
            lines += _clean(e, mark)
        lines.append("END:VCALENDAR")
        name = f"{PREFIX}{hashlib.sha1(uid.encode('utf-8')).hexdigest()}.ics"
        out[name] = "".join(fold(line) + "\r\n" for line in lines)
    return out, counts


# -- sync --------------------------------------------------------------------------------


def _load_state() -> dict[str, dict]:
    data = _read_json(state_file(), state_file().name)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise MirrorError(f"{state_file().name} is not an object")
    return data


def _save_state(state: dict[str, dict]) -> None:
    path = state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(state, out, indent=1)
    os.replace(tmp, path)


def _put(client: caldav.Client, url: str, ics: str, etag: str | None) -> str | None:
    try:
        new = client.put(url, ics, etag)
    except caldav.CalDAVError as exc:
        if exc.status != 412:
            raise
        new = client.put(url, ics, client.etag(url))  # changed under us: once more
    return new or client.etag(url)


def _delete(client: caldav.Client, url: str, etag: str | None) -> None:
    try:
        if etag:
            client.delete(url, etag)
            return
    except caldav.CalDAVError as exc:
        if exc.status == 404:
            return
        if exc.status != 412:
            raise
    if current := client.etag(url):
        client.delete(url, current)


def run(transport: httpx.BaseTransport | None = None, now: datetime | None = None) -> str | None:
    """One pass; the summary line, or None when nothing is paired."""
    pair = load_pairing()
    if pair is None:
        return None
    try:
        past = int(os.environ.get(PAST_ENV) or DEFAULT_PAST_DAYS)
    except ValueError:
        raise MirrorError(f"{PAST_ENV} is not a number") from None
    user, password = imap_login(pair["account"])
    calendars.fetch(pair["source"])
    try:
        text = calendars._body(pair["source"]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        raise MirrorError("the source calendar has no stored file") from None
    state = _load_state()
    wanted, counts = build(text, pair.get("owner") or pair["account"],
                           now or datetime.now(), past)
    base = pair["target"].rstrip("/") + "/"
    put = unchanged = deleted = 0
    client = caldav.Client(user, password, transport)
    try:
        for name, ics in wanted.items():
            # Google sets DTSTAMP to the feed's generation time, so it says nothing changed.
            digest = hashlib.sha256(re.sub(r"^DTSTAMP:[^\r\n]*\r\n", "", ics, flags=re.M)
                                    .encode("utf-8")).hexdigest()
            have = state.get(name, {})
            if have.get("hash") == digest:
                unchanged += 1
                continue
            etag = _put(client, base + name, ics, have.get("etag"))
            state[name] = {"etag": etag, "hash": digest}
            put += 1
        for name in [n for n in state if n.startswith(PREFIX) and n not in wanted]:
            _delete(client, base + name, state[name].get("etag"))
            del state[name]
            deleted += 1
    finally:
        client.close()
        _save_state(state)
    return (f"put {put}, unchanged {unchanged}, deleted {deleted}, "
            f"skipped declined {counts['declined']}, pending {counts['pending']}")


def main() -> int:
    # httpx logs every request's full URL at INFO, and a CalDAV path carries the account.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        line = run()
    except (MirrorError, caldav.CalDAVError, calendars.CalendarError) as exc:
        print(f"calendar-mirror: {exc}", file=sys.stderr)
        return 1
    print(f"calendar-mirror: {line or 'nothing paired'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
