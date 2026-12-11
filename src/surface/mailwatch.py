"""New mail in the dashboard's own accounts: an Activity line for each.

The accounts are the engine's (`/v1/mail/recent`, connected over IMAP from the
mail panel or the engine's Data Sources page). Every `PRONIS_MAIL_CHECK_MIN`
minutes (default 5, read on every pass) the gateway asks for them as the
cockpit does, whether or not a cockpit is open, and announces each unread
message the previous check did not hold: quiet, marked as the dashboard's own
mail (`Gateway._announce(mail=True)`), its double-click opening the mail panel.
A check longer apart than `sources.MAIL_TTL_S` is a fresh read; the Morning page
reuses whichever answer is newest, so the two never log in twice.

What each account held is kept in a state file, so a gateway restart (git_sync
restarts it on every commit) neither forgets the inbox nor misses what arrived
meanwhile. An account the file does not name is only learned on its first read.

shortcut: this polls, as a mail client does when its server push is off; the
engine holding an IMAP IDLE connection per account would announce within
seconds. Upgrade when the engine's connector can IDLE.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import httpx

from surface.pronis_env import env as read_env

from . import morning, sources, statefile

logger = logging.getLogger(__name__)

CHECK_ENV, CHECK_MIN = "PRONIS_MAIL_CHECK_MIN", 5


def state_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "pronis" / "mail-seen.json"


def _minutes() -> int:
    try:
        value = int(read_env(CHECK_ENV, "").strip() or CHECK_MIN)
    except ValueError:
        logger.warning("mailwatch: %s is not a whole number of minutes; using %s",
                       CHECK_ENV, CHECK_MIN)
        return CHECK_MIN
    return max(value, 1)


def _load() -> dict[str, set[tuple]]:
    kept = statefile.read_json(state_path(), {})
    if not isinstance(kept, dict):
        raise ValueError(f"{state_path()} is not an object")
    return {str(a): {tuple(k) for k in keys} for a, keys in kept.items() if isinstance(keys, list)}


async def once(gw) -> int:
    """One check: announce what arrived since the last. Returns how many."""
    engine = await asyncio.to_thread(sources.engine_mail, gw.config)
    known = _load()
    before = {a: set(k) for a, k in known.items()}
    found = morning.arrived(engine, known)
    for mail in found:
        await gw._announce(mail["from"] or "New mail", mail["subject"] or "(no subject)",
                           app_name=mail["account"], quiet=True, mail=True,
                           opens={"surface": "mail"})
    if known != before:
        statefile.write_json(state_path(), {a: sorted(k) for a, k in known.items()})
    return len(found)


async def watch(gw) -> None:
    while True:
        try:
            await once(gw)
        except (httpx.HTTPError, RuntimeError, OSError, ValueError) as exc:
            # The engine down or refusing this round: the next one asks again.
            logger.warning("mailwatch: check failed: %s", exc)
        await asyncio.sleep(_minutes() * 60)
