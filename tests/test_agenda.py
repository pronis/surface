"""agenda.py: today's calendar events off Thunderbird's cache, and dated tasks."""

import sqlite3
from datetime import UTC, date, datetime

from hai_surface import agenda

TODAY = date(2026, 10, 7)  # a Wednesday


def _us(text: str, floating: bool = False) -> int:
    moment = datetime.fromisoformat(text)
    moment = moment.replace(tzinfo=UTC) if floating else moment.astimezone()
    return int(moment.timestamp() * 1_000_000)


def _calendar(profile, rows, rules):
    (profile / "calendar-data").mkdir(parents=True)
    con = sqlite3.connect(profile / "calendar-data" / "cache.sqlite")
    con.execute("CREATE TABLE cal_events (cal_id TEXT, id TEXT, title TEXT, ical_status TEXT,"
                " event_start INTEGER, event_end INTEGER, event_start_tz TEXT,"
                " recurrence_id INTEGER)")
    con.execute("CREATE TABLE cal_recurrence (item_id TEXT, cal_id TEXT, icalString TEXT)")
    con.executemany("INSERT INTO cal_events VALUES ('c', ?, ?, ?, ?, ?, ?, ?)", rows)
    con.executemany("INSERT INTO cal_recurrence VALUES (?, 'c', ?)", rules)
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
    from hai_surface import weather
    monkeypatch.delenv("HAI_WEATHER_LAT", raising=False)
    assert weather.read() is None
    raw = {"current": {"temperature_2m": 17.6, "weather_code": 55},
           "daily": {"temperature_2m_max": [23.4], "temperature_2m_min": [14.8],
                     "precipitation_probability_max": [100], "sunset": ["2026-10-07T19:07"]}}
    assert weather.shape(raw) == {"temp": 18, "sky": "drizzle", "high": 23, "low": 15,
                                  "rain": 100, "sunset": "19:07"}
