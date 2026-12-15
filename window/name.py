"""The system's display name, read from `<root>/NAME` as `src/surface/name.py` reads it.

The window runs as a script from `window/`, where the `surface` package is not importable, so it
reads the file itself; window sits at `<root>/surface/window`, two levels below the file.
"""

from pathlib import Path

_FILE = Path(__file__).resolve().parents[2] / "NAME"

NAME = _FILE.read_text(encoding="utf-8").strip()
if not NAME:
    raise RuntimeError(f"{_FILE} is empty: it holds the system's display name")
