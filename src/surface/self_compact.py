"""When the owner's Claude Code sessions compact themselves, set from the terminal's heading.

hai-memoryfield's `claude/hooks/context-rules.sh` holds a turn's end past this many
tokens until the session has queued a compaction, unless the owner switched it off.
The hook reads the file on every turn's end; this module is the cockpit's only writer.
"""

from __future__ import annotations

import os
from pathlib import Path

from surface import statefile
from surface.pronis_env import env as read_env

#: The hook's own default, used while no file exists.
DEFAULT_TOKENS = 170_000
#: Below the low end a session would compact every few turns; the high end is past
#: any model's window, so a typo cannot turn the threshold into "never".
LOW, HIGH = 20_000, 1_000_000


def profile() -> Path:
    """The Claude Code profile the hook reads (`CLAUDE_CONFIG_DIR`, else `~/.claude`): a
    Syncthing folder, so both boxes keep one setting. Read at call time."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def path() -> Path:
    """`PRONIS_SELF_COMPACT_FILE`, else `self-compact.json` in the profile."""
    return Path(read_env("PRONIS_SELF_COMPACT_FILE") or profile() / "self-compact.json")


def read() -> dict:
    """`{"on": bool, "tokens": int}`; a corrupt file raises, as the hook keeps its default."""
    value = statefile.read_json(path(), {})
    tokens = value.get("tokens")
    return {"on": value.get("on") is not False,
            "tokens": tokens if isinstance(tokens, int) else DEFAULT_TOKENS}


def write(on: bool, tokens: object) -> dict:
    """Switch it on or off and set the threshold; a threshold off the range is refused."""
    if isinstance(tokens, bool) or not isinstance(tokens, int) or not LOW <= tokens <= HIGH:
        raise ValueError(f"the threshold must be a whole number of tokens from {LOW} to {HIGH}")
    value = {"on": bool(on), "tokens": tokens}
    statefile.write_json(path(), value)
    return value
