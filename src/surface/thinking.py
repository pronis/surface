"""The local model's thinking switch: `{"chat": bool, "research": bool}`, owner-set.

The cockpit writes `thinking.json`; hai-context reads it on every request
(`hai_context.thinking`, which restates `LANES`). Missing means both off.
"""

from __future__ import annotations

import json
from pathlib import Path

from surface.pronis_env import env as read_env

THINKING_FILE = Path(
    read_env("PRONIS_THINKING_FILE") or Path.home() / ".config/pronis/thinking.json"
)

#: The only names the file may carry, in the order the cockpit shows them.
LANES = ("chat", "research")


class ThinkingError(ValueError):
    """The file exists but cannot be read; writing over it would lose what it held."""


def read(path: Path | None = None) -> dict[str, bool]:
    path = path or THINKING_FILE
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return {lane: False for lane in LANES}
    except (OSError, ValueError) as err:
        raise ThinkingError(f"{path.name} is unreadable ({err})") from err
    if not isinstance(raw, dict):
        raise ThinkingError(f"{path.name} is not a JSON object")
    return {lane: raw.get(lane) is True for lane in LANES}


def set_lane(lane: object, on: object, path: Path | None = None) -> dict[str, bool]:
    """Switch one lane, keep the other, write atomically; the new state."""
    if lane not in LANES:
        raise ValueError(f"thinking has no lane {str(lane)[:32]!r}")
    if not isinstance(on, bool):
        raise ValueError("a thinking switch is true or false")
    path = path or THINKING_FILE
    state = {**read(path), lane: on}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    tmp.replace(path)
    return state
