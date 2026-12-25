"""The soft shutdown: the evening hour after which the owner's Claude Code sessions pack up.

memoryfield's `claude/hooks/context-rules.sh` reads `pack-up.json` on every prompt
and, past `.hour` while `.on` is true, injects `claude/rules/pack-up.md`: finish what is
in flight, start nothing new, store state, end with the resume line. The power drawer
sets it beside the daily shutdown; this module is the cockpit's only writer.
"""

from __future__ import annotations

import os
from pathlib import Path

from surface import statefile
from surface.pronis_env import env as read_env
from surface.shutdown import CLOCK

#: The hook's own default hour, kept when the owner turns the soft shutdown off.
DEFAULT_HOUR = 19


def profile() -> Path:
    """The Claude Code profile the hook reads (`CLAUDE_CONFIG_DIR`, else `~/.claude`): a
    Syncthing folder, so both boxes keep one setting. Read at call time."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def path() -> Path:
    """`PRONIS_PACK_UP_FILE`, else `pack-up.json` in the Claude Code profile (both boxes)."""
    return Path(read_env("PRONIS_PACK_UP_FILE") or profile() / "pack-up.json")


def hooked() -> bool:
    """Whether this box runs the hook that reads the file: a box without it (someone
    else's) is shown no row that would do nothing."""
    return (profile() / "hooks" / "context-rules.sh").exists()


def read() -> dict:
    """`{"at": "HH:00" or None, "hour": "HH:00", "hooked": bool}`. Off without the file,
    as the hook is; an unreadable file reads as off too, since the hook then keeps quiet
    as well. `hour` is the stored hour even while off, so one click turns it back on."""
    try:
        raw = statefile.read_json(path(), {})
    except (OSError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    hour = raw.get("hour", DEFAULT_HOUR)
    valid = isinstance(hour, int) and not isinstance(hour, bool) and 0 <= hour <= 23
    hour = hour if valid else DEFAULT_HOUR
    on = raw.get("on") is True and valid
    return {"at": f"{hour:02d}:00" if on else None, "hour": f"{hour:02d}:00", "hooked": hooked()}


def write(at: str | None) -> dict:
    """"HH:MM" switches it on at that hour (the hook counts whole hours, so minutes are
    dropped); "" or None switches it off. Other keys (`until`) are kept."""
    try:
        raw = statefile.read_json(path(), {})
    except ValueError:
        raw = {}  # the hook ignores a corrupt file too; the owner's write replaces it
    raw = raw if isinstance(raw, dict) else {}
    if at:
        if not (isinstance(at, str) and CLOCK.fullmatch(at)):
            raise ValueError(f"not an HH:MM time: {at!r}")
        raw.update(on=True, hour=int(at[:2]))
    else:
        raw.update(on=False)
        raw.setdefault("hour", DEFAULT_HOUR)
    statefile.write_json(path(), raw)
    return read()
