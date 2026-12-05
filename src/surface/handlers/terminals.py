"""The engine's `code` tool: a cockpit tab started from outside the cockpit page, and a
background lane run's result brought back into the talk that started it."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

from pronis_surface import chats
from pronis_surface.config import OMP
from pronis_surface.handlers import GATEWAY_OR_COCKPIT, handles
from pronis_surface.handlers import chat as chat_area
from pronis_surface.terminals import serve as terminal_serve
from pronis_surface.terminals.spawn import spawn
from pronis_surface.terminals.table import TerminalError, load_table

if TYPE_CHECKING:
    from pronis_surface.gateway import _Client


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


#: The most of a run's report a talk takes: the judges' verdicts can run long.
RUN_REPORT_CHARS = 4000
RUN_ID_CHARS = 64


@handles("code.started", principal=GATEWAY_OR_COCKPIT)
async def on_code_started(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    """The `code` tool started a lane run from inside a turn: its end goes to the live talk.
    An @jarvis turn running beside it makes the asking talk unknowable, and so does no turn
    at all; the run then reports on the desktop alone. The map lives in memory, so a surface
    restart during the run loses only the talk's copy of the report."""
    run = str(message.get("run") or "")[:RUN_ID_CHARS]
    if run and gw._turn is not None and not chats.jarvis_running():
        gw._code_talks[run] = gw._talk_id


@handles("code.ended", principal=GATEWAY_OR_COCKPIT)
async def on_code_ended(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    """A lane run's report, as an assistant message in the talk that started it."""
    run = str(message.get("run") or "")[:RUN_ID_CHARS]
    talk = gw._code_talks.pop(run, None)
    if talk is None:
        return
    title, body = str(message.get("title") or ""), str(message.get("body") or "")
    text = f"{title}.\n\n{body}".strip()[:RUN_REPORT_CHARS]
    await chat_area.say_in_talk(gw, talk, f"{chat_area.REPORT_PREFIX}{run}", text)
