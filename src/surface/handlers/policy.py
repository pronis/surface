"""The cockpit's own numbers: the trust dial, the caps, the subscription limit, the agent gate."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

from surface import caps, dial, privacy, sources, subscription
from surface.handlers import COCKPIT_ONLY, handles

if TYPE_CHECKING:
    from surface.gateway import _Client

logger = logging.getLogger(__name__)
#: context answering after a restart: about two seconds here, so 15 s is ample.
PRIVACY_READ_TRIES, PRIVACY_READ_EVERY_S = 30, 0.5
#: Two cockpit sockets pressing at once switch one after the other, never both restarting.
_PRIVACY_SWITCH = asyncio.Lock()


@handles("dial", principal=COCKPIT_ONLY)
async def on_dial(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The owner's own trust level, not an event: like a layout save,
    # answered only to the client that clicked it. `sources.read_dial`
    # picks the new value up on its next poll and republishes it as
    # `/budget`'s `dial` field the way every other dial change already
    # reaches the panel; nothing here broadcasts it directly.
    await gw.private_async(
        connection, "dial.saved",
        lambda: turn_dial(gw, client, message.get("dial")),
    )
    # Unconditional, and off the file rather than off the message: a
    # refused click republishes the dial that is still on disk, which
    # is the truth either way.
    await republish_budget(gw)


@handles("cap", principal=COCKPIT_ONLY)
async def on_cap(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # One of the three caps of the level that is lit — what he may
    # spend per task, per day, per month. Written into `dream.toml` so
    # the dream tick reads the same number, and published where
    # context reads it so the next escalation is judged against it.
    # `null` clears it back to the level's preset.
    await gw.private(
        connection, "cap.saved",
        lambda: {
            "field": message.get("field"),
            "usd": _set_cap(gw, client, message.get("field"), message.get("usd")),
        },
    )
    await republish_budget(gw)


@handles("subscription.limit", principal=COCKPIT_ONLY)
async def on_subscription_limit(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # The usage limit on subscription chat (subscription.py), a number of his
    # own like a cap, so the cockpit's alone.
    await gw.private(
        connection, "subscription.saved",
        lambda: {"limit_percent": gw._set_subscription_limit(
            client, message.get("percent"))},
    )
    await republish_budget(gw)


@handles("privacy.set", principal=COCKPIT_ONLY)
async def on_privacy(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Privacy mode (privacy.py): written where context's unit reads it, then the unit
    # restarted, since the proxy reads it only at start. The answer waits for the restart;
    # the budget behind it re-reads the ledger, so the lit position is what the running
    # proxy applies, never the click.
    async with _PRIVACY_SWITCH:
        await gw.private(connection, "privacy.saved",
                         lambda: {"mode": privacy.switch(message.get("mode"))})
        # systemctl returns once the unit is started, not once it listens: ask until it answers.
        cloud = None
        for _ in range(PRIVACY_READ_TRIES):
            try:
                cloud = await sources.cloud_mode(gw.config)
                break
            except Exception as exc:  # noqa: BLE001 - a proxy still starting shows on the next poll
                logger.debug("ledger not readable yet after the privacy switch (%s)", exc)
                await asyncio.sleep(PRIVACY_READ_EVERY_S)
        await republish_budget(gw, cloud=cloud)


@handles("policy")
async def on_policy(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # What the metered coding agent's tool calls are judged against —
    # read for the client that asked, like a layout, never broadcast.
    gw._background(gw.private_async(connection, "policy.read",
                                    lambda: sources.read_policy(gw.config)))


@handles("policy.rule", "policy.bar", principal=COCKPIT_ONLY)
async def on_policy_write(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    kind = message.get("type")
    await gw.private_async(connection, "policy.read",
                             lambda: write_policy(gw, client, kind, message))


async def turn_dial(gw, client: _Client, value: object) -> dict:
    """Write the dial and its caps, then set the engine's four bars to its own.

    The cockpit's principal only, the same bar as `policy.bar`: the dial
    now loosens what the agents may run, and the metered terminal's child
    holds the surface token and can open this socket too.

    The dial is written first and stays written when a bar is refused: the
    answer then names each context the engine kept, so the panel says the
    turn was half done instead of reading as a click that did nothing.
    An engine older than the `sandboxed` context refuses that one bar.
    """
    written = await asyncio.to_thread(_set_dial, gw, value)
    kept = []
    for context, bar in dial.BARS[written].items():
        try:
            await sources.write_policy(gw.config, "bar", {"context": context, "bar": bar})
        except Exception as exc:  # noqa: BLE001 - one refused bar must not hide the others
            kept.append(f"{context} ({exc})")
    if kept:
        return {"dial": written,
                "error": f"{written} set, but the engine kept its bar for " + "; ".join(kept)}
    return {"dial": written, "bars": dial.BARS[written]}


def _set_dial(gw, value: object) -> str:
    """Write the level, then publish its caps where the proxy reads them.

    In that order and in one step: a level whose money did not move with it
    is a dial that only half-turned, and context would keep judging
    escalations against the level he just left.
    """
    written = dial.write(gw.config.dream_toml, value)
    _publish_caps(gw, written)
    return written


def _set_cap(gw, client: _Client, field: object, value: object) -> float | None:
    """Set (or clear) one cap of the lit level, then publish the three.

    The cockpit's principal only: a cap raised by the agent's own token is
    money the agent granted itself.
    """
    lit = sources.read_dial(gw.config.dream_toml)
    if lit is None:
        raise caps.CapError(f"no dial set in {gw.config.dream_toml}")
    if not isinstance(field, str):
        raise caps.CapError(f"a cap needs a field name, got {field!r}")
    written = caps.write_override(gw.config.dream_toml, lit, field, value)
    _publish_caps(gw, lit)
    return written


def _publish_caps(gw, lit: str | None) -> None:
    """The lit level's three caps, where context reads them."""
    caps.publish(
        caps.caps_for(lit, caps.read_overrides(gw.config.dream_toml))["caps"],
        Path(gw.config.caps_file).expanduser(),
    )


def publish_synced_caps(gw) -> None:
    """Put a dial or cap changed on the owner's other box in force here.

    The overlay that holds them is synced, the file context enforces is this box's own, so
    without this the panel shows the new cap while the old one keeps judging calls
    (2027-01-01: $2 shown, $6 enforced). Read and written in one step, so a click landing
    during the poll is never undone by what the poll read before it.
    """
    try:
        _publish_caps(gw, sources.read_dial(gw.config.dream_toml))
    except caps.CapError as exc:
        logger.warning("synced caps: %s", exc)


async def republish_budget(gw, cloud: dict | None = None) -> list[dict]:
    """The budget frame again, with the dial re-read off disk.

    `poll_budget` runs every `budget_poll_s` (30s), and the dial's own
    allowance is derived from the dial rather than fetched, so without this
    a dial click leaves the panel on the previous position's caps for
    most of a minute and reads as a click that did nothing. Only the dial
    is re-read from `dream.toml`: the spend and the cloud ledger are
    context's, and this reuses whatever the last poll put in the state
    rather than asking for them again on a keystroke.
    """
    budget = gw.state.state.get("budget")
    if not budget:
        return []
    return await gw.ingest_bus(
        sources.budget_frame(
            {"day": budget.get("day"), "tokens_spent": budget.get("tokens_spent")},
            {**(budget.get("cloud") or {}), **(cloud or {})},
            sources.read_dial(gw.config.dream_toml),
            caps.read_overrides(gw.config.dream_toml),
            usage=subscription.view(gw.config.dream_toml),
        )
    )


async def write_policy(gw, client: _Client, kind: str, message: dict) -> dict:
    """One change to the coding agent's gate, answered with the policy as it now stands.

    The write reaches the engine under the cockpit's principal, so only a socket
    that authenticated as the cockpit may ask for one: the metered terminal's
    child holds the surface token, can open this socket too, and must never
    borrow the cockpit's right to loosen its own gate.
    """
    if kind == "policy.rule":
        body = {key: message.get(key) for key in ("tool", "class", "decision")}
        await sources.write_policy(gw.config, "rules", body)
    else:
        body = {"context": message.get("context"), "bar": message.get("bar")}
        await sources.write_policy(gw.config, "bar", body)
    return await sources.read_policy(gw.config)
