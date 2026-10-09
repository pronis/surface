"""Notice the owner's new Matrix messages while no cockpit page is open.

The page is unloaded whenever the window closes, so the page alone cannot tell
the owner a message arrived. The gateway polls the Matrix server's
`GET /_matrix/client/v3/notifications` with the owner's token instead and raises
a HAI notice per new unread message. It never calls `/sync` with that token: a
sync would consume the to-device messages (room keys) the page's encryption
needs. An encrypted message arrives as `m.room.encrypted`; its text stays
unreadable here, so the notice says only who wrote.

Contract (the cockpit page relies on exactly this):
- Cockpit principal only: `{"type":"matrix.unread","count":N}` is sent to a
  cockpit socket on connect (only while N>0, so a page assumes 0) and again
  whenever N changes. N counts the owner's unread `m.room.message` /
  `m.room.encrypted` notifications from other people; it falls to 0 once the
  page sends a read receipt. It is not an AG-UI event and is never logged.
- A notice (app "Messages", summary = the sender's localpart, body "New message")
  is raised once per message. The first poll after a start only sets the
  watermark, so a restart does not replay old notices.
Settings, read when called: `HAI_MATRIX_POLL_S` (default 15), plus
`matrix_tunnel`'s `HAI_MATRIX_URL` and `HAI_MATRIX_CREDENTIALS`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx

from hai_surface.matrix_tunnel import PREFIX, _read

log = logging.getLogger("hai_surface.matrix_notify")

KINDS = ("m.room.message", "m.room.encrypted")


@dataclass
class State:
    # shortcut: ts only, two messages in the same millisecond as the watermark are
    # not told apart; upgrade to an event-id set if that is ever seen.
    watermark: int | None = None


def step(state: State, owner: str, response: dict) -> tuple[list[str], int]:
    """The senders to announce (oldest first) and the unread count, advancing `state`."""
    items = response.get("notifications") or []
    unread = [n for n in items
              if not n.get("read") and (n.get("event") or {}).get("type") in KINDS
              and (n["event"].get("sender") or "") != owner]
    first = state.watermark is None
    mark = state.watermark or 0
    fresh = [] if first else sorted((n for n in unread if n.get("ts", 0) > mark),
                                    key=lambda n: n.get("ts", 0))
    state.watermark = max([mark] + [n.get("ts", 0) for n in items])
    return [n["event"]["sender"] for n in fresh], len(unread)


def localpart(user_id: str) -> str:
    return user_id.lstrip("@").split(":")[0] or user_id


async def run(on_message: Callable[[str], Awaitable[None]],
              on_count: Callable[[int], Awaitable[None]]) -> None:
    state, owner = State(), ""
    while True:
        await asyncio.sleep(float(os.environ.get("HAI_MATRIX_POLL_S") or 15))
        token = _read("matrix-owner-token")
        if not token:
            continue
        base = (os.environ.get("HAI_MATRIX_URL") or "http://127.0.0.1:18707").rstrip("/")
        headers = {"Authorization": f"Bearer {token}"}
        try:
            async with httpx.AsyncClient(timeout=10.0, headers=headers) as http:
                if not owner:
                    who = await http.get(f"{base}{PREFIX}v3/account/whoami")
                    owner = who.json().get("user_id", "") if who.status_code == 200 else ""
                if not owner:
                    continue
                got = await http.get(f"{base}{PREFIX}v3/notifications", params={"limit": 50})
            if got.status_code != 200:
                continue
            senders, count = step(state, owner, got.json())
        except (httpx.HTTPError, ValueError, AttributeError):
            continue  # server down or a reply we cannot read: quiet until the next tick
        for sender in senders:
            await on_message(localpart(sender))
        await on_count(count)
