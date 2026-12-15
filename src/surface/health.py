"""The Desktop senses panel's data: this computer's checks and alerts, from senses' door, and
the list of what takes the disk space, from the composition's `machine/system/space.py`.

senses keeps the checks, their history and the alerts; nothing is stored here. What is added
here is the Claude Code tab that uses the most memory or processor while an alert about it
stands, and the message for that tab: fixed words and one figure. A program's name or a path
never enters it, since whoever chose the name would be writing to the agent.
`PRONIS_SENSES_URL` and `PRONIS_SPACE_CLI` replace the two (a test's stand-ins).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import subprocess
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx

from surface import statefile
from surface.config import SURFACE, Config, token_for
from surface.name import NAME
from surface.pronis_env import env as read_env
from surface.terminals import tmux, usage
from surface.terminals.table import TerminalError

logger = logging.getLogger(__name__)

SENSES_URL = "http://127.0.0.1:18702"
SPACE_PYTHON = "engine/.venv/bin/python"
SPACE_SCRIPT = "machine/system/space.py"
#: space.py stops `du` itself at 2 minutes and a cache's own cleaner at 15.
SCAN_TIMEOUT_S, CLEAN_TIMEOUT_S = 180, 960
#: One at a time: a second press while `du` or a cleaner runs would only slow the first.
_SPACE_BUSY = threading.Lock()

#: The runner's notices carry this and the alert's key (senses' adapters/machine.py).
NOTICE_KEY = "health:"
CRITICAL = 2
#: A tab is sent a message by itself at most this often, and the alerts are looked at this often.
TELL_AGAIN_S, LOOK_S = 1800.0, 30.0
#: With every switch off there is nothing to send: only a switch set outside the panel waits this long.
IDLE_S = 300.0
_THEN = "Pause or reduce your test runs and other heavy commands, then say what you stopped."
MESSAGE = {
    "memory": f"Memory on this computer is running out and this session uses {{uses}}. {_THEN}",
    "cpu": f"This computer's processor is running hot and this session uses {{uses}}. {_THEN}",
}


class HealthError(Exception):
    """Why there is nothing to show; the message is drawn in the panel."""


def ask(config: Config, path: str = "", body: dict | None = None) -> dict:
    """The panel's whole view, after `body`'s change when there is one."""
    global _next_look
    url = f"{read_env('PRONIS_SENSES_URL', SENSES_URL)}/v1/senses/health{path}"
    headers = {"x-pronis-token": token_for(config.tokens, SURFACE)}
    try:
        answer = (httpx.get(url, headers=headers, timeout=10) if body is None
                  else httpx.post(url, headers=headers, json=body, timeout=10))
    except httpx.HTTPError as exc:
        raise HealthError("Desktop senses does not answer. Its service is pronis-senses.") from exc
    finally:
        if body is not None:  # the change may be the switch that `look` waits for
            _next_look = 0.0
    if answer.status_code == 404:
        raise HealthError("Desktop senses on this computer is older than this panel. "
                          f"Update {NAME}, then restart pronis-senses.")
    try:
        value = answer.json()
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise HealthError(f"Desktop senses gave an answer that cannot be read ({answer.status_code})")
    if answer.status_code != 200:
        raise HealthError(str(value.get("error") or f"refused ({answer.status_code})"))
    return value


def uses(kind: str, amount: float) -> str:
    return (f"{amount / 1e9:.1f} GB of memory" if kind == "memory"
            else f"{amount:.1f} of its {os.cpu_count()} processor cores")


def at_fault(view: dict, check: str) -> dict | None:
    """The Claude Code tab that uses the most of what `check` watches, and what: None for a
    check no tab can cause, when none uses enough to be the cause, and when tmux does not answer,
    as it may not on a computer out of memory: the alert matters more than the tab."""
    kind = next((c.get("blames") for c in view["checks"] if c["id"] == check), None)
    if kind not in MESSAGE:
        return None
    try:
        worst = usage.heaviest(kind)
    except TerminalError as exc:
        logger.warning("health: no tab looked up for %s: %s", check, exc)
        return None
    return {"tab": worst[0], "uses": uses(kind, worst[1])} if worst else None


def ask_with_tabs(config: Config, path: str = "", body: dict | None = None) -> dict:
    """`ask`, with `session` on each alert standing now that a tab is the likely cause of."""
    view = ask(config, path, body)
    found: dict[str, dict | None] = {}
    for alert in view["alerts"] if view.get("running") else ():
        if alert["state"] != "resolved":
            check = alert["check"]
            if check not in found:
                found[check] = at_fault(view, check)
            if found[check]:
                alert["session"] = found[check]
    return view


def notice_tab(config: Config, key: str) -> dict | None:
    """The tab a notice about this computer is about. It goes by the check, not the alert:
    the runner sends the notice before it has written the alert down. The notice itself
    never waits on a problem here."""
    check = key.removeprefix(NOTICE_KEY).split(":")[0].split(".")[0]
    try:
        return at_fault(ask(config), check)
    except (HealthError, KeyError, OSError) as exc:
        logger.warning("health: no tab looked up for %s: %s", key, exc)
        return None


async def type_message(config: Config, key: object, tab: object) -> dict:
    """The message for `tab`, typed into its box and left for the person to send. Asked again
    here: what the page shows can be minutes old."""
    def message() -> str:
        view = ask(config)
        alert = next((a for a in view["alerts"] if a["key"] == key and a["state"] != "resolved"), None)
        if alert is None:
            raise HealthError("That alert is over, so nothing was typed.")
        kind = next((c.get("blames") for c in view["checks"] if c["id"] == alert["check"]), None)
        amount = usage.used(kind).get(tab) if kind in MESSAGE else None
        if amount is None:
            raise HealthError(f"{tab} is closed, so nothing was typed.")
        return MESSAGE[kind].format(uses=uses(kind, amount))

    text = await asyncio.to_thread(message)
    if not await tmux.type_claude(str(tab), text):
        raise HealthError(f"Nothing was typed: {tab} has a question open, or text of yours in its box.")
    return {"key": key, "tab": tab}


async def tell_tabs(config: Config, told: dict[str, float],
                    announce: Callable[..., Awaitable[None]]) -> bool:
    """Send the tab at fault its message, for the checks the person switched that on for: only
    while the alert is critical and not silenced, and each tab at most every half hour.
    `told` is when each tab last got one, by the wall clock. False when every switch is off."""
    try:
        view = await asyncio.to_thread(ask, config)
        kinds = {c["id"]: c.get("blames") for c in view["checks"] if c.get("tell") is True}
        for alert in view["alerts"] if view.get("running") else ():
            if alert["check"] not in kinds or alert["state"] != "open" or alert["level"] != CRITICAL:
                continue
            fault = await asyncio.to_thread(at_fault, view, alert["check"])
            if not fault or time.time() - told.get(fault["tab"], float("-inf")) < TELL_AGAIN_S:
                continue
            text = MESSAGE[kinds[alert["check"]]].format(uses=fault["uses"])
            if await tmux.submit_claude(fault["tab"], text):
                told[fault["tab"]] = time.time()
                await announce(f"Asked {fault['tab']} to slow down", f"{alert['title']}. Sent: {text}",
                               terminal=fault["tab"])
        return bool(kinds)
    except HealthError as exc:  # senses off or not installed: the panel says so when it is opened
        logger.debug("health: %s", exc)
        return True


#: When each tab was last sent its message, also in `told_path`: neither a crash of `watch` nor a
#: restart of the gateway makes a tab hear it twice.
_TOLD: dict[str, float] = {}
_next_look = 0.0


def told_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "pronis" / "health-told.json"


def _told_before() -> dict[str, float]:
    try:
        kept = statefile.read_json(told_path(), {})
        return {str(tab): float(at) for tab, at in kept.items()}
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        logger.warning("health: who was told is not known: %s", exc)
        return {}


async def look(config: Config, announce: Callable[..., Awaitable[None]]) -> None:
    global _next_look
    if time.monotonic() < _next_look:
        return
    if not _TOLD:
        _TOLD.update(_told_before())
    before = dict(_TOLD)
    _next_look = time.monotonic() + IDLE_S  # set first: a change made meanwhile puts it back to 0
    wanted = True  # as far as a look that fails can tell
    try:
        wanted = await tell_tabs(config, _TOLD, announce)
    finally:
        if wanted:
            _next_look = 0.0
        if before != _TOLD:
            try:
                statefile.write_json(told_path(), _TOLD)
            except OSError as exc:
                logger.warning("health: who was told is not written: %s", exc)


async def watch(gw) -> None:
    while True:
        await asyncio.sleep(LOOK_S)
        await look(gw.config, gw._announce)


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
