"""Copy an iCal calendar the composition already fetches into a CalDAV calendar, as a background job.

Why: GMX refused Google's secret iCal address as a subscription, and a subscription could
not mark the invitations the owner has not answered anyway. The source is fetched by
`calendars.fetch` (one fetcher, one place the address lives); the target is written over
CalDAV with the login of an engine IMAP account (one password for mail and calendar).

Setup is on Home: an iCal calendar's **Copy into** choice stores a pairing on its entry
(`copy_into` in `calendars.json`, `calendars.copy`), naming a calendar of a CalDAV account added
there. Every pairing is copied each run; one with no pairing copies nothing. A pairing stopped,
changed or whose source was removed has its copies deleted on the next run (the state file keeps
each pairing's account, server and calendar for that). The target is found each run by RFC 6764
discovery, by display name.

The setup before that was environment variables in the box's `jobs.local.toml`
(`[jobs.calendar-mirror.env]`): `PRONIS_CALENDAR_MIRROR_SOURCE` (name or id on Home), `_ACCOUNT`,
`_SERVER`, optionally `_CALENDAR` (default the source's name; created when absent) and `_OWNER`
(the invitee address, when the feed's `X-WR-CALNAME` is not an email). The first run of this
version writes them onto the source's entry and moves the old flat state under that pairing with
its etags, so the copies already made are not written again; after that they are ignored.

The copy carries time, title, place, description and recurrence and no `ORGANIZER` or
`ATTENDEE`: a CalDAV server doing RFC 6638 scheduling (GMX has an Outbox) may email an
invitation to every attendee of an event it receives, which would put mail from the owner's
personal address into a work calendar's clients' inboxes. What those lines and the conference
property said goes into the description as text instead: the meeting link, the organizer and
each participant with their answer, above the source's own description (HTML made plain). An
unanswered invitation is marked `(?) ` with `STATUS:TENTATIVE`; a declined or cancelled one is
left out.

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
from urllib.parse import urljoin

import httpx

from surface.pronis_env import env as read_env

from . import agenda, caldav, calendars

PREFIX = "hai-mirror-"
PAST_ENV = "PRONIS_CALENDAR_MIRROR_PAST_DAYS"
ENV = "PRONIS_CALENDAR_MIRROR_"
REQUIRED = ("SOURCE", "ACCOUNT", "SERVER")
DEFAULT_PAST_DAYS = 7
_STRIP = ("ORGANIZER", "ATTENDEE")
_STRIP_PREFIX = ("X-GOOGLE-", "X-MS-")
# Rewritten from the event's own lines by `_description`; the HTML twins would win over it.
_REWRITE = ("DESCRIPTION", "X-ALT-DESC", "X-MOZ-GOOGLE-HTML-DESCRIPTION")
_ANSWER = {"ACCEPTED": "accepted", "DECLINED": "declined", "TENTATIVE": "maybe",
           "DELEGATED": "delegated"}


class MirrorError(Exception):
    """A refusal whose text is safe to log: it never carries an address or a password."""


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


def _setup() -> dict[str, str] | None:
    """The job's settings from the environment, or None when none of the required are set."""
    got = {k: read_env(ENV + k, "").strip() for k in (*REQUIRED, "CALENDAR", "OWNER")}
    missing = [ENV + k for k in REQUIRED if not got[k]]
    if len(missing) == len(REQUIRED):
        return None
    if missing:
        raise MirrorError(f"set up needs {', '.join(missing)}")
    return got


def _source_id(wanted: str) -> tuple[str, str]:
    """(calendar id, name) of the Home calendar whose id, else name (any case), is `wanted`."""
    cals = calendars.listing()
    hits = [c for c in cals if c["id"] == wanted] or \
        [c for c in cals if str(c["name"]).lower() == wanted.lower()]
    if len(hits) != 1:
        raise MirrorError(f"{len(hits)} calendars on Home match the source")
    return hits[0]["id"], str(hits[0]["name"])


def _target(client: caldav.Client, server: str, name: str, create: bool = True) -> str | None:
    """The collection URL named `name` on the server's calendar home, created when absent
    (else None)."""
    home = client.discover(server)
    for cal in client.list_calendars(home):
        if cal["is_calendar"] and cal["name"].lower() == name.lower():
            return urljoin(home, cal["href"])
    if not create:
        return None
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") \
        or hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    url = home.rstrip("/") + f"/hai-{slug}/"
    client.mkcalendar(url, name)
    return url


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
    raise MirrorError("the engine has no imap login for the set-up account")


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


def _who(params: dict[str, str], value: str) -> str:
    address = re.sub(r"(?i)^mailto:", "", value).strip()
    name = params.get("CN", "").strip()
    return f"{name} <{address}>" if name and name.lower() != address.lower() else address


def _description(ev: list[str]) -> str:
    """The event's description as plain text, headed by what the copy cannot carry as
    properties: the meeting link, the organizer and each participant with their answer."""
    link, organizer, people, text = "", "", [], ""
    for name, params, value, _ in _props(ev):
        if name in agenda.CONFERENCE and not link:
            link = value.strip()
        elif name == "ORGANIZER":
            organizer = _who(params, value)
        elif name == "ATTENDEE":
            answer = _ANSWER.get(params.get("PARTSTAT", "").upper(), "not answered")
            people.append(f"- {_who(params, value)} ({answer})")
        elif name == "DESCRIPTION":
            text = agenda._plain(calendars._text(value), limit=None)
    head = ([f"Meeting link: {link}"] if link else []) \
        + ([f"Organizer: {organizer}"] if organizer else []) \
        + (["Participants:", *people] if people else [])
    return "\n\n".join(part for part in ("\n".join(head), text) if part)


def _escape(text: str) -> str:
    """RFC 5545 TEXT: backslash, semicolon and comma escaped, newlines as `\\n`."""
    return re.sub(r"([\\;,])", r"\\\1", text.replace("\r", "")).replace("\n", "\\n")


def _clean(ev: list[str], mark: bool) -> list[str]:
    """The event without scheduling properties, marked tentative when `mark`."""
    out, depth, summary, nested = [], 0, False, None
    for line in ev:
        name, _, _ = calendars._prop(line)
        if name in _STRIP or name.startswith(_STRIP_PREFIX):
            continue
        if name == "BEGIN":
            depth += 1
            nested = len(out) if nested is None else nested
        elif name == "END":
            depth -= 1
        elif depth == 0 and (name in _REWRITE or (mark and name == "STATUS")):
            continue
        elif depth == 0 and mark and name == "SUMMARY":
            line, summary = re.sub(r"^([^:]*(?:\"[^\"]*\"[^:]*)*:)", r"\1(?) ", line, count=1), True
        out.append(line)
    added = [f"DESCRIPTION:{_escape(text)}"] if (text := _description(ev)) else []
    if mark:
        added += ["STATUS:TENTATIVE"] + ([] if summary else ["SUMMARY:(?) "])
    # RFC 5545 puts an event's own properties before its alarms.
    at = len(out) if nested is None else nested
    return ["BEGIN:VEVENT", *out[:at], *added, *out[at:], "END:VEVENT"]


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


def _migrate_env() -> str | None:
    """The env setup written once onto its source's entry; that source's id, or None unset."""
    got = _setup()
    if got is None:
        return None
    source, name = _source_id(got["SOURCE"])
    into = {"account": got["ACCOUNT"], "server": got["SERVER"],
            "calendar": got["CALENDAR"] or name, **({"owner": got["OWNER"]} if got["OWNER"] else {})}

    def write(found: list[dict]) -> None:
        for c in found:
            if c.get("id") == source and not isinstance(c.get("copy_into"), dict):
                c["copy_into"] = into

    calendars._edit(write)
    return source


def _key(source: str, into: dict) -> str:
    return f"{source} {str(into.get('account', '')).lower()} {str(into.get('calendar', '')).lower()}"


def _copy(source: str, into: dict, names: dict[str, dict], past: int, now: datetime,
          transport: httpx.BaseTransport | None) -> str:
    """One pairing's pass; `names` (its state) is updated in place as each write lands."""
    for field in ("account", "server", "calendar"):
        if not str(into.get(field) or "").strip():
            raise MirrorError(f"the pairing has no {field}")
    user, password = imap_login(str(into["account"]))
    calendars.fetch(source)
    try:
        text = calendars._body(source).read_text(encoding="utf-8", errors="replace")
    except OSError:
        raise MirrorError("the source calendar has no stored file") from None
    wanted, counts = build(text, str(into.get("owner") or into["account"]), now, past)
    put = unchanged = deleted = 0
    client = caldav.Client(user, password, transport)
    try:
        base = _target(client, str(into["server"]), str(into["calendar"])).rstrip("/") + "/"
        for name, ics in wanted.items():
            # Google sets DTSTAMP to the feed's generation time and Luma bumps SEQUENCE on
            # every fetch, so neither says anything changed.
            digest = hashlib.sha256(re.sub(r"^(?:DTSTAMP|SEQUENCE)[:;][^\r\n]*\r\n", "", ics,
                                           flags=re.M)
                                    .encode("utf-8")).hexdigest()
            have = names.get(name, {})
            if have.get("hash") == digest:
                unchanged += 1
                continue
            etag = _put(client, base + name, ics, have.get("etag"))
            names[name] = {"etag": etag, "hash": digest}
            put += 1
        for name in [n for n in names if n.startswith(PREFIX) and n not in wanted]:
            _delete(client, base + name, names[name].get("etag"))
            del names[name]
            deleted += 1
    finally:
        client.close()
    return (f"put {put}, unchanged {unchanged}, deleted {deleted}, "
            f"skipped declined {counts['declined']}, pending {counts['pending']}")


def _clear(pair: dict, transport: httpx.BaseTransport | None) -> int:
    """Delete a stopped pairing's copies; `pair["names"]` shrinks as each delete lands."""
    names = pair.setdefault("names", {})
    user, password = imap_login(str(pair.get("account", "")))
    client = caldav.Client(user, password, transport)
    deleted = 0
    try:
        base = _target(client, str(pair.get("server", "")), str(pair.get("calendar", "")),
                       create=False)
        for name in [n for n in names if n.startswith(PREFIX)]:
            if base:
                _delete(client, base.rstrip("/") + "/" + name, names[name].get("etag"))
                deleted += 1
            del names[name]
    finally:
        client.close()
    return deleted


def run(transport: httpx.BaseTransport | None = None, now: datetime | None = None) -> str | None:
    """One pass over every pairing; the summary line, or None when nothing is or was paired."""
    try:
        past = int(read_env(PAST_ENV) or DEFAULT_PAST_DAYS)
    except ValueError:
        raise MirrorError(f"{PAST_ENV} is not a number") from None
    raw = _load_state()
    legacy: dict | None = None
    legacy_source: str | None = None
    if raw.get("version") == 2:
        pairs = raw.get("pairs") if isinstance(raw.get("pairs"), dict) else {}
    else:
        legacy_source = _migrate_env()
        legacy = {k: v for k, v in raw.items() if k.startswith(PREFIX)}
        pairs = {}
    paired = [(str(c["id"]), str(c.get("name", "")), c["copy_into"]) for c in calendars._load()
              if c.get("id") and isinstance(c.get("copy_into"), dict)]
    if legacy and legacy_source is None and len(paired) == 1:
        legacy_source = paired[0][0]
    if legacy and legacy_source is None:
        raise MirrorError("the old state names no pairing: set PRONIS_CALENDAR_MIRROR_SOURCE once")
    if not paired and not pairs:
        return None
    now = now or datetime.now()
    lines: list[str] = []
    failed: list[str] = []
    keep = set()

    def save() -> None:
        _save_state({"version": 2, "pairs": pairs})

    for source, label, into in paired:
        key = _key(source, into)
        keep.add(key)
        pair = pairs.setdefault(key, {"names": {}})
        if legacy and source == legacy_source and not pair["names"]:
            pair["names"], legacy = legacy, None
        pair.update({k: str(into.get(k, "")) for k in ("account", "server", "calendar")})
        try:
            lines.append(f"{label}: " + _copy(source, into, pair["names"], past, now, transport))
        except (MirrorError, caldav.CalDAVError, calendars.CalendarError) as exc:
            failed.append(f"{label}: {exc}")
        finally:
            save()
    for key in [k for k in pairs if k not in keep]:
        pair = pairs[key]
        try:
            n = _clear(pair, transport)
            lines.append(f"stopped copying into {pair.get('calendar', '')}: deleted {n}")
            del pairs[key]
        except (MirrorError, caldav.CalDAVError) as exc:
            failed.append(f"stopped copy into {pair.get('calendar', '')}: {exc}")
        finally:
            save()
    if failed:
        raise MirrorError("; ".join(lines + failed))
    return "; ".join(lines)


def main() -> int:
    # httpx logs every request's full URL at INFO, and a CalDAV path carries the account.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        line = run()
    except (MirrorError, caldav.CalDAVError, calendars.CalendarError) as exc:
        print(f"calendar-mirror: {exc}", file=sys.stderr)
        return 1
    unset = "nothing to copy (no calendar on Home has Copy into set)"
    print(f"calendar-mirror: {line or unset}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
