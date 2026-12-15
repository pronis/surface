"""Do not disturb: the box's one on/off switch for notifications that pop up.

While it is on, the gateway marks every notification `quiet` (`Gateway.emit`), so
none gets a popup card or an orange line, and each keeps its Activity row. The
owner flips it from the cockpit's header and it stays until flipped back.

Focus mode (`focus.py`) silences the same things, so the file's `on` is whether the box is
silent now for either reason: what reads it from outside (`window/messages.py`, the Claude Code
hook `notify.sh`) goes quiet with both. `dnd` in it is this switch alone.

It is the gateway's, not the page's, so the orb and every open cockpit agree and a
reload or a restart keeps it. It is written to `DND_FILE` under `~/.local/state/pronis`
(this box's own, never Syncthing's), atomically: temp file, then rename.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

DND_FILE = Path.home() / ".local" / "state" / "pronis" / "dnd.json"


def read() -> bool:
    """Whether it is on. Off when nothing was ever saved; a file that cannot be read
    raises, because quietly reading it as off would pop up what the owner silenced."""
    try:
        text = DND_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    saved = json.loads(text)
    on = saved.get("dnd", saved.get("on"))  # a file from before focus mode has only `on`
    if not isinstance(on, bool):
        raise ValueError(f"{DND_FILE}: 'on' must be true or false")
    return on


def write(on: bool, focus: bool = False) -> None:
    DND_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = DND_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"on": on or focus, "dnd": on}), encoding="utf-8")
    os.replace(tmp, DND_FILE)
