"""The system's display name, read once from `<hai-os root>/NAME`.

hai-surface sits at `<hai-os root>/hai-surface`, so the file is three levels up. The cockpit's static
server answers `/name.js` the same way (`machine/boot/cockpit_server.py`); `module_source` is that
answer for the test harnesses that serve `cockpit/` themselves.
"""

import json
from pathlib import Path

_FILE = Path(__file__).resolve().parents[3] / "NAME"

NAME = _FILE.read_text(encoding="utf-8").strip()
if not NAME:
    raise RuntimeError(f"{_FILE} is empty: it holds the system's display name")


def module_source() -> bytes:
    """`/name.js`: the one module every cockpit script imports the name from."""
    return f"export const NAME = {json.dumps(NAME)};\n".encode()
