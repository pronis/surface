"""The weather line under the Morning page's clock, from Open-Meteo.

Open-Meteo needs no key and is sent only the coordinates, which are the
owner's own setting (`PRONIS_WEATHER_LAT`, `PRONIS_WEATHER_LON`); unset, there is
no weather and nothing leaves the box. One answer is kept for half an hour,
so the page's refresh timer does not turn into a request a minute.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request

from surface.pronis_env import env as read_env

URL = "https://api.open-meteo.com/v1/forecast"
KEEP_S = 30 * 60
#: A failed fetch is tried again after this, not after the half hour a good one is kept.
RETRY_S = 60
#: WMO weather interpretation codes, as Open-Meteo documents them, in words.
SKY = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog",
       51: "drizzle", 53: "drizzle", 55: "drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
       61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
       71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains",
       80: "showers", 81: "showers", 82: "heavy showers", 85: "snow showers", 86: "snow showers",
       95: "thunderstorm", 96: "thunderstorm", 99: "thunderstorm"}

_kept: tuple[float, tuple[str, str], dict | None] | None = None


def read() -> dict | None:
    global _kept
    where = tuple(read_env(k, "").strip() for k in ("PRONIS_WEATHER_LAT", "PRONIS_WEATHER_LON"))
    if not all(where):
        return None
    if _kept and _kept[1] == where:
        if time.monotonic() - _kept[0] < (KEEP_S if _kept[2] else RETRY_S):
            return _kept[2]
    query = urllib.parse.urlencode({
        "latitude": where[0], "longitude": where[1], "timezone": "auto", "forecast_days": 1,
        "current": "temperature_2m,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunset"})
    try:
        with urllib.request.urlopen(f"{URL}?{query}", timeout=5) as response:
            raw = json.load(response)
        value = shape(raw)
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        value = None
    _kept = (time.monotonic(), where, value)
    return value


def shape(raw: dict) -> dict:
    now, day = raw["current"], raw["daily"]
    return {"temp": round(now["temperature_2m"]), "sky": SKY.get(now["weather_code"], "unsettled"),
            "high": round(day["temperature_2m_max"][0]), "low": round(day["temperature_2m_min"][0]),
            "rain": day["precipitation_probability_max"][0], "sunset": day["sunset"][0][11:16]}
