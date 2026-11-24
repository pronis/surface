"""The marketplace overlay: the addons a box can run, and switching them on and off."""

from __future__ import annotations

from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

from hai_surface import marketplace
from hai_surface.handlers import COCKPIT_ONLY, handles

if TYPE_CHECKING:
    from hai_surface.gateway import _Client


@handles("addons")
async def on_addons(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Private like the setup card: nothing happened, the asking page alone needs the rows.
    await gw.private_async(connection, "addons.read", marketplace.read)


@handles("addons.change", principal=COCKPIT_ONLY)
async def on_addons_change(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Enabling clones a repo and puts its jobs, panels and engine plugins on this box,
    # so the cockpit's own socket alone may ask, like the companions.
    await gw.private_async(connection, "addons.read",
                           lambda: marketplace.change(message.get("action"), message.get("ids")))


@handles("addons.doc")
async def on_addons_doc(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Read-only, like library.read: the reader opens it from the answer; the id picks a declared file, never a path.
    await gw.private_async(connection, "library.file", lambda: marketplace.doc(message.get("id")))


@handles("addons.run", principal=COCKPIT_ONLY)
async def on_addons_run(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The page polls while an apply runs; `log` asks for the output's tail too (the card's "Log" link) for the run `kind` names.
    await gw.private_async(connection, "addons.run", lambda: marketplace.run(message.get("kind", "addons"), message.get("log") is True))


@handles("companions.install", principal=COCKPIT_ONLY)
async def on_companions_install(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Installing downloads and unpacks software under the owner's home, so the cockpit's socket alone may ask,
    # like setup.companions. The answer is an addons.run answer, so the page's run handler takes it.
    await gw.private_async(connection, "addons.run",
                           lambda: marketplace.install_companion(message.get("id"), message.get("update") is True))


@handles("marketplace.intro", principal=COCKPIT_ONLY)
async def on_marketplace_intro(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The page asks once its setup check shows an installed box; the first ask on this box wins.
    await gw.private_async(connection, "marketplace.intro", marketplace.claim_intro)
