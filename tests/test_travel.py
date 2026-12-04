"""travel.py and reminders.trips: the lead for an in-person event is the trip time plus a margin."""

import asyncio
import time
from datetime import date, datetime

import pytest

from pronis_surface import reminders, travel

DAY = date(2026, 11, 23)
HOME = ("50.8466", "4.3528")
OFFICE = {"lat": "50.8225", "lon": "4.3955"}  # Nominatim's answer, trimmed to what is read
# Transitous's /plan answer for a 10:00 (09:00 UTC) arrival, trimmed to what is read
# (shape probed 2026-11-20). The 31-minute ride leaves earliest; the latest departure that
# still arrives on time is 09:29 local; the last one arrives late and does not count.
TRANSIT = {"itineraries": [
    {"startTime": "2026-11-23T08:05:00Z", "endTime": "2026-11-23T08:36:00Z", "duration": 1860},
    {"startTime": "2026-11-23T08:29:00Z", "endTime": "2026-11-23T08:58:00Z", "duration": 1740},
    {"startTime": "2026-11-23T08:45:00Z", "endTime": "2026-11-23T09:05:00Z", "duration": 1200},
], "direct": [{"startTime": "2026-11-23T07:52:00Z", "endTime": "2026-11-23T09:00:00Z",
               "duration": 4080}]}
EVENTS = [
    {"title": "Client", "all_day": False, "start": "10:00", "end": "11:00",
     "place": "Avenue Franklin Roosevelt 50, Brussels"},
    {"title": "Standup", "all_day": False, "start": "10:00", "end": "10:15", "online": True},
]


def at(hhmm: str) -> datetime:
    return datetime.combine(DAY, datetime.strptime(hhmm, "%H:%M").time())


@pytest.fixture
def asked(tmp_path, monkeypatch):
    """Every request the code makes, answered like the real services."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("TZ", "Europe/Brussels")  # the answers' UTC times read as 10:00 here
    time.tzset()
    monkeypatch.setenv(travel.HOME_ENV[0], HOME[0])
    monkeypatch.setenv(travel.HOME_ENV[1], HOME[1])
    monkeypatch.delenv(travel.MODE_ENV, raising=False)
    for env in (reminders.ENV, reminders.PLACE_ENV, reminders.ONLINE_ENV, reminders.BUFFER_ENV):
        monkeypatch.delenv(env, raising=False)
    calls = []

    def fake(url, query):
        calls.append((url, query))
        return [OFFICE] if url == travel.GEOCODE else TRANSIT

    monkeypatch.setattr(travel, "_get", fake)
    yield calls
    monkeypatch.undo()
    time.tzset()


def test_travel_off_asks_nothing_and_keeps_the_hour(asked, monkeypatch):
    monkeypatch.delenv(travel.ENV, raising=False)
    events = reminders.trips(EVENTS, DAY, at("08:00"))
    assert asked == []
    assert all("travel" not in e for e in events)
    assert [e["title"] for _, e, _ in reminders.due(events, DAY, at("09:00"), set())] == ["Client"]


def test_the_lead_is_the_trip_plus_twenty_minutes(asked, monkeypatch):
    monkeypatch.setenv(travel.ENV, "on")
    events = reminders.trips(EVENTS, DAY, at("08:00"))
    client = next(e for e in events if e["title"] == "Client")
    assert client["travel"] == 31 and client["mode"] == "transit"  # leave by 09:29
    assert [u for u, _ in asked] == [travel.GEOCODE, travel.PLAN]
    plan = asked[1][1]
    assert plan["fromPlace"] == "50.847,4.353" and plan["toPlace"] == "50.822,4.396"  # ~100 m
    assert plan["arriveBy"] == "true" and "directModes" not in plan

    def told(hhmm):
        return [e["title"] for _, e, _ in reminders.due(events, DAY, at(hhmm), set())]

    assert told("09:08") == []
    assert told("09:09") == ["Client"]  # 51 minutes before: 31 travel + 20
    summary, body = reminders.notice(client, 41)
    assert summary == "Leave for Client" and body.startswith("31 min by transit; starts in 41 min")
    assert reminders.link(client).startswith("https://api.transitous.org/?fromPlace=50.847%2C4.353")
    # The answers are kept: the next pass asks nothing.
    reminders.trips(EVENTS, DAY, at("08:01"))
    assert len(asked) == 2


def test_the_margin_and_mode_are_settings(asked, monkeypatch):
    monkeypatch.setenv(travel.ENV, "on")
    monkeypatch.setenv(travel.MODE_ENV, "bike")
    monkeypatch.setenv(reminders.BUFFER_ENV, "5")
    events = reminders.trips(EVENTS, DAY, at("08:00"))
    assert asked[1][1]["directModes"] == "BIKE" and asked[1][1]["transitModes"] == ""
    client = next(e for e in events if e["title"] == "Client")
    assert reminders.link(client).startswith(
        "https://www.openstreetmap.org/directions?engine=fossgis_osrm_bike")
    assert [e["title"] for _, e, _ in reminders.due(events, DAY, at("09:24"), set())] == ["Client"]
    assert reminders.due(events, DAY, at("09:23"), set()) == []


def test_a_place_not_found_or_far_away_falls_back_to_the_hour(asked, monkeypatch):
    monkeypatch.setenv(travel.ENV, "on")
    monkeypatch.setattr(travel, "_get", lambda url, q: asked.append(url) or
                        ([{"lat": "48.85", "lon": "2.35"}] if url == travel.GEOCODE else TRANSIT))
    events = reminders.trips(EVENTS, DAY, at("08:00"))  # Paris: 260 km from home
    assert asked == [travel.GEOCODE]
    assert all("travel" not in e for e in events)
    assert [e["title"] for _, e, _ in reminders.due(events, DAY, at("09:00"), set())] == ["Client"]
    reminders.trips(EVENTS, DAY, at("08:05"))
    assert asked == [travel.GEOCODE]  # kept as not found for a day


def test_a_venue_without_its_address_on_the_map_is_found_by_the_address(asked, monkeypatch):
    # Real answers probed 2026-11-21: the full text matched nothing, the address alone a house.
    monkeypatch.setattr(travel.time, "sleep", lambda s: None)
    answers = {"Rue de la Madeleine 51, 1000 Bruxelles, Belgium":
               [{"lat": "50.8449817", "lon": "4.3552039", "place_rank": 30}],
               "1000 Bruxelles, Belgium": [{"lat": "50.8467", "lon": "4.3525", "place_rank": 16}]}
    monkeypatch.setattr(travel, "_get", lambda url, q: asked.append(q["q"]) or answers.get(q["q"], []))
    place = "Example Hub, Rue de la Madeleine 51, 1000 Bruxelles, Belgium"
    assert travel.find(place, (50.8466, 4.3528), {"places": {}}) == (50.8449817, 4.3552039)
    assert asked == [place, "Rue de la Madeleine 51, 1000 Bruxelles, Belgium"]
    asked.clear()  # a shortened query answered only by a city centre is not used
    assert travel.find("Nowhere Hall, 1000 Bruxelles, Belgium", (50.8466, 4.3528), {"places": {}}) is None
    assert asked == ["Nowhere Hall, 1000 Bruxelles, Belgium", "1000 Bruxelles, Belgium"]


def test_a_network_failure_falls_back_and_retries_later(asked, monkeypatch):
    monkeypatch.setenv(travel.ENV, "on")

    def down(url, query):
        raise OSError("unreachable")

    monkeypatch.setattr(travel, "_get", down)
    events = reminders.trips(EVENTS, DAY, at("08:00"))
    assert all("travel" not in e for e in events)
    assert travel.load()["places"][EVENTS[0]["place"]]["retry"] > 0


def test_the_trip_starts_at_the_previous_in_person_event(asked, monkeypatch):
    monkeypatch.setenv(travel.ENV, "on")
    later = {"title": "Lunch", "all_day": False, "start": "12:00", "end": "13:00",
             "place": "50.8500,4.3600"}
    events = reminders.trips([*EVENTS, later], DAY, at("10:30"))
    lunch = next(e for e in events if e["title"] == "Lunch")
    assert lunch["origin"] == (50.8225, 4.3955)  # from the client, which ends at 11:00
    assert asked[-1][1]["fromPlace"] == "50.822,4.396"


def test_far_is_measured_in_kilometres():
    assert round(travel.km((50.8466, 4.3528), (48.8566, 2.3522))) == 264


def test_once_announces_with_the_trip(asked, monkeypatch):
    monkeypatch.setenv(travel.ENV, "on")
    monkeypatch.setattr(reminders.morning, "find_profile", lambda _root: None)
    monkeypatch.setattr(reminders.agenda, "days", lambda _p, wanted: {d: EVENTS for d in wanted})

    class Gateway:
        def __init__(self):
            from pronis_surface.translate import Translator
            self.translator, self.emitted = Translator(), []

        async def emit(self, events):
            self.emitted += events

    gw = Gateway()
    assert asyncio.run(reminders.once(gw, at("09:19"))) == 1
    note = next(ev for ev in gw.emitted if ev.get("name") == "notification")
    assert note["value"]["body"].startswith("31 min by transit")
    assert note["value"]["url"].startswith("https://api.transitous.org/")
