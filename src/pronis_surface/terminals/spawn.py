"""Start a coding agent in a cockpit tab already working on a task (`terminal.spawn`)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pronis_surface.terminals import records, tmux
from pronis_surface.terminals.serve import _inside
from pronis_surface.terminals.table import TerminalError

logger = logging.getLogger(__name__)

#: A task is a paragraph or two, not a prefill's one line; the argv holds far more.
SPAWN_TASK_MAX = 4000

#: The task's fixed first words: whatever Talk wrote, the message never starts with
#: `-` (a flag) or `@` (omp reads `@x` as a file), and the agent is told where it came from.
SPAWN_LEAD_IN = "Task from the Talk panel, approved by the owner: "

#: A spawned tab has no page attached yet; the cockpit's `refit` sizes it on attach.
SPAWN_COLS, SPAWN_ROWS = 80, 24


def spawn(
    table: dict[str, dict[str, Any]],
    launcher: Any,
    cwd: Any,
    task: Any,
    *,
    token: str,
    dream_toml: str | None,
    on_launch: Callable[[str], None] | None,
) -> dict[str, Any]:
    """The `terminal.spawn` reply: `{spawned, title}`, or `{spawn_error, allowed}` with
    nothing started. The argv is the one a click on `launcher` builds, plus the task."""
    allowed = records.launchers_taking_prefill(table)

    def refuse(reason: str) -> dict[str, Any]:
        logger.warning("terminal.spawn refused: %s", reason)
        return {"spawn_error": reason, "allowed": allowed}

    if not isinstance(launcher, str) or launcher not in allowed:
        return refuse(f"{launcher!r} cannot be started with a task")
    # Absolute first: `resolve` of a relative path would anchor it at the gateway's cwd.
    folder = _inside(Path(cwd)) if isinstance(cwd, str) and Path(cwd).is_absolute() else None
    if folder is None:
        return refuse("cwd must be an existing directory under the home directory")
    cleaned = tmux.clean_prefill(task, SPAWN_TASK_MAX) if isinstance(task, str) else ""
    if not cleaned:
        return refuse("the task is empty")
    try:
        name = records.launch_session(
            launcher, table[launcher], token, str(folder), SPAWN_COLS, SPAWN_ROWS,
            dream_toml=dream_toml, task=SPAWN_LEAD_IN + cleaned, on_launch=on_launch,
        )
    except TerminalError as exc:
        return refuse(str(exc))
    return {"spawned": name, "title": table[launcher]["title"]}
