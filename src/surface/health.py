"""The Desktop senses panel's data: this computer's checks and alerts, from senses' door, and
the list of what takes the disk space, from the composition's `machine/system/space.py`.

senses keeps the checks, their history and the alerts; nothing is stored here. Both are asked
only when the cockpit asks. `PRONIS_SENSES_URL` and `PRONIS_SPACE_CLI` replace the two (a
test's stand-ins).
"""

from __future__ import annotations

import json
import shlex
import subprocess
import threading
from pathlib import Path

import httpx

from surface.config import SURFACE, Config, token_for
from surface.pronis_env import env as read_env

SENSES_URL = "http://127.0.0.1:18702"
SPACE_PYTHON = "engine/.venv/bin/python"
SPACE_SCRIPT = "machine/system/space.py"
#: space.py stops `du` itself at 2 minutes and a cache's own cleaner at 15.
SCAN_TIMEOUT_S, CLEAN_TIMEOUT_S = 180, 960
#: One at a time: a second press while `du` or a cleaner runs would only slow the first.
_SPACE_BUSY = threading.Lock()


class HealthError(Exception):
    """Why there is nothing to show; the message is drawn in the panel."""


def ask(config: Config, path: str = "", body: dict | None = None) -> dict:
    """The panel's whole view, after `body`'s change when there is one."""
    url = f"{read_env('PRONIS_SENSES_URL', SENSES_URL)}/v1/senses/health{path}"
    headers = {"x-pronis-token": token_for(config.tokens, SURFACE)}
    try:
        answer = (httpx.get(url, headers=headers, timeout=10) if body is None
                  else httpx.post(url, headers=headers, json=body, timeout=10))
    except httpx.HTTPError as exc:
        raise HealthError("Desktop senses does not answer. Its service is pronis-senses.") from exc
    if answer.status_code == 404:
        raise HealthError("Desktop senses on this computer is older than this panel. "
                          "Update Pronis, then restart pronis-senses.")
    try:
        value = answer.json()
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise HealthError(f"Desktop senses gave an answer that cannot be read ({answer.status_code})")
    if answer.status_code != 200:
        raise HealthError(str(value.get("error") or f"refused ({answer.status_code})"))
    return value


def space(cache: str | None = None) -> dict:
    """What takes the space, or with `cache` that one cleaned by its own tool. space.py holds
    the list of what may be cleaned and refuses any other name."""
    argv = shlex.split(read_env("PRONIS_SPACE_CLI", ""))
    if not argv:
        base = Path(__file__).resolve().parents[3]
        argv = [str(base / SPACE_PYTHON), str(base / SPACE_SCRIPT)]
    argv += ["--json", *([f"--clean={cache}"] if cache else [])]
    if not _SPACE_BUSY.acquire(blocking=False):
        raise HealthError("The disk is already being looked through or cleaned.")
    try:
        done = subprocess.run(  # noqa: S603
            argv, capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL,
            timeout=CLEAN_TIMEOUT_S if cache else SCAN_TIMEOUT_S)
        value = json.loads(done.stdout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HealthError(f"The disk could not be looked through: {exc}") from exc
    except ValueError as exc:
        raise HealthError("The disk could not be looked through: "
                          + (done.stderr.strip()[-300:] or f"exit {done.returncode}")) from exc
    finally:
        _SPACE_BUSY.release()
    if not isinstance(value, dict) or "error" in value:
        raise HealthError(str(value.get("error") if isinstance(value, dict) else value))
    return value
