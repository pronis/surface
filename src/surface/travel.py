"""How long the trip to an in-person event takes, for its calendar reminder (`reminders.py`).

Off unless `PRONIS_TRAVEL=on`. When on, two things leave the box for each in-person event
of the next few hours: the event's location text goes to OpenStreetMap's Nominatim, which
says where it is, and the two ends of the trip, rounded to about 100 m, go to Transitous
(MOTIS over open public-transport data), which says how long the trip takes in
`PRONIS_TRAVEL_MODE` (transit, walk, bike or car). Home is the weather's own coordinates,
`PRONIS_WEATHER_LAT` and `PRONIS_WEATHER_LON`.

Answers are kept in `~/.local/state/pronis/travel.json`: a place found is kept for good, a
place not found for a day, a failed request for a quarter of an hour, a trip time for the
event it was asked for.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from surface.pronis_env import env as read_env

from . import statefile

logger = logging.getLogger(__name__)

ENV, MODE_ENV = "PRONIS_TRAVEL", "PRONIS_TRAVEL_MODE"
HOME_ENV = ("PRONIS_WEATHER_LAT", "PRONIS_WEATHER_LON")
#: Transitous's direct mode for each setting; transit asks for its default, public transport.
MODES = {"transit": None, "walk": "WALK", "bike": "BIKE", "car": "CAR"}
#: openstreetmap.org's directions engine for a mode Transitous's page is not used for.
OSM_ENGINES = {"walk": "fossgis_osrm_foot", "bike": "fossgis_osrm_bike", "car": "fossgis_osrm_car"}
GEOCODE = "https://nominatim.openstreetmap.org/search"
PLAN = "https://api.transitous.org/api/v1/plan"
PLAN_PAGE = "https://api.transitous.org/"
OSM = "https://www.openstreetmap.org"
AGENT = "hai-os calendar reminders"
#: A place found farther than this from home is a wrong match ("Room 3B" in another country).
FAR_KM = 150
NOT_FOUND_S, FAILED_S = 24 * 3600, 15 * 60
#: Nominatim's rank for a street; a shortened query's answer coarser than this (a city's
#: centre) would time the trip to the wrong place.
STREET_RANK = 26
#: Nominatim's usage policy: at most one request a second.
PAUSE_S = 1.0
#: Transitous drops a walk or ride longer than its default cap (30 min) unless told.
MAX_DIRECT_S = 3 * 3600
COORDS = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")

Point = tuple[float, float]
_warned: set[str] = set()


def enabled() -> bool:
    return read_env(ENV, "").strip().lower() in ("on", "1", "true", "yes")


def mode() -> str:
    value = read_env(MODE_ENV, "").strip().lower() or "transit"
    if value not in MODES:
        _warn(f"{MODE_ENV}={value!r} is not one of {', '.join(MODES)}; using transit")
        return "transit"
    return value


def home() -> Point | None:
    """The weather's coordinates, or None when either is unset or not a number."""
    raw = [read_env(k, "").strip() for k in HOME_ENV]
    try:
        point = (float(raw[0]), float(raw[1]))
    except ValueError:
        return None
    if min(len(v.partition(".")[2]) for v in raw) < 3:
        _warn(f"{HOME_ENV[0]}/{HOME_ENV[1]} have fewer than 3 decimals (about 1 km): "
              "trip times start from the wrong street; write 4 decimals")
    return point


def path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "pronis" / "travel.json"


def load() -> dict:
    try:
        kept = statefile.read_json(path(), {})
    except ValueError:  # a corrupt cache is only a cache: start again
        logger.warning("travel: %s is not JSON; starting a new one", path())
        kept = {}
    kept = kept if isinstance(kept, dict) else {}
    return {"places": kept.get("places", {}), "trips": kept.get("trips", {})}


def save(cache: dict, today: str) -> None:
    trips = {k: v for k, v in cache["trips"].items() if today in k}
    statefile.write_json(path(), {"places": cache["places"], "trips": trips})


def find(place: str, near: Point, cache: dict, now: float | None = None) -> Point | None:
    """Where `place` is: coordinates written out, else Nominatim's first match within
    FAR_KM of `near`, for the place as written or, failing that, a shorter form of it
    (`_queries`) matched to a street or finer."""
    if m := COORDS.match(place):
        return (float(m.group(1)), float(m.group(2)))
    now = time.time() if now is None else now
    hit = cache["places"].get(place)
    if hit and "at" in hit:
        return tuple(hit["at"])
    if hit and now < hit.get("retry", 0):
        return None
    point = None
    for i, query in enumerate(_queries(place)):
        if i:
            time.sleep(PAUSE_S)
        try:
            found = _get(GEOCODE, {"q": query, "format": "json", "limit": 1})
            hit = (float(found[0]["lat"]), float(found[0]["lon"])) if found else None
            fine = i == 0 or (found and int(found[0].get("place_rank", 0)) >= STREET_RANK)
        except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            logger.warning("travel: looking up a place failed: %s", exc)
            cache["places"][place] = {"retry": now + FAILED_S}
            return None
        if hit and fine and km(hit, near) <= FAR_KM:
            point = hit
            break
    if point is None:
        cache["places"][place] = {"retry": now + NOT_FOUND_S}
        return None
    cache["places"][place] = {"at": list(point)}
    return point


def _queries(place: str) -> list[str]:
    """The place as written, then with its leading parts dropped one by one while two
    remain: Nominatim answers nothing unless every part matches one object, and a venue
    whose map entry lacks its address ("Commons Hub Brussels, Rue de la Madeleine 51,
    1000 Bruxelles") is then found by its address alone."""
    parts = [p.strip() for p in place.split(",") if p.strip()]
    return [place] + [", ".join(parts[i:]) for i in range(1, len(parts) - 1)]


def minutes(origin: Point, dest: Point, how: str, arrive: datetime, cache: dict,
            now: float | None = None) -> int | None:
    """How many minutes before `arrive` (local wall time) the owner must leave `origin` to
    reach `dest` in time, rounded up; None when Transitous has no trip or cannot be reached.

    That is the latest departure that still arrives by then, not the shortest ride: a bus
    every twenty minutes makes the wait part of the trip."""
    now = time.time() if now is None else now
    key = f"{_pair(origin)} {_pair(dest)} {how} {arrive.isoformat()}"
    hit = cache["trips"].get(key)
    if hit and "min" in hit:
        return hit["min"]
    if hit and now < hit.get("retry", 0):
        return None
    query = {"fromPlace": _pair(origin), "toPlace": _pair(dest), "arriveBy": "true",
             "time": (by := arrive.astimezone()).isoformat(), "maxDirectTime": MAX_DIRECT_S}
    if MODES[how]:
        query |= {"directModes": MODES[how], "transitModes": ""}
    try:
        answer = _get(PLAN, query)
        seconds = [(by - datetime.fromisoformat(t["startTime"])).total_seconds()
                   for t in answer.get("itineraries", []) + answer.get("direct", [])
                   if datetime.fromisoformat(t["endTime"]) <= by]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("travel: asking for a trip time failed: %s", exc)
        cache["trips"][key] = {"retry": now + FAILED_S}
        return None
    if not seconds:
        cache["trips"][key] = {"retry": now + NOT_FOUND_S}
        return None
    cache["trips"][key] = {"min": math.ceil(min(seconds) / 60)}
    return cache["trips"][key]["min"]


def directions(origin: Point, dest: Point, how: str, name: str, arrive: datetime) -> str:
    """A page showing the trip: Transitous's planner for transit, openstreetmap.org otherwise."""
    if how == "transit":
        return PLAN_PAGE + "?" + urllib.parse.urlencode({
            "fromPlace": _pair(origin), "toPlace": _pair(dest), "toName": name,
            "time": arrive.astimezone().isoformat(), "arriveBy": "true"})
    return f"{OSM}/directions?" + urllib.parse.urlencode(
        {"engine": OSM_ENGINES[how], "route": f"{_pair(origin)};{_pair(dest)}"})


def search(place: str) -> str:
    return f"{OSM}/search?" + urllib.parse.urlencode({"query": place})


def km(a: Point, b: Point) -> float:
    """Great-circle distance in kilometres."""
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def _pair(point: Point) -> str:
    """A point as Transitous takes it, rounded to 3 decimals (about 100 m): no closer
    than a trip time needs."""
    return f"{point[0]:.3f},{point[1]:.3f}"


def _get(url: str, query: dict):
    request = urllib.request.Request(f"{url}?{urllib.parse.urlencode(query)}",
                                     headers={"User-Agent": AGENT})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def _warn(text: str) -> None:
    if text not in _warned:
        _warned.add(text)
        logger.warning("travel: %s", text)
