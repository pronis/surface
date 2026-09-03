"""An in-process stand-in for OpenJarvis: the bus frames and the chat SSE frames.

Spec 1's contract is a shape, not a socket — every test here drives the
translator and the gateway through this, so no engine has to be running.
"""

from __future__ import annotations

from collections.abc import AsyncIterator


def bus(type_: str, **data) -> dict:
    """One `/v1/agents/events` frame, exactly as `ws_bridge` writes it."""
    return {"type": type_, "timestamp": 1.0, "data": data}


def chunk(chunk_id: str, *, content: str | None = None, finish: str | None = None, **extra):
    """One unnamed `data:` chunk of `/v1/chat/completions` (`models.py:82-101`)."""
    delta = {}
    if content is not None:
        delta["content"] = content
    if content is None and finish is None:
        delta["role"] = "assistant"
    return {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "model": "test",
        "created": 0,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        **extra,
    }


def chat_source(frames: list[dict]):
    """A `ChatRunner` yielding a canned turn."""

    async def run(request: dict) -> AsyncIterator[dict]:
        for frame in frames:
            yield frame

    return run
