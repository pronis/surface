"""The Local model panel's clearance section: which kinds of work each model may take, the
coding rate measured for it, and the benches queued to measure more (hai_surface/clearance.py).

Every kind is the cockpit's alone: a switch changes where hai-context routes work, and a queue
starts a run on a model box, so a terminal's child holding the surface token must not send one.
Each answers `clearance.state`, the whole state read back after the act.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

from hai_surface import clearance
from hai_surface.handlers import COCKPIT_ONLY, handles

if TYPE_CHECKING:
    from hai_surface.gateway import _Client

NAME = "clearance.state"


def _listed(message: dict) -> list[str]:
    """The models the page lists (its model picker's), validated before any tool sees one."""
    return clearance.model_ids(message.get("models") or [])


async def _answer(gw, connection: ServerConnection, produce) -> None:
    gw._background(gw.private_async(connection, NAME, produce))


@handles("clearance", principal=COCKPIT_ONLY)
async def on_clearance(gw, connection: ServerConnection, client: _Client, message: dict) -> None:
    async def read() -> dict:
        return await clearance.answer(_listed(message))
    await _answer(gw, connection, read)


@handles("clearance.set", principal=COCKPIT_ONLY)
async def on_clearance_set(gw, connection: ServerConnection, client: _Client, message: dict) -> None:
    async def write() -> dict:
        return await clearance.set_kinds(_listed(message), clearance.model_id(message.get("model")),
                                         clearance.kinds_of(message.get("kinds")))
    await _answer(gw, connection, write)


@handles("clearance.reset", principal=COCKPIT_ONLY)
async def on_clearance_reset(gw, connection: ServerConnection, client: _Client, message: dict) -> None:
    async def write() -> dict:
        return await clearance.reset(_listed(message), clearance.model_id(message.get("model")))
    await _answer(gw, connection, write)


@handles("clearance.cost", principal=COCKPIT_ONLY)
async def on_clearance_cost(gw, connection: ServerConnection, client: _Client, message: dict) -> None:
    async def read() -> dict:
        return await clearance.cost(_listed(message), message.get("bench"), message.get("tasks"))
    await _answer(gw, connection, read)


@handles("clearance.queue", principal=COCKPIT_ONLY)
async def on_clearance_queue(gw, connection: ServerConnection, client: _Client, message: dict) -> None:
    async def write() -> dict:
        return await clearance.queue(_listed(message), message.get("bench"), message.get("at"),
                                     message.get("box"), message.get("tasks"))
    await _answer(gw, connection, write)


@handles("clearance.cancel", principal=COCKPIT_ONLY)
async def on_clearance_cancel(gw, connection: ServerConnection, client: _Client, message: dict) -> None:
    async def write() -> dict:
        return await clearance.cancel(_listed(message), clearance.stamp_of(message.get("stamp")))
    await _answer(gw, connection, write)
