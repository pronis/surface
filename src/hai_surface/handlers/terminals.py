"""Starting a cockpit tab from outside the cockpit page: the engine's `code` tool."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

from hai_surface.config import OMP
from hai_surface.handlers import GATEWAY_OR_COCKPIT, handles
from hai_surface.terminals import serve as terminal_serve
from hai_surface.terminals.spawn import spawn
from hai_surface.terminals.table import TerminalError, load_table

if TYPE_CHECKING:
    from hai_surface.gateway import _Client


@handles("terminal.spawn", principal=GATEWAY_OR_COCKPIT)
async def on_terminal_spawn(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    """The engine's plugin (the `gateway` principal) or the cockpit asks for a tab
    working on a task; the owner's approval happens in the engine before it asks.
    The table is read per call, as a click's is, and the answer goes to this
    connection alone, as a bare frame: it is no event for the log or any other page."""
    try:
        table = load_table()
    except TerminalError as exc:
        await connection.send(json.dumps({"spawn_error": str(exc), "allowed": []}))
        return
    reply = spawn(
        table, message.get("launcher"), message.get("cwd"), message.get("task"),
        token=gw.config.tokens.get(OMP, ""), dream_toml=gw.config.dream_toml,
        on_launch=gw.log_launch,
    )
    await connection.send(json.dumps(reply))
    if "spawned" in reply:
        await terminal_serve._broadcast_sessions(table)
