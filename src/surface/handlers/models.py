"""The model menu and the picks it carries: which model answers chat, the Morning brief
and the agents."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

import httpx
from websockets.asyncio.server import ServerConnection

from surface import boxes, ceiling, choices, coding, models, sources, thinking
from surface.config import COCKPIT
from surface.handlers import COCKPIT_ONLY, handles
from surface.handlers import chat as chat_area
from surface.handlers import sharing as sharing_area

if TYPE_CHECKING:
    from surface.gateway import _Client

logger = logging.getLogger(__name__)


@handles("models")
async def on_models(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # A page asks for this and the reads below on every load, and the
    # socket takes asks one at a time: off its queue, so the page's
    # other answers, the Morning page's first, do not wait behind them.
    gw._background(gw.private_async(connection, "models.list", lambda: model_menu(gw)))


@handles("models.shared")
async def on_models_shared(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    # Asked when a model menu opens, never on a poll: context asks every friend's
    # box for its list to answer, and a box that is off costs it a timeout.
    gw._background(gw.private_async(connection, "models.shared", lambda: shared_menu(gw)))


@handles("model.select", principal=COCKPIT_ONLY)
async def on_model_select(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    picked = gw.private_async(
        connection, "models.list", lambda: gw.select_model(client, message)
    )
    # Loading a model on the owner's own box takes minutes at worst: off the socket's
    # queue, so the page's other asks are answered meanwhile.
    if str(message.get("model") or "").startswith(choices.BOX):
        gw._background(picked)
    else:
        await picked


@handles("chat.mode", principal=COCKPIT_ONLY)
async def on_chat_mode(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(
        connection, "models.list", lambda: gw.select_chat_mode(client, message)
    )


@handles("thinking.set", principal=COCKPIT_ONLY)
async def on_thinking_set(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(
        connection, "models.list", lambda: set_thinking(gw, client, message)
    )


async def set_thinking(gw, client: _Client, message: dict) -> dict:
    """Switch the local model's thinking in one lane, answered with the menu."""
    if client.principal != COCKPIT:
        raise PermissionError(f"principal {client.principal!r} may not switch thinking")
    await asyncio.to_thread(thinking.set_lane, message.get("lane"), message.get("on"))
    return await model_menu(gw)


@handles("ceiling.set", principal=COCKPIT_ONLY)
async def on_ceiling_set(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(
        connection, "models.list", lambda: set_ceiling(gw, client, message)
    )


async def set_ceiling(gw, client: _Client, message: dict) -> dict:
    """Set which models Talk may use (ceiling.py), answered with the menu. A turn already
    running finishes; the next one follows the new value, in context too, which reads the
    file on every request."""
    if client.principal != COCKPIT:
        raise PermissionError(f"principal {client.principal!r} may not set the Talk limit")
    await asyncio.to_thread(ceiling.write, message.get("ceiling"))
    return await model_menu(gw)


def mark_limited(gw, options: list[dict]) -> list[dict]:
    """Each row, with `limited` saying why when the Talk limit rules it out. The rows' kinds
    are kept on the gateway, which cannot ask context which row is a friend's when it routes."""
    value = ceiling.read()
    out = []
    for option in options:
        if option.get("kind") == "power":
            out.append(option)
            continue
        kind = ceiling.kind_of_option(option)
        gw._kinds[str(option["id"])] = kind
        why = ceiling.outside(value, kind)
        out.append({**option, "limited": why} if why else option)
    return out


@handles("voice.stt", principal=COCKPIT_ONLY)
async def on_voice_stt(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(connection, "models.list", lambda: gw.set_stt(client, message))


@handles("voice.set", principal=COCKPIT_ONLY)
async def on_voice_set(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(connection, "models.list", lambda: gw.set_voice(client, message))


@handles("tools.set", principal=COCKPIT_ONLY)
async def on_tools_set(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(connection, "models.list", lambda: gw.set_tools(client, message))


@handles("wake.set", principal=COCKPIT_ONLY)
async def on_wake_set(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(connection, "models.list", lambda: gw.set_wake(client, message))


@handles("fresh.set", principal=COCKPIT_ONLY)
async def on_fresh_set(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(connection, "models.list", lambda: set_fresh(gw, client, message))


async def set_fresh(gw, client: _Client, message: dict) -> dict:
    """The Talk heading's "new talk after" control, answered with the menu like the
    other switches there. Kept as text beside them, so it survives a restart."""
    if client.principal != COCKPIT:
        raise PermissionError(f"principal {client.principal!r} may not set the new-talk time")
    minutes = message.get("minutes")
    if type(minutes) is not int or minutes not in chat_area.FRESH_CHOICES:
        raise ValueError(f"fresh.set takes minutes: one of {chat_area.FRESH_CHOICES}")
    gw._fresh = str(minutes)
    choices.write_pick("header", gw._fresh, key="fresh")
    return await model_menu(gw)


@handles("brief.model", principal=COCKPIT_ONLY)
async def on_brief_model(
    gw, connection: ServerConnection, client: _Client, message: dict
) -> None:
    await gw.private_async(
        connection, "models.list", lambda: gw.select_morning_model(client, message)
    )


async def shared_menu(gw) -> dict:
    """The friends' models and the owner's own boxes' as header options, and each box's state
    for the Sharing panel; a failed read says why in place of both. A box plugged in since the
    last look is found first (boxes.refresh), so plugging one in is all it takes."""
    await boxes.refresh()
    listed = await sources.shared_models(gw.config)
    options = choices.shared_options(listed)
    try:  # the box's rest and its queue, for its group in the menu; the list stands without them
        options = choices.box_rest(options, await sources.guest_queue(gw.config), time.time())
    except httpx.HTTPError as exc:
        logger.debug("no box rest for the menu: %s", exc)
    return {"options": mark_limited(gw, options), "status": choices.shared_status(listed),
            "load": choices.shared_load(listed), "now": choices.box_now(listed),
            "boxes": await asyncio.to_thread(boxes.state)}


async def model_menu(gw) -> dict:
    """What may answer this box, and what is answering it now.

    Two lists, because they are two different acts: a local model is the GGUF
    `llama-server` has loaded (choosing another restarts it), a cloud route is one of
    context's pinned purposes (choosing one escalates the next turn instead).
    """
    from surface.gateway import WAKE_PHRASE_DEFAULT  # the gateway imports this module

    active = await sources.engine_model(gw.config)
    try:
        cloud = await sources.cloud_options(gw.config)
    except Exception as exc:  # noqa: BLE001 - context down is "no cloud", not an error page
        logger.info("cloud routes unreadable (%s); offering local only", exc)
        cloud = {"configured": False, "local_only": False, "routes": [], "reads_limit": True}
    # What is loaded is the unit's `LLAMA_MODEL`, not `active`: the engine names itself
    # by llama-server's alias, which matches no path on disk and would mark nothing.
    loaded = await models.loaded_model()
    up = await models.server_running()
    local = [{**m, "label": choices.short_model(m["name"]), "resident": m["active"] and up}
             for m in models.local_models(loaded or active)]
    gguf = next((m["id"] for m in local if m["active"]), "")
    tiers = await asyncio.to_thread(coding.tiers)
    notes = await asyncio.to_thread(coding.runner_notes) if tiers else {}
    # Placed before the pick is read: the Talk limit judges a saved tier pick by its kind.
    for tier in tiers:
        if isinstance(tier, dict) and tier.get("name"):
            gw._kinds[choices.TIER + str(tier["name"])] = ceiling.kind_of_option(
                {"kind": choices.tier_kind(tier)})
    # No pick is the loaded GGUF, which the header lists by name.
    pick = gw._effective_pick()
    if pick:
        selected = pick
    elif loaded == models.NONE:
        selected = models.NONE
    else:
        selected = gguf
    on_demand = models.on_demand()
    try:
        sharing = await asyncio.to_thread(
            lambda: sharing_area.normalized(sharing_area.read())["on"])
    except ValueError as exc:  # an unreadable sharing.json is "off" here; its panel says why
        logger.warning("sharing.json unreadable (%s); showing sharing off", exc)
        sharing = False
    keyed = [b["name"] for b in await asyncio.to_thread(boxes.state) if b["keyed"]]
    stt_box = keyed[0] if keyed else ""
    try:
        morning_pick = choices.read_pick("morning")
    except choices.ChoiceError as exc:
        logger.warning("the saved Morning model is unreadable (%s); showing local", exc)
        morning_pick = ""
    if morning_pick in ("", choices.LOCAL):
        morning_pick = choices.local_tier(tiers) or choices.LOCAL
    try:
        think = await asyncio.to_thread(thinking.read)
    except thinking.ThinkingError as exc:  # the switch says why; the rest of the menu stands
        think = {"error": str(exc)}
    value, damaged = ceiling.state()
    return {"local": local, "cloud": cloud, "thinking": think,
            # The Talk limit: the value, and the four choices the picker's control offers. A
            # box whose context is still the release before the limit (each repo updates on its
            # own) is not offered it: context would not keep it. One already set stays shown,
            # so it can be lifted.
            "ceiling": {"value": value, "damaged": damaged, "friends": not cloud.get("strict"),
                        "choices": [{"id": v, "label": ceiling.WORDS[v]} for v in ceiling.VALUES]}
            if cloud.get("reads_limit", True) or value != ceiling.NONE else None,
            "selected": selected, "active": active,
            "gguf": gguf, "on_demand": on_demand, "sharing": sharing,
            "chat": {"mode": gw._chat_mode(), "modes": list(choices.chat_modes(pick))},
            # The saved box pick the header is not using while its box is down.
            "away": gw._pick if pick != gw._pick else "",
            # The speak switch: `box` false is a box set never to speak (PRONIS_SURFACE_SPEAK=0).
            "voice": {"on": gw._voice != "off", "box": gw.config.speak, "stt": gw._stt == "box",
                      # seconds of quiet that end a "hey jarvis" recording; 0 is off
                      "wake": int(gw._wake) if gw._wake.isdigit() else 0,
                      "wake_phrase": gw._wake_phrase or WAKE_PHRASE_DEFAULT},
            # Talk's tools menu: what the engine's agent offers (None: the engine would not
            # say) and the names switched off, which may include a tool no longer offered.
            "tools": {"all": await sources.engine_tools(gw.config), "off": gw.tools_off()},
            # minutes of quiet before the live talk gives way to a new one; 0 is off
            "talk": {"fresh": chat_area.fresh_minutes(gw)},
            # Every picker's list, from one place (choices.py); the page keeps what each
            # picker holds itself except the two the gateway holds.
            "choices": {
                name: {"options": (mark_limited if name == "header" else lambda _gw, o: o)(
                    gw, choices.model_options(
                    name, local=local, cloud=cloud, tiers=tiers, on_demand=on_demand, runner_notes=notes,
                    sharing=sharing, stt_box=stt_box, stt=gw._stt == "box")),
                    "selected": {"header": selected, "morning": morning_pick}.get(name, "")}
                for name in choices.CONSUMERS}}


async def _tier_named(gw, choice: str, *, runners: tuple[str, ...]) -> dict:
    """A `tier:` pick must name a tier the lane lists, run by one of `runners`."""
    name = choice.removeprefix(choices.TIER)
    listed = next((t for t in await asyncio.to_thread(coding.tiers)
                   if t.get("name") == name), None)
    if listed is None or listed.get("runner") not in runners:
        raise ValueError(f"no tier {name!r} that answers here")
    return listed
