"""agenda.py: today's calendar events off Thunderbird's cache, and dated tasks."""

import json
import sqlite3
from datetime import UTC, date, datetime

from pronis_surface import agenda

TODAY = date(2026, 10, 7)  # a Wednesday


def _us(text: str, floating: bool = False) -> int:
    moment = datetime.fromisoformat(text)
    moment = moment.replace(tzinfo=UTC) if floating else moment.astimezone()
    return int(moment.timestamp() * 1_000_000)


def _calendar(profile, rows, rules, db="cache.sqlite", cal="c"):
    (profile / "calendar-data").mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(profile / "calendar-data" / db)
    con.execute("CREATE TABLE cal_events (cal_id TEXT, id TEXT, title TEXT, ical_status TEXT,"
                " event_start INTEGER, event_end INTEGER, event_start_tz TEXT,"
                " recurrence_id INTEGER)")
    con.execute("CREATE TABLE cal_recurrence (item_id TEXT, cal_id TEXT, icalString TEXT)")
    con.executemany("INSERT INTO cal_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [(cal, *r) for r in rows])
    con.executemany("INSERT INTO cal_recurrence VALUES (?, ?, ?)", [(i, cal, r) for i, r in rules])
    con.commit()
    con.close()


def test_todays_events_include_the_series_that_fall_on_it(tmp_path):
    tz = "Europe/Brussels"
    a, b, c = _us("2026-10-07T12:00"), _us("2026-10-07T13:00"), _us("2026-10-08T10:00")
    _calendar(tmp_path, [
        ("one", "Dentist", "CONFIRMED", _us("2026-10-07T10:30"), _us("2026-10-07T11:00"), tz, None),
        ("two", "Tomorrow", "CONFIRMED", _us("2026-10-08T09:00"), c, tz, None),
        ("gone", "Cancelled", "CANCELLED", a, b, tz, None),
        ("wk", "Standup", None, _us("2026-01-07T09:00"), _us("2026-01-07T09:15"), tz, None),
        ("tue", "Tuesdays", None, _us("2026-01-06T09:00"), _us("2026-01-06T10:00"), tz, None),
        ("ended", "Ended", None, _us("2026-01-07T08:00"), _us("2026-01-07T08:30"), tz, None),
        ("skip", "Skipped", None, _us("2026-01-07T14:00"), _us("2026-01-07T15:00"), tz, None),
        ("moved", "Moved", None, _us("2026-01-07T16:00"), _us("2026-01-07T17:00"), tz, None),
        ("moved", "Moved", None, _us("2026-10-08T16:00"), _us("2026-10-08T17:00"), tz,
         _us("2026-10-07T16:00")),
        ("bday", "Birthday", None, _us("2020-10-07T00:00", True), _us("2020-10-08T00:00", True),
         "floating", None),
    ], [
        ("wk", "RRULE:FREQ=WEEKLY"),
        ("tue", "RRULE:FREQ=WEEKLY;BYDAY=TU"),
        ("ended", "RRULE:FREQ=WEEKLY;UNTIL=20260301T000000Z"),
        ("skip", "RRULE:FREQ=WEEKLY\nEXDATE;TZID=Europe/Brussels:20261007T140000"),
        ("moved", "RRULE:FREQ=WEEKLY"),
        ("bday", "RRULE:FREQ=YEARLY;BYMONTH=10;BYMONTHDAY=7"),
    ])
    got = agenda.events(tmp_path, TODAY)
    assert got == [
        {"title": "Birthday", "all_day": True, "start": None, "end": None},
        {"title": "Standup", "all_day": False, "start": "09:00", "end": "09:15"},
        {"title": "Dentist", "all_day": False, "start": "10:30", "end": "11:00"},
    ]


def test_only_open_tasks_whose_date_has_come(tmp_path, monkeypatch):
    note = tmp_path / "Focus point.md"
    note.write_text("- [ ] renew passport (@2026-10-01)\n- [ ] call a family member @2026-10-07\n"
                    "- [ ] later (@2026-12-01)\n- [x] done (@2026-10-01)\n- [ ] undated\n")
    monkeypatch.setenv(agenda.TASKS_ENV, str(note))
    assert agenda.tasks(TODAY) == [
        {"text": "renew passport", "due": "2026-10-01", "overdue": True},
        {"text": "call a family member", "due": "2026-10-07", "overdue": False},
    ]
    monkeypatch.delenv(agenda.TASKS_ENV)
    assert agenda.tasks(TODAY) == []


def test_weather_is_off_unset_and_shaped_from_open_meteo(monkeypatch):
    from pronis_surface import weather
    monkeypatch.delenv("HAI_WEATHER_LAT", raising=False)
    assert weather.read() is None
    raw = {"current": {"temperature_2m": 17.6, "weather_code": 55},
           "daily": {"temperature_2m_max": [23.4], "temperature_2m_min": [14.8],
                     "precipitation_probability_max": [100], "sunset": ["2026-10-07T19:07"]}}
    assert weather.shape(raw) == {"temp": 18, "sky": "drizzle", "high": 23, "low": 15,
                                  "rain": 100, "sunset": "19:07"}


def _prefs(profile, calendars):
    lines = [f'user_pref("calendar.registry.{cal}.{key}", {json.dumps(value)});'
             for cal, keys in calendars.items() for key, value in keys.items()]
    (profile / "prefs.js").write_text("\n".join(["// header", *lines, 'user_pref("x.y", 1);']))


def test_the_local_calendar_is_read_beside_the_cache_and_a_disabled_one_is_skipped(tmp_path):
    tz = "Europe/Brussels"
    at = lambda h: (_us(f"2026-10-07T{h}:00"), _us(f"2026-10-07T{h}:30"))  # noqa: E731
    _calendar(tmp_path, [("n", "Network", None, *at("09"), tz, None),
                         ("m", "Late", None, *at("12"), tz, None)], [], cal="net")
    _calendar(tmp_path, [("h", "Home thing", None, *at("10"), tz, None)], [],
              db="local.sqlite", cal="home")
    _prefs(tmp_path, {"net": {"name": "Net", "type": "caldav", "cache.enabled": True},
                      "home": {"name": "Home", "type": "storage"}})
    assert [e["title"] for e in agenda.events(tmp_path, TODAY)] == ["Network", "Home thing", "Late"]
    _prefs(tmp_path, {"net": {"name": "Net", "type": "caldav", "cache.enabled": True,
                              "disabled": True},
                      "home": {"name": "Home", "type": "storage"}})
    assert [e["title"] for e in agenda.events(tmp_path, TODAY)] == ["Home thing"]


def test_unreadable_names_only_enabled_network_calendars_with_no_offline_copy(tmp_path):
    _prefs(tmp_path, {
        "a": {"name": "Cached", "type": "caldav", "cache.enabled": True},
        "b": {"name": "Live only", "type": "ics", "cache.enabled": False,
              "uri": "https://cal.example/?token=secret"},
        "c": {"name": "Live no pref", "type": "caldav"},
        "d": {"name": "Off", "type": "ics", "disabled": True},
        "e": {"name": "Home", "type": "storage"}})
    got = agenda.unreadable(tmp_path)
    assert got == ["Live no pref", "Live only"]
    assert "secret" not in repr(got)
    assert agenda.unreadable(tmp_path / "none") == []
    assert agenda.unreadable(None) == []


def test_one_unreadable_rule_leaves_the_rest_of_the_day(tmp_path):
    tz = "Europe/Brussels"
    _calendar(tmp_path, [
        ("bad", "Bad", None, _us("2026-10-01T09:00"), _us("2026-10-01T10:00"), tz, None),
        ("ok", "Fine", None, _us("2026-10-01T11:00"), _us("2026-10-01T12:00"), tz, None),
    ], [("bad", "RRULE:FREQ=MONTHLY;INTERVAL=x"), ("ok", "RRULE:FREQ=DAILY")])
    assert [e["title"] for e in agenda.events(tmp_path, TODAY)] == ["Fine"]


def test_a_task_line_with_an_impossible_date_is_skipped(tmp_path, monkeypatch):
    note = tmp_path / "Focus point.md"
    note.write_text("- [ ] bad @2026-02-30\n- [ ] good @2026-10-01\n- [ ] worse @2026-13-45\n")
    monkeypatch.setenv(agenda.TASKS_ENV, str(note))
    assert [t["text"] for t in agenda.tasks(TODAY)] == ["good"]


def test_a_thunderbird_event_carries_details_and_its_calendar_name(tmp_path):
    us = _us("2026-10-07T09:00")
    _calendar(tmp_path, [("a", "Review", None, us, us, "Europe/Brussels", None)], [], cal="net")
    con = sqlite3.connect(tmp_path / "calendar-data" / "cache.sqlite")
    con.execute("CREATE TABLE cal_properties (item_id TEXT, key TEXT, value BLOB,"
                " recurrence_id INTEGER, recurrence_id_tz TEXT, cal_id TEXT)")
    con.execute("INSERT INTO cal_properties VALUES ('a', 'DESCRIPTION', ?, NULL, NULL, 'net')",
                (b"<p>Notes &amp; <i>more</i></p>",))
    con.execute("INSERT INTO cal_properties VALUES ('a', 'LOCATION', 'Room 4', NULL, NULL, 'net')")
    con.commit()
    con.close()
    _prefs(tmp_path, {"net": {"name": "Net", "type": "caldav", "cache.enabled": True}})
    (event,) = agenda.events(tmp_path, TODAY)
    assert event["details"] == {"description": "Notes & more", "location": "Room 4",
                                "calendar": "Net"}


def test_a_plain_description_keeps_an_outlook_style_link():
    text = "Cancel here <https://events.example/cancel>"
    assert agenda.details({"DESCRIPTION": text}, {})["details"]["description"] == text
    html = "<p>Hi &amp; <b>bye</b></p>"
    assert agenda.details({"DESCRIPTION": html}, {})["details"]["description"] == "Hi & bye"


def test_a_series_with_a_count_ends_after_its_last_occurrence(tmp_path):
    # The real case: a 2015 Outlook invite, five Saturdays, still showing every Saturday in 2026.
    tz = "Europe/Brussels"
    _calendar(tmp_path, [
        ("five", "Five Wednesdays", None, _us("2026-09-02T11:30"), _us("2026-09-02T13:30"), tz, None),
        ("ten", "Ten Wednesdays", None, _us("2026-09-02T09:00"), _us("2026-09-02T10:00"), tz, None),
        ("skipped", "Excluded still counts", None, _us("2026-09-09T08:00"), _us("2026-09-09T08:30"),
         tz, None),
    ], [
        ("five", "RRULE:FREQ=WEEKLY;COUNT=5;BYDAY=WE"),
        ("ten", "RRULE:FREQ=WEEKLY;COUNT=10;BYDAY=WE"),
        ("skipped", "RRULE:FREQ=WEEKLY;COUNT=4\nEXDATE;TZID=Europe/Brussels:20260916T080000"),
    ])
    assert [e["title"] for e in agenda.events(tmp_path, TODAY)] == ["Ten Wednesdays"]
    assert [e["title"] for e in agenda.events(tmp_path, date(2026, 9, 30))] == [
        "Excluded still counts", "Ten Wednesdays", "Five Wednesdays"]


def test_a_monthly_or_yearly_rule_picks_the_nth_weekday(tmp_path):
    # TODAY is the first Wednesday of October 2026, and not its last.
    tz = "Europe/Brussels"
    rows, rules = [], []
    for item, rule in (("first", "FREQ=MONTHLY;BYDAY=1WE"), ("last", "FREQ=MONTHLY;BYDAY=-1WE"),
                       ("second", "FREQ=MONTHLY;BYDAY=2WE"), ("every", "FREQ=MONTHLY;BYDAY=WE"),
                       ("yearly", "FREQ=YEARLY;BYMONTH=10;BYDAY=1WE"),
                       ("other-month", "FREQ=YEARLY;BYMONTH=11;BYDAY=1WE")):
        rows.append((item, item, None, _us("2026-01-07T09:00"), _us("2026-01-07T10:00"), tz, None))
        rules.append((item, f"RRULE:{rule}"))
    _calendar(tmp_path, rows, rules)
    assert sorted(e["title"] for e in agenda.events(tmp_path, TODAY)) == ["every", "first", "yearly"]
    assert sorted(e["title"] for e in agenda.events(tmp_path, date(2026, 10, 28))) == ["every", "last"]
