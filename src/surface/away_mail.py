"""An approval left waiting while the owner is away from the desk: one call to his own command.

The cockpit and the phone's Talk page show a pending approval only to someone looking at them,
and Android suspends a backgrounded app. So an approval still pending `WAIT_S` after it
appeared, while the desk has had no input for `away_after_s` (`desk_idle`), runs the command named in
`$XDG_CONFIG_HOME/pronis/away.toml`, once per approval id:

    approval_command = ["/path/to/notify-mail.sh"]
    away_after_s = 600   # optional; AWAY_S when absent

Away is ten minutes without input, not the desk clock's one: someone reading the cockpit or a
page touches nothing for minutes, and a 60 s verdict mailed him while he sat there (2026-11-13).

Its argv gets a subject and a body naming the tool and the agent, never the call's arguments.
Absent or unreadable file, or no key: off, the default on every box; the file is read on every
pass, so an edit takes effect within `POLL_S`. Which ids were sent is kept in a state file, so
a gateway restart (git_sync restarts it on every commit) does not send one twice.

Each pass also writes that away verdict to `$XDG_RUNTIME_DIR/pronis/desk.json`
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

from surface import desk_idle, statefile, terminal
from surface.name import NAME

logger = logging.getLogger(__name__)

WAIT_S = 60
AWAY_S = 600
POLL_S = 10.0
RUN_TIMEOUT_S = 60


def config_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "pronis" / "away.toml"


def sent_path() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser() / "pronis" / "away-mailed.json"


def desk_path() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") / "pronis" / "desk.json"


def _config() -> dict:
    try:
        return tomllib.loads(config_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("away.toml unreadable, approval mail stays off: %s", type(exc).__name__)
        return {}


def away_after_s() -> float:
    value = _config().get("away_after_s", AWAY_S)
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
    return float(value) if ok else AWAY_S


def away(idle_for: float | None, after_s: float) -> bool | None:
    """True once the desk has had no input for `after_s`; None while the clock is unknown."""
    return None if idle_for is None else idle_for >= after_s


def command() -> list[str] | None:
    """The owner's command as an argv list, or None for off."""
    argv = _config().get("approval_command")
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
    subject = f"{NAME} approval waiting: {tool}"[:80]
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
        now = time.time()
        idle = away(desk.idle_for(now), away_after_s())
        publish(idle, now)
        argv = command()
        # Read on the loop, which is what writes the rows; only the command runs on a thread.
        waiting = pending(gw.state.state.get("activity", {}))
        await asyncio.to_thread(w.step, waiting, idle, now, argv)
        await asyncio.sleep(POLL_S)
