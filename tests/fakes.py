"""An in-process stand-in for OpenJarvis: the bus frames and the chat SSE frames.

Spec 1's contract is a shape, not a socket — every test here drives the
translator and the gateway through this, so no engine has to be running.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx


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


class FakeApprovals:
    """In-process stand-in for `/v1/approvals`: the pending list, and answers received."""

    def __init__(self) -> None:
        self.pending: dict[str, dict] = {}
        self.decisions: list[tuple[str, str, bool]] = []

    def queue(self, action_id: str, **fields) -> None:
        self.pending[action_id] = {"id": action_id, **fields}

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/approvals/pending":
            return httpx.Response(200, json={"actions": list(self.pending.values())})
        action_id, decision = request.url.path.split("/")[-2:]
        always = bool(json.loads(request.content or b"{}").get("always"))
        self.pending.pop(action_id, None)
        self.decisions.append((action_id, decision, always))
        return httpx.Response(200, json={"status": decision, "id": action_id})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def approval_resolver(calls: list[tuple[str, str, bool]]):
    """An `ApprovalResolver` recording what it was asked to answer."""

    async def resolve(action_id: str, decision: str, *, always: bool = False) -> dict:
        calls.append((action_id, decision, always))
        return {"status": decision, "id": action_id}

    return resolve


def failing_approval_resolver(reason: str):
    """An `ApprovalResolver` that always raises, for the failure-event path."""

    async def resolve(action_id: str, decision: str, *, always: bool = False) -> dict:
        raise RuntimeError(reason)

    return resolve

    return resolve
