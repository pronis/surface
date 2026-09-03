"""The two OpenJarvis feeds, as async iterators the gateway does not have to know about.

Both are thin: everything shape-related lives in `translate`, so the tests drive
the translator with a fake source and no engine has to be running.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator

import httpx
import websockets

from hai_surface.config import Config

logger = logging.getLogger(__name__)

RECONNECT_DELAY = 2.0
POLL_INTERVAL = 2.0


async def bus_events(config: Config) -> AsyncIterator[dict]:
    """`/v1/agents/events` frames, reconnecting forever.

    A reconnect loses events by design — the gateway's next snapshot is the
    truth, so there is nothing to replay.
    """
    # ws_bridge authenticates over the WebSocket subprotocol, not a header.
    subprotocols = [config.openjarvis_key] if config.openjarvis_key else None
    while True:
        try:
            async with websockets.connect(
                config.events_url, subprotocols=subprotocols
            ) as connection:
                async for raw in connection:
                    try:
                        yield json.loads(raw)
                    except ValueError:
                        logger.warning("bus frame was not JSON, dropped")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the engine restarting is normal
            logger.info("bus disconnected (%s); retrying", exc)
        await asyncio.sleep(RECONNECT_DELAY)


async def poll_approvals(
    config: Config, *, transport: httpx.BaseTransport | None = None
) -> AsyncIterator[dict]:
    """`/v1/approvals/pending`, diffed every `POLL_INTERVAL`s into bus-shaped frames.

    Fallback for when the bus does not carry approval events: `ws_bridge`
    forwards only a fixed event-type whitelist over `/v1/agents/events`, and
    approvals are not in it. The endpoint lists only what is still pending, so
    a resolution this loop notices by disappearance carries no status — the
    surface's own `resolve_approval` POST is what knows the real outcome.
    """
    seen: dict[str, dict] = {}
    url = f"{config.openjarvis}/v1/approvals/pending"
    headers = {"Authorization": f"Bearer {config.openjarvis_key}"} if config.openjarvis_key else {}
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        while True:
            try:
                response = await client.get(url, headers=headers)
                response.raise_for_status()
                actions = {a["id"]: a for a in response.json().get("actions") or []}
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the engine restarting is normal
                logger.info("approvals poll failed (%s); retrying", exc)
                await asyncio.sleep(POLL_INTERVAL)
                continue
            for action_id, action in actions.items():
                if action_id not in seen:
                    yield {"type": "approval_requested", "data": dict(action)}
            for action_id in seen.keys() - actions.keys():
                yield {"type": "approval_resolved", "data": {"id": action_id, "status": "resolved"}}
            seen = actions
            await asyncio.sleep(POLL_INTERVAL)


async def resolve_approval(
    config: Config,
    action_id: str,
    decision: str,
    *,
    always: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> dict:
    """The surface's own answer: POST to the existing `/v1/approvals/{id}/...` REST.

    Never an AG-UI event — the client's decision reaches the engine as a plain
    POST, same as any other approvals-UI caller.
    """
    if decision not in ("approve", "deny"):
        raise ValueError(f"unknown approval decision: {decision!r}")
    url = f"{config.openjarvis}/v1/approvals/{action_id}/{decision}"
    body = {"always": always} if decision == "approve" else None
    headers = {"Authorization": f"Bearer {config.openjarvis_key}"} if config.openjarvis_key else {}
    async with httpx.AsyncClient(timeout=10.0, transport=transport) as client:
        response = await client.post(url, json=body, headers=headers)
        response.raise_for_status()
        return response.json()


def parse_sse(buffer: str) -> tuple[str | None, str] | None:
    """One SSE frame → `(event name or None, data)`; None for `[DONE]` and comments.

    The chat path frames unnamed `data:` lines on `/v1/chat/completions`, and
    named `event:` lines on the managed-agent route and under
    `server.stream_events`. Both arrive here.
    """
    name: str | None = None
    data: list[str] = []
    for line in buffer.splitlines():
        if line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].strip())
    if not data:
        return None
    return name, "\n".join(data)


async def chat_frames(config: Config, request: dict) -> AsyncIterator[dict]:
    """POST one chat turn and yield its frames as `{...chunk}` or `{event, data}`."""
    headers = {"Accept": "text/event-stream"}
    if config.openjarvis_key:
        headers["Authorization"] = f"Bearer {config.openjarvis_key}"
    body = {k: v for k, v in request.items() if k != "type"}
    body["stream"] = True
    url = f"{config.openjarvis}/v1/chat/completions"
    async with httpx.AsyncClient(timeout=None) as client:
        async with client.stream("POST", url, json=body, headers=headers) as response:
            response.raise_for_status()
            buffer = ""
            async for line in response.aiter_lines():
                if line:
                    buffer += line + "\n"
                    continue
                frame = parse_sse(buffer)
                buffer = ""
                if frame is None:
                    continue
                name, data = frame
                if data == "[DONE]":
                    return
                try:
                    payload = json.loads(data)
                except ValueError:
                    continue
                yield {"event": name, "data": payload} if name else payload
