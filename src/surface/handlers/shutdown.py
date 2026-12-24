"""Shutdown after the last activity, the stack's own stop, do not disturb and focus mode."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

from surface import pack_up, shutdown, stack
from surface.handlers import COCKPIT_ONLY, handles

if TYPE_CHECKING:
    from surface.gateway import _Client


@handles("shutdown")
async def on_shutdown(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    gw._background(gw.private(connection, "shutdown.read",
                              lambda: gw.shutdown.status(time.time())))


@handles("stack.down", principal=COCKPIT_ONLY)
async def on_stack_down(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "stack.down", lambda: stack_down(gw, client))


@handles("stack.refresh", principal=COCKPIT_ONLY)
async def on_stack_refresh(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private(connection, "stack.refresh", stack.refresh)


@handles("stack.check", principal=COCKPIT_ONLY)
async def on_stack_check(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Read-only, polled by the header so the button warns before it cuts work off; 1-2 s,
    # so in the background, or every poll held the page's next message that long.
    gw._background(gw.private(connection, "stack.check", stack.check))


@handles("shutdown.arm", "shutdown.cancel", principal=COCKPIT_ONLY)
async def on_shutdown_set(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    kind = message.get("type")
    await gw.private(connection, "shutdown.read",
                       lambda: gw.set_shutdown(client, kind == "shutdown.arm"))


@handles("shutdown.schedule", principal=COCKPIT_ONLY)
async def on_shutdown_schedule(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    def save() -> dict:
        shutdown.set_schedule(message.get("at"), message.get("wake"))
        return gw.shutdown.status(time.time())

    await gw.private(connection, "shutdown.read", save)


@handles("packup")
async def on_packup(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    gw._background(gw.private(connection, "packup.state", pack_up.read))


@handles("packup.set", principal=COCKPIT_ONLY)
async def on_packup_set(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Cockpit only: an agent holding the surface token must not lift its own evening stop.
    await gw.private(connection, "packup.state", lambda: pack_up.write(message.get("at")))


@handles("dnd.set", principal=COCKPIT_ONLY)
async def on_dnd_set(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(connection, "dnd.read",
                             lambda: gw.set_dnd(client, message.get("on")))


@handles("focus.set", principal=COCKPIT_ONLY)
async def on_focus_set(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(connection, "focus.read",
                             lambda: gw.set_focus(client, message.get("on")))


def stack_down(gw, client: _Client) -> dict:
    """Stop the whole interface (`pronis down`). The cockpit's principal only: an
    agent's token reaches this socket and must not be able to switch the composition off."""
    stack.down()
    return {"stopping": True}
