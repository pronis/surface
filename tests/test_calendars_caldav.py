"""calendars.py's CalDAV kind, and agenda.days showing one event once across sources."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from pronis_surface import agenda, calendar_mirror, calendars
from tests.support.fake_caldav import FakeCalDAV

ACCOUNT = "owner@example.com"
PASSWORD = "hunter2-SECRET"
SERVER = "https://caldav.example"
DAY = date.today() + timedelta(days=3)
DAYS = [DAY - timedelta(days=1), DAY, DAY + timedelta(days=1)]


def ics(title: str, uid: str, tz: bool = True) -> str:
    when = f";TZID=Europe/Brussels:{DAY:%Y%m%d}T120000" if tz else f":{DAY:%Y%m%d}T120000"
    end = when.replace("T120000", "T130000")
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "BEGIN:VEVENT", f"UID:{uid}",
                        f"DTSTART{when}", f"DTEND{end}", f"SUMMARY:{title}",
                        "END:VEVENT", "END:VCALENDAR"])


def local_start() -> str:
    moment = datetime(DAY.year, DAY.month, DAY.day, 12, tzinfo=ZoneInfo("Europe/Brussels"))
    return moment.astimezone().strftime("%H:%M")


@pytest.fixture(autouse=True)
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "oj"))
    (tmp_path / "oj/connectors").mkdir(parents=True)
    (tmp_path / "oj/connectors/imap.json").write_text(
        json.dumps({"email": ACCOUNT, "password": PASSWORD}))
    monkeypatch.setattr(calendars, "_addresses", lambda host: ["93.184.216.34"])


def server() -> FakeCalDAV:
    fake = FakeCalDAV("/work/", "Work")
    fake.collections["/mirror/"] = "Mirrored"
    fake.resources["/work/a.ics"] = ('"1"', ics("Real meeting", "a"))
    fake.resources[f"/mirror/{calendar_mirror.PREFIX}abc.ics"] = ('"2"', ics("Copy", "m"))
    fake.resources[f"/work/{calendar_mirror.PREFIX}def.ics"] = ('"3"', ics("Copy two", "n"))
    return fake


def titles(day: date = DAY) -> list[str]:
    return [e["title"] for e in agenda.days(None, DAYS)[day]]


def test_a_caldav_account_shows_and_the_mirror_copies_do_not():
    fake = server()
    listed = calendars.add_caldav("cockpit", "GMX", SERVER, ACCOUNT, transport=fake.transport)
    assert listed[0]["error"] is None and listed[0]["kind"] == "caldav"
    assert fake.calls("REPORT") == ["/work/", "/mirror/"]  # the population: both collections read
    got = agenda.days(None, DAYS)[DAY]
    assert got, "the fake server's real event must come through"
    assert [e["title"] for e in got] == ["Real meeting"]
    assert got[0]["start"] == local_start()


def test_no_password_is_stored_or_listed():
    calendars.add_caldav("cockpit", "GMX", SERVER, ACCOUNT, transport=server().transport)
    cal_id = calendars.listing()[0]["id"]
    assert calendars._body(cal_id).read_text().startswith("BEGIN:VCALENDAR")
    for text in (calendars._file().read_text(), calendars._body(cal_id).read_text(),
                 json.dumps(calendars.listing())):
        assert PASSWORD not in text
    assert set(calendars.listing()[0]) == {"id", "name", "host", "kind", "fetched", "error",
                                           "account", "collections"}
    assert calendars.listing()[0]["host"] == "caldav.example"
    assert "url" not in json.loads(calendars._file().read_text())[0]


def test_a_401_is_an_error_with_no_address_in_it():
    refuse = httpx.MockTransport(lambda request: httpx.Response(401))
    listed = calendars.add_caldav("cockpit", "GMX", SERVER, ACCOUNT, transport=refuse)
    assert listed[0]["error"] and "401" in listed[0]["error"] and listed[0]["fetched"] is None
    assert ACCOUNT not in listed[0]["error"] and PASSWORD not in json.dumps(listed)


def test_no_login_for_the_account_is_a_safe_error():
    listed = calendars.add_caldav("cockpit", "GMX", SERVER, "other@example.com",
                                  transport=server().transport)
    assert listed[0]["error"] and "other@example.com" not in listed[0]["error"]
    assert PASSWORD not in json.dumps(listed)


def test_only_the_cockpit_adds_and_only_https():
    with pytest.raises(PermissionError):
        calendars.add_caldav("omp", "GMX", SERVER, ACCOUNT, transport=server().transport)
    with pytest.raises(calendars.CalendarError):
        calendars.add_caldav("cockpit", "GMX", "http://caldav.example", ACCOUNT)
    assert calendars.listing() == []


def test_remove_works_for_a_caldav_entry():
    calendars.add_caldav("cockpit", "GMX", SERVER, ACCOUNT, transport=server().transport)
    cal_id = calendars.listing()[0]["id"]
    assert calendars.remove("cockpit", cal_id) == [] and not calendars._body(cal_id).exists()


def keep_ical(title: str, tz: bool = False) -> None:
    calendars._edit(lambda found: found.append(
        {"id": "abcd0123", "name": "Ical", "url": "https://x.example/a.ics",
         "attempted": 9e9, "fetched": None, "error": None}))
    calendars._body("abcd0123").parent.mkdir(parents=True, exist_ok=True)
    calendars._body("abcd0123").write_text(ics(title, "i", tz), encoding="utf-8")


def test_the_same_event_from_two_calendars_shows_once():
    keep_ical("Real meeting", tz=True)
    calendars.add_caldav("cockpit", "GMX", SERVER, ACCOUNT, transport=server().transport)
    assert titles() == ["Real meeting"]


def test_a_pending_mark_and_case_do_not_make_a_second_event():
    keep_ical("(?)  call  ")
    fake = FakeCalDAV("/work/", "Work")
    fake.resources["/work/a.ics"] = ('"1"', ics("Call", "a", tz=False))
    calendars.add_caldav("cockpit", "GMX", SERVER, ACCOUNT, transport=fake.transport)
    assert len(titles()) == 1


def test_the_same_title_at_two_times_shows_twice():
    keep_ical("Call")
    fake = FakeCalDAV("/work/", "Work")
    fake.resources["/work/a.ics"] = ('"1"', ics("Call", "a", tz=False).replace("120000", "150000")
                                     .replace("130000", "160000"))
    calendars.add_caldav("cockpit", "GMX", SERVER, ACCOUNT, transport=fake.transport)
    got = agenda.days(None, DAYS)[DAY]
    assert [e["title"] for e in got] == ["Call", "Call"] and got[0]["start"] != got[1]["start"]


def test_the_copy_with_more_detail_stays():
    rows = [{"title": "Call", "all_day": False, "start": "12:00"},
            {"title": "(?) call", "all_day": False, "start": "12:00", "place": "Room 1",
             "details": {"location": "Room 1"}}]
    assert agenda._once(rows) == [rows[1]]


GMX = "someone@gmx.net"


def login_as(address: str, tmp_path) -> None:
    (tmp_path / "oj/connectors/imap.json").write_text(
        json.dumps({"email": address, "password": PASSWORD}))


@pytest.mark.parametrize("address, want", [
    ("someone@gmx.net", "https://caldav.gmx.com"), ("a@GMX.de", "https://caldav.gmx.com"),
    ("a@web.de", "https://caldav.web.de"), ("a@me.com", "https://caldav.icloud.com"),
    ("a@fastmail.fm", "https://caldav.fastmail.com"),
    ("a@example.com", None), ("gmx.net", None), ("a@evil.gmx.net", None), (None, None)])
def test_the_provider_table_names_a_server_by_domain(address, want):
    assert calendars.caldav_server(address) == want


def test_an_account_alone_resolves_its_server(tmp_path):
    login_as(GMX, tmp_path)
    fake = server()
    listed = calendars.add_caldav("cockpit", GMX, None, GMX, transport=fake.transport)
    assert listed[0]["host"] == "caldav.gmx.com" and listed[0]["error"] is None
    assert fake.calls("REPORT"), "the population: the fake was read"


def test_an_unknown_provider_with_no_server_is_refused():
    with pytest.raises(calendars.CalendarError, match="no CalDAV server is known"):
        calendars.add_caldav("cockpit", "Work", None, ACCOUNT)
    assert calendars.listing() == []


def test_a_second_calendar_for_the_same_account_is_refused(tmp_path):
    login_as(GMX, tmp_path)
    calendars.add_caldav("cockpit", GMX, None, GMX, transport=server().transport)
    with pytest.raises(calendars.CalendarError, match="already added"):
        calendars.add_caldav("cockpit", "Again", None, GMX.upper(), transport=server().transport)
    assert len(calendars.listing()) == 1


async def test_the_socket_adds_a_mailbox_calendar_by_account_alone(monkeypatch):
    from tests import test_gateway
    from tests.test_calendars import ask_over_the_socket
    monkeypatch.setattr(calendars, "_download_caldav",
                        lambda server, account, transport=None: (b"", []))
    ask = {"type": "calendars.add", "name": GMX, "account": GMX}
    answer = await ask_over_the_socket(ask, token=test_gateway.TOKEN)
    assert answer["name"] == "calendars.list"
    [row] = answer["value"]["calendars"]
    assert (row["kind"], row["account"], row["host"]) == ("caldav", GMX, "caldav.gmx.com")
    again = await ask_over_the_socket(ask, token=test_gateway.TOKEN)
    assert "already added" in json.dumps(again)


def _ical_and_gmx(monkeypatch) -> tuple[str, str]:
    """An iCal calendar and a CalDAV account added on Home: (ical id, caldav id)."""
    calendars.add_caldav("cockpit", "GMX", SERVER, ACCOUNT, transport=server().transport)
    monkeypatch.setattr(calendars, "_download", lambda url: ics("Talk", "t").encode())
    calendars.add("cockpit", "Luma", "https://luma.example/feed.ics")
    rows = {c["kind"]: c["id"] for c in calendars.listing()}
    return rows["ical"], rows["caldav"]


def test_a_caldav_fetch_records_the_accounts_calendar_names(monkeypatch):
    _ical_and_gmx(monkeypatch)
    [dav] = [c for c in calendars.listing() if c["kind"] == "caldav"]
    assert dav["collections"] == ["Work", "Mirrored"]


def test_copy_into_stores_the_pairing_and_clears_it(monkeypatch):
    ical, _ = _ical_and_gmx(monkeypatch)
    listed = calendars.copy("cockpit", ical, ACCOUNT.upper(), "work")
    [row] = [c for c in listed if c["id"] == ical]
    assert row["copy_into"] == {"account": ACCOUNT, "calendar": "Work"}
    stored = next(c for c in json.loads(calendars._file().read_text()) if c["id"] == ical)
    assert stored["copy_into"] == {"account": ACCOUNT, "server": SERVER, "calendar": "Work"}
    listed = calendars.copy("cockpit", ical, "", "")
    assert next(c for c in listed if c["id"] == ical)["copy_into"] is None


@pytest.mark.parametrize(("who", "account", "calendar", "why"), [
    ("omp", ACCOUNT, "Work", PermissionError),
    ("cockpit", "nobody@example.com", "Work", "not added here"),
    ("cockpit", ACCOUNT, "Nope", "no calendar of this name"),
])
def test_copy_into_refuses(monkeypatch, who, account, calendar, why):
    ical, _ = _ical_and_gmx(monkeypatch)
    if why is PermissionError:
        with pytest.raises(PermissionError):
            calendars.copy(who, ical, account, calendar)
    else:
        with pytest.raises(calendars.CalendarError, match=why):
            calendars.copy(who, ical, account, calendar)
    assert all(c.get("copy_into") is None for c in calendars.listing() if c["kind"] == "ical")


def test_a_caldav_calendar_is_never_copied(monkeypatch):
    _, dav = _ical_and_gmx(monkeypatch)
    with pytest.raises(calendars.CalendarError, match="only an iCal"):
        calendars.copy("cockpit", dav, ACCOUNT, "Work")
