"""reminders.py: a calendar reminder before each timed event, through do not disturb."""

import asyncio
import sqlite3
from datetime import date, datetime

import pytest

from pronis_surface import agenda, calendars, reminders, travel


@pytest.fixture(autouse=True)
def _no_trips(monkeypatch):
    """Trip times follow the shell's HAI_TRAVEL; a box that turned them on must not route these events."""
    monkeypatch.delenv(travel.ENV, raising=False)


DAY = date(2026, 10, 28)
EVENTS = [
    {"title": "Dentist", "all_day": False, "start": "14:00", "end": "14:30",
     "place": "Rue Haute 1"},
    {"title": "Standup", "all_day": False, "start": "14:00", "end": "14:15", "online": True,
     "link": "https://meet.google.com/x"},
    {"title": "Focus", "all_day": False, "start": "14:00", "end": "15:00"},
    {"title": "Birthday", "all_day": True, "start": None, "end": None},
]


def at(hhmm: str) -> datetime:
    return datetime.combine(DAY, datetime.strptime(hhmm, "%H:%M").time())


def titles(found):
    return [event["title"] for _, event, _ in found]


def test_a_place_is_told_an_hour_before_and_the_rest_ten_minutes(monkeypatch):
    monkeypatch.delenv(reminders.PLACE_ENV, raising=False)
    monkeypatch.delenv(reminders.ONLINE_ENV, raising=False)
    assert len(EVENTS) == 4
    assert titles(reminders.due(EVENTS, DAY, at("12:59"), set())) == []
    assert titles(reminders.due(EVENTS, DAY, at("13:00"), set())) == ["Dentist"]
    assert titles(reminders.due(EVENTS, DAY, at("13:50"), set())) == ["Dentist", "Standup", "Focus"]
    assert titles(reminders.due(EVENTS, DAY, at("14:00"), set())) == []  # started: too late


def test_reminders_can_be_turned_off(monkeypatch):
    monkeypatch.setenv(reminders.ENV, "off")
    assert reminders.due(EVENTS, DAY, at("13:50"), set()) == []
    monkeypatch.setenv(reminders.ENV, "on")
    assert len(reminders.due(EVENTS, DAY, at("13:50"), set())) == 3


def test_an_announced_event_is_not_told_again_and_the_leads_are_settings(monkeypatch):
    first = reminders.due(EVENTS, DAY, at("13:50"), set())
    done = {key for key, _, _ in first}
    assert reminders.due(EVENTS, DAY, at("13:55"), done) == []
    monkeypatch.setenv(reminders.PLACE_ENV, "90")
    monkeypatch.setenv(reminders.ONLINE_ENV, "not a number")  # falls back to 10
    assert titles(reminders.due(EVENTS, DAY, at("12:30"), set())) == ["Dentist"]
    assert titles(reminders.due(EVENTS, DAY, at("13:49"), set())) == ["Dentist"]


def test_where_tells_a_room_from_a_meeting_link():
    assert agenda.where({"LOCATION": "Rue Haute 1, Brussels"}) == {"place": "Rue Haute 1, Brussels"}
    # Google adds a Meet link to an invite held in a room: the room wins.
    meet = "https://meet.google.com/x"
    assert agenda.where({"LOCATION": "Room 2", "X-GOOGLE-CONFERENCE": meet}) == {"place": "Room 2"}
    assert agenda.where({"LOCATION": "https://zoom.us/j/1"}) == {
        "online": True, "link": "https://zoom.us/j/1"}
    assert agenda.where({"LOCATION": "Microsoft Teams Meeting"}) == {"online": True}
    assert agenda.where({"X-GOOGLE-CONFERENCE": meet}) == {"online": True, "link": meet}
    # The link is the whole URL, without the sentence's full stop; a description's
    # other links are not the meeting.
    join = "Agenda https://docs.example/a. Join: https://teams.microsoft.com/l/meetup/19%3a?x=1."
    assert agenda.where({"DESCRIPTION": join}) == {
        "online": True, "link": "https://teams.microsoft.com/l/meetup/19%3a?x=1"}
    assert agenda.where({"LOCATION": "Microsoft Teams Meeting", "DESCRIPTION": join})["link"] \
        == "https://teams.microsoft.com/l/meetup/19%3a?x=1"
    assert agenda.where({"DESCRIPTION": "bring snacks https://docs.example/a"}) == {}


def test_thunderbird_events_carry_their_place(tmp_path):
    (tmp_path / "calendar-data").mkdir()
    con = sqlite3.connect(tmp_path / "calendar-data" / "cache.sqlite")
    con.execute("CREATE TABLE cal_events (cal_id TEXT, id TEXT, title TEXT, ical_status TEXT,"
                " event_start INTEGER, event_end INTEGER, event_start_tz TEXT,"
                " recurrence_id INTEGER)")
    con.execute("CREATE TABLE cal_recurrence (item_id TEXT, cal_id TEXT, icalString TEXT)")
    con.execute("CREATE TABLE cal_properties (item_id TEXT, key TEXT, value BLOB,"
                " recurrence_id INTEGER, recurrence_id_tz TEXT, cal_id TEXT)")
    us = int(at("14:00").astimezone().timestamp() * 1_000_000)
    con.executemany("INSERT INTO cal_events VALUES"
                    " ('c', ?, ?, NULL, ?, ?, 'Europe/Brussels', NULL)",
                    [("a", "Dentist", us, us), ("b", "Standup", us, us), ("n", "Focus", us, us)])
    con.executemany("INSERT INTO cal_properties VALUES (?, ?, ?, NULL, NULL, 'c')",
                    [("a", "LOCATION", b"Rue Haute 1"),
                     ("b", "X-GOOGLE-CONFERENCE", "https://meet.google.com/x")])
    con.commit()
    con.close()
    got = {e["title"]: e for e in agenda.events(tmp_path, DAY)}
    assert got["Dentist"]["place"] == "Rue Haute 1"
    assert got["Standup"]["online"] is True
    assert got["Standup"]["link"] == "https://meet.google.com/x"
    assert "place" not in got["Focus"] and "online" not in got["Focus"]


def test_an_ics_event_carries_its_place():
    text = ("BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:1\nSUMMARY:Dentist\nDTSTART:20261028T140000\n"
            "DTEND:20261028T143000\nLOCATION:Rue Haute 1\\, Brussels\nEND:VEVENT\nEND:VCALENDAR\n")
    assert calendars.parse(text, [DAY])[DAY][0]["place"] == "Rue Haute 1, Brussels"


class FakeGateway:
    """The two calls `once` makes, recorded; `bus` is the translator's real shape."""

    def __init__(self):
        from pronis_surface.translate import Translator
        self.translator = Translator()
        self.emitted = []

    async def emit(self, events):
        self.emitted += events
        return events


def test_once_lifts_do_not_disturb_and_survives_a_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(reminders.morning, "find_profile", lambda _root: None)
    monkeypatch.setattr(reminders.agenda, "days", lambda _p, wanted: {d: EVENTS for d in wanted})
    gw = FakeGateway()
    assert asyncio.run(reminders.once(gw, at("13:50"))) == 3
    notes = [ev for ev in gw.emitted if ev.get("name") == "notification"]
    assert len(notes) == 3
    assert all(ev.get("favorite") is True for ev in notes)
    assert notes[0]["value"]["summary"] == "Leave for Dentist"
    assert "Rue Haute 1" in notes[0]["value"]["body"]
    # A click opens the place on a map, or the meeting's link; an event with
    # neither opens nothing of its own.
    assert notes[0]["value"]["url"] == "https://www.openstreetmap.org/search?query=Rue+Haute+1"
    assert notes[1]["value"]["url"] == "https://meet.google.com/x"
    assert "url" not in notes[2]["value"]
    # A new gateway (a restart) in the same window tells nothing again.
    again = FakeGateway()
    assert asyncio.run(reminders.once(again, at("13:52"))) == 0
    assert again.emitted == []


def test_only_a_web_link_reaches_the_page():
    from pronis_surface.translate import Translator

    def url(link):
        data = {"app_name": "Calendar", "summary": "s", "body": "b", "url": link}
        return Translator().bus({"type": "notification", "data": data})[0]["value"].get("url")

    assert url("https://meet.google.com/x") == "https://meet.google.com/x"
    assert url("file:///etc/passwd") is None
    assert url("javascript:alert(1)") is None


def test_a_reminder_reads_as_seen_once_its_event_is_over(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(reminders.morning, "find_profile", lambda _root: None)
    monkeypatch.setattr(reminders.agenda, "days", lambda _p, wanted: {d: EVENTS for d in wanted})
    gw = FakeGateway()
    asyncio.run(reminders.once(gw, at("13:50")))
    keys = {ev["value"]["summary"]: ev["timestamp"]
            for ev in gw.emitted if ev.get("name") == "notification"}
    assert len(keys) == 3

    def seen(at_):
        later = FakeGateway()  # a restart between: the state file carries the keys
        asyncio.run(reminders.once(later, at(at_)))
        return [ev["value"]["key"] for ev in later.emitted if ev.get("name") == "notification.seen"]

    assert seen("14:14") == []
    assert seen("14:15") == [keys["Standup — online"]]
    assert seen("14:29") == []  # told once
    assert seen("14:30") == [keys["Leave for Dentist"]]
    assert seen("15:00") == [keys["Focus"]]
    assert seen("16:00") == []
