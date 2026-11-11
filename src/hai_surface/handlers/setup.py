"""The setup card: what install.sh finished and the owner's answers on it."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

from hai_surface import boxes, setup
from hai_surface.handlers import COCKPIT_ONLY, handles

if TYPE_CHECKING:
    from hai_surface.gateway import _Client


@handles("setup")
async def on_setup(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Has install.sh finished on this box — asked of hai-os's own check,
    # private like a layout: nothing happened, and every open client
    # asks for itself on connect anyway.
    gw._background(gw.private_async(connection, "setup.read", read_state))


@handles("setup.apply", principal=COCKPIT_ONLY)
async def on_setup_apply(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The engine-config keys the owner ticked on the setup card. It edits
    # the engine's config and restarts it, so only the cockpit's own
    # socket may ask — the same bar as a change to the agent's gate.
    await gw.private_async(connection, "setup.read",
                             lambda: apply_setup(gw, client, message.get("keys")))


@handles("setup.box_key", principal=COCKPIT_ONLY)
async def on_setup_box_key(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The API key of a box on the USB link, pasted on the setup card. It is a
    # credential, so the cockpit's socket alone may store one.
    await gw.private_async(connection, "setup.read",
                             lambda: save_box_key(message.get("name"), message.get("key")))


@handles("setup.messages", principal=COCKPIT_ONLY)
async def on_setup_messages(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The setup card's *Messages* answer (D.76): it decides whether this
    # box runs a server others can reach, so the cockpit's alone.
    await gw.private_async(connection, "setup.read",
                             lambda: choose_messages(gw, client, message.get("choice")))


@handles("setup.other", principal=COCKPIT_ONLY)
async def on_setup_other(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # "Do you already have a Matrix account?" (B11); the cockpit's alone, like the rest.
    await gw.private_async(connection, "setup.read",
                             lambda: choose_other(gw, client, message.get("choice")))


@handles("setup.companions", principal=COCKPIT_ONLY)
async def on_setup_companions(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The companion apps ticked on the setup card; installing them runs
    # downloads on this box, so the cockpit's alone, like the rest.
    await gw.private_async(connection, "setup.read",
                             lambda: choose_companions(gw, client, message.get("ids"),
                                                       add=message.get("add") is True))


async def read_state() -> dict:
    return await with_boxes(await setup.read())


async def with_boxes(state: dict) -> dict:
    """Every answer on the card carries the boxes `boxes.json` lists and whether each has its
    key, or the card would forget them on the next reply."""
    await boxes.refresh()
    if "error" not in state:
        state["boxes"] = await asyncio.to_thread(boxes.state)
    return state


async def save_box_key(name: object, key: object) -> dict:
    """Store a box's key and answer with the card's state again; a refused key rides along
    as `box_error`, so the card keeps its other rows with the reason beside them."""
    try:
        await asyncio.to_thread(boxes.save_key, name, key)
    except ValueError as exc:
        state = await read_state()
        state["box_error"] = str(exc)
        return state
    state = await read_state()
    state["box_saved"] = name
    return state


async def apply_setup(gw, client: _Client, ids: object) -> dict:
    return await with_boxes(await setup.apply(ids))


async def choose_messages(gw, client: _Client, value: object) -> dict:
    return await with_boxes(await setup.choose_messages(value))


async def choose_other(gw, client: _Client, value: object) -> dict:
    return await with_boxes(await setup.choose_other(value))


async def choose_companions(gw, client: _Client, value: object, *, add: bool = False) -> dict:
    return await with_boxes(await setup.choose_companions(value, add=add))
