"""The Desktop senses panel: this computer's checks, its alerts and its disk space."""

from __future__ import annotations

from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

from surface import health
from surface.handlers import COCKPIT_ONLY, handles

if TYPE_CHECKING:
    from surface.gateway import _Client


@handles("health.read", principal=COCKPIT_ONLY)
async def on_health(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    gw._background(gw.private(connection, "health.state", lambda: health.ask_with_tabs(gw.config)))


@handles("health.set", "health.act", principal=COCKPIT_ONLY)
async def on_health_change(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The cockpit page only: an agent's `surface` token opens this socket too, and it must not
    # silence an alert about itself from here.
    path = "/settings" if message.get("type") == "health.set" else "/alerts"
    asked = {k: v for k, v in message.items() if k != "type"}
    await gw.private(connection, "health.saved", lambda: health.ask_with_tabs(gw.config, path, asked))


@handles("health.tell", principal=COCKPIT_ONLY)
async def on_health_tell(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Keys into a tab are the person's hands: the page only, never an agent's `surface` token.
    key, tab = message.get("key"), message.get("tab")
    await gw.private_async(connection, "health.told", lambda: _told(gw, key, tab))


async def _told(gw, key: object, tab: object) -> dict:
    try:
        return await health.type_message(gw.config, key, tab)
    except health.HealthError as exc:
        return {"key": key, "tab": tab, "error": str(exc)}


@handles("health.space", principal=COCKPIT_ONLY)
async def on_health_space(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # In the background, like the clean: looking through a disk takes 20 s or more, and the
    # page's next messages wait behind a handler that is awaited.
    gw._background(gw.private(connection, "health.space", health.space))


@handles("health.clean", principal=COCKPIT_ONLY)
async def on_health_clean(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    def clean() -> dict:
        cache = message.get("cache")
        if not isinstance(cache, str) or not cache:
            raise health.HealthError("name the cache to clean")
        return health.space(cache)

    gw._background(gw.private(connection, "health.cleaned", clean))
