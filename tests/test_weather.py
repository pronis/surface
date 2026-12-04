"""weather.py: a failed fetch is retried soon, a good one is kept for the half hour."""

from __future__ import annotations

import io
import json

import pytest

from pronis_surface import weather

RAW = {"current": {"temperature_2m": 14.2, "weather_code": 3},
       "daily": {"temperature_2m_max": [17.0], "temperature_2m_min": [9.0],
                 "precipitation_probability_max": [40], "sunset": ["2026-10-24T18:12"]}}


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setenv("HAI_WEATHER_LAT", "50.8")
    monkeypatch.setenv("HAI_WEATHER_LON", "4.3")
    monkeypatch.setattr(weather, "_kept", None)
    now = [1000.0]
    monkeypatch.setattr(weather.time, "monotonic", lambda: now[0])
    return now


def test_a_failed_fetch_is_not_kept_for_the_half_hour(monkeypatch, clock):
    answers = [OSError("offline"), io.StringIO(json.dumps(RAW))]
    calls = []

    def urlopen(url, timeout):
        calls.append(url)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(weather.urllib.request, "urlopen", urlopen)
    assert weather.read() is None
    assert weather.read() is None and len(calls) == 1  # no hammering inside the retry wait
    clock[0] += 120
    assert weather.read()["temp"] == 14 and len(calls) == 2


def test_a_good_reading_is_kept_for_the_half_hour(monkeypatch, clock):
    calls = []

    def urlopen(url, timeout):
        calls.append(url)
        return io.StringIO(json.dumps(RAW))

    monkeypatch.setattr(weather.urllib.request, "urlopen", urlopen)
    weather.read()
    clock[0] += 120
    assert weather.read()["temp"] == 14 and len(calls) == 1
