"""An approval left waiting while the owner is away from the desk: one call to his own command.

The cockpit and the phone's Talk page show a pending approval only to someone looking at them,
and Android suspends a backgrounded app. So an approval still pending `WAIT_S` after it
appeared, while the compositor says the desk is idle (`desk_idle`), runs the command named in
`$XDG_CONFIG_HOME/hai/away.toml`, once per approval id:

    approval_command = ["/path/to/notify-mail.sh"]

Its argv gets a subject and a body naming the tool and the agent, never the call's arguments.
Absent or unreadable file, or no key: off, the default on every box; the file is read on every
pass, so an edit takes effect within `POLL_S`. Which ids were sent is kept in a state file, so
a gateway restart (git_sync restarts it on every commit) does not send one twice.

Each pass also writes the desk's verdict to `$XDG_RUNTIME_DIR/hai/desk.json`
(`{"idle": true|false|null, "at": <unix time>}`), so a process outside the gateway (the Claude
Code notify hook) reads the same idle clock instead of keeping its own; a reader treats an `at`
older than a minute as unknown, since the gateway may be down.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
import tomllib
from pathlib import Path

from hai_surface import desk_idle, statefile, terminal

logger = logging.getLogger(__name__)

WAIT_S = 60
POLL_S = 10.0
RUN_TIMEOUT_S = 60


def config_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "hai" / "away.toml"


def sent_path() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser() / "hai" / "away-mailed.json"


def desk_path() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") / "hai" / "desk.json"


def command() -> list[str] | None:
    """The owner's command as an argv list, or None for off."""
    try:
        raw = tomllib.loads(config_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("away.toml unreadable, approval mail stays off: %s", type(exc).__name__)
        return None
    argv = raw.get("approval_command")
    if not (isinstance(argv, list) and argv and all(isinstance(a, str) and a for a in argv)):
        return None
    return [str(Path(argv[0]).expanduser()), *argv[1:]]


def pending(activity: dict) -> dict[str, tuple[str, str]]:
    """Pending approval id -> (tool, agent), from the gateway's activity rows."""
    out = {}
    for key, row in activity.items():
        if not (isinstance(row, dict) and row.get("activityType") == "approval"):
            continue
        if row.get("status", "pending") != "pending":
            continue
        payload = row.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        tool = payload.get("tool") or row.get("tool") or row.get("action") or "an action"
        agent = payload.get("agent") or row.get("agent_name") or row.get("agent") or ""
        out[str(key).removeprefix("approval-")] = (str(tool), str(agent))
    return out


def message(tool: str, agent: str) -> tuple[str, str]:
    subject = f"HAI approval waiting: {tool}"[:80]
    who = f" from {agent}" if agent else ""
    body = f"{tool}{who} waits for your answer in the cockpit or on the phone's Talk page."
    return subject, body


class Watch:
    """First-seen times across passes; `step` is one pass over `pending()`'s rows."""

    def __init__(self, run=None) -> None:
        self.seen: dict[str, float] = {}
        self.run = run or _run

    def step(self, waiting: dict, idle: bool | None, now: float, argv: list[str] | None) -> list[str]:
        self.seen = {i: self.seen.get(i, now) for i in waiting}
        if argv is None or idle is not True:
            return []
        try:
            sent = set(statefile.read_json(sent_path(), []) or [])
        except (OSError, ValueError):
            sent = set()
        due = [i for i in waiting if i not in sent and now - self.seen[i] >= WAIT_S]
        for approval_id in due:
            self.run([*argv, *message(*waiting[approval_id])])
        if due or sent - waiting.keys():
            statefile.write_json(sent_path(), sorted((sent & waiting.keys()) | set(due)))
        return due


def _run(argv: list[str]) -> None:
    try:
        done = subprocess.run(argv, capture_output=True, timeout=RUN_TIMEOUT_S, check=False)
        logger.info("away mail: approval command exited %s", done.returncode)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("away mail: approval command failed: %s", type(exc).__name__)


def publish(idle: bool | None, now: float) -> None:
    try:
        statefile.write_json(desk_path(), {"idle": idle, "at": now})
    except OSError as exc:
        logger.debug("away mail: desk state not written: %s", exc)


async def watch(gw) -> None:
    desk = desk_idle.shared(terminal._desktop_env)
    w = Watch()
    while True:
        in_use = desk.in_use()
        idle = None if in_use is None else not in_use
        now = time.time()
        publish(idle, now)
        argv = command()
        # Read on the loop, which is what writes the rows; only the command runs on a thread.
        waiting = pending(gw.state.state.get("activity", {}))
        await asyncio.to_thread(w.step, waiting, idle, now, argv)
        await asyncio.sleep(POLL_S)
