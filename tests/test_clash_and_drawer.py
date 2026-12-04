"""The clash rule against the calendar and the drawer's Calendar tab (prospects.apply_calendar,
drawer_calendar.read, agenda.days): core's, whether or not the prospects addon is enabled."""

from __future__ import annotations

from datetime import date

import pytest

from pronis_surface import agenda, drawer_calendar, morning, prospects, suggestions
from tests.test_agenda import _calendar, _us
from tests.test_gateway import ask_over_the_socket

TODAY = date(2026, 10, 14)
TZ = "Europe/Brussels"


def suggestion(title, day="2026-10-20", start="19:00", end="21:00", **more):
    return {"title": title, "date": day, "start": start, "end": end, "score": 7, **more}

@pytest.fixture
def profile(tmp_path):
    """A Thunderbird profile whose calendar holds one evening event and one all-day one."""
    where = tmp_path / "profile"
    _calendar(where, [
        ("a", "BruSec Meetup", "CONFIRMED", _us("2026-10-20T19:00"), _us("2026-10-20T21:00"), TZ,
         None),
        ("b", "Dinner", "CONFIRMED", _us("2026-10-21T20:00"), _us("2026-10-21T22:00"), TZ, None),
        ("c", "Holiday", "CONFIRMED", _us("2026-10-22T00:00", True), _us("2026-10-23T00:00", True),
         "floating", None),
    ], [])
    return where

def test_a_suggestion_the_calendar_already_holds_is_hidden(profile):
    pending = [suggestion("brusec meetup!"), suggestion("Other talk", day="2026-10-24")]
    assert [e["title"] for e in prospects.apply_calendar(pending, profile)] == ["Other talk"]

def test_a_suggestion_overlapping_an_event_says_what_it_clashes_with(profile):
    got = prospects.apply_calendar([suggestion("Late gig", day="2026-10-21", start="21:30",
                                               end="23:00")], profile)
    assert got[0]["clash"] == "Dinner 20:00"
    # No end: it is taken to last an hour.
    got = prospects.apply_calendar([suggestion("Short", day="2026-10-21", start="19:30", end="")],
                                   profile)
    assert got[0]["clash"] == "Dinner 20:00"

def test_touching_or_distant_times_and_all_day_events_do_not_clash(profile):
    pending = [suggestion("Before", day="2026-10-21", start="18:00", end="20:00"),
               suggestion("After", day="2026-10-21", start="22:00", end="23:00"),
               suggestion("Holiday gig", day="2026-10-22"),
               suggestion("Untimed", day="2026-10-21", start="", end="")]
    got = prospects.apply_calendar(pending, profile)
    assert [e["title"] for e in got] == ["Before", "After", "Holiday gig", "Untimed"]
    assert not any("clash" in e for e in got)

def test_without_a_calendar_profile_nothing_changes_and_nothing_fails(tmp_path):
    pending = [suggestion("BruSec Meetup")]
    assert prospects.apply_calendar(pending, None) == pending
    assert prospects.apply_calendar(pending, tmp_path / "no-profile") == pending

def test_days_reads_every_day_from_one_copy(profile, monkeypatch):
    copies = []
    real = agenda._copy
    monkeypatch.setattr(agenda, "_copy", lambda *a: copies.append(a) or real(*a))
    got = agenda.days(profile, [date(2026, 10, 20), date(2026, 10, 21), date(2026, 10, 25)])
    assert [e["title"] for e in got[date(2026, 10, 20)]] == ["BruSec Meetup"]
    assert [e["title"] for e in got[date(2026, 10, 21)]] == ["Dinner"]
    assert got[date(2026, 10, 25)] == [] and len(copies) == 1


@pytest.fixture
def provider():
    """A stand-in for the addon: one accepted and one pending suggestion registered."""
    accepted = {"BruSec Meetup": ("2026-10-20", "19:00", "21:00", "https://same"),
                "Late gig": ("2026-10-21", "21:00", "23:00", "javascript:x")}

    def events_on(day):
        return [{"title": t, "all_day": False, "start": s, "end": e, "suggested": True, "url": u}
                for t, (d, s, e, u) in accepted.items() if d == day.isoformat()]

    suggestions.clear()
    suggestions.register(events_on=events_on)
    yield
    suggestions.clear()


def test_the_calendar_read_joins_events_registered_suggestions_and_unreadable_names(
        profile, monkeypatch, provider):
    monkeypatch.setenv(morning.PROFILE_ENV, str(profile))
    (profile / "prefs.js").write_text(
        'user_pref("calendar.registry.u1.name", "Work (live)");\n'
        'user_pref("calendar.registry.u1.type", "caldav");\n'
        'user_pref("calendar.registry.u1.cache.enabled", false);\n')
    got = drawer_calendar.read(date(2026, 10, 19))
    assert len(got["days"]) == drawer_calendar.CALENDAR_DAYS
    by = {d["date"]: d["events"] for d in got["days"]}
    assert [(e["title"], e["suggested"]) for e in by["2026-10-20"]] == [("BruSec Meetup", False)]
    assert [(e["title"], e["suggested"], e.get("clash")) for e in by["2026-10-21"]] == [
        ("Dinner", False, None), ("Late gig", True, "Dinner 20:00")]
    assert by["2026-10-21"][1]["url"] == ""
    assert got["unreadable"] == ["Work (live)"] and got["profile"] is True


def test_with_no_provider_the_drawer_shows_the_calendar_alone(profile, monkeypatch):
    suggestions.clear()
    monkeypatch.setenv(morning.PROFILE_ENV, str(profile))
    got = drawer_calendar.read(date(2026, 10, 19))
    shown = [e for d in got["days"] for e in d["events"]]
    assert {"BruSec Meetup", "Dinner"} <= {e["title"] for e in shown}
    assert not any(e["suggested"] for e in shown)
    assert suggestions.section(None) == {"pending": [], "accepted": []}
    assert suggestions.events_on(date(2026, 10, 20)) == []


async def test_the_calendar_read_answers_the_asker_with_its_own_name():
    answer = await ask_over_the_socket({"type": "prospects.calendar"})
    assert answer["name"] == "prospects.calendar" and "days" in answer["value"], answer
