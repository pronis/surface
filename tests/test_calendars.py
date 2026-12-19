"""calendars.py: the calendars the composition keeps beside Thunderbird's, merged by agenda.days."""

from __future__ import annotations

import json
import stat
import threading
import time
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from surface import agenda, calendars
from tests.test_gateway import ask_over_the_socket

TOKEN_IN_URL = "SECRETTOKEN123"
ADDRESS = f"https://calendar.example/private/{TOKEN_IN_URL}/basic.ics"
DAYS = [date(2026, 9, 30) + timedelta(days=n) for n in range(22)]  # 30 Sep .. 21 Oct 2026

ICS = "\r\n".join([
    "BEGIN:VCALENDAR", "VERSION:2.0",
    # A plain event, its title folded across two lines and carrying an escaped comma.
    "BEGIN:VEVENT", "UID:plain", "DTSTART:20261008T103000", "DTEND:20261008T110000",
    "SUMMARY:Dentist\\, Rue", "  Royale", "END:VEVENT",
    # A weekly series (Wednesdays) with one EXDATE: 14 Oct is skipped.
    "BEGIN:VEVENT", "UID:weekly", "DTSTART:20260930T090000", "DTEND:20260930T091500",
    "SUMMARY:Standup", "RRULE:FREQ=WEEKLY", "EXDATE:20261014T090000", "END:VEVENT",
    # The same series' 21 Oct moved to the afternoon.
    "BEGIN:VEVENT", "UID:weekly", "RECURRENCE-ID:20261021T090000", "DTSTART:20261021T150000",
    "DTEND:20261021T151500", "SUMMARY:Standup (late)", "END:VEVENT",
    "BEGIN:VEVENT", "UID:gone", "DTSTART:20261008T140000", "DTEND:20261008T150000",
    "SUMMARY:Cancelled", "STATUS:CANCELLED", "END:VEVENT",
    # An all-day event over 12 and 13 Oct (DTEND is the day after the last).
    "BEGIN:VEVENT", "UID:trip", "DTSTART;VALUE=DATE:20261012", "DTEND;VALUE=DATE:20261014",
    "SUMMARY:Trip", "END:VEVENT",
    # A series ending after two occurrences.
    "BEGIN:VEVENT", "UID:two", "DTSTART:20261001T180000", "DTEND:20261001T190000",
    "SUMMARY:Twice", "RRULE:FREQ=DAILY;COUNT=2", "END:VEVENT",
    "END:VCALENDAR", ""])


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    """The fake hosts here resolve nowhere; make them a public address."""
    monkeypatch.setattr(calendars, "_addresses", lambda host: ["93.184.216.34"])


def keep(body: str = ICS, *, attempted: float | None = None, cal_id: str = "abcd0123") -> str:
    """A calendar on disk as the fetch leaves it, tried just now so nothing refetches."""
    calendars._edit(lambda found: found.append(
        {"id": cal_id, "name": "Work", "url": ADDRESS, "fetched": "2026-10-14T08:00:00+00:00",
         "attempted": time.time() if attempted is None else attempted, "error": None}))
    calendars._body(cal_id).parent.mkdir(parents=True, exist_ok=True)
    calendars._body(cal_id).write_text(body, encoding="utf-8")
    return cal_id


def test_a_kept_calendar_is_merged_with_no_thunderbird_profile():
    keep()
    got = agenda.days(None, DAYS)
    shown = {d.isoformat(): [(e["title"], e["start"], e["end"]) for e in evs]
             for d, evs in got.items() if evs}
    assert shown == {
        "2026-09-30": [("Standup", "09:00", "09:15")],
        "2026-10-01": [("Twice", "18:00", "19:00")],
        "2026-10-02": [("Twice", "18:00", "19:00")],
        "2026-10-07": [("Standup", "09:00", "09:15")],
        "2026-10-08": [("Dentist, Rue Royale", "10:30", "11:00")],
        "2026-10-12": [("Trip", None, None)],
        "2026-10-13": [("Trip", None, None)],
        "2026-10-21": [("Standup (late)", "15:00", "15:15")],
    }  # no Cancelled; no Standup on 14 Oct (EXDATE) nor at 09:00 on 21 Oct (moved); Twice stops


def test_a_utc_time_is_shown_as_local_wall_time():
    keep("BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART:20261008T080000Z\nDTEND:20261008T090000Z\n"
         "SUMMARY:Call\nEND:VEVENT\nEND:VCALENDAR\n")
    local = datetime(2026, 10, 8, 8, tzinfo=UTC).astimezone()
    got = agenda.days(None, [local.date()])[local.date()]
    assert [(e["start"], e["end"]) for e in got] == [
        (local.strftime("%H:%M"), (local + timedelta(hours=1)).strftime("%H:%M"))]


def test_the_list_never_carries_the_address(monkeypatch):
    monkeypatch.setattr(calendars, "_download", lambda url: ICS.encode())
    listed = calendars.add("cockpit", "Work", ADDRESS)
    assert len(listed) == 1 and listed[0]["host"] == "calendar.example"
    for seen in (listed, calendars.listing(), agenda.read(None, date(2026, 10, 8))):
        assert TOKEN_IN_URL not in json.dumps(seen)
    assert set(listed[0]) == {"id", "name", "host", "kind", "fetched", "error", "copy_into"}
    # The state file is the one place the address lives, and only the owner reads it.
    assert TOKEN_IN_URL in calendars._file().read_text()
    assert stat.S_IMODE(calendars._file().stat().st_mode) == 0o600
    assert calendars._body(listed[0]["id"]).read_text().startswith("BEGIN:VCALENDAR")


def test_a_failed_fetch_stores_no_address(monkeypatch):
    def refused(method, url, **kwargs):
        raise httpx.ConnectError(f"cannot reach {url}")

    monkeypatch.setattr(httpx, "stream", refused)
    listed = calendars.add("cockpit", "Work", ADDRESS)
    assert listed[0]["error"] == "the fetch failed (ConnectError)" and listed[0]["fetched"] is None
    assert TOKEN_IN_URL not in json.dumps(listed)


def test_a_file_over_the_cap_or_not_ical_is_refused(monkeypatch):
    @contextmanager
    def stream(chunks, status=200):
        yield type("R", (), {"status_code": status, "iter_bytes": lambda self: iter(chunks)})()

    big = [b"BEGIN:VCALENDAR" + b"x" * calendars.MAX_BYTES]
    for chunks, status, said in ((big, 200, "over 5 MB"), ([b"<html>"], 200, "iCal file"),
                                 ([b""], 404, "answered 404")):
        monkeypatch.setattr(httpx, "stream", lambda *a, chunks=chunks, status=status, **k:
                            stream(chunks, status))
        with pytest.raises(calendars.CalendarError, match=said):
            calendars._download(ADDRESS)


def test_webcal_is_https_and_other_schemes_are_refused():
    assert calendars.check_url(" webcal://c.example/a.ics ") == "https://c.example/a.ics"
    for bad in ("file:///etc/passwd", "ftp://c.example/a.ics", "https://", "", None, 5):
        with pytest.raises(calendars.CalendarError, match="http"):
            calendars.check_url(bad)


def test_removing_a_calendar_deletes_its_list_entry_and_its_file():
    cal_id = keep()
    assert calendars.remove("cockpit", cal_id) == []
    assert not calendars._body(cal_id).exists() and agenda.days(None, DAYS)[DAYS[0]] == []
    with pytest.raises(calendars.CalendarError):
        calendars.remove("cockpit", "../../x")


def test_a_corrupt_list_is_loud_not_empty():
    calendars._file().parent.mkdir(parents=True)
    calendars._file().write_text("{nope")
    with pytest.raises(calendars.CalendarError, match="does not parse"):
        calendars.listing()


def test_a_read_never_waits_on_the_fetch_and_one_runs_at_a_time(monkeypatch):
    cal_id = keep(attempted=0)  # long overdue
    started, release, calls = threading.Event(), threading.Event(), []

    def slow(which):
        calls.append(which)
        started.set()
        release.wait(5)

    monkeypatch.setattr(calendars, "fetch", slow)
    first = time.monotonic()
    got = agenda.days(None, DAYS)
    agenda.days(None, DAYS)  # a second read while the first fetch is still running
    assert time.monotonic() - first < 2 and started.wait(5)
    # The last file is served at once.
    assert got[date(2026, 10, 8)][0]["title"] == "Dentist, Rue Royale"
    release.set()
    for _ in range(100):
        if cal_id not in calendars._running:
            break
        time.sleep(0.05)
    assert calls == [cal_id]


@pytest.mark.parametrize(("token", "allowed"), [("tok", True), ("surface-secret", False)])
async def test_only_the_cockpit_adds_or_removes_a_calendar(monkeypatch, token, allowed):
    """An agent holding the surface token must not make the box fetch an address."""
    from tests import test_gateway
    monkeypatch.setattr(calendars, "_download", lambda url: ICS.encode())
    asks = [{"type": "calendars.add", "name": "Work", "address": ADDRESS}]
    answer = await ask_over_the_socket(asks[0], token=test_gateway.TOKEN if allowed else token)
    assert answer["name"] == ("calendars.list" if allowed else "refused")
    assert TOKEN_IN_URL not in json.dumps(answer)
    if allowed:
        assert [c["name"] for c in answer["value"]["calendars"]] == ["Work"]
        return
    assert "may not send" in answer["value"]["error"]
    assert not calendars._file().exists()
    cal_id = keep()
    refused = await ask_over_the_socket({"type": "calendars.remove", "id": cal_id}, token=token)
    assert "may not send" in refused["value"]["error"]
    assert [c["id"] for c in calendars.listing()] == [cal_id]


def test_the_clash_check_and_the_drawer_see_a_kept_calendar_with_no_profile():
    """A box with no Thunderbird: the suggestion clash rule and the 14-day drawer still read it."""
    from surface import drawer_calendar, prospects
    keep()
    pending = [{"title": "Other", "date": "2026-10-08", "start": "10:45", "end": "11:30"},
               {"title": "Dentist, Rue Royale", "date": "2026-10-08", "start": "10:30"}]
    assert prospects.apply_calendar(pending, None) == [
        {**pending[0], "clash": "Dentist, Rue Royale 10:30"}]
    drawer = drawer_calendar.read(date(2026, 10, 7))
    assert drawer["profile"] is True
    assert [e["title"] for d in drawer["days"] for e in d["events"]] == [
        "Standup", "Dentist, Rue Royale", "Trip", "Trip"]


def test_a_real_fetch_logs_no_address(caplog):
    # httpx logs every request's full URL at INFO, and the surface logs at INFO to the journal.
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Serve(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(ICS.encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Serve)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    caplog.set_level("DEBUG")
    try:
        address = f"http://127.0.0.1:{server.server_port}/private/{TOKEN_IN_URL}/basic.ics"
        listed = calendars.add("cockpit", "Work", address)
    finally:
        server.shutdown()
    assert listed[0]["fetched"] and listed[0]["error"] is None
    assert caplog.records, "the capture saw no log record at all"
    assert TOKEN_IN_URL not in caplog.text


def _parsed(rule: str, days: list[date]) -> dict[str, list[str]]:
    body = ("BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:ok\nDTSTART:20261001T090000\n"
            "DTEND:20261001T093000\nSUMMARY:Daily\nRRULE:FREQ=DAILY\nEND:VEVENT\n"
            "BEGIN:VEVENT\nUID:r\nDTSTART:20261001T100000\nDTEND:20261001T103000\nSUMMARY:R\n"
            f"RRULE:{rule}\nEND:VEVENT\nEND:VCALENDAR\n")
    return {d.isoformat(): [e["title"] for e in evs]
            for d, evs in calendars.parse(body, days).items()}


def test_a_bad_or_unsupported_rule_skips_its_event_and_keeps_the_others(caplog):
    days = [date(2026, 11, 1), date(2026, 11, 8)]
    for rule in ("FREQ=MONTHLY;INTERVAL=x", "FREQ=MONTHLY;BYDAY=xTU", "FREQ=YEARLY;BYDAY=20MO",
                 "FREQ=MONTHLY;BYMONTHDAY=a"):
        caplog.clear()
        assert _parsed(rule, days) == {"2026-11-01": ["Daily"], "2026-11-08": ["Daily"]}, rule
        assert "skipped RRULE" in caplog.text, rule  # logged, not silent


def test_monthly_bymonthday_takes_a_list_and_negative_days():
    days = [date(2026, 11, n) for n in (1, 2, 15, 29, 30)]
    got = _parsed("FREQ=MONTHLY;BYMONTHDAY=1,15,-1", days)
    assert [d for d, t in got.items() if "R" in t] == ["2026-11-01", "2026-11-15", "2026-11-30"]


def test_a_quoted_tzid_holding_a_colon_still_parses():
    body = ("BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:w\n"
            'DTSTART;TZID="(UTC+01:00) Brussels; Paris":20261024T090000\n'
            'DTEND;TZID="(UTC+01:00) Brussels; Paris":20261024T100000\n'
            "SUMMARY:Windows zone\nEND:VEVENT\nEND:VCALENDAR\n")

    got = calendars.parse(body, [date(2026, 10, 24)])[date(2026, 10, 24)]

    assert [(e["title"], e["start"]) for e in got] == [("Windows zone", "09:00")]


def test_an_address_on_this_box_or_its_network_is_never_fetched(monkeypatch):
    def reached(*args, **kwargs):
        raise AssertionError("an internal address was fetched")

    monkeypatch.setattr(httpx, "stream", reached)
    monkeypatch.setattr(calendars, "_addresses", lambda host: {
        "rebind.example": ["10.0.0.5"], "mixed.example": ["93.184.216.34", "127.0.0.1"],
    }.get(host, [host]))
    for url in ("http://127.0.0.1:8080/a.ics", "http://169.254.169.254/latest/meta-data",
                "http://[::1]/a.ics", "https://rebind.example/a.ics", "https://mixed.example/a"):
        with pytest.raises(calendars.CalendarError, match="public"):
            calendars.add("cockpit", "Work", url)
        with pytest.raises(calendars.CalendarError, match="public"):
            calendars._download(url)
    assert calendars.listing() == []


def test_a_host_that_does_not_resolve_reads_as_offline_not_refused(monkeypatch):
    monkeypatch.setattr(calendars, "_addresses", lambda host: [])
    with pytest.raises(calendars.CalendarError) as caught:
        calendars._download("https://calendar.example/a.ics")
    assert str(caught.value) == "the calendar's host did not resolve: is this box online?"


GOOGLE ="\r\n".join([
    "BEGIN:VCALENDAR", "VERSION:2.0", "X-WR-CALNAME:owner@example.com",
    "BEGIN:VEVENT", "UID:g1", "DTSTART:20261008T100000", "DTEND:20261008T110000",
    "SUMMARY:Review",
    "DESCRIPTION:<p>Agenda &amp; notes</p><br><b>Bring</b> the deck<img src=x>\\n\\n\\n\\n\\nBye",
    "LOCATION:Rue Haute 1\\, Brussels",
    "X-GOOGLE-CONFERENCE:https://meet.google.com/abc-defg-hij",
    "ORGANIZER;CN=Boss Person:mailto:boss@example.com",
    "ATTENDEE;CN=Other;PARTSTAT=ACCEPTED:mailto:other@example.com",
    "ATTENDEE;CN=Me;PARTSTAT=NEEDS-ACTION:mailto:Owner@example.com",
    "END:VEVENT", "END:VCALENDAR"])


def test_an_event_carries_its_details_as_plain_text():
    (event,) = calendars.parse(GOOGLE, [date(2026, 10, 8)])[date(2026, 10, 8)]
    assert event["details"] == {
        "description": "Agenda & notes\n\nBring the deck\n\nBye",
        "location": "Rue Haute 1, Brussels",
        "link": "https://meet.google.com/abc-defg-hij",
        "organizer": "Boss Person", "calendar": "owner@example.com", "response": "needs-action"}
    assert event["place"] == "Rue Haute 1, Brussels"


def test_a_calendar_that_is_not_an_address_has_no_response():
    text = GOOGLE.replace("owner@example.com\r\nBEGIN", "Work\r\nBEGIN")
    (event,) = calendars.parse(text, [date(2026, 10, 8)])[date(2026, 10, 8)]
    assert "response" not in event["details"] and event["details"]["calendar"] == "Work"


def _moved_call(tmp_path, *, fetched_ago: timedelta, error=None, calname="me@work.example"):
    """The work calendar in both places: Thunderbird, closed since before the call moved,
    and the box's own copy, fetched after."""
    from tests.test_agenda import _calendar, _prefs, _us

    tz, at = "Europe/Brussels", lambda h: (_us(f"2026-10-07T{h}:00"), _us(f"2026-10-07T{h}:30"))  # noqa: E731
    _calendar(tmp_path, [
        ("sync", "Weekly sync", None, _us("2026-09-29T15:00"), _us("2026-09-29T16:00"), tz, None),
        ("sync", "Weekly sync", None, *at("15"), tz, _us("2026-10-06T15:00")),
        ("deleted", "Deleted since", None, *at("11"), tz, None),
    ], [("sync", "RRULE:FREQ=WEEKLY;BYDAY=TU")], cal="work")
    _calendar(tmp_path, [("own", "Own plan", None, *at("12"), tz, None),
                         ("one", "Invited to one", None, *at("13"), tz, None)], [],
              db="local.sqlite", cal="home")
    _prefs(tmp_path, {"work": {"name": "me@work.example", "type": "caldav", "cache.enabled": True},
                      "home": {"name": "Home", "type": "storage"}})
    cal_id = keep("\r\n".join([
        "BEGIN:VCALENDAR", f"X-WR-CALNAME:{calname}",
        "BEGIN:VEVENT", "UID:sync", "DTSTART:20260929T150000", "DTEND:20260929T160000",
        "SUMMARY:Weekly sync", "RRULE:FREQ=WEEKLY;BYDAY=TU", "END:VEVENT",
        "BEGIN:VEVENT", "UID:sync", "RECURRENCE-ID:20261006T150000", "DTSTART:20261008T140000",
        "DTEND:20261008T150000", "SUMMARY:Weekly sync", "END:VEVENT",
        # One occurrence of a series says nothing about the rest of it.
        "BEGIN:VEVENT", "UID:one", "RECURRENCE-ID:20260901T130000", "DTSTART:20260901T130000",
        "DTEND:20260901T133000", "SUMMARY:Invited to one", "END:VEVENT",
        "END:VCALENDAR", ""]))
    when = (datetime.now(UTC) - fetched_ago).isoformat(timespec="seconds")
    calendars._edit(lambda found: [c.update(fetched=when, error=error)
                                   for c in found if c["id"] == cal_id])
    days = [date(2026, 10, 7), date(2026, 10, 8)]
    return [[e["title"] for e in evs] for evs in agenda.days(tmp_path, days).values()]


def test_a_call_moved_while_thunderbird_was_closed_shows_at_its_new_time_only(tmp_path):
    """Thunderbird's copy stops the moment it is closed; the old time was announced (2026-12-17)."""
    assert _moved_call(tmp_path, fetched_ago=timedelta(minutes=10)) == [
        ["Own plan", "Invited to one"], ["Weekly sync"]]


def test_a_calendar_thunderbird_names_otherwise_still_takes_the_moved_call(tmp_path):
    assert _moved_call(tmp_path, fetched_ago=timedelta(minutes=10), calname="Work") == [
        ["Deleted since", "Own plan", "Invited to one"], ["Weekly sync"]]


@pytest.mark.parametrize(("ago", "error"), [(timedelta(hours=5), None),
                                            (timedelta(minutes=10), "HTTP 500")])
def test_thunderbird_is_not_overruled_by_a_copy_that_is_itself_behind(tmp_path, ago, error):
    assert _moved_call(tmp_path, fetched_ago=ago, error=error) == [
        ["Deleted since", "Own plan", "Invited to one", "Weekly sync"], ["Weekly sync"]]
