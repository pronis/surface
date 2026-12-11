"""Set home for the weather and the calendar reminders' trip times, and turn trip times on.

Run it in your own terminal, not through an agent, so the address stays out of any
transcript: it asks for the address (or `lat,lon`), finds it on OpenStreetMap's
Nominatim, and writes `PRONIS_WEATHER_LAT`/`PRONIS_WEATHER_LON` (4 decimals, about 10 m) and
`PRONIS_TRAVEL=on` into `~/.config/pronis/surface.env`, keeping every other line. It prints
neither the address nor the coordinates. Restart surface afterwards:

    engine/.venv/bin/python surface/scripts/set_home.py
    systemctl --user restart pronis-surface
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

ENV_FILE = Path("~/.config/pronis/surface.env").expanduser()
GEOCODE = "https://nominatim.openstreetmap.org/search"


def locate(text: str) -> tuple[float, float]:
    parts = [p.strip() for p in text.split(",")]
    if len(parts) == 2:
        try:
            return float(parts[0]), float(parts[1])
        except ValueError:
            pass
    query = urllib.parse.urlencode({"q": text, "format": "json", "limit": 1})
    request = urllib.request.Request(f"{GEOCODE}?{query}", headers={"User-Agent": "pronis set_home"})
    with urllib.request.urlopen(request, timeout=15) as response:
        found = json.load(response)
    if not found:
        sys.exit("Not found on OpenStreetMap. Try the street and number, then the city, "
                 "or paste lat,lon from openstreetmap.org (right-click, Show address).")
    return float(found[0]["lat"]), float(found[0]["lon"])


def write(values: dict[str, str]) -> None:
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    kept = [ln for ln in lines if ln.partition("=")[0].strip() not in values]
    text = "\n".join(kept + [f"{k}={v}" for k, v in values.items()]) + "\n"
    ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=ENV_FILE.parent, prefix=".surface.env.")
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(text)
    if ENV_FILE.exists():
        os.chmod(tmp, ENV_FILE.stat().st_mode & 0o777)
    os.replace(tmp, ENV_FILE)


def main() -> None:
    text = input("Home address (or lat,lon): ").strip()
    if not text:
        sys.exit("Nothing entered; nothing changed.")
    lat, lon = locate(text)
    write({"PRONIS_WEATHER_LAT": f"{lat:.4f}", "PRONIS_WEATHER_LON": f"{lon:.4f}", "PRONIS_TRAVEL": "on"})
    print(f"Home set to 4 decimals and trip times turned on in {ENV_FILE}.\n"
          "Now: systemctl --user restart pronis-surface")


if __name__ == "__main__":
    main()
