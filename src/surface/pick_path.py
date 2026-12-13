"""Which spelling of a moved path a box has, picked at each use.

F9a moved the per-service folders (`~/.local/state/hai-surface` to `~/.local/state/pronis/surface`) and
F9b the shared folder (`.hai-shared` to `.pronis-shared`) in a setup step the person starts, so a box
that pulled this code without running setup still holds the old names, and a fresh box only the new.
Never decided at import: setup can move the folder while a process runs.
"""

from __future__ import annotations

import os
from pathlib import Path


def pick(new: str | os.PathLike, old: str | os.PathLike) -> Path:
    """`new` when it exists (a link counts), else `old` when that exists, else `new`."""
    return Path(old) if os.path.lexists(old) and not os.path.lexists(new) else Path(new)


def state_file(service: str, name: str) -> Path:
    """`~/.local/state/pronis/<service>/<name>`, or `~/.local/state/hai-<service>/<name>` on a box not yet moved."""
    base = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser()
    return pick(base / "pronis" / service / name, base / f"hai-{service}" / name)


def shared_dir(root: str | os.PathLike) -> Path:
    """The composition's Syncthing folder: `.pronis-shared`, or `.hai-shared` on a box not yet moved."""
    return pick(Path(root) / ".pronis-shared", Path(root) / ".hai-shared")
