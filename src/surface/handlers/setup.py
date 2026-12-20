"""The setup card: what install.sh finished and the owner's answers on it."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

from surface import boxes, marketplace, setup, web_door
from surface.handlers import COCKPIT_ONLY, handles

if TYPE_CHECKING:
    from surface.gateway import _Client


@handles("setup")
async def on_setup(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Has install.sh finished on this box — asked of the composition's own check,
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


@handles("setup.companions", principal=COCKPIT_ONLY)
async def on_setup_companions(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The companion apps ticked on the setup card; installing them runs
    # downloads on this box, so the cockpit's alone, like the rest.
    await gw.private_async(connection, "setup.read", lambda: _companions(gw, client, message))


@handles("setup.auto_update", principal=COCKPIT_ONLY)
async def on_setup_auto_update(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The card's "Update automatically" tick. It lets code reach this box with no one
    # pressing anything, so only the cockpit's own socket may turn it on.
    await gw.private_async(connection, "setup.read",
                             lambda: _auto_update(message.get("on")))


async def _auto_update(value: object) -> dict:
    return await with_boxes(await setup.auto_update(value))


async def _companions(gw, client, message: dict) -> dict:
    state = await choose_companions(gw, client, message.get("ids"), add=message.get("add") is True)
    # The install always runs here in the background (marketplace.py), never in a terminal tab.
    # The Marketplace follows it through its own run line; the setup card is told what was chosen
    # (`companions_chosen`) and follows the same run on its note line (cockpit/setup.js).
    if "companions_chosen" in state:
        marketplace.start_run("companions")
        if message.get("background") is True:
            del state["companions_chosen"]
    return state


async def read_state() -> dict:
    return await with_boxes(await setup.read())


async def with_boxes(state: dict) -> dict:
    """Every answer on the card carries the boxes `boxes.json` lists and whether each has its
    key, or the card would forget them on the next reply."""
    await boxes.refresh()
    if "error" not in state:
        state["boxes"] = await asyncio.to_thread(boxes.state)
    return await with_web(state)


async def with_web(state: dict) -> dict:
    """A browser site saved but not applied is a short step, so the card offers Run setup: only
    install.sh starts it, and a web.json written by hand or in the Sharing panel changes no commit
    the check would see."""
    if "steps" not in state or (await web_door.view())["status"] != "pending":
        return state
    state["steps"] = [*state["steps"], {
        "id": "web", "label": "browser site", "ok": False, "missing": ["the saved settings"],
        "detail": "its settings changed since setup last ran: Run setup to apply them",
        "blocking": True, "fix": "machine/install/install.sh"}]
    state["done"] = False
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


async def choose_companions(gw, client: _Client, value: object, *, add: bool = False) -> dict:
    return await with_boxes(await setup.choose_companions(value, add=add))
