"""A copy of `src/surface/pick_path.py`'s `pick()`.

`window/` runs as a script with its own folder on the path, so it cannot import `surface`.
"""

from __future__ import annotations

import os
from pathlib import Path


def pick(new: str | os.PathLike, old: str | os.PathLike) -> Path:
    """`new` when it exists (a link counts), else `old` when that exists, else `new`."""
    return Path(old) if os.path.lexists(old) and not os.path.lexists(new) else Path(new)


#: The window classes a window may have: `pronis`, and `hai-window` until the box ran setup.
CLASSES = ("pronis", "hai-window")


def _xdg(variable: str, fallback: str) -> Path:
    return Path(os.environ.get(variable) or fallback).expanduser()


def program_name() -> str:
    """`pronis` only once setup wrote `migrated-2` (after rewriting the owner's KWin rule, which
    matches the class), else `hai-window`; a class no rule matches has no rule's placement."""
    marker = _xdg("XDG_STATE_HOME", "~/.local/state") / "pronis" / "migrated-2"
    return CLASSES[0] if os.path.lexists(marker) else CLASSES[1]


def window_dirs() -> tuple[Path, Path]:
    """The window's WebKit data and cache folders, set explicitly: WebKit derives the default from
    the program name, so a renamed class would otherwise start with empty storage and lose the
    cockpit token and the logins in it."""
    data, cache = _xdg("XDG_DATA_HOME", "~/.local/share"), _xdg("XDG_CACHE_HOME", "~/.cache")
    return (pick(data / "pronis" / "window", data / "hai-window"),
            pick(cache / "pronis" / "window", cache / "hai-window"))
