"""Privacy mode's switch (pronis D.199): off, the cloud only, or strict (friends' boxes too).

hai-context reads `PRONIS_CONTEXT_LOCAL_ONLY` once, at start, from the file its unit names
(`EnvironmentFile=-%h/.config/pronis/privacy.env`, written by install.sh on a first install).
So a switch writes that file and restarts the unit; the panel then shows what the running
proxy reports (`/v1/cloud/ledger` `local_only`, `strict`) beside what the file says, and a
restart that did not land shows as the two disagreeing.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

from surface.pronis_env import env as read_env

PRIVACY_FILE = Path(read_env("PRONIS_PRIVACY_FILE") or Path.home() / ".config/pronis/privacy.env")
CONTEXT_UNIT = "pronis-context.service"
#: The panel's positions and the value hai-context reads for each (context `Privacy.from_env`).
VALUES = {"off": "0", "cloud": "cloud", "strict": "1"}
MODES = tuple(VALUES)


class PrivacyError(Exception):
    """A position that is not one of MODES, or a file or restart that failed."""


def chosen(path: Path | None = None) -> str:
    """The position the file holds, read as hai-context reads it: no file, empty or `0` is
    off, `cloud` the cloud only, any other word strict."""
    try:
        lines = (path or PRIVACY_FILE).read_text().splitlines()
    except FileNotFoundError:
        return "off"
    except OSError as exc:
        raise PrivacyError(f"can't read {path or PRIVACY_FILE}: {exc}") from exc
    value = ""
    for line in lines:
        name, _, raw = line.strip().partition("=")
        if name in ("PRONIS_CONTEXT_LOCAL_ONLY", "HAI_CONTEXT_LOCAL_ONLY"):
            value = raw.strip().strip("'\"").lower()
    if value in ("", "0"):
        return "off"
    return "cloud" if value == "cloud" else "strict"


def _restart(unit: str) -> None:
    try:
        done = subprocess.run(["systemctl", "--user", "restart", unit],  # noqa: S603, S607
                              capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PrivacyError(f"systemctl did not answer: {exc}") from exc
    if done.returncode:
        raise PrivacyError(f"restarting {unit} failed: {done.stderr.strip() or done.returncode}")


def switch(mode: str, *, path: Path | None = None,
           restart: Callable[[str], None] | None = None) -> str:
    """Write `mode` where hai-context's unit reads it, atomically, then restart the unit.
    A failed restart is raised; the file keeps the choice, so the next start applies it."""
    if mode not in VALUES:
        raise PrivacyError(f"privacy mode is one of {', '.join(MODES)}, not {mode!r}")
    target = path or PRIVACY_FILE
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".env.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as out:
            out.write(f"PRONIS_CONTEXT_LOCAL_ONLY={VALUES[mode]}\n")
        tmp.replace(target)
    except OSError as exc:
        raise PrivacyError(f"can't write {target}: {exc}") from exc
    (restart or _restart)(CONTEXT_UNIT)
    return mode


__all__ = ["CONTEXT_UNIT", "MODES", "PRIVACY_FILE", "PrivacyError", "chosen", "switch"]
