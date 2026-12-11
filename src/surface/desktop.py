"""Hand something to the owner's desktop: a folder to the file manager, a file to the editor.

Every caller names what to open from a path it has already checked (a memory
tier's store, a directory or file under the home the terminal socket vetted);
this module only builds the argv and starts it outside hai-surface's own unit.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from surface.pronis_env import env as read_env
from surface.terminals.tmux import USER_BIN, _desktop_env


def own_scope() -> list[str]:
    """A prefix that starts the opened app in a systemd scope of its own: under
    `pronis-surface.service` it would die with every restart of the unit."""
    if run := shutil.which("systemd-run"):
        return [run, "--user", "--scope", "--quiet", "--collect", "--"]
    return []


def _path_env() -> str:
    """The PATH a terminal tab gets: a systemd unit's own PATH lacks ~/.local/bin."""
    path = [str(d) for d in USER_BIN] + (os.environ.get("PATH") or os.defpath).split(os.pathsep)
    return os.pathsep.join(dict.fromkeys(p for p in path if p))


def launch(argv: list[str]) -> None:
    """Start `argv` on the desktop and return at once, or RuntimeError if it cannot start."""
    env = {**os.environ, **_desktop_env(), "PATH": _path_env()}
    # Fire and forget: a desktop with no handler leaves xdg-open waiting, and the
    # gateway thread that called this must not wait with it.
    try:
        subprocess.Popen([*own_scope(), *argv], env=env, stdin=subprocess.DEVNULL,  # noqa: S603 - argv built from a vetted path
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as exc:
        raise RuntimeError(f"{argv[0]} {argv[-1]}: {exc}") from exc


def editor_argv(path: Path, line: int | None) -> list[str]:
    """How `path` opens at `line` in the owner's editor.

    `PRONIS_EDITOR` (in `~/.config/pronis/surface.env`) is a command line with `{path}`
    and `{line}` in it, e.g. `kate --line {line} {path}`. Unset, Zed opens it when
    installed (`zed file:line`), otherwise the desktop's default app, which has no
    way to be told a line.
    """
    values = {"path": str(path), "line": str(line or 1)}
    template = read_env("PRONIS_EDITOR", "").strip()
    if template:
        # One pass, so a `{line}` inside the path itself is never substituted.
        return [re.sub(r"\{(path|line)\}", lambda m: values[m[1]], part)
                for part in shlex.split(template)]
    if zed := shutil.which("zed", path=_path_env()):
        return [zed, f"{path}:{line}" if line else str(path)]
    return ["xdg-open", str(path)]
